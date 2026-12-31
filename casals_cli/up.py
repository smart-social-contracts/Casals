"""casals up — build an orchestra from a sheet, once.

The CLI deploys the conductor, its UI and its store, uploads every wasm and
bundle, then hands the normalized sheet to `orchestra_up` and waits while the
conductor builds the stands. After that the orchestra is operated through the
UI and the imperative commands; a second `up` on a built orchestra is a no-op."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from casals_cli.access_code import code_checksum
from casals_cli.bindings import (
    Bindings,
    load_bindings,
    other_orchestras,
    resolve_new_access_codes,
    resolve_orchestra_refs,
)
from casals_cli.conductor import bootstrap_conductor, checkout_build_rows
from casals_cli.normalize import normalize
from casals_cli import pins
from casals_cli.registry import ensure_registry_uploads, pin_local_rows
from casals_cli.replica import canister_http_url
from casals_cli.runlog import detail, logged_run, summary
from casals_cli.sheetv2 import CONDUCTOR_NAMES, env_block, validate, without_effect
from casals_cli.util import cycles_to_tc, load_json_file, shown, tc_to_cycles
from casals_cli.wasm_store import ensure_commit
from casals_cli.ic import query_all

STEPS = [("validate", "check the sheet"), ("fund", "check the deployer's cycles"),
         ("conductor", "create the conductor, its UI and the store"), ("upload", "upload wasms and bundles"),
         ("up", "hand the sheet to the conductor and wait while it builds the stands"),
         ("hand-off", "give the conductor canisters their declared controllers and save bindings")]
_T0 = {"start": time.monotonic()}
_NOTE = "         "
CREATE_DEPOSIT_TC = 2.0
CREATE_FEE_TC = 0.5
DEPLOYER_KEEP_TC = 0.1
BUILD_TIMEOUT_S = 7200


def _progress(msg: str) -> None:
    detail(msg)


def conductor_balance(ic, backend_id: str) -> int:
    res = ic.query(backend_id, "cycles_get", '{"count": 1}')
    return int(((res or {}).get("treasury") or {}).get("balance") or 0) if isinstance(res, dict) else 0


def _summary_step(n: int, text: str) -> None:
    summary(f"[{n}/{len(STEPS)}] {text}")


def _elapsed() -> str:
    s = int(time.monotonic() - _T0["start"])
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _tc(amount: float) -> str:
    """Cycles in TC, rounded to a whole number when that is what an operator reads."""
    if abs(amount - round(amount)) < 0.05:
        return f"{round(amount):.0f}"
    return f"{amount:.1f}"


def _note(text: str) -> None:
    summary(_NOTE + text)


def funding_needed(ic, sheet: dict, env: str, bindings=None) -> dict[str, Any]:
    """What this `up` will pull from the deployer: one create deposit per
    conductor canister that has no binding yet, plus the conductor top-up to
    `budget_tc` when its treasury is (or, once created, will be) below
    `cycles.conductor_min_balance_tc`."""
    budget_tc = float((env_block(sheet, env).get("cycles") or {}).get("budget_tc", 0) or 0)
    floor_tc = float((sheet.get("cycles") or {}).get("conductor_min_balance_tc", 0) or 0)
    bound = dict(getattr(bindings, "conductor", None) or {})
    backend_id = (getattr(bindings, "backend_id", "") or bound.get(CONDUCTOR_NAMES["backend"], "") or "").strip()
    if backend_id:
        bound[CONDUCTOR_NAMES["backend"]] = backend_id
    declared = [k for k in ("backend", "frontend", "store") if k in (sheet.get("conductor") or {})]
    creates = [CONDUCTOR_NAMES[k] for k in declared if not bound.get(CONDUCTOR_NAMES[k])]

    if backend_id and ic.read_module_hash(backend_id):
        have_tc = cycles_to_tc(conductor_balance(ic, backend_id))
    else:
        # Not there yet: after `create` it holds the deposit minus the fee.
        have_tc = CREATE_DEPOSIT_TC - CREATE_FEE_TC
    topup_tc = 0.0 if have_tc >= floor_tc or have_tc >= budget_tc else budget_tc - have_tc

    return {
        "creates": creates,
        "creates_tc": len(creates) * CREATE_DEPOSIT_TC,
        "conductor_tc": have_tc,
        "topup_tc": topup_tc,
        "total_tc": len(creates) * CREATE_DEPOSIT_TC + topup_tc + DEPLOYER_KEEP_TC,
    }


def check_funds(ic, sheet: dict, env: str, deployer: str, bindings=None) -> dict[str, Any]:
    """Step 2. A fresh deploy (conductor canisters still to create) must be
    fully funded up front: the deposits plus the treasury the conductor will
    build the product canisters from. A resume whose conductor exists only
    *wants* the top-up: what the deployer has is poured in (`fund_conductor`
    caps it), the rest is a warning, and a create the treasury cannot pay for
    fails at its plan item with the reason — nothing is lost either way.
    Returns the `funding_needed` breakdown plus ``strict``."""
    block = env_block(sheet, env)
    cycles_cfg = block.get("cycles") or {}
    budget_tc = float(cycles_cfg.get("budget_tc", 0) or 0)
    need = funding_needed(ic, sheet, env, bindings) if budget_tc > 0 else {
        "creates": [], "creates_tc": 0.0, "conductor_tc": 0.0, "topup_tc": 0.0, "total_tc": 0.0,
    }
    need["strict"] = bool(need["creates"])
    if budget_tc <= 0:
        return need
    bal = ic.deployer_cycles_balance()
    if bal is None:
        raise RuntimeError(
            f"could not read cycles balance for deployer {deployer}; "
            f"try: icp cycles balance -e {env}"
        )
    have_tc = cycles_to_tc(bal)
    need["have_tc"] = have_tc
    need_tc = need["total_tc"]
    parts = []
    if need["creates"]:
        parts.append(f"{len(need['creates'])} conductor create(s) × {CREATE_DEPOSIT_TC:.0f} TC")
    if need["topup_tc"]:
        parts.append(f"conductor top-up +{need['topup_tc']:.2f} TC to the {budget_tc:.2f} TC budget")
    _progress(
        f"deployer cycles: {have_tc:.2f} TC; this run needs ≈{need_tc:.2f} TC"
        + (f" ({', '.join(parts)})" if parts else " (conductor already funded)")
    )
    if have_tc >= need_tc:
        return need
    shortfall = need_tc - have_tc
    hint = (
        f"Hint: mint cycles on local with `icp cycles mint --cycles {shortfall:.1f}t -e local` "
        f"(local replica seeds balances at `icp network start`)"
        if env == "local" else
        f"Hint: icp cycles transfer {shortfall + 0.5:.1f}t {deployer} -n ic --identity <funded-identity>"
    )
    if not need["strict"]:
        _progress(
            f"  warning: the deployer is {shortfall:.2f} TC short of the full top-up; the conductor "
            f"({need['conductor_tc']:.2f} TC) gets what the deployer can spare and the run continues — "
            f"a create the treasury cannot pay for will fail at its plan item"
        )
        _progress("  " + hint)
        _note(f"warning: the deployer is {_tc(shortfall)} TC short; continuing with what it has")
        return need
    msg = (
        f"deployer has {have_tc:.2f} TC but this run needs ≈{need_tc:.2f} TC "
        f"(shortfall {shortfall:.2f} TC): "
        + (", ".join(parts) or f"environments.{env}.cycles.budget_tc = {budget_tc:.2f} TC")
    )
    _progress(hint)
    raise RuntimeError(msg)


def fund_conductor(ic, sheet: dict, env: str, backend_id: str, *, strict: bool = True) -> float:
    """The conductor pays for everything it creates. When its balance drops below
    `cycles.conductor_min_balance_tc`, refill it to `environments.<env>.cycles.budget_tc`.
    ``strict`` (a fresh deploy): an unreachable floor is an error, spending
    nothing. A resume pours in what the deployer can spare and warns.
    Returns the TC actually sent (0 when the conductor was already funded)."""
    budget = tc_to_cycles(float((env_block(sheet, env).get("cycles") or {}).get("budget_tc", 0) or 0))
    floor = tc_to_cycles(float((sheet.get("cycles") or {}).get("conductor_min_balance_tc", 0) or 0))
    have = conductor_balance(ic, backend_id)
    if have >= floor or have >= budget:
        return 0.0
    want = budget - have
    # Never ask the ledger for more than the deployer holds: bootstrap has just
    # paid the create deposits out of the same account. Reaching the floor is
    # the hard requirement on a fresh deploy; the rest of the budget is best effort.
    bal = ic.deployer_cycles_balance()
    if bal is not None:
        available = max(0, bal - tc_to_cycles(DEPLOYER_KEEP_TC))
        if available < floor - have and strict:
            raise RuntimeError(
                f"conductor {backend_id} holds {cycles_to_tc(have):.2f} TC, below the "
                f"{cycles_to_tc(floor):.1f} TC floor, and the deployer has only {cycles_to_tc(bal):.2f} TC; "
                f"nothing was spent. Send at least {cycles_to_tc(floor - have - available):.2f} TC "
                f"(ideally {cycles_to_tc(want - available):.2f} TC to reach the {cycles_to_tc(budget):.2f} TC budget) "
                f"to the deployer and rerun `casals up` — it resumes this orchestra."
            )
        if available <= 0:
            _progress(f"  funding conductor: skipped — the deployer holds only {cycles_to_tc(bal):.2f} TC")
            return 0.0
        if available < want:
            _progress(
                f"  funding conductor: +{cycles_to_tc(available):.2f} TC — all the deployer can spare "
                f"(holds {cycles_to_tc(bal):.2f} TC; the {cycles_to_tc(budget):.2f} TC budget would take +{cycles_to_tc(want):.2f} TC)"
            )
            want = available
        else:
            _progress(f"  funding conductor: +{cycles_to_tc(want):.2f} TC (below {cycles_to_tc(floor):.1f} TC floor)")
    else:
        _progress(f"  funding conductor: +{cycles_to_tc(want):.2f} TC (below {cycles_to_tc(floor):.1f} TC floor)")
    ic.top_up(backend_id, want)
    return cycles_to_tc(want)


def fund_store(ic, sheet: dict, key: str, canister_id: str) -> None:
    """The store (`conductor.store`) takes every wasm and published dist before
    the conductor can plan a top-up for it: keep it at its declared
    `cycles.min_balance_tc` floor (falling back to the sheet-wide one) from the
    deployer."""
    block = (sheet.get("conductor") or {}).get(key) or {}
    floor_tc = float((block.get("cycles") or {}).get("min_balance_tc") or (sheet.get("cycles") or {}).get("min_balance_tc") or 0)
    have = ic.canister_cycles(canister_id)
    if not floor_tc or have is None or have >= tc_to_cycles(floor_tc):
        return
    _progress(f"  funding {CONDUCTOR_NAMES[key]}: +{floor_tc - cycles_to_tc(have):.2f} TC (below {floor_tc:.1f} TC floor)")
    ic.top_up(canister_id, tc_to_cycles(floor_tc) - have)




def orchestra(ic, backend_id: str) -> dict:
    res = query_all(ic, backend_id, "orchestra_get")
    if not (isinstance(res, dict) and res.get("ok")):
        raise RuntimeError(f"orchestra_get failed: {res}")
    return res


def built(ic, backend_id: str) -> bool:
    try:
        return bool(backend_id and ic.read_module_hash(backend_id) and orchestra(ic, backend_id).get("built_at"))
    except Exception:
        return False


def wait_built(ic, backend_id: str) -> dict:
    deadline = time.monotonic() + BUILD_TIMEOUT_S
    while time.monotonic() < deadline:
        view = orchestra(ic, backend_id)
        failed = sorted({c["stand"] + ": " + c["build_error"] for c in view["canisters"] if c.get("build_error")})
        if failed:
            raise RuntimeError("the build stopped — " + "; ".join(failed) + " (fix it and run `casals up` again)")
        if view.get("built_at"):
            return view
        waiting = sorted({c["name"] for c in view["canisters"] if c["status"] != "ready"})
        _progress(f"  building… {len(waiting)} canister(s) to go: {', '.join(waiting[:6])}")
        time.sleep(5)
    raise RuntimeError(f"the conductor did not finish building within {BUILD_TIMEOUT_S // 60} min")


def hand_off_conductor(ic, sheet: dict, bindings: Bindings, deployer: str, view: dict) -> list[str]:
    """The conductor canisters were created by the deployer; let the conductor and the monitor read their
    status while the deployer still controls them, then give them their declared controllers."""
    names = {"$deployer": deployer, "$self": bindings.casals_backend_id, "$multisig": view.get("multisig_id", "")}
    monitor = (view.get("monitor") or {}).get("principal")
    viewers = [bindings.casals_backend_id] + [monitor] * bool(monitor)
    changed = []
    for key, name in CONDUCTOR_NAMES.items():
        cid, block = bindings.conductor.get(name, ""), (sheet.get("conductor") or {}).get(key) or {}
        if cid and deployer in (ic.read_controllers(cid) or []):
            ic.set_status_viewers(cid, viewers)
        wanted = sorted({names.get(c, c) for c in block.get("controllers") or [] if names.get(c, c)})
        if cid and wanted and sorted(ic.read_controllers(cid) or []) != wanted:
            ic.settings_update(cid, set_controllers=wanted)
            changed.append(name)
    return changed


def run_up(ic, sheet_path: str, env: str, *, dry_run: bool = False, conductor_override: str | None = None,
           project_root: str | None = None, verbose: bool = False, sheet: dict | None = None,
           bootstrap: bool = False, adopt: bool = False, ask=None, allow_unsigned=(), yes: bool = False,
           **_ignored) -> dict[str, Any]:
    project_root = project_root or os.getcwd()
    loaded = sheet if sheet is not None else load_json_file(sheet_path)
    sheet = resolve_orchestra_refs(ic, loaded, env)
    sheet, minted = resolve_new_access_codes(ic, sheet, env, conductor_override=conductor_override, mint=True)
    sheet_name = str(sheet.get("name") or os.path.splitext(os.path.basename(sheet_path))[0])
    with logged_run(sheet_name, env, verbose=verbose):
        return _execute_up(ic, sheet, sheet_path, sheet_name, env, dry_run=dry_run,
                           conductor_override=conductor_override, project_root=project_root, bootstrap=bootstrap,
                           adopt_listed=adopt, ask=ask, allow_unsigned=allow_unsigned, yes=yes, minted=minted)


def _print_access_codes(minted: dict[str, str]) -> None:
    if minted:
        print("\nNew access codes (shown only in this run, and kept by a later one; claim them on the Access Denied "
              "dialog once the orchestra is built):", file=sys.stderr)
        for alias, code in minted.items():
            print(f"  {alias}: {code}", file=sys.stderr)


def _bindings(ic, sheet_name: str, env: str, deployer: str, conductor_override, bootstrap: bool) -> Bindings:
    bindings = load_bindings(sheet_name, env)
    if bindings and bindings.network_url and bindings.network_url.rstrip("/") != ic.network_url.rstrip("/"):
        bindings = None
    bindings = bindings or Bindings(sheet_name=sheet_name, env=env, network_url=ic.network_url, deployer=deployer)
    if conductor_override:
        bindings.backend_id = conductor_override
    if ic._is_mainnet() and not bindings.casals_backend_id and not bootstrap:
        raise RuntimeError(f"no {env} bindings for {sheet_name}: this would bootstrap a new conductor on mainnet; "
                           "pass --bootstrap for a genuine first deploy")
    return bindings


def adopted_members(sheet: dict, env: str) -> list[tuple[str, str]]:
    """(name, id) of each adopted stand canister the environment's `bindings` names."""
    ids = env_block(sheet, env).get("bindings") or {}
    out = []
    for sec in sheet.get("sections") or []:
        for st in (sec.get("stands") or []) if isinstance(sec, dict) else []:
            for c in (st.get("canisters") or []) if isinstance(st, dict) else []:
                name = c.get("name") if isinstance(c, dict) else None
                if name and (c.get("mode") or "managed") == "adopted" and str(ids.get(name) or "").strip():
                    out.append((name, str(ids[name]).strip()))
    return out


def confirm_adoptions(ic, sheet: dict, sheet_name: str, env: str, deployer: str, backend_id: str, *,
                      dry_run: bool, approve: bool, ask=None) -> set[str]:
    """The adopted canisters `up` will add the conductor to as a controller, each listed with its controllers now
    and confirmed before anything is created: on a terminal, or with ``approve`` (--adopt; --yes does not answer
    this). A canister of another orchestra bound on this machine is refused."""
    members = adopted_members(sheet, env)
    if not members:
        return set()
    owned = other_orchestras(ic, sheet_name, env)
    taken = [f"{shown(name)} {shown(cid)} (of {shown(owned[cid])})" for name, cid in members if cid in owned]
    if taken:
        raise RuntimeError("these adopted canisters belong to another orchestra bound on this machine: "
                           + "; ".join(taken) + ". An orchestra adopts no other's canisters. Nothing was changed.")
    rows = []
    for name, cid in members:
        current = ic.read_controllers(cid) or []
        if deployer in current and not (backend_id and backend_id in current):
            rows.append((name, cid, current))
    if not rows:
        return set()
    who = backend_id or "the new conductor"
    summary(f"`up` adds {who} as a controller of these adopted canisters; the conductor and its commanders can then "
            "upgrade, stop and restore them:")
    for name, cid, current in rows:
        summary(f"  {shown(name)} {shown(cid)}: controllers now {', '.join(map(shown, current)) or 'none'}; "
                f"adds {who}")
    if dry_run:
        return set()
    if not approve:
        if ask is None and sys.stdin.isatty():
            from casals_cli.upgrade import terminal_ask  # upgrade imports this module

            ask = terminal_ask
        if not ask:
            raise RuntimeError("no terminal to ask about the adopted canisters listed: pass --adopt once you have "
                               "read the list. Nothing was changed.")
        if not ask(f"Add {who} as a controller of these {len(rows)} canister(s)? [y/N] "):
            raise RuntimeError("the adopted canisters were not confirmed. Nothing was changed.")
    return {cid for _, cid, _ in rows}


def adopt(ic, doc: dict, backend_id: str, deployer: str, confirmed: set[str]) -> None:
    """The conductor drives adopted canisters, so the deployer who owns them adds it as a controller: only to those
    confirm_adoptions listed and the operator confirmed."""
    for sec in doc["sections"]:
        for st in sec["stands"]:
            for c in st.get("canisters") or []:
                if not c.get("adopted") or c["canister_id"] in (backend_id, "") or c["canister_id"] not in confirmed:
                    continue
                current = ic.read_controllers(c["canister_id"]) or []
                if backend_id not in current and deployer in current:
                    ic.settings_update(c["canister_id"], add_controllers=[backend_id])


def monitor_principal(monitor: dict) -> dict:
    """Fill an empty monitor principal from `<url>/v1/service`; no monitor when the service cannot say."""
    if not monitor or monitor.get("principal"):
        return monitor
    try:
        with urllib.request.urlopen(f"{monitor['url']}/v1/service", timeout=15) as res:
            principal = json.load(res).get("principal") or ""
    except (OSError, ValueError) as e:
        summary(f"Monitor: {monitor['url']} did not report its principal ({e}); building without a monitor")
        return {}
    return {**monitor, "principal": principal} if principal else {}


def register_monitor(view: dict, backend_id: str) -> str:
    """POST the conductor to its monitor's `/v1/instances`; the service checks the conductor's settings itself."""
    url = (view.get("monitor") or {}).get("url", "")
    if "/v1/" not in url:
        return "no monitor"
    req = urllib.request.Request(url.split("/v1/")[0] + "/v1/instances", method="POST",
                                 data=json.dumps({"canister_id": backend_id}).encode(),
                                 headers={"content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return f"registered with {url.split('/v1/')[0]} ({res.status})"
    except urllib.error.HTTPError as e:
        return f"{url.split('/v1/')[0]} answered {e.code}: {e.read()[:300].decode(errors='replace')}"
    except OSError as e:
        return f"{url.split('/v1/')[0]} unreachable: {e}"


def _print_ui_url(ic, bindings) -> None:
    frontend = bindings.conductor.get(CONDUCTOR_NAMES["frontend"], "")
    if not frontend:
        return
    local = any(h in ic.network_url for h in ("127.0.0.1", "localhost"))
    summary(f"Open {canister_http_url(frontend, url=ic.network_url) if local else f'https://{frontend}.icp0.io/'}")


def check_registry(sheet, sheet_path, env, project_root, *, allow_unsigned=(), dry_run=False) -> list[dict]:
    """The registry rows against their pins (pins.enforce, by the environment's network), before anything is created:
    a refused row stops the run. The plan lists each row's verdict, and a local build's sha256 is what is installed."""
    verdicts = pins.enforce(sheet, env, allow_unsigned=list(allow_unsigned or []))
    local = {(r["kind"], r["row"]): r for r in pin_local_rows(sheet, verdicts, sheet_path=sheet_path,
                                                               project_root=project_root, dry_run=dry_run)}
    for v in verdicts:
        built = local.get((v["kind"], v["row"]))
        detail = f"{built['detail']}: sha256 {built['sha256'] or '?'}" if built else v["detail"]
        summary(f"  {v['result']:17} {v['kind']:6} {shown(v['row'])}: {shown(detail)}")
    return verdicts


def plan_lines(doc: dict, conductor: dict[str, str]) -> list[str]:
    """What `up` sets, from the normalized sheet, before anything exists: the conductor's canisters, every canister
    with its code, controllers, config calls and files, every grant, the multisig and the monitor."""
    def call(c):
        return f"{c.get('canister') or '$this'} {c.get('method')} {c.get('arg', '')}".rstrip()

    lines = [f"conductor {name}: {conductor.get(name) or 'new'}" for name in CONDUCTOR_NAMES.values()]
    if doc.get("multisig_id"):
        lines.append(f"governance multisig: {doc['multisig_id']}")
    for sec in doc.get("sections") or []:
        stands = list(sec.get("stands") or [])
        if sec.get("template"):
            stands.append({"name": "(each stand of the template)", "canisters": sec["template"].get("canisters")})
        for st in stands:
            for c in st.get("canisters") or []:
                where = f"{sec['name']}/{st['name']}/{c['name']}"
                what = "adopted " + c["canister_id"] if c.get("adopted") and c.get("canister_id") else \
                    (c.get("wasm") or "no wasm")
                lines.append(f"canister {where}: {what}; controllers {', '.join(c.get('controllers') or []) or 'none'}"
                             + (f"; install argument {c['install_arg']}" if c.get("install_arg") else ""))
                lines += [f"  config call: {call(x)}" for x in c.get("config") or []]
                lines += [f"  file {k}" for k in sorted(c.get("files") or {})]
                if c.get("content"):
                    lines.append(f"  content {c['content']}")
    for g in doc.get("grants") or []:
        perms = g.get("permissions")
        lines.append(f"grant {g['scope']}: {g['principal']} {', '.join(perms) if isinstance(perms, list) else perms}")
    monitor = doc.get("monitor") or {}
    if monitor:
        lines.append(f"monitor: {monitor.get('principal') or 'principal asked from ' + str(monitor.get('url'))}")
    if doc.get("log_viewer"):
        lines.append(f"log viewer: {doc['log_viewer']}")
    return [shown(line) for line in lines]


def confirm_plan(ic, sheet, env, deployer, bindings, *, dry_run, yes, ask=None) -> list[str]:
    """Print the plan; unless ``yes`` (--yes) or a dry run, ask on a terminal and stop without one."""
    ids = {name: bindings.conductor.get(name, "") for name in CONDUCTOR_NAMES.values()}
    if bindings.casals_backend_id:
        ids[CONDUCTOR_NAMES["backend"]] = bindings.casals_backend_id
    doc = normalize(sheet, env, deployer=deployer, ids={k: v or f"<new {k}>" for k, v in ids.items()}, uploads=[])
    lines = plan_lines(doc, ids)
    summary("Plan (what `up` sets; the conductor builds it):")
    for line in lines:
        summary(f"  {line}")
    if dry_run or yes:
        return lines
    if ask is None and sys.stdin.isatty():
        from casals_cli.upgrade import terminal_ask  # upgrade imports this module

        ask = terminal_ask
    if not ask:
        raise RuntimeError("no terminal to ask: pass --yes once you have read the plan above. Nothing was changed.")
    if not ask("Build this plan? [y/N] "):
        raise RuntimeError("the plan was not confirmed. Nothing was changed.")
    return lines


def _execute_up(ic, sheet, sheet_path, sheet_name, env, *, dry_run, conductor_override, project_root, bootstrap,
                adopt_listed=False, ask=None, allow_unsigned=(), yes=False, minted=None):
    deployer = ic.deployer_principal()
    summary(f"\n{'Planning' if dry_run else 'Installing'} {sheet_name} on {env} ({ic.network_url})\n")
    errors = validate(sheet, env)
    if errors:
        raise RuntimeError("sheet validation failed:\n  " + "\n  ".join(errors))
    if not pins.local_network(sheet, env):
        checkout_build_rows(sheet, project_root)
    check_registry(sheet, sheet_path, env, project_root, allow_unsigned=allow_unsigned, dry_run=dry_run)
    _summary_step(1, "Checking the sheet — ok")
    for warning in without_effect(sheet):
        _note(warning)
    bindings = _bindings(ic, sheet_name, env, deployer, conductor_override, bootstrap)
    backend_id = bindings.casals_backend_id
    if built(ic, backend_id):
        summary(f"{sheet_name} is already built; `up` runs once — use `casals upgrade` or the UI from here.")
        _print_ui_url(ic, bindings)
        return {"ok": True, "sheet_name": sheet_name, "env": env, "backend_id": backend_id, "plan": [],
                "built": True, "bindings": bindings.to_dict()}
    confirmed = confirm_adoptions(ic, sheet, sheet_name, env, deployer, backend_id, dry_run=dry_run,
                                  approve=adopt_listed, ask=ask)
    plan = confirm_plan(ic, sheet, env, deployer, bindings, dry_run=dry_run, yes=yes, ask=ask)
    if dry_run and not backend_id:  # a plan with no conductor yet: nothing to compare with or to ask
        return {"ok": True, "sheet_name": sheet_name, "env": env, "backend_id": "", "conductor": "not created yet",
                "plan": plan}
    funding = check_funds(ic, sheet, env, deployer, bindings)
    _summary_step(2, "Funding the deployer")
    if not dry_run:
        bindings = bootstrap_conductor(ic, sheet, bindings, sheet_path=sheet_path, project_root=project_root,
                                       deployer=deployer, multisig_id="", progress=_progress)
        backend_id = bindings.casals_backend_id
        fund_conductor(ic, sheet, env, backend_id, strict=funding.get("strict", True))
    _summary_step(3, f"Conductor {backend_id}")
    store_id = bindings.conductor.get(CONDUCTOR_NAMES["store"], "")
    if not dry_run:
        fund_store(ic, sheet, "store", store_id)
    # A dry run writes nothing: no Commit grant, no upload or deletion, no build; it hashes and compares.
    if not dry_run and deployer in (ic.read_controllers(store_id) or []):
        ensure_commit(ic, store_id, deployer)
    uploads = ensure_registry_uploads(ic, sheet, sheet_path=sheet_path, project_root=project_root,
                                      store_id=store_id, progress=_progress, dry_run=dry_run)
    _summary_step(4, "Comparing the artifacts with the store (dry run)" if dry_run else "Uploading artifacts")
    ids = {**bindings.conductor, CONDUCTOR_NAMES["backend"]: backend_id}
    doc = normalize(sheet, env, deployer=deployer, ids=ids, uploads=[u for u in uploads if u.get("kind") == "wasm"])
    doc["monitor"] = monitor_principal(doc["monitor"])
    if not dry_run:
        adopt(ic, doc, backend_id, deployer, confirmed)
        # Before the sheet goes out: a run that stops from here on leaves codes that the next one keeps.
        _print_access_codes(minted)
        bindings.access_codes.update({alias: code_checksum(code) for alias, code in (minted or {}).items()})
        bindings.save()
    res = ic.call_update(backend_id, "orchestra_up", json.dumps({**doc, "dry_run": dry_run}), timeout=900)
    if not (isinstance(res, dict) and res.get("ok")):
        raise RuntimeError(f"orchestra_up failed: {res}")
    if dry_run:
        return {"ok": True, "sheet_name": sheet_name, "env": env, "backend_id": backend_id, "plan": res["plan"],
                "store": [{k: u[k] for k in ("path", "action", "sha256")} for u in uploads if u["action"] != "skipped"]}
    _summary_step(5, f"Building {len(res['plan'])} row(s)")
    view = wait_built(ic, backend_id)
    changed = hand_off_conductor(ic, sheet, bindings, deployer, view)
    bindings.save()
    _summary_step(6, "Handed off " + (", ".join(changed) or "nothing") + "; bindings saved")
    summary(f"Monitor: {register_monitor(view, backend_id)}")
    summary(f"Done in {_elapsed()}.")
    _print_ui_url(ic, bindings)
    return {"ok": True, "sheet_name": sheet_name, "env": env, "backend_id": backend_id, "plan": res["plan"],
            "bindings": bindings.to_dict(), "canisters": {c["name"]: c["canister_id"] for c in view["canisters"]}}

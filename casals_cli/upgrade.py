"""casals upgrade — ship a new build to canisters that already exist.

The sheet builds the orchestra once (`casals up`); a release is an operation.
`casals upgrade` uploads the registry row's artifact to the store, then:

  --wasm <family>[@<version>]   authorizes it and upgrades every canister
                                running that family (`canister_upgrade`), or
                                files a baton proposal when the baton controls it;
  --content <namespace>         deploys the bundle to every frontend whose
                                `content` is that namespace (`content_deploy`),
                                and writes its hash into every stand template
                                that names the namespace, so new stands ship it.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from typing import Any

from casals_cli.sheetv2 import (CONDUCTOR_NAMES, WASM_NAMESPACE, iter_canisters, registry_path, store_key, validate,
                                wasm_ref, without_effect)

from casals_cli.bindings import load_bindings, resolve_new_access_codes, resolve_orchestra_refs
from casals_cli.multisig import propose
from casals_cli.registry import ensure_registry_uploads
from casals_cli.up import check_registry
from casals_cli.util import command_line, emit_error, load_json_file, shown
from casals_cli.wasm_store import ensure_commit, revoke_commit
from casals_cli.ic import query_all


def _progress(msg: str) -> None:
    print(shown(msg, lines=True), file=sys.stderr, flush=True)


def _ok(res: Any) -> bool:
    return isinstance(res, dict) and res.get("ok") is True


def _err_text(res: Any) -> str:
    return str((res or {}).get("error") or res) if isinstance(res, dict) else str(res)


def _in_selection(row: dict, stands: list[str], sections: list[str]) -> bool:
    if not stands and not sections:
        return True
    return row.get("stand") in stands or row.get("section") in sections


def _upload_rows(ic, sheet: dict, *, sheet_path: str, project_root: str, store_id: str, deployer: str,
                 wasm_families: set[str], namespaces: set[str], meter=None, env: str = "",
                 allow_unsigned=()) -> dict:
    """Upload just the registry rows a release touches; returns the sheet slice
    with each row's sha256 written back to what the store now holds (what the
    conductor must authorize / sync)."""
    registry = sheet.get("registry") or {}
    slice_ = {**sheet, "registry": {
        **registry,
        "wasms": [e for e in registry.get("wasms") or []
                  if isinstance(e, dict) and (e.get("family") or "").strip() in wasm_families],
        "bundles": [e for e in registry.get("bundles") or []
                    if isinstance(e, dict) and (e.get("path") or "").strip() in namespaces],
    }}
    if not slice_["registry"]["wasms"] and not slice_["registry"]["bundles"]:
        if allow_unsigned:
            raise ValueError(f"--allow-unsigned {', '.join(allow_unsigned)}: this upgrade ships no such row")
        return slice_
    # The rows it ships against their pins, before anything is uploaded (as up does).
    check_registry(slice_, sheet_path, env, project_root, allow_unsigned=allow_unsigned)
    granted = deployer in (ic.read_controllers(store_id) or []) and ensure_commit(ic, store_id, deployer)
    if granted:
        _progress(f"  granted Commit on the wasm store {store_id} to {deployer} for this upload")
    try:
        ensure_registry_uploads(ic, slice_, sheet_path=sheet_path, project_root=project_root, store_id=store_id,
                                progress=_progress, meter=meter)
    finally:
        if granted:
            revoke_commit(ic, store_id, deployer)
    return slice_


def templates_naming(view: dict, ns: str, stands: list[str], sections: list[str]) -> list[dict]:
    """The sections whose stand template ships ``ns`` to a member: they pin its bundle hash (`content_sha256`), so a
    new upload of ``ns`` is shipped to new stands only once the template carries the new hash. Narrowed to
    ``--section``; with ``--stand`` only, none: that run is meant for a few stands."""
    if stands and not sections:
        return []
    return [s for s in view.get("sections") or [] if (not sections or s["name"] in sections)
            and any((m.get("content") or "") == ns for m in ((s.get("template") or {}).get("canisters") or []))]


def sections_not_editable(ic, backend_id: str, principal: str, names: list[str]) -> list[str]:
    """Of ``names``, the sections ``principal`` may not write the template of (section.edit there or on the whole
    orchestra, or a controller of the conductor)."""
    if not names or principal in (ic.read_controllers(backend_id) or []):
        return []
    held = query_all(ic, backend_id, "grant_list").get("grants") or []
    scopes = {g["scope"] for g in held if g.get("principal") == principal
              and {"section.edit", "*"} & set(g.get("permissions") or [])}
    return [n for n in names if not {"orchestra", f"section:{n}"} & scopes]


def repin_templates(ic, backend_id: str, sections: list[dict], ns: str, sha: str) -> list[dict]:
    """Write ``sha`` as the `content_sha256` of every member of these templates that ships ``ns``."""
    rows = []
    for sec in sections:
        template = json.loads(json.dumps(sec["template"]))
        members = [m for m in template.get("canisters") or [] if (m.get("content") or "") == ns]
        if not sha or all(m.get("content_sha256") == sha for m in members):
            rows.append({"content": ns, "canister": f"section {sec['name']}", "result": "skipped",
                         "detail": "its stand template already pins this bundle" if sha else "no bundle hash"})
            continue
        for m in members:
            m["content_sha256"] = sha
        res = ic.call_update(backend_id, "section_set", json.dumps({"section": sec["name"], "template": template}))
        rows.append({"content": ns, "canister": f"section {sec['name']}", "result": "pinned" if _ok(res) else "failed",
                     "detail": f"new stands ship bundle {sha[:12]}" if _ok(res) else _err_text(res)})
    return rows


def _one_line(text: str) -> str:
    """``text`` on one line: a line break or any other character that is not printable is shown escaped (\\n), so
    nothing a template holds starts a line that looks like one of the review's own."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def _full(value: Any) -> str:
    """``value`` whole: text as it is, anything else as JSON. Nothing a controller vouches for is cut short."""
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


REVIEWED_MEMBER_KEYS = ("name", "wasm", "install_arg", "controllers", "config")


def template_sha256(template: dict) -> str:
    """The sha256 of the template as saved (its canonical JSON): the review ends with it."""
    return hashlib.sha256(json.dumps(template, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def template_review(template: dict) -> list[str]:
    """What a controller vouches for when it saves ``template`` as its own, every field in full: the commanders it
    gives on every stand it builds, each member's code, install argument, controllers and config calls (the conductor
    runs those as itself), any other field of a member or of the template, and the template's sha256."""
    lines = []
    for g in template.get("commanders") or []:
        g = g if isinstance(g, dict) else {}
        lines.append(f"commander {g.get('principal')}: {', '.join(map(str, g.get('permissions') or [])) or 'nothing'}"
                     + "".join(f"; {k} {_full(v)}" for k, v in sorted(g.items()) if k not in ("principal", "permissions")))
    for m in template.get("canisters") or []:
        name = m.get("name") if isinstance(m, dict) else "?"
        m = m if isinstance(m, dict) else {"value": m}
        lines.append(f"{name}: {m.get('wasm') or 'no wasm'}"
                     + (f", install argument {_full(m['install_arg'])}" if m.get("install_arg") else ""))
        if m.get("controllers"):
            lines.append(f"{name} controllers: {', '.join(map(str, m['controllers']))}")
        for call in m.get("config") or []:
            call = call if isinstance(call, dict) else {"arg": call}
            lines.append(f"{name} config call: {call.get('canister') or '$this'} {call.get('method')} "
                         f"{_full(call.get('arg', ''))}"
                         + "".join(f"; {k} {_full(v)}" for k, v in sorted(call.items())
                                   if k not in ("canister", "method", "arg")))
        for key in sorted(k for k in m if k not in REVIEWED_MEMBER_KEYS):
            lines.append(f"{name} {key}: {_full(m[key])}")
    for key in sorted(k for k in template if k not in ("commanders", "canisters")):
        lines.append(f"template {key}: {_full(template[key])}")
    lines = [_one_line(line) for line in lines] or ["no commanders and no members"]
    return lines + [f"template sha256 {template_sha256(template)}: what is saved is exactly what is shown"]


def resave_templates(ic, backend_id: str, view: dict, sections: list[str], controllers: list[str],
                     save: list[str] = (), ask=None) -> list[dict]:
    """Save again, unchanged and as the caller, the stand templates written before the conductor kept their writer
    (``template_by`` empty), or those of ``sections``: a controller of the conductor is the writer whose templates
    configure their stands' Batons and give their commanders. Each is shown first (template_review) and saved only when
    ``ask`` (a terminal) says yes, or without one when ``save`` names its section. A template a controller wrote is left
    as it is; one written by anyone else is listed and never saved here: whoever vouches for it writes it with
    section_set."""
    rows = []
    for sec in sorted(view.get("sections") or [], key=lambda s: s["name"]):
        if not sec.get("template") or (sections and sec["name"] not in sections):
            continue
        name, by = sec["name"], sec.get("template_by") or ""
        row = {"canister": f"section {name}"}
        if by:
            if by in controllers:
                rows.append({**row, "result": "skipped", "detail": f"written by {by}, a controller of the conductor"})
            elif sec.get("template_by_controller") == "yes":
                rows.append({**row, "result": "listed", "detail": f"written by {by} while a controller of the conductor, "
                             f"and {by} is no longer one: it still configures its stands' Batons and gives their "
                             "commanders; to withdraw it, save it again as yours (section_set) or delete the section"})
            else:
                rows.append({**row, "result": "listed", "detail": f"written by {by}, not a controller of the conductor: "
                             "not saved here; read it (orchestra_get) and write it with section_set if you vouch for it"})
            continue
        _progress(f"section {name}: its template, from before the conductor kept who wrote it:")
        for line in template_review(sec["template"]):
            _progress(f"    {line}")
        if name not in save and not (ask and ask(f"Save the template of section {name} as yours? [y/N] ")):
            rows.append({**row, "result": "not saved", "detail": "not confirmed" if ask else
                         f"no terminal to ask: pass {command_line('--save-template', name)} once you have read it"})
            continue
        res = ic.call_update(backend_id, "section_set", json.dumps({"section": name, "template": sec["template"]}))
        rows.append({**row, "result": "saved" if _ok(res) else "failed",
                     "detail": "was written by nobody known" if _ok(res) else _err_text(res)})
    return rows


def terminal_ask(question: str) -> bool:
    sys.stderr.write(question)
    sys.stderr.flush()
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def unvouched(view: dict, env: str, backend_id: str) -> list[dict]:
    """The canisters adopted by a conductor that did not keep who adopted them, or by someone not a controller: no
    stand's own until a controller registers them again, so the treasury and the monitor send them no cycles. The
    conductor's own canisters are left out: no stand holds them."""
    infra = {view.get(k) for k in ("canister_id", "store_id", "frontend_id", "multisig_id")} - {None, ""}
    rows = []
    for c in sorted(view.get("canisters") or [], key=lambda c: (c.get("stand", ""), c["name"])):
        if c.get("adopted") and not c.get("vouched") and c.get("canister_id") not in infra:
            again = command_line("casals", "-e", env, "--conductor", backend_id, "register", c.get("stand", ""), c["name"],
                                 c["canister_id"], c.get("kind") or "backend")
            rows.append({"canister": shown(c["name"]), "result": "not vouched",
                         "detail": f"gets no top-ups, and no template's $canister:<name> resolves to it, until a "
                                   f"controller registers it again: {again}"})
    return rows


def run_upgrade(ic, sheet_path: str, env: str, *, wasms: list[str], contents: list[str],
                stands: list[str], sections: list[str], conductor_override: str | None = None,
                project_root: str, yes: bool = False, meter=None, templates: bool = False,
                save_templates: list[str] = (), ask=None, allow_unsigned=()) -> dict:
    sheet = resolve_orchestra_refs(ic, load_json_file(sheet_path), env)
    sheet, _ = resolve_new_access_codes(ic, sheet, env, conductor_override=conductor_override)
    errors = validate(sheet, env)
    if errors:
        raise RuntimeError("sheet validation failed:\n  " + "\n  ".join(errors))
    for warning in without_effect(sheet):
        _progress(warning)
    if not wasms and not contents and not templates:
        raise RuntimeError("nothing to ship: pass --wasm <family>[@version] and/or --content <namespace>, or "
                           "--templates")
    sheet_name = str(sheet.get("name") or "")
    bindings = load_bindings(sheet_name, env)
    backend_id = conductor_override or (bindings.casals_backend_id if bindings else "")
    if not backend_id:
        raise RuntimeError(f"no conductor bindings for {sheet_name}/{env}; run casals up first or pass --conductor")
    store_id = (bindings.conductor.get(CONDUCTOR_NAMES["store"], "") if bindings else "")
    if not store_id:
        raise RuntimeError("no casals-store store id in the bindings")
    deployer = ic.deployer_principal()

    # the registry rows behind each requested artifact
    registry_rows: dict[str, dict[str, dict]] = {}  # family → version → row
    for e in (sheet.get("registry") or {}).get("wasms") or []:
        if isinstance(e, dict) and (e.get("family") or "").strip():
            registry_rows.setdefault(e["family"].strip(), {})[(e.get("version") or "").strip()] = e
    wanted: list[tuple[str, str | None]] = []
    for ref in wasms:
        family, version = wasm_ref(ref)
        if family not in registry_rows or (version and version not in registry_rows[family]):
            raise RuntimeError(f"--wasm {ref}: no registry.wasms row for it in {sheet_path}")
        wanted.append((family, version))
    bundles = {(e.get("path") or "").strip(): e for e in (sheet.get("registry") or {}).get("bundles") or []
               if isinstance(e, dict)}
    for ns in contents:
        if ns not in bundles:
            raise RuntimeError(f"--content {ns}: no registry.bundles row for it in {sheet_path}")

    view = query_all(ic, backend_id, "orchestra_get")
    if not _ok(view):
        raise RuntimeError(f"orchestra_get failed: {view}")
    if templates and not wasms and not contents:
        controllers = ic.read_controllers(backend_id) or []
        if deployer not in controllers:
            raise RuntimeError(f"--templates: {deployer} is not a controller of the conductor {backend_id}, so the "
                               "templates it saves would configure no Baton: run it as a controller")
        if ask is None and sys.stdin.isatty():
            ask = terminal_ask
        rows = resave_templates(ic, backend_id, view, sections, controllers, list(save_templates), ask) \
            + unvouched(view, env, backend_id)
        for row in rows:
            _progress(f"  {row['result']:9} {row['canister']}: {row['detail']}")
        failed = [r for r in rows if r["result"] in ("failed", "not saved")]
        return {"ok": not failed, "sheet_name": sheet_name, "env": env, "backend_id": backend_id, "rows": rows,
                **({"error": f"{len(failed)} section(s) failed or not saved"} if failed else {})}
    # Before anything is uploaded: every stand template that pins one of these bundles is written again.
    templates = {ns: templates_naming(view, ns, stands, sections) for ns in contents}
    refused = sections_not_editable(ic, backend_id, deployer, sorted({s["name"] for ss in templates.values() for s in ss}))
    if refused:
        raise RuntimeError(
            f"the stand templates of section(s) {', '.join(refused)} ship {', '.join(contents)}, and {deployer} may "
            "not write them (section.edit). Nothing was uploaded. Run this as someone who may, or have them call "
            "section_set {section, template} with the member's content_sha256 set to the new bundle hash after the "
            "upload (`casals bundle <source> --verify` prints it)")

    # 1. the artifacts are in the store (each row's sha256 written back into `sheet`)
    _progress("upgrade: store upload")
    _upload_rows(ic, sheet, sheet_path=sheet_path, project_root=project_root, store_id=store_id, deployer=deployer,
                 wasm_families={f for f, _v in wanted}, namespaces=set(contents), meter=meter, env=env,
                 allow_unsigned=allow_unsigned)
    canisters = {c["name"]: c for c in view["canisters"] if c.get("canister_id") and _in_selection(c, stands, sections)}
    rows: list[dict] = []
    for family, version in wanted:
        target = version or max(registry_rows[family],
                                key=lambda v: [(1, int(p), "") if p.isdigit() else (0, 0, p) for p in v.split(".")])
        entry = registry_rows[family][target]
        key, sha = f"{family}@{target}", (entry.get("sha256") or "").strip().lower()
        res = ic.call_update(backend_id, "wasm_authorize", json.dumps({
            "key": key, "path": store_key(WASM_NAMESPACE, registry_path(family, target)), "sha256": sha,
            "type": entry.get("wasm_type", ""), "memory_keep": "true" if entry.get("memory_keep") else ""}))
        if not _ok(res):
            raise RuntimeError(f"wasm_authorize {key}: {_err_text(res)}")
        path = store_key(WASM_NAMESPACE, registry_path(family, target))
        multisig_id = view.get("multisig_id", "")
        if family == wasm_ref(((sheet.get("conductor") or {}).get("backend") or {}).get("wasm") or "")[0]:
            rows.append(_upgrade_via_multisig(ic, backend_id, CONDUCTOR_NAMES["backend"], multisig_id, store_id,
                                              key, path, sha))
            _progress(f"  {rows[-1]['result']:9} {rows[-1]['canister']}: {rows[-1]['detail']}")
            continue
        targets = [c for c in canisters.values() if wasm_ref(c.get("wasm") or "")[0] == family]
        if not targets:
            rows.append({"wasm": family, "canister": "-", "result": "skipped", "detail": "no canister runs this family"})
        batons: dict[str, list[dict]] = {}
        stand_batons = {c["stand"]: c["canister_id"] for c in view["canisters"]
                        if c.get("canister_id") and (c.get("wasm") or "").startswith("orchestration-baton@")}
        for c in sorted(targets, key=lambda t: (t["section"], t["stand"], t["name"])):
            row = _ship_wasm(ic, backend_id, c, key, sha)
            if row is None:
                controllers = ic.read_controllers(c["canister_id"]) or []
                if multisig_id in controllers and stand_batons.get(c["stand"]) not in controllers:
                    row = _upgrade_via_multisig(ic, c["canister_id"], c["name"], multisig_id, store_id, key, path,
                                                sha, memory_keep=bool(entry.get("memory_keep")))
                    if row["result"] == "upgraded" and c["canister_id"] == stand_batons.get(c["stand"]):
                        ic.call_update(backend_id, "baton_sync", json.dumps({"stand": c["stand"]}))
                else:
                    batons.setdefault(c["stand"], []).append(c)
                    continue
            rows.append(row)
            _progress(f"  {row['result']:9} {c['name']}: {row['detail']}")
        for stand, members in batons.items():
            for row in _propose(ic, backend_id, stand, members, key):
                rows.append(row)
                _progress(f"  {row['result']:9} {row['canister']}: {row['detail']}")
    for ns in contents:
        store_hash = (bundles[ns].get("sha256") or "").strip().lower()
        declared = {name for _sec, _st, name, spec in iter_canisters(sheet) if (spec.get("content") or "") == ns}
        targets = [c for c in canisters.values() if (c.get("content") or "") == ns or c["name"] in declared]
        if not targets:
            rows.append({"content": ns, "canister": "-", "result": "skipped", "detail": "no frontend serves this content"})
        for c in sorted(targets, key=lambda t: t["name"]):
            rows.append(_ship_content(ic, backend_id, c["name"], ns, store_hash))
            _progress(f"  {rows[-1]['result']:9} {c['name']}: {rows[-1]['detail']}")
        for row in repin_templates(ic, backend_id, templates[ns], ns, store_hash):
            rows.append(row)
            _progress(f"  {row['result']:9} {row['canister']}: {row['detail']}")

    failed = [r for r in rows if r["result"] == "failed"]
    return {"ok": not failed, "sheet_name": sheet_name, "env": env, "backend_id": backend_id,
            "rows": rows,
            **({"error": f"{len(failed)} canister(s) failed"} if failed else {})}


def _ship_wasm(ic, backend_id: str, c: dict, key: str, sha: str) -> dict | None:
    """Upgrade directly, or return None when only the stand's baton can."""
    row = {"wasm": key, "canister": c["name"]}
    if (ic.read_module_hash(c["canister_id"]) or "").lower() == sha:
        return {**row, "result": "skipped", "detail": "already at this hash"}
    if backend_id not in (ic.read_controllers(c["canister_id"]) or []):
        return None
    res = ic.call_update(backend_id, "canister_upgrade", json.dumps({"canister": c["name"], "wasm": key}), timeout=1800)
    return {**row, "result": "upgraded" if _ok(res) else "failed", "detail": sha[:12] + "…" if _ok(res) else _err_text(res)}


def _propose(ic, backend_id: str, stand: str, members: list[dict], key: str) -> list[dict]:
    """One baton action per stand: the baton runs one action at a time."""
    res = ic.call_update(backend_id, "baton_propose_upgrade", json.dumps(
        {"stand": stand, "targets": [{"canister": c["name"], "wasm": key} for c in members]}), timeout=900)
    if not _ok(res):
        busy = "in progress" in _err_text(res).lower()
        return [{"wasm": key, "canister": c["name"], "result": "deferred" if busy else "failed",
                 "detail": _err_text(res)} for c in members]
    return [{"wasm": key, "canister": c["name"], "result": "pending",
             "detail": f"baton {res['baton']} action {res['action_id']}",
             "action_id": res["action_id"], "baton_id": res["baton_id"]} for c in members]


def _upgrade_via_multisig(ic, canister_id: str, name: str, multisig_id: str, store_id: str, key: str, path: str,
                          sha: str, memory_keep: bool = False) -> dict:
    """For canisters the conductor cannot upgrade (itself, a stand's baton): the multisig installs the module
    from the store."""
    row = {"wasm": key, "canister": name}
    if (ic.read_module_hash(canister_id) or "").lower() == sha:
        return {**row, "result": "skipped", "detail": "already at this hash"}
    if not multisig_id or not sha:
        return {**row, "result": "failed", "detail": "needs the orchestra's multisig and a pinned sha256"}
    digest = "".join(f"\\{sha[i:i + 2]}" for i in range(0, len(sha), 2))
    action = (f'variant {{ UpgradeCanister = record {{ canister_id = principal "{canister_id}"; '
              f'store = principal "{store_id}"; key = "{path}"; sha256 = blob "{digest}"; '
              f'arg = blob "DIDL\\00\\00"; wasm_memory_keep = {"true" if memory_keep else "false"} }} }}')
    try:
        pid, status = propose(ic, multisig_id, action)
    except Exception as exc:
        return {**row, "result": "failed", "detail": str(exc)[:300]}
    done = status == "executed" and (ic.read_module_hash(canister_id) or "").lower() == sha
    return {**row, "result": "upgraded" if done else "pending" if status == "pending" else "failed",
            "detail": f"multisig proposal #{pid} {status}"}


def _ship_content(ic, backend_id: str, name: str, ns: str, store_hash: str) -> dict:
    row = {"content": ns, "canister": name}
    res = ic.call_update(backend_id, "content_deploy", json.dumps(
        {"canister": name, "namespace": ns, **({"bundle_sha256": store_hash} if store_hash else {})}), timeout=900)
    while _ok(res) and res.get("status") == "running":
        time.sleep(3)
        status = ic.query(backend_id, "content_status", "{}")
        res = {"ok": True, **next(d for d in status["deploys"] if d["canister"] == name)}
    if not _ok(res) or res.get("status") == "failed":
        return {**row, "result": "failed", "detail": res.get("error") or _err_text(res)}
    return {**row, "result": "synced", "detail": f"bundle {store_hash[:12] or 'as stored'}"}


def cmd_upgrade(ic, args, project_root: str) -> None:
    result = run_upgrade(
        ic, args.sheet, args.env,
        wasms=list(getattr(args, "wasm", None) or []),
        contents=list(getattr(args, "content", None) or []),
        stands=list(getattr(args, "stand", None) or []),
        sections=list(getattr(args, "section", None) or []),
        conductor_override=getattr(args, "conductor", None),
        project_root=project_root,
        yes=bool(getattr(args, "yes", False)),
        templates=bool(getattr(args, "templates", False)),
        save_templates=list(getattr(args, "save_template", None) or []),
        allow_unsigned=list(getattr(args, "allow_unsigned", None) or []),
    )
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        for r in result["rows"]:
            what = r.get("wasm") or r.get("content") or ""
            print(f"{shown(r['result']):9} {shown(what):40} {shown(r['canister']):30} {shown(r.get('detail') or '')}")
    if not result["ok"]:
        emit_error(result.get("error") or "upgrade failed", rows=result["rows"])

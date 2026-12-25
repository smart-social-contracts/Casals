"""Upgrade a Casals 0.6 conductor holding staging's data to this branch, on PocketIC, and check it keeps that data.

    python3 tests/migration/from_0_6.py --old <0.6 wasm> --seed <0.6 wasm with __shell__> --new <this branch's wasm>

1. Install the seed build (0.6's code and models, plus Basilisk's controller shell) and fill it through 0.6's own
   methods with the values staging's conductor lcbqk held (tests/migration/lcbqk-0.6.json), plus one of each kind
   of row lcbqk has none of (an alias, a section commander, a stand commander with calls, an unclaimed access-code
   slot, cycle policies, tags, a snapshot id, a verified notification address, a currency, a subnet whitelist,
   stand members, a free pool canister). The shell sets only what 0.6 writes after calls to other canisters or has no method for (install
   status, module hashes, controllers, built stands, the subnet whitelist, members) and pads the event log to
   lcbqk's 280 events.
2. Upgrade in place to the 0.6 module itself (ed476acc, the one lcbqk and g7h7d run) and read it through its API.
3. Upgrade to this branch, and once more while it is carrying the events over; compare every carried field, value by value, with what docs/migrations/0.6.md says it
   becomes. Then act on the carried data: grants used for real, canister_set, a claimed access code.
4. Downgrade in place to 0.6 and check that it reads exactly what it read before the upgrade.
5. Upgrade again and check the conductor is the one step 3 left, without a row twice.

Exits 1 and names each failed check when anything differs.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from pic import CONTROLLER, Conductor, principal  # noqa: E402

FIXTURE = json.loads((Path(__file__).parent / "lcbqk-0.6.json").read_text())
MODULE_06 = "ed476acc2a873dc72121f8a77fd5d4ef8ef7e9d26e648d1c436c4930396b7946"
EVENTS = FIXTURE["counts"]["events"]
ADMIN = FIXTURE["notification"]["principal"]
SECTION_COMMANDER = principal("demo-section-commander")
STAND_COMMANDER = principal("motoko-stand-commander")
STRANGER = principal("not-a-commander")
CLAIMER = principal("claims-the-rust-code")
CODE = "rust-stand-code-for-the-migration-test"
SLOT = "sha256:" + hashlib.sha256(CODE.encode()).hexdigest()
SNAPSHOT = "0000000000000000000000000111054601"
SUBNET = "pzp6e-ekpqk-3c5x7-2h6so-njoeq-mt45d-h3h6c-q3mxf-vpeq5-fk5o7-yae"
CURRENCY = "CHF"
MEMBERS = ["motoko-extra"]
FREE = "aaaaa-aaaaa-aaaaa-aaaaa-free-pool-canister"  # a 0.6 pool canister out of service
TC = 10**12
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(got, sort_keys=True)[:600]}\n  want: {json.dumps(want, sort_keys=True)[:600]}")


def ok(reply, what):
    if not (isinstance(reply, dict) and reply.get("ok", reply.get("success", True)) is not False
            and "error" not in reply):
        raise SystemExit(f"{what}: {reply}")
    return reply


# ── 0.6 ──────────────────────────────────────────────────────────────────────────────────────────────────────────


def seed(c):
    s = FIXTURE["settings"]
    ok(c.text("set_sheet", json.dumps({"sheet": FIXTURE["sheet"], "env": FIXTURE["env"]})), "set_sheet")
    ok(c.text("bind_conductor", json.dumps({"bindings": {**FIXTURE["bindings"], "casals-backend": c.id.to_str()}})),
       "bind_conductor")
    ok(c.text("set_settings", json.dumps({k: s[k] for k in (
        "orchestra_name", "orchestra_description", "wasm_store_canister_id", "casals_frontend_canister_id",
        "delegated_destroy_principals", "monitor_enabled", "monitor_principal", "monitor_service_url",
        "default_min_cycles", "default_topup_cycles", "treasury_reserve", "create_cycles", "cycles_autopilot",
        "cycles_check_interval_secs", "cycles_icp_autoconvert", "cycles_sampling", "cycles_sample_interval_secs",
        "display_currency")})), "set_settings")
    for sec in FIXTURE["sections"]:
        for cmd in sec["commanders"]:
            ok(c.text("set_commander", json.dumps({"section": sec["name"], "commander_principal": cmd["principal"],
                                                   "permissions": cmd["permissions"]})), "set_commander")
    for w in FIXTURE["wasms"]:
        ok(c.text("add_authorized_wasm", json.dumps(w)), f"add_authorized_wasm {w['key']}")
    # What lcbqk has none of.
    ok(c.text("set_principal_alias", json.dumps({"principal": ADMIN, "name": "admin", "description": "staging admin"})),
       "alias")
    ok(c.text("set_commander", json.dumps({"section": "Demo", "commander_principal": SECTION_COMMANDER,
                                           "permissions": "canister.deploy,canister.tag"})), "section commander")
    ok(c.text("set_commander", json.dumps({"stand": "Motoko", "commander_principal": STAND_COMMANDER,
                                           "permissions": "canister.call"})), "stand commander")
    ok(c.text("set_canister_calls", json.dumps({"stand": "Motoko", "commander_principal": STAND_COMMANDER,
                                                "calls": [{"canister": FIXTURE["bindings"]["motoko-backend"],
                                                           "method": "greet"}]})),
       "calls")
    ok(c.text("set_commander", json.dumps({"stand": "Rust", "commander_principal": SLOT,
                                           "permissions": "canister.snapshot,canister.revert"})), "slot")
    ok(c.text("set_cycle_policy", json.dumps({"section": "Demo", "min_cycles": TC // 4, "topup_cycles": TC // 2})), "p1")
    ok(c.text("set_cycle_policy", json.dumps({"stand": "Python", "min_cycles": TC // 5})), "p2")
    ok(c.text("set_cycle_policy", json.dumps({"canister": "website", "min_cycles": 3 * TC // 10,
                                              "topup_cycles": 6 * TC // 10})), "p3")
    ok(c.text("set_canister_tags", json.dumps({"canister": "motoko-backend", "tags": ["demo", "motoko"]})), "tags")
    ok(c.text("set_settings", json.dumps({"display_currency": CURRENCY})), "currency")
    ok(c.text("set_my_settings", json.dumps({"notification_email": FIXTURE["notification"]["email"]}), sender=ADMIN),
       "email")
    rows = {cn["name"]: cn for sec in FIXTURE["sections"] for st in sec["stands"] for cn in st["canisters"]}
    built = [st["name"] for sec in FIXTURE["sections"] for st in sec["stands"] if st["built"]]
    out = c.text("__shell__", f"""
import json
from models import Canister, Stand, UserSettings
from audit import _append_event
rows = json.loads({json.dumps(json.dumps(rows))})
for name, r in rows.items():
    cn = Canister[name]
    cn.status, cn.wasm_key, cn.wasm_hash, cn.adopted = r["status"], r["wasm_key"], r["wasm_hash"], r["adopted"]
    cn.ic_controllers = json.dumps(r["controllers"]) if r["controllers"] else ""
Canister["website"].snapshot_id = {SNAPSHOT!r}
Stand["Motoko"].members_json = json.dumps({MEMBERS!r})
from models import Settings
Settings.load_some(1, 1)[0].subnet_whitelist_json = json.dumps([{SUBNET!r}])
from models import PooledCanister
PooledCanister(canister_id={FREE!r}, status="free", canister_name="")
for name in {built!r}:
    Stand[name].built_at = 1791205456
UserSettings[{ADMIN!r}].notification_email_verified = True
from models import OrchestrationEvent
n = OrchestrationEvent.count()
kinds = ["canister_created", "upgraded", "settings_changed", "top_up", "content_deployed"]
for i in range(n, {EVENTS}):
    cid = list(rows.values())[i % len(rows)]["canister_id"]
    _append_event(kinds[i % len(kinds)], cid, {{"n": i, "wasm_key": "certified-assets@0.3.0"}})
print(OrchestrationEvent.count())
""")
    if str(out).strip() != str(EVENTS):
        raise SystemExit(f"seeding the 0.6 rows: {out}")


def view06(c):
    """What 0.6 shows of its data, through its own methods."""
    settings = c.text("get_settings", None, query=True)
    for volatile in ("fx_micro_per_tcycle", "fx_updated", "fx_error", "ledger_account_id"):
        settings.pop(volatile, None)
    return {"tree": c.text("get_tree", None, query=True), "settings": settings,
            "wasms": c.text("list_authorized_wasms", "{}", query=True),
            "events": c.text("get_events", json.dumps({"take": 2000}), query=True),
            "aliases": c.text("list_principal_aliases", None, query=True),
            "sheet": c.text("export_sheet", None, query=True),
            "recipients": c.text("list_notification_recipients", None, query=True)}


# ── this branch ──────────────────────────────────────────────────────────────────────────────────────────────────


def export(c, sender=CONTROLLER):
    """orchestra_export, every page merged."""
    out, args = None, {}
    while True:
        page = ok(c.run("orchestra_export", args, sender, query=True), "orchestra_export")
        if out is None:
            out = page
        else:
            for key in ("wasms", "grants", "sections"):
                out[key] += page[key]
        args = {f"{k}_from": v for k, v in page["next"].items()}
        if not any(page["next"].values()):
            break
    by_name = {}
    for sec in out["sections"]:
        merged = by_name.setdefault(sec["name"], {**sec, "stands": []})
        merged["stands"] += sec["stands"]
    out["sections"] = list(by_name.values())
    out.pop("next")
    return out


def events(c):
    return ok(c.run("orchestra_events", {"take": 2000}, query=True), "orchestra_events")["events"]


def migrate(c, cut_with=None):
    """Wait until nothing is pending. With ``cut_with``: upgrade to that wasm once some events are copied and some
    are not, as an upgrade landing mid-migration would, and check the run starts again without copying twice."""
    for _ in range(200):
        c.wait(seconds=1, ticks=1)
        state = ok(c.run("migration_get", {}, query=True), "migration_get")
        if cut_with and state["table"] == "OrchestrationEvent" and 1 < (state["next_id"] or 0) <= EVENTS:
            check("events copied before the cut", sum(1 for e in events(c) if "v06" in (e["payload"] or {})),
                  state["next_id"] - 1)
            check("an upgrade in the middle of the migration", c.install(cut_with, "upgrade"), "")
            cut_with = None
            continue
        if not state["pending"]:
            check("the migration was cut", cut_with, None)
            return state
    raise SystemExit(f"the migration did not finish: {state}")


def expected_canister(c, name, row, stand):
    """docs/migrations/0.6.md, the Canister table."""
    sheet = {s["name"]: s for sec in FIXTURE["sheet"]["sections"] for st in sec["stands"] for s in st["canisters"]}
    spec = sheet.get(name, {})
    files = {k: v.replace("$stand.backend", f"$canister:{stand.lower()}-backend")
             .replace("$stand.baton", f"$canister:{stand.lower()}-baton") for k, v in (spec.get("files") or {}).items()}
    top = (spec.get("install_arg") or {}).get("top_commander")
    return {
        "name": name, "canister_id": c.id.to_str() if name == "casals-backend" else FIXTURE["bindings"][name],
        "kind": row["kind"], "wasm": row["wasm_key"] if "@" in row["wasm_key"] else "", "status": row["status"],
        "adopted": row["adopted"], "public": False, "content": spec.get("content", ""), "files": files,
        "install_arg": f'(record {{ top_commander = principal "{top}" }})' if top else None,
        "controllers": row["controllers"], "config": [],
        "policy": {"min": 3 * TC // 10, "topup": 6 * TC // 10} if name == "website" else {},
        "tags": ["demo", "motoko"] if name == "motoko-backend" else [],
    }


def expected(c):
    s = FIXTURE["settings"]
    sections = []
    for sec in FIXTURE["sections"]:
        stands = []
        for st in sec["stands"]:
            stands.append({"name": st["name"], "description": st["description"],
                           "policy": {"min": TC // 5} if st["name"] == "Python" else {}, "subnet": "",

                           "canisters": [expected_canister(c, cn["name"], cn, st["name"]) for cn in st["canisters"]]})
        sections.append({"name": sec["name"], "description": sec["description"], "template": None, "subnet": "",
                         "policy": {"min": TC // 4, "topup": TC // 2} if sec["name"] == "Demo" else {},
                         "stands": stands})
    grants = [{"scope": "orchestra", "principal": cmd["principal"], "permissions": ["*"], "calls": []}
              for cmd in FIXTURE["sections"][0]["commanders"]]
    # 0.6 keys whose key here allows more (canister.tag is all of canister.config, canister.snapshot and canister.revert
    # all of canister.lifecycle) are not carried, and the migrated event names them (WIDER in src/migrate06.py).
    grants += [{"scope": "section:Demo", "principal": SECTION_COMMANDER, "permissions": ["canister.deploy"], "calls": []},
               {"scope": "stand:Motoko", "principal": STAND_COMMANDER, "permissions": ["canister.call"],
                "calls": [{"canister_id": FIXTURE["bindings"]["motoko-backend"], "method": "greet"}]},
               {"scope": "stand:Rust", "principal": SLOT, "permissions": [], "calls": []}]
    return {
        "name": s["orchestra_name"], "description": s["orchestra_description"], "env": FIXTURE["env"], "network": "ic",
        "vars": {"$deployer": CONTROLLER, "$self": c.id.to_str()}, "deployer": CONTROLLER,
        "store_id": s["wasm_store_canister_id"], "frontend_id": s["casals_frontend_canister_id"],
        "multisig_id": FIXTURE["bindings"]["multisig"], "reserve": s["treasury_reserve"],
        "policy": {"min": s["default_min_cycles"], "topup": s["default_topup_cycles"], "create": s["create_cycles"]},
        "currency": CURRENCY, "subnets": [SUBNET],
        "monitor": {"principal": s["monitor_principal"], "url": s["monitor_service_url"]}, "log_viewer": "",
        "snapshots_keep": 2,
        "wasms": [{"key": w["key"], "path": f"/wasm/{w['registry_path']}", "sha256": w["wasm_hash"], "kind": w["kind"],
                   "type": w["wasm_type"], "memory_keep": w["memory_keep"]} for w in FIXTURE["wasms"]],
        "grants": grants, "sections": sections,
    }


def compare(c, got):
    view = ok(c.run("orchestra_get", {"count": 100}, query=True), "orchestra_get")
    check("snapshot ids", {cn["name"]: cn["snapshot"] for cn in view["canisters"] if cn["snapshot"]},
          {"website": SNAPSHOT})
    check("stand members", {st["name"]: st["members"] for st in view["stands"] if st["members"]},
          {"Motoko": MEMBERS})
    want = expected(c)
    for key, value in want.items():
        if key in ("wasms", "grants", "sections"):
            continue
        check(f"orchestra.{key}", got.get(key), value)
    check("orchestra.built_at is set", got.get("built_at", 0) > 0, True)
    check("wasm keys", sorted(w["key"] for w in got["wasms"]), sorted(w["key"] for w in want["wasms"]))
    have = {w["key"]: w for w in got["wasms"]}
    for w in want["wasms"]:
        check(f"wasm {w['key']}", have.get(w["key"]), w)
    key = lambda g: (g["scope"], g["principal"])  # noqa: E731
    check("grant keys", sorted(key(g) for g in got["grants"]), sorted(key(g) for g in want["grants"]))
    have = {key(g): g for g in got["grants"]}
    for g in want["grants"]:
        check(f"grant {key(g)}", have.get(key(g)), {**g, "principal": g["principal"]})
    check("section names", sorted(s["name"] for s in got["sections"]), sorted(s["name"] for s in want["sections"]))
    secs = {s["name"]: s for s in got["sections"]}
    for sec in want["sections"]:
        g = secs.get(sec["name"], {"stands": []})
        for k in ("description", "template", "subnet", "policy"):
            check(f"section {sec['name']}.{k}", g.get(k), sec[k])
        stands = {st["name"]: st for st in g["stands"]}
        check(f"section {sec['name']} stands", sorted(stands), sorted(st["name"] for st in sec["stands"]))
        for st in sec["stands"]:
            gs = stands.get(st["name"], {"canisters": []})
            for k in ("description", "policy", "subnet"):
                check(f"stand {st['name']}.{k}", gs.get(k), st[k])
            cans = {cn["name"]: cn for cn in gs["canisters"]}
            check(f"stand {st['name']} canisters", sorted(cans), sorted(cn["name"] for cn in st["canisters"]))
            for cn in st["canisters"]:
                gc = cans.get(cn["name"], {})
                for k, v in cn.items():
                    check(f"canister {cn['name']}.{k}", gc.get(k), v)


def compare_events(before06, got):
    """Every 0.6 event, in 0.6's order, as an Event carrying its 0.6 row id under payload "v06"."""
    old = sorted(before06["events"], key=lambda e: e["idx"])
    carried = sorted((e for e in got if isinstance(e["payload"], dict) and "v06" in e["payload"]),
                     key=lambda e: e["payload"]["v06"])
    check("events carried", len(carried), EVENTS)
    check("events carried once", len({e["payload"]["v06"] for e in carried}), len(carried))
    for e, m in zip(old, carried):
        payload = {k: v for k, v in m["payload"].items() if k != "v06"}
        check(f"event {e['idx']}", [m["type"], m["caller"], m["canister_id"], m["ts"], payload],
              [e["btype"], e["caller"], e["canister_id"], e["timestamp_secs"], e["payload"]])


def act(c):
    """Use what was carried: grants, a claim, canister_set and the views of a scoped reader."""
    check("admin reads the whole orchestra", c.run("orchestra_get", {}, ADMIN, query=True).get("scoped"), False)
    check("admin canister_set on a carried canister", c.run("canister_set", {"canister": "website", "tags": ["site"]},
                                                           ADMIN).get("ok"), True)
    check("a stranger cannot", c.run("canister_set", {"canister": "website", "tags": []}, STRANGER).get("ok"), False)
    check("section commander, without the 0.6 tag key, sets no tags", c.run(
        "canister_set", {"canister": "motoko-backend", "tags": ["x"]}, SECTION_COMMANDER).get("ok"), False)
    check("section commander deploys in its section", "needs" not in str(c.run(
        "canister_upgrade", {"canister": "motoko-backend", "wasm": "nothing@0"}, SECTION_COMMANDER).get("error")), True)
    check("section commander outside it", c.run("canister_set", {"canister": "website", "tags": []},
                                                 SECTION_COMMANDER).get("ok"), False)
    scoped = c.run("orchestra_get", {}, SECTION_COMMANDER, query=True)
    check("section commander's view", sorted(cn["stand"] for cn in scoped.get("canisters", [])),
          ["Motoko"] * 3 + ["Python"] * 3 + ["Rust"] * 3)
    check("unclaimed code claims its stand", c.run("grant_claim", {"code": CODE}, CLAIMER).get("claimed"),
          ["stand:Rust"])
    check("claimer holds what the 0.6 slot carried: nothing wider", sorted(c.run(
        "grant_list", {}, CLAIMER, query=True).get("grants", [{}])[0].get("permissions", [])), [])
    check("the monitor reads", c.run("orchestra_get", {}, FIXTURE["settings"]["monitor_principal"], query=True)
          .get("ok"), True)
    check("contacts carried", c.run("orchestra_get", {}, ADMIN, query=True).get("email"),
          FIXTURE["notification"]["email"])
    check("aliases carried", c.run("orchestra_get", {}, ADMIN, query=True).get("aliases"), {ADMIN: "admin"})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True)
    p.add_argument("--seed", required=True)
    p.add_argument("--new", required=True)
    a = p.parse_args()
    check("the 0.6 wasm is lcbqk's and g7h7d's module", hashlib.sha256(Path(a.old).read_bytes()).hexdigest(), MODULE_06)
    c = Conductor()
    check("install the 0.6 seed build", c.install(a.seed, "install"), "")
    seed(c)
    check("upgrade to 0.6 itself", c.install(a.old, "upgrade"), "")
    before = view06(c)
    check("0.6 counts", {k: v for k, v in c.text("get_status", None, query=True).items() if k in FIXTURE["counts"]},
          {**FIXTURE["counts"], "authorized_wasms": len(FIXTURE["wasms"])})

    check("upgrade to this branch", c.install(a.new, "upgrade"), "")
    state = migrate(c, cut_with=a.new)
    got = export(c)
    compare(c, got)
    compare_events(before, events(c))
    migrated = [e for e in events(c) if e["type"] == "migrated"]
    check("one migrated event", len(migrated), 1)
    check("what the migrated event reports", {k: v for k, v in (migrated[0]["payload"] if migrated else {}).items()
                                             if k != "instructions"},
          {"from": "0.6", "events": EVENTS, "wasms": len(FIXTURE["wasms"]), "grants": 5, "templates_not_carried": [],
           "pool_not_carried": [FREE], "permissions_not_carried": [
               {"scope": "section:Demo", "principal": SECTION_COMMANDER, "keys": ["canister.tag"]},
               # The event names the slot it did not carry in full as sha256:hidden; its grant row keeps the checksum.
               {"scope": "stand:Rust", "principal": "sha256:hidden", "keys": ["canister.revert", "canister.snapshot"]}]})
    print("instructions per batch:", (migrated[0]["payload"].get("instructions") if migrated else state))
    act(c)
    after_act, events_after_act = export(c), events(c)

    check("downgrade to 0.6 in place", c.install(a.old, "upgrade"), "")
    rolled = view06(c)
    for key in before:
        check(f"0.6 after the downgrade: {key}", rolled[key], before[key])

    check("upgrade to this branch again", c.install(a.new, "upgrade"), "")
    again = migrate(c)
    check("nothing left to carry", again["pending"], False)
    check("the second upgrade changes nothing", export(c), after_act)
    check("no event twice", events(c), events_after_act)

    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

"""migrate06 on rows stored the way Casals 0.6 stores them. tests/migration/from_0_6.py runs the real 0.6 build."""

import json

import fake_chain
import migrate06
import rounds
from fake_chain import run_timers
from ic_python_db import Database
from kit import call
from model import Canister, Event, Grant, Section, Stand, Wasm, each, orchestra

SHEET = {
    "environments": {"staging": {"network": "ic", "principals": {"ops": "ops-principal"}, "domain": "x.org"}},
    "sections": [{"name": "Demo", "stands": [{"name": "Motoko", "canisters": [
        {"name": "motoko-baton", "kind": "backend", "install_arg": {"top_commander": "$self"}},
        {"name": "motoko-backend", "kind": "backend"}, {"name": "elsewhere", "content": "not here"},
        {"name": "motoko-frontend", "kind": "frontend", "content": "hello",
         "files": {"/canister_ids.js": "b='$stand.backend' t='$stand.baton' m='$multisig' o='$principal:ops' "
                                       "d='$env.domain' s='$self' u='$stand.nothing'"}}]}]}],
}


WRITTEN = {"policy", "members", "wasm", "snapshot", "controllers", "tags", "content", "files", "install_arg"}


def raw(type_name, *rows, start=1):
    """Rows of a 0.6 table, stored as 0.6 stores them: ids from ``start``, a ``<type>_id`` and ``<type>_count``."""
    db = Database.get_instance()
    for i, data in enumerate(rows, start):
        db.save(type_name, str(i), data)
    db.save("_system", f"{type_name}_id", str(start + len(rows) - 1))
    db.save("_system", f"{type_name}_count", str(len(rows)))


def extend(row, **fields06):
    """A row both versions share, with the fields only 0.6 has."""
    db = Database.get_instance()
    db.save(row._type, row._id, {**db.load(row._type, row._id), **fields06})


def conductor06(events=3):
    db = Database.get_instance()
    raw("Settings", {"key": "singleton", "orchestra_name": "casals", "orchestra_description": "Casals Demo",
                     "wasm_store_canister_id": "store-id", "casals_frontend_canister_id": "front-id",
                     "treasury_reserve": 5, "default_min_cycles": 7, "default_topup_cycles": 0, "create_cycles": 9,
                     "display_currency": "CHF", "subnet_whitelist_json": '["sub"]', "monitor_enabled": 1,
                     "monitor_principal": "mon", "monitor_service_url": "https://m.org/v1/x/"})
    db.save("Settings_key_alias", "singleton", "1")
    raw("SheetDocument", {"key": "singleton", "sheet_json": json.dumps(SHEET), "env": "staging", "deployer": "dep"})
    raw("AuthorizedWasm", {"key": "orchestration-baton@1.6.0", "registry_namespace": "wasm",
                           "registry_path": "orchestration-baton@1.6.0.wasm.gz", "wasm_hash": "h1", "kind": "backend",
                           "wasm_type": "basilisk", "memory_keep": ""},
        {"key": "hello@1", "registry_namespace": "", "registry_path": "/hello@1.wasm.gz", "wasm_hash": "h2",
         "kind": "", "wasm_type": "", "memory_keep": "true"})
    raw("PrincipalAlias", {"principal": "p1", "name": "admin"}, {"principal": "p2", "name": "old"}, {"name": "none"})
    raw("UserSettings", {"principal": "p1", "notification_email": "a@x.org", "notification_email_verified": True},
        {"principal": "p2", "notification_email": "b@x.org", "notification_email_verified": False},
        {"principal": "p3", "notification_email": "c@x.org", "notification_email_verified": True,
         "notification_email_unsubscribed_at": 5})
    raw("PooledCanister", {"canister_id": "busy", "status": "in_use"}, {"canister_id": "idle", "status": "free"})
    raw("OrchestrationEvent", *[{"idx": i, "btype": f"e{i}", "caller": "c", "canister_id": "", "timestamp_secs": i,
                                 "payload_json": json.dumps({"n": i}) if i else "not json"} for i in range(events)])
    casals, demo = Section(name="Casals"), Section(name="Demo")
    extend(casals, commanders_json=json.dumps([{"principal": "boss", "permissions": "*"}, {"permissions": "x"}]))
    extend(demo, commander_principal="lead", permissions="canister.tag,canister.shell,canister.deploy",
           min_cycles=4, topup_cycles=8, stand_template_json="{}")
    governance, motoko, other = Stand(name="governance"), Stand(name="Motoko"), Stand(name="Other")
    governance.section, motoko.section, other.section = casals, demo, demo
    extend(motoko, members_json='["extra"]', commanders_json=json.dumps([
        {"principal": "op", "permissions": "-"},
        {"principal": "sha256:abc", "permissions": "canister.snapshot,canister.revert"},
        {"principal": "caller", "permissions": "canister.call",
         "calls": [{"canister": "$canister:motoko-backend", "method": "greet"},
                   {"canister": "$canister:gone", "method": "x"}, {"canister": "raw-id", "method": "y"}]}]),
        min_cycles=0, topup_cycles=3)
    rows = {}
    for name, stand, key in (("multisig", governance, "orchestration-multisig@1.6.0"),
                             ("motoko-baton", motoko, "orchestration-baton@1.6.0"),
                             ("motoko-backend", motoko, "hello@1"), ("motoko-frontend", motoko, "assets"),
                             ("elsewhere", other, "")):
        c = Canister(name=name, canister_id=f"{name}-id")
        c.stand = stand
        rows[name] = c
    extend(rows["motoko-baton"], wasm_key="orchestration-baton@1.6.0", ic_controllers='["msig"]', snapshot_id="s1",
           min_cycles=2, user_tags_json='["t"]')
    extend(rows["motoko-backend"], wasm_key="hello@1")
    extend(rows["motoko-frontend"], wasm_key="assets", ic_controllers="garbled")
    extend(rows["multisig"], wasm_key="orchestration-multisig@1.6.0")
    db.clear_registry()  # an upgrade: this version meets the rows as stored, 0.6's fields included
    return rows


def one_timer():
    """The next due timer, alone: run_timers would run the whole migration."""
    import op

    due = next(t for t in fake_chain.state["timers"] if t[0] < 60)
    fake_chain.state["timers"].remove(due)
    op.run(due[1]())


def migrate():
    rounds.resume(migrate06.carry)
    for _ in range(50):
        run_timers()
        if not migrate06.pending():
            return
    raise AssertionError("the migration did not end")


def test_a_06_conductor_is_carried_over():
    conductor06()
    assert migrate06.pending() == ["0.6"] and call("migration_get")["pending"] is True
    migrate()
    o = orchestra()
    assert (o.name, o.description, o.store_id, o.frontend_id, o.reserve) == ("casals", "Casals Demo", "store-id",
                                                                             "front-id", 5)
    assert o.policy == {"min": 7, "create": 9} and o.currency == "CHF" and o.subnets == ["sub"]
    assert o.monitor == {"principal": "mon", "url": "https://m.org/v1/x"} and o.monitor_read_key
    assert (o.env, o.network, o.deployer, o.multisig_id) == ("staging", "ic", "dep", "multisig-id")
    assert o.vars == {"$deployer": "dep", "$self": fake_chain.self_id()} and o.built_at == fake_chain.now()
    assert o.aliases == {"p1": "admin", "p2": "old"} and o.contacts == {"p1": "a@x.org"}
    assert [(w.key, w.path, w.sha256, w.kind, w.type, w.memory_keep) for w in each(Wasm)] == [
        ("orchestration-baton@1.6.0", "/wasm/orchestration-baton@1.6.0.wasm.gz", "h1", "backend", "basilisk", ""),
        ("hello@1", "/wasm/hello@1.wasm.gz", "h2", "backend", "", "true")]
    assert {g.key: (g.permissions, g.calls) for g in each(Grant)} == {
        "orchestra|boss": (["*"], []),
        "section:Demo|lead": (["canister.deploy"], []),  # canister.tag would be all of canister.config
        "stand:Motoko|op": ([], []),
        "stand:Motoko|sha256:abc": ([], []),  # snapshot and revert would be all of canister.lifecycle
        "stand:Motoko|caller": (["canister.call"], [{"canister_id": "motoko-backend-id", "method": "greet"},
                                                    {"canister_id": "$canister:gone", "method": "x"},
                                                    {"canister_id": "raw-id", "method": "y"}]),
    }
    assert Section["Demo"].policy == {"min": 4, "topup": 8} and Section["Casals"].policy == {}
    assert Stand["Motoko"].policy == {"topup": 3} and Stand["Motoko"].members == ["extra"]
    baton, backend, front = Canister["motoko-baton"], Canister["motoko-backend"], Canister["motoko-frontend"]
    assert (baton.wasm, baton.controllers, baton.snapshot, baton.policy, baton.tags) == (
        "orchestration-baton@1.6.0", ["msig"], "s1", {"min": 2}, ["t"])
    assert baton.install_arg == '(record { top_commander = principal "$self" })'
    assert (backend.wasm, backend.install_arg, front.wasm, front.controllers) == ("hello@1", None, "", [])
    assert Canister["multisig"].wasm == "orchestration-multisig@1.6.0"
    assert front.content == "hello" and front.files == {"/canister_ids.js": (
        "b='$canister:motoko-backend' t='$canister:motoko-baton' m='$canister:multisig' o='ops-principal' "
        "d='x.org' s='$self' u='$stand.nothing'")}
    assert Canister["elsewhere"].content == ""  # the sheet names it on another stand
    carried = [e for e in each(Event) if "v06" in e.payload]
    assert [(e.type, e.payload, e.ts) for e in carried] == [
        ("e0", {"v06": 1}, 0), ("e1", {"n": 1, "v06": 2}, 1), ("e2", {"n": 2, "v06": 3}, 2)]
    done = [e for e in each(Event) if e.type == "migrated"]
    assert len(done) == 1 and {k: v for k, v in done[0].payload.items() if k != "instructions"} == {
        "from": "0.6", "events": 3, "wasms": 2, "grants": 5, "templates_not_carried": ["Demo"],
        "pool_not_carried": ["idle"], "permissions_not_carried": [
            {"scope": "section:Demo", "principal": "lead", "keys": ["canister.tag"]},
            {"scope": "stand:Motoko", "principal": "sha256:hidden", "keys": ["canister.revert", "canister.snapshot"]}]}
    assert Grant["stand:Motoko|sha256:abc"] is not None  # the slot keeps its checksum; the event names none
    assert call("migration_get") == {"ok": True, "from": "0.6", "pending": False, "table": None, "next_id": None,
                                     "instructions": []}


def test_the_0_6_rows_are_left_as_they_were():
    conductor06()
    db = Database.get_instance()
    before = {k: v for k, v in db._db_storage.items() if not k.startswith(("_", "Orchestra", "Grant", "Wasm", "Event"))}
    migrate()
    after = {k: v for k, v in db._db_storage.items() if k in before}
    for key, value in before.items():
        old, new = json.loads(value), json.loads(after[key])
        if isinstance(old, dict):  # this version's own fields, which the migration writes, are not 0.6's
            old = {k: v for k, v in old.items() if k not in WRITTEN}
            new = {k: new.get(k) for k in old}
        assert new == old, key


def test_a_built_orchestra_or_a_conductor_that_never_ran_0_6_is_not_touched():
    assert migrate06.pending() == [] and call("migration_get")["from"] == ""
    conductor06()
    orchestra().built_at = 1
    assert migrate06.pending() == []


def test_a_second_upgrade_and_an_upgrade_cut_short_copy_nothing_twice():
    conductor06(events=250)
    rounds.resume(migrate06.carry)
    for _ in range(100):
        if migrate06.progress.get("table") == len(migrate06.TABLES) - 1 and (migrate06.progress["start"] or 0) > 1:
            break
        one_timer()
    copied = sum(1 for e in each(Event) if "v06" in e.payload)
    assert copied == 100 and migrate06.progress["start"] == 101
    for heap in (rounds.queue, rounds.armed, rounds.running, fake_chain.state["timers"], migrate06.progress):
        heap.clear()  # an upgrade: the heap starts again
    Event(type="later", payload={}, ts=1)  # what this version writes between the two upgrades
    migrate()
    assert sorted(e.payload["v06"] for e in each(Event) if "v06" in e.payload) == list(range(1, 251))
    keys = sorted(g.key for g in each(Grant))
    migrate06.progress.clear()
    rounds.resume(migrate06.carry)
    run_timers()
    assert sum(1 for e in each(Event) if "v06" in e.payload) == 250 and sorted(g.key for g in each(Grant)) == keys
    assert sum(1 for e in each(Event) if e.type == "migrated") == 1


def test_settings_without_the_alias_and_a_conductor_with_no_events():
    raw("Settings", {"orchestra_name": "n", "monitor_enabled": 0, "monitor_principal": "m"})
    migrate()
    o = orchestra()
    assert o.name == "n" and o.monitor == {} and not o.monitor_read_key and o.built_at
    assert o.env == "" and o.network == "" and o.multisig_id == ""


def test_an_empty_name_or_description_is_the_stored_sheets_as_0_6_shows_it():
    # staging's lcbqk: Settings holds neither, 0.6's get_settings answers the sheet's (main.py _orchestra_identity)
    raw("Settings", {"key": "singleton", "orchestra_name": "", "orchestra_description": " "})
    raw("SheetDocument", {"key": "singleton", "sheet_json": json.dumps({**SHEET, "name": "casals", "description": "Casals Demo"}),
                          "env": "staging", "deployer": "dep"})
    migrate()
    o = orchestra()
    assert (o.name, o.description) == ("casals", "Casals Demo")


def test_a_name_in_settings_wins_over_the_sheets():
    raw("Settings", {"key": "singleton", "orchestra_name": "kept", "orchestra_description": "mine"})
    raw("SheetDocument", {"key": "singleton", "sheet_json": json.dumps({**SHEET, "name": "sheet", "description": "sheet's"}),
                          "env": "staging", "deployer": "dep"})
    migrate()
    assert (orchestra().name, orchestra().description) == ("kept", "mine")


def test_a_failed_step_leaves_an_event_and_stays_pending():
    conductor06()
    fake_chain.state["fail"]["random_bytes"] = "no randomness"
    migrate06.progress.clear()
    rounds.resume(migrate06.carry)
    run_timers()
    failed = [e for e in each(Event) if e.type == "migrate_failed"]
    assert failed and failed[0].payload["error"] == "no randomness" and migrate06.pending() == ["0.6"]


def test_permissions():
    assert migrate06.permissions("") == migrate06.permissions(None) == migrate06.permissions("a,*") == ["*"]
    assert migrate06.permissions("-") == []
    assert migrate06.permissions(["settings.cycles", "subnet.whitelist", "commander.assign"]) == ["grant.assign"]
    assert migrate06.permissions("canister.topup,arrangement.edit,canister.rename") == ["cycles.top_up", "section.edit"]
    assert migrate06.install_arg({}) is None and migrate06.install_arg("()") == "()"
    assert migrate06.loads("[1]", {}) == {} and migrate06.member({}, "backend") == ""


def test_the_multisig_is_the_one_0_6_recorded_not_a_name_taken_during_the_migration():
    rows = conductor06()
    rows["multisig"].delete()  # a 0.6 orchestra without a multisig
    claimed = Canister(name="multisig", canister_id="mallory-id", adopted=True, status="ready")  # registered since
    claimed.stand = Stand["Motoko"]
    migrate()
    assert orchestra().multisig_id == ""


def test_a_0_6_stands_role_stays_a_token_of_that_stand_where_its_member_has_the_stands_name():
    sheet = {"sections": [{"name": "Demo", "stands": [{"name": "t1", "canisters": [
        {"name": "t1-backend", "kind": "backend"},
        {"name": "t1-frontend", "kind": "frontend", "files": {"/ids.js": "b='$stand.backend'"}}]}]}]}
    raw("SheetDocument", {"key": "singleton", "sheet_json": json.dumps(sheet), "env": "staging", "deployer": "dep"})
    specs = migrate06.sheet_specs()[3]
    assert specs["t1-frontend"][1]["files"] == {"/ids.js": "b='$stand.backend'"}  # never another stand's canister


def test_0_6_calls_are_carried_only_for_an_entry_that_held_canister_call():
    migrate06.progress.clear()
    migrate06.grant("stand:d1", {"principal": "p1", "permissions": "canister.deploy",
                                 "calls": [{"canister": "raw-id", "method": "y"}]})
    migrate06.grant("stand:d1", {"principal": "p2", "permissions": "canister.call",
                                 "calls": [{"canister": "raw-id", "method": "y"}]})
    assert Grant["stand:d1|p1"].calls == [] and Grant["stand:d1|p2"].calls == [{"canister_id": "raw-id", "method": "y"}]
    assert migrate06.progress["narrow"] == [{"scope": "stand:d1", "principal": "p1",
                                             "calls": [{"canister_id": "raw-id", "method": "y"}]}]

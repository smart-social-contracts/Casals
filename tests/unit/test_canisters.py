import hashlib

from fake_chain import state
from kit import call, grant, world
from model import Canister, Event, Wasm, each, orchestra, size

WASM = b"\0asm-v1"
WASM2 = b"\0asm-v2"


def catalog():
    world()
    o = orchestra()
    o.store_id, o.multisig_id, o.monitor, o.vars = "store", "msig", {"principal": "mon"}, {"$self": "conductor"}
    for key, data in (("app@1", WASM), ("app@2", WASM2)):
        state["store"][f"/wasm/{key}"] = data
        Wasm(key=key, path=f"/wasm/{key}", sha256=hashlib.sha256(data).hexdigest())


def created():
    catalog()
    return call("canister_create", stand="d1", name="api", wasm="app@1",
                controllers=["$self", "$this", "msig"])["canister_id"]


def test_create_installs_verifies_and_hands_settings():
    cid = created()
    c = state["canisters"][cid]
    assert (c["module_hash"], c["arg"], c["mode"]) == (Canister["api"].wasm_hash, "()", "install")
    assert (c["controllers"], c["viewers"], c["logs"]) == (["conductor", cid, "msig"], ["conductor", "mon"], ["conductor"])
    assert Canister["api"].status == "ready"
    assert "already exists" in call("canister_create", stand="d1", name="api", wasm="app@1")["error"]


def test_logs_are_never_public_and_the_log_viewer_reads_them():
    catalog()
    orchestra().log_viewer = "viewer"
    cid = call("canister_create", stand="d1", name="api", wasm="app@1")["canister_id"]
    assert state["canisters"][cid]["logs"] == ["conductor", "viewer"]
    assert state["canisters"][cid]["viewers"] == ["conductor", "mon"]


def test_saving_the_log_viewer_reapplies_it_to_every_canister_the_conductor_created():
    catalog()
    old = call("canister_create", stand="d1", name="old", wasm="app@1")["canister_id"]
    state["canisters"][old]["logs"] = "public"  # made by a Casals that published logs
    call("canister_register", stand="d1", name="foreign", canister_id="nobody-controls-this")
    state["canisters"]["owned-id"] = {"controllers": ["conductor"], "cycles": 1, "viewers": [], "logs": "public"}
    call("canister_register", stand="d1", name="theirs", canister_id="owned-id")
    out = call("orchestra_set", log_viewer="viewer")
    assert out["log_viewer"] == "viewer" and "foreign" in out["unreachable"] and "old" not in out["unreachable"]
    assert state["canisters"][old]["logs"] == ["conductor", "viewer"] and orchestra().log_viewer == "viewer"
    assert state["canisters"]["owned-id"]["logs"] == "public"  # adopted: its owner's setting
    assert state["canisters"]["owned-id"]["viewers"] == ["conductor", "mon"]
    assert call("orchestra_get")["log_viewer"] == "viewer"
    assert "foreign" in call("orchestra_set", log_viewer="")["unreachable"]
    assert state["canisters"][old]["logs"] == ["conductor"]
    assert "unreachable" not in call("orchestra_set", name="renamed")


def test_readers_of_the_whole_orchestra_read_logs_through_the_conductor():
    cid = created()
    row = state["canisters"][cid]
    row["controllers"], row["log"] = ["baton"], ["started", "[TRAP]: caf\u00e9 is closed"]  # handed off: still a viewer
    grant("ann", "orchestra", "cycles.top_up")
    out = call("canister_logs", "ann", canister="api")
    assert out["canister_id"] == cid and out["more"] is False
    assert [(r["idx"], r["ts"], r["text"]) for r in out["lines"]] == [(0, 0, "started"), (1, 1, "[TRAP]: caf\u00e9 is closed")]
    assert "canister_logs" not in {e.type for e in each(Event)}
    grant("carl", "stand:d1", "*")
    for who, why in (("bob", "not a reader"), ("carl", "whole orchestra"), ("mon", "as the log viewer")):
        assert why in call("canister_logs", who, canister="api")["error"], who
    orchestra().log_viewer = "mon"  # which opens the logs of the canisters Casals created to it, not every log
    assert "as the log viewer" in call("canister_logs", "mon", canister="api")["error"]
    assert "unknown canister" in call("canister_logs", "ann", canister="nope")["error"]
    row["logs"] = "controllers"
    assert f"settings update {cid} --add-log-viewer conductor" in call("canister_logs", "ann", canister="api")["error"]
    row["logs"], state["on_log"] = ["conductor"], lambda: Canister["api"].delete()
    assert len(call("canister_logs", "ann", canister="api")["lines"]) == 2  # its row went while the IC answered


def test_a_long_log_is_cut_to_its_newest_lines():
    row = state["canisters"][created()]
    row["log"] = [f"{i} " + "\u00e9" * 9_000 + " KeyError" for i in range(300)]
    out = call("canister_logs", canister="api")
    assert out["more"] and out["lines"][-1]["text"].startswith("299 ") and len(out["lines"]) > 90
    assert all(" [...] " in r["text"] and r["text"].endswith(" KeyError") for r in out["lines"])
    assert all(len(r["text"].encode()) <= 10_000 for r in out["lines"]) and size(out) < 1_010_000


def test_only_a_controller_of_the_conductor_names_the_log_viewer():
    catalog()
    grant("ops", "orchestra", "*")
    assert "only a controller" in call("orchestra_set", "ops", log_viewer="ops")["error"]
    assert orchestra().log_viewer == ""
    assert call("orchestra_set", "ops", monitor={"principal": "mon2"})["ok"]


def test_config_calls_run_before_controllers():
    catalog()
    seen = []
    state["replies"][("can-1", "configure")] = lambda arg: seen.append(arg) or "(variant { ok })"
    state["replies"][("can-1", "set_config")] = '{"ok": true}'
    config = [{"method": "configure", "arg": '(principal "$this")'}, {"method": "set_config", "arg": "{}", "text": True}]
    assert call("canister_create", stand="d1", name="ms", wasm="app@1", config=config)["ok"]
    assert seen == ['(principal "can-1")']
    state["replies"][("can-2", "configure")] = '(variant { err = "no" })'
    assert "ms2.configure" in call("canister_create", stand="d1", name="ms2", wasm="app@1", config=config[:1])["error"]
    state["replies"][("can-3", "set_config")] = '{"ok": false, "error": "denied"}'
    assert "denied" in call("canister_create", stand="d1", name="ms3", wasm="app@1", config=config[1:])["error"]
    state["replies"][("can-4", "configure")] = '(variant { 5_048_165 = "duplicate signer" })'
    assert "duplicate signer" in call("canister_create", stand="d1", name="ms4", wasm="app@1", config=config[:1])["error"]
    assert Canister["ms3"].status == "installed"


def test_whitelist_and_frontend_arg():
    catalog()
    orchestra().subnets = ["sub-a"]
    assert "not in the whitelist" in call("canister_create", stand="d1", name="x", wasm="app@1")["error"]
    Wasm["app@1"].kind = "frontend"
    Canister["c1"].stand.subnet = "sub-a"
    cid = call("canister_create", stand="d1", name="web", wasm="app@1", controllers=["conductor"])["canister_id"]
    assert (state["canisters"][cid]["subnet"], state["canisters"][cid]["arg"]) == ("sub-a", "(null)")
    Canister["c1"].stand.subnet = "type:european"
    assert "not in the whitelist" in call("canister_create", stand="d1", name="eu", wasm="app@1")["error"]
    orchestra().subnets = []
    cid = call("canister_create", stand="d1", name="eu2", wasm="app@1", controllers=["conductor"])["canister_id"]
    assert state["canisters"][cid]["subnet"] == "type:european"


def test_failed_install_keeps_the_row_and_a_retry_reinstalls():
    catalog()
    state["fail"]["install"] = "trap"
    assert "trap" in call("canister_create", stand="d1", name="api", wasm="app@1")["error"]
    c = Canister["api"]
    assert c.canister_id and c.status == "created"
    import canisters
    from op import run

    run(canisters.provision(c))
    assert state["canisters"][c.canister_id]["mode"] == "install" and c.status == "installed"
    run(canisters.provision(c))
    assert state["canisters"][c.canister_id]["mode"] == "reinstall"


def test_hash_mismatch_is_an_error():
    catalog()
    Wasm["app@1"].sha256 = hashlib.sha256(WASM2).hexdigest()
    state["store"]["/wasm/app@1"] = WASM2
    state["fail"]["status"] = "boom"
    assert "boom" in call("canister_create", stand="d1", name="api", wasm="app@1")["error"]


def test_upgrade_all_or_nothing():
    cid = created()
    Canister["c1"].delete()
    other = call("canister_create", stand="d1", name="api2", wasm="app@1", controllers=["conductor"])["canister_id"]
    good = call("canister_upgrade", canister="api", wasm="app@2")
    assert list(each(Event))[-1].canister_id == cid, "the canister's own history shows its upgrade"
    assert good["upgraded"] == ["api"] and state["canisters"][cid]["module_hash"] == Canister["api"].wasm_hash
    assert list(state["canisters"][cid]["snapshots"]) == ["snap-1"], "the upgrade keeps its snapshot"
    assert Canister["api"].snapshot_labels == {"snap-1": "before upgrading to app@2"}
    state["store"]["/wasm/app@1"] = b"corrupt"
    bad = call("canister_upgrade", stand="d1", wasm="app@1")
    assert bad["error"].startswith("rolled back")
    failed = [e for e in each(Event) if e.type == "canister_upgrade_failed"]
    assert [(e.canister_id, e.payload["canister"], e.payload["wasm"], e.caller) for e in failed] == [
        (cid, "api", "app@1", "ctl"), (other, "api2", "app@1", "ctl")]
    assert failed[0].payload["error"] and bad["error"] == f"rolled back: {failed[0].payload['error']}"
    assert list(state["canisters"][cid]["snapshots"]) == ["snap-1"], "a rolled-back upgrade drops its snapshot"
    assert Canister["api"].wasm == "app@2" and state["canisters"][other]["module_hash"] == Canister["api2"].wasm_hash
    Wasm["app@2"].memory_keep = "true"
    call("canister_upgrade", canister="api2", wasm="app@2")
    assert state["canisters"][other]["mode"] == "keep"
    call("canister_upgrade", canister="api2", wasm="app@2", reinstall=True)
    assert state["canisters"][other]["mode"] == "reinstall"


def test_set_rename_move_and_fields():
    created()
    grant("ann", "stand:d1", "canister.config")
    assert "on the new stand" in call("canister_set", "ann", canister="api", stand="d2")["error"]
    assert call("canister_set", canister="api", stand="d2", name="api-x", public=True, tags=["a"])["ok"]
    c = Canister["api-x"]
    assert (c.stand.name, c.public, c.tags, Canister["api"]) == ("d2", True, ["a"], None)
    assert "already exists" in call("canister_set", canister="api-x", name="c1")["error"]


def test_a_canister_is_registered_once():
    """Registered again under another stand, it would answer to whoever may deploy there."""
    cid = created()
    grant("mallory", "stand:d2", "canister.create", "canister.deploy")
    out = call("canister_register", "mallory", stand="d2", name="mine", canister_id=cid)["error"]
    assert out == f"{cid} is already in the orchestra"  # the row is named only to whoever reads its stand
    grant("mallory", "stand:d1", "canister.tag")
    assert "already in the orchestra as 'api'" in call("canister_register", "mallory", stand="d2", name="mine", canister_id=cid)["error"]
    assert "no stand holds it" in call("canister_register", "mallory", stand="d2", name="me", canister_id="conductor")["error"]


def test_a_stand_policy_cannot_spend_the_reserve():
    catalog()
    orchestra().reserve = state["balance"] - 10 * 10**12
    Canister["c1"].stand.policy = {"create": 50 * 10**12}
    assert "under its reserve" in call("canister_create", stand="d1", name="big", wasm="app@1")["error"]
    Canister["c1"].stand.policy = {"create": 9 * 10**12}
    assert call("canister_create", stand="d1", name="ok", wasm="app@1")["ok"]


def test_register_controllers_lifecycle_snapshots_delete():
    cid = created()
    state["canisters"][cid]["controllers"] = ["conductor"]
    assert call("canister_register", stand="d1", name="ext", canister_id="ext-id")["canister_id"] == "ext-id"
    assert Canister["ext"].adopted
    assert "must keep" in call("canister_controllers", canister="api", controllers=["x"])["error"]
    assert call("canister_controllers", canister="api", controllers=["msig"])["ok"]
    state["canisters"][cid]["controllers"].append("conductor")
    call("canister_stop", canister="api")
    assert Canister["api"].status == "stopped" and state["canisters"][cid]["status"] == "stopped"
    call("canister_start", canister="api")
    snap = call("canister_snapshot", canister="api")["snapshot_id"]
    state["canisters"][cid]["module_hash"] = "changed"
    call("canister_restore", canister="api", snapshot_id=snap)
    assert state["canisters"][cid]["module_hash"] == Canister["api"].wasm_hash
    state["canisters"][cid]["module_hash"] = "changed"
    assert Canister["api"].snapshot == snap
    call("canister_restore", canister="api")
    assert state["canisters"][cid]["module_hash"] == Canister["api"].wasm_hash
    call("canister_delete", canister="api")
    assert Canister["api"] is None and cid in state["canisters"]


def test_destroy_sweeps_cycles_before_deleting():
    cid = created()
    state["canisters"][cid]["controllers"] = ["conductor"]
    before = state["balance"]
    out = call("canister_destroy", canister="api")
    assert out["swept"] == 2 * 10**12 - 100_000_000_000 and state["balance"] == before + out["swept"]
    assert cid not in state["canisters"] and Canister["api"] is None


def test_the_policy_rungs_set_the_creation_deposit():
    from canisters import CREATE_CYCLES
    from model import Stand

    catalog()
    before = state["balance"]
    default = call("canister_create", stand="d1", name="plain", wasm="app@1")["canister_id"]
    assert before - state["balance"] == CREATE_CYCLES and state["canisters"][default]["cycles"] == CREATE_CYCLES
    orchestra().policy = {"min": 1, "topup": 1, "create": 900}
    Stand["d1"].policy = {"create": 800}
    before = state["balance"]
    lean = call("canister_create", stand="d1", name="lean", wasm="app@1")["canister_id"]
    assert before - state["balance"] == 800 and state["canisters"][lean]["cycles"] == 800
    other = call("canister_create", stand="d2", name="other", wasm="app@1")["canister_id"]
    assert state["canisters"][other]["cycles"] == 900  # no stand rung: the orchestra's

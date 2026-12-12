import fake_chain
import rounds
from fake_chain import state
from kit import call, grant
from model import Canister, Deployment, Event, Wasm, each
from test_canisters import created

REFUSED = "Upgrade refused, and nothing was changed"


def begin(**args):
    cid = created()
    out = call("deployment_start", **{"canister": "api", "wasm": "app@2", **args})
    assert out["ok"], out
    return cid, out["id"]


def get(id, who="ctl"):
    return call("deployment_get", who, id=id)


def steps(id):
    return [name for name, _ in get(id)["log"]]


def test_a_deployment_runs_in_the_background_and_keeps_its_record():
    cid, id = begin()
    was = Canister["api"].wasm_hash
    d = get(id)
    assert (d["step"], d["canister"], d["stand"], d["previous"], d["wasm"], d["caller"]) == (
        "queued", "api", "d1", "app@1", "app@2", "ctl")
    fake_chain.run_timers()
    d = get(id)
    assert steps(id) == ["queued", "snapshot", "install", "check", "done"]
    assert d["previous_hash"] == was and d["undoable"] and not d["error"]
    assert Canister["api"].wasm == "app@2" and state["canisters"][cid]["module_hash"] == d["wasm_hash"]
    assert Canister["api"].snapshot_labels == {"snap-1": "before upgrading to app@2"}
    last = list(each(Event))[-1]
    assert (last.type, last.canister_id, last.payload["deployment"]) == ("canister_upgrade", cid, id)
    assert rounds.queue == [] and Deployment.find_by("active", "yes")[0] == []


def test_a_refused_upgrade_puts_the_previous_version_back():
    cid, id = begin()
    before = state["canisters"][cid]["module_hash"]
    state["fail"]["install"] = REFUSED
    fake_chain.run_timers()
    d = get(id)
    assert steps(id) == ["queued", "snapshot", "install", "restore", "failed"]
    assert d["restored"] and d["error"] == REFUSED and not d["undoable"]
    assert state["canisters"][cid]["module_hash"] == before and Canister["api"].wasm == "app@1"
    assert state["canisters"][cid]["snapshots"] == {}
    last = list(each(Event))[-1]
    assert (last.type, last.payload["error"], last.payload["deployment"]) == ("canister_upgrade_failed", REFUSED, id)


def test_a_failure_before_the_snapshot_changes_nothing():
    cid, id = begin()
    state["fail"]["snapshot"] = "no cycles"
    fake_chain.run_timers()
    assert steps(id) == ["queued", "snapshot", "failed"] and get(id)["error"] == "no cycles"
    assert not get(id)["restored"] and Canister["api"].wasm == "app@1"


def test_a_failed_restore_is_said_plainly():
    cid, id = begin()
    real, loads = fake_chain.snapshot, []

    def snapshot(c, action, snap=""):
        if action == "load":
            loads.append(snap)
            raise Exception("load refused")
        return (yield from real(c, action, snap))

    state["fail"]["install"] = REFUSED
    fake_chain.snapshot = snapshot
    try:
        fake_chain.run_timers()
    finally:
        fake_chain.snapshot = real
    d = get(id)
    assert d["step"] == "failed" and not d["restored"] and loads == ["snap-1"]
    assert d["error"].startswith(REFUSED) and "back failed too: load refused" in d["error"]


def test_a_trapped_install_is_restored_by_the_watchdog():
    cid, id = begin()
    state["trap"]["install"] = "instruction limit"
    fake_chain.run_timers()
    assert get(id)["step"] == "install"
    fake_chain.run_watchdogs()
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "failed" and d["restored"] and "trapped" in d["error"]


def test_a_conductor_restart_takes_the_work_up_again():
    cid, id = begin()
    rounds.queue.clear(), rounds.armed.clear(), state["timers"].clear()
    import deployments

    assert deployments.unfinished() == [str(id)]
    rounds.resume(deployments.advance)
    fake_chain.run_timers()
    assert get(id)["step"] == "done"


def test_one_deployment_at_a_time_per_canister():
    _, id = begin()
    assert f"deployment {id} of 'api' is still running" in call("deployment_start", canister="api", wasm="app@2")["error"]
    fake_chain.run_timers()
    assert call("deployment_start", canister="api", wasm="app@1", reinstall=True)["ok"]
    fake_chain.run_timers()
    assert get(id + 1)["mode"] == "reinstall"


def test_only_the_code_that_was_reviewed_is_installed():
    _, id = begin()
    Wasm["app@2"].sha256 = "ff" * 32
    fake_chain.run_timers()
    assert "authorized again with other code" in get(id)["error"] and Canister["api"].wasm == "app@1"


def test_undo_brings_the_previous_version_back():
    cid, id = begin()
    before = state["canisters"][cid]["module_hash"]
    assert "cannot be undone" in call("deployment_undo", canister="api", id=id)["error"]
    fake_chain.run_timers()
    grant("dan", "stand:d1", "canister.deploy")
    assert call("deployment_undo", "dan", canister="api", id=id)["ok"]
    fake_chain.run_timers()
    d = get(id)
    assert steps(id)[-2:] == ["undo", "undone"] and d["undone_by"] == "dan" and not d["undoable"]
    assert Canister["api"].wasm == "app@1" and Canister["api"].wasm_hash == before == state["canisters"][cid]["module_hash"]
    last = list(each(Event))[-1]
    assert (last.type, last.caller) == ("canister_upgrade_undone", "dan")
    assert "cannot be undone" in call("deployment_undo", canister="api", id=id)["error"]


def test_a_failed_undo_leaves_the_deployment_done():
    _, id = begin()
    fake_chain.run_timers()
    state["fail"]["snapshot"] = "busy"
    assert call("deployment_undo", canister="api", id=id)["ok"]
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "done" and d["error"] == "Undo failed: busy" and d["undoable"] and d["undone_by"] == ""


def test_an_older_deployment_cannot_be_undone():
    _, id = begin()
    fake_chain.run_timers()
    call("deployment_start", canister="api", wasm="app@1")
    fake_chain.run_timers()
    assert not get(id)["undoable"] and get(id + 1)["undoable"]


def test_who_may_read_and_start():
    _, id = begin()
    grant("ann", "stand:d1", "canister.config")
    grant("bob", "stand:d2", "*")
    assert get(id, "ann")["id"] == id
    assert "no readable deployment" in get(id, "bob")["error"] and "no readable deployment 99" in get(99)["error"]
    assert "needs canister.deploy" in call("deployment_start", "ann", canister="api", wasm="app@2")["error"]
    Canister["api"].delete()
    assert get(id)["canister"] == "api" and "no readable deployment" in get(id, "ann")["error"]
    fake_chain.run_timers()
    assert "no longer in the orchestra" in get(id)["error"]


def test_the_conductor_is_not_deployed_from_here():
    created()
    Canister["c1"].canister_id = fake_chain.SELF
    assert "cannot be deployed from here" in call("deployment_start", canister="c1", wasm="app@2")["error"]

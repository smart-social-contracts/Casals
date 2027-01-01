import fake_chain
import pytest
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


def loads():
    return [c for c in state["calls"] if c[0] == "snapshot" and c[2] == "load"]


def fails_after_the_code_is_in(monkeypatch, then=None):
    real = fake_chain.install

    def install(*args):
        yield from real(*args)
        if then:
            then()
        raise Exception("the last call failed")

    monkeypatch.setattr(fake_chain, "install", install)


def test_a_refused_upgrade_loads_nothing_so_nothing_saved_meanwhile_is_lost():
    cid, id = begin()
    before = state["canisters"][cid]["module_hash"]
    state["fail"]["install"] = REFUSED
    fake_chain.run_timers()
    d = get(id)
    assert steps(id) == ["queued", "snapshot", "install", "restore", "failed"] and loads() == []
    assert d["untouched"] and not d["restored"] and d["error"] == REFUSED and not d["undoable"]
    assert state["canisters"][cid]["module_hash"] == before and Canister["api"].wasm == "app@1"
    assert state["canisters"][cid]["snapshots"] == {}
    last = list(each(Event))[-1]
    assert (last.type, last.payload["error"], last.payload["deployment"]) == ("canister_upgrade_failed", REFUSED, id)


def test_code_that_went_in_and_failed_is_taken_back_before_any_other_work(monkeypatch):
    cid, id = begin()
    before = state["canisters"][cid]["module_hash"]
    for other in ("x", "y"):
        rounds.queue.append(("stand", other))
    fails_after_the_code_is_in(monkeypatch)
    rounds.running.clear()
    fake_chain.state["timers"], later = fake_chain.state["timers"][:1], fake_chain.state["timers"][1:]
    import op

    op.run(fake_chain.state["timers"].pop(0)[1]())
    d = get(id)
    assert d["step"] == "failed" and d["restored"] and not d["untouched"] and len(loads()) == 1 and later == []
    assert state["canisters"][cid]["module_hash"] == before and Canister["api"].wasm == "app@1"
    assert rounds.queue == [("stand", "x"), ("stand", "y")], "the others are still waiting"


def test_a_failed_reinstall_of_the_same_code_loads_the_snapshot():
    cid, id = begin(wasm="app@1", reinstall=True)
    state["fail"]["install"] = REFUSED
    fake_chain.run_timers()
    assert get(id)["restored"] and len(loads()) == 1


def test_a_failure_before_the_snapshot_changes_nothing():
    cid, id = begin()
    state["fail"]["snapshot"] = "no cycles"
    fake_chain.run_timers()
    assert steps(id) == ["queued", "snapshot", "failed"] and get(id)["error"] == "no cycles"
    assert not get(id)["restored"] and Canister["api"].wasm == "app@1"


def test_a_restore_is_tried_three_times_and_then_said_plainly(monkeypatch):
    cid, id = begin()
    real, tried = fake_chain.snapshot, []

    def snapshot(c, action, snap=""):
        if action == "load":
            tried.append(snap)
            raise Exception("load refused")
        return (yield from real(c, action, snap))

    fails_after_the_code_is_in(monkeypatch)
    monkeypatch.setattr(fake_chain, "snapshot", snapshot)
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "failed" and not d["restored"] and not d["untouched"] and tried == ["snap-1"] * 3
    assert d["error"].startswith("the last call failed") and "back failed too: load refused" in d["error"]
    assert Canister["api"].snapshot_labels == {"snap-1": "before the failed upgrade to app@2"}


def test_a_trap_before_the_code_is_in_loads_nothing():
    cid, id = begin()
    state["trap"]["install"] = "instruction limit"
    fake_chain.run_timers()
    assert get(id)["step"] == "install"
    fake_chain.run_watchdogs()
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "failed" and d["untouched"] and loads() == [] and "trapped" in d["error"]


def test_a_reply_that_comes_after_the_watchdog_does_not_change_the_outcome(monkeypatch):
    cid, id = begin()
    fails_after_the_code_is_in(monkeypatch, then=lambda: fake_chain.run_watchdogs())
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "failed" and d["restored"] and len(loads()) == 1 and steps(id).count("failed") == 1
    assert Canister["api"].wasm == "app@1" and state["canisters"][cid]["module_hash"] == Canister["api"].wasm_hash


@pytest.mark.parametrize("step", ["install", "check"])
def test_a_restart_after_the_code_went_in_does_not_install_twice(step):
    cid, id = begin(reinstall=True)
    d = Deployment.load(str(id))
    d.step, d.resumed, d.previous, d.previous_hash, d.snapshot = step, True, "app@1", Canister["api"].wasm_hash, "snap-9"
    state["canisters"][cid]["module_hash"] = d.wasm_hash
    state["canisters"][cid]["snapshots"]["snap-9"] = d.previous_hash
    state["calls"].clear()
    fake_chain.run_timers()
    assert get(id)["step"] == "done" and "install" not in [c[0] for c in state["calls"]]
    assert Canister["api"].wasm == "app@2"


LOCKED = {"canister_upgrade": {"wasm": "app@1"}, "canister_snapshot": {}, "canister_restore": {}, "canister_delete": {},
          "canister_destroy": {}, "canister_controllers": {"controllers": ["conductor"]}, "content_deploy": {}}


@pytest.mark.parametrize("name", LOCKED)
def test_nothing_else_changes_a_canister_during_its_deployment(name):
    cid, id = begin()
    if name == "content_deploy":
        Canister["api"].kind = "frontend"  # content goes onto a frontend
    assert f"deployment {id} of 'api' is still running" in call(name, canister="api", **LOCKED[name])["error"]
    fake_chain.run_timers()
    assert get(id)["step"] == "done" and Canister["api"].wasm == "app@2"


@pytest.mark.parametrize("name, args", [("stand_delete", {}), ("stand_destroy", {}), ("canister_upgrade", {"wasm": "app@1"})])
def test_nor_does_anything_done_to_its_stand(name, args):
    cid, id = begin()
    call("canister_create", stand="d1", name="other", wasm="app@1", controllers=["conductor"])
    Canister["c1"].delete()
    assert "is still running" in call(name, stand="d1", **args)["error"] and Canister["api"] and Canister["other"]


def test_nor_a_deployment_while_something_else_works_on_it():
    import content
    import locks

    cid = created()
    locks.upgrading[cid] = state["now"]
    assert "an upgrade of 'api' is still running" in call("deployment_start", canister="api", wasm="app@2")["error"]
    state["now"] += locks.UPGRADE_MAX
    content.deploys["api"] = {"status": "running"}
    assert "a content deploy of 'api' is still running" in call("deployment_start", canister="api", wasm="app@2")["error"]
    content.deploys.clear()
    assert call("deployment_start", canister="api", wasm="app@2")["ok"]


def test_a_direct_upgrade_leaves_no_mark():
    import locks

    created()
    Canister["c1"].delete()
    assert call("canister_upgrade", canister="api", wasm="app@2")["ok"] and locks.upgrading == {}
    state["fail"]["install"] = "boom"
    assert "rolled back" in call("canister_upgrade", canister="api", wasm="app@1")["error"] and locks.upgrading == {}


def test_the_version_before_is_what_really_ran():
    """After a snapshot is loaded by hand the canister's row names what ran before; the deployment reads the canister."""
    cid, _ = begin()
    fake_chain.run_timers()
    Canister["api"].wasm = "app@1"  # a row that is wrong, as 0.7 left it after a Revert
    Canister["api"].wasm_hash = "00"
    id = call("deployment_start", canister="api", wasm="app@1")["id"]
    fake_chain.run_timers()
    assert get(id)["previous"] == "app@2" and get(id)["previous_hash"] == Wasm["app@2"].sha256


def test_a_revert_sets_the_version_casals_shows():
    cid, _ = begin()
    fake_chain.run_timers()
    call("canister_restore", canister="api", snapshot_id="snap-1")
    assert (Canister["api"].wasm, Canister["api"].wasm_hash) == ("app@1", Wasm["app@1"].sha256)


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
    assert list(each(Event))[-1].type == "canister_undo_failed"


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
    assert "the conductor's own canister: it does not install code on itself" in call("deployment_start", canister="c1", wasm="app@2")["error"]


def slow(monkeypatch, name, when):
    """`name` answers only after the watchdog has given the round up."""
    real = getattr(fake_chain, name)

    def call_(*args):
        out = yield from real(*args)
        if when(args):
            fake_chain.run_watchdogs()
        return out

    monkeypatch.setattr(fake_chain, name, call_)


def test_a_snapshot_reply_after_the_watchdog_installs_nothing(monkeypatch):
    cid, id = begin()
    slow(monkeypatch, "snapshot", lambda args: args[1] == "take")
    fake_chain.run_timers()
    assert steps(id) == ["queued", "snapshot", "failed"] and get(id)["untouched"]
    assert Canister["api"].wasm == "app@1" and state["canisters"][cid]["module_hash"] == Wasm["app@1"].sha256


def test_an_install_reply_after_the_watchdog_leaves_the_record_right(monkeypatch):
    cid, id = begin()
    slow(monkeypatch, "install", lambda args: True)
    fake_chain.run_timers()
    d = get(id)
    assert d["step"] == "failed" and d["restored"] and "check" not in steps(id)
    assert Canister["api"].wasm == "app@1" and state["canisters"][cid]["module_hash"] == Canister["api"].wasm_hash


def test_a_direct_upgrade_that_is_refused_loads_nothing():
    cid = created()
    Canister["c1"].delete()
    state["fail"]["install"] = REFUSED
    assert call("canister_upgrade", canister="api", wasm="app@2")["error"] == f"rolled back: {REFUSED}"
    assert loads() == [] and state["canisters"][cid]["snapshots"] == {} and Canister["api"].wasm == "app@1"


def test_a_page_deploy_and_a_direct_upgrade_exclude_each_other():
    import content

    created()
    content.deploys["api"] = {"status": "running"}
    assert "a content deploy of 'api' is still running" in call("canister_upgrade", canister="api", wasm="app@2")["error"]


def test_the_first_round_of_a_page_deploy_holds_the_canister(monkeypatch):
    import content
    import locks

    created()
    seen = []

    def sync(*args):
        seen.append(call("deployment_start", canister="api", wasm="app@2").get("error", ""))
        return 0
        yield

    monkeypatch.setattr(content, "sync", sync)
    Canister["api"].kind = "frontend"  # content goes onto a frontend
    call("content_deploy", canister="api", namespace="web/v1")
    assert "an upgrade of 'api' is still running" in seen[0] and locks.upgrading == {}


def test_a_destroy_holds_the_canister_until_it_ends(monkeypatch):
    import chain
    import locks

    cid = created()
    state["canisters"][cid]["controllers"] = ["conductor"]
    seen, install_code = [], chain.install_code

    def during(*args):
        seen.append(call("deployment_start", canister="api", wasm="app@2").get("error", ""))
        seen.append(call("canister_destroy", canister="api").get("error", ""))
        yield from install_code(*args)

    monkeypatch.setattr(chain, "install_code", during)
    state["fail"]["lifecycle"] = "stopped half-way"
    assert "stopped half-way" in call("canister_destroy", canister="api")["error"] and locks.upgrading == {}
    assert call("canister_destroy", canister="api")["ok"] and locks.upgrading == {} and Canister["api"] is None
    assert len(seen) == 4 and all("of 'api' is still running" in e for e in seen)

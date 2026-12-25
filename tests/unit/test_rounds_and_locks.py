"""Rounds and locks: a content round ships the bytes of the bundle it listed; every running deployment holds its
canister; an upgrade releases the locks it took; the up round builds the sheet's own stands, as its controller asked;
a subnet off the whitelist is refused when written; a stand destroy takes down only what its caller may destroy."""
import pytest

import canisters
import locks
from fake_chain import run_timers, state
from kit import call, grant
from model import Canister, Deployment, Section, Stand, orchestra, set_build
from test_canisters import catalog
from test_content import frontend
from test_up import setup, sheet


def test_a_content_round_ships_the_bytes_of_the_bundle_it_listed():
    cid = frontend(30)
    call("content_deploy", canister="web", namespace="web/v1")
    state["store"]["/web/v1/f27.js"] = b"written since"  # after the listing, before the round that ships it
    run_timers()
    [deploy] = call("content_status")["deploys"]
    assert deploy["status"] == "failed" and "/web/v1/f27.js" in deploy["error"] and "changed in the store" in deploy["error"]
    assert b"written since" not in state["canisters"][cid]["assets"].values()


def test_every_running_deployment_holds_its_canister_however_many_there_are():
    catalog()
    for n in range(205):
        Deployment(canister=f"x{n}", canister_id=f"x{n}-id", wasm="app@1", wasm_hash="", active="yes")
    Deployment(canister="c1", canister_id="c1-id", wasm="app@1", wasm_hash="", active="yes")
    assert len(locks.active()) == 206
    with pytest.raises(ValueError, match="still running"):
        locks.check_free(Canister["c1"])


def test_an_upgrade_that_cannot_take_every_lock_releases_the_ones_it_took(monkeypatch):
    catalog()
    Canister["c2"].stand = Stand["d1"]
    real, taken = locks.hold, []

    def hold(c):
        if taken:
            raise ValueError(f"an upgrade of '{c.name}' is still running")
        taken.append(c.name)
        real(c)

    monkeypatch.setattr(locks, "hold", hold)
    assert "still running" in call("canister_upgrade", stand="d1", wasm="app@1")["error"]
    assert taken and locks.upgrading == {}


def test_the_up_round_builds_the_sheets_stands_only_and_ends_its_work():
    setup()
    assert call("orchestra_up", **sheet())["ok"]
    extra = Stand(name="extra", asked_by="ann")  # a grant holder's, while the up runs
    extra.section = Section["App"]
    row = Canister(name="extra-c", wasm="ms@1")
    row.stand = extra
    set_build(extra)
    bad = Stand(name="bad", asked_by="ann")
    bad.section = Section["App"]
    set_build(bad, 0, "it failed")
    run_timers()
    o = orchestra()
    assert o.built_at and o.up_cursor == 0 and o.multisig_id == Canister["multisig"].canister_id
    assert Canister["extra-c"].canister_id == "" and Stand["Hello"].built_at
    assert call("orchestra_up", **sheet())["error"]  # already built


def test_the_up_holds_a_sheet_stand_to_the_limits_once_its_template_changed_since():
    setup()
    assert call("orchestra_up", **sheet())["ok"]
    from stands import by_controller
    assert by_controller(Stand["Hello"]) and Stand["Hello"].asked_by == "ctl"
    Section["App"].template = {"canisters": []}  # rewritten while the up runs
    assert not by_controller(Stand["Hello"])


def test_a_subnet_off_the_whitelist_is_refused_when_it_is_written():
    catalog()
    orchestra().subnets = ["sub-a"]
    grant("ann", "section:s1", "stand.create")
    assert "not in the whitelist" in call("stand_create", "ann", section="s1", name="n1", subnet="sub-b")["error"]
    assert Stand["n1"] is None
    assert "not in the whitelist" in call("stand_set", stand="d1", subnet="sub-b")["error"]
    assert call("stand_set", stand="d1", subnet="sub-a")["ok"]


def test_a_stand_destroy_takes_down_only_what_its_caller_may_destroy():
    catalog()
    home = Stand(name="conductor")
    home.section = Section["s1"]
    me = Canister(name="casals-backend", canister_id="conductor")
    me.stand = home
    assert "does not destroy itself" in call("stand_destroy", stand="conductor")["error"]
    assert Canister["casals-backend"] is not None
    grant("ann", "stand:d1", "stand.delete")
    Canister["c1"].adopted = True  # one somebody registered, unvouched
    assert "only a controller of the conductor destroys it" in call("stand_destroy", "ann", stand="d1")["error"]
    assert Canister["c1"] is not None
    Canister["c1"].canister_id = "store"
    Canister["c1"].adopted = False
    assert "only a controller of the conductor destroys it" in call("stand_destroy", "ann", stand="d1")["error"]
    with pytest.raises(Exception, match="does not destroy itself"):
        canisters.check_destroyable(me, "ctl")

"""What a caller learns and changes when it is refused, and what the conductor reads and writes around an await: a
canister or stand the caller reads nothing of is as unknown to it as one that is not there; a refused call changes
nothing; rows deleted during a call are not written back; one sweep timer however many uploads; the stand's Baton is
its first; older events are read page by page."""
import pytest

import wasms
from fake_chain import state
from kit import call, grant
from model import Canister, Event, Stand, Wasm, orchestra
from test_canisters import catalog, created
from test_content import frontend
from test_releases import RELEASE
from test_releases import stand as release_stand
from test_store_listing import real_store  # noqa: F401  (a fixture)
from test_store_writers import uploading
from test_uploads import items


def test_a_canister_or_stand_the_caller_reads_nothing_of_is_unknown_to_it_as_a_missing_one():
    catalog()
    grant("eve", "stand:d2", "canister.lifecycle")
    there, missing = call("canister_stop", "eve", canister="c1"), call("canister_stop", "eve", canister="nope")
    assert there["error"] == "unknown canister 'c1'" and missing["error"] == "unknown canister 'nope'"
    assert call("stand_set", "eve", stand="d1", description="x")["error"] == "unknown stand 'd1'"
    grant("eve", "stand:d1", "canister.tag")  # reads d1 now, without the permission
    assert call("canister_stop", "eve", canister="c1")["error"] == "unauthorized: needs canister.lifecycle"


def test_one_sweep_timer_however_many_uploads():
    uploading()
    for _ in range(3):
        assert call("upload_start", "dev", items=items())["ok"]
    assert len([t for t in state["timers"] if t[1] is wasms.sweep]) == 1


def test_a_read_of_the_store_stops_at_an_empty_chunk(real_store):  # noqa: F811
    gen = real_store.read("store-id", "/x.js")
    gen.send(None)
    with pytest.raises(ValueError, match="empty chunk 1 of 10 bytes"):
        gen.send({"content": b"abc", "total_length": 10, "sha256": b""})
        gen.send({"content": b""})


def test_an_uploads_targets_are_bounded_in_bytes():
    uploading()
    long = [{**items()[0], "target": "/wasm/" + "\U0001F600" * 130}]
    assert "a target is at most 512 bytes" in call("upload_start", "dev", items=long)["error"]
    named = [{**items()[0], "name": "\U0001F600" * 40}]
    out = call("upload_start", "dev", items=named)
    from model import Upload
    assert out["ok"] and len(Upload.load(str(out["id"])).items[0]["name"].encode()) == 120


def test_older_events_are_read_before_the_oldest_of_a_reply():
    catalog()
    for n in range(5):
        Event(type="section_set", caller="ctl", payload={"n": n}, ts=n)
    first = call("orchestra_events", take=2)["events"]
    older = call("orchestra_events", take=2, before=first[-1]["idx"])["events"]
    assert [e["payload"]["n"] for e in first + older] == [4, 3, 2, 1]


def test_only_a_controller_moves_one_of_the_conductors_canisters_and_a_refused_change_writes_nothing():
    catalog()
    store = Canister(name="casals-store", canister_id="store", kind="frontend")
    store.stand = Stand["d2"]
    grant("ann", "stand:d1", "canister.config")
    grant("ann", "stand:d2", "canister.config")
    assert "one of the conductor's canisters" in call("canister_set", "ann", canister="casals-store", stand="d1")["error"]
    assert Canister["casals-store"].stand.name == "d2"
    out = call("canister_set", "ann", canister="c1", stand="d2", name="Bad Name")
    assert "canister name" in out["error"] and Canister["c1"].stand.name == "d1"  # the move did not happen either
    assert call("canister_set", canister="casals-store", stand="d1")["ok"]


def test_content_never_goes_onto_the_store():
    frontend()
    Canister["web"].canister_id = orchestra().store_id = "store-x"
    assert "the orchestra's store" in call("content_deploy", canister="web", namespace="web/v1")["error"]


def test_a_content_record_goes_with_its_canister_not_its_name():
    frontend()
    call("content_deploy", canister="web", namespace="web/v1")
    assert len(call("content_status")["deploys"]) == 1
    Canister["web"].delete()
    call("canister_create", stand="d2", name="web", wasm="app@1", controllers=["conductor"])
    assert call("content_status")["deploys"] == []


def test_the_stands_baton_is_its_first_and_only_a_controller_installs_a_batons_code():
    seen = release_stand()
    other = Canister(name="bt2", canister_id="bt2-id", kind="backend", wasm="orchestration-baton@2.0.1")
    other.stand = Stand["d1"]
    from batons import baton_of
    assert baton_of(Stand["d1"]).name == "bt"
    Wasm(key="orchestration-baton@9", path="/wasm/b9", sha256="cd" * 32)
    grant("ann", "stand:d1", "canister.deploy")
    for op in ("canister_upgrade", "deployment_start"):
        out = call(op, "ann", canister="d1-backend", wasm="orchestration-baton@9")
        assert "a Baton's or a multisig's code: only a controller of the conductor installs it" in out["error"], op
    assert seen == []


def test_only_a_controller_has_another_wasm_than_the_maintenance_page_serve_during_a_release():
    seen = release_stand()
    grant("ann", "stand:d1", "canister.deploy", calls=[{"canister_id": "be-id", "method": "ping"}])
    Wasm(key="other-page@1", path="/wasm/other-page@1", sha256="ef" * 32, kind="frontend")
    odd = {**RELEASE, "maintenance": {**RELEASE["maintenance"], "wasm": "other-page@1"}}
    assert "is not a maintenance page" in call("baton_propose_release", "ann", **odd)["error"] and seen == []
    assert call("baton_propose_release", **odd)["ok"]
    assert seen[0]["maintenance"]["wasm"]["key"] == "other-page@1"


def test_a_row_deleted_during_a_call_is_not_written_back(monkeypatch):
    import fake_chain
    created()
    real = fake_chain.lifecycle

    def lifecycle(cid, what):
        Canister["api"].delete()  # canister_delete while the stop is in flight
        return (yield from real(cid, what))

    monkeypatch.setattr(fake_chain, "lifecycle", lifecycle)
    assert call("canister_stop", canister="api")["ok"]
    assert Canister["api"] is None



def test_an_early_sweep_armed_over_a_late_one_ends_with_a_single_timer():
    from op import run
    uploading()  # a hold to the hour, and its sweep at the hour
    t0 = state["now"]

    def fire(secs):
        state["timers"].remove((secs, wasms.sweep))
        run(wasms.sweep())

    state["now"] = t0 + 10
    wasms.arm(100)  # an earlier sweep, a retry say, over the one at the hour
    state["now"] = t0 + 110
    fire(100)  # arms the next for the hold's end
    state["now"] = t0 + 120
    assert wasms.extend("dev", "upload:1") == t0 + 120 + wasms.UPLOAD_SECS  # the page still sending
    state["now"] = t0 + wasms.UPLOAD_SECS
    fire(wasms.UPLOAD_SECS)  # the first timer, at the hour
    fire(wasms.UPLOAD_SECS - 110)  # the one the early sweep armed, due at the same time
    assert [t for t in state["timers"] if t[1] is wasms.sweep] == [(120, wasms.sweep)]

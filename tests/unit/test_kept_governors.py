"""The conductor keeps the id of every Baton and multisig it created, installed or was told of, and a dropped row does not
take one out: a Baton stays a Baton to every check, whatever row names it now. Anyone but a controller of the conductor
calls, browses, starts, stops, snapshots or restores through the conductor only a stand's own canister that runs code
the conductor knows."""

from fake_chain import ANONYMOUS, state
from kit import call, grant
from model import (KEPT_FROM, Canister, Deployment, Event, Governor, Stand, _system, keep_governor, orchestra,
                   reindex_batch, reindex_pending)
from test_reach import BATON_WASM, baton_stand

REACHED = (("call_canister", {"method": "add_commander", "arg": "{}"}), ("canister_browse", {}), ("canister_stop", {}),
           ("canister_start", {}), ("canister_snapshot", {}), ("canister_restore", {}))
REFUSED = ("is a Baton or a multisig: only a controller of the conductor may",
           "is a Baton, a multisig, an adopted canister or one of the conductor's own canisters: only a controller")


def refused(out):
    return any(r in out.get("error", "") for r in REFUSED)


def a_baton_the_conductor_installed():
    baton_stand()
    assert call("canister_create", stand="d2", name="d2-baton", wasm=BATON_WASM)["ok"]
    cid = Canister["d2-baton"].canister_id
    assert Governor[cid].kind == "baton" and Governor[cid].stand_id == Stand["d2"]._id
    return cid


def test_a_batons_row_is_dropped_by_a_controller_only_and_its_id_stays_kept():
    cid = a_baton_the_conductor_installed()
    grant("ann", "stand:d2", "canister.delete", "canister.create")
    out = call("canister_delete", "ann", canister="d2-baton")
    assert "'d2-baton' is a Baton or a multisig: only a controller of the conductor may drop the row of it" in out["error"]
    out = call("canister_delete", "ann", canister="multisig") if Canister["multisig"].stand.name == "d2" else None
    assert "'multisig' is a Baton or a multisig" in out["error"]
    assert Canister["d2-baton"] and Canister["multisig"]
    assert call("canister_delete", canister="d2-baton")["ok"]  # a controller may
    assert Canister["d2-baton"] is None and Governor[cid].kind == "baton"


def test_a_baton_registered_again_under_another_name_is_reached_by_a_controller_only():
    cid = a_baton_the_conductor_installed()
    assert call("canister_delete", canister="d2-baton")["ok"]
    grant("ann", "stand:d2", "canister.create", "canister.call", "canister.browse", "canister.lifecycle",
          calls=[{"canister_id": cid, "method": "add_commander"}])
    assert call("canister_register", "ann", stand="d2", name="x", canister_id=cid)["ok"]
    state["replies"][(cid, "add_commander")] = '{"ok": true}'
    state["replies"][(cid, "__browse__")] = "{}"
    state["calls"].clear()
    for op, extra in REACHED:
        out = call(op, "ann", canister="x", **extra)
        assert refused(out), (op, out)
    assert not state["calls"]
    for who in ("ann", "ctl"):  # vouched for by a controller, it is still a Baton
        call("canister_register", who, stand="d2", name="x", canister_id=cid)
        assert refused(call("call_canister", "ann", canister="x", method="add_commander", arg="{}"))
    assert call("call_canister", canister="x", method="add_commander", arg="{}")["ok"]  # a controller may


def test_a_config_call_to_a_batons_id_is_refused_once_its_row_is_gone():
    cid = a_baton_the_conductor_installed()
    assert call("canister_delete", canister="d2-baton")["ok"]
    grant("ops", "orchestra", "*")  # orchestra-wide, but not a controller of the conductor
    to_it = [{"canister": cid, "method": "add_commander", "text": True, "arg": "{}"}]
    out = call("canister_create", "ops", stand="d2", name="y", wasm="app@1", config=to_it)
    assert f"the config call add_commander goes to {cid}, a Baton, a multisig or an adopted canister" in out["error"]
    assert "a Baton, a multisig or an adopted canister" in call("canister_set", "ops", canister="c2", config=to_it)["error"]
    assert Canister["y"] is None and Canister["c2"].config == []


def test_only_a_stands_own_canister_running_known_code_is_reached_by_anyone_but_a_controller():
    baton_stand()
    calls = [{"canister_id": cid, "method": "add_commander"} for cid in ("c1-id", "r-id", "v-id")]
    grant("ann", "stand:d1", "canister.create", "canister.call", "canister.browse", "canister.lifecycle", calls=calls)
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="r-id")["ok"]  # somebody registered
    assert call("canister_register", stand="d1", name="adopted", canister_id="v-id")["ok"]  # code it does not know
    assert Canister["adopted"].vouched and not Canister["theirs"].vouched
    for cid in ("c1-id", "r-id", "v-id"):
        state["replies"][(cid, "add_commander")] = '{"ok": true}'
        state["replies"][(cid, "__browse__")] = "{}"
        state["canisters"].setdefault(cid, {"status": "running", "snapshots": [], "module_hash": "", "controllers": []})
    Canister["c1"].wasm = "app@1"
    for name in ("theirs", "adopted"):
        for op, extra in REACHED:
            assert refused(call(op, "ann", canister=name, **extra)), (name, op)
    for op, extra in REACHED[:2]:
        assert call(op, "ann", canister="c1", **extra)["ok"], op  # the stand's own, created by the conductor
    for op, extra in REACHED[:2]:
        assert call(op, canister="adopted", **extra)["ok"], op  # a controller may


def test_the_kept_ids_are_filled_after_an_upgrade_from_what_the_rows_say():
    baton_stand()  # d1-baton and the multisig, rows from before Governor
    gone = Event(type="canister_create", caller="ann", canister_id="old-baton-id", stand_id=Stand["d1"]._id,
                 payload={"stand": "d1", "name": "old-baton", "wasm": BATON_WASM})
    Deployment(canister="moved", canister_id="moved-id", wasm=BATON_WASM, wasm_hash="h", previous="app@1")
    Event(type="canister_create", canister_id="app-id", payload={"wasm": "app@1"})
    Event(type="orchestra_up", payload={"sections": [{"name": "s", "stands": [{"name": "t", "canisters": [
        {"name": "t-baton", "canister_id": "sheet-baton-id", "adopted": True, "wasm": BATON_WASM},
        {"name": "t-api", "canister_id": "sheet-api-id", "wasm": "app@1"}]}]}]})  # a sheet kept whole in the audit
    orchestra().multisig_id = "msig-now"
    assert not list(Governor.load_some(1, 10)) and gone
    _system("governors", 0)
    assert reindex_pending() == ["indexes"]
    for _ in range(20):
        if reindex_batch():
            break
    assert not reindex_pending()
    kept = {g.canister_id: g.kind for g in Governor.load_some(1, 100)}
    assert kept == {"b1-id": "baton", "msig": "multisig", "old-baton-id": "baton", "moved-id": "baton",
                    "sheet-baton-id": "baton", "msig-now": "multisig"}
    assert Governor["old-baton-id"].stand_id == Stand["d1"]._id
    assert len(KEPT_FROM) == 3 and _system("governors") == 3


def test_a_kept_id_is_never_given_another_kind_or_a_placeholder():
    keep_governor("b-id", "baton")
    keep_governor("b-id", "multisig")
    keep_governor("$canister:multisig", "multisig")
    keep_governor("", "baton")
    assert [(g.canister_id, g.kind) for g in Governor.load_some(1, 10)] == [("b-id", "baton")]


def test_the_multisig_a_sheet_names_is_kept_once_the_orchestra_is_built():
    from fake_chain import run_timers
    from test_up import setup, sheet

    setup()
    assert call("orchestra_up", **sheet())["ok"]
    run_timers()
    assert orchestra().multisig_id == "can-1" and Governor["can-1"].kind == "multisig"


def test_a_stand_release_moves_no_baton_whatever_row_names_it():
    from test_releases import RELEASE, stand

    stand()
    keep_governor("old-baton-id", "baton", Stand["d1"]._id)
    Canister(name="d1-old", canister_id="old-baton-id", adopted=True, vouched=True, status="ready").stand = Stand["d1"]
    out = call("stand_release_preview", **RELEASE)
    assert {m["role"] for m in out["members"]} == {"backend", "frontend"}, out
    out = call("stand_release_preview", **{**RELEASE, "members": {"old": {"wasm": "app@2"}}})
    assert "no canister for role(s) old" in out["error"]


def backfill():
    _system("governors", 0)
    _system("governors_from", 1)
    for n in range(1, 200):
        if reindex_batch():
            return n
    raise AssertionError("the backfill did not end")


def kept_ids():
    return {g.canister_id: g.kind for g in Governor.load_some(1, 200)}


def test_the_backfill_reads_labels_only_from_events_whose_op_installs_them():
    stand = Stand(name="own-stand")
    unread = [{"canister_id": "victim-id", "wasm": BATON_WASM}]  # an argument an earlier conductor kept unread
    Event(type="canister_start", canister_id="c2-id", payload={"canister": "c2", "wasm": BATON_WASM, "x": unread})
    Event(type="canister_set", canister_id="c3-id", stand_id=stand._id, payload={"wasm_key": BATON_WASM, "x": unread})
    Event(type="canister_create", canister_id="made-id", payload={"wasm": BATON_WASM, "x": unread})
    Event(type="canister_upgrade", canister_id="moved-id", payload={"canister": "m", "wasm": "orchestration-multisig@1.9.0"})
    Event(type="canister_upgrade_failed", canister_id="tried-id", payload={"wasm": BATON_WASM})
    Event(type="orchestra_up", payload={"sections": [{"stands": [{"canisters": [
        {"canister_id": "sheet-id", "wasm": BATON_WASM}]}]}], "wasm": BATON_WASM})
    Event(type="upgraded", canister_id="u06-id", payload={"wasm_key": BATON_WASM, "v06": 7})  # 0.6's, carried over
    Event(type="upgraded", canister_id="fake06-id", payload={"wasm_key": BATON_WASM})  # not carried: no 0.6 id
    Event(type="plan_item_applied", payload={"v06": 8, "target": {"canister_id": "t06-id", "wasm_key": BATON_WASM}})
    Event(type="canister_create", canister_id="c06-id", payload={"wasm": BATON_WASM, "v06": 9})  # the op's own label
    backfill()
    assert kept_ids() == {"made-id": "baton", "moved-id": "multisig", "sheet-id": "baton", "u06-id": "baton",
                          "t06-id": "baton", "c06-id": "baton"}


def test_a_v06_a_caller_sent_does_not_make_an_event_one_the_migration_carried():
    victim = [{"canister_id": "victim-id", "wasm": BATON_WASM}]
    Event(type="canister_start", canister_id="c2-id", payload={"canister": "c2", "v06": 1, "x": victim})
    Event(type="canister_create", canister_id="made-id", payload={"wasm": BATON_WASM, "v06": 1, "x": victim})
    Event(type="me_set", payload={"v06": 2, "wasm_key": BATON_WASM, "x": victim})
    Event(type="upgraded", canister_id="u06-id", payload={"wasm_key": BATON_WASM, "v06": 3})  # carried over
    Event(type="plan_item_applied", payload={"v06": 4, "target": {"canister_id": "t06-id", "wasm_key": BATON_WASM}})
    backfill()
    assert kept_ids() == {"made-id": "baton", "u06-id": "baton", "t06-id": "baton"}


def test_only_a_canister_id_is_kept():
    for who in ("user-ann", ANONYMOUS, "$canister:x", "", None, 5):
        keep_governor(who, "baton")
    assert kept_ids() == {}
    keep_governor("b-id", "baton")
    assert kept_ids() == {"b-id": "baton"}


def test_one_message_of_the_backfill_stops_past_its_budget_and_reads_one_row_at_least():
    from model import KEPT_BUDGET

    for n in range(7):
        Event(type="canister_create", canister_id=f"b{n}-id", payload={"wasm": BATON_WASM, "big": "x" * 1000})
    rows = []
    state["instructions"] = lambda: 4_000_000_000 * len(rows)  # each row read costs 4 B instructions
    real = Event.load

    def load(id):
        rows.append(id)
        return real(id)

    Event.load = load
    try:
        _system("props_moved", 1)
        _system("governors", 2)  # the events
        _system("governors_from", 1)
        reindex_batch()
        assert len(rows) == 3 and _system("governors_from") == 4  # 12 B > the 10 B budget after the third row
        state["instructions"] = lambda: 2 * KEPT_BUDGET  # over the budget from the start of a message
        reindex_batch()
        assert len(rows) == 4 and _system("governors_from") == 5  # one row all the same
        while not reindex_batch():
            pass
    finally:
        Event.load = real
    assert set(kept_ids()) == {f"b{n}-id" for n in range(7)} and not reindex_pending()

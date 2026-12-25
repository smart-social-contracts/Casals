import limits
import rounds
from fake_chain import run_timers, state
from ic_python_db import Database
from kit import call, grant
from model import Canister, Section, Stand, orchestra
from test_canisters import catalog
from test_stands import tenants

TC = 10**12
STAND = {k: v for k, v in limits.DEFAULTS.items() if k not in limits.ORCHESTRA_ONLY}


def realm():
    """A built template stand whose backend holds stand.create on it, as a realm's does."""
    tenants()
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    return Canister["t1-backend"].canister_id


def spendable(cycles):
    orchestra().reserve = state["balance"] - cycles


def test_a_grant_holder_cannot_create_into_the_reserve():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    spendable(TC)
    out = call("canister_create", "ann", stand="d1", name="api", wasm="app@1")
    assert "would leave the treasury under its reserve" in out["error"] and "add cycles" in out["error"]
    assert Canister["api"] is None
    spendable(2 * TC)
    assert call("canister_create", "ann", stand="d1", name="api", wasm="app@1")["ok"]


def test_a_controller_may_take_the_default_deposit_out_of_the_reserve():
    catalog()
    spendable(TC)
    assert call("canister_create", stand="d1", name="api", wasm="app@1")["ok"]
    Stand["d1"].policy = {"create": 50 * TC}
    assert "under its reserve" in call("canister_create", stand="d1", name="big", wasm="app@1")["error"]


def test_the_stand_backend_cannot_grow_its_stand_into_the_reserve():
    backend = realm()
    spendable(TC)
    out = call("stand_grow", backend, stand="t1", members=["{stand}-worker-1"])
    assert "would leave the treasury under its reserve" in out["error"]
    assert Stand["t1"].members == [] and rounds.queue == []
    spendable(10 * TC)
    assert call("stand_grow", backend, stand="t1", members=["{stand}-worker-1"])["ok"]
    run_timers()
    assert Canister["t1-worker-1"].status == "ready"


def test_a_stand_creates_at_most_its_daily_limit():
    backend = realm()
    assert Stand["t1"].created == {"day": limits.today(), "count": 2}
    assert call("orchestra_set", limits={"stand_creations_per_day": 4})["ok"]
    assert call("stand_grow", backend, stand="t1", members=["{stand}-worker-1", "{stand}-worker-2"])["ok"]
    run_timers()
    out = call("stand_grow", backend, stand="t1", members=["{stand}-worker-3"])
    assert "has created 4 canisters today" in out["error"] and "stand_creations_per_day) is 4" in out["error"]
    assert "midnight UTC" in out["error"] and Canister["t1-worker-3"] is None
    state["now"] += limits.DAY
    assert call("stand_grow", backend, stand="t1", members=["{stand}-worker-3"])["ok"]
    run_timers()
    assert Canister["t1-worker-3"].status == "ready" and limits.count_today(Stand["t1"].created) == 1


def test_the_build_holds_the_daily_limit_when_the_stand_filled_up_meanwhile():
    backend = realm()
    grant("ann", "stand:t1", "canister.create")
    Stand["t1"].limits = {"stand_creations_per_day": 3}
    assert call("stand_grow", backend, stand="t1", members=["{stand}-worker-1"])["ok"]
    assert call("canister_create", "ann", stand="t1", name="extra", wasm="app@1")["ok"]
    run_timers()
    assert "stand_creations_per_day) is 3" in Stand["t1"].build_error
    assert not Canister["t1-worker-1"].canister_id


def test_a_failed_creation_is_not_counted():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    state["fail"]["create"] = "subnet full"
    assert "subnet full" in call("canister_create", "ann", stand="d1", name="api", wasm="app@1")["error"]
    assert limits.count_today(Stand["d1"].created) == 0


def test_a_stand_holds_at_most_its_limit():
    backend = realm()
    assert call("section_set", section="Tenants", limits={"stand_canisters": 3})["ok"]
    assert call("stand_grow", backend, stand="t1", members=["{stand}-worker-1"])["ok"]
    run_timers()
    out = call("stand_grow", backend, stand="t1", members=["{stand}-worker-2"])
    assert "would hold 4 canisters; its limit (stand_canisters) is 3" in out["error"] and "stand_set" in out["error"]
    grant("ann", "stand:t1", "canister.create")
    assert "stand_canisters" in call("canister_create", "ann", stand="t1", name="extra", wasm="app@1")["error"]
    assert call("stand_set", stand="t1", limits={"stand_canisters": 4})["ok"]
    assert call("canister_create", "ann", stand="t1", name="extra", wasm="app@1")["ok"]


def test_a_controller_is_not_held_to_the_limits():
    realm()
    orchestra().limits = {"stand_canisters": 2, "stand_creations_per_day": 0}
    spendable(0)
    assert call("stand_grow", stand="t1", members=["{stand}-worker-1"])["ok"]
    run_timers()
    assert Canister["t1-worker-1"].status == "ready" and Stand["t1"].asked_by == "ctl"
    assert call("canister_create", stand="t1", name="extra", wasm="app@1")["ok"]


def test_a_refused_new_stand_leaves_nothing_behind():
    tenants()
    grant("installer", "section:Tenants", "stand.create")
    spendable(3 * TC)
    out = call("stand_create", "installer", section="Tenants", name="r1")
    assert "2 canisters on stand 'r1'" in out["error"] and "under its reserve" in out["error"]
    assert Stand["r1"] is None and state["timers"] == []
    spendable(4 * TC)
    assert call("stand_create", "installer", section="Tenants", name="r1")["created"]
    run_timers()
    assert Stand["r1"].built_at and limits.count_today(Stand["r1"].created) == 2


def test_limits_are_a_controllers_setting_and_shown_with_their_defaults():
    tenants()
    grant("ops", "orchestra", "*")
    for op, args in (("orchestra_set", {}), ("section_set", {"section": "Tenants"}), ("stand_set", {"stand": "d1"})):
        out = call(op, "ops", **args, limits={"stand_canisters": 500})
        assert "only a controller of the conductor sets limits" in out["error"], op
    assert orchestra().limits == {} and Section["Tenants"].limits == {} and Stand["d1"].limits == {}
    assert "unknown limits: canisters" in call("orchestra_set", limits={"canisters": 1})["error"]
    assert "whole number" in call("stand_set", stand="d1", limits={"stand_canisters": -1})["error"]
    assert "whole number" in call("stand_set", stand="d1", limits={"stand_canisters": True})["error"]
    view = call("orchestra_get")
    assert view["limits"] == view["limit_defaults"] == limits.DEFAULTS
    assert call("orchestra_set", limits={"stand_creations_per_day": 20})["ok"]
    assert call("section_set", section="s1", limits={"stand_canisters": 50})["ok"]
    view = call("orchestra_get")
    assert view["limits"] == {**limits.DEFAULTS, "stand_creations_per_day": 20}
    assert next(s for s in view["sections"] if s["name"] == "s1")["limits"] == {"stand_canisters": 50}
    d1 = next(s for s in view["stands"] if s["name"] == "d1")
    assert d1["limits"] == {**STAND, "stand_canisters": 50, "stand_creations_per_day": 20}
    assert d1["created_today"] == 0


def test_the_sheet_sets_the_limits():
    from test_up import setup, sheet

    setup()
    doc = sheet(limits={"stand_creations_per_day": 30})
    doc["sections"][1]["limits"] = {"stand_canisters": 12}
    doc["sections"][1]["stands"][0]["limits"] = {"stand_canisters": 6}
    assert call("orchestra_up", **doc)["ok"]
    assert orchestra().limits == {"stand_creations_per_day": 30}
    assert Section["App"].limits == {"stand_canisters": 12} and Stand["Hello"].limits == {"stand_canisters": 6}
    assert call("orchestra_export")["sections"][1]["limits"] == {"stand_canisters": 12}


def test_the_sheet_cannot_set_an_unknown_limit():
    from test_up import setup, sheet

    setup()
    doc = sheet()
    doc["sections"][1]["stands"][0]["limits"] = {"stand_cycles": 6}
    assert "unknown limits: stand_cycles" in call("orchestra_up", **doc)["error"]
    assert Section["App"] is None


def test_a_stand_stored_by_the_release_before_loads_with_no_limits_of_its_own():
    tenants()
    db = Database.get_instance()
    stand = Stand["d1"]
    row = {k: v for k, v in db.load("Stand", stand._id).items() if k not in ("limits", "created", "asked_by")}
    db.save("Stand", stand._id, row)
    o = orchestra()
    db.save("Orchestra", o._id, {k: v for k, v in db.load("Orchestra", o._id).items() if k != "limits"})
    loaded = Stand.load(stand._id)
    assert (loaded.limits, loaded.created, loaded.asked_by) == ({}, {}, "")
    assert limits.of_stand(loaded) == STAND


def low_canister():
    """A canister under its policy minimum, which the monitor asks the conductor to top up."""
    from test_cycles_and_reads import funded

    cid = funded()
    orchestra().monitor = {"principal": "mon"}
    state["canisters"][cid]["cycles"] = 0
    return cid


def test_a_canister_is_topped_up_at_most_its_daily_limit():
    cid = low_canister()
    Stand["d1"].limits = {"canister_topups_per_day": 3}
    for _ in range(3):
        assert call("cycles_top_up", "mon", canister="api")["topped_up"][0]["topped_up"] == 5 * 10**11
        state["canisters"][cid]["cycles"] = 0
    before = state["balance"]
    out = call("cycles_top_up", "mon", canister="api")
    assert "'api' may get 3 top-ups of 0.5 TC a day (canister_topups_per_day); it had 3 today" in out["error"]
    assert "so 0 (0 TC) are left until midnight UTC" in out["error"]
    assert "insufficient treasury" not in out["error"] and state["balance"] == before
    grant("ann", "stand:d1", "cycles.top_up")
    assert "it had 3 today" in call("cycles_top_up", "ann", canister="api", amount=100)["error"]
    state["now"] += limits.DAY
    assert call("cycles_top_up", "mon", canister="api")["topped_up"][0]["topped_up"] == 5 * 10**11


def test_the_operator_sees_once_a_day_that_a_canister_reached_its_top_up_limit():
    from model import Event, each

    low_canister()
    orchestra().limits = {"canister_topups_per_day": 1}
    call("cycles_top_up", "mon", canister="api")
    state["canisters"][Canister["api"].canister_id]["cycles"] = 0
    for _ in range(3):
        assert "may get 1 top-ups" in call("cycles_top_up", "mon", canister="api")["error"]
    noted = [e for e in each(Event) if e.type == "topup_limit_reached"]
    assert [(e.canister_id, e.payload) for e in noted] == [
        (Canister["api"].canister_id, {"canister": "api", "stand": "d1", "canister_topups_per_day": 1})]
    assert [e["type"] for e in call("orchestra_events")["events"]][0] == "topup_limit_reached"
    row = next(r for r in call("cycles_get")["canisters"] if r["name"] == "api")
    assert (row["topups_today"], row["topups_per_day"]) == (1, 1)


def test_a_stand_top_up_moves_nothing_when_one_canister_is_at_its_limit():
    low_canister()
    grant("ann", "stand:d1", "cycles.top_up")
    call("canister_create", stand="d1", name="api2", wasm="app@1")
    Canister["api"].topups = {"day": limits.today(), "count": limits.DEFAULTS["canister_topups_per_day"]}
    before = state["balance"]
    assert "'api' may get 8 top-ups" in call("cycles_top_up", "ann", stand="d1", amount=100)["error"]
    assert state["balance"] == before and limits.count_today(Canister["api2"].topups) == 0
    # The monitor asks per canister, so a busy one does not hold up the others.
    state["canisters"][Canister["api2"].canister_id]["cycles"] = 0
    assert call("cycles_top_up", "mon", canister="api2")["topped_up"][0]["topped_up"] == 5 * 10**11


def test_a_top_up_counts_by_its_size_in_the_orchestras_top_up():
    cid = low_canister()  # the orchestra's policy tops up 0.5 TC; the default limit is 8 a day
    grant("ann", "stand:d1", "cycles.top_up")
    assert call("cycles_top_up", "ann", canister="api", amount=8 * 5 * 10**11)["ok"]
    assert limits.count_today(Canister["api"].topups) == 8
    state["canisters"][cid]["cycles"] = 0
    assert "it had 8 today" in call("cycles_top_up", "mon", canister="api")["error"]
    state["now"] += limits.DAY
    before = state["balance"]
    out = call("cycles_top_up", "ann", canister="api", amount=8 * 5 * 10**11 + 1)
    assert "this one counts as 9, so 8 (4 TC) are left until midnight UTC" in out["error"]
    assert state["balance"] == before and limits.count_today(Canister["api"].topups) == 0
    assert call("cycles_top_up", "ann", canister="api", amount=5 * 10**11 + 1)["ok"]
    assert limits.count_today(Canister["api"].topups) == 2
    state["canisters"][cid]["cycles"] = 0
    assert call("cycles_top_up", "mon", canister="api")["topped_up"][0]["topped_up"] == 5 * 10**11
    assert limits.count_today(Canister["api"].topups) == 3


def test_a_policy_its_commanders_set_does_not_make_a_large_top_up_one():
    cid = low_canister()  # the orchestra tops up 0.5 TC
    grant("ann", "stand:d1", "cycles.top_up", "canister.config", "stand.edit")
    assert call("canister_set", "ann", canister="api", policy={"min": 10**14, "topup": 50 * 10**12})["ok"]
    assert call("stand_set", "ann", stand="d1", policy={"topup": 50 * 10**12})["ok"]
    before = state["balance"]
    out = call("cycles_top_up", "ann", canister="api", amount=50 * 10**12)
    assert "'api' may get 8 top-ups of 0.5 TC a day" in out["error"] and "this one counts as 100" in out["error"]
    state["canisters"][cid]["cycles"] = 0
    assert "counts as 100" in call("cycles_top_up", "mon", canister="api")["error"]  # the monitor's refill too
    assert state["balance"] == before


def test_a_policy_is_cycles_and_its_creation_deposit_is_at_most_the_orchestras():
    low_canister()
    grant("ann", "stand:d1", "canister.config", "stand.edit")
    for bad in ({"min": -1}, {"topup": "5"}, {"floor": 1}, {"min": True}, ["min"]):
        assert "a policy is an object of min, topup, create" in call("canister_set", "ann", canister="api",
                                                                     policy=bad)["error"], bad
        assert "a policy is an object" in call("stand_set", "ann", stand="d1", policy=bad)["error"], bad
    out = call("stand_set", "ann", stand="d1", policy={"create": 3 * 10**12})
    assert "a policy's creation deposit is at most the orchestra's, 2 TC" in out["error"]
    assert call("stand_set", "ann", stand="d1", policy={"create": 2 * 10**12})["ok"]
    assert call("stand_set", stand="d1", policy={"create": 30 * 10**12})["ok"]  # a controller of the conductor may


def test_without_a_top_up_amount_a_top_up_counts_in_tera_cycles():
    low_canister()
    orchestra().policy = {}
    grant("ann", "stand:d1", "cycles.top_up")
    assert call("cycles_top_up", "ann", canister="api", amount=25 * 10**11)["ok"]
    assert limits.count_today(Canister["api"].topups) == 3
    assert "top-ups of 1 TC a day" in call("cycles_top_up", "ann", canister="api", amount=6 * 10**12)["error"]


def test_a_controller_tops_up_past_the_limit_and_the_reserve_holds_as_before():
    low_canister()
    Canister["api"].topups = {"day": limits.today(), "count": 99}
    assert call("cycles_top_up", canister="api", amount=100)["topped_up"] == [{"canister": "api", "topped_up": 100}]
    assert "insufficient treasury" in call("cycles_top_up", canister="api", amount=10**15)["error"]
    assert limits.count_today(Canister["api"].topups) == 100


def test_a_failed_top_up_is_not_counted():
    low_canister()
    state["fail"]["deposit"] = "rejected"
    assert "rejected" in call("cycles_top_up", "mon", canister="api")["error"]
    assert limits.count_today(Canister["api"].topups) == 0


def test_the_treasury_refills_a_stands_own_canisters_not_one_somebody_registered():
    low_canister()
    grant("ann", "stand:d1", "canister.create", "cycles.top_up")
    assert call("canister_register", "ann", stand="d1", name="mine", canister_id="m-id")["ok"]
    state["canisters"]["m-id"] = {"controllers": ["ann"], "cycles": 0, "module_hash": "", "status": "running"}
    Canister["mine"].policy = {"min": 10**12, "topup": 10**12}
    before = state["balance"]
    assert "'mine' is not its stand's own" in call("cycles_top_up", "ann", canister="mine", amount=10**12)["error"]
    assert "'mine' is not its stand's own" in call("cycles_top_up", "mon", canister="mine")["error"]
    out = call("cycles_top_up", "ann", stand="d1", amount=10**11)
    assert [r["canister"] for r in out["topped_up"]] == ["api"]  # the stand's own only
    assert state["balance"] == before - 10**11 and state["canisters"]["m-id"]["cycles"] == 0
    assert call("cycles_top_up", canister="mine", amount=10**11)["ok"]  # a controller of the conductor may


def test_the_monitor_refills_the_orchestras_page_store_and_multisig():
    low_canister()
    o = orchestra()
    o.frontend_id, o.store_id, o.multisig_id = "page", "store", "msig"
    conductor = Stand(name="conductor")
    conductor.section = Section["s1"]
    for name, cid in (("casals-frontend", "page"), ("casals-store", "store"), ("multisig", "msig")):
        Canister(name=name, canister_id=cid, adopted=True, status="ready", policy={"min": 10**12, "topup": 10**11}).stand = conductor
        state["canisters"][cid] = {"controllers": ["conductor"], "cycles": 0, "module_hash": "", "status": "running"}
    grant("ann", "stand:conductor", "cycles.top_up")
    grant("ops", "orchestra", "cycles.top_up")
    for name in ("casals-frontend", "casals-store", "multisig"):
        assert call("cycles_top_up", "mon", canister=name)["topped_up"][0]["topped_up"] == 10**11, name
        assert "is not its stand's own" in call("cycles_top_up", "ann", canister=name, amount=1)["error"], name
        assert call("cycles_top_up", "ops", canister=name, amount=1)["ok"], name


def test_a_registered_canister_counts_toward_the_stands_holding():
    catalog()
    Stand["d1"].limits = {"stand_canisters": 2}
    grant("ann", "stand:d1", "canister.create", "canister.config")
    grant("ann", "stand:d2", "canister.config")
    assert call("canister_register", "ann", stand="d1", name="r1", canister_id="r1-id")["ok"]  # c1 and r1
    assert "stand_canisters" in call("canister_register", "ann", stand="d1", name="r2", canister_id="r2-id")["error"]
    assert "stand_canisters" in call("canister_set", "ann", canister="c2", stand="d1")["error"]  # nor by a move
    assert call("canister_register", stand="d1", name="r2", canister_id="r2-id")["ok"]  # a controller may


def test_a_stand_top_up_counts_every_canister_before_its_cycles_move(monkeypatch):
    import fake_chain
    from test_cycles_and_reads import funded

    cid = funded()
    second = call("canister_create", stand="d1", name="api2", wasm="app@1", controllers=["$self", "$this", "msig"])
    state["canisters"][second["canister_id"]]["controllers"] = ["conductor"]
    Stand["d1"].limits = {"canister_topups_per_day": 1}
    grant("ann", "stand:d1", "cycles.top_up")
    real, inside = fake_chain.deposit, []

    def deposit(to, cycles):
        if to == cid and not inside:  # a top-up of api2 while the stand's deposit to api is in flight
            inside.append(call("cycles_top_up", "ann", canister="api2", amount=5 * 10**11))
        return (yield from real(to, cycles))

    monkeypatch.setattr(fake_chain, "deposit", deposit)
    assert call("cycles_top_up", "ann", stand="d1", amount=5 * 10**11)["ok"]
    assert "'api2' may get 1 top-ups" in inside[0]["error"]
    assert [limits.count_today(Canister[n].topups) for n in ("api", "api2")] == [1, 1]


def test_what_a_stand_top_up_counted_for_canisters_it_did_not_reach_is_taken_back():
    from test_cycles_and_reads import funded

    funded()
    call("canister_create", stand="d1", name="api2", wasm="app@1", controllers=["$self", "$this", "msig"])
    grant("ann", "stand:d1", "cycles.top_up")
    state["fail"]["deposit"] = "the ledger is down"
    assert "the ledger is down" in call("cycles_top_up", "ann", stand="d1", amount=5 * 10**11)["error"]
    assert [limits.count_today(Canister[n].topups) for n in ("api", "api2")] == [0, 0]

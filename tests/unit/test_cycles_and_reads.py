import json

import cycles
from batons import READS
from fake_chain import ANONYMOUS, state
from kit import call, grant
from model import Canister, Event, Stand, each, orchestra, wire
from op import run
from test_canisters import catalog, created


def funded():
    cid = created()
    state["canisters"][cid]["controllers"] = ["conductor"]
    o = orchestra()
    o.reserve, o.policy = 10**13, {"min": 3 * 10**12, "topup": 5 * 10**11}
    Canister["c1"].delete()
    Canister["c2"].delete()
    return cid


def test_policy_inherits_per_field():
    funded()
    c = Canister["api"]
    c.stand.section.policy = {"topup": 7}
    c.policy = {"min": 3}
    assert cycles.policy(c) == {"min": 3, "topup": 7}


def test_refresh_converts_icp_and_stores_balances():
    cid = funded()
    state["icp"] = 5
    out = call("cycles_refresh")
    assert out["converted"] == 500 and out["canisters"][0]["cycles"] == 2 * 10**12
    assert out["treasury"]["reserve"] == 10**13 and orchestra().balances_at
    grant("ann", "stand:d2", "canister.deploy")
    assert call("cycles_get", "ann")["canisters"] == []
    assert state["canisters"][cid]["cycles"] == 2 * 10**12


def test_icp_sent_and_not_minted_yet_is_asked_about_again():
    funded()
    state["icp"], state["replies"]["notify_top_up"] = 5, Exception("the canister is stopped")
    for _ in range(2):
        out = call("cycles_refresh")
        assert out["ok"] and out["converted"] == 0 and out["canisters"][0]["cycles"] == 2 * 10**12
        assert "ledger block 0 is not converted yet" in out["not_converted"] and out["not_converted"] in state["log"][-1]
        state["icp"] = 7
    assert call("cycles_send", account="me", amount=1)["sent"] == 1
    assert orchestra().icp_blocks == [0] and state["icp"] == 7  # nothing more is sent
    del state["replies"]["notify_top_up"]
    out = call("cycles_refresh")
    assert out["converted"] == 1200 and "not_converted" not in out and orchestra().icp_blocks == []
    assert call("cycles_refresh")["converted"] == 0


def test_a_final_refusal_ends_the_wait_for_a_block():
    funded()
    state["icp"], state["replies"]["notify_top_up"] = 5, "Refunded"
    assert call("cycles_refresh")["not_converted"] == "the ICP of ledger block 0 was not converted: Refunded"
    assert orchestra().icp_blocks == []
    orchestra().icp_blocks, state["icp"] = [0], 7
    out = call("cycles_refresh")
    assert out["ok"] and out["converted"] == 0 and orchestra().icp_blocks == []
    assert "ledger block 0 " in state["log"][1] and "ledger block 1 " in state["log"][2]


def test_refresh_reads_the_conductor_and_skips_canisters_it_cannot_read():
    funded()
    Canister(name="self", canister_id="conductor").stand = Stand["d1"]
    call("canister_register", stand="d1", name="foreign", canister_id="nobody-controls-this")
    out = {c["name"]: c["cycles"] for c in call("cycles_refresh")["canisters"]}
    assert out["self"] == state["balance"] and out["foreign"] == 0 and out["api"] == 2 * 10**12

def test_top_up_by_commander_and_monitor():
    cid = funded()
    grant("ann", "stand:d1", "cycles.top_up")
    assert call("cycles_top_up", "ann", canister="api", amount=100)["topped_up"] == [{"canister": "api", "topped_up": 100}]
    orchestra().monitor = {"principal": "mon"}
    out = call("cycles_top_up", "mon", stand="d1", amount=10**15)
    assert out["topped_up"] == [{"canister": "api", "topped_up": 5 * 10**11}]
    state["canisters"][cid]["cycles"] = 4 * 10**12
    assert call("cycles_top_up", "mon", canister="api")["topped_up"][0]["topped_up"] == 0
    assert "insufficient treasury" in call("cycles_top_up", canister="api", amount=10**15)["error"]


def test_the_conductor_holds_the_treasury_and_has_no_policy():
    funded()
    Canister(name="self", canister_id="conductor").stand = Stand["d1"]
    rows_ = {c["name"]: c for c in call("cycles_get")["canisters"]}
    assert rows_["self"]["treasury"] and rows_["self"]["reserve"] == 10**13 and rows_["self"]["min"] == 0
    assert "treasury" not in rows_["api"] and rows_["api"]["min"] == 3 * 10**12
    assert "cannot top itself up" in call("cycles_top_up", canister="self", amount=100)["error"]
    assert [t["canister"] for t in call("cycles_top_up", stand="d1", amount=100)["topped_up"]] == ["api"]
    assert "its floor is the orchestra's reserve" in call("canister_set", canister="self", policy={"min": 1})["error"]
    assert call("canister_set", canister="self", tags=["infra"])["ok"]


def test_send_moves_treasury_out():
    funded()
    state["canisters"]["dest"] = {"controllers": [], "cycles": 0}
    out = call("cycles_send", canister_id="dest", all=True)
    assert out["sent"] == state["canisters"]["dest"]["cycles"] and out["treasury"]["spendable"] == 0


def test_send_pays_a_cycles_ledger_account():
    funded()
    out = call("cycles_send", account="me", amount=10**12)
    assert out["sent"] == state["accounts"]["me"] == 10**12
    assert "insufficient" in call("cycles_send", account="me", amount=10**18)["error"]


def test_subnet_catalogue_refreshes_hourly():
    run(cycles.refresh_subnets())
    assert orchestra().creatable_subnets == ["sub-a", "sub-b"] and state["timers"][0][0] == 3600
    assert call("orchestra_get")["creatable_subnets"] == ["sub-a", "sub-b"]
    assert call("subnet_list", ANONYMOUS)["subnets"] == ["sub-a", "sub-b"]
    orchestra().subnets = ["sub-b"]
    assert call("subnet_list", ANONYMOUS)["subnets"] == ["sub-b"]


def test_orchestra_reads_settings_and_scopes():
    funded()
    grant("ann", "stand:d1", "canister.deploy")
    grant("ops", "orchestra", "orchestra.settings", "alias.manage")
    assert call("orchestra_set", "ops", name="Demo", currency="EUR")["ok"]
    call("alias_set", "ops", principal="ann", name="Ann")
    call("me_set", "ann", email="ann@example.org")
    mine = call("orchestra_get", "ann")
    assert (mine["name"], mine["currency"], mine["aliases"], mine["scoped"]) == ("Demo", "EUR", {"ann": "Ann"}, True)
    assert [c["name"] for c in mine["canisters"]] == ["api"] and mine["contacts"] == {}
    assert [s["name"] for s in mine["stands"]] == ["d1"] and len(mine["sections"]) == 1
    assert mine["email"] == "ann@example.org"
    assert call("orchestra_get", "ops")["contacts"] == {"ann": "ann@example.org"}
    call("alias_set", "ops", principal="ann", name=None)
    call("me_set", "ann", email="")
    assert orchestra().aliases == {} and orchestra().contacts == {}


def test_settings_holders_set_the_monitor_and_it_sees_every_status():
    cid = funded()
    orchestra().monitor = {}
    call("canister_register", stand="d1", name="foreign", canister_id="nobody-controls-this")
    grant("ops", "orchestra", "orchestra.settings")
    grant("ann", "stand:d1", "orchestra.settings")
    assert "needs orchestra.settings" in call("orchestra_set", "ann", monitor={"principal": "mon"})["error"]
    out = call("orchestra_set", "ops", monitor={"principal": "mon", "url": "https://mon.example/"})
    assert out["monitor"] == {"principal": "mon", "url": "https://mon.example/v1/conductor"}
    assert out["unreachable"] == ["foreign"] and state["canisters"][cid]["viewers"] == ["conductor", "mon"]
    assert "unreachable" not in call("orchestra_set", "ops", monitor={"principal": "mon", "url": "https://mon.example"})
    assert call("orchestra_set", "ops", monitor={})["monitor"] == {}
    assert orchestra().monitor == {}


def test_events_are_filtered_and_scoped():
    funded()
    grant("ann", "stand:d1", "canister.lifecycle")
    call("canister_stop", "ann", canister="api")
    Event(type="other", canister_id="elsewhere")
    assert [e["type"] for e in call("orchestra_events", "ann")["events"]][0] == "canister_stop"
    assert all(e["canister_id"] == Canister["api"].canister_id for e in call("orchestra_events", "ann")["events"])
    assert [e["type"] for e in call("orchestra_events", type="other")["events"]] == ["other"]
    assert len(call("orchestra_events", take=1)["events"]) == 1


def test_an_event_is_read_where_its_canister_was_when_it_was_written():
    funded()
    cid = Canister["api"].canister_id
    grant("ann", "stand:d1", "canister.lifecycle")
    call("canister_stop", "ann", canister="api")
    stop = Event[str(Event.max_id())]
    assert stop.stand_id == Stand["d1"]._id
    old = Event(type="canister_create", canister_id=cid, payload={"install_arg": "secret of d1"})  # from before stands
    assert call("canister_delete", canister="api")["ok"]
    grant("eve", "stand:d2", "canister.create")
    assert call("canister_register", "eve", stand="d2", name="probe", canister_id=cid)["ok"]
    seen = lambda who: {e["idx"] for e in call("orchestra_events", who, canister_id=cid)["events"]}  # noqa: E731
    assert stop._id not in seen("eve") and old._id not in seen("eve")  # only its own register on d2
    assert call("canister_register", stand="d2", name="probe", canister_id=cid)["vouched"]  # a controller vouches
    assert old._id in seen("eve") and stop._id not in seen("eve")  # the older event follows the vouched row
    assert stop._id in seen("ann")


def test_an_event_follows_its_stand_through_a_rename_and_not_its_old_name():
    funded()
    grant("ann", "stand:d1", "canister.config")
    assert call("canister_set", "ann", canister="api", tags=["x"])["ok"]
    event = Event[str(Event.max_id())]
    assert call("stand_set", stand="d1", name="old1")["ok"]
    new = Stand(name="d1")
    new.section = Stand["old1"].section
    grant("nina", "stand:d1", "canister.lifecycle")  # a reader of the new d1
    assert event._id not in {e["idx"] for e in call("orchestra_events", "nina")["events"]}
    assert event._id in {e["idx"] for e in call("orchestra_events", "ann")["events"]}  # ann's grant moved to old1
    assert call("stand_delete", stand="old1")["ok"] and Stand["old1"] is None
    assert event._id not in {e["idx"] for e in call("orchestra_events", "nina")["events"]}
    assert event._id in {e["idx"] for e in call("orchestra_events")["events"]}  # a stand gone: the whole orchestra's


def test_who_last_wrote_a_template_shows_to_readers_of_the_whole_orchestra():
    from test_stands import tenants

    tenants()
    grant("rob", "orchestra", "canister.lifecycle")
    grant("ann", "section:Tenants", "section.edit")
    assert [s.get("template_by") for s in call("orchestra_get", "rob")["sections"] if s["name"] == "Tenants"] == ["ctl"]
    assert all("template_by" not in s for s in call("orchestra_get", "ann")["sections"])
    from model import Section

    Section["Tenants"].template_by = ""  # from a conductor before it kept the writer
    assert [s.get("template_by") for s in call("orchestra_get", "rob")["sections"] if s["name"] == "Tenants"] == [""]


def test_the_audit_keeps_no_notification_address_and_hides_a_slot_from_who_may_not_assign():
    funded()
    grant("ann", "stand:d1", "canister.lifecycle")
    grant("rob", "orchestra", "canister.lifecycle")  # a whole-orchestra reader
    assert call("me_set", "ann", email="ann@example.org")["ok"]
    assert Event[str(Event.max_id())].payload == {}
    Event(type="me_set", caller="bob", payload={"email": "bob@example.org"})  # kept by an earlier conductor
    slot = "sha256:" + "ab" * 32
    assert call("grant_set", scope="stand:d1", principal=slot, permissions=["canister.deploy"])["ok"]
    events = call("orchestra_events", "rob")["events"]
    assert not any("email" in e["payload"] for e in events)
    assert [e["payload"]["principal"] for e in events if e["type"] == "grant_set"] == ["sha256:hidden"]
    grant("ops", "orchestra", "grant.assign")
    assert [e["payload"]["principal"] for e in call("orchestra_events", "ops")["events"] if e["type"] == "grant_set"] == [slot]


def test_resolve_public_or_insider():
    cid = funded()
    assert "no resolvable" in call("orchestra_resolve", ANONYMOUS, name="api")["error"]
    assert call("orchestra_resolve", cid, path="s1/d1/api")["canister_id"] == cid
    assert "no resolvable" in call("orchestra_resolve", path="s2/d2/api")["error"]
    Canister["api"].public = True
    assert call("orchestra_resolve", ANONYMOUS, name="api")["stand"] == "d1"


def test_batons_propose_and_vote():
    catalog()
    call("canister_create", stand="d1", name="bt", wasm="app@1", controllers=["conductor"])
    Canister["bt"].wasm = "orchestration-baton@1"
    seen = []
    state["replies"][("can-1", "propose_managed_upgrade")] = lambda a: seen.append(json.loads(a)) or '{"action_id": 7}'
    state["replies"][("can-1", "propose_asset_provision")] = '{"ok": false}'
    state["replies"][("can-1", "submit_approval")] = '{"ok": true}'
    out = call("baton_propose_upgrade", stand="d1", targets=[{"canister": "c1", "wasm": "app@2"}])
    assert out["action_id"] == "7" and seen[0]["payload"]["targets"][0]["registry_path"] == "app@2"
    assert "baton bt" in call("baton_propose_content", stand="d1", targets=[{"canister": "c1", "namespace": "web"}])["error"]
    assert "every target" in call("baton_propose_upgrade", stand="d1", targets=[{"canister": "c2", "wasm": "app@2"}])["error"]
    assert "has no baton" in call("baton_propose_upgrade", stand="d2", targets=[])["error"]


def test_batons_read_through_the_conductor():
    catalog()
    call("canister_create", stand="d1", name="bt", wasm="app@1", controllers=["conductor"])
    Canister["bt"].wasm = "orchestration-baton@1"
    state["replies"].update({("can-1", "get_config"): '{"top_commander": "conductor"}',
                             ("can-1", "list_commanders"): '[{"principal": "c1-id"}]',
                             ("can-1", "list_managed_canisters"): '["c1-id"]',
                             ("can-1", "list_actions"): '[]', ("can-1", "get_commander_policy"): 'null',
                             ("can-1", "get_action"): lambda a: json.dumps({"action_id": a, "status": "PENDING"})})
    grant("ann", "stand:d1", "canister.deploy")
    grant("bob", "stand:d2", "*")
    events = Event.max_id()
    out = call("baton_get", "ann", canister_id="can-1")
    assert out["config"]["top_commander"] == "conductor" and out["managed"] == ["c1-id"] and out["policy"] is None
    assert {c[3] for c in state["calls"] if c[0] == "call_text" and c[2] in READS.values()} == {None}
    assert call("baton_action", "mon", canister_id="can-1", action_id="a1")["action"]["status"] == "PENDING"
    assert Event.max_id() == events
    assert "no readable baton" in call("baton_get", "bob", canister_id="can-1")["error"]
    assert "no readable baton" in call("baton_get", "ann", canister_id="c1-id")["error"]
    state["replies"][("can-1", "list_actions")] = '{"ok": false, "error": "unauthorized: nope"}'
    assert call("baton_get", "ann", canister_id="can-1")["error"] == "baton bt: unauthorized: nope"


def test_failed_stand_actions_are_listed_for_the_monitor():
    catalog()
    call("canister_create", stand="d1", name="bt", wasm="app@1", controllers=["conductor"])
    Canister["bt"].wasm = "orchestration-baton@2.0.1"
    log = [{"phase": "PRE_FLIGHT", "entered_at": 10, "result": "ok", "detail": ""},
           {"phase": "STAGING", "entered_at": 20, "result": "failed", "detail": "Couldn't send message"}]
    state["replies"][("can-1", "list_actions")] = json.dumps([
        {"action_id": "done", "status": "COMPLETE", "proposed_at": 30},
        {"action_id": "old", "status": "ROLLED_BACK", "proposed_at": 1, "phase_log": log[:1]},
        {"action_id": "rc3", "status": "FAILED_STAGING", "action_type": "stand_release",
         "release_label": "realm@0.7.0-rc3", "proposed_at": 5, "phase_log": log},
        {"action_id": "stuck", "status": "NEEDS_ATTENTION", "proposed_at": 40}])
    orchestra().monitor = {"principal": "mon"}
    events = Event.max_id()
    out = call("baton_failures", "mon", since=15)
    assert [f["action_id"] for f in out["failures"]] == ["rc3", "stuck"] and out["unread"] == []
    assert out["failures"][0] == {"stand": "d1", "baton": "bt", "action_id": "rc3", "action_type": "stand_release",
                                  "label": "realm@0.7.0-rc3", "status": "FAILED_STAGING", "phase": "STAGING",
                                  "detail": "Couldn't send message", "at": 20}
    assert Event.max_id() == events
    grant("bob", "stand:d2", "*")
    assert call("baton_failures", "bob")["failures"] == []
    state["replies"][("can-1", "list_actions")] = '{"ok": false, "error": "unauthorized"}'
    assert call("baton_failures", "mon")["unread"] == [{"baton": "bt", "error": "baton bt: unauthorized"}]


def test_call_canister_and_browse():
    catalog()
    state["replies"][("c1-id", "ping")] = "x" * 5000
    state["replies"][("c1-id", "__browse__")] = '{"tables": []}'
    grant("ann", "stand:d1", "canister.call", "canister.browse", calls=[{"canister_id": "c1-id", "method": "ping"}])
    assert call("call_canister", "ann", canister="c1", method="ping")["truncated"] is True
    assert "no grant" in call("call_canister", "ann", canister="c1", method="drop")["error"]
    assert "__ methods" in call("call_canister", canister="c1", method="__shell__")["error"]
    assert call("canister_browse", "ann", canister="c1")["result"] == {"tables": []}
    assert list(each(Event))[-1].type == "canister_browse"


def test_only_a_stands_own_rows_make_their_canisters_insiders_and_only_canisters_are_registered():
    funded()
    grant("ann", "stand:d1", "canister.create")
    for cid in ("2vxsx-fae", "user-ann"):
        out = call("canister_register", "ann", stand="d1", name="me", canister_id=cid)
        assert "is not a canister id" in out["error"], cid
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="t-id")["ok"]
    assert "no resolvable" in call("orchestra_resolve", "t-id", name="api")["error"]  # registered, not vouched
    assert call("canister_register", stand="d1", name="theirs", canister_id="t-id")["vouched"]
    assert call("orchestra_resolve", "t-id", name="api")["canister_id"] == Canister["api"].canister_id


def test_a_refresh_reads_what_its_caller_reads_and_converts_icp_for_the_whole_orchestra_only():
    funded()
    call("canister_create", stand="d2", name="other", wasm="app@1")
    grant("ann", "stand:d1", "canister.lifecycle")
    state["calls"].clear()
    state["now"] += 120
    assert call("cycles_refresh", "ann")["converted"] == 0
    asked = {c[1] for c in state["calls"] if c[0] == "status"}
    assert asked == {Canister["api"].canister_id}  # not d2's canister
    state["calls"].clear()
    call("cycles_refresh", "ann")  # again within the minute: no reads
    assert not [c for c in state["calls"] if c[0] == "status"]
    call("cycles_refresh")  # a controller: every canister
    assert {c[1] for c in state["calls"] if c[0] == "status"} >= {Canister["api"].canister_id, Canister["other"].canister_id}


def test_a_policy_kept_in_another_shape_counts_for_nothing():
    funded()
    Stand["d1"].policy = ["min"]  # written by a conductor before policies were checked
    Canister["api"].policy = {"min": "5"}
    assert call("cycles_get")["ok"]
    assert "a policy is an object" in call("orchestra_set", policy={"min": -1})["error"]


def test_a_top_up_writes_nothing_to_a_row_deleted_during_it(monkeypatch):
    import fake_chain

    funded()
    grant("ann", "stand:d1", "cycles.top_up", "canister.delete")
    real = fake_chain.deposit

    def deposit(cid, cycles):
        Canister["api"].delete()  # canister_delete while the deposit is in flight
        return (yield from real(cid, cycles))

    monkeypatch.setattr(fake_chain, "deposit", deposit)
    assert call("cycles_top_up", "ann", canister="api", amount=10**11)["ok"]
    assert Canister["api"] is None


def test_no_event_shows_a_slot_at_any_depth_to_who_may_not_assign_it():
    funded()
    grant("rob", "orchestra", "canister.lifecycle")  # reads every event, assigns nothing
    grant("sam", "stand:d1", "grant.assign")  # assigns on stand d1 only
    slot, other = "sha256:" + "ab" * 32, "sha256:" + "cd" * 32
    Event(type="migrated", stand_id=Stand["d1"]._id, payload={"permissions_not_carried": [{"scope": "stand:d1", "principal": slot},
                                                                {"scope": "section:s2", "principal": other}],
          "note": f"left {other} as it was", "cut": {"cut": f'[{{"p": "{slot[:40]}'}})  # an event on d1, as one kept before
    seen = {who: wire(next(e["payload"] for e in call("orchestra_events", who)["events"] if e["type"] == "migrated"))
            for who in ("rob", "sam", "ctl")}
    assert "ab" * 8 not in seen["rob"] and "cd" * 8 not in seen["rob"] and seen["rob"].count("sha256:hidden") == 4
    assert slot in seen["sam"] and "cd" * 8 not in seen["sam"]  # its own stand's slot, not another section's
    assert slot in seen["ctl"] and other in seen["ctl"]


def test_the_audit_of_orchestra_up_keeps_no_slot():
    from op import Args, kept

    slot = "sha256:" + "ab" * 32
    grants = [{"scope": "section:App", "principal": slot, "permissions": ["*"]}]
    assert wire(kept(Args({"name": "demo", "grants": grants}))).count("sha256:hidden") == 1
    big = Args({"name": "demo", "grants": grants * 40, "sections": [{"name": "x" * 3000}]})
    big["grants"]
    assert "ab" * 4 not in wire(kept(big))  # nor in the cut of a list too long to keep whole
    assert kept(Args({"scope": "stand:d1", "principal": slot}))["principal"] == slot  # a grant op's own slot


def test_a_slot_under_a_scope_that_names_nothing_now_is_hidden_and_the_events_still_read():
    from model import Section

    funded()
    grant("ann", "orchestra", "cycles.top_up")  # reads every event, assigns nothing
    gone_section = Section(name="gone-section")
    gone_stand = Stand(name="gone-stand")
    gone_stand.section = Section["s1"]
    gone_stand.delete()
    gone_section.delete()
    slot = "sha256:" + "ef" * 32
    scopes = ["stand:gone-stand", "section:gone-section", "zzz", "stand:"]
    Event(type="orchestra_up", payload={"grants": [{"scope": s, "principal": slot} for s in scopes]})
    for s in scopes:
        Event(type="grant_set", payload={"scope": s, "principal": slot})
    out = call("orchestra_events", "ann")
    assert out["ok"], out
    shown = wire([e["payload"] for e in out["events"] if e["type"] in ("orchestra_up", "grant_set")])
    assert "ef" * 8 not in shown and shown.count("sha256:hidden") == 2 * len(scopes)
    shown = wire([e["payload"] for e in call("orchestra_events")["events"]])  # a controller sees them
    assert shown.count(slot) == 2 * len(scopes)

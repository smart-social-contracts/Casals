import json
import op
import rounds
from fake_chain import run_timers, run_watchdogs, state
from kit import call, grant
from model import Canister, Event, Grant, Section, Stand, orchestra, each, resolve
from test_canisters import catalog

TEMPLATE = {
    "canisters": [
        {"name": "{stand}-backend", "wasm": "app@1", "install_arg": '("$canister:c1")',
         "controllers": ["$self", "$this"]},
        {"name": "{stand}-frontend", "wasm": "app@1", "kind": "frontend", "install_arg": '("$stand.backend")',
         "files": {"/ids.js": "$stand.backend"}, "controllers": ["$stand.backend", "$multisig"]},
        {"name": "{stand}-worker-{n}", "wasm": "app@1", "optional": True, "policy": {"min": 5, "topup": 6}},
    ],
    "commanders": [{"principal": "$stand.backend", "permissions": ["stand.create"]}],
}


def tenants():
    catalog()
    orchestra().vars = {"$self": "conductor", "$multisig": "msig"}
    assert call("section_create", name="Tenants", template=TEMPLATE)["ok"]


def test_template_stand_builds_itself():
    tenants()
    out = call("stand_create", section="Tenants", name="t1", members=["{stand}-worker-1"])
    assert out == {"ok": True, "name": "t1", "members": ["t1-worker-1"], "created": True}
    run_timers()
    backend, front = Canister["t1-backend"], Canister["t1-frontend"]
    assert Stand["t1"].built_at and Canister["t1-worker-1"].status == "ready"
    assert Canister["t1-worker-1"].policy == {"min": 5, "topup": 6} and Canister["t1-backend"].policy == {}
    assert backend.install_arg == '("c1-id")' and state["canisters"][front.canister_id]["arg"] == f'("{backend.canister_id}")'
    assert state["canisters"][backend.canister_id]["controllers"] == ["conductor", backend.canister_id, "msig"]
    assert front.controllers == [backend.canister_id, "msig"]
    worker = Canister["t1-worker-1"].canister_id
    assert state["canisters"][worker]["controllers"] == ["conductor", "msig"]
    assert state["canisters"][front.canister_id]["assets"] == {"/ids.js": backend.canister_id.encode()}
    assert Grant[f"stand:t1|{backend.canister_id}"].permissions == ["stand.create"]
    assert [e.type for e in list(each(Event))][-1] == "stand_built"


def test_failed_build_stops_and_create_retries():
    tenants()
    state["fail"]["install"] = "trap"
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "trap" in Stand["t1"].build_error and not Stand["t1"].built_at
    assert list(each(Event))[-1].type == "stand_build_failed"
    assert rounds.STEPS["stand"][2]() == []
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and not Stand["t1"].build_error
    assert call("stand_create", section="Tenants", name="t1")["created"] is False
    assert [t for t in state["timers"] if t[0] != rounds.WATCHDOG] == []


def test_missing_bundle_fails_the_build_with_its_name():
    tenants()
    template = {**TEMPLATE, "canisters": [{**c, "content": "web/v9"} if c["name"].endswith("frontend") else c
                                          for c in TEMPLATE["canisters"]]}
    assert call("section_set", section="Tenants", template=template)["ok"]
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "store namespace web/v9 is empty" in Stand["t1"].build_error and not Stand["t1"].built_at
    state["store"]["/web/v9/index.html"] = b"<html>"
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and not Stand["t1"].build_error


def test_resume_after_upgrade_and_growth():
    tenants()
    call("stand_create", section="Tenants", name="t1")
    state["timers"].clear()
    rounds.queue.clear()
    rounds.armed.clear()
    rounds.resume()
    run_timers()
    assert Stand["t1"].built_at
    call("stand_create", section="Tenants", name="t1", members=["t1-worker-2"])
    run_timers()
    assert Canister["t1-worker-2"].status == "ready"


def test_the_stand_backend_grows_its_own_stand():
    tenants()
    call("stand_create", section="Tenants", name="t1")
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    backend = Canister["t1-backend"].canister_id
    assert "error" in call("stand_create", backend, section="Tenants", name="t1", members=["t1-worker-1"])
    out = call("stand_grow", backend, stand="t1", members=["{stand}-worker-1"])
    assert out == {"ok": True, "name": "t1", "members": ["t1-worker-1"]}
    run_timers()
    assert Canister["t1-worker-1"].status == "ready" and Stand["t1"].built_at
    assert "not an optional row" in call("stand_grow", backend, stand="t1", members=["t1-frontend"])["error"]
    assert "error" in call("stand_grow", backend, stand="t2", members=["t2-worker-1"])
    assert "has no template" in call("stand_grow", stand="d1", members=["x"])["error"]


def test_stand_without_template_and_wrong_section():
    tenants()
    out = call("stand_create", section="s1", name="plain")
    assert out["created"] and state["timers"] == [] and Stand["plain"].section.name == "s1"
    assert "is in section 's1'" in call("stand_create", section="Tenants", name="plain")["error"]


def test_sections_rename_rescope_and_delete():
    tenants()
    grant("ann", "section:s2", "stand.create")
    assert "already exists" in call("section_create", name="s2")["error"]
    assert "already exists" in call("section_set", section="s2", name="s1")["error"]
    call("section_set", section="s2", name="s9", description="d", policy={"min": 5})
    s = Section["s9"]
    assert (s.description, s.policy, Section["s2"]) == ("d", {"min": 5}, None)
    assert Grant["section:s9|ann"] and not Grant["section:s2|ann"]
    assert "still has stands" in call("section_delete", section="s9")["error"]
    call("stand_delete", stand="d2")
    assert call("section_delete", section="s9")["ok"] and Section["s9"] is None


def test_stand_rename_delete_destroy():
    tenants()
    grant("ann", "stand:d1", "canister.deploy")
    call("stand_set", stand="d1", name="d7", subnet="sub")
    assert Grant["stand:d7|ann"] and Stand["d7"].subnet == "sub"
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    cids = [c.canister_id for c in Stand["t1"].canisters]
    assert "governed by" in call("stand_destroy", stand="t1")["error"]
    assert Stand["t1"] and all(c in state["canisters"] for c in cids)
    for cid in cids:
        state["canisters"][cid]["controllers"].append("conductor")
    out = call("stand_destroy", stand="t1")
    assert out["swept"] > 0 and Stand["t1"] is None and not any(c in state["canisters"] for c in cids)
    call("stand_delete", stand="d7")
    assert Stand["d7"] is None and Canister["c1"] is None and Grant["stand:d7|ann"] is None


def test_a_round_that_traps_fails_visibly_and_the_queue_goes_on():
    tenants()
    state["trap"]["create"] = "instruction limit"
    call("stand_create", section="Tenants", name="t1")
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    assert not Stand["t1"].built_at and not Stand["t2"].built_at
    run_watchdogs()
    assert "trapped" in Stand["t1"].build_error
    run_timers()
    assert Stand["t2"].built_at and not Stand["t2"].build_error


def test_no_second_round_starts_while_one_is_running():
    rounds.running[("stand", "t1")] = state["now"]
    rounds.schedule("stand", "t2")
    assert rounds.armed == [] and rounds.queue == [("stand", "t2")]


def test_a_dropped_timer_is_replaced_by_a_later_call():
    tenants()
    call("stand_create", section="Tenants", name="t1")
    state["timers"].clear()  # the IC dropped it: the conductor was out of cycles when it was due
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert not Stand["t1"].built_at
    state["now"] += rounds.LOST + 1
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at


def test_a_round_whose_watchdog_was_dropped_is_failed_by_a_later_call():
    tenants()
    rounds.running[("stand", "t9")] = state["now"]
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert not Stand["t1"].built_at
    state["now"] += rounds.WATCHDOG + 1
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and rounds.running == {}


def test_a_spare_timer_does_nothing():
    rounds.queue.append(("stand", "t1"))
    rounds.running[("stand", "t0")] = state["now"]
    op.run(rounds.tick())
    assert rounds.queue == [("stand", "t1")] and rounds.armed == []


def test_a_stand_role_is_a_canister_of_that_stand_only():
    tenants()
    grant("eve", "stand:d1", "canister.create")
    assert call("canister_create", "eve", stand="d1", name="t1-backend", wasm="app@1")["ok"]  # before stand t1 exists
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].build_error.startswith("stand 't1': its template member 't1-backend' is already a canister of "
                                              "stand 'd1'")
    assert [c.name for c in Stand["t1"].canisters] == []
    assert resolve("$stand.backend", Stand["t1"]) == "$stand.backend"  # another stand's row is not this stand's role
    assert resolve("$stand.backend", Stand["d1"]) == "$stand.backend"  # nor is it d1's: d1-backend does not exist


BAD_NAMES = ['t"1', "t$self", "t{n}", "t 1", "t|1", "t\\\\1", "-t1", "", "x" * 101, "tè"]


def test_a_name_is_letters_digits_dots_dashes_and_underscores():
    tenants()
    grant("inst", "section:Tenants", "stand.create", "stand.edit", "section.edit")
    grant("inst", "stand:d1", "canister.create", "canister.config")
    for name in BAD_NAMES:
        out = call("stand_create", "inst", section="Tenants", name=name)
        assert "a name is letters, digits, '.', '-' and '_'" in out["error"], name
        assert Stand[name] is None if name else True
        out = call("canister_create", "inst", stand="d1", name=name, wasm="app@1")
        assert "a name is letters" in out["error"], name
    call("stand_create", "inst", section="Tenants", name="t1.a_b-2")
    run_timers()
    assert Stand["t1.a_b-2"].built_at
    assert "a name is letters" in call("stand_set", "inst", stand="t1.a_b-2", name="t1:x")["error"]
    assert "a name is letters" in call("section_set", "inst", section="Tenants", name="Ten ants")["error"]
    assert "a name is letters" in call("canister_set", "inst", canister="c1", name="c1$x")["error"]
    assert "a name is letters" in call("section_create", name="s|x")["error"]


def test_a_numbered_member_is_numbered_with_digits():
    tenants()
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    for member in ("t1-worker-$self", "t1-worker-", "t1-worker-1a", "t1-worker-{n}"):
        out = call("stand_grow", stand="t1", members=[member])
        assert "not an optional row of the 'Tenants' template" in out["error"], member
    assert call("stand_grow", stand="t1", members=["t1-worker-12"])["ok"]
    run_timers()
    assert Canister["t1-worker-12"].status == "ready" and Stand["t1"].built_at


def with_commanders(*commanders):
    return {**TEMPLATE, "commanders": list(commanders)}


def test_a_template_gives_no_more_than_its_writer_holds():
    tenants()
    grant("ed", "section:Tenants", "section.edit", "stand.create", "canister.deploy")
    for commanders, error in (
            ([{"principal": "eve", "permissions": ["*"]}], "a grant cannot exceed your own"),
            ([{"principal": "eve", "permissions": ["canister.delete"]}], "a grant cannot exceed your own"),
            ([{"principal": "eve", "permissions": ["root"]}], "unknown permissions: root"),
            ([{"principal": "eve", "permissions": "stand.create"}], "a list of keys"),
            ([{"principal": "ed", "permissions": ["stand.create"]}], "cannot edit your own grant")):
        out = call("section_set", "ed", section="Tenants", template=with_commanders(*commanders))
        assert error in out["error"], commanders
        assert Section["Tenants"].template == TEMPLATE and Section["Tenants"].template_by != "ed"
    mine = with_commanders({"principal": "$stand.backend", "permissions": ["stand.create"]},
                           {"principal": "eve", "permissions": ["canister.deploy"]})
    assert call("section_set", "ed", section="Tenants", template=mine)["ok"]
    Grant["section:Tenants|ed"].permissions = ["section.edit", "stand.create"]  # ed's own grant narrows later
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "a grant cannot exceed your own" in Stand["t1"].build_error and Grant["stand:t1|eve"] is None


def test_a_template_from_before_its_writer_was_kept_gives_its_commanders_once_a_controller_saves_it():
    tenants()
    Section["Tenants"].template_by = Section["Tenants"].template_by_controller = ""  # as a conductor from before left it
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "written before the conductor kept who wrote a template" in Stand["t1"].build_error
    assert call("section_set", section="Tenants", template=TEMPLATE)["ok"]
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and Grant[f"stand:t1|{Canister['t1-backend'].canister_id}"].permissions == ["stand.create"]


def test_a_template_written_during_a_controllers_build_is_built_under_the_limits():
    tenants()
    orchestra().reserve = state["balance"] - 10**12  # 1 TC above the reserve: less than one deposit
    call("stand_create", section="Tenants", name="t1")  # a controller's request may take the default deposit
    grant("ed", "section:Tenants", "section.edit", "stand.create")
    grown = json.loads(json.dumps(TEMPLATE))
    grown["canisters"].append({"name": "{stand}-extra", "wasm": "app@1"})
    assert call("section_set", "ed", section="Tenants", template=grown)["ok"]
    run_timers()
    assert "would leave the treasury under its reserve" in Stand["t1"].build_error
    assert call("section_set", section="Tenants", template=grown)["ok"]
    call("stand_create", section="Tenants", name="t1")  # asked again for the template as it is now
    run_timers()
    assert Stand["t1"].built_at and Canister["t1-extra"].status == "ready"


def test_stand_create_grows_only_its_callers_own_stand():
    tenants()
    grant("inst", "section:Tenants", "stand.create")
    grant("tenant", "stand:t9", "stand.edit")
    call("stand_create", "inst", section="Tenants", name="t9")
    run_timers()
    assert Stand["t9"].created_by == "inst"
    assert call("stand_create", "inst", section="Tenants", name="t9")["ok"]  # its own: a retry grows it
    assert call("stand_set", "tenant", stand="t9", name="t10")["ok"]  # renamed into the next name the installer mints
    assert Stand["t10"].created_by == "tenant"
    out = call("stand_create", "inst", section="Tenants", name="t10")
    assert "stand 't10' exists, and was made or renamed by someone else" in out["error"]
    assert call("stand_create", section="Tenants", name="t10")["ok"]  # a controller of the conductor may


def test_a_round_whose_stand_is_gone_still_lets_the_others_run():
    import rounds

    tenants()
    call("stand_create", section="Tenants", name="t1")
    call("stand_create", section="Tenants", name="t2")
    Stand["t1"].delete()  # gone while its build waits: its failure has no row to write to
    run_timers()
    assert not rounds.running and Stand["t2"].built_at


def installer_template(arg):
    return {"canisters": [{"name": "{stand}-backend", "wasm": "app@1", "install_arg": arg}]}


def test_a_build_stops_on_an_install_argument_naming_a_canister_no_controller_vouched_for():
    catalog()
    grant("ann", "stand:d2", "canister.create")
    assert call("canister_register", "ann", stand="d2", name="inst", canister_id="inst-id")["ok"]  # not vouched
    assert call("section_create", name="Realms", template=installer_template('("$canister:inst")'))["ok"]
    assert call("stand_create", section="Realms", name="r1")["ok"]
    run_timers()
    error = Stand["r1"].build_error
    assert "r1-backend: its install argument names $canister:inst, which is registered but no controller has vouched " \
           "for it: casals register d2 inst inst-id backend" in error, error
    created = Canister["r1-backend"].canister_id
    assert state["canisters"][created]["arg"] is None  # nothing was installed with the text
    assert call("canister_register", stand="d2", name="inst", canister_id="inst-id")["vouched"]
    assert call("stand_create", section="Realms", name="r1")["ok"]  # a failed build is retried
    run_timers()
    assert not Stand["r1"].build_error and state["canisters"][Canister["r1-backend"].canister_id]["arg"] == '("inst-id")'


def test_a_build_names_a_token_that_names_nothing_and_keeps_other_dollar_text():
    catalog()
    assert call("section_create", name="Realms", template=installer_template('("$canister:nowhere")'))["ok"]
    assert call("stand_create", section="Realms", name="r1")["ok"]
    run_timers()
    assert "its install argument names $canister:nowhere, which no canister of the orchestra has" in Stand["r1"].build_error
    assert call("section_create", name="Plain", template=installer_template('(record { price = "$5"; who = "$self" })'))["ok"]
    orchestra().vars = {"$self": "conductor"}
    assert call("stand_create", section="Plain", name="p1")["ok"]
    run_timers()
    assert not Stand["p1"].build_error
    assert state["canisters"][Canister["p1-backend"].canister_id]["arg"] == '(record { price = "$5"; who = "conductor" })'

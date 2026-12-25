"""Whether the writer of a template or of a canister's config is a controller of the conductor is recorded when they
write it (model.wrote), and a build asks that, not whether they are one when the stand is built: after `casals up`
hands the conductor to its multisig, the templates its deployer saved still configure their stands' Batons. A row
from before the record reads as before, and nobody can send the record."""

from fake_chain import run_timers, state
from kit import call, grant
from model import Canister, Grant, Section, Stand
from test_reach import BATON_WASM, baton_stand
from test_stands import TEMPLATE, tenants

# A Baton's own config call: a Baton acts on its proposals, so only a controller's template sends it (check_governance).
BATON_TEMPLATE = {"canisters": [{"name": "{stand}-baton", "wasm": BATON_WASM,
                                 "config": [{"method": "add_commander", "text": True, "arg": "{}"}]}]}


def recorded(name="s1"):
    return Section[name].template_by, Section[name].template_by_controller


def batons():
    baton_stand()
    for n in range(1, 9):
        state["replies"][(f"can-{n}", "add_commander")] = '{"ok": true}'


def built(stand):
    call("stand_create", section="s1", name=stand)
    run_timers()
    return Stand[stand].build_error


def test_a_save_records_whether_its_writer_is_a_controller_as_they_write_it():
    batons()
    grant("ed", "section:s1", "section.edit")
    changed = {"canisters": BATON_TEMPLATE["canisters"] + [{"name": "{stand}-api", "wasm": "app@1"}]}
    assert call("section_set", section="s1", template=BATON_TEMPLATE)["ok"]
    assert recorded() == ("ctl", "yes")
    assert call("section_set", "ed", section="s1", template=BATON_TEMPLATE)["ok"]  # unchanged: neither lowers it
    assert recorded() == ("ctl", "yes")
    assert call("section_set", "ed", section="s1", template=changed)["ok"]  # any change by another writer lowers it
    assert recorded() == ("ed", "no")
    assert call("section_set", "ed", section="s1", template=changed)["ok"]  # nor raises it, unchanged
    assert recorded() == ("ed", "no")
    assert call("section_set", section="s1", template=changed)["ok"]  # a controller's save vouches for it
    assert recorded() == ("ctl", "yes")


def test_nobody_sends_the_record():
    batons()
    grant("ed", "section:s1", "section.edit")
    out = call("section_set", "ed", section="s1", template=BATON_TEMPLATE, template_by_controller="yes",
               template_by="ctl")
    assert out["ok"] and recorded() == ("ed", "no")
    grant("ann", "stand:d1", "canister.config")
    assert call("canister_set", "ann", canister="c1", config=[{"method": "set", "arg": "()"}], config_by="ctl",
                config_by_controller="yes")["ok"]
    assert (Canister["c1"].config_by, Canister["c1"].config_by_controller) == ("ann", "no")


def test_a_rename_or_a_move_writes_no_writer():
    batons()
    assert call("section_set", section="s1", template=BATON_TEMPLATE)["ok"]
    grant("ed", "section:s1", "section.edit")
    assert call("section_set", "ed", section="s1", description="other")["ok"]
    assert recorded() == ("ctl", "yes")
    assert call("canister_set", canister="c1", config=[{"method": "set", "arg": "()"}])["ok"]
    grant("ann", "stand:d1", "canister.config")
    grant("ann", "stand:d2", "canister.config")
    assert call("canister_set", "ann", canister="c1", name="c1-moved", stand="d2")["ok"]
    assert (Canister["c1-moved"].config_by, Canister["c1-moved"].config_by_controller) == ("ctl", "yes")


def test_a_template_saved_by_a_controller_who_has_left_still_configures_its_stands_baton():
    batons()
    state["controllers"] = {"ctl", "dep"}
    assert call("section_set", "dep", section="s1", template=BATON_TEMPLATE)["ok"]
    state["controllers"] = {"ctl"}  # the conductor handed to its multisig: the deployer is no longer a controller
    assert built("t1") == ""
    assert ("call_text", Canister["t1-baton"].canister_id, "add_commander", "{}") in state["calls"]
    assert (Canister["t1-baton"].config_by, Canister["t1-baton"].config_by_controller) == ("dep", "yes")


def test_a_row_from_before_the_record_reads_as_before_and_a_non_controllers_template_stays_refused():
    batons()
    state["controllers"] = {"ctl", "dep"}
    assert call("section_set", "dep", section="s1", template=BATON_TEMPLATE)["ok"]
    Section["s1"].template_by_controller = ""  # as a conductor from before the record left it
    state["controllers"] = {"ctl"}
    assert "a Baton, a multisig or an adopted canister" in built("t1")  # dep is no controller now: refused, as before
    grant("ed", "section:s1", "section.edit")
    changed = {"canisters": BATON_TEMPLATE["canisters"] + [{"name": "{stand}-api", "wasm": "app@1"}]}
    assert call("section_set", "ed", section="s1", template=changed)["ok"]
    state["controllers"] = {"ctl", "ed"}  # made a controller after writing: what they wrote then is not vouched for
    assert "a Baton, a multisig or an adopted canister" in built("t2")


def test_a_canisters_config_records_its_writer_and_its_caller_is_checked_as_they_send_it():
    batons()
    state["controllers"] = {"ctl", "dep"}
    to_baton = [{"canister": "$canister:d1-baton", "method": "add_commander", "text": True, "arg": "{}"}]
    state["replies"][("b1-id", "add_commander")] = '{"ok": true}'
    assert call("canister_create", "dep", stand="d1", name="x", wasm="app@1", config=to_baton)["ok"]
    assert (Canister["x"].config_by, Canister["x"].config_by_controller) == ("dep", "yes")
    state["controllers"] = {"ctl"}
    grant("ann", "stand:d1", "canister.config")
    # What a caller sends is checked as theirs, unchanged or not; the record is the writer's, for later builds.
    assert "a Baton, a multisig or an adopted canister" in call("canister_set", "ann", canister="x", config=to_baton)["error"]
    assert (Canister["x"].config_by, Canister["x"].config_by_controller) == ("dep", "yes")
    plain = [{"method": "set", "arg": "()"}]
    assert call("canister_set", "ann", canister="x", config=plain)["ok"]
    assert (Canister["x"].config_by, Canister["x"].config_by_controller) == ("ann", "no")
    assert call("canister_set", "ann", canister="x", config=plain)["ok"]  # unchanged by them: neither raised nor lowered
    assert (Canister["x"].config_by, Canister["x"].config_by_controller) == ("ann", "no")


def test_orchestra_up_records_the_sheets_controller_and_not_what_the_sheet_says():
    from fake_chain import run_timers as timers
    from test_up import setup, sheet

    setup()
    doc = sheet()
    doc["sections"][1]["template_by_controller"] = "no"
    doc["sections"][1]["template_by"] = "someone"
    assert call("orchestra_up", **doc)["ok"]
    timers()
    assert (Section["App"].template_by, Section["App"].template_by_controller) == ("ctl", "yes")
    assert (Canister["hello"].config_by, Canister["hello"].config_by_controller) == ("ctl", "yes")


def test_a_templates_commanders_and_deposit_go_by_the_record_after_its_writer_has_left():
    tenants()  # TEMPLATE gives $stand.backend stand.create on each stand
    state["controllers"] = {"ctl", "dep"}
    big = {**TEMPLATE, "canisters": [dict(TEMPLATE["canisters"][0], policy={"create": 5 * 10**12}),
                                     *TEMPLATE["canisters"][1:]]}
    assert call("section_set", "dep", section="Tenants", template=big)["ok"]
    state["controllers"] = {"ctl"}
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and not Stand["t1"].build_error
    assert Grant[f"stand:t1|{Canister['t1-backend'].canister_id}"].permissions == ["stand.create"]
    Section["Tenants"].template_by_controller = ""  # a row from before the record: dep is asked now
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    assert "at most the orchestra's" in Stand["t2"].build_error or "commander" in Stand["t2"].build_error


def test_an_up_run_again_after_the_hand_off_changes_no_record():
    """`casals up` cut short after its sheet was saved, then run again by its deployer once the conductor is handed to
    its multisig: the second orchestra_up is refused (or, by a controller, writes no row that is there), so what the
    first one recorded stays."""
    from test_up import setup, sheet

    setup()
    assert call("orchestra_up", **sheet())["ok"]  # rows saved; the up round has not built them yet
    assert (Section["App"].template_by, Section["App"].template_by_controller) == ("ctl", "yes")
    state["controllers"] = {"msig"}  # the hand-off: the deployer is no longer a controller
    assert "needs controller" in call("orchestra_up", **sheet())["error"]
    assert (Section["App"].template_by, Section["App"].template_by_controller) == ("ctl", "yes")
    assert (Canister["hello"].config_by, Canister["hello"].config_by_controller) == ("ctl", "yes")

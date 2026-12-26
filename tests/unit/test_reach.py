"""What a grant that is not orchestra-wide may make the conductor do when it creates a canister: its config calls
and controllers stay on the canister's own stand."""

import hashlib
import json
import os
import sys

from fake_chain import run_timers, state
from kit import call, grant
from model import Canister, Section, Stand, Wasm, orchestra
from test_canisters import catalog, created
from test_stands import tenants

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from casals_cli.normalize import section  # noqa: E402

TO_MGMT = [{"canister": "aaaaa-aa", "method": "update_settings", "arg": '(record { canister_id = principal "c2-id" })'}]


def test_a_scoped_creator_cannot_send_calls_outside_its_stand():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    before = state["balance"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", config=TO_MGMT)
    assert "the config call update_settings goes to aaaaa-aa, a system canister or one of the conductor's own" in out["error"]
    assert Canister["x"] is None and state["balance"] == before and not state["canisters"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1",
               config=[{"canister": "$canister:c2", "method": "set", "arg": "()"}])
    assert "goes to c2-id" in out["error"]
    state["replies"][("c1-id", "set")] = "()"
    state["replies"][("can-1", "init")] = "()"
    config = [{"canister": "$canister:c1", "method": "set", "arg": "()"}, {"method": "init", "arg": "()"}]
    assert call("canister_create", "ann", stand="d1", name="x", wasm="app@1", config=config)["ok"]


def test_a_scoped_creator_names_only_controllers_of_its_stand():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=["$self", "mallory"])
    assert "controller mallory is not the canister, a canister of stand 'd1'" in out["error"]
    assert "c2-id" in call("canister_create", "ann", stand="d1", name="x", wasm="app@1",
                           controllers=["$canister:c2"])["error"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1",
               controllers=["$self", "$this", "msig", "$canister:c1"])
    assert out["ok"] and state["canisters"][out["canister_id"]]["controllers"] == ["conductor", out["canister_id"], "msig",
                                                                                   "c1-id"]


TO_C2 = [{"canister": "$canister:c2", "method": "set", "arg": "()"}]


def test_an_orchestra_wide_grant_reaches_other_stands_own_canisters_and_names_controllers():
    catalog()
    grant("ops", "orchestra", "*")
    state["replies"][("c2-id", "set")] = "()"
    assert call("canister_create", "ops", stand="d1", name="x", wasm="app@1", config=TO_C2,
                controllers=["$self", "someone"])["ok"]
    assert call("canister_set", "ops", canister="c1", config=TO_C2)["ok"]
    grant("ann", "orchestra", "canister.create")  # orchestra-wide, but not everything
    out = call("canister_create", "ann", stand="d1", name="z", wasm="app@1", config=TO_C2)
    assert "goes to c2-id, not to a canister of stand 'd1'" in out["error"]


# Where the conductor would act as itself beyond the stands' own canisters: the canisters no stand holds, a canister
# outside the orchestra, and a row nobody vouched for.
SYSTEM_OR_OWN = "a system canister or one of the conductor's own, which no stand holds"
NOT_OWN = {"aaaaa-aa": SYSTEM_OR_OWN, "ryjl3-tyaaa-aaaaa-aaaba-cai": SYSTEM_OR_OWN, "conductor": SYSTEM_OR_OWN,
           "store": SYSTEM_OR_OWN, "page": SYSTEM_OR_OWN, "msig": "a Baton, a multisig or an adopted canister",
           "outside-id": "no canister of this orchestra",
           "t-id": "a Baton, a multisig or an adopted canister",  # registered with no code the conductor knows
           "r-id": "a canister somebody registered and no controller of the conductor vouched for"}


def everywhere():
    catalog()
    orchestra().frontend_id = "page"
    grant("ann", "stand:d1", "canister.create")
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="t-id")["ok"]  # nobody vouched
    Canister(name="registered", canister_id="r-id", adopted=True, wasm="app@1", status="ready").stand = Stand["d2"]
    grant("ops", "orchestra", "*")
    for cid in NOT_OWN:
        state["replies"][(cid, "set")] = "()"


def to(cid):
    return [{"canister": cid, "method": "set", "arg": "()"}]


def test_an_orchestra_wide_grant_sends_no_config_call_beyond_the_stands_own_canisters():
    everywhere()
    for cid, why in NOT_OWN.items():
        out = call("canister_create", "ops", stand="d1", name="x", wasm="app@1", config=to(cid))
        assert f"the config call set goes to {cid}, {why}" in out.get("error", ""), (cid, out)
        out = call("canister_set", "ops", canister="c1", config=to(cid))
        assert f"goes to {cid}, {why}" in out.get("error", ""), (cid, out)
    assert Canister["x"] is None and not state["canisters"] and Canister["c1"].config == []
    assert not [c for c in state["calls"] if c[0] == "call"]


def test_a_controller_sends_config_calls_to_all_of_them():
    everywhere()
    for n, cid in enumerate(NOT_OWN):
        assert call("canister_create", stand="d1", name=f"x{n}", wasm="app@1", config=to(cid))["ok"], cid
        assert call("canister_set", canister="c1", config=to(cid))["ok"], cid


def test_a_template_an_orchestra_wide_grant_writes_goes_nowhere_else_either():
    tenants()
    orchestra().frontend_id = "page"
    grant("ops", "orchestra", "*")
    template = json.loads(json.dumps(Section["Tenants"].template))
    for cid in ("aaaaa-aa", "$self", "store", "page", "msig", "outside-id"):
        template["canisters"][0]["config"] = to(cid)
        out = call("section_set", "ops", section="Tenants", template=template)
        assert "the stand template: member {stand}-backend: the config call set goes to" in out.get("error", ""), cid
    assert Section["Tenants"].template_by != "ops"
    # One kept from before the check, or with a name that resolves only at the build, is refused when the stand builds.
    template["canisters"][0]["config"] = to("aaaaa-aa")
    Section["Tenants"].template, Section["Tenants"].template_by = template, "ops"
    Section["Tenants"].template_by_controller = "no"
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "t1-backend: the config call set goes to aaaaa-aa, a system canister" in Stand["t1"].build_error
    assert not any(c[:3] == ("call", "aaaaa-aa", "set") for c in state["calls"])
    state["replies"][("aaaaa-aa", "set")] = "()"
    assert call("section_set", section="Tenants", template=template)["ok"]  # the same, from a controller
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    assert Stand["t2"].built_at and not Stand["t2"].build_error


def test_config_set_later_stays_on_the_stand():
    catalog()
    grant("ann", "stand:d1", "canister.config")
    assert "goes to aaaaa-aa" in call("canister_set", "ann", canister="c1", config=TO_MGMT)["error"]
    assert Canister["c1"].config == []
    assert call("canister_set", "ann", canister="c1", config=[{"method": "init", "arg": "()"}])["ok"]
    assert Canister["c1"].config_by == "ann"


def test_a_template_from_a_scoped_editor_keeps_its_calls_on_the_stand():
    tenants()
    grant("ed", "section:Tenants", "section.edit", "stand.create")  # what the template's commanders give
    template = json.loads(json.dumps(Section["Tenants"].template))
    template["canisters"][0]["config"] = [{"canister": "$canister:c2", "method": "set", "arg": "()"}]
    assert call("section_set", "ed", section="Tenants", template=template)["ok"]
    assert Section["Tenants"].template_by == "ed"
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert "t1-backend: the config call set goes to c2-id, not to a canister of stand 't1'" in Stand["t1"].build_error
    assert not any(c[:3] == ("call", "c2-id", "set") for c in state["calls"])
    state["replies"][("c2-id", "set")] = "()"
    assert call("section_set", section="Tenants", template=template)["ok"]  # the same, from a controller
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    assert Stand["t2"].built_at and not Stand["t2"].build_error


def gaas_template():
    """The realm stand template of gos-as-a-service's production sheet (casals.json at e4ab407), as `casals up`
    hands it to the conductor."""
    tmpl = {
        "name_pattern": "*", "created_by": "$canister:realm-installer",
        "baton": {"commanders": [{"principal": "$multisig", "weight": 2}, "$self", "$stand.backend"], "threshold": 2,
                  "manages": ["backend", "frontend", "quarter"], "hand_off": "sole"},
        "commanders": [{"principal": "$stand.backend", "permissions": "stand.create"}],
        "canisters": [
            {"name": "{stand}-baton", "cycles": {"min_balance_tc": 5}, "kind": "backend", "mode": "managed",
             "wasm": "orchestration-baton@2.2.0", "install_arg": {"top_commander": "$self"}, "controllers": ["$multisig"]},
            {"name": "{stand}-backend", "kind": "backend", "mode": "managed", "wasm": "realm-backend@0.7.0",
             "install_arg": "(\"$canister:realm-installer\")", "controllers": ["$stand.baton", "$multisig", "$this"]},
            {"name": "{stand}-frontend", "kind": "frontend", "mode": "managed", "wasm": "ic-frontend@1.0.1",
             "controllers": ["$stand.baton", "$stand.backend"],
             "grants": [{"principal": "$stand.backend", "permission": "Commit"}],
             "content": "release/realm/0.7.0/frontend",
             "files": {"/canister_ids.js": "globalThis.__CANISTER_IDS={realm_backend:\"$stand.backend\","
                                           "file_registry:\"$canister:file-registry\","
                                           "internet_identity:\"https://identity.ic0.app\"};\n"},
             "health": [{"http": "/index.html", "status": 200}]},
            {"name": "{stand}-quarter-{n}", "kind": "backend", "mode": "managed", "wasm": "realm-backend@0.7.0",
             "install_arg": "(\"\")", "optional": True,
             "controllers": ["$stand.baton", "$multisig", "$this", "$stand.backend"]},
        ],
    }
    sec = json.loads(json.dumps({"name": "Deployments", "arrangements": {"stand_template": tmpl}, "stands": []})
                     .replace("$multisig", "$canister:multisig"))
    return section(sec, {}, "store", {}, False)["template"]


def test_the_realm_installer_builds_a_realm_within_its_stand():
    o = orchestra()
    o.store_id, o.multisig_id, o.vars = "store", "msig-id", {"$self": "conductor"}
    infra = Section(name="Infra")
    for stand, name, cid in (("governance", "multisig", "msig-id"), ("installer", "realm-installer", "installer-id"),
                             ("file-registry", "file-registry", "fr-id")):
        st = Stand(name=stand)
        st.section = infra
        Canister(name=name, canister_id=cid).stand = st
    for key, data in (("orchestration-baton@2.2.0", b"\0asm-baton"), ("realm-backend@0.7.0", b"\0asm-realm"),
                      ("ic-frontend@1.0.1", b"\0asm-web")):
        state["store"][f"/wasm/{key}"] = data
        Wasm(key=key, path=f"/wasm/{key}", sha256=hashlib.sha256(data).hexdigest(),
             kind="frontend" if key.startswith("ic-frontend") else "backend")
    state["store"]["/release/realm/0.7.0/frontend/index.html"] = b"<html>"
    for n in range(1, 8):
        for method in ("set_config", "add_commander", "add_managed_canister"):
            state["replies"][(f"can-{n}", method)] = '{"ok": true}'
        state["replies"][(f"can-{n}", "grant_permission")] = "()"
    Section(name="Deployments")
    # As orchestra_up writes it, a controller's: its config calls set up each new stand's Baton.
    assert call("section_set", section="Deployments", template=gaas_template())["ok"]
    grant("installer-id", "section:Deployments", "stand.create")  # the template's created_by
    # The installer's own call (gos-as-a-service src/realm_installer/main.py, build_stand_create_args).
    assert call("stand_create", "installer-id", section="Deployments", name="valencia", description="realm València")["ok"]
    run_timers()
    assert Stand["valencia"].built_at and not Stand["valencia"].build_error
    ids = {c.name: c.canister_id for c in Stand["valencia"].canisters}
    assert state["canisters"][ids["valencia-backend"]]["controllers"] == [ids["valencia-baton"], "msig-id",
                                                                          ids["valencia-backend"]]
    backend = ids["valencia-backend"]
    assert call("stand_grow", backend, stand="valencia", members=["valencia-quarter-1"])["ok"]
    run_timers()
    quarter = Canister["valencia-quarter-1"]
    assert quarter.status == "ready" and state["canisters"][quarter.canister_id]["controllers"] == [
        ids["valencia-baton"], "msig-id", quarter.canister_id, backend]


def test_no_stand_holds_a_system_canister_or_one_of_the_conductor():
    catalog()
    orchestra().frontend_id = "page"
    grant("ann", "stand:d1", "canister.create")
    for cid in ("aaaaa-aa", "ryjl3-tyaaa-aaaaa-aaaba-cai", "rkp4c-7iaaa-aaaaa-aaaca-cai", "um5iw-rqaaa-aaaaq-qaaba-cai",
                "conductor", "store", "page", "msig"):
        for who in ("ann", None):  # a controller of the conductor cannot either
            args = dict(stand="d1", name="m", canister_id=cid)
            out = call("canister_register", who, **args) if who else call("canister_register", **args)
            assert "no stand holds it" in out["error"], (cid, who)
    assert Canister["m"] is None


def test_a_canister_registered_by_a_scoped_creator_is_not_its_stand_own():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="x-id")["ok"]
    assert Canister["theirs"].adopted and not Canister["theirs"].vouched
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1",
               config=[{"canister": "$canister:theirs", "method": "set", "arg": "()"}])
    # A row somebody registered is no name to resolve: the token stays as it is, which names no principal.
    assert "canister '$canister:theirs' is not a principal in its canonical text" in out["error"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=["$self", "$canister:theirs"])
    assert "controller '$canister:theirs' is not a principal in its canonical text" in out["error"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=["$self", "x-id"])
    assert "controller x-id is not the canister, a canister of stand 'd1'" in out["error"]
    assert Canister["x"] is None and not state["canisters"]


def test_a_canister_a_controller_adopts_is_its_stand_own():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    assert call("canister_register", stand="d1", name="ours", canister_id="x-id")["ok"]
    assert Canister["ours"].vouched
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=["$self", "$canister:ours"])
    assert out["ok"] and state["canisters"][out["canister_id"]]["controllers"] == ["conductor", "x-id", "msig"]


def test_a_row_adopted_before_counts_once_a_controller_registers_it_again():
    catalog()
    old = Canister(name="old", canister_id="x-id", adopted=True, status="ready")  # as an earlier conductor kept it
    old.stand = Stand["d1"]
    grant("ann", "stand:d1", "canister.create")
    controllers = ["$self", "$canister:old"]
    out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=controllers)
    assert "controller '$canister:old' is not a principal in its canonical text" in out["error"]
    assert "already in the orchestra as 'old'" in call("canister_register", "ann", stand="d1", name="o2",
                                                       canister_id="x-id")["error"]
    assert call("canister_register", stand="d1", name="old", canister_id="x-id") == {
        "ok": True, "canister_id": "x-id", "name": "old", "vouched": True}
    assert call("canister_create", "ann", stand="d1", name="x", wasm="app@1", controllers=controllers)["ok"]


def test_an_adopted_canister_takes_config_calls_from_a_controller_only():
    """The conductor does not know what runs on an adopted canister (a Baton or a multisig adopted by hand, say)."""
    catalog()
    grant("ann", "stand:d1", "canister.create", "canister.config")
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="t-id")["ok"]
    assert call("canister_register", stand="d1", name="ours", canister_id="o-id")["ok"]  # vouched
    # Its own config: the row a stand's creator registered is no more its own than another row is.
    out = call("canister_set", "ann", canister="theirs", config=[{"method": "set", "arg": "()"}])
    assert "the config call set goes to t-id, a Baton, a multisig or an adopted canister" in out["error"]
    assert Canister["theirs"].config == []
    for target in ("$canister:ours", "$canister:theirs"):
        out = call("canister_create", "ann", stand="d1", name="x", wasm="app@1",
                   config=[{"canister": target, "method": "add_commander", "arg": "{}", "text": True}])
        refusal = "a Baton, a multisig or an adopted canister" if target == "$canister:ours" else \
            "canister '$canister:theirs' is not a principal in its canonical text"
        assert refusal in out["error"], target
    state["replies"][("o-id", "add_commander")] = '{"ok": true}'
    assert call("canister_create", stand="d1", name="x", wasm="app@1",
                config=[{"canister": "$canister:ours", "method": "add_commander", "arg": "{}", "text": True}])["ok"]


BATON_WASM = "orchestration-baton@2.2.0"


def baton_stand():
    """Stand d1 with a Baton of its own, and the orchestra's multisig msig on stand d2."""
    catalog()
    state["store"][f"/wasm/{BATON_WASM}"] = b"\0asm-baton"
    Wasm(key=BATON_WASM, path=f"/wasm/{BATON_WASM}", sha256=hashlib.sha256(b"\0asm-baton").hexdigest())
    Canister(name="d1-baton", canister_id="b1-id", wasm=BATON_WASM, status="ready").stand = Stand["d1"]
    Canister(name="multisig", canister_id="msig", wasm="orchestration-multisig@1.8.0", status="ready").stand = Stand["d2"]


TO_BATON = [{"canister": "$canister:d1-baton", "method": "add_commander", "text": True,
             "arg": '{"principal": "ann", "capabilities": ["propose:managed_upgrade"], "weight": 100}'}]


def test_no_config_call_of_a_caller_but_a_controller_reaches_a_baton_or_the_multisig():
    baton_stand()
    grant("ann", "stand:d1", "canister.create", "canister.config")
    grant("ops", "orchestra", "*")  # orchestra-wide, but not a controller of the conductor
    before = state["balance"]
    for who in ("ann", "ops"):
        out = call("canister_create", who, stand="d1", name="x", wasm="app@1", config=TO_BATON)
        assert "the config call add_commander goes to b1-id, a Baton, a multisig or an adopted canister" in out["error"], who
        out = call("canister_create", who, stand="d1", name="x", wasm="app@1",
                   config=[{"canister": "msig", "method": "configure", "arg": "()"}])
        assert "goes to msig, a Baton, a multisig or an adopted canister" in out["error"], who
        out = call("canister_create", who, stand="d1", name="x", wasm=BATON_WASM,
                   config=[{"method": "add_commander", "text": True, "arg": "{}"}])
        assert "stand 'd1' has its Baton" in out["error"], who  # nor a second Baton, configured or not
        assert "a Baton, a multisig or an adopted canister" in call("canister_set", who, canister="c1", config=TO_BATON)["error"], who
    assert Canister["x"] is None and state["balance"] == before and not state["canisters"]
    assert Canister["c1"].config == []
    state["replies"][("b1-id", "add_commander")] = '{"ok": true}'
    assert call("canister_create", stand="d1", name="x", wasm="app@1", config=TO_BATON)["ok"]  # a controller may


def test_a_template_a_section_editor_writes_does_not_configure_a_baton():
    baton_stand()
    template = {"canisters": [
        {"name": "{stand}-baton", "wasm": BATON_WASM},
        {"name": "{stand}-backend", "wasm": "app@1",
         "config": [{"canister": "$canister:{stand}-baton", "method": "add_commander", "text": True, "arg": "{}"}]}]}
    for n in range(1, 5):
        state["replies"][(f"can-{n}", "add_commander")] = '{"ok": true}'
    grant("ed", "section:s1", "section.edit")
    assert call("section_set", "ed", section="s1", template=template)["ok"]
    call("stand_create", section="s1", name="t1")
    run_timers()
    assert "t1-backend: the config call add_commander goes to" in Stand["t1"].build_error
    assert "a Baton, a multisig or an adopted canister" in Stand["t1"].build_error
    assert call("section_set", section="s1", template=template)["ok"]  # a controller's template
    call("stand_create", section="s1", name="t2")
    run_timers()
    assert Stand["t2"].built_at and not Stand["t2"].build_error


def test_a_baton_or_the_multisig_is_upgraded_and_stopped_by_a_controller_only():
    baton_stand()
    grant("ann", "stand:d1", "canister.deploy", "canister.config", "canister.lifecycle")
    for op, extra in (("canister_upgrade", {"wasm": "app@2"}), ("deployment_start", {"wasm": "app@2"}),
                      ("canister_stop", {}), ("canister_start", {}), ("canister_snapshot", {}), ("canister_restore", {})):
        out = call(op, "ann", canister="d1-baton", **extra)
        assert "'d1-baton' is a Baton or a multisig: only a controller of the conductor may" in out["error"], op
    out = call("canister_set", "ann", canister="d1-baton", install_arg='(record { top_commander = principal "ann" })')
    assert "only a controller of the conductor sets its install argument" in out["error"]
    assert Canister["d1-baton"].install_arg is None
    assert call("canister_register", stand="d1", name="theirs", canister_id="t-id")["ok"]  # adopted, by a controller
    out = call("canister_upgrade", "ann", canister="theirs", wasm="app@2")
    assert "'theirs' is an adopted canister: only a controller of the conductor installs code on it" in out["error"]
    assert not any(c[0] == "install_code" for c in state["calls"])


def test_a_whole_stand_upgrade_leaves_out_its_baton_and_the_conductor():
    created()  # api on d1, a canister the conductor runs
    Canister["c1"].delete()
    Canister(name="d1-baton", canister_id="b1-id", wasm=BATON_WASM, status="ready").stand = Stand["d1"]
    Canister(name="me", canister_id="conductor", status="ready").stand = Stand["d1"]
    out = call("canister_upgrade", stand="d1", wasm="app@2")
    assert out["upgraded"] == ["api"], out
    assert "'me' is the conductor's own canister: it does not stop itself" in call("canister_stop", canister="me")["error"]


def test_no_call_through_the_conductor_reaches_a_baton_or_its_own_canisters_but_a_controller():
    baton_stand()
    Canister(name="me", canister_id="conductor", status="ready").stand = Stand["d1"]
    calls = [{"canister_id": cid, "method": "add_commander"} for cid in ("b1-id", "conductor", "c1-id")]
    grant("ann", "stand:d1", "canister.call", "canister.browse", calls=calls)
    for name in ("d1-baton", "me"):
        out = call("call_canister", "ann", canister=name, method="add_commander", arg="{}")
        assert "is a Baton, a multisig, an adopted canister or one of the conductor's own canisters" in out["error"], name
        assert "is a Baton, a multisig" in call("canister_browse", "ann", canister=name)["error"], name
    state["replies"][("c1-id", "add_commander")] = '{"ok": true}'
    assert call("call_canister", "ann", canister="c1", method="add_commander", arg="{}")["ok"]
    state["replies"][("b1-id", "add_commander")] = '{"ok": true}'
    assert call("call_canister", canister="d1-baton", method="add_commander", arg="{}")["ok"]  # a controller may


def test_a_name_somebody_registered_resolves_to_nothing_until_a_controller_vouches_for_it():
    from model import orchestra, resolve
    catalog()
    grant("ann", "stand:d2", "canister.create")
    assert call("canister_register", "ann", stand="d2", name="api-ref", canister_id="r-id")["ok"]
    assert resolve('("$canister:api-ref")', Stand["d1"]) == '("$canister:api-ref")'  # in another stand's install argument
    assert call("canister_register", stand="d2", name="api-ref", canister_id="r-id")["vouched"]
    assert resolve('("$canister:api-ref")', Stand["d1"]) == '("r-id")'
    home = Canister(name="casals-store-row", canister_id="store", adopted=True)  # the conductor's own, from before
    home.stand = Stand["d2"]
    assert orchestra().store_id == "store" and resolve("$canister:casals-store-row") == "store"


def test_a_controller_vouches_for_a_row_only_in_the_stand_and_under_the_name_it_has():
    catalog()
    grant("ann", "stand:d1", "canister.create")
    assert call("canister_register", "ann", stand="d1", name="a-x", canister_id="x-id")["ok"]
    out = call("canister_register", stand="d2", name="x", canister_id="x-id")  # a controller meaning another stand
    assert "x-id is already in the orchestra as 'a-x' on stand 'd1', not as 'x' on stand 'd2'" in out["error"]
    assert not Canister["a-x"].vouched and Canister["x"] is None
    assert "as 'a-x' on stand 'd1'" in call("canister_register", stand="d1", name="x", canister_id="x-id")["error"]
    assert not Canister["a-x"].vouched
    assert call("canister_register", stand="d1", name="a-x", canister_id="x-id")["vouched"]
    assert Canister["a-x"].vouched


def test_a_template_members_creation_deposit_is_held_to_the_orchestras_unless_a_controller_wrote_it():
    from canisters import CREATE_CYCLES

    catalog()
    huge = {"canisters": [{"name": "{stand}-api", "wasm": "app@1", "policy": {"create": 5 * 10 ** 12}}]}  # under the balance
    grant("ed", "section:s1", "section.edit")
    out = call("section_set", "ed", section="s1", template=huge)
    assert "a policy's creation deposit is at most the orchestra's, 2 TC" in out["error"]
    assert Section["s1"].template is None or Section["s1"].template != huge
    assert call("section_set", "ed", section="s1", template={"canisters": [
        {"name": "{stand}-api", "wasm": "app@1", "policy": {"create": CREATE_CYCLES}}]})["ok"]  # the orchestra's own
    Section["s1"].template, Section["s1"].template_by = huge, "ed"  # stored before members' policies were checked
    before = state["balance"]
    call("stand_create", section="s1", name="t1")
    run_timers()
    assert "a policy's creation deposit is at most the orchestra's" in Stand["t1"].build_error
    assert Canister["t1-api"] is None and state["balance"] == before and not state["canisters"]
    assert call("section_set", section="s1", template=huge)["ok"]  # a controller of the conductor may

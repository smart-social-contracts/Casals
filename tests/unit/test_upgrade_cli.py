"""casals upgrade --content: a new upload of a bundle also goes into the stand templates that pin it, or nothing is
uploaded when the caller may not write them."""

import json
import types

import pytest

from casals_cli import upgrade
from casals_cli.ic import RecordingIc

NEW, OLD = "ab" * 32, "cd" * 32


def view(**extra):
    template = {"canisters": [{"name": "{stand}-backend", "wasm": "w"},
                              {"name": "{stand}-frontend", "kind": "frontend", "content": "web/main",
                               "content_sha256": OLD}]}
    return {"ok": True, "canisters": [{"name": "r1-frontend", "canister_id": "fe1", "content": "web/main",
                                       "stand": "r1", "section": "Realms"}],
            "sections": [{"name": "Realms", "template": template}, {"name": "Infra", "template": None}],
            "next": {}, **extra}


def conductor(grants=(), controllers=()):
    ic = RecordingIc()
    ic.deployer = "op"
    ic.controllers = {"be": list(controllers)}
    ic.queries[("be", "orchestra_get")] = view()
    ic.queries[("be", "grant_list")] = {"ok": True, "grants": list(grants), "next": {}}
    ic.updates[("be", "content_deploy")] = {"ok": True, "status": "done"}
    return ic


def test_the_templates_that_ship_a_namespace_are_found():
    v = view()
    assert [s["name"] for s in upgrade.templates_naming(v, "web/main", [], [])] == ["Realms"]
    assert upgrade.templates_naming(v, "web/other", [], []) == []
    assert upgrade.templates_naming(v, "web/main", [], ["Infra"]) == []
    assert upgrade.templates_naming(v, "web/main", ["r1"], []) == []  # a run for a few stands leaves templates be


@pytest.mark.parametrize("grants, controllers, refused", [
    ([], ["op"], []),
    ([{"scope": "orchestra", "principal": "op", "permissions": ["*"]}], [], []),
    ([{"scope": "section:Realms", "principal": "op", "permissions": ["section.edit"]}], [], []),
    ([{"scope": "section:Infra", "principal": "op", "permissions": ["section.edit"]}], [], ["Realms"]),
    ([{"scope": "orchestra", "principal": "op", "permissions": ["canister.deploy"]}], [], ["Realms"]),
    ([{"scope": "orchestra", "principal": "someone", "permissions": ["*"]}], [], ["Realms"]),
])
def test_who_may_write_a_template(grants, controllers, refused):
    ic = conductor(grants, controllers)
    assert upgrade.sections_not_editable(ic, "be", "op", ["Realms"]) == refused


def test_the_new_hash_is_written_into_each_template_once():
    ic = conductor()
    rows = upgrade.repin_templates(ic, "be", upgrade.templates_naming(view(), "web/main", [], []), "web/main", NEW)
    assert rows == [{"content": "web/main", "canister": "section Realms", "result": "pinned",
                     "detail": f"new stands ship bundle {NEW[:12]}"}]
    sent = [json.loads(a[2]) for op, a, _ in ic.calls if op == "call_update" and a[1] == "section_set"]
    assert sent[0]["section"] == "Realms" and sent[0]["template"]["canisters"][1]["content_sha256"] == NEW
    assert sent[0]["template"]["canisters"][0] == {"name": "{stand}-backend", "wasm": "w"}
    pinned = [{**s, "template": sent[0]["template"]} for s in view()["sections"][:1]]
    assert upgrade.repin_templates(ic, "be", pinned, "web/main", NEW)[0]["result"] == "skipped"


def stubbed(monkeypatch, ic):
    uploaded = []
    sheet = {"name": "t", "registry": {"bundles": [{"path": "web/main", "source": "local:dist"}]}, "sections": []}
    monkeypatch.setattr(upgrade, "load_json_file", lambda path: sheet)
    monkeypatch.setattr(upgrade, "resolve_orchestra_refs", lambda ic, s, env: s)
    monkeypatch.setattr(upgrade, "resolve_new_access_codes", lambda ic, s, env, conductor_override=None: (s, {}))
    monkeypatch.setattr(upgrade, "validate", lambda s, env: [])
    monkeypatch.setattr(upgrade, "load_bindings", lambda name, env: types.SimpleNamespace(
        casals_backend_id="be", conductor={"casals-store": "st"}))

    def upload(ic, s, **kw):
        uploaded.append(kw["namespaces"])
        s["registry"]["bundles"][0]["sha256"] = NEW

    monkeypatch.setattr(upgrade, "_upload_rows", upload)
    return uploaded


def run(ic):
    return upgrade.run_upgrade(ic, "casals.json", "test", wasms=[], contents=["web/main"], stands=[], sections=[],
                               project_root=".")


def test_an_upgrade_of_a_bundle_ships_it_and_pins_it_in_the_templates(monkeypatch):
    ic = conductor([{"scope": "section:Realms", "principal": "op", "permissions": ["section.edit"]}])
    uploaded = stubbed(monkeypatch, ic)
    out = run(ic)
    assert out["ok"] and uploaded == [{"web/main"}]
    assert [(r["canister"], r["result"]) for r in out["rows"]] == [("r1-frontend", "synced"), ("section Realms", "pinned")]


def test_nothing_is_uploaded_when_the_caller_may_not_write_a_template_that_pins_the_bundle(monkeypatch):
    ic = conductor([{"scope": "stand:r1", "principal": "op", "permissions": ["canister.deploy"]}])
    uploaded = stubbed(monkeypatch, ic)
    with pytest.raises(RuntimeError) as refused:
        run(ic)
    assert uploaded == [] and not any(a[1] in ("content_deploy", "section_set") for op, a, _ in ic.calls
                                      if op == "call_update")
    assert "section(s) Realms ship web/main, and op may not write them" in str(refused.value)
    assert "section_set {section, template}" in str(refused.value) and "Nothing was uploaded" in str(refused.value)


def test_templates_are_saved_again_by_a_controller_and_nothing_is_uploaded(monkeypatch):
    ic = conductor(controllers=["op"])
    ic.updates[("be", "section_set")] = {"ok": True}
    uploaded = stubbed(monkeypatch, ic)
    out = upgrade.run_upgrade(ic, "casals.json", "test", wasms=[], contents=[], stands=[], sections=[],
                              project_root=".", templates=True)
    assert out["ok"] and uploaded == []
    assert out["rows"] == [{"canister": "section Realms", "result": "saved", "detail": "was written by nobody known"}]
    sent = [json.loads(a[2]) for op, a, _ in ic.calls if op == "call_update" and a[1] == "section_set"]
    assert sent == [{"section": "Realms", "template": view()["sections"][0]["template"]}]  # unchanged; Infra has none


def test_templates_are_saved_again_only_by_a_controller(monkeypatch):
    ic = conductor([{"scope": "orchestra", "principal": "op", "permissions": ["*"]}])
    stubbed(monkeypatch, ic)
    with pytest.raises(RuntimeError, match="op is not a controller of the conductor be"):
        upgrade.run_upgrade(ic, "casals.json", "test", wasms=[], contents=[], stands=[], sections=[],
                            project_root=".", templates=True)
    assert not any(a[1] == "section_set" for op, a, _ in ic.calls if op == "call_update")


def test_templates_also_names_the_adopted_canisters_no_controller_vouched_for(monkeypatch):
    ic = conductor(controllers=["op"])
    v = view(canister_id="be", store_id="st", frontend_id="page", multisig_id="ms")
    v["canisters"] += [
        {"name": "old", "canister_id": "o-id", "stand": "r1", "section": "Realms", "kind": "frontend", "adopted": True,
         "vouched": False},
        {"name": "ours", "canister_id": "u-id", "stand": "r1", "section": "Realms", "adopted": True, "vouched": True},
        {"name": "casals-store", "canister_id": "st", "stand": "conductor", "section": "Casals", "adopted": True}]
    ic.queries[("be", "orchestra_get")] = v
    ic.updates[("be", "section_set")] = {"ok": True}
    stubbed(monkeypatch, ic)
    out = upgrade.run_upgrade(ic, "casals.json", "staging", wasms=[], contents=[], stands=[], sections=[],
                              project_root=".", templates=True)
    assert [r for r in out["rows"] if r["result"] == "not vouched"] == [
        {"canister": "old", "result": "not vouched", "detail": "gets no top-ups until a controller registers it again: "
         "casals -e staging --conductor be register r1 old o-id frontend"}]
    assert out["ok"]

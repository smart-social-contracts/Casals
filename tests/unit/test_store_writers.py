"""Who may write to the store: an upload's grant of the store's Commit is kept in stable memory and ends on a timer,
also after an upgrade; and a frontend ships only the bundle whose hash its row holds."""

import json

import content
import wasms
from fake_chain import run_timers, state
from kit import call, grant
from model import Canister, Section, Stand, Wasm, orchestra
from op import run
from test_canisters import catalog
from test_content import bundle, bundle_files, frontend
from test_stands import tenants
from test_uploads import items


def sweeps_due():
    """Run the sweeps the timers hold, as the IC would once they are due."""
    for t in [t for t in state["timers"] if t[1] is wasms.sweep]:
        state["timers"].remove(t)
        run(wasms.sweep())


def uploading():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    state["canisters"]["store"] = {"controllers": ["conductor", "deployer"], "cycles": 1, "module_hash": "",
                                   "status": "running"}
    return call("upload_start", "dev", items=items())["id"]


def test_the_grant_is_kept_in_stable_memory_and_ends_on_its_timer():
    uploading()
    until = orchestra().store_writers["dev"][f"upload:{1}"]
    assert until == state["now"] + wasms.UPLOAD_SECS and state["permits"]["dev"] is True
    assert (wasms.UPLOAD_SECS, wasms.sweep) in state["timers"]
    state["now"] += wasms.UPLOAD_SECS
    sweeps_due()
    assert state["permits"]["dev"] is False and orchestra().store_writers == {}
    assert [t for t in state["timers"] if t[1] is wasms.sweep] == []


def test_an_upgrade_forgets_no_grant():
    uploading()
    state["timers"].clear()  # an upgrade drops every timer and the heap; the conductor's start arms a sweep
    wasms.armed.clear()
    run(wasms.sweep())
    assert state["permits"]["dev"] is True, "an upload in progress keeps its grant"
    assert [t for t in state["timers"] if t[1] is wasms.sweep] == [(wasms.UPLOAD_SECS, wasms.sweep)]
    state["now"] += wasms.UPLOAD_SECS
    sweeps_due()
    assert state["permits"]["dev"] is False


def test_a_page_still_sending_extends_its_grant_past_the_first_timer():
    id = uploading()
    state["now"] += wasms.UPLOAD_SECS - 10
    call("upload_item", "dev", id=id, index=1, state="sending")
    state["now"] += 20
    sweeps_due()
    assert state["permits"]["dev"] is True
    assert [t[0] for t in state["timers"] if t[1] is wasms.sweep] == [wasms.UPLOAD_SECS - 20]  # the extended hold
    state["now"] += wasms.UPLOAD_SECS
    sweeps_due()
    assert state["permits"]["dev"] is False


def test_the_sweep_revokes_a_grant_no_upload_holds_but_keeps_the_stores_controllers():
    uploading()
    state["permits"].update({"left-by-an-earlier-conductor": True, "deployer": True})
    run(wasms.sweep())
    assert state["permits"] == {"dev": True, "deployer": True, "left-by-an-earlier-conductor": False}


def test_without_the_stores_controllers_the_sweep_leaves_its_list_alone():
    uploading()
    del state["canisters"]["store"]
    state["permits"]["someone"] = True
    run(wasms.sweep())
    assert state["permits"] == {"dev": True, "someone": True}


def test_a_deploy_ships_one_bundle_in_every_round():
    frontend()
    first = bundle("/web/v1")
    out = call("content_deploy", canister="web", namespace="web/v1")
    assert out["bundle_sha256"] == first == Canister["web"].content_sha256 and out["remaining"] == 6
    state["store"]["/web/v1/f29.js"] = b"swapped in between"
    content.bundles.clear()  # the listing a later round reads
    run_timers()
    assert call("content_status")["deploys"][0]["status"] == "failed"
    assert f"not the {first[:12]} this frontend was shipped with" in call("content_status")["deploys"][0]["error"]
    assert "Deploy it again (content_deploy)" in call("content_status")["deploys"][0]["error"]
    assert state["canisters"][Canister["web"].canister_id]["assets"].get("/f29.js") != b"swapped in between"


def test_a_deploy_that_names_a_hash_ships_only_that_bundle():
    frontend(3)
    assert "expected abababababab" in call("content_deploy", canister="web", namespace="web/v1",
                                           bundle_sha256="ab" * 32)["error"]
    assert Canister["web"].content == "" and Canister["web"].content_sha256 == ""
    assert "64 hex digits" in call("content_deploy", canister="web", namespace="web/v1", bundle_sha256="x")["error"]
    out = call("content_deploy", canister="web", namespace="web/v1", bundle_sha256=bundle("/web/v1"))
    assert out["status"] == "done" and Canister["web"].content_sha256 == bundle("/web/v1")


POLICY = "/web/v1/.casals-assets.json"


def headers(value, namespace="web/v1"):
    state["store"][f"/{namespace}/.casals-assets.json"] = json.dumps({"/f00.js": {"headers": {"x-a": value}}}).encode()
    return content.sha(state["store"][f"/{namespace}/.casals-assets.json"])


def test_a_deploy_ships_the_asset_properties_it_names():
    cid = frontend(3)
    pin, first = bundle("/web/v1"), headers("1")
    named = {"canister": "web", "namespace": "web/v1", "bundle_sha256": pin}
    assert "props_sha256 'x' is 64 hex digits" in call("content_deploy", **named, props_sha256="x")["error"]
    second = headers("2")
    assert f"are {second[:12]}, not the {first[:12]}" in call("content_deploy", **named, props_sha256=first)["error"]
    assert Canister["web"].props_sha256 == "" and not state["canisters"][cid].get("assets")
    assert call("content_deploy", **named, props_sha256=second)["status"] == "done"
    assert state["props"][(cid, "/f00.js")] == {"headers": {"x-a": "2"}} and Canister["web"].props_sha256 == second
    del state["store"][POLICY]
    assert "not the" in call("content_deploy", **named, props_sha256=second)["error"]
    assert Canister["web"].props_sha256 == second
    assert call("content_deploy", **named, props_sha256=content.NO_PROPERTIES)["status"] == "done"
    headers("3")
    assert call("content_deploy", **named)["status"] == "done"  # names none: what the first round finds, as before


def test_a_deploy_ships_the_same_asset_properties_in_every_round():
    frontend()
    headers("1")
    assert call("content_deploy", canister="web", namespace="web/v1")["remaining"]
    headers("2")
    content.bundles.clear()  # the listing a later round reads
    run_timers()
    assert "they changed in the store since" in call("content_status")["deploys"][0]["error"]


def realm_frontend(sha=""):
    if Section["Tenants"] is None:
        tenants()
        bundle_files("web/v9", 3)
    template = json.loads(json.dumps(Section["Tenants"].template))
    template["canisters"][1].update(content="web/v9", **({"content_sha256": sha} if sha else {}))
    call("section_set", section="Tenants", template=template)


def test_a_new_stand_ships_the_bundle_its_template_names():
    realm_frontend(sha="ab" * 32)
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    found = bundle("/web/v9")
    assert (f"store bundle web/v9 is {found[:12]}, but the stand template of section 'Tenants' pins abababababab"
            in Stand["t1"].build_error)
    assert f"write the template again with content_sha256 {found} (section_set)" in Stand["t1"].build_error
    realm_frontend(sha=bundle("/web/v9"))
    call("stand_create", section="Tenants", name="t2")
    run_timers()
    assert Stand["t2"].built_at and Canister["t2-frontend"].content_sha256 == bundle("/web/v9")


def test_a_template_without_a_hash_pins_what_its_build_ships_first():
    realm_frontend()
    call("stand_create", section="Tenants", name="t1")
    run_timers()
    assert Stand["t1"].built_at and Canister["t1-frontend"].content_sha256 == bundle("/web/v9")


def test_another_bundle_on_the_row_is_pinned_again():
    frontend(3)
    call("content_deploy", canister="web", namespace="web/v1")
    grant("ann", "stand:d1", "canister.config")
    assert Canister["web"].props_sha256 and call("canister_set", "ann", canister="web", content="web/v1")["ok"]
    assert Canister["web"].props_sha256 and call("canister_set", "ann", canister="web", content="web/v2")["ok"]
    assert Canister["web"].content_sha256 == Canister["web"].props_sha256 == ""
    assert "64 hex" in call("canister_set", "ann", canister="web", content_sha256="nope")["error"]
    assert call("canister_set", "ann", canister="web", content_sha256="cd" * 32)["ok"]
    assert call("orchestra_get")["canisters"][-1]["content_sha256"] == "cd" * 32


def test_the_sheet_pins_each_frontends_bundle():
    from casals_cli.normalize import normalize

    web = {"name": "web", "wasm": "w", "kind": "frontend", "content": "site/1"}
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "registry": {"bundles": [{"path": "site/1", "source": "local:dist", "sha256": "ef" * 32}]},
             "sections": [{"name": "S", "stands": [{"name": "s1", "canisters": [web, {**web, "name": "w2",
                                                                                     "content": "site/2"}]}]}]}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])
    rows = {c["name"]: c for s in doc["sections"] for st in s["stands"] for c in st["canisters"]}
    assert rows["web"]["content_sha256"] == "ef" * 32 and "content_sha256" not in rows["w2"]


def test_rows_stored_before_load_with_no_writers_and_no_pin():
    from ic_python_db import Database

    frontend(3)
    db, c, o = Database.get_instance(), Canister["web"], orchestra()
    db.save("Canister", c._id, {k: v for k, v in db.load("Canister", c._id).items() if k not in ("content_sha256", "props_sha256")})
    db.save("Orchestra", o._id, {k: v for k, v in db.load("Orchestra", o._id).items() if k != "store_writers"})
    assert Canister.load(c._id).content_sha256 == Canister.load(c._id).props_sha256 == "" and orchestra().store_writers == {}
    assert Wasm["app@1"] and run(wasms.sweep()) is None


def test_a_revoke_the_store_refuses_once_is_taken_up_by_the_same_sweep():
    uploading()
    state["permits"]["left-by-an-earlier-conductor"] = True
    state["now"] += wasms.UPLOAD_SECS
    state["fail"]["permit"] = "IC0508: canister is stopped"  # the revoke of the upload that ended
    state["timers"].clear()
    run(wasms.sweep())
    assert state["permits"] == {"dev": False, "left-by-an-earlier-conductor": False}, "the pass over the list went on"
    assert orchestra().store_writers == {} and "log" not in state and state["timers"] == []


def test_a_revoke_the_store_refuses_while_its_list_cannot_be_read_is_tried_again_in_an_hour():
    uploading()
    state["now"] += wasms.UPLOAD_SECS
    state["fail"].update(permit="IC0508: canister is stopped", permitted="IC0207: out of cycles")
    state["timers"].clear()
    run(wasms.sweep())
    assert state["permits"]["dev"] is True and orchestra().store_writers == {}
    assert state["log"] == ["store Commit: 2 step(s) of the sweep did not go through, trying again in 3600 s: "
                            "dev: IC0508: canister is stopped"]
    assert state["timers"] == [(wasms.RETRY_SECS, wasms.sweep)]
    sweeps_due()
    assert state["permits"]["dev"] is False and len(state["log"]) == 1 and state["timers"] == []

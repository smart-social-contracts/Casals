import hashlib

from fake_chain import state
from kit import call, grant
from model import Event, each
from test_canisters import WASM, catalog

SHA = hashlib.sha256(WASM).hexdigest()
OTHER = "ab" * 32


def items(*extra):
    return [{"name": "app@1", "kind": "wasm", "target": "/wasm/app@1", "size": len(WASM), "sha256": SHA},
            {"name": "web/1.0", "kind": "bundle", "target": "frontend/web/1.0", "size": 10, "sha256": OTHER}, *extra]


def test_an_upload_is_a_row_with_an_id_and_holds_the_store_grant():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    up = call("upload_start", "dev", items=items())
    assert up["ok"] and up["store_id"] == "store" and state["permits"]["dev"] is True
    got = call("upload_get", "dev", id=up["id"])
    assert [it["state"] for it in got["items"]] == ["waiting", "waiting"] and got["caller"] == "dev" and not got["ended"]
    assert [e.type for e in each(Event)] == ["upload_started"]


def test_a_wasm_reported_done_is_read_back_from_the_store():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    id = call("upload_start", "dev", items=items())["id"]
    done = call("upload_item", "dev", id=id, index=0, state="done")["item"]
    assert done["state"] == "done" and done["store_sha256"] == SHA
    bundle = call("upload_item", "dev", id=id, index=1, state="done", store_sha256=OTHER, files=3)["item"]
    assert bundle["state"] == "done" and bundle["files"] == 3


def test_a_wasm_the_store_holds_otherwise_fails():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    wrong = {"name": "app@2", "kind": "wasm", "target": "/wasm/app@1", "size": 1, "sha256": OTHER}
    id = call("upload_start", "dev", items=[wrong])["id"]
    item = call("upload_item", "dev", id=id, index=0, state="done")["item"]
    assert item["state"] == "failed" and item["store_sha256"] == SHA and "not abab" in item["error"]
    missing = {**wrong, "target": "/wasm/gone@9"}
    id = call("upload_start", "dev", items=[missing])["id"]
    assert "holds sha256 nothing" in call("upload_item", "dev", id=id, index=0, state="done")["item"]["error"]


def test_finish_revokes_the_grant_only_when_nothing_else_holds_it():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    a = call("upload_start", "dev", items=items())["id"]
    b = call("upload_start", "dev", items=items())["id"]
    call("upload_item", "dev", id=a, index=0, state="done")
    ended = call("upload_finish", "dev", id=a)
    assert [it["state"] for it in ended["items"]] == ["done", "stopped"] and ended["ended"]
    assert state["permits"]["dev"] is True  # upload b still sends
    call("wasm_upload_begin", "dev")
    call("upload_finish", "dev", id=b)
    assert state["permits"]["dev"] is True  # the begin/end pair still holds it
    assert call("wasm_upload_end", "dev")["files"] == {}  # names neither key nor prefix: no listing of the store
    assert state["permits"]["dev"] is False
    finished = [e for e in each(Event) if e.type == "upload_finished"]
    assert finished[0].payload["done"] == 1 and finished[0].payload["stopped"] == 1


def test_a_closed_page_can_take_its_upload_up_again():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    id = call("upload_start", "dev", items=items())["id"]
    call("upload_item", "dev", id=id, index=0, state="done")
    call("upload_item", "dev", id=id, index=1, state="sending")
    call("upload_finish", "dev", id=id)
    again = call("upload_start", "dev", id=id)
    assert again["id"] == id and state["permits"]["dev"] is True
    assert [it["state"] for it in call("upload_get", "dev", id=id)["items"]] == ["done", "waiting"]


def test_only_its_caller_reports_and_the_grant_expires_after_an_hour():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    grant("eve", "orchestra", "wasm.upload")
    id = call("upload_start", "dev", items=items())["id"]
    assert "someone else" in call("upload_item", "eve", id=id, index=0, state="done")["error"]
    assert "someone else" in call("upload_start", "eve", id=id)["error"]
    state["now"] += 4000
    call("upload_start", "eve", items=items())
    assert state["permits"]["dev"] is False and state["permits"]["eve"] is True
    call("upload_item", "dev", id=id, index=1, state="sending")  # recorded, but it does not bring the grant back
    assert state["permits"]["dev"] is False


def test_items_are_checked():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    assert "1 to 25" in call("upload_start", "dev", items=[])["error"]
    assert "kind is one of" in call("upload_start", "dev", items=[{**items()[0], "kind": "exe"}])["error"]
    assert "under /wasm/" in call("upload_start", "dev", items=[{**items()[0], "target": "/web/x"}])["error"]
    assert "not a bundle namespace" in call("upload_start", "dev", items=[{**items()[1], "target": "wasm/x"}])["error"]
    assert "64 hex" in call("upload_start", "dev", items=[{**items()[0], "sha256": "x"}])["error"]
    assert "needs wasm.upload" in call("upload_start", "nobody", items=items())["error"]
    id = call("upload_start", "dev", items=items())["id"]
    assert "no such artifact" in call("upload_item", "dev", id=id, index=5, state="done")["error"]
    failed = call("upload_item", "dev", id=id, index=1, state="failed", error="commit refused: sha256 mismatch")["item"]
    assert failed["state"] == "failed" and failed["error"].startswith("commit refused")
    call("upload_finish", "dev", id=id)
    assert "has ended" in call("upload_item", "dev", id=id, index=0, state="done")["error"]
    assert "no upload 999" in call("upload_get", "dev", id=999)["error"]
    assert "not a bundle namespace" in call("upload_start", "dev", items=[{**items()[1], "target": "a/../b"}])["error"]

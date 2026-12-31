import hashlib
import json

import pytest

from fake_chain import Trap, run_timers, state
from kit import call, grant
from model import Canister, Event, Stand, Wasm, each, orchestra
from test_canisters import catalog


def bundle_files(namespace, files):
    for i in range(files):
        state["store"][f"/{namespace}/f{i:02}.js"] = f"v1-{i}".encode()
    state["store"][f"/{namespace}/.casals-bundle.json"] = b"{}"


def frontend(files=30):
    catalog()
    Wasm["app@1"].kind = "frontend"
    bundle_files("web/v1", files)
    cid = call("canister_create", stand="d1", name="web", wasm="app@1", controllers=["conductor"])["canister_id"]
    Canister["web"].files = {"/ids.js": "id=$canister:web"}
    return cid


def bundle(prefix):
    lines = "".join(f"{hashlib.sha256(v).hexdigest()}  {k[len(prefix) + 1:]}\n"
                    for k, v in sorted(state["store"].items()) if k.startswith(prefix + "/") and "casals-bundle" not in k)
    return hashlib.sha256(lines.encode()).hexdigest()


def test_deploy_runs_rounds_until_done():
    cid = frontend()
    out = call("content_deploy", canister="web", namespace="web/v1", bundle_sha256=bundle("/web/v1"))
    assert (out["status"], out["remaining"]) == ("running", 6)
    assert "already running" in call("content_deploy", canister="web")["error"]
    run_timers()
    live = state["canisters"][cid]["assets"]
    assert live["/ids.js"] == f"id={cid}".encode() and len(live) == 31 and ".casals-bundle.json" not in str(live)
    assert call("content_status")["deploys"][0]["status"] == "done"
    assert list(each(Event))[-1].type == "content_done"


def test_the_conductor_lets_itself_write_before_the_first_file():
    cid = frontend()
    state["calls"].clear()
    assert call("content_deploy", canister="web", namespace="web/v1")["ok"]
    names = [c[0] for c in state["calls"]]
    assert ("permit", cid, "conductor", True) in state["calls"] and names.index("permit") < names.index("apply")


def test_a_page_the_conductor_does_not_control_is_still_tried():
    frontend(3)
    state["fail"]["permit"] = "Caller is not a controller"
    assert call("content_deploy", canister="web", namespace="web/v1")["status"] == "done"


def test_a_content_deploy_notes_no_build_progress():
    import progress

    frontend(60)
    call("content_deploy", canister="web", namespace="web/v1")  # d1 is not built: still not a build
    run_timers()
    assert progress.builds == {}
    Stand["d1"].build_error = "install failed"  # a failed stand: casals upgrade --content is the runbook's fix
    state["store"]["/web/v1/f00.js"] = b"changed"
    call("content_deploy", canister="web", namespace="web/v1")
    assert progress.builds == {}


def store_listings():
    return [c for c in state["calls"] if c[:2] == ("files", "store")]


def test_the_rounds_of_a_deploy_list_the_store_once():
    import content

    frontend(25)
    call("content_deploy", canister="web", namespace="web/v1")
    assert len(content.bundles) == 1  # kept for the rounds still to come
    run_timers()
    assert call("content_status")["deploys"][0]["status"] == "done" and len(store_listings()) == 1
    assert content.bundles == {}
    call("content_deploy", canister="web", namespace="web/v1")
    assert len(store_listings()) == 2  # a new deploy reads the store afresh


def test_a_listing_older_than_the_ttl_is_read_again():
    import content

    frontend(25)
    call("content_deploy", canister="web", namespace="web/v1")
    state["now"] += content.BUNDLE_TTL + 1
    run_timers()
    assert len(store_listings()) == 2


def test_a_round_reads_the_files_it_writes_together():
    import content

    frontend(60)
    call("content_deploy", canister="web", namespace="web/v1")
    run_timers()
    assert [c[1] for c in state["calls"] if c[0] == "gather"] == [content.MAX_FILES, content.MAX_FILES, 11]


def test_a_failed_read_does_not_stop_the_other_reads_of_its_round():
    import content

    cid = frontend()
    state["fail"]["read"] = "store unreachable"
    assert call("content_deploy", canister="web", namespace="web/v1")["error"] == "store unreachable"
    assert len([c for c in state["calls"] if c[0] == "read" and c[2].startswith("/web/v1/")]) == content.MAX_FILES
    assert state["canisters"][cid]["assets"] == {}  # the round failed before it wrote


def test_new_bundle_replaces_and_deletes_stale_files():
    cid = frontend(2)
    call("content_deploy", canister="web", namespace="web/v1")
    state["store"]["/web/v2/f00.js"] = b"v2"
    assert call("content_deploy", canister="web", namespace="web/v2")["status"] == "done"
    assert state["canisters"][cid]["assets"] == {"/ids.js": f"id={cid}".encode(), "/f00.js": b"v2"}


def test_asset_properties_follow_the_policy_file():
    cid = frontend(2)
    policy = "/web/v1/.casals-assets.json"
    state["store"][policy] = json.dumps({"/f00.js": {"max_age": 60}}).encode()
    call("content_deploy", canister="web", namespace="web/v1")
    props = state["props"]
    assert props[(cid, "/f00.js")] == {"max_age": 60} and props[(cid, "/f01.js")] == {}
    state["store"][policy] = json.dumps({"/f01.js": {"max_age": 5}}).encode()
    call("content_deploy", canister="web", namespace="web/v1")
    assert props[(cid, "/f00.js")] == {} and props[(cid, "/f01.js")] == {"max_age": 5}
    assert "casals-assets" not in str(state["canisters"][cid]["assets"])


def test_checksum_mismatch_and_failed_round():
    cid = frontend()
    assert "expected" in call("content_deploy", canister="web", namespace="web/v1", bundle_sha256="0" * 64)["error"]
    call("content_deploy", canister="web", namespace="web/v1")
    state["canisters"][cid]["controllers"] = ["other"]
    run_timers()
    assert call("content_status")["deploys"][0]["status"] == "failed"
    grant("ann", "stand:d2", "canister.deploy")
    assert call("content_status", "ann")["deploys"] == []


def test_a_failed_deploy_leaves_the_canister_on_its_bundle():
    frontend()
    call("content_deploy", canister="web", namespace="web/v1")
    run_timers()
    state["store"]["/web/v2/f00.js"] = b"v2"
    assert "is empty" in call("content_deploy", canister="web", namespace="web/none")["error"]
    assert Canister["web"].content == "web/v1"
    assert "expected" in call("content_deploy", canister="web", namespace="web/v2", bundle_sha256="0" * 64)["error"]
    assert Canister["web"].content == "web/v1"
    call("content_deploy", canister="web", namespace="web/v2")
    assert Canister["web"].content == "web/v2"


def test_watchdog_fails_a_round_that_trapped(monkeypatch):
    import content
    import op
    import rounds

    class Trap(BaseException):  # like an IC trap, it escapes `except Exception`
        pass

    frontend()
    call("content_deploy", canister="web", namespace="web/v1")
    run_timers()
    for _, dog in [t for t in state["timers"] if t[0] == rounds.WATCHDOG]:
        dog()  # rounds that finished are left alone
    assert call("content_status")["deploys"][0]["status"] == "done"

    def trap(c, expected=""):
        raise Trap()
        yield
    monkeypatch.setattr(content, "sync", trap)
    state["timers"].clear()
    rounds.schedule("content", "web")
    try:
        op.run(rounds.tick())
    except Trap:
        pass
    assert rounds.queue == [] and rounds.running
    [dog] = [cb for secs, cb in state["timers"] if secs == rounds.WATCHDOG]
    dog()
    deploy = call("content_status")["deploys"][0]
    assert deploy["status"] == "failed" and "trapped" in deploy["error"] and not rounds.running


def test_wasm_catalog_and_uploads():
    catalog()
    grant("dev", "orchestra", "wasm.upload", "wasm.authorize")
    assert call("wasm_authorize", "dev", key="app@3", path="/wasm/app@3", sha256="ab")["updated"] is False
    assert call("wasm_authorize", "dev", key="app@3", memory_keep="true")["updated"] is True
    assert {w["key"] for w in call("wasm_list")["wasms"]} == {"app@1", "app@2", "app@3"}
    call("wasm_revoke", "dev", key="app@3")
    assert Wasm["app@3"] is None
    begun = call("wasm_upload_begin", "dev")
    assert begun["store_id"] == "store" and state["permits"]["dev"] is True
    state["now"] += 4000
    grant("eve", "orchestra", "wasm.upload")
    call("wasm_upload_begin", "eve")
    assert state["permits"]["dev"] is False
    ended = call("wasm_upload_end", "eve", prefix="/wasm/app@1")
    assert list(ended["files"]) == ["/wasm/app@1"] and state["permits"]["eve"] is False


def test_wasm_upload_end_reads_one_key():
    catalog()
    grant("dev", "orchestra", "wasm.upload")
    call("wasm_upload_begin", "dev")
    ended = call("wasm_upload_end", "dev", key="/wasm/app@1")
    assert list(ended["files"]) == ["/wasm/app@1"] and ended["files"]["/wasm/app@1"]["size"] > 0
    assert state["permits"]["dev"] is False
    call("wasm_upload_begin", "dev")
    assert call("wasm_upload_end", "dev", key="/wasm/missing@9")["files"] == {}


def test_asset_properties_go_into_no_call_unless_they_have_their_types():
    cid = frontend(2)
    policy = "/web/v1/.casals-assets.json"
    for bad in ({"max_age": "60 : nat64); headers = null"}, {"max_age": True}, {"max_age": -1},
                {"headers": {"x": 1}}, {"headers": ["x"]}, {"enable_aliasing": "yes"}):
        state["store"][policy] = json.dumps({"/f00.js": bad}).encode()
        out = call("content_deploy", canister="web", namespace="web/v1")
        assert "the asset properties of /f00.js are not max_age" in json.dumps(out), bad
    assert (cid, "/f00.js") not in state.get("props", {})


def test_content_goes_onto_a_stands_own_frontend_and_the_page_for_the_whole_orchestra():
    frontend(2)
    grant("ann", "stand:d1", "canister.create", "canister.deploy")
    assert call("canister_register", "ann", stand="d1", name="theirs", canister_id="t-id", kind="frontend")["ok"]
    out = call("content_deploy", "ann", canister="theirs", namespace="web/v1")
    assert "'theirs' is not its stand's own" in out["error"]
    orchestra().frontend_id = Canister["web"].canister_id  # the conductor's page, say
    assert "is not its stand's own" in call("content_deploy", "ann", canister="web", namespace="web/v1")["error"]
    grant("ops", "orchestra", "canister.deploy")
    assert call("content_deploy", "ops", canister="web", namespace="web/v1")["ok"]


def test_content_goes_onto_a_frontend_and_odd_arguments_leave_no_lock():
    import locks

    frontend(2)
    created_backend = call("canister_create", stand="d1", name="be", wasm="app@1", controllers=["conductor"])
    assert created_backend["ok"]
    Canister["be"].kind = "backend"
    assert "'be' is a backend: content goes onto a frontend" in call("content_deploy", canister="be",
                                                                     namespace="web/v1")["error"]
    for bad in (["web/v1"], {"a": 1}):
        assert "namespace, bundle_sha256 and props_sha256 are text" in call("content_deploy", canister="web", namespace=bad)["error"]
    assert locks.upgrading == {}
    assert call("content_deploy", canister="web", namespace="web/v1")["ok"]


def test_a_round_hashes_no_files_bytes(monkeypatch):
    """hashlib costs some 85,000 instructions a byte on the canister: a round that hashed 1.7 MB of files would trap.
    The store's own sha256 of each file, and the target's check of what it is sent, stand in for it."""
    import content

    hashed = []
    real = content.sha
    monkeypatch.setattr(content, "sha", lambda data: hashed.append(len(data)) or real(data))
    cid = frontend(3)
    big = bytes(range(256)) * 8192  # 2 MiB
    state["store"]["/web/v1/big.bin"] = big
    out = call("content_deploy", canister="web", namespace="web/v1")
    assert out["status"] == "done", out
    assert state["canisters"][cid]["assets"]["/big.bin"] == big
    assert hashed and max(hashed) < 1000, hashed  # the bundle's list of hashes and the per-deployment text, no file


def test_a_file_changed_in_the_store_between_two_rounds_is_refused(monkeypatch):
    import content

    monkeypatch.setattr(content, "MAX_FILES", 1)
    cid = frontend(3)
    out = call("content_deploy", canister="web", namespace="web/v1")
    assert (out["status"], out["remaining"]) == ("running", 3), out
    assert set(state["canisters"][cid]["assets"]) == {"/f00.js"}
    state["store"]["/web/v1/f01.js"] = b"other bytes"  # under the same key, after the bundle was listed
    run_timers()
    done = call("content_status")["deploys"][0]
    changed = hashlib.sha256(b"other bytes").hexdigest()
    assert done["status"] == "failed" and f"store file /web/v1/f01.js is {changed[:12]}, not the " in done["error"]
    assert "it changed in the store since; deploy the bundle again" in done["error"]
    assert "/f01.js" not in state["canisters"][cid]["assets"]


def during_the_first_round(monkeypatch, look):
    """`look()` runs once, inside the first round, before it has written a file."""
    import content

    real = content.sync

    def sync(c, *args):
        monkeypatch.setattr(content, "sync", real)
        look()
        return (yield from real(c, *args))
    monkeypatch.setattr(content, "sync", sync)


@pytest.mark.parametrize("earlier", [False, True])
def test_the_first_round_shows_as_running_not_as_the_copy_before(monkeypatch, earlier):
    frontend()
    if earlier:
        call("content_deploy", canister="web", namespace="web/v1")
        run_timers()
        assert call("content_status")["deploys"][0]["status"] == "done"
        state["store"]["/web/v1/f00.js"] = b"changed"
        state["now"] += 60
    seen, refused = [], []

    def look():
        [now] = call("content_status")["deploys"]
        seen.append((now["status"], now["remaining"], now["at"] == state["now"]))
        refused.append(call("content_deploy", canister="web", namespace="web/v1")["error"])
        refused.append(call("canister_upgrade", canister="web", wasm="app@1")["error"])

    during_the_first_round(monkeypatch, look)
    assert call("content_deploy", canister="web", namespace="web/v1")["ok"]
    assert seen == [("running", None, True)]
    assert refused == ["a content deploy of 'web' is already running", "a content deploy of 'web' is still running"]
    run_timers()
    assert [(d["status"], d["remaining"]) for d in call("content_status")["deploys"]] == [("done", 0)]


def test_a_first_round_that_fails_is_recorded_as_failed_and_can_be_tried_again():
    frontend(3)
    for error, shown in (("store unreachable", "store unreachable"), ("x" * 5000, "x" * 1000), ("", "Exception('')")):
        state["fail"]["read"] = error
        assert call("content_deploy", canister="web", namespace="web/v1") == {"ok": False, "error": error}
        [deploy] = call("content_status")["deploys"]
        assert (deploy["status"], deploy["remaining"], deploy["error"]) == ("failed", 0, shown)
        assert list(each(Event))[-1].type == "content_failed"
    assert call("content_deploy", canister="web", namespace="web/v1")["status"] == "done"


def test_a_first_round_that_trapped_does_not_run_for_ever():
    import locks

    frontend(3)
    state["trap"]["read"] = "instruction limit"
    with pytest.raises(Trap):
        call("content_deploy", canister="web", namespace="web/v1")
    state["now"] += locks.UPGRADE_MAX - 1
    assert call("content_status")["deploys"][0]["status"] == "running"
    assert "already running" in call("content_deploy", canister="web", namespace="web/v1")["error"]
    state["now"] += 1
    [deploy] = call("content_status")["deploys"]
    assert deploy["status"] == "failed" and "the first round trapped" in deploy["error"]
    assert call("content_deploy", canister="web", namespace="web/v1")["status"] == "done"


def test_a_canister_renamed_during_its_first_round_leaves_no_record_under_its_old_name(monkeypatch):
    frontend(3)
    during_the_first_round(monkeypatch, lambda: call("canister_set", canister="web", name="www"))
    assert call("content_deploy", canister="web", namespace="web/v1")["status"] == "done"
    assert [d["canister"] for d in call("content_status")["deploys"]] == ["www"]
    assert call("canister_create", stand="d1", name="web", wasm="app@1", controllers=["conductor"])["ok"]
    assert call("content_deploy", canister="web", namespace="web/v1")["status"] == "done"

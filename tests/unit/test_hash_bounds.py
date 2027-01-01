"""What the conductor hashes is bounded: hashlib costs some 85,000 instructions a byte on the canister. An access code,
a canister's per-deployment files, a stand template, the list a bundle's hash covers and a principal's text are
refused past their limit when they are written or built, with the limit named; a row stored over a limit before still
reads."""

import pytest

import content
import grants
import ids
import stands
from fake_chain import run_timers, state
from kit import call
from model import Canister, Section, Stand
from test_canisters import catalog
from test_content import bundle, frontend


def test_an_access_code_is_at_most_256_characters_and_a_longer_one_is_not_hashed(monkeypatch):
    hashed = []
    real = grants.checksum
    monkeypatch.setattr(grants, "checksum", lambda code: hashed.append(len(code)) or real(code))
    out = call("grant_claim", "ann", code="x" * 257)
    assert "an access code is text of at most 256 characters" in out["error"] and hashed == []
    assert "invalid or already used access code" in call("grant_claim", "ann", code="x" * 256)["error"]
    assert "at most 256 characters" in call("grant_claim", "ann", code=["not", "text"])["error"]


def test_a_canisters_per_deployment_files_are_at_most_32000_bytes():
    catalog()
    over = {"/a.js": "x" * (content.FILES_BYTES - 4)}  # 5 bytes of path
    assert "its per-deployment files are 32,001 bytes, at most 32,000" in call("canister_set", canister="c1", files=over)["error"]
    assert Canister["c1"].files == {}
    assert call("canister_set", canister="c1", files={"/a.js": "x" * (content.FILES_BYTES - 5)})["ok"]
    assert "files are a path to its text" in call("canister_set", canister="c1", files={"/a.js": 5})["error"]


def test_files_stored_over_the_limit_still_read_and_are_refused_when_shipped():
    frontend(2)
    Canister["web"].files = {"/big.js": "x" * 40_000}  # stored before the limit
    assert call("orchestra_get")["ok"] and call("orchestra_export")["ok"]
    out = call("content_deploy", canister="web", namespace="web/v1")
    assert "web: its per-deployment files are 40,007 bytes, at most 32,000" in out["error"]


def test_a_stand_template_is_at_most_32000_bytes_and_so_are_its_members_files():
    catalog()
    big = {"canisters": [{"name": "{stand}-api", "wasm": "app@1", "install_arg": "x" * stands.TEMPLATE_BYTES}]}
    assert "the stand template is " in (out := call("section_set", section="s1", template=big))["error"]
    assert "bytes as JSON, at most 32,000" in out["error"]
    # A member's files are within the template's size; their shape is checked with it, their size again when built.
    files = {"canisters": [{"name": "{stand}-web", "wasm": "app@1", "files": {"/a.js": 5}}]}
    assert "member {stand}-web: files are a path to its text" in call("section_set", section="s1", template=files)["error"]
    assert "at most 32,000" in call("section_create", name="s9", template=big)["error"]
    assert Section["s9"] is None or Section["s9"].template is None  # no template is stored
    assert Section["s1"].template is None


def test_a_template_stored_over_the_limit_still_reads_and_is_refused_when_built():
    catalog()
    assert call("section_set", section="s1", template={"canisters": [{"name": "{stand}-api", "wasm": "app@1"}]})["ok"]
    assert call("stand_create", section="s1", name="t1")["ok"]  # requested, not built yet
    big = {"canisters": [{"name": "{stand}-api", "wasm": "app@1", "install_arg": "x" * stands.TEMPLATE_BYTES}]}
    Section["s1"].template = big  # stored before the limit
    assert call("orchestra_get")["ok"] and call("orchestra_export")["ok"]
    run_timers()
    assert "the stand template of section 's1' is 32,076 bytes as JSON, at most 32,000" in Stand["t1"].build_error
    assert Canister["t1-api"] is None
    out = call("stand_create", section="s1", name="t2")
    assert "the stand template of section 's1' is 32,076 bytes as JSON, at most 32,000" in out["error"]
    assert Stand["t2"] is None


def test_a_bundle_whose_list_passes_100000_bytes_is_refused_when_deployed():
    frontend(0)
    for i in range(1400):  # about 75 bytes a line: 105,000 bytes
        state["store"][f"/web/v1/f{i:04}.js"] = b"x"
    out = call("content_deploy", canister="web", namespace="web/v1")
    assert "bundle web/v1 lists 1401 files, 10" in out["error"] and "at most 100,000 (about 900 files)" in out["error"]
    assert call("orchestra_get")["ok"]


def test_the_hash_of_a_listing_goes_with_it_and_a_new_listing_hashes_again(monkeypatch):
    monkeypatch.setattr(content, "MAX_FILES", 1)
    frontend(3)
    pin = bundle("/web/v1")
    assert call("content_deploy", canister="web", namespace="web/v1", bundle_sha256=pin)["status"] == "running"
    when, want, found, props = content.bundles[("web", "web/v1")]
    assert found == content.bundle_hash(want) == pin
    state["store"]["/web/v1/new.js"] = b"added after the listing"
    state["now"] += content.BUNDLE_TTL + 1  # the next round lists the store again, and hashes what it lists
    run_timers()
    done = call("content_status")["deploys"][0]
    assert done["status"] == "failed" and f"store bundle web/v1 is {bundle('/web/v1')[:12]}" in done["error"]
    assert ("web", "web/v1") not in content.bundles or content.bundles[("web", "web/v1")][2] != pin


def test_orchestra_up_hashes_each_sections_template_once(monkeypatch):
    import up
    from test_up import setup, sheet

    hashed = []
    real = up.template_hash
    monkeypatch.setattr(up, "template_hash", lambda section: hashed.append(section.name) or real(section))
    setup()
    doc = sheet()
    doc["sections"][1]["template"] = {"canisters": [{"name": "{stand}-api", "wasm": "ms@1"}]}
    doc["sections"][1]["stands"] += [{"name": "Two", "canisters": []}, {"name": "Three", "canisters": []}]
    assert call("orchestra_up", **doc)["ok"]
    assert hashed.count("App") == 1, hashed


def test_a_principals_text_over_64_characters_is_refused_before_it_is_decoded():
    with pytest.raises(ValueError, match="wrong length"):
        ids.raw_of("a" * 65)
    with pytest.raises(ValueError, match="wrong length"):
        ids.raw_of("a" * 2_000_000)
    assert ids.is_canister_id("ryjl3-tyaaa-aaaaa-aaaba-cai")

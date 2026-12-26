"""A sheet's `files` keys name files inside the canister, and `up` writes them only inside its own copy of the UI."""

import json
import os

import pytest

import cli_kit
from casals_cli import conductor, sheetv2, up
from casals_cli.bundle import BundleError

EXAMPLES = os.path.join(os.path.dirname(os.path.abspath(sheetv2.__file__)), "examples")


def minimal(files: dict) -> dict:
    with open(os.path.join(EXAMPLES, "minimal.json")) as f:
        doc = json.load(f)
    doc["conductor"]["frontend"]["files"] = files
    return doc


@pytest.mark.parametrize("key", ["/../escaped/OUTSIDE.txt", "/a/../../b", "//etc/x", "/a/./b", "/", "/a\\b"])
def test_a_files_key_that_is_not_a_plain_path_is_refused(key):
    errors = sheetv2.validate(minimal({key: "text"}), "local")
    assert any(".files: " in e and repr(key) in e for e in errors), errors


def test_the_keys_sheets_use_pass():
    assert sheetv2.validate(minimal({"/canister_ids.js": "x", "/.well-known/casals.json": "{}"}), "local") == []


def test_a_member_canisters_files_are_checked_too():
    doc = minimal({})
    del doc["conductor"]["frontend"]["files"]
    doc.setdefault("sections", []).append({"name": "Web", "stands": [{"name": "Site", "canisters": [
        {"name": "site-frontend", "kind": "frontend", "mode": "managed", "wasm": "certified-assets@0.3.0",
         "controllers": ["$self"], "files": {"/../x": "y"}}]}]})
    errors = sheetv2.validate(doc, "local")
    assert any(".files: '/../x'" in e for e in errors), errors


def test_with_files_writes_nothing_outside_its_copy(tmp_path, monkeypatch):
    cli_kit.operator(tmp_path, monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>")
    with pytest.raises(BundleError):
        conductor.with_files(str(dist), {"/../escaped/OUTSIDE.txt": "text"})
    assert not (tmp_path / "escaped").exists() and not (tmp_path / "tmp" / "escaped").exists()
    copy = conductor.with_files(str(dist), {"/canister_ids.js": "ids"})
    assert open(os.path.join(copy, "canister_ids.js")).read() == "ids"


def test_a_key_through_a_linked_folder_is_refused(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    os.symlink(outside, root / "sub")
    with pytest.raises(BundleError):
        conductor.path_inside(str(root), "/sub/x")
    assert conductor.path_inside(str(root), "/a/b") == os.path.join(str(root), "a", "b")


def test_up_refuses_the_sheet_and_writes_nothing(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["conductor"]["frontend"]["files"] = {"/../../planted/.bashrc": "text\n"}
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(RuntimeError, match="sheet validation failed"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert not any("planted" in dirs for _, dirs, _ in os.walk(tmp_path))

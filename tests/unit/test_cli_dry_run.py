"""`up --dry-run` changes nothing: no Commit grant on the store, no upload, no deletion, no build. It resolves, hashes
and compares with the store's listing, and says what a run would upload or delete."""

import os

import pytest

import cli_kit
from casals_cli import registry, up


def built_once(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    (tmp_path / "sheet" / "ui" / "old.js").write_text("old")
    path = cli_kit.write(root, cli_kit.sheet())
    ic, store = cli_kit.chain(root)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=cli_kit.sheet())
    # the orchestra is not built yet (a resumed up), and the sheet's sources have changed since
    ic.queries[("new-canister-001", "orchestra_get")] = {"ok": True, "canisters": [], "built_at": None}
    os.remove(os.path.join(root, "ui", "old.js"))
    (tmp_path / "sheet" / "ui" / "index.html").write_text("<html>changed</html>")
    (tmp_path / "sheet" / "hello.wasm").write_bytes(b"\0asm\x01\0\0\0HELLO-v2")
    return root, path, ic, store


def test_a_dry_run_writes_nothing_to_the_store(tmp_path, monkeypatch):
    root, path, ic, store = built_once(tmp_path, monkeypatch)
    commits, grants, files = len(store.commits), store.grants, dict(store.files)
    res = up.run_up(ic, path, "local", project_root=root, dry_run=True, sheet=cli_kit.sheet())
    assert len(store.commits) == commits and store.grants == grants and store.files == files
    actions = {row["path"]: row["action"] for row in res["store"]}
    assert actions["hello@1.0.0.wasm.gz"] == "would upload"
    assert actions["frontend/ui/index.html"] == "would upload"
    assert actions["frontend/ui/old.js"] == "would delete"


def test_a_dry_run_builds_nothing(tmp_path, monkeypatch):
    root, path, ic, store = built_once(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["registry"]["wasms"][2]["source"] = "build:casals_backend"
    monkeypatch.setattr(registry, "_build_canister_artifact",
                        lambda *a, **k: pytest.fail("a dry run ran a build"))
    res = up.run_up(ic, path, "local", project_root=root, dry_run=True, sheet=doc)
    assert {"path": "hello@1.0.0.wasm.gz", "action": "not built (dry run)", "sha256": ""} in res["store"]


def test_a_run_still_uploads(tmp_path, monkeypatch):
    root, path, ic, store = built_once(tmp_path, monkeypatch)
    assert store.files.get("/frontend/ui/old.js") is not None

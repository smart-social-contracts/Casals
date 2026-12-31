"""`up --dry-run` changes nothing: no Commit grant on the store, no upload, no deletion, no build. It resolves, hashes
and compares with the store's listing, and says what a run would upload or delete."""

import json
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


def test_a_new_access_code_is_printed_by_the_run_that_sends_it_and_kept_by_the_next(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["environments"]["local"]["principals"]["admin"] = "$new_access_code"
    doc["conductor"]["commanders"].append({"principal": "$principal:admin", "permissions": "*"})
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    ic.queries[("new-canister-001", "orchestra_get")] = {"ok": True, "canisters": [], "built_at": None}
    ic.updates[("new-canister-001", "orchestra_up")] = {"ok": False, "error": "stopped"}

    kept = up.Bindings("scratch", "local", "", "").path()

    def run(**kwargs):
        with pytest.raises(RuntimeError, match="stopped"):
            up.run_up(ic, path, "local", project_root=root, sheet=doc, **kwargs)
        sent = [json.loads(args[2]) for op, args, _ in ic.calls if op == "call_update" and args[1] == "orchestra_up"][-1]
        [slot] = [g["principal"] for g in sent["grants"] if g["principal"].startswith("sha256:")]
        err = capsys.readouterr().err
        printed = [line.split()[1] for line in err.splitlines() if line.startswith("  admin: ")]
        assert printed or f"admin: the code an earlier run printed stays; for a new one, delete its access_codes entry in {kept}" in err
        return slot, printed

    slot, [code] = run(yes=True)
    assert up.code_checksum(code) == slot
    assert run(yes=True) == (slot, []) == run(dry_run=True)
    os.remove(kept)
    ic.updates[("new-canister-002", "orchestra_up")] = {"ok": False, "error": "stopped"}
    other, printed = run(yes=True)
    assert other != slot and [up.code_checksum(c) for c in printed] == [other]


def test_a_dry_run_prints_no_access_code(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["environments"]["local"]["principals"]["admin"] = "$new_access_code"
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    up.run_up(ic, path, "local", project_root=root, dry_run=True, sheet=doc)
    assert "New access codes" not in capsys.readouterr().err and up.load_bindings("scratch", "local") is None

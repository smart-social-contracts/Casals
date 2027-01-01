"""`up --dry-run` changes nothing: no Commit grant on the store, no upload, no deletion, no build. It resolves, hashes
and compares with the store's listing, and says what a run would upload or delete."""

import json
import os

import pytest

import cli_kit
from casals_cli import registry, sheetv2, ship, up, upgrade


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


@pytest.mark.parametrize("held", [False, True])
def test_an_upgrade_keeps_commit_on_the_store_only_if_it_held_it(tmp_path, monkeypatch, held):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, store = cli_kit.chain(root)
    me = ic.deployer_principal()
    ic.controllers["store-id"] = [me]
    store.permitted["Commit"] = {me} if held else set()
    monkeypatch.setattr(upgrade, "ensure_registry_uploads", lambda *a, **k: ready.append(me in store.permitted["Commit"]))
    ready = []
    upgrade._upload_rows(ic, cli_kit.sheet(), sheet_path=cli_kit.write(root, cli_kit.sheet()), project_root=root,
                         store_id="store-id", deployer=me, wasm_families={"hello"}, namespaces=set(), env="local")
    assert ready == [True] and store.permitted["Commit"] == ({me} if held else set())


@pytest.mark.parametrize("before", [["ms"], ["ms", "deployer"]])
@pytest.mark.parametrize("answer", ["executed", "pending"])
def test_a_backend_install_leaves_the_controllers_as_they_were(tmp_path, monkeypatch, before, answer):
    root = cli_kit.operator(tmp_path, monkeypatch)
    ic, _ = cli_kit.chain(root)
    me = ic.deployer_principal()
    up.Bindings("scratch", "local", ic.network_url, "", {"casals-backend": "be"}).save()
    was = ic.controllers["be"] = [me if c == "deployer" else c for c in before]
    ic.queries[("be", "orchestra_get")] = {"ok": True, "multisig_id": "ms"}
    (tmp_path / "sheet" / ship.WASM_REL).parent.mkdir(parents=True)
    (tmp_path / "sheet" / ship.WASM_REL).write_bytes(cli_kit.CONDUCTOR)
    cli_kit.write(root, cli_kit.sheet())

    def ask(ic, cid, who, ms):
        if who not in ic.controllers[cid]:
            ic.controllers[cid] = [*was, who]  # at once, or once the committee has approved
            if answer == "pending":
                raise RuntimeError("pending")

    monkeypatch.setattr(ship, "ensure_control", ask)
    monkeypatch.setattr(ic, "install_wasm", lambda *a, **k: pytest.fail("stopped"))
    if answer == "pending" and me not in was:
        with pytest.raises(RuntimeError, match="pending"):
            ship._install_backend(ic, root, "local", "casals.json", ship.ProgressMeter())
        assert up.load_bindings("scratch", "local").lent_to == me
    with pytest.raises(pytest.fail.Exception):
        ship._install_backend(ic, root, "local", "casals.json", ship.ProgressMeter())
    assert ic.controllers["be"] == was and up.load_bindings("scratch", "local").lent_to == ""
    bindings = up.load_bindings("scratch", "local")
    bindings.lent_to, ic.controllers["be"] = me, ["ms", me]  # a run that ended between the install and giving back
    bindings.save()
    monkeypatch.setattr(ic, "read_module_hash", lambda cid: ship._wasm_hash(str(tmp_path / "sheet" / ship.WASM_REL)))
    ship._install_backend(ic, root, "local", "casals.json", ship.ProgressMeter())
    assert ic.controllers["be"] == ["ms"]


def test_up_names_the_keys_that_have_no_effect(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    [hello] = doc["sections"][0]["stands"][0]["canisters"]
    assert sheetv2.without_effect(doc) == []
    call = {"method": "set", "args": "", "converged_when": {"query": "get"}}
    hello.update(health=[{"query": "health", "expect": "ok"}], config=[call])
    member = {**hello, "name": "{stand}-api", "upgrade": "reinstall", "allow_destructive": True}
    doc["sections"].append({"name": "More", "arrangements": {"stand_template": {"canisters": [member]}}})
    warnings = [f"warning: `{key}` has no effect in this release: {names}" for key, names in (
        ("health", "hello-backend, {stand}-api"), ("converged_when", "hello-backend, {stand}-api"),
        ("upgrade: reinstall", "{stand}-api"))]
    assert sheetv2.without_effect(doc) == warnings
    del doc["sections"][1]
    path = cli_kit.write(root, doc)
    up.run_up(cli_kit.chain(root)[0], path, "local", project_root=root, dry_run=True, sheet=doc)
    assert "warning: `health` has no effect in this release: hello-backend" in capsys.readouterr().err
    with pytest.raises(RuntimeError, match="no conductor|not built|bindings"):
        upgrade.run_upgrade(cli_kit.chain(root)[0], path, "local", wasms=["hello"], contents=[], stands=[], sections=[],
                            project_root=root)
    assert "warning: `converged_when` has no effect in this release: hello-backend" in capsys.readouterr().err

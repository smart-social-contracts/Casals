"""The CLI builds (make for a build: row, npm for the conductor's UI), and takes a file of the checkout that no
registry row names, only in the Casals checkout it runs from: with `pip install` the working folder is somebody
else's repository. Off a local network such a file is named in the plan with its sha256."""

import hashlib
import os
import subprocess

import pytest

import cli_kit
from casals_cli import frontend_bootstrap, registry, up, util

MAIN = {"network": "ic", "principals": {"operator": "$deployer"}, "cycles": {"min_balance_tc": 0.5, "budget_tc": 100}}
REPO = os.path.dirname(os.path.dirname(os.path.abspath(util.__file__)))


@pytest.fixture
def no_children(monkeypatch):
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: ran.append(cmd) or pytest.fail(f"ran {cmd}"))
    return ran


def test_only_the_checkout_the_cli_runs_from_counts(tmp_path):
    assert util.own_checkout(REPO)
    (tmp_path / "casals_cli").mkdir()
    (tmp_path / "casals_cli" / "main.py").write_text("")
    (tmp_path / "seed" / "templates").mkdir(parents=True)
    assert not util.own_checkout(str(tmp_path))  # looks like a checkout, but is not this CLI's


def test_a_build_row_builds_nothing_in_another_folder(tmp_path, no_children):
    with pytest.raises(RuntimeError, match="builds only in the Casals checkout this CLI runs from"):
        registry.resolve_source("build:casals_backend", sheet_dir=str(tmp_path), project_root=str(tmp_path))
    assert no_children == []


def test_the_ui_is_not_built_or_taken_from_another_folder(tmp_path, no_children):
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("theirs")
    with pytest.raises(RuntimeError, match="only in the Casals checkout this CLI runs from"):
        frontend_bootstrap.ensure_asset_build("frontend", str(tmp_path))
    assert no_children == []


def no_backend_row(root):
    doc = cli_kit.sheet()
    doc["environments"]["prod"] = dict(MAIN)
    doc["registry"]["wasms"] = [w for w in doc["registry"]["wasms"] if w["family"] != "casals-backend"]
    return doc, cli_kit.write(root, doc)


def test_off_local_the_unnamed_checkout_build_is_refused_outside_the_checkout(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    os.makedirs(os.path.join(root, ".basilisk", "casals_backend"))
    open(os.path.join(root, ".basilisk", "casals_backend", "casals_backend.wasm"), "wb").write(b"\0asm\x01\0\0\0X")
    doc, path = no_backend_row(root)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(RuntimeError, match="has no registry.wasms row; off a local network"):
        up.run_up(ic, path, "prod", yes=True, project_root=root, sheet=doc)
    assert not [c for c in ic.calls if c[0] in ("create_detached", "install_wasm")]


def test_off_local_the_checkout_build_is_named_with_its_sha256_and_installed(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    build = b"\0asm\x01\0\0\0CHECKOUT-BUILD"
    os.makedirs(os.path.join(root, ".basilisk", "casals_backend"))
    open(os.path.join(root, ".basilisk", "casals_backend", "casals_backend.wasm"), "wb").write(build)
    monkeypatch.setattr("casals_cli.conductor.own_checkout", lambda p: os.path.realpath(p) == os.path.realpath(root))
    doc, path = no_backend_row(root)
    ic, _ = cli_kit.chain(root)
    installed, real = [], ic.install_wasm
    ic.install_wasm = lambda cid, wasm, mode="install": installed.append(open(wasm, "rb").read()) or real(cid, wasm, mode=mode)
    up.run_up(ic, path, "prod", yes=True, project_root=root, sheet=doc)
    out = capsys.readouterr()
    assert f"local build, not pinned: sha256 {hashlib.sha256(build).hexdigest()}" in out.out + out.err
    assert installed[0] == build


def test_on_a_local_network_the_checkout_build_stands_in_as_before(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    os.makedirs(os.path.join(root, ".basilisk", "casals_backend"))
    wasm = os.path.join(root, ".basilisk", "casals_backend", "casals_backend.wasm")
    open(wasm, "wb").write(b"\0asm\x01\0\0\0LOCAL")
    doc, path = no_backend_row(root)
    ic, _ = cli_kit.chain(root)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert [args[1] for op, args, _ in ic.calls if op == "install_wasm"][0] == wasm

"""A conductor module whose registry row does not resolve or does not match its sha256 stops `up` before any canister
is touched; only a sheet with no row at all falls back to the build in the checkout."""

import os

import pytest

import cli_kit
from casals_cli import up


def checkout_build(root):
    os.makedirs(os.path.join(root, ".basilisk", "casals_backend"))
    path = os.path.join(root, ".basilisk", "casals_backend", "casals_backend.wasm")
    with open(path, "wb") as f:
        f.write(b"\0asm\x01\0\0\0CHECKOUT-BUILD")
    return path


def installs(ic):
    return [c for c in ic.calls if c[0] in ("install_wasm", "create_detached", "icp_project")]


def test_a_conductor_module_that_fails_its_pin_installs_nothing(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    checkout_build(root)
    (tmp_path / "sheet" / "backend.wasm").write_bytes(b"\0asm\x01\0\0\0CHANGED")
    doc = cli_kit.sheet()
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert installs(ic) == []


def test_a_store_module_that_fails_its_pin_stops_before_the_backend_is_installed(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["registry"]["wasms"][1]["sha256"] = "00" * 32  # certified-assets, the store's
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert installs(ic) == []


def test_a_row_that_does_not_resolve_installs_nothing(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    checkout_build(root)
    os.unlink(os.path.join(root, "backend.wasm"))
    doc = cli_kit.sheet()
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(FileNotFoundError):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert installs(ic) == []


@pytest.mark.parametrize("version", ["99.0", "main"])
def test_a_version_the_registry_does_not_list_installs_nothing(tmp_path, monkeypatch, version):
    root = cli_kit.operator(tmp_path, monkeypatch)
    checkout_build(root)
    doc = cli_kit.sheet()
    doc["registry"]["wasms"][0]["version"] = "0.8.0"
    doc["conductor"]["backend"]["wasm"] = f"casals-backend@{version}"
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    with pytest.raises(ValueError, match=f"lists no casals-backend@{version}, only casals-backend@0.8.0"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert installs(ic) == []


def test_without_a_row_the_checkout_build_is_installed(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    build = checkout_build(root)
    doc = cli_kit.sheet()
    doc["registry"]["wasms"] = [w for w in doc["registry"]["wasms"] if w["family"] != "casals-backend"]
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert [args[1] for op, args, _ in ic.calls if op == "install_wasm"][0] == build


def test_a_pinned_module_is_installed_from_its_row(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    checkout_build(root)
    doc = cli_kit.sheet()
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    first = [args[1] for op, args, _ in ic.calls if op == "install_wasm"][0]
    assert ".basilisk" not in first

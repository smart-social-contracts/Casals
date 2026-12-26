"""`up` and `upgrade` hold the registry to its pins off a local network, from the same code as `casals pins`, before
anything is installed; a local build is installed as the plan hashed it."""

import hashlib

import pytest

import cli_kit
from casals_cli import pins, registry, up, upgrade

MAIN = {"network": "ic", "principals": {"operator": "$deployer"}, "cycles": {"min_balance_tc": 0.5, "budget_tc": 100}}


def on_main(doc):
    doc["environments"]["prod"] = dict(MAIN)
    return doc


def nothing_created(ic):
    return not [c for c in ic.calls if c[0] in ("create_detached", "install_wasm", "icp_project")]


def test_a_remote_row_without_a_pin_stops_up_before_anything_is_created(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = on_main(cli_kit.sheet())
    doc["registry"]["wasms"].append({"family": "extra", "version": "1.0.0", "source": "https://example.test/x.wasm"})
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    with pytest.raises(RuntimeError, match=r"(?s)refused on prod .*extra@1.0.0: pins no sha256"):
        up.run_up(ic, path, "prod", yes=True, project_root=root, sheet=doc)
    assert nothing_created(ic) and store.files == {}


def test_the_same_row_passes_on_a_local_network():
    doc = cli_kit.sheet()
    doc["registry"]["wasms"].append({"family": "extra", "version": "1.0.0", "source": "https://example.test/x.wasm"})
    assert pins.enforce(doc, "local") == []


def test_up_lists_each_local_builds_sha256_and_installs_those_bytes(tmp_path, monkeypatch, capsys):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = on_main(cli_kit.sheet())
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    up.run_up(ic, path, "prod", yes=True, project_root=root, sheet=doc)
    out = capsys.readouterr()
    text = out.out + out.err
    hello = hashlib.sha256(cli_kit.WASMS["hello.wasm"]).hexdigest()
    assert f"local build, not pinned: sha256 {hello}" in text
    assert store.files["/wasm/hello@1.0.0.wasm.gz"] is not None


def test_a_local_build_that_changes_after_the_plan_is_not_installed(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = on_main(cli_kit.sheet())
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    verdicts = pins.enforce(doc, "prod")
    planned = registry.pin_local_rows(doc, verdicts, sheet_path=path, project_root=root)
    assert {r["row"] for r in planned} >= {"hello@1.0.0", "certified-assets@0.3.0", "frontend/ui"}
    (tmp_path / "sheet" / "hello.wasm").write_bytes(b"\0asm\x01\0\0\0SWAPPED")
    with pytest.raises(ValueError, match="sha256 mismatch"):
        registry.ensure_registry_uploads(ic, doc, sheet_path=path, project_root=root, store_id="store-id")
    assert "/wasm/hello@1.0.0.wasm.gz" not in store.files


def test_an_unsigned_release_row_needs_the_flag_naming_it(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = on_main(cli_kit.sheet())
    doc["registry"]["wasms"].append({"family": "ic-frontend", "version": "1.0.1", "sha256": "ab" * 32,
                                     "source": "release:smart-social-contracts/ic-frontend@v1.0.1:ic-frontend.wasm.gz"})
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    monkeypatch.setattr(pins, "fetch_url", lambda url: None)  # no checksum file at all
    with pytest.raises(RuntimeError, match="--allow-unsigned ic-frontend@1.0.1"):
        up.run_up(ic, path, "prod", yes=True, project_root=root, sheet=doc)
    assert nothing_created(ic)
    verdicts = up.check_registry(doc, path, "prod", root, allow_unsigned=["ic-frontend@1.0.1"], dry_run=True)
    assert [v["detail"] for v in verdicts if v["row"] == "ic-frontend@1.0.1"][0].startswith(
        "release not signed, pinned by sha256 only")


def test_upgrade_checks_the_rows_it_ships_before_it_uploads(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = on_main(cli_kit.sheet())
    doc["registry"]["wasms"].append({"family": "extra", "version": "1.0.0", "source": "http://example.test/x.wasm",
                                     "sha256": "ab" * 32})
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    with pytest.raises(RuntimeError, match="extra@1.0.0: is fetched over plain http"):
        upgrade._upload_rows(ic, doc, sheet_path=path, project_root=root, store_id="store-id", deployer="op",
                             wasm_families={"extra"}, namespaces=set(), env="prod")
    assert store.files == {}
    with pytest.raises(ValueError, match="ships no such row"):
        upgrade._upload_rows(ic, doc, sheet_path=path, project_root=root, store_id="store-id", deployer="op",
                             wasm_families=set(), namespaces=set(), env="prod", allow_unsigned=["extra@1.0.0"])

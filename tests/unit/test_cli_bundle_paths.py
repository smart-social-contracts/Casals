"""A bundle's path is a folder of the store of its own: not the store's root, not the wasm folder, and not inside or
around another bundle's, since publishing a bundle replaces everything under its path."""

import pytest

import cli_kit
from casals_cli import registry, sheetv2


def with_bundles(*paths):
    doc = cli_kit.sheet()
    doc["registry"]["bundles"] = [{"path": p, "source": "local:ui"} for p in paths]
    doc["conductor"]["frontend"]["content"] = paths[0]
    return doc


@pytest.mark.parametrize("path", ["/", "//", "/wasm", "wasm", "wasm/x", "/wasm/", "a//b", "a/../b", "./a"])
def test_a_path_that_is_no_bundle_folder_is_refused(path):
    assert any("registry.bundles[0].path" in e for e in sheetv2.validate(with_bundles(path), "local"))


@pytest.mark.parametrize("paths", [("frontend", "frontend/ui"), ("frontend/ui", "frontend"), ("a/b", "/a/b/")])
def test_overlapping_bundle_paths_are_refused(paths):
    assert any("overlaps" in e for e in sheetv2.validate(with_bundles(*paths), "local"))


def test_separate_folders_pass():
    assert sheetv2.validate(with_bundles("frontend/ui", "frontend/ui2", "frontend/site/main"), "local") == []


def test_publishing_at_the_root_deletes_nothing(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    registry.ensure_registry_uploads(ic, doc, sheet_path=path, project_root=root, store_id="store-id")
    before = sorted(store.files)
    for ns in ("/", "/wasm"):
        bad = cli_kit.sheet()
        bad["registry"]["wasms"] = []
        bad["registry"]["bundles"] = [{"path": ns, "source": "local:ui"}]
        with pytest.raises(ValueError, match="not a bundle folder"):
            registry.ensure_registry_uploads(ic, bad, sheet_path=path, project_root=root, store_id="store-id")
    assert sorted(store.files) == before

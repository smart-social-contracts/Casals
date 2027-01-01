"""A folder `up` publishes (a `local:` bundle, the conductor UI's dist) holds only regular files: a symbolic link in it
is refused, so nothing it points at reaches the store or the UI."""

import os
from pathlib import Path

import pytest
import yaml

import cli_kit
from casals_cli import bundle, conductor, frontend_bootstrap, up
from casals_cli.bundle import BundleError


def folder_with_links(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("not for publishing")
    (outside / "dir").mkdir()
    (outside / "dir" / "inner").write_text("not for publishing")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>")
    return dist, outside


@pytest.mark.parametrize("make", [
    lambda dist, outside: os.symlink(outside / "secret", dist / "key.txt"),
    lambda dist, outside: os.symlink(outside / "dir", dist / "linked"),
    lambda dist, outside: os.symlink("/proc/self/environ", dist / "env.txt"),
    lambda dist, outside: os.symlink(outside / "missing", dist / "dangling"),
], ids=["file", "folder", "environ", "dangling"])
def test_a_link_in_a_bundle_folder_is_refused(tmp_path, make):
    dist, outside = folder_with_links(tmp_path)
    make(dist, outside)
    with pytest.raises(BundleError, match="symbolic link"):
        bundle.read_dir(str(dist))
    with pytest.raises(BundleError, match="symbolic link"):
        bundle.read_bundle(str(dist))


def test_a_folder_of_regular_files_reads_as_before(tmp_path):
    dist, _ = folder_with_links(tmp_path)
    (dist / "a").mkdir()
    (dist / "a" / "b.js").write_text("b")
    assert bundle.read_dir(str(dist)) == {"a/b.js": b"b", "index.html": b"<html></html>"}


def test_a_fifo_is_not_a_file_to_publish(tmp_path):
    dist, _ = folder_with_links(tmp_path)
    os.mkfifo(dist / "pipe")
    with pytest.raises(BundleError, match="not a regular file"):
        bundle.read_dir(str(dist))


def test_the_ui_copies_refuse_links(tmp_path, monkeypatch):
    cli_kit.operator(tmp_path, monkeypatch)
    dist, outside = folder_with_links(tmp_path)
    os.symlink(outside / "secret", dist / "key.txt")
    with pytest.raises(BundleError, match="symbolic link"):
        conductor.with_files(str(dist), {"/canister_ids.js": "ids"})
    project = tmp_path / "project"
    with pytest.raises(BundleError, match="symbolic link"):
        frontend_bootstrap.write_icp_project(str(project), str(dist), "local", "http://127.0.0.1:8000", {})
    assert not (project / "casals_frontend_dist" / "key.txt").exists()


def test_the_ui_copy_of_regular_files_is_made(tmp_path, monkeypatch):
    cli_kit.operator(tmp_path, monkeypatch)
    dist, _ = folder_with_links(tmp_path)
    project = tmp_path / "project"
    frontend_bootstrap.write_icp_project(str(project), str(dist), "local", "http://127.0.0.1:8000", {})
    assert (project / "casals_frontend_dist" / "index.html").read_text() == "<html></html>"


def test_up_publishes_nothing_a_link_points_at(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "id_key").write_text("PRIVATE")
    os.symlink(tmp_path / "outside" / "id_key", os.path.join(root, "ui", "key.txt"))
    os.symlink("/proc/self/environ", os.path.join(root, "ui", "env.txt"))
    doc = cli_kit.sheet()
    path = cli_kit.write(root, doc)
    ic, store = cli_kit.chain(root)
    with pytest.raises(BundleError, match="symbolic link"):
        up.run_up(ic, path, "local", yes=True, project_root=root, sheet=doc)
    assert not [k for k in store.files if k.endswith(("key.txt", "env.txt"))]
    for dirpath, _, files in os.walk(tmp_path / "home"):
        assert "key.txt" not in files and "env.txt" not in files, dirpath


def test_every_icp_project_pins_its_asset_recipe_by_hash(tmp_path):
    (tmp_path / "dist").mkdir()
    frontend_bootstrap.write_icp_project(str(tmp_path / "p"), str(tmp_path / "dist"), "local", "http://127.0.0.1:8000", {})
    for path in (tmp_path / "p" / "icp.yaml", Path(__file__).parents[2] / "icp.yaml"):
        recipes = [c["recipe"] for c in yaml.safe_load(path.read_text())["canisters"]]
        pins = [r.get("sha256", "") for r in recipes if "asset-canister" in r["type"]]
        assert pins and all(len(p) == 64 for p in pins), path

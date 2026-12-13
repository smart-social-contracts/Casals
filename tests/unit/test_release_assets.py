"""release.yml puts the tag in the names of Casals' own files, and `casals init` asks each release for the names it has."""

import gzip
import hashlib
import json
import os
import pathlib
import re
import subprocess

import pytest
import yaml

from casals_cli.init import EXAMPLES, asset_name, example_sheet

ROOT = pathlib.Path(__file__).resolve().parents[2]
TAG = "v0.7.3"


def release_steps() -> dict:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    return {s["name"]: s for s in workflow["jobs"]["release"]["steps"]}


def test_the_release_attaches_and_checksums_every_file_under_its_versioned_name(tmp_path):
    steps = release_steps()
    attached = steps["Create GitHub Release"]["with"]["files"].replace("${{ github.ref_name }}", TAG).split()
    for name in ("casals_backend.wasm.gz", "casals_backend.did", "casals_frontend.tar.gz", *attached):
        if name.startswith("casals-") and TAG in name or name == "checksums.txt":
            continue  # the steps below make these
        (tmp_path / name).write_bytes(gzip.compress(name.encode()) if name.endswith(".gz") else name.encode())
    (tmp_path / "casals_frontend.manifest.json").write_text(json.dumps({"bundle_sha256": "b" * 64}))

    for step in ("Put the release version in the asset names", "Compute release asset checksums"):
        subprocess.run(["bash", "-e", "-c", steps[step]["run"]], cwd=tmp_path, check=True,
                       env={"PATH": os.environ["PATH"], "GITHUB_REF_NAME": TAG})

    assert sorted(attached) == sorted(p.name for p in tmp_path.iterdir())
    lines = [line.split("  ", 1) for line in (tmp_path / "checksums.txt").read_text().splitlines() if line[0] != "#"]
    sums = {name: digest for digest, name in lines}
    for name in set(attached) - {"checksums.txt"}:
        assert sums[name] == hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        assert re.search(r"@\d|-v\d", name), f"{name} does not say its version"
    assert sums[f"casals-backend-{TAG}.wasm.gz (module)"] == hashlib.sha256(b"casals_backend.wasm.gz").hexdigest()
    assert sums[f"casals-frontend-{TAG}.tar.gz (bundle)"] == "b" * 64


@pytest.mark.parametrize("release, backend, frontend", [
    ("v0.7.0-rc21", "casals_backend.wasm.gz", "casals_frontend.tar.gz"),
    ("v0.7.2", "casals_backend.wasm.gz", "casals_frontend.tar.gz"),
    ("v0.7.3-rc1", "casals-backend-v0.7.3-rc1.wasm.gz", "casals-frontend-v0.7.3-rc1.tar.gz"),
    ("v0.10.0", "casals-backend-v0.10.0.wasm.gz", "casals-frontend-v0.10.0.tar.gz"),
])
def test_an_example_asks_each_release_for_the_names_it_has(release, backend, frontend):
    for example in EXAMPLES:
        text = example_sheet(example, release)
        assert "{" + "asset" not in text and "{release}" not in text
        sources = {s.rsplit(":", 1)[1] for s in re.findall(r'"(release:[^"]+)"', text)}
        assert {backend, frontend} <= sources


def test_the_names_an_example_asks_for_are_the_names_the_release_attaches():
    attached = release_steps()["Create GitHub Release"]["with"]["files"].replace("${{ github.ref_name }}", TAG).split()
    for example in EXAMPLES:
        for source in re.findall(r'"release:[^"]+@' + re.escape(TAG) + r':([^"]+)"', example_sheet(example, TAG)):
            assert source in attached
    assert asset_name("casals_backend.did", TAG) in attached

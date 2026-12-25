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
    return {s["name"]: s for job in workflow["jobs"].values() for s in job["steps"] if "name" in s}


def test_the_job_that_may_write_builds_nothing_and_publishes_what_the_build_made():
    """The build runs with a read-only token; the job that drafts the release only takes its files."""
    for name in ("release.yml", "release-verify.yml"):
        workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
        for job_name, job in workflow["jobs"].items():
            if "write" in (job.get("permissions") or {}).get("contents", "") and "steps" in job:
                assert not any("run" in s for s in job["steps"]), f"{name} {job_name} runs commands with a write token"
                assert all(re.search(r"@[0-9a-f]{40}$", s["uses"]) for s in job["steps"]), job_name
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    assert jobs["build"]["permissions"] == {"contents": "read"} == jobs["orchestration"]["permissions"]
    # it also waits for the orchestration check, and for the wheel installed and run after the files were listed
    assert set(jobs["release"]["needs"]) == {"build", "orchestration", "package-check"}
    assert jobs["package-check"]["needs"] == "build" and jobs["package-check"]["permissions"] == {"contents": "read"}
    build_runs = "".join(s.get("run") or "" for s in jobs["build"]["steps"])
    assert "pip install package/" not in build_runs and "-wheel/bin/pip\" install" not in build_runs
    check_runs = "".join(s.get("run") or "" for s in jobs["package-check"]["steps"])
    assert "pip\" install release-files/ic_casals-*.whl" in check_runs and "casals\" -V" in check_runs
    made = jobs["build"]["steps"][-1]["with"]["path"].split()
    assert sorted(made) == sorted(release_steps()["Create GitHub Release"]["with"]["files"].split())


def test_the_release_attaches_and_checksums_every_file_under_its_versioned_name(tmp_path):
    steps = release_steps()
    from casals_cli import __version__
    # The wheel and sdist are attached by pattern; the build names them by the package's version.
    package = {"ic_casals-*.whl": f"ic_casals-{__version__}-py3-none-any.whl", "ic_casals-*.tar.gz": f"ic_casals-{__version__}.tar.gz"}
    attached = [package.get(n, n) for n in
                steps["Create GitHub Release"]["with"]["files"].replace("${{ github.ref_name }}", TAG).split()]
    assert set(package.values()) <= set(attached)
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
        assert re.search(r"@\d|-v\d|^ic_casals-\d", name), f"{name} does not say its version"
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


def test_every_action_and_tool_in_the_workflows_names_its_version():
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        text = path.read_text()
        for uses in re.findall(r"uses:\s*(\S+)", text):
            assert uses.startswith("./") or re.search(r"@[0-9a-f]{40}$", uses), f"{path.name}: {uses}"
        commands = [line.split("#")[0] for line in text.splitlines()
                    if not line.strip().startswith(("#", "name:", "- name:"))]
        for line in commands:
            for tool, rest in re.findall(r"(pip install|npm (?:i|install) -g) ([^&;|]+)", line):
                for arg in rest.replace("\\", " ").split():
                    if tool.startswith("npm"):
                        assert "@" in arg.lstrip("@"), f"{path.name}: npm {arg} names no version"
                    elif arg[0] not in "-$\"'/" and not arg.endswith((".txt", ".whl")):
                        assert "==" in arg, f"{path.name}: pip install {arg} names no version"
    for req in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / req).read_text().split("\n"):
            assert not line or line.startswith("-r ") or "==" in line, f"{req}: {line}"


def test_the_release_files_are_taken_by_the_id_of_the_artifact_the_build_uploaded():
    """By name, any job of the run could have replaced them: an artifact uploaded again has another id, the previous
    one no longer exists (upload-artifact), and a download of an id that no longer exists fails (download-artifact)."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    upload = [s for s in jobs["build"]["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(upload) == 1 and upload[0]["id"] == "release-files" and upload[0]["with"].get("overwrite") in (None, False)
    assert jobs["build"]["outputs"] == {"release-files-id": "${{ steps.release-files.outputs.artifact-id }}"}
    for job in ("package-check", "release"):
        downloads = [s for s in jobs[job]["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")]
        assert len(downloads) == 1, job
        got = downloads[0]["with"]
        assert got["artifact-ids"] == "${{ needs.build.outputs.release-files-id }}" and "name" not in got, job
        assert "build" in ([jobs[job]["needs"]] if isinstance(jobs[job]["needs"], str) else jobs[job]["needs"]), job

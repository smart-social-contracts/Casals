"""release-verify.yml's pypi job uploads the wheel and sdist the signed checksums.txt lists, and nothing else: it checks
the signature again (one good one, by the release key), then each file's sha256, with nothing else in dist/. The step
runs here as the job runs it, against a release served by a stand-in for `gh` and signed by keys made for this test."""

import glob
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
JOB = yaml.safe_load((ROOT / ".github/workflows/release-verify.yml").read_text())["jobs"]["pypi"]
STEP = next(s for s in JOB["steps"] if s.get("name") == "Download the signed wheel and sdist, and check them")
TAG, VERSION = "v0.8.3-rc7", "0.8.3rc7"
WHEEL, SDIST = f"ic_casals-{VERSION}-py3-none-any.whl", f"ic_casals-{VERSION}.tar.gz"
EXTRA = f"ic_casals-{VERSION}-cp311-cp311-manylinux_2_17_x86_64.whl"  # attached after signing, listed nowhere

GH = """#!{python}
import fnmatch, os, shutil, sys
args = sys.argv[1:]
assert args[:2] == ["release", "download"], args
out = args[args.index("-D") + 1]
patterns = [args[i + 1] for i, a in enumerate(args) if a == "--pattern"]
os.makedirs(out, exist_ok=True)
for name in sorted(os.listdir(os.environ["RELEASE_DIR"])):
    if any(fnmatch.fnmatchcase(name, p) for p in patterns):
        shutil.copy(os.path.join(os.environ["RELEASE_DIR"], name), os.path.join(out, name))
"""


def gpg(home, *args):
    return subprocess.run(["gpg", "--batch", "--homedir", str(home), *args], check=True, capture_output=True, text=True)


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    """Two signing keys made for this test only, in its own temporary folders, and removed with them."""
    made = {}
    for who in ("release", "other"):
        home = tmp_path_factory.mktemp(f"gpg-{who}")
        home.chmod(0o700)
        gpg(home, "--passphrase", "", "--quick-gen-key", f"{who} <{who}@example.invalid>", "ed25519", "sign", "never")
        fpr = next(line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys").stdout.splitlines()
                   if line.startswith("fpr:"))
        made[who] = (home, fpr)
    yield made
    for home, _ in made.values():
        subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], capture_output=True)


def release(tmp_path, keys, signer="release", lines=None, after=None):
    """The release's assets, checksums.txt signed by ``signer``; ``after`` changes them once it is signed."""
    assets = tmp_path / "release"
    assets.mkdir()
    for name in (WHEEL, SDIST, EXTRA, f"casals-backend-{TAG}.wasm.gz"):
        (assets / name).write_bytes(f"the bytes of {name}".encode())
    sha = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in assets.iterdir()}
    listed = lines if lines is not None else [f"{sha[WHEEL]}  {WHEEL}", f"{sha[SDIST]}  {SDIST}",
                                               f"{sha[f'casals-backend-{TAG}.wasm.gz']}  casals-backend-{TAG}.wasm.gz",
                                               f"{'ab' * 32}  casals-backend-{TAG}.wasm.gz (module)"]
    (assets / "checksums.txt").write_text("# SHA-256 checksums for release assets\n" + "\n".join(listed) + "\n")
    gpg(keys[signer][0], "--yes", "--pinentry-mode", "loopback", "--passphrase", "", "--armor", "--detach-sign",
        "-o", str(assets / "checksums.txt.asc"), str(assets / "checksums.txt"))
    if after:
        after(assets)
    return assets


def upload(tmp_path, keys, assets):
    """Run the step as the job does; (exit code, output, the files it left in dist/)."""
    work, bin_dir = tmp_path / "work", tmp_path / "bin"
    (work / "org").mkdir(parents=True)
    (work / "tmp").mkdir()
    bin_dir.mkdir()
    (work / "org" / "pgp-key.asc").write_text(gpg(keys["release"][0], "--armor", "--export").stdout)
    (bin_dir / "gh").write_text(GH.format(python=sys.executable))
    (bin_dir / "gh").chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "RELEASE_DIR": str(assets), "TAG": TAG,
           "FPR": keys["release"][1], "GITHUB_REPOSITORY": "smart-social-contracts/Casals", "GH_TOKEN": "",
           "TMPDIR": str(work / "tmp"), "HOME": str(work)}
    try:
        done = subprocess.run(["bash", "-c", STEP["run"]], cwd=work, env=env, capture_output=True, text=True,
                              timeout=60)
    finally:
        for home in glob.glob(str(work / "tmp" / "tmp.*")):
            subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], capture_output=True)
    dist = work / "dist"
    return done.returncode, done.stdout + done.stderr, sorted(p.name for p in dist.iterdir()) if dist.is_dir() else []


def test_the_signed_wheel_and_sdist_are_uploaded_and_nothing_else(tmp_path, keys):
    assets = release(tmp_path, keys)
    code, out, dist = upload(tmp_path, keys, assets)
    assert code == 0, out
    assert dist == sorted([WHEEL, SDIST])
    for name in dist:
        assert (tmp_path / "work" / "dist" / name).read_bytes() == (assets / name).read_bytes()


def test_a_wheel_swapped_after_the_signature_is_not_uploaded(tmp_path, keys):
    assets = release(tmp_path, keys, after=lambda a: (a / WHEEL).write_bytes(b"other code"))
    code, out, _ = upload(tmp_path, keys, assets)
    assert code != 0 and "FAILED" in out, out


def test_a_checksums_file_signed_by_another_key_or_changed_after_it_uploads_nothing(tmp_path, keys):
    code, out, dist = upload(tmp_path / "a", keys, release(tmp_path / "a", keys, signer="other"))
    assert code != 0 and dist == [], out
    changed = release(tmp_path / "b", keys, after=lambda a: open(a / "checksums.txt", "a").write(f"{'00' * 32}  x\n"))
    code, out, dist = upload(tmp_path / "b", keys, changed)
    assert code != 0 and dist == [], out


def test_a_checksums_file_that_lists_no_wheel_of_this_version_uploads_nothing(tmp_path, keys):
    sdist = hashlib.sha256(f"the bytes of {SDIST}".encode()).hexdigest()
    code, out, dist = upload(tmp_path, keys, release(tmp_path, keys, lines=[f"{sdist}  {SDIST}"]))
    assert code != 0 and "lists no ic_casals-0.8.3rc7-py3-none-any.whl" in out and dist == [], out


@pytest.fixture(autouse=True)
def _tmp_parents(tmp_path):
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
    yield
    shutil.rmtree(tmp_path, ignore_errors=True)

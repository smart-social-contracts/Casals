"""scripts/build_orchestration.py: the Baton and the committee are named by the versions their sources name, built on
pinned tools only, and an artifact already committed is never overwritten with other code."""

import gzip
import importlib.util
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("build_orchestration", ROOT / "scripts" / "build_orchestration.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

EMPTY = b"\0asm\x01\0\0\0"


def test_the_names_are_the_versions_the_sources_name():
    assert build.baton_version() == re.search(r'BATON_VERSION = "(.+)"', (
        ROOT / "packages/orchestration/baton/src/config.py").read_text()).group(1)
    assert build.multisig_version() == re.search(r'CODE_VERSION : Text = "(.+)"', (
        ROOT / "packages/orchestration/multisig/src/main.mo").read_text()).group(1)


def test_the_committees_tools_are_those_its_mops_toml_names():
    toml = (ROOT / "packages/orchestration/multisig/mops.toml").read_text()
    assert f'moc = "{build.MOC_VERSION}"' in toml and f'core = "{build.CORE_VERSION}"' in toml


def test_the_baton_is_on_basilisk_0_15_2_and_the_0_6_build_on_its_own_0_15_1():
    assert build.template_pins().pin("baton") == (
        "0.15.2", "9746f8c8e86919d42fe1e24246ab465cc8a0fea6823e9d8068632385b967480e")
    migration = (ROOT / ".github/workflows/migration-0-6.yml").read_text()
    assert "031d7a16cbbc290cd0958769ef5e6651d31511ebd4b6042dff24e8f95479a275  /tmp/cpython-template-0.15.1.wasm" in migration


def test_candid_metadata_is_written_once_and_last():
    custom = lambda name, body: b"\0" + build.leb(len(build.leb(len(name)) + name + body)) + build.leb(len(name)) + name + body  # noqa: E731
    wasm = EMPTY + custom(b"icp:public candid:service", b"old") + b"\x01\x01\x00" + custom(b"other", b"x")
    out = build.with_candid(wasm, "service : {}")
    assert out.count(b"candid:service") == 1 and out.endswith(b"icp:public candid:service" + b"service : {}")
    assert custom(b"other", b"x") in out and b"\x01\x01\x00" in out
    with pytest.raises(SystemExit, match="not a wasm"):
        build.with_candid(b"text", "")


@pytest.fixture
def fake(monkeypatch, tmp_path):
    made = {"code": EMPTY + b"\0\x02\x01a"}
    monkeypatch.setitem(build.BUILDS, "baton", ("orchestration-baton", lambda: "9.9.9", lambda work: made["code"]))
    monkeypatch.setattr(build, "OUT_DIR", tmp_path)
    return made, tmp_path


def test_an_artifact_is_written_once_and_never_over_other_code(fake, capsys):
    made, out = fake
    assert build.main(["--only", "baton"]) == 0
    path = out / "orchestration-baton@9.9.9.wasm.gz"
    assert gzip.decompress(path.read_bytes()) == made["code"]
    first = path.read_bytes()
    assert build.main(["--only", "baton"]) == 0 and path.read_bytes() == first  # the same code: nothing changes
    made["code"] = EMPTY + b"\0\x02\x01b"
    assert build.main(["--only", "baton"]) == 1 and path.read_bytes() == first
    assert "holds other code" in capsys.readouterr().err


def test_check_compares_the_committed_artifact_with_what_the_source_builds(fake, capsys):
    made, out = fake
    assert build.main(["--check", "--only", "baton"]) == 1
    assert "has no orchestration-baton@9.9.9.wasm.gz" in capsys.readouterr().err
    (out / "orchestration-baton@9.9.9.wasm.gz").write_bytes(gzip.compress(EMPTY))
    assert build.main(["--check", "--only", "baton"]) == 1
    assert "not what this source builds" in capsys.readouterr().err
    (out / "orchestration-baton@9.9.9.wasm.gz").write_bytes(gzip.compress(made["code"]))
    assert build.main(["--check", "--only", "baton"]) == 0


def test_the_baton_is_built_on_its_pinned_basilisk_only(monkeypatch, tmp_path):
    monkeypatch.setattr(build.importlib.metadata, "version", lambda name: "0.14.2")
    with pytest.raises(SystemExit, match="built on ic-basilisk 0.15.2.*has ic-basilisk 0.14.2"):
        build.build_baton(tmp_path)


def test_the_committee_is_built_with_its_pinned_moc_only(monkeypatch, tmp_path):
    other = tmp_path / "moc"
    other.write_bytes(b"another compiler")
    monkeypatch.setenv("MOC", str(other))
    with pytest.raises(SystemExit, match="moc 1.9.0 .* is another binary"):
        build.moc_and_core()


def test_a_release_ships_the_baton_and_committee_of_its_source_checked_against_it():
    import yaml

    text = (ROOT / ".github/workflows/release.yml").read_text()
    names = [f"orchestration-baton@{build.baton_version()}.wasm.gz",
             f"orchestration-multisig@{build.multisig_version()}.wasm.gz"]
    for name in names:
        assert f"cp seed/templates/{name} ./{name}" in text, name  # staged
        assert text.count(name) >= 5, name  # and in the checksums, the module list, the upload and the release
    doc = yaml.safe_load(text)
    assert {"build", "orchestration"} <= set(doc["jobs"]["release"]["needs"])
    runs = "".join(s.get("run") or "" for s in doc["jobs"]["orchestration"]["steps"])
    assert "scripts/build_orchestration.py --check" in runs
    taken = re.findall(r'BATON_BASILISK="\$\(python3 -c "([^"]+)"\)"', runs)
    assert len(taken) == 1 and '"ic-basilisk==$BATON_BASILISK"' in runs
    assert not re.findall(r"ic-basilisk==\d", runs)  # named in scripts/basilisk_template.py only
    printed = subprocess.run([sys.executable, "-c", taken[0]], cwd=ROOT, capture_output=True, text=True, check=True)
    assert printed.stdout.strip() == build.template_pins().pin("baton")[0]
    assert "ic-mops@" in runs and "mops toolchain bin moc" in runs
    build_runs = "".join(s.get("run") or "" for s in doc["jobs"]["build"]["steps"])
    assert "scripts/build_orchestration.py --version baton" in build_runs


def test_the_motoko_hello_world_is_built_here_only_named_by_its_source():
    assert build.hello_motoko_version() == re.search(r'let version = "(.+)";', (
        ROOT / "templates/hello-world-motoko/src/main.mo").read_text()).group(1)
    assert 'core = "2.5.0"' in (ROOT / "templates/hello-world-motoko/mops.toml").read_text()
    assert 'moc = "1.9.0"' in (ROOT / "templates/hello-world-motoko/mops.toml").read_text()
    assert "hello-world-motoko@" not in (ROOT / "scripts/build_templates.sh").read_text().replace(
        "hello-world-motoko.wasm.gz", "")  # no second, unpinned builder of the same names

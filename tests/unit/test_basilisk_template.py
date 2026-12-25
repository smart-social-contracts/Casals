"""The conductor is built on the CPython template pinned by sha256 in scripts/basilisk_template.py, in a release and
in CI alike."""

import hashlib
import importlib.util
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("basilisk_template", ROOT / "scripts" / "basilisk_template.py")
template = importlib.util.module_from_spec(spec)
spec.loader.exec_module(template)


def steps(workflow, job):
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text())
    return doc["jobs"][job]["steps"]


@pytest.mark.parametrize("workflow, job", [("release.yml", "build"), ("ci.yml", "backend-did")])
def test_every_conductor_build_is_handed_the_pinned_template(workflow, job):
    runs = [s.get("run") or "" for s in steps(workflow, job)]
    pinned = next(i for i, r in enumerate(runs) if "scripts/basilisk_template.py" in r)
    built = next(i for i, r in enumerate(runs) if "python -m basilisk casals_backend" in r)
    assert pinned < built and 'BASILISK_TEMPLATE_WASM=$(python3 scripts/basilisk_template.py)' in runs[pinned]
    assert '[ -f "$BASILISK_TEMPLATE_WASM" ] ||' in runs[built], "basilisk falls back to its own download silently"
    assert "export PYTHONHASHSEED=0" in runs[built], "the same commit must give the same wasm"
    assert re.findall(r"ic-basilisk==([\d.]+)", "".join(runs)) == [template.BASILISK_VERSION]


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(template, "TEMPLATE_SHA256", hashlib.sha256(b"the template").hexdigest())
    return tmp_path


def test_a_download_reaches_the_cache_only_when_it_matches(cache):
    fetched = []

    def fetch(url, path, data=b"the template"):
        fetched.append(url)
        pathlib.Path(path).write_bytes(data)

    with pytest.raises(SystemExit, match="not the pinned"):
        template.ensure(lambda url, path: fetch(url, path, b"another template"))
    assert not template.cache_path().exists() and not list(template.cache_path().parent.iterdir())
    path = template.ensure(fetch)
    assert path == template.cache_path() and path.read_bytes() == b"the template"
    assert template.ensure(lambda *a: pytest.fail("a checked copy is not fetched again")) == path
    assert fetched == [template.TEMPLATE_URL] * 2 and f"/v{template.BASILISK_VERSION}/" in template.TEMPLATE_URL


def test_a_cached_copy_that_changed_is_refused(cache):
    template.cache_path().parent.mkdir(parents=True)
    template.cache_path().write_bytes(b"changed in the cache")
    with pytest.raises(SystemExit, match="refusing to build on it"):
        template.ensure(lambda *a: pytest.fail("no fetch over a cached copy"))


def test_a_developer_build_takes_the_pinned_template_too():
    recipe = (ROOT / "Makefile").read_text().split("build-backend:\n", 1)[1].split("\n\n", 1)[0]
    pinned, built = recipe.index("python3 scripts/basilisk_template.py"), recipe.index("python3 -m basilisk")
    assert pinned < built and 'BASILISK_TEMPLATE_WASM="$$template"' in recipe and '[ -f "$$template" ] ||' in recipe
    assert "PYTHONHASHSEED=0" in recipe
    migration = (ROOT / ".github" / "workflows" / "migration-0-6.yml").read_text()
    assert "sha256sum -c -" in migration and "BASILISK_TEMPLATE_WASM=/tmp/cpython-template-0.15.1.wasm" in migration

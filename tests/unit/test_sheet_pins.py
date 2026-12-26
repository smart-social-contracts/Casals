"""The registry rows of this repository's sheets name the module sha256 of the file their local source names, and the
rows of what scripts/build_orchestration.py builds carry one in the sheets an operator starts from (casals.json,
seed/sheets/demo.json): `casals pins` and the CLI's upload check a row against what it names."""

import gzip
import hashlib
import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SHEETS = [ROOT / "casals.json", *sorted((ROOT / "seed" / "sheets").glob("*.json")),
          *sorted((ROOT / "tests" / "e2e" / "orchestras").glob("*/casals.json"))]
spec = importlib.util.spec_from_file_location("build_orchestration", ROOT / "scripts" / "build_orchestration.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def module_sha256(path):
    data = path.read_bytes()
    return hashlib.sha256(gzip.decompress(data) if path.suffix == ".gz" else data).hexdigest()


def rows(sheet):
    return [w for w in (json.loads(sheet.read_text()).get("registry") or {}).get("wasms") or [] if isinstance(w, dict)]


def test_every_local_row_with_a_sha256_names_its_files_module():
    checked = 0
    for sheet in SHEETS:
        for w in rows(sheet):
            source = w.get("source") or ""
            if w.get("sha256") and source.startswith("local:"):
                path = ROOT / source[len("local:"):]
                assert path.is_file(), f"{sheet.name}: {source}"
                assert w["sha256"] == module_sha256(path), f"{sheet.relative_to(ROOT)}: {w['family']}@{w['version']}"
                checked += 1
    assert checked >= 6


def test_the_artifacts_built_here_are_pinned_in_the_sheets_an_operator_starts_from():
    built = {(family, version()) for family, version, _ in build.BUILDS.values()}
    for sheet in (ROOT / "casals.json", ROOT / "seed" / "sheets" / "demo.json"):
        named = {(w.get("family"), w.get("version")): w for w in rows(sheet)}
        for key in built:
            assert key in named and named[key].get("sha256"), f"{sheet.name}: {key} has no sha256"


def test_the_examples_pin_the_templates_they_fetch():
    """`casals init` writes these: each hello-world row fetches a file of seed/templates at the release's tag and pins
    the module sha256 of that file here."""
    checked = 0
    for example in sorted((ROOT / "casals_cli" / "examples").glob("*.json")):
        for w in rows(example):
            source = w.get("source") or ""
            if "/seed/templates/" in source:
                path = ROOT / "seed" / "templates" / source.rsplit("/", 1)[1]
                assert w.get("sha256") == module_sha256(path), f"{example.name}: {w['family']}@{w['version']}"
                checked += 1
    assert checked == 3

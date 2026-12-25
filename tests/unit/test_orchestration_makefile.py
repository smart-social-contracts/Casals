"""Every test file of the Baton and the committee is run by `make -C packages/orchestration` (which CI runs): the
targets name them by pattern, and a file that matches no pattern is named here with the reason it is run elsewhere."""

import fnmatch
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
ORCH = ROOT / "packages" / "orchestration"
# A file that matches neither pattern, and why: run on its own, not by these targets.
ELSEWHERE = {"multisig/tests/test_pocketic.py": "needs moc and a PocketIC server; skips without them"}


def recipe(target):
    text = (ORCH / "Makefile").read_text()
    return text.split(f"\n{target}:\n", 1)[1].split("\n\n", 1)[0]


def test_the_targets_run_their_tests_by_pattern():
    for target, pattern in (("test-unit", "tests/test_*unit.py"), ("test-integration", "tests/test_*integration.py")):
        lines = [line for line in recipe(target).splitlines() if "$(PYTEST)" in line]
        assert len(lines) == 2 and all(pattern in line for line in lines), target
        assert ("$(BATON_DIR)" in lines[0]) and ("$(MULTISIG_DIR)" in lines[1]), target


def test_every_test_file_matches_a_target_or_says_why_not():
    for package in ("baton", "multisig"):
        for path in sorted((ORCH / package / "tests").glob("test_*.py")):
            name = f"{package}/tests/{path.name}"
            matched = fnmatch.fnmatch(path.name, "test_*unit.py") or fnmatch.fnmatch(path.name, "test_*integration.py")
            assert matched or name in ELSEWHERE, f"{name} is run by no target of packages/orchestration/Makefile"

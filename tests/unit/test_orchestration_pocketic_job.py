"""The PocketIC job of orchestration-integration.yml runs the suites that need moc and PocketIC on tools fixed by
version and sha256, with no key and read-only access, and fails when one of them skips instead of running."""

import importlib.util
import pathlib
import re
import subprocess
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


none_skipped = load("none_skipped")
template = load("basilisk_template")

JOB = yaml.safe_load((ROOT / ".github/workflows/orchestration-integration.yml").read_text())["jobs"]["pocketic"]
RUNS = "\n".join(step.get("run", "") for step in JOB["steps"])


def test_the_job_reads_the_repository_and_holds_no_key():
    assert JOB["permissions"] == {"contents": "read"}
    assert JOB["env"] == {"ICP_CLI_GITHUB_TOKEN": ""}
    assert "secrets." not in str(JOB) and "github.token" not in str(JOB)


def test_every_tool_is_fixed_by_version_and_checked_by_sha256():
    assert "npm install -g ic-mops@3.4.2" in RUNS
    assert "m.moc_and_core()" in RUNS  # moc 1.9.0 and core 2.5.0 against scripts/build_orchestration.py's pins
    assert "pip install -q pocket-ic==3.1.2 ic-py==1.0.1 pytest==8.4.0" in RUNS
    assert "/download/11.0.0/pocket-ic-x86_64-linux.gz" in RUNS
    assert "c5ba1ae43fe59281bc68cde0d45442452ecb1d04aefdf3f320c94d6f08612db3" in RUNS and "sha256sum -c" in RUNS


def test_the_baton_is_built_on_the_ic_basilisk_its_template_is_pinned_with():
    taken = re.findall(r'BATON_BASILISK="\$\(python3 -c "([^"]+)"\)"', RUNS)
    assert len(taken) == 1 and '"ic-basilisk==$BATON_BASILISK"' in RUNS
    assert not re.findall(r"ic-basilisk==\d", RUNS)  # named in scripts/basilisk_template.py only
    printed = subprocess.run([sys.executable, "-c", taken[0]], cwd=ROOT, capture_output=True, text=True, check=True)
    assert printed.stdout.strip() == template.pin("baton")[0]


def test_the_suites_run_and_none_may_skip():
    for suite in ("packages/orchestration/multisig/tests/test_pocketic.py", "tests/test_config_json.py",
                  "templates/tests/test_hello_world_votes.py"):
        assert suite in RUNS
    assert re.search(r'none_skipped\.py "\$RUNNER_TEMP/committee\.xml" "\$RUNNER_TEMP/hello-world-motoko\.xml" \\\s+'
                     r'"\$RUNNER_TEMP/hello-world-votes\.xml"', RUNS)
    assert "tests/migration/baton_2_2.py" in RUNS and "tests/migration/baton_release.py" in RUNS


def report(tmp_path, *cases):
    body = "".join(f'<testcase name="{name}">{"<skipped/>" if skipped else ""}</testcase>' for name, skipped in cases)
    path = tmp_path / f"r{len(list(tmp_path.iterdir()))}.xml"
    path.write_text(f'<testsuites><testsuite tests="{len(cases)}" skipped="{sum(s for _, s in cases)}">{body}'
                    "</testsuite></testsuites>")
    return str(path)


def test_a_report_that_ran_everything_passes(tmp_path):
    assert none_skipped.main([report(tmp_path, ("a", False), ("b", False))]) == 0


def test_a_skip_fails_and_is_named(tmp_path, capsys):
    ran = report(tmp_path, ("a", False))
    assert none_skipped.main([ran, report(tmp_path, ("a", False), ("needs_moc", True))]) == 1
    assert "needs_moc" in capsys.readouterr().err


def test_a_report_with_no_test_or_no_report_fails(tmp_path):
    assert none_skipped.main([report(tmp_path)]) == 1
    assert none_skipped.main([]) == 1

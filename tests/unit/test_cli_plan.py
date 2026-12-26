"""`up` prints its plan (the conductor's canisters, every canister with its code, controllers and config calls, every
grant) and builds it only once told yes: on a terminal, or with --yes. `--dry-run` prints it before any conductor
exists, and creates nothing."""

import pytest

import cli_kit
from casals_cli import up


def created(ic):
    return [c for c in ic.calls if c[0] in ("create_detached", "install_wasm", "icp_project", "settings_update")]


def first_up(tmp_path, monkeypatch):
    root = cli_kit.operator(tmp_path, monkeypatch)
    doc = cli_kit.sheet()
    doc["sections"][0]["commanders"] = [{"principal": "$principal:operator", "permissions": "canister.deploy"}]
    path = cli_kit.write(root, doc)
    ic, _ = cli_kit.chain(root)
    return root, doc, path, ic


def test_the_plan_is_printed_and_nothing_is_built_without_a_yes(tmp_path, monkeypatch, capsys):
    root, doc, path, ic = first_up(tmp_path, monkeypatch)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(RuntimeError, match="pass --yes once you have read the plan"):
        up.run_up(ic, path, "local", project_root=root, sheet=doc)
    assert created(ic) == []
    out = capsys.readouterr()
    text = out.out + out.err
    assert "conductor casals-backend: new" in text
    assert "canister App/Hello/hello-backend: hello@1.0.0; controllers" in text
    assert f"grant section:App: {ic.deployer} canister.deploy" in text


def test_a_no_builds_nothing_and_a_yes_builds(tmp_path, monkeypatch):
    root, doc, path, ic = first_up(tmp_path, monkeypatch)
    asked = []
    with pytest.raises(RuntimeError, match="the plan was not confirmed"):
        up.run_up(ic, path, "local", project_root=root, sheet=doc, ask=lambda q: asked.append(q) or False)
    assert asked == ["Build this plan? [y/N] "] and created(ic) == []
    res = up.run_up(ic, path, "local", project_root=root, sheet=doc, ask=lambda q: True)
    assert res["ok"] and created(ic)


def test_yes_builds_without_asking(tmp_path, monkeypatch):
    root, doc, path, ic = first_up(tmp_path, monkeypatch)
    res = up.run_up(ic, path, "local", project_root=root, sheet=doc, yes=True,
                    ask=lambda q: pytest.fail("asked although --yes"))
    assert res["ok"] and created(ic)


def test_a_dry_run_plans_before_any_conductor_exists(tmp_path, monkeypatch):
    root, doc, path, ic = first_up(tmp_path, monkeypatch)
    res = up.run_up(ic, path, "local", project_root=root, sheet=doc, dry_run=True,
                    ask=lambda q: pytest.fail("a dry run asked"))
    assert res["conductor"] == "not created yet" and res["backend_id"] == ""
    assert any(line.startswith("canister App/Hello/hello-backend") for line in res["plan"])
    assert created(ic) == [] and not [c for c in ic.calls if c[0] == "call_update"]

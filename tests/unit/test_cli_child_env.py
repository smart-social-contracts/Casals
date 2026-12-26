"""A child process the CLI starts that is not icp (make, npm, gpg) never sees the hardware key's PIN, the file that
holds it, or an access token; icp is run with the whole environment, PIN included."""

import subprocess

import pytest

from casals_cli import frontend_bootstrap, pins, registry, ship, util

SECRETS = {"DFX_HSM_PIN": "123456", "ICP_IDENTITY_PASSWORD_FILE": "/tmp/pin-file", "GH_TOKEN": "gh",
           "GITHUB_TOKEN": "ghs", "NPM_TOKEN": "npm", "ICP_CLI_GITHUB_TOKEN": "icp", "TWINE_PASSWORD": "pypi",
           "AWS_SECRET_ACCESS_KEY": "aws", "SOME_API_KEY": "k", "CI_JOB_TOKEN": "ci"}


@pytest.fixture
def secrets(monkeypatch):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("KEEP_ME", "plain")


@pytest.fixture
def children(monkeypatch):
    seen = []

    def run(cmd, *a, **kw):
        seen.append((cmd, kw.get("env")))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def clean(env):
    assert env is not None, "the child would inherit the whole environment"
    assert not set(SECRETS) & set(env), sorted(set(SECRETS) & set(env))
    assert env["KEEP_ME"] == "plain" and "PATH" in env


def test_child_env_keeps_the_rest_and_drops_secrets(secrets):
    env = util.child_env({"GNUPGHOME": "/x"})
    clean(env)
    assert env["GNUPGHOME"] == "/x"


def test_make_for_a_build_row_gets_no_secret(secrets, children, tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "own_checkout", lambda p: True)
    with pytest.raises(FileNotFoundError):  # the fake make builds nothing
        registry._build_canister_artifact("casals_backend", str(tmp_path))
    assert [c for c, _ in children] == [["make", "build-backend"]]
    clean(children[0][1])


def test_npm_for_the_ui_gets_no_secret(secrets, children, tmp_path, monkeypatch):
    monkeypatch.setattr(frontend_bootstrap, "own_checkout", lambda p: True)
    with pytest.raises(FileNotFoundError):  # the fake npm writes no dist
        frontend_bootstrap.ensure_asset_build("frontend", str(tmp_path))
    assert children and all(c[0] == "npm" for c, _ in children)
    for _, env in children:
        clean(env)


def test_ship_builds_get_no_secret(secrets, children, tmp_path):
    ship._run(["make", "build-backend"], str(tmp_path))
    clean(children[0][1])


def test_gpg_gets_no_secret(secrets, children):
    assert pins.gpg_signer(b"data", b"sig", b"key") == ""
    assert {c[0] for c, _ in children} == {"gpg", "gpgconf"}
    for _, env in children:
        clean(env)
        assert env["GNUPGHOME"]


def test_icp_is_run_with_the_whole_environment(secrets, children):
    util.run_icp_cmd(["icp", "--version"], capture_output=True, text=True)
    env = children[0][1]
    assert env is None  # inherits this process's environment, PIN included: icp needs it to sign

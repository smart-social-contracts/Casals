"""get_canister_config_json of the Motoko hello-world, on a local PocketIC: valid JSON with exactly the keys and
values stored, whatever they hold, so a sheet's converged_when check reads what was set.

Built with moc from src/ in a temporary folder (under /dev/shm when there is one). Skipped when moc, the Motoko
core package or a PocketIC server is missing; MOC, MOTOKO_CORE and POCKET_IC_BIN point at them.

    cd templates/hello-world-motoko && python3 -m pytest -o addopts="" tests/test_config_json.py
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MOC = os.environ.get("MOC", os.path.expanduser("~/.cache/mops/moc/1.9.0/moc"))
CORE = os.environ.get("MOTOKO_CORE", os.path.expanduser("~/.cache/mops/packages/core@2.5.0/src"))
POCKET_IC_BIN = os.environ.get("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(MOC) and os.path.isdir(CORE) and os.path.isfile(POCKET_IC_BIN)),
    reason="needs moc, the Motoko core package and a PocketIC server",
)

pytest.importorskip("ic")
pytest.importorskip("pocket_ic")
from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

# A controller that is a plain test principal: the backend takes config from a controller (or its owner), never from
# the anonymous principal.
CONTROLLER = Principal.self_authenticating(b"made-up controller")


@pytest.fixture(scope="module")
def backend():
    base = "/dev/shm" if os.path.isdir("/dev/shm") else None
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="hello-motoko-test-", dir=base))
    try:
        subprocess.run([MOC, "--package", "core", CORE, "-o", str(tmp / "hello.wasm"), str(ROOT / "src" / "main.mo")],
                       check=True, capture_output=True, timeout=110)
        os.environ["POCKET_IC_BIN"] = POCKET_IC_BIN
        from pocket_ic import PocketIC

        pic = PocketIC()
        pic.set_sender(CONTROLLER)
        cid = pic.create_canister(settings={"controllers": [[CONTROLLER.to_str()]], "compute_allocation": [],
                                            "memory_allocation": [], "freezing_threshold": []})
        pic.add_cycles(cid, 10**13)
        pic.install_code(cid, (tmp / "hello.wasm").read_bytes(), [])
        yield pic, cid
        del pic
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _set(backend, args: str) -> None:
    pic, cid = backend
    pic.set_sender(CONTROLLER)
    pic.update_call(cid, "set_canister_config_json", encode([{"type": Types.Text, "value": args}]))


def _get(backend) -> str:
    pic, cid = backend
    return decode(pic.query_call(cid, "get_canister_config_json", encode([])), [Types.Text])[0]["value"]


def test_a_flat_config_reads_back_as_it_was_set(backend):
    _set(backend, json.dumps({"baton": "aaaaa-aa"}))
    assert json.loads(_get(backend)) == {"baton": "aaaaa-aa"}


def test_quotes_and_backslashes_in_what_was_set_stay_inside_their_strings(backend):
    _set(backend, '{"baton":"x\\",\\"evil\\":\\"y"}')
    out = json.loads(_get(backend))  # valid JSON: nothing set can add a field of its own making
    assert out["baton"] != "aaaaa-aa" and "evil" not in out
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in out.items())

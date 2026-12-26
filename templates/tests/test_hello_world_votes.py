"""The committed hello-world backends (Motoko, Rust, Basilisk) on a local PocketIC: approve, reject and
set_canister_config_json answer only a controller of the canister or the owner a controller names; anyone else, the
anonymous principal included, is refused, and only a controller names the owner.

Skipped when a PocketIC server or the Python packages are missing; POCKET_IC_BIN points at the server.

    python3 -m pytest -o addopts="" templates/tests/test_hello_world_votes.py
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SEED = REPO / "seed" / "templates"
POCKET_IC_BIN = os.environ.get("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))
TEMPLATES = ["hello-world-motoko@1.3.0", "hello-world-rust@1.2.0", "hello-world-basilisk@1.5.0"]

pytestmark = pytest.mark.skipif(not os.path.isfile(POCKET_IC_BIN), reason="needs a PocketIC server")

pytest.importorskip("ic")
pytest.importorskip("pocket_ic")
from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402


def person(name: str) -> Principal:
    return Principal.self_authenticating(f"made-up {name}".encode())


CONTROLLER, OWNER, OTHER, STRANGER = (person(n) for n in ("controller", "owner", "other", "stranger"))
ANONYMOUS = Principal.anonymous()
REFUSED = "only a controller of this canister or its owner may do this"


@pytest.fixture(scope="module")
def pic():
    os.environ["POCKET_IC_BIN"] = POCKET_IC_BIN
    from pocket_ic import PocketIC

    instance = PocketIC()
    yield instance
    del instance


class Backend:
    def __init__(self, pic, template: str):
        self.pic = pic
        pic.set_sender(CONTROLLER)
        self.cid = pic.create_canister(settings={"controllers": [[CONTROLLER.to_str()]], "compute_allocation": [],
                                                 "memory_allocation": [], "freezing_threshold": []})
        pic.add_cycles(self.cid, 10**14)
        # gzipped, as the conductor installs it: the Basilisk module is larger than an ingress message
        pic.install_code(self.cid, (SEED / f"{template}.wasm.gz").read_bytes(), [])

    def text(self, method: str, arg: str | None, sender: Principal, query: bool = False):
        self.pic.set_sender(sender)
        args = [] if arg is None else [{"type": Types.Text, "value": arg}]
        raw = (self.pic.query_call if query else self.pic.update_call)(self.cid, method, encode(args))
        out = decode(raw, [Types.Text])[0]["value"]
        try:
            return json.loads(out)
        except ValueError:
            return out

    def config(self):
        return self.text("get_canister_config_json", None, STRANGER, query=True)

    def set(self, patch: dict, sender: Principal):
        return self.text("set_canister_config_json", json.dumps(patch), sender)


def refused(reply) -> bool:
    return isinstance(reply, dict) and reply.get("ok") is False and REFUSED in reply.get("error", "")


def passed_the_check(reply) -> bool:
    """The method went on to the Baton: none is configured, so it says so."""
    return isinstance(reply, dict) and reply.get("ok") is False and "no baton configured" in reply.get("error", "")


@pytest.mark.parametrize("template", TEMPLATES)
def test_only_a_controller_or_the_owner_votes_and_configures(pic, template):
    b = Backend(pic, template)
    for who in (ANONYMOUS, STRANGER):
        assert refused(b.text("approve", "a-1", who)), template
        assert refused(b.text("reject", "a-1", who)), template
        assert refused(b.set({"baton": "aaaaa-aa"}, who)), template
        assert refused(b.set({"owner": who.to_str()}, who)), template
    assert b.config() == {}
    assert passed_the_check(b.text("approve", "a-1", CONTROLLER))
    assert passed_the_check(b.text("reject", "a-1", CONTROLLER))

    assert b.set({"owner": OWNER.to_str()}, CONTROLLER) == {"success": True}
    assert passed_the_check(b.text("approve", "a-1", OWNER))
    assert passed_the_check(b.text("reject", "a-1", OWNER))
    assert refused(b.text("approve", "a-1", STRANGER))
    owner_names = b.set({"owner": OTHER.to_str()}, OWNER)
    assert owner_names.get("ok") is False and "names its owner" in owner_names.get("error", ""), owner_names
    assert b.set({"note": "set by the owner"}, OWNER) == {"success": True}
    assert b.config() == {"owner": OWNER.to_str(), "note": "set by the owner"}

    assert b.set({"owner": ""}, CONTROLLER) == {"success": True}
    assert refused(b.text("approve", "a-1", OWNER))
    assert refused(b.set({"baton": "aaaaa-aa"}, OWNER))


@pytest.mark.parametrize("template", TEMPLATES)
def test_the_owner_is_a_principal(pic, template):
    b = Backend(pic, template)
    try:
        reply = b.set({"owner": "not a principal"}, CONTROLLER)
    except Exception as e:  # the Motoko backend traps, changing nothing
        reply = {"ok": False, "error": str(e)}
    assert reply.get("ok") is False, reply
    assert b.config() == {}


@pytest.mark.parametrize("template", TEMPLATES)
def test_greet_names_the_version(pic, template):
    b = Backend(pic, template)
    assert b.text("greet", "you", STRANGER) == f"Hello, you! (v{template.split('@')[1]})"

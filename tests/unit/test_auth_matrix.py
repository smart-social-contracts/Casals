import json

import pytest

import op
from auth import ARG_MAX, HTTP_ARG_MAX, KEYS, SMALL_ARG_MAX
from fake_chain import ANONYMOUS
from grants import checksum, takes
from kit import call, grant, world
from model import Grant, _system, orchestra
from op import OPS

ARGS = {None: {}, "scope": {"scope": "stand:d1"}, "canister": {"canister": "c1"},
        "stand": {"stand": "d1"}, "section": {"section": "s1"}}
CALLERS = ["anon", "outsider", "other", "without", "with", "monitor", "ctl"]


def allowed(spec, who):
    perm = spec["perm"]
    if perm is None or who == "ctl":
        return True
    if who == "anon":
        return False
    if perm == "signed" or (spec["monitor"] and who == "monitor"):
        return True
    if perm == "reader":
        return who != "outsider"
    if perm == "reader.all":
        return who in ("without", "with", "monitor")
    return perm != "controller" and who == "with"


@pytest.mark.parametrize("name", sorted(OPS))
@pytest.mark.parametrize("who", CALLERS)
def test_auth_matrix(name, who):
    spec = OPS[name]
    world()
    rung = "orchestra" if spec["at"] is None else "section:s1"
    perm = spec["perm"] if spec["perm"] in KEYS else "stand.edit"
    grant("other", "section:s2", "*")
    grant("without", rung, *(KEYS - {perm}))
    grant("with", rung, perm)
    orchestra().monitor = {"principal": "monitor"}
    reply = call(name, ANONYMOUS if who == "anon" else who, **ARGS[spec["at"][0] if isinstance(spec["at"], tuple) else spec["at"]])
    # A canister or stand the caller reads nothing of is refused as unknown, as one that is not there.
    refused = reply.get("error", "").startswith(("unauthorized", "unknown canister '", "unknown stand '"))
    assert refused != allowed(spec, who), reply
    # A known caller's message is run for any op; from anyone else signed in, only an access code that waits for them.
    grant(checksum("open sesame"), "stand:d1")
    for code in ("open sesame", "nope"):
        assert takes(ANONYMOUS if who == "anon" else who, name, 100, lambda: json.dumps({"code": code})) == (
            who not in ("anon", "outsider") or (who, name, code) == ("outsider", "grant_claim", "open sesame"))


def test_a_message_runs_up_to_its_caller_s_size(monkeypatch):
    grant("ann", "stand:d1")
    orchestra().monitor = {"principal": "monitor"}
    grant(checksum("x"), "stand:d1")

    def right():
        return '{"code": "x"}'

    monkeypatch.setattr(Grant, "load", None)  # the check loads no grant
    for who, most in (("ctl", ARG_MAX), ("ann", ARG_MAX), ("monitor", ARG_MAX), ("bob", SMALL_ARG_MAX)):
        assert takes(who, "grant_claim", most, right) and not takes(who, "grant_claim", most + 1, right)
    assert takes(ANONYMOUS, "http_request_update", HTTP_ARG_MAX, None)
    assert not takes(ANONYMOUS, "http_request_update", HTTP_ARG_MAX + 1, None)
    _system("indexes", 0)
    assert takes("bob", "me_set", ARG_MAX, None) and not takes("bob", "me_set", ARG_MAX + 1, None)


@pytest.mark.parametrize("who, most", [("ctl", ARG_MAX), ("bob", SMALL_ARG_MAX)])
def test_an_argument_over_the_size_is_not_parsed(monkeypatch, who, most):
    parsed, loads = [], op.loads
    monkeypatch.setattr(op, "loads", lambda text: parsed.append(len(text)) or loads(text))
    frame = len(json.dumps({"code": ""}))
    assert "at most 256 characters" in call("grant_claim", who, code="x" * (most - frame))["error"]
    assert "an argument is at most" in call("grant_claim", who, code="x" * (most - frame + 1))["error"]
    assert parsed == [most]

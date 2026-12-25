"""An action id needs no randomness: a canister has none in the first messages after an install or an upgrade
(basilisk 0.15.2 refuses random bytes until its generator is seeded), and a proposal must work then too."""

from __future__ import annotations

import os
import re
import sys
import types
import uuid

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

import main  # noqa: E402
from test_rollback_unit import Map  # noqa: E402

ME = "rrkah-fqaaa-aaaaa-aaaaq-cai"


@pytest.fixture
def baton(monkeypatch):
    now = [1_700_000_000 * 10**9]
    for name in ("_actions", "_config"):
        monkeypatch.setattr(main, name, Map())
    monkeypatch.setattr(main, "ic", types.SimpleNamespace(time=lambda: now[0], id=lambda: types.SimpleNamespace(
        to_str=lambda: ME)))

    def unseeded():
        raise RuntimeError("random bytes are not available yet")

    monkeypatch.setattr(uuid, "uuid4", unseeded)  # as on a canister in its first messages
    return now


def test_an_action_id_is_made_without_randomness_and_never_twice(baton):
    first, second = main._new_action_id({}), main._new_action_id({})  # the same round: the same time
    assert first != second and all(re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", a)
                                   for a in (first, second))
    assert main._config.get("action_id_counter") == "2"
    baton[0] += 1
    assert main._new_action_id({}) not in (first, second)


def test_a_proposers_action_id_is_kept_and_one_in_use_is_refused(baton):
    assert main._new_action_id({"action_id": " mine "}) == "mine"
    main._actions.insert("mine", "{}")
    with pytest.raises(ValueError, match="already used: mine"):
        main._new_action_id({"action_id": "mine"})
    with pytest.raises(ValueError, match="longer than 128"):
        main._new_action_id({"action_id": "x" * 129})


def test_no_baton_module_asks_for_randomness():
    for name in sorted(os.listdir(SRC)):
        if name.endswith(".py"):
            text = open(os.path.join(SRC, name)).read()
            for word in ("uuid", "os.urandom", "import secrets", "import random"):
                assert word not in text, f"{name}: {word}"

"""Unit tests for standing commander policy."""

import os
import sys

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from auth import AuthError
from policy import apply_add_commander, parse_policy, policy_allows_add, validate_policy


SAMPLE_POLICY = {
    "delegates": [{
        "principal": "orch-principal",
        "may_grant_capabilities": ["propose:managed_upgrade"],
        "may_grant_to": "*",
    }],
}


class TestCommanderPolicy:
    def test_validate_policy(self):
        validate_policy(SAMPLE_POLICY)

    def test_reject_empty_delegates(self):
        with pytest.raises(AuthError, match="delegates"):
            validate_policy({"delegates": []})

    def test_delegate_may_grant(self):
        policy_allows_add("orch-principal", "target-principal", ["propose:managed_upgrade"], SAMPLE_POLICY)

    def test_delegate_cannot_grant_extra_cap(self):
        with pytest.raises(AuthError, match="does not allow granting"):
            policy_allows_add(
                "orch-principal", "target-principal",
                ["manage_commanders"], SAMPLE_POLICY,
            )

    def test_non_delegate_rejected(self):
        with pytest.raises(AuthError, match="not in commander policy"):
            policy_allows_add("random", "target", ["propose:managed_upgrade"], SAMPLE_POLICY)

    def test_restricted_grant_to(self):
        policy = {
            "delegates": [{
                "principal": "orch-principal",
                "may_grant_capabilities": ["propose:managed_upgrade"],
                "may_grant_to": ["allowed-target"],
            }],
        }
        policy_allows_add("orch-principal", "allowed-target", ["propose:managed_upgrade"], policy)
        with pytest.raises(AuthError, match="does not allow granting to this principal"):
            policy_allows_add("orch-principal", "other-target", ["propose:managed_upgrade"], policy)

    def test_parse_none(self):
        assert parse_policy(None) is None



class Store(dict):
    def contains_key(self, key):
        return key in self

    def insert(self, key, value):
        self[key] = value


class TestAddCommanderUnderPolicy:
    def test_a_new_commander_is_added_with_the_capabilities_granted_and_weight_one(self):
        store = Store()
        apply_add_commander(store, "new-one", ["propose:managed_upgrade"], "top")
        assert '"weight":1' in store["new-one"] and "propose:managed_upgrade" in store["new-one"]

    def test_an_existing_commander_is_never_overwritten(self):
        store = Store({"multisig": '{"capabilities":["submit_approval:managed_upgrade","execute"],"weight":2}'})
        before = dict(store)
        with pytest.raises(AuthError, match="commander already"):
            apply_add_commander(store, "multisig", ["propose:managed_upgrade"], "top")
        assert store == before

    def test_the_top_commander_is_never_overwritten(self):
        store = Store()
        with pytest.raises(AuthError, match="commander already"):
            apply_add_commander(store, "top", ["propose:managed_upgrade"], "top")
        assert store == {}

    @pytest.mark.parametrize("caps", [[], None, "propose:managed_upgrade"])
    def test_no_capability_is_refused(self, caps):
        store = Store()
        with pytest.raises(AuthError, match="at least one capability"):
            apply_add_commander(store, "new-one", caps, "top")
        assert store == {}

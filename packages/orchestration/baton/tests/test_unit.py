"""Unit tests for Baton models, auth, and pipeline helpers (no replica)."""

from __future__ import annotations

import json
import os
import sys

import pytest

# Allow imports from baton/src
SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from auth import (AuthError, has_capability, ingress_refusal, is_top_commander, require_capability,  # noqa: E402
                  require_top_commander)
from config import DEFAULT_ACCELERANT_DAYS, DEFAULT_ACTION_EXPIRY_DAYS, DEFAULT_BAKE_WINDOW_SECONDS
from models import (
    CAP_PROPOSE,
    CAP_SUBMIT_APPROVAL,
    STATUS_APPROVED,
    STATUS_COMPLETE,
    STATUS_EXPIRED,
    STATUS_PENDING,
    STATUS_PRE_FLIGHT,
    STATUS_REJECTED_PREFLIGHT,
    STATUS_UPGRADING,
    SUMMARY_MAX_BYTES,
    action_summary,
    decode_record,
    encode_record,
    encode_summary,
    is_non_terminal,
    is_terminal,
    new_action_record,
    new_commander,
    phase_entry,
)
from pipeline import (
    accelerant_eligible,
    action_bake_window_seconds,
    action_expired,
    check_test_trap,
    resume_status_for_execute,
    validate_payload_targets,
    validate_payload_bake_window,
)


class FakeMap:
    def __init__(self, data=None):
        self._data = dict(data or {})

    def get(self, key, default=None):
        return self._data.get(key, default)

    def __setitem__(self, key, val):
        self._data[key] = val

    def __contains__(self, key):
        return key in self._data

    def keys(self):
        return self._data.keys()


def _sample_payload(n: int) -> dict:
    targets = []
    for i in range(n):
        cid = f"aaaaa-a{i:02d}"
        targets.append({
            "canister_id": cid,
            "expected_module_hash": "ab" * 32,
            "wasm_hash": "cd" * 32,
            "registry_namespace": "tests",
            "registry_path": f"module-{i}.wasm",
            "upgrade_args_hex": "",
        })
    return {"targets": targets}


def _sample_action(n: int = 1) -> dict:
    affected = [t["canister_id"] for t in _sample_payload(n)["targets"]]
    return new_action_record(
        action_id="act-1",
        proposed_by="proposer-principal",
        proposed_at=1_000_000_000,
        affected_canisters=affected,
        payload=_sample_payload(n),
    )


class TestModels:
    def test_terminal_statuses(self):
        assert is_terminal(STATUS_COMPLETE)
        assert is_terminal(STATUS_REJECTED_PREFLIGHT)
        assert not is_terminal(STATUS_UPGRADING)
        assert is_non_terminal(STATUS_UPGRADING)

    def test_encode_roundtrip(self):
        rec = _sample_action(2)
        raw = encode_record(rec)
        back = decode_record(raw)
        assert back["action_id"] == rec["action_id"]
        assert len(back["affected_canisters"]) == 2

    def test_phase_log_entry(self):
        rec = _sample_action()
        rec["phase_log"] = [phase_entry("PRE_FLIGHT", 100, "ok", "enter")]
        assert rec["phase_log"][0]["phase"] == "PRE_FLIGHT"

    def test_summary_drops_the_payload_and_keeps_the_last_phase(self):
        rec = _sample_action(2)
        rec["status"] = STATUS_COMPLETE
        rec["release_state"] = {"plan": ["x"] * 100}
        rec["phase_log"] = [phase_entry("PRE_FLIGHT", 100, "ok"), phase_entry("FINALIZE", 200, "ok", "done")]
        out = action_summary(rec)
        assert "payload" not in out and "release_state" not in out
        assert out["phase_log"] == [phase_entry("FINALIZE", 200, "ok", "done")] and out["phase_count"] == 2
        assert {k: out[k] for k in ("action_id", "status", "proposed_at", "proposed_by", "affected_canisters")} == {
            k: rec[k] for k in ("action_id", "status", "proposed_at", "proposed_by", "affected_canisters")}
        assert len(rec["phase_log"]) == 2 and "payload" in rec
        assert action_summary(_sample_action())["phase_log"] == []

    def test_summary_drops_the_provision_payload(self):
        rec = _sample_action()
        rec["provision"] = {"assets": ["x"] * 100}
        assert "provision" not in action_summary(rec)

    def test_a_summary_too_big_for_its_slot_is_cut_to_fit_and_says_so(self):
        rec = _sample_action()
        assert "summary_cut" not in decode_record(encode_summary(rec))
        rec["problems"] = ["x" * 1000] * (SUMMARY_MAX_BYTES // 1000 + 1)
        cut = decode_record(encode_summary(rec))
        assert len(encode_summary(rec).encode()) <= SUMMARY_MAX_BYTES and cut["summary_cut"] is True
        assert (cut["action_id"], cut["status"]) == (rec["action_id"], rec["status"]) and len(cut["problems"]) == 50

    @pytest.mark.parametrize("field,value", [
        ("release_label", "r" * 240_000),
        ("problems", ["p" * 70_000]),
        ("approvals", [f"principal-{i}" for i in range(20_000)]),
    ])
    def test_a_summary_always_fits_its_slot_whatever_an_action_was_filed_with(self, field, value):
        rec = _sample_action()
        rec[field] = value
        raw = encode_summary(rec)
        assert len(raw.encode()) <= SUMMARY_MAX_BYTES
        assert decode_record(raw)["action_id"] == rec["action_id"] and decode_record(raw)["summary_cut"] is True


class TestPayloadValidation:
    @pytest.mark.parametrize("n", [1, 3])
    def test_valid_payload(self, n):
        affected = [f"aaaaa-a{i:02d}" for i in range(n)]
        payload = _sample_payload(n)
        validate_payload_targets(payload, affected)

    def test_mismatched_count(self):
        with pytest.raises(ValueError, match="one entry per"):
            validate_payload_targets(_sample_payload(2), ["aaaaa-a00"])

    def test_mismatched_ids(self):
        with pytest.raises(ValueError, match="must match"):
            validate_payload_targets(_sample_payload(1), ["bbbbb-bb"])

    def test_missing_registry_namespace(self):
        payload = _sample_payload(1)
        payload["targets"][0].pop("registry_namespace")
        with pytest.raises(ValueError, match="registry_namespace"):
            validate_payload_targets(payload, ["aaaaa-a00"])

    def test_missing_wasm_hash(self):
        payload = _sample_payload(1)
        payload["targets"][0]["wasm_hash"] = ""
        with pytest.raises(ValueError, match="wasm_hash"):
            validate_payload_targets(payload, ["aaaaa-a00"])

    def test_invalid_smoke_test(self):
        payload = _sample_payload(1)
        payload["targets"][0]["smoke_test"] = {"must_contain": "x"}
        with pytest.raises(ValueError, match="method"):
            validate_payload_targets(payload, ["aaaaa-a00"])

    @pytest.mark.parametrize("arg", ["zz", "abc", 7, ["44"], "44 49"])
    def test_an_install_argument_that_is_not_an_even_number_of_hex_digits_is_refused(self, arg):
        payload = _sample_payload(1)
        payload["targets"][0]["upgrade_args_hex"] = arg
        with pytest.raises(ValueError, match="upgrade_args_hex"):
            validate_payload_targets(payload, ["aaaaa-a00"])

    @pytest.mark.parametrize("arg", ["", None, "4449444c0000", "4449444C0000"])
    def test_an_install_argument_of_hex_digits_or_none_is_taken(self, arg):
        payload = _sample_payload(1)
        payload["targets"][0]["upgrade_args_hex"] = arg
        validate_payload_targets(payload, ["aaaaa-a00"])

    @pytest.mark.parametrize("field,value,match", [
        ("registry_path", "app/backend-2.0.0.wasm" + " " * 1200, "no spaces"),
        ("registry_path", "a/" * 300, "at most 512"),
        ("registry_namespace", " tests", "no spaces"),
    ])
    def test_a_targets_registry_names_are_bounded_text(self, field, value, match):
        payload = _sample_payload(1)
        payload["targets"][0][field] = value
        with pytest.raises(ValueError, match=match):
            validate_payload_targets(payload, ["aaaaa-a00"])

    def test_a_smoke_test_on_a_double_underscore_method_is_refused(self):
        payload = _sample_payload(1)
        payload["targets"][0]["smoke_test"] = {"method": "__shell__", "arg": "print(1)"}
        with pytest.raises(ValueError, match="may not begin with '__'"):
            validate_payload_targets(payload, ["aaaaa-a00"])

    def test_valid_smoke_test(self):
        payload = _sample_payload(1)
        payload["targets"][0]["smoke_test"] = {
            "method": "greet",
            "arg": "probe",
            "must_contain": "Hello",
        }
        validate_payload_targets(payload, ["aaaaa-a00"])

    @pytest.mark.parametrize("secs", [30 * 86400 + 1, 10 ** 20, 2 * 10 ** 10])
    def test_a_bake_window_longer_than_30_days_is_refused(self, secs):
        payload = _sample_payload(1)
        payload["bake_window_seconds"] = secs
        with pytest.raises(ValueError, match="at most"):
            validate_payload_bake_window(payload)

    def test_a_bake_window_of_30_days_is_taken(self):
        payload = _sample_payload(1)
        payload["bake_window_seconds"] = 30 * 86400
        validate_payload_bake_window(payload)

    def test_a_bake_window_an_action_stored_before_the_bound_waits_at_most_30_days(self):
        record = _sample_action(1)
        record["payload"]["bake_window_seconds"] = 10 ** 20
        assert action_bake_window_seconds(record, 0) == 30 * 86400

    @pytest.mark.parametrize("not_before,ok", [(None, True), (5 * 10 ** 18, True), (5 * 10 ** 18 + 366 * 86400 * 10 ** 9, False),
                                               (-1, False), ("soon", False)])
    def test_not_before_lies_at_most_a_year_ahead(self, not_before, ok):
        from pipeline import validate_not_before

        payload = {"not_before": not_before}
        if ok:
            validate_not_before(payload, 5 * 10 ** 18)
        else:
            with pytest.raises(ValueError, match="not_before"):
                validate_not_before(payload, 5 * 10 ** 18)

    def test_invalid_bake_window(self):
        payload = _sample_payload(1)
        payload["bake_window_seconds"] = -1
        with pytest.raises(ValueError, match="bake_window_seconds"):
            validate_payload_bake_window(payload)

    def test_action_bake_window_from_payload(self):
        record = _sample_action(1)
        record["payload"]["bake_window_seconds"] = 120
        assert action_bake_window_seconds(record, 86400) == 120

    def test_action_bake_window_falls_back_to_config(self):
        record = _sample_action(1)
        assert action_bake_window_seconds(record, 86400) == 86400


class TestResumeStatus:
    def test_pending_starts_preflight(self):
        assert resume_status_for_execute(STATUS_PENDING) == STATUS_PRE_FLIGHT

    def test_approved_starts_preflight(self):
        assert resume_status_for_execute(STATUS_APPROVED) == STATUS_PRE_FLIGHT

    def test_mid_upgrade_resumes(self):
        assert resume_status_for_execute(STATUS_UPGRADING) == STATUS_UPGRADING


class TestAccelerant:
    def test_not_eligible_before_threshold(self):
        rec = _sample_action()
        rec["status"] = STATUS_PENDING
        now = rec["proposed_at"] + (DEFAULT_ACCELERANT_DAYS - 1) * 86_400 * 1_000_000_000
        assert not accelerant_eligible(rec, DEFAULT_ACCELERANT_DAYS, now)

    def test_eligible_after_threshold(self):
        rec = _sample_action()
        rec["status"] = STATUS_PENDING
        now = rec["proposed_at"] + DEFAULT_ACCELERANT_DAYS * 86_400 * 1_000_000_000
        assert accelerant_eligible(rec, DEFAULT_ACCELERANT_DAYS, now)

    def test_not_eligible_when_approved_path_set(self):
        rec = _sample_action()
        rec["status"] = STATUS_PENDING
        rec["approval_path"] = "governance"
        now = rec["proposed_at"] + 999 * 86_400 * 1_000_000_000
        assert not accelerant_eligible(rec, DEFAULT_ACCELERANT_DAYS, now)


class TestActionExpiry:
    DAY = 86_400 * 1_000_000_000

    @pytest.mark.parametrize("status", [STATUS_PENDING, STATUS_APPROVED])
    def test_waiting_actions_expire(self, status):
        rec = {**_sample_action(), "status": status}
        assert not action_expired(rec, DEFAULT_ACTION_EXPIRY_DAYS, rec["proposed_at"] + 30 * self.DAY)
        assert action_expired(rec, DEFAULT_ACTION_EXPIRY_DAYS, rec["proposed_at"] + 30 * self.DAY + 1)

    def test_started_actions_never_expire(self):
        rec = {**_sample_action(), "status": STATUS_UPGRADING}
        assert not action_expired(rec, DEFAULT_ACTION_EXPIRY_DAYS, rec["proposed_at"] + 999 * self.DAY)

    def test_zero_turns_expiry_off(self):
        rec = {**_sample_action(), "status": STATUS_PENDING}
        assert not action_expired(rec, 0, rec["proposed_at"] + 999 * self.DAY)

    def test_expired_is_terminal(self):
        assert is_terminal(STATUS_EXPIRED)


class TestTestHooks:
    def _trapped(self, monkeypatch, cfg):
        import pipeline

        traps = []
        monkeypatch.setattr(pipeline, "ic", type("IC", (), {"trap": staticmethod(traps.append)}))
        check_test_trap(cfg, STATUS_UPGRADING, 0)
        return traps

    def test_trap_inert_without_test_hooks(self, monkeypatch):
        trap = json.dumps({"phase": STATUS_UPGRADING, "after_index": 0, "message": "boom"})
        assert self._trapped(monkeypatch, FakeMap({"test_trap": trap})) == []

    def test_trap_fires_with_test_hooks(self, monkeypatch):
        trap = json.dumps({"phase": STATUS_UPGRADING, "after_index": 0, "message": "boom"})
        assert self._trapped(monkeypatch, FakeMap({"test_trap": trap, "test_hooks": "1"})) == ["boom"]


class TestBatonSourceShape:
    """Rules enforced in main.py, which imports the canister runtime."""

    SRC_MAIN = open(os.path.join(SRC, "main.py")).read()

    def test_reads_are_gated(self):
        for name in ("get_commander_policy", "list_commanders", "list_managed_canisters",
                     "get_config", "get_action", "list_actions"):
            body = self.SRC_MAIN.split(f"def {name}(", 1)[1].split("\n@", 1)[0]
            assert "_reader_refusal()" in body, name

    def test_the_action_list_holds_summaries(self):
        body = self.SRC_MAIN.split("def _summaries(", 1)[1].split("\n@", 1)[0]
        assert "action_summary(decode_record(raw))" in body
        for name in ("list_actions", "list_actions_page"):
            body = self.SRC_MAIN.split(f"def {name}(", 1)[1].split("\n@", 1)[0]
            assert "_summaries(" in body and "_reader_refusal()" in body, name
        body = self.SRC_MAIN.split("def get_action(", 1)[1].split("\n@", 1)[0].split("\ndef ", 1)[0]
        assert "action_summary" not in body and "_summaries" not in body

    def test_no_read_walks_every_action(self):
        """Only the one-time backfills (2.2.0's index, 2.3.0's summaries) read every record."""
        assert self.SRC_MAIN.count("_actions.keys()") == 2
        for name in ("_index_actions", "_index_summaries"):
            assert "_actions.keys()" in self.SRC_MAIN.split(f"def {name}(", 1)[1].split("\n\n\n", 1)[0]
        assert "_actions.values()" not in self.SRC_MAIN and "_actions.items()" not in self.SRC_MAIN
        assert self.SRC_MAIN.count("_actions.insert(") == 1
        save = self.SRC_MAIN.split("def _save_action(", 1)[1].split("\n\n\n", 1)[0]
        assert "track(record, _order, _open, _config)" in save and "_store_summary(record)" in save
        assert "_summary.get(aid)" in self.SRC_MAIN.split("def _summaries(", 1)[1].split("\n\n\n", 1)[0]

    def test_action_ids_are_never_reused(self):
        assert self.SRC_MAIN.count("_new_action_id(params)") == 5
        assert "action_id already used" in self.SRC_MAIN

    def test_cycle_reads_are_managed_only(self):
        body = self.SRC_MAIN.split("def read_cycle_balance(", 1)[1].split("\n@", 1)[0]
        assert "_managed.contains_key(cid)" in body

    def test_test_trap_needs_install_flag(self):
        body = self.SRC_MAIN.split("def set_test_trap(", 1)[1].split("\n@", 1)[0]
        assert '_config.get("test_hooks") != "1"' in body
        assert "test_hooks: Opt[bool]" in self.SRC_MAIN

    def test_overrides_are_checked_when_filed(self):
        for name in ("propose_managed_upgrade", "propose_asset_provision", "propose_release", "propose_snapshot_restore"):
            body = self.SRC_MAIN.split(f"def {name}(", 1)[1].split("\n@", 1)[0]
            assert 'effective_approval_policy({"payload": payload}, _config)' in body, name

    def test_controller_grants_need_their_capability_and_the_flag_and_their_own_policy(self):
        body = self.SRC_MAIN.split("def propose_controller_grant(", 1)[1].split("\n@", 1)[0]
        assert body.index("require_capability(caller, CAP_PROPOSE_CONTROLLER_GRANT") < body.index("controller_grants_enabled(_config)")
        assert body.index("controller_grants_enabled(_config)") < body.index("validate_grant_payload(")
        assert 'effective_approval_policy({"payload": payload, "action_type": ACTION_TYPE_CONTROLLER_GRANT}, _config)' in body
        run = self.SRC_MAIN.split("def _execute_controller_grant_gen(", 1)[1].split("\ndef ", 1)[0]
        assert "controller_grants_enabled(_config)" in run

    def test_expiry_on_approve_and_execute(self):
        for name in ("submit_approval", "submit_multisig_accelerant", "_execute_action_gen"):
            body = self.SRC_MAIN.split(f"def {name}(", 1)[1].split("\ndef ", 1)[0].split("\n@", 1)[0]
            assert "_expire_if_stale(record)" in body, name


class TestAuth:
    def test_top_commander_has_all_capabilities(self):
        config = FakeMap({"top_commander": "top-principal"})
        commanders = FakeMap()
        assert has_capability("top-principal", CAP_PROPOSE, commanders, config)
        assert has_capability("top-principal", CAP_SUBMIT_APPROVAL, commanders, config)

    def test_commander_without_capability_denied(self):
        config = FakeMap({"top_commander": "top-principal"})
        commanders = FakeMap({
            "orch-principal": encode_record(new_commander("orch-principal", [CAP_PROPOSE])),
        })
        assert has_capability("orch-principal", CAP_PROPOSE, commanders, config)
        assert not has_capability("orch-principal", CAP_SUBMIT_APPROVAL, commanders, config)

    def test_non_commander_denied(self):
        config = FakeMap({"top_commander": "top-principal"})
        commanders = FakeMap()
        assert not has_capability("random-principal", CAP_PROPOSE, commanders, config)

    def test_require_top_commander_raises(self):
        config = FakeMap({"top_commander": "top-principal"})
        with pytest.raises(AuthError, match="top commander"):
            require_top_commander("other-principal", config)

    def test_require_capability_raises(self):
        config = FakeMap({"top_commander": "top-principal"})
        commanders = FakeMap()
        with pytest.raises(AuthError, match="missing capability"):
            require_capability("nobody", CAP_PROPOSE, commanders, config)


class TestReaders:
    def test_readers_are_sorted_principals(self):
        from auth import parse_readers

        r = "rrkah-fqaaa-aaaaa-aaaaq-cai"
        assert parse_readers([f" {r} ", "aaaaa-aa", r, ""]) == ["aaaaa-aa", r]
        assert parse_readers([]) == []

    @pytest.mark.parametrize("bad", ["aaaaa-aa", [1], ["AAAAA-AA"], ["a a"], ["x" * 64], [f"p{i}" for i in range(17)]])
    def test_bad_readers_are_refused(self, bad):
        from auth import parse_readers

        with pytest.raises(ValueError):
            parse_readers(bad)

    def test_stored_readers_read_back(self):
        from auth import config_readers

        assert config_readers(FakeMap()) == []
        assert config_readers(FakeMap({"readers": '["aaaaa-aa"]'})) == ["aaaaa-aa"]
        assert config_readers(FakeMap({"readers": "not json"})) == []

    def test_reader_refusal_admits_readers(self):
        body = TestBatonSourceShape.SRC_MAIN.split("def _reader_refusal(", 1)[1].split("\ndef ", 1)[0]
        named = TestBatonSourceShape.SRC_MAIN.split("def _named_reader(", 1)[1].split("\ndef ", 1)[0]
        assert "_named_reader()" in body and "config_readers(_config)" in named


class TestConcurrencyGuard:
    def test_one_non_terminal_action(self):
        actions = {
            "a1": encode_record({**_sample_action(), "status": STATUS_UPGRADING}),
            "a2": encode_record({**_sample_action(), "action_id": "a2", "status": STATUS_COMPLETE}),
        }
        active = [aid for aid, raw in actions.items() if is_non_terminal(decode_record(raw)["status"])]
        assert active == ["a1"]

    @pytest.mark.parametrize("n", [1, 3])
    def test_action_affected_count(self, n):
        rec = _sample_action(n)
        assert len(rec["affected_canisters"]) == n
        assert len(rec["payload"]["targets"]) == n


class TestConfigDefaults:
    def test_bake_window_default(self):
        assert DEFAULT_BAKE_WINDOW_SECONDS == 0

    def test_accelerant_days_default(self):
        assert DEFAULT_ACCELERANT_DAYS == 7



class Store(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)

    def contains_key(self, key):
        return key in self


def _baton_state():
    config = Store(top_commander="top", readers=json.dumps(["reader"]), commander_policy=json.dumps(
        {"delegates": [{"principal": "delegate", "may_grant_capabilities": ["propose:managed_upgrade"]}]}))
    return config, Store(commander="{}")


class TestIngressInspection:
    @pytest.mark.parametrize("caller", ["top", "commander", "reader", "delegate"])
    def test_those_the_batons_methods_answer_are_taken(self, caller):
        config, commanders = _baton_state()
        assert ingress_refusal(caller, "submit_approval", 100, config, commanders) == ""

    def test_a_controller_is_taken(self):
        config, commanders = _baton_state()
        assert ingress_refusal("operator", "list_snapshots", 100, config, commanders, is_controller=True) == ""

    @pytest.mark.parametrize("caller", ["2vxsx-fae", "stranger"])
    def test_anyone_else_is_refused_before_the_call_runs(self, caller):
        config, commanders = _baton_state()
        assert "commanders, readers" in ingress_refusal(caller, "add_commander", 100, config, commanders)

    def test_an_oversized_argument_is_refused_even_from_the_top_commander(self):
        config, commanders = _baton_state()
        assert "at most 64000 bytes" in ingress_refusal("top", "add_commander", 2_000_000, config, commanders)
        assert "at most 520000 bytes" in ingress_refusal("commander", "propose_release", 600_000, config, commanders)
        assert ingress_refusal("commander", "propose_release", 400_000, config, commanders) == ""

    def test_with_public_read_anyone_may_read_and_no_one_else_may_write(self):
        config, commanders = _baton_state()
        assert ingress_refusal("stranger", "list_snapshots", 100, config, commanders, public_read=True) == ""
        assert ingress_refusal("stranger", "add_commander", 100, config, commanders, public_read=True)

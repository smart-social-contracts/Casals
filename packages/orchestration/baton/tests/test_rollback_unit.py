"""A managed upgrade reads the result of every stop, start and snapshot load: a step the IC refused, or whose answer
was lost and did not happen, is not taken for done, and an action whose rollback did not go through ends in
NEEDS_ATTENTION with each member's state in its log, never as reverted."""

from __future__ import annotations

import json
import os
import sys
import types

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

import main  # noqa: E402
import pipeline  # noqa: E402
from basilisk import CallResult  # noqa: E402
from models import (  # noqa: E402
    STATUS_COMPLETE,
    STATUS_FAILED_SNAPSHOT,
    STATUS_FAILED_STOP,
    STATUS_NEEDS_ATTENTION,
    STATUS_REVERTED_FAILED_VERIFY,
    STATUS_REVERTED_PARTIAL_FAILURE,
    STATUS_SNAPSHOTTING,
    STATUS_STARTING,
    STATUS_STOPPING,
    STATUS_UPGRADING,
    STATUS_VERIFYING,
    decode_record,
    encode_record,
)

A, B = "ryjl3-tyaaa-aaaaa-aaaba-cai", "rrkah-fqaaa-aaaaa-aaaaq-cai"
OLD, NEW = "aa" * 32, "bb" * 32


class Map:
    def __init__(self):
        self.d = {}

    def get(self, k):
        return self.d.get(k)

    def insert(self, k, v):
        self.d[k] = v

    def remove(self, k):
        self.d.pop(k, None)

    def contains_key(self, k):
        return k in self.d

    def items(self):
        return sorted(self.d.items())

    def keys(self):
        return sorted(self.d)

    def range(self, start, end=None, limit=1000):
        return [(k, v) for k, v in sorted(self.d.items()) if k >= start and (end is None or k < end)][:limit]


class Mgmt:
    """The management canister for two members. ``fail[(method, cid)]`` makes that call fail once: "refuse" (nothing
    happens), "lose" (it happens, but the answer is an error), "unreadable" (canister_status fails)."""

    def __init__(self):
        self.canisters = {cid: {"status": "running", "module": OLD, "snaps": {}} for cid in (A, B)}
        self.fail, self.calls = {}, []

    def __getattr__(self, method):
        if method.startswith("_"):
            raise AttributeError(method)
        return lambda arg: (method, arg)

    def answer(self, request):
        method, arg = request
        cid = str(arg["canister_id"])
        self.calls.append((method, cid))
        how = self.fail.pop((method, cid), None)
        if how in ("refuse", "unreadable"):
            return {"Err": f"IC0503: {method} refused"}
        try:
            result = self.apply(method, self.canisters[cid], arg)
        except RuntimeError as exc:
            return {"Err": str(exc)}
        return {"Err": "IC0504: no answer"} if how == "lose" else {"Ok": result}

    @staticmethod
    def apply(method, c, arg):
        if method == "stop_canister":
            c["status"] = "stopped"
        elif method == "start_canister":
            c["status"] = "running"
        elif method == "take_canister_snapshot":
            snap = bytes([len(c["snaps"]) + 1])
            c["snaps"][snap.hex()] = c["module"]
            return {"id": snap}
        elif method == "load_canister_snapshot":
            if c["status"] != "stopped":
                raise RuntimeError("IC0503: the canister must be stopped")
            c["module"] = c["snaps"][bytes(arg["snapshot_id"]).hex()]
        elif method == "canister_status":
            return {"status": {c["status"]: None}, "module_hash": bytes.fromhex(c["module"]), "cycles": 10**13}
        return None


@pytest.fixture
def ic(monkeypatch):
    mgmt = Mgmt()
    clock = types.SimpleNamespace(time=lambda: 1_700_000_000 * 10**9)
    for name in ("_actions", "_order", "_open", "_config", "_summary"):
        monkeypatch.setattr(main, name, Map())
    monkeypatch.setattr(main, "ic", clock)
    monkeypatch.setattr(pipeline, "ic", clock)
    monkeypatch.setattr(pipeline, "management_canister", mgmt)
    monkeypatch.setattr(main, "_arm_resume_timer", lambda action_id, delay_secs=0: None)
    return mgmt


def drive(mgmt, gen):
    try:
        request = next(gen)
        while True:
            request = gen.send(mgmt.answer(request))
    except StopIteration as done:
        return done.value


def action(status, **extra):
    return {"action_id": "7", "action_type": "managed_upgrade", "status": status, "affected_canisters": [A, B],
            "payload": {"targets": [{"canister_id": c, "wasm_hash": NEW, "registry_namespace": "wasm",
                                     "registry_path": "app.wasm"} for c in (A, B)]},
            "phase_log": [], **extra}


def run(mgmt, record):
    drive(mgmt, main._run_phase_gen(record["action_id"], record))
    return record


def snapshotted(mgmt):
    """An action after its snapshot phase, as a 2.2.0 baton stored it: no pre_module_hashes."""
    for c in mgmt.canisters.values():
        c["status"] = "stopped"
        c["snaps"]["01"] = c["module"]
    return action(STATUS_UPGRADING, snapshot_refs={A: "01", B: "01"}, upgrade_index=0)


def upgraded(mgmt, record):
    for c in mgmt.canisters.values():
        c["module"] = NEW
    record.update(status=STATUS_STARTING, upgrade_index=2)
    return record


def rollback_lines(record):
    return [e["detail"] for e in record["phase_log"] if e["phase"] == "ROLLBACK"]


def test_a_refused_call_is_an_error_in_either_shape():
    for refused in ({"Err": "refused"}, CallResult(None, "refused")):
        with pytest.raises(RuntimeError, match="refused"):
            pipeline._unwrap(refused)
    assert pipeline._unwrap({"Ok": None}) is None and pipeline._unwrap(CallResult({"id": b"1"}, None)) == {"id": b"1"}


def test_a_stop_the_ic_refuses_stops_the_upgrade(ic):
    ic.fail[("stop_canister", B)] = "refuse"
    record = run(ic, action(STATUS_STOPPING))
    assert record["status"] == STATUS_FAILED_STOP
    assert ic.canisters[A]["status"] == ic.canisters[B]["status"] == "running"


def test_a_stop_whose_answer_was_lost_counts_when_the_canister_did_stop(ic):
    ic.fail[("stop_canister", A)] = "lose"
    record = run(ic, action(STATUS_STOPPING))
    assert record["status"] == STATUS_SNAPSHOTTING and ic.canisters[A]["status"] == "stopped"


def test_a_restart_that_fails_after_a_failed_stop_needs_attention(ic):
    ic.fail.update({("stop_canister", B): "refuse", ("start_canister", A): "refuse"})
    record = run(ic, action(STATUS_STOPPING))
    assert record["status"] == STATUS_NEEDS_ATTENTION
    assert rollback_lines(record) == [f"start_canister {A}: IC0503: start_canister refused",
                                      f"{A}: stopped, module {OLD}", f"{B}: running, module {OLD}"]


def test_a_snapshot_the_ic_names_no_id_for_is_a_failed_snapshot(ic, monkeypatch):
    for c in ic.canisters.values():
        c["status"] = "stopped"
    monkeypatch.setattr(Mgmt, "apply", staticmethod(lambda method, c, arg: (
        {"id": b""} if method == "take_canister_snapshot" else c.update(status="running"))))
    record = run(ic, action(STATUS_SNAPSHOTTING))
    assert record["status"] == STATUS_FAILED_SNAPSHOT and not (record.get("snapshot_refs") or {}).get(A)


def test_no_member_is_upgraded_without_its_snapshot(ic, monkeypatch):
    record = snapshotted(ic)
    del record["snapshot_refs"][B]
    installs = []
    monkeypatch.setattr(main, "phase_upgrade_step_gen", lambda *a: installs.append(a) or iter(()))
    run(ic, record)
    assert installs == [] and record["status"] == STATUS_FAILED_SNAPSHOT
    assert ic.canisters[A]["status"] == ic.canisters[B]["status"] == "running"
    assert any(f"no snapshot of {B}: not upgraded" in e["detail"] for e in record["phase_log"])


def test_a_failed_start_after_the_upgrade_puts_every_member_back(ic):
    record = upgraded(ic, snapshotted(ic))
    record["pre_module_hashes"] = {A: OLD, B: OLD}
    ic.fail[("start_canister", B)] = "refuse"
    run(ic, record)
    assert record["status"] == STATUS_REVERTED_PARTIAL_FAILURE
    assert {c["module"] for c in ic.canisters.values()} == {OLD} and {c["status"] for c in ic.canisters.values()} == {
        "running"}


def test_a_rollback_whose_snapshot_load_fails_is_not_recorded_as_reverted(ic, monkeypatch):
    record = upgraded(ic, snapshotted(ic))
    record["pre_module_hashes"] = {A: OLD, B: OLD}
    run(ic, record)  # STARTING
    assert record["status"] == STATUS_VERIFYING
    monkeypatch.setattr(main, "phase_verify_gen", lambda record: _fails())
    ic.fail[("load_canister_snapshot", B)] = "refuse"
    run(ic, record)
    assert record["status"] == STATUS_NEEDS_ATTENTION and record["status"] != STATUS_REVERTED_FAILED_VERIFY
    assert rollback_lines(record) == [f"load_canister_snapshot {B}: IC0503: load_canister_snapshot refused",
                                      f"{A}: running, module {OLD}", f"{B}: running, module {NEW}"]


def _fails():
    return (False, "health_check returned 'down'")
    yield


def test_a_lost_answer_to_a_load_counts_only_when_the_code_from_before_runs(ic):
    record = upgraded(ic, snapshotted(ic))
    record["pre_module_hashes"] = {A: OLD, B: OLD}
    ic.fail.update({("start_canister", A): "refuse", ("load_canister_snapshot", B): "lose"})
    run(ic, record)
    assert record["status"] == STATUS_REVERTED_PARTIAL_FAILURE and ic.canisters[B]["module"] == OLD


def test_an_action_stored_half_way_by_the_baton_before_reads_and_runs_on(ic, monkeypatch):
    """A 2.2.0 record keeps no pre_module_hashes: it runs on as before, and a load whose answer was lost cannot be
    checked, so it counts as failed."""
    stored = encode_record(upgraded(ic, snapshotted(ic)))
    record = decode_record(stored)
    assert "pre_module_hashes" not in record and record["status"] == STATUS_STARTING
    monkeypatch.setattr(main, "phase_verify_gen", lambda record: _passes())
    monkeypatch.setattr(main, "finalize_hook_log", lambda record, hook: (True, ""))
    monkeypatch.setattr(main, "_keep_newest_snapshots_gen", lambda *a: iter(()))
    for _ in range(3):
        run(ic, record)
    assert record["status"] == STATUS_COMPLETE

    record = decode_record(stored)
    ic.canisters[A]["status"] = ic.canisters[B]["status"] = "stopped"
    ic.fail.update({("start_canister", A): "refuse", ("load_canister_snapshot", A): "lose"})
    run(ic, record)
    assert record["status"] == STATUS_NEEDS_ATTENTION
    assert f"load_canister_snapshot {A}: IC0504: no answer" in rollback_lines(record)


def _passes():
    return (True, "")
    yield


def test_the_member_whose_install_failed_goes_back_too(ic, monkeypatch):
    record = snapshotted(ic)
    record["pre_module_hashes"] = {A: OLD, B: OLD}

    def install_without_an_answer(record, config):
        ic.canisters[A]["module"] = NEW  # it went in; only the answer was lost
        return ("failed", f"install on {A}: IC0504: no answer")
        yield

    monkeypatch.setattr(main, "phase_upgrade_step_gen", install_without_an_answer)
    run(ic, record)
    assert record["status"] == STATUS_REVERTED_PARTIAL_FAILURE
    assert ic.canisters[A]["module"] == OLD and ("load_canister_snapshot", A) in ic.calls
    assert ("load_canister_snapshot", B) not in ic.calls, "B was not touched"


def test_a_refused_load_is_not_taken_for_done_when_the_upgrade_kept_the_module(ic):
    record = upgraded(ic, snapshotted(ic))
    for t in record["payload"]["targets"]:
        t["wasm_hash"] = OLD  # the same module again: only post_upgrade ran
    for c in ic.canisters.values():
        c["module"] = OLD
    record["pre_module_hashes"] = {A: OLD, B: OLD}
    ic.fail.update({("start_canister", A): "refuse", ("load_canister_snapshot", B): "refuse"})
    run(ic, record)
    assert record["status"] == STATUS_NEEDS_ATTENTION
    assert f"load_canister_snapshot {B}: IC0503: load_canister_snapshot refused" in rollback_lines(record)


def test_an_install_argument_stored_before_it_was_checked_fails_the_step_and_every_member_goes_back(ic):
    record = snapshotted(ic)
    record["pre_module_hashes"] = {A: OLD, B: OLD}
    record["payload"]["targets"][0]["upgrade_args_hex"] = "zz"  # as an action filed before the check
    run(ic, record)
    assert record["status"] == STATUS_REVERTED_PARTIAL_FAILURE, record["phase_log"][-3:]
    assert not [c for c in ic.calls if c[0] in ("install_code", "install_chunked_code")]
    assert {c["module"] for c in ic.canisters.values()} == {OLD}
    assert {c["status"] for c in ic.canisters.values()} == {"running"}
    assert any("upgrade_args_hex" in e["detail"] for e in record["phase_log"])


class SizedMap(Map):
    """A stable map that refuses a value larger than it holds, as StableBTreeMap does."""

    def __init__(self, most):
        super().__init__()
        self.most = most

    def insert(self, k, v):
        assert len(v.encode()) <= self.most, f"{len(v.encode())} bytes do not fit {self.most}"
        super().insert(k, v)


@pytest.mark.parametrize("label", ["realm@0.7.0" + " " * 1200, "é" * 900, "x" * 5000],
                         ids=["padded", "accented", "long"])
def test_a_snapshots_origin_fits_its_slot_whatever_label_an_action_was_filed_with(monkeypatch, label):
    origins = SizedMap(main.SNAPSHOT_ORIGIN_MAX)
    monkeypatch.setattr(main, "_snapshot_origins", origins)
    record = {"action_id": "7" * 40, "action_type": "stand_release", "release_label": label, "payload": {}}
    main._remember_snapshots(record, {A: "00ff" * 8, B: "01ff" * 8})
    assert len(origins.d) == 2
    stored = [main.json.loads(v) for v in origins.d.values()]
    assert all(o["label"].startswith("before realm@0.7.0" if label.startswith("realm") else "before ") for o in stored)


def test_a_short_label_is_kept_as_it_is(monkeypatch):
    origins = SizedMap(main.SNAPSHOT_ORIGIN_MAX)
    monkeypatch.setattr(main, "_snapshot_origins", origins)
    main._remember_snapshots({"action_id": "7", "action_type": "stand_release", "release_label": "realm@0.7.0",
                              "payload": {}}, {A: "00ff"})
    assert main.json.loads(origins.d["00ff"])["label"] == "before realm@0.7.0"


@pytest.mark.parametrize("method", ["add_commander", "add_commander_via_policy"])
def test_a_caller_the_method_does_not_answer_is_refused_before_its_argument_is_read(monkeypatch, method):
    config = Map()
    config.insert("top_commander", "top")
    config.insert("commander_policy", main.json.dumps(
        {"delegates": [{"principal": "delegate", "may_grant_capabilities": ["propose:managed_upgrade"]}]}))
    monkeypatch.setattr(main, "_config", config)
    monkeypatch.setattr(main, "_caller", lambda: "stranger")
    parsed = []
    real = main.json.loads
    monkeypatch.setattr(main.json, "loads", lambda text, *a, **k: parsed.append(len(text)) or real(text, *a, **k))
    reply = getattr(main, method)("[" * 200_000)
    assert parsed == [] or all(n < 200_000 for n in parsed), "the argument was read before the caller was checked"
    assert ("top commander only" if method == "add_commander" else "not in commander policy") in reply


def test_a_resume_timer_is_armed_within_the_range_a_timer_takes(monkeypatch):
    armed = []
    monkeypatch.setattr(main, "ic", types.SimpleNamespace(set_timer=lambda delay, cb: armed.append(delay) or 1,
                                                          clear_timer=lambda t: None))
    monkeypatch.setattr(main, "_active_timer", None)
    for delay in (10 ** 20, -5, 60):
        main._arm_resume_timer("7", delay)
    assert [int(d) for d in armed] == [main.MAX_TIMER_DELAY_SECONDS, 0, 60]


def test_the_config_takes_a_bake_window_of_at_most_30_days(monkeypatch):
    config = Map()
    config.insert("top_commander", "top")
    monkeypatch.setattr(main, "_config", config)
    monkeypatch.setattr(main, "_caller", lambda: "top")
    assert "at most" in main.set_config(main.json.dumps({"bake_window_seconds": 10 ** 20}))
    assert config.get("bake_window_seconds") is None
    main.set_config(main.json.dumps({"bake_window_seconds": 3600}))
    assert config.get("bake_window_seconds") == "3600"


def test_a_listing_of_actions_filed_before_the_bounds_holds_only_summaries_that_fit(monkeypatch):
    actions, summaries = Map(), Map()
    for i in range(10):  # as a baton before the bounds kept them: no summary row, a 240 KB label
        record = action(STATUS_UPGRADING, action_id=f"a{i}", release_label="r" * 240_000)
        actions.insert(f"a{i}", main.json.dumps(record))
    monkeypatch.setattr(main, "_actions", actions)
    monkeypatch.setattr(main, "_summary", summaries)
    listed = main._summaries([f"a{i}" for i in range(10)])
    assert [s["action_id"] for s in listed] == [f"a{i}" for i in range(10)]
    assert all(len(main.json.dumps(s).encode()) <= main.SUMMARY_MAX_BYTES and s["summary_cut"] for s in listed)


def _clocked(monkeypatch):
    now = [1_700_000_000 * 10**9]
    clock = types.SimpleNamespace(time=lambda: now[0])
    monkeypatch.setattr(main, "ic", clock)
    monkeypatch.setattr(pipeline, "ic", clock)
    monkeypatch.setattr(main, "_inflight", {})
    return now


def _stored_status(action_id="7"):
    return decode_record(main._actions.get(action_id))["status"]


def _finish(mgmt, gen, request):
    try:
        while True:
            request = gen.send(mgmt.answer(request))
    except StopIteration as done:
        return json.loads(done.value)


def test_a_run_whose_claim_passed_to_another_run_writes_nothing_when_its_answer_comes(ic, monkeypatch):
    now = _clocked(monkeypatch)
    main._save_action(action(STATUS_STOPPING))
    late = main._execute_action_gen("7")
    waiting = next(late)  # its first stop has not answered yet
    now[0] += main.INFLIGHT_TTL_NS + 1
    for _ in range(2):  # another run takes the step over and goes on with the next one
        assert json.loads(drive(ic, main._execute_action_gen("7")))["ok"]
    assert _stored_status() == STATUS_UPGRADING
    reply = _finish(ic, late, waiting)
    assert not reply["ok"] and "another run" in reply["error"]
    assert _stored_status() == STATUS_UPGRADING


def test_a_run_that_lost_its_claim_leaves_the_claim_of_the_run_that_took_over(ic, monkeypatch):
    now = _clocked(monkeypatch)
    main._save_action(action(STATUS_STOPPING))
    late = main._execute_action_gen("7")
    waiting = next(late)
    now[0] += main.INFLIGHT_TTL_NS + 1
    current = main._execute_action_gen("7")
    next(current)  # the run that took over waits on a call of its own
    _finish(ic, late, waiting)
    reply = json.loads(drive(ic, main._execute_action_gen("7")))
    assert not reply["ok"] and "already in progress" in reply["error"]


def test_a_run_whose_every_answer_comes_in_time_keeps_its_claim(ic, monkeypatch):
    now = _clocked(monkeypatch)
    main._save_action(action(STATUS_STOPPING))
    run_ = main._execute_action_gen("7")
    waiting = next(run_)
    now[0] += main.INFLIGHT_TTL_NS - 1
    waiting = run_.send(ic.answer(waiting))  # the first stop answers in time; the second is asked
    now[0] += main.INFLIGHT_TTL_NS - 1
    reply = json.loads(drive(ic, main._execute_action_gen("7")))
    assert not reply["ok"] and "already in progress" in reply["error"]
    assert _finish(ic, run_, waiting)["ok"]
    assert _stored_status() == STATUS_SNAPSHOTTING


def test_a_member_whose_status_cannot_be_read_ends_the_action_at_pre_flight_and_frees_the_stand(ic, monkeypatch):
    _clocked(monkeypatch)
    main._save_action(action("APPROVED", proposed_at=1_700_000_000 * 10**9))
    ic.fail[("canister_status", B)] = "unreadable"
    reply = json.loads(drive(ic, main._execute_action_gen("7")))
    assert not reply["ok"] and "not readable" in reply["error"]
    assert _stored_status() == "REJECTED_PREFLIGHT"
    assert "7" not in main.open_ids(main._open)
    assert all(c["status"] == "running" and c["module"] == OLD for c in ic.canisters.values())


def test_an_action_log_stays_within_the_record_however_often_and_however_long_it_is_written():
    from models import action_summary, append_phase_log, phase_entry

    record = action(STATUS_VERIFYING, payload={"targets": [], "notes": "x" * 299_000})  # as large as may be filed
    for i in range(5000):  # a retry a minute for days, each quoting a long reply
        append_phase_log(record, phase_entry("EXPIRE", i, "failed", f"{i}: " + "r" * 100_000))
    assert len(encode_record(record).encode()) < 500_000  # the slot of an action
    log = record["phase_log"]
    assert len(log) == 200
    assert [e["entered_at"] for e in log[:20]] == list(range(20))
    assert log[20]["detail"] == f"{5000 - 200 + 1} older entries left out"
    assert log[-1]["entered_at"] == 4999 and log[-1]["detail"].startswith("4999: ")
    assert action_summary(record)["phase_count"] == 5000


def test_a_proposal_whose_record_leaves_too_little_room_to_run_in_is_refused(ic):
    from config import FILED_RECORD_MAX

    big = action("PENDING", payload={"targets": [], "notes": "x" * FILED_RECORD_MAX})
    refused = main._file_action(big)
    assert "too large to run" in refused and main._actions.get("7") is None
    assert main._file_action(action("PENDING")) == "" and main._actions.get("7") is not None


def test_a_release_whose_largest_bundle_would_outgrow_the_record_while_it_is_staged_is_refused(ic):
    manifest = {f"_app/immutable/chunks/{i:05d}-{'c' * 24}.js": "ab" * 32 for i in range(1200)}
    record = {"action_id": "r1", "action_type": "stand_release", "status": "PENDING", "phase_log": [],
              "payload": {"members": [{"canister_id": B, "kind": "frontend", "bundle": {"namespace": "fe",
                                                                                    "manifest": manifest}}]}}
    assert len(json.dumps(record)) < 200_000  # the payload alone fits
    assert "too large to run" in main._file_action(record)
    record["payload"]["members"][0]["bundle"]["manifest"] = dict(list(manifest.items())[:300])
    assert main._file_action(record) == ""


def test_a_caller_who_is_no_delegate_gets_the_same_answer_whether_a_commander_policy_is_set_or_not(monkeypatch):
    monkeypatch.setattr(main, "_caller", lambda: "stranger")
    answers = []
    for policy in (None, {"delegates": [{"principal": "delegate", "may_grant_capabilities": ["propose:managed_upgrade"]}]}):
        config = Map()
        if policy is not None:
            config.insert("commander_policy", main.json.dumps(policy))
        monkeypatch.setattr(main, "_config", config)
        answers.append(main.add_commander_via_policy(json.dumps({"principal": "x", "capabilities": []})))
    assert answers[0] == answers[1] and "not in commander policy" in answers[0]


def test_with_public_read_on_a_caller_the_baton_does_not_name_is_answered_from_a_listing_at_most_a_minute_old(
        monkeypatch):
    now = [1_700_000_000 * 10**9]
    caller = ["stranger"]
    monkeypatch.setattr(main, "ic", types.SimpleNamespace(time=lambda: now[0], caller=lambda: caller[0],
                                                          is_controller=lambda p: False))
    monkeypatch.setattr(main, "_caller", lambda: caller[0])
    commanders, config, managed = Map(), Map(), Map()
    commanders.insert("commander", "{}")
    config.insert("public_read", "1")
    for cid in (A, B):
        managed.insert(cid, "{}")
    for name, value in (("_commanders", commanders), ("_config", config), ("_managed", managed),
                        ("_snapshot_origins", Map()), ("_public_snapshots", {})):
        monkeypatch.setattr(main, name, value, raising=False)
    asked = []

    def listing(mgmt, cid):
        asked.append(cid)
        return [{"id": "01", "taken_at": 1, "size": 0}]
        yield  # noqa: unreachable — a generator like the real one

    monkeypatch.setattr(main, "list_snapshots_gen", listing)
    for _ in range(50):
        assert json.loads(drive(None, main.list_snapshots("")))["snapshots"][A][0]["id"] == "01"
    assert sorted(asked) == sorted([A, B])  # one listing of each canister for all fifty calls
    now[0] += 60 * 10**9
    drive(None, main.list_snapshots(""))
    assert len(asked) == 4  # a minute on, the IC is asked again
    caller[0] = "commander"
    drive(None, main.list_snapshots(""))
    assert len(asked) == 6  # one the baton names is always answered from the IC


def _largest_filed(record):
    """``record`` with a payload note that brings it to the most a proposal may file (300 KB, see config)."""
    record["payload"]["notes"] = ""
    record["payload"]["notes"] = "x" * (300_000 - len(encode_record(record).encode()))
    return record


@pytest.mark.parametrize("char", ["\U0001F600", "\x01", '"', "\\", "é"])
def test_a_log_quoting_any_text_stays_within_the_slot_and_the_room_a_release_keeps(char):
    from models import action_summary, append_phase_log, phase_entry

    record = _largest_filed(action(STATUS_VERIFYING, payload={"targets": []}))
    assert len(encode_record(record).encode()) == 300_000
    for i in range(1000):
        append_phase_log(record, phase_entry("VERIFY", i, "failed", char * 10_000))
    size = len(encode_record(record).encode())
    assert size <= 500_000 - 50_000, size  # what a release step leaves for its rollback stays free
    for entry in record["phase_log"]:
        assert len(json.dumps(entry["detail"])) - 2 <= 500
    assert action_summary(record)["phase_count"] == 1000


def test_a_cut_text_never_splits_a_character_and_ends_with_the_mark():
    from models import cut_text

    for text in ("a" * 600, "\U0001F600" * 100, "\x01" * 200, '"' * 400, "ab\ud83d\ude00" * 100):
        cut = cut_text(text, 500)
        assert len(json.dumps(cut)) - 2 <= 500 and cut.endswith("…") and text.startswith(cut[:-1])
        assert not 0xD800 <= ord(cut[-2]) <= 0xDBFF
    assert cut_text("short", 500) == "short"


def test_an_action_keeps_at_most_twenty_problems_each_within_its_bytes():
    from models import kept_problems

    kept = kept_problems([f"member {i}: " + "\U0001F600" * 5000 for i in range(1000)])
    assert len(kept) == 21 and kept[-1] == "and 980 more"
    assert all(len(json.dumps(p)) - 2 <= 500 for p in kept)
    assert kept_problems(["one", "two"]) == ["one", "two"]


@pytest.mark.parametrize("method", ["propose_managed_upgrade", "propose_asset_provision", "propose_snapshot_restore",
                                    "propose_controller_grant"])
def test_only_a_stand_release_takes_not_before(ic, monkeypatch, method):
    monkeypatch.setattr(main, "require_capability", lambda *a, **k: None)
    monkeypatch.setattr(main, "_caller", lambda: "proposer")
    monkeypatch.setattr(main, "ic", types.SimpleNamespace(time=lambda: 1_700_000_000 * 10**9,
                                                          id=lambda: types.SimpleNamespace(to_str=lambda: "baton")))
    managed = Map()
    for cid in (A, B):
        managed.insert(cid, "{}")
    monkeypatch.setattr(main, "_managed", managed)
    main._config.insert("controller_grants", "1")
    soon = 1_700_000_000 * 10**9 + 3600 * 10**9
    payload = {
        "propose_managed_upgrade": action("PENDING")["payload"],
        "propose_asset_provision": {"targets": [{"canister_id": A, "bundle_namespace": "site", "manifest": {"a": "ab" * 32}}]},
        "propose_snapshot_restore": {"targets": [{"canister_id": A, "snapshot_id": "01"}]},
        "propose_controller_grant": {"targets": [A], "principal": "aaaaa-aa"},
    }[method]
    args = {"payload": {**payload, "not_before": soon}}
    if method in ("propose_managed_upgrade", "propose_asset_provision"):
        args["affected_canisters"] = [A, B] if method == "propose_managed_upgrade" else [A]
    reply = getattr(main, method)(json.dumps(args))
    reply = json.loads(drive(ic, reply) if hasattr(reply, "send") else reply)
    assert not reply["ok"] and "not_before is for stand releases only" in reply["error"], reply
    assert main._actions.d == {}


def _top_commander_calls(monkeypatch, caller="top"):
    config, commanders = Map(), Map()
    config.insert("top_commander", "top")
    monkeypatch.setattr(main, "_config", config)
    monkeypatch.setattr(main, "_commanders", commanders)
    monkeypatch.setattr(main, "_caller", lambda: caller)
    monkeypatch.setattr(main, "ic", types.SimpleNamespace(time=lambda: 1, caller=lambda: caller,
                                                          is_controller=lambda p: False))
    return config, commanders


def test_the_anonymous_principal_is_never_written_as_one_who_commands_or_reads_the_baton(monkeypatch):
    config, commanders = _top_commander_calls(monkeypatch)
    anon = "2vxsx-fae"
    with pytest.raises(ValueError, match="anonymous principal cannot be the top commander"):
        main.init_({"top_commander": types.SimpleNamespace(to_str=lambda: anon)})
    replies = [
        main.add_commander(json.dumps({"principal": anon, "capabilities": ["read_cycle_balance"]})),
        main.set_commander_policy(json.dumps({"delegates": [{"principal": anon,
                                                             "may_grant_capabilities": ["read_cycle_balance"]}]})),
        main.set_commander_policy(json.dumps({"delegates": [{"principal": "delegate", "may_grant_to": [anon],
                                                             "may_grant_capabilities": ["read_cycle_balance"]}]})),
        main.set_config(json.dumps({"readers": ["aaaaa-aa", anon]})),
    ]
    for reply in replies:
        assert not json.loads(reply)["ok"] and "anonymous principal" in json.loads(reply)["error"], reply
    config.insert("commander_policy", json.dumps({"delegates": [{"principal": "delegate",
                                                                 "may_grant_capabilities": ["read_cycle_balance"]}]}))
    monkeypatch.setattr(main, "_caller", lambda: "delegate")
    reply = json.loads(main.add_commander_via_policy(json.dumps({"principal": anon,
                                                                 "capabilities": ["read_cycle_balance"]})))
    assert not reply["ok"] and "anonymous principal" in reply["error"], reply
    assert not commanders.contains_key(anon) and "readers" not in config.d and "commander_policy" in config.d


def test_a_baton_that_holds_an_anonymous_commander_from_before_still_lists_and_removes_it(monkeypatch):
    from models import encode_record, new_commander

    config, commanders = _top_commander_calls(monkeypatch)
    commanders.insert("2vxsx-fae", encode_record(new_commander("2vxsx-fae", ["read_cycle_balance"])))
    assert "2vxsx-fae" in main.list_commanders()
    assert json.loads(main.remove_commander("2vxsx-fae"))["ok"] and not commanders.contains_key("2vxsx-fae")

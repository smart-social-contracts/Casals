"""Baton — application-agnostic managed-canister orchestrator.

Sole IC controller of a set of managed canisters. Runs the managed_upgrade
state machine with automatic rollback. Never upgrades itself — the multisig
does that externally.
"""

import hashlib
import json
import traceback

from basilisk import (
    Async,
    Duration,
    Opt,
    Principal,
    Record,
    StableBTreeMap,
    ic,
    init,
    inspect_message,
    post_upgrade,
    query,
    text,
    update,
    void,
)
from ic_python_logging import get_logger

from action_index import LIST_LATEST, PAGE_MAX, newest, open_ids, track
from auth import (
    INGRESS_ARG_MAX,
    AuthError,
    config_readers,
    get_top_commander,
    ingress_refusal,
    has_capability,
    parse_readers,
    refuse_anonymous,
    require_capability,
    require_top_commander,
)
from approval_policy import (
    DEFAULT_CONTROLLER_GRANT_APPROVAL_POLICY,
    DEFAULT_UPGRADE_APPROVAL_POLICY,
    append_approval,
    approval_progress,
    configured_approval_policy,
    effective_approval_policy,
    is_approval_eligible,
    parse_approval_policy,
    quorum_met,
)
from config import (
    FILED_RECORD_MAX,
    MAX_BAKE_WINDOW_SECONDS,
    MAX_TIMER_DELAY_SECONDS,
    BATON_VERSION,
    DEFAULT_ACCELERANT_DAYS,
    DEFAULT_ACTION_EXPIRY_DAYS,
    DEFAULT_BAKE_WINDOW_SECONDS,
    DEFAULT_INSTALL_CYCLES_BUFFER,
)
from models import (
    ACTION_TYPE_ASSET_PROVISION,
    ACTION_TYPE_CONTROLLER_GRANT,
    ACTION_TYPE_MANAGED_UPGRADE,
    ACTION_TYPE_RELEASE,
    ACTION_TYPE_SNAPSHOT_RESTORE,
    STATUS_ABORTED,
    STATUS_FAILED_STAGING,
    STATUS_NEEDS_ATTENTION,
    STATUS_RESTORING,
    STATUS_ROLLED_BACK,
    ALL_CAPABILITIES,
    CAP_MANAGE_MANAGED,
    CAP_PROPOSE,
    CAP_PROPOSE_CONTROLLER_GRANT,
    CAP_EXECUTE,
    CAP_READ_CYCLE_BALANCE,
    CAP_SUBMIT_APPROVAL,
    STATUS_APPROVED,
    STATUS_COMPLETE,
    STATUS_EXPIRED,
    STATUS_FAILED_PROVISION,
    STATUS_FAILED_SNAPSHOT,
    STATUS_FAILED_STOP,
    STATUS_FINALIZING,
    STATUS_PENDING,
    STATUS_PROVISIONING,
    STATUS_PRE_FLIGHT,
    STATUS_REJECTED,
    STATUS_REJECTED_PREFLIGHT,
    STATUS_REVERTED_FAILED_VERIFY,
    STATUS_REVERTED_PARTIAL_FAILURE,
    STATUS_SNAPSHOTTING,
    STATUS_STARTING,
    STATUS_STOPPING,
    STATUS_UPGRADING,
    STATUS_VERIFYING,
    SUMMARY_MAX_BYTES,
    action_summary,
    append_phase_log,
    decode_record,
    encode_record,
    encode_summary,
    is_non_terminal,
    is_terminal,
    new_action_record,
    new_commander,
    kept_problems,
    phase_entry,
    record_bytes,
)
from policy import (
    apply_add_commander,
    find_delegate,
    parse_policy,
    policy_allows_add,
    validate_policy,
)
from assets import (
    asset_provision_step_gen,
    content_types_from_listing,
    manifest_from_listing,
    pin_manifests_gen,
    validate_asset_payload,
)
from controllers import (
    apply_grant_gen,
    controller_grants_enabled,
    expire_gen,
    list_grants,
    next_due,
    not_revocable,
    validate_grant_payload,
)
from registry import list_registry_files_gen
from release import (
    abandon_staging_gen,
    current_status,
    maintenance_view,
    new_release_state,
    release_step_gen,
    rollback_gen,
    staged_bundle_bytes,
    validate_release_payload,
)
from pipeline import (
    accelerant_eligible,
    action_expired,
    check_test_trap,
    finalize_hook_log,
    full_revert_and_restart_gen,
    phase_pre_flight_gen,
    phase_snapshot_gen,
    phase_start_gen,
    phase_stop_gen,
    phase_upgrade_step_gen,
    phase_verify_gen,
    restart_canisters_gen,
    revert_upgraded_gen,
    refuse_not_before,
    rollback_outcome_gen,
    unsnapshotted,
    validate_payload_targets,
    action_bake_window_seconds,
    validate_targets_in_managed,
)
from snapshots import (
    list_snapshots_gen,
    parse_snapshots_keep,
    prune_snapshots_gen,
    restore_gen,
    snapshots_keep,
    validate_restore_payload,
)

_log = get_logger("baton")

# Stable memory partitions
_commanders = StableBTreeMap[str, str](memory_id=1, max_key_size=64, max_value_size=4096)
_actions = StableBTreeMap[str, str](memory_id=2, max_key_size=128, max_value_size=500_000)
_managed = StableBTreeMap[str, str](memory_id=3, max_key_size=64, max_value_size=256)
_config = StableBTreeMap[str, str](memory_id=4, max_key_size=64, max_value_size=4096)
# snapshot id (hex) → JSON {canister_id, action_id, action_type, label}: which action took a kept snapshot.
_snapshot_origins = StableBTreeMap[str, str](memory_id=5, max_key_size=128, max_value_size=1024)
# action_index: order key → action id (newest first), and the ids of non-terminal actions → seq.
_order = StableBTreeMap[str, str](memory_id=6, max_key_size=32, max_value_size=160)
_open = StableBTreeMap[str, str](memory_id=7, max_key_size=128, max_value_size=32)
# action id → its summary (models.action_summary): listing never decodes a full record.
_summary = StableBTreeMap[str, str](memory_id=8, max_key_size=128, max_value_size=SUMMARY_MAX_BYTES)
# "<canister>|<principal>" → JSON {expires_at, action_id}: one row per controller a grant added (controllers.py).
_grants = StableBTreeMap[str, str](memory_id=9, max_key_size=128, max_value_size=256)

# Optional post-upgrade validation hook — integration point for application layer.
# TODO: gate on post-upgrade validation hook registration mechanism.
_post_upgrade_hook = None

_active_timer = None
_grant_timer = None
GRANT_RETRY_SECS = 60

# One pipeline phase of an action runs at a time. Each phase arms a resume
# timer, and an operator (or a test loop) may call execute_action meanwhile;
# without this guard two executors run the same phase concurrently — the second
# UPGRADE step then finds the chunk store the first one already cleared. The
# claim is in main memory only (a trapped phase must not wedge the action
# forever), and it expires so a lost reply cannot either. Each claim carries a
# token and is renewed after every await; a run whose claim expired and passed
# to another run stops at its next await and saves nothing (see _claimed_gen).
_inflight: dict[str, tuple] = {}  # action id -> (claim ends at ns, token)
_inflight_seq = [0]
INFLIGHT_TTL_NS = 5 * 60 * 1_000_000_000


def _caller() -> str:
    return ic.caller().to_str()


def _now() -> int:
    return int(ic.time())


def _ok(**kw) -> text:
    return json.dumps({"ok": True, **kw})


def _err(msg: str) -> text:
    return json.dumps({"ok": False, "error": msg})


def _cfg_int(key: str, default: int) -> int:
    raw = _config.get(key)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _save_action(record: dict) -> None:
    track(record, _order, _open, _config)
    _actions.insert(record["action_id"], encode_record(record))
    _store_summary(record)


def _file_action(record: dict) -> str:
    """Store a new action; "" once stored, else why its record leaves too little room to run in."""
    need = record_bytes(record)
    if record.get("action_type") == ACTION_TYPE_RELEASE:
        need += staged_bundle_bytes(record["payload"])
    if need > FILED_RECORD_MAX:
        return (f"the proposal is too large to run: it needs about {need} bytes, "
                f"at most {FILED_RECORD_MAX} (fewer targets, members or bundle files)")
    _save_action(record)
    return ""


def _store_summary(record: dict) -> None:
    _summary.insert(record["action_id"], encode_summary(record))  # it always fits its slot


def _load_action(action_id: str) -> dict | None:
    raw = _actions.get(action_id)
    if raw is None:
        return None
    return decode_record(raw)


def _expire_if_stale(record: dict) -> bool:
    """Mark a PENDING/APPROVED action older than action_expiry_days EXPIRED."""
    days = _cfg_int("action_expiry_days", DEFAULT_ACTION_EXPIRY_DAYS)
    if not action_expired(record, days, _now()):
        return False
    record["status"] = STATUS_EXPIRED
    append_phase_log(record, phase_entry("EXPIRY", _now(), "expired", f"not started within {days} days"))
    _save_action(record)
    return True


def _active_action_id() -> str | None:
    for aid in open_ids(_open):
        rec = _load_action(aid)
        if rec and is_non_terminal(rec.get("status", "")) and not _expire_if_stale(rec):
            return aid
    return None


def _new_action_id(params: dict) -> str:
    """The proposer's ``action_id``, or one made from this canister's id, the time and a counter kept in stable memory,
    hashed: unique, and needing no randomness, which a canister does not have in the first messages after an install
    or an upgrade. It is not secret: every method that acts on an action checks who calls it."""
    action_id = str(params.get("action_id") or "").strip()
    if not action_id:
        n = int(_config.get("action_id_counter") or 0) + 1
        _config.insert("action_id_counter", str(n))
        h = hashlib.sha256(f"{ic.id().to_str()}|{ic.time()}|{n}".encode()).hexdigest()
        action_id = f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    if len(action_id) > 128:
        raise ValueError("action_id is longer than 128 characters")
    if _actions.contains_key(action_id):
        raise ValueError(f"action_id already used: {action_id}")
    return action_id


def _public_read() -> bool:
    return _config.get("public_read") == "1"


@inspect_message
def inspect_message_() -> void:
    """Take an ingress call only from someone the Baton's methods answer, with an argument they take
    (auth.ingress_refusal); every method checks its caller again."""
    if not ingress_refusal(_caller(), ic.method_name(), ic.arg_data_raw_size(), _config, _commanders,
                           ic.is_controller(ic.caller()), _public_read()):
        ic.accept_message()


def _reader_refusal() -> text | None:
    """With public_read off (the default) the baton's state — commanders,
    managed canisters, config, actions — is readable only by its commanders,
    the top commander, the ``readers`` it names and the baton's controllers."""
    if _public_read() or _named_reader():
        return None
    return _err("unauthorized: this baton is readable by its commanders and controllers only")


def _named_reader() -> bool:
    """The caller reads the baton as one it names: its top commander, a commander, a reader, or a controller."""
    caller = _caller()
    if caller == (_config.get("top_commander") or "") or _commanders.contains_key(caller):
        return True
    if caller in config_readers(_config):
        return True
    return bool(ic.is_controller(ic.caller()))


# What list_snapshots answers callers who may read only because public_read is on: each canister's listing is asked
# of the IC at most once a minute for all of them (in main memory: an upgrade starts it afresh).
PUBLIC_SNAPSHOTS_TTL_NS = 60 * 1_000_000_000
_public_snapshots: dict[str, tuple] = {}  # canister id -> (listed at ns, snapshots or None, error)


def _persist_config_defaults() -> None:
    if _config.get("bake_window_seconds") is None:
        _config.insert("bake_window_seconds", str(DEFAULT_BAKE_WINDOW_SECONDS))
    if _config.get("accelerant_days") is None:
        _config.insert("accelerant_days", str(DEFAULT_ACCELERANT_DAYS))
    if _config.get("action_expiry_days") is None:
        _config.insert("action_expiry_days", str(DEFAULT_ACTION_EXPIRY_DAYS))
    if _config.get("install_cycles_buffer") is None:
        _config.insert("install_cycles_buffer", str(DEFAULT_INSTALL_CYCLES_BUFFER))
    if _config.get("upgrade_approval_policy") is None:
        _config.insert(
            "upgrade_approval_policy",
            json.dumps(DEFAULT_UPGRADE_APPROVAL_POLICY, separators=(",", ":")),
        )
    if _config.get("test_hooks") != "1" and _config.contains_key("test_trap"):
        _config.remove("test_trap")


def _arm_resume_timer(action_id: str, delay_secs: int = 0) -> None:
    global _active_timer
    secs = min(max(0, int(delay_secs)), MAX_TIMER_DELAY_SECONDS)  # a longer wait is armed again when this one ends

    def _tick():
        # The callback itself must be the generator: returning a generator
        # object from a plain function leaves it undriven and the tick is a no-op.
        try:
            reply = yield from _execute_action_gen(action_id)
            _log.info(f"resume {action_id}: {str(reply)[:200]}")
        except Exception as exc:  # pragma: no cover - defensive
            _log.error(f"resume {action_id} failed: {exc}")

    # One pending resume at a time: a phase driven by an external call would
    # otherwise arm a second timer next to the one the previous phase armed.
    if _active_timer is not None:
        try:
            ic.clear_timer(_active_timer)
        except Exception:  # pragma: no cover - already fired or cleared
            pass
    _active_timer = ic.set_timer(Duration(secs), _tick)


def _phase_begin(action_id: str) -> int:
    """Claim the action for one phase: the claim's token, or 0 when another executor holds it."""
    now = _now()
    held = _inflight.get(action_id)
    if held is not None and held[0] > now:
        return 0
    _inflight_seq[0] += 1
    token = _inflight_seq[0]
    _inflight[action_id] = (now + INFLIGHT_TTL_NS, token)
    return token


def _phase_end(action_id: str, token: int) -> None:
    """Release this run's claim; a claim another run has taken since stays."""
    held = _inflight.get(action_id)
    if held is not None and held[1] == token:
        _inflight.pop(action_id, None)


def _claimed_gen(action_id: str, token: int, steps) -> Async[text]:
    """Drive ``steps`` while this run holds the action. After every await the
    claim is renewed; if it was taken by another run meanwhile, this run ends
    there, before it writes anything, and the other run's record stands."""
    reply = None
    while True:
        try:
            call = steps.send(reply)
        except StopIteration as done:
            return done.value
        reply = yield call
        held = _inflight.get(action_id)
        if held is None or held[1] != token:
            steps.close()
            return _err(f"action {action_id}: another run took this step over; its result stands")
        _inflight[action_id] = (_now() + INFLIGHT_TTL_NS, token)


def _execute_action_gen(action_id: str) -> Async[text]:
    record = _load_action(action_id)
    if record is None:
        return _err(f"unknown action: {action_id}")

    if _expire_if_stale(record):
        return _err(f"action {action_id} expired before it started")

    if record.get("status") in (STATUS_PENDING,):
        return _err("action not approved")

    if is_terminal(record.get("status", "")):
        return _ok(action_id=action_id, status=record["status"])

    token = _phase_begin(action_id)
    if not token:
        return _err(f"action {action_id} is already in progress")
    try:
        return (yield from _claimed_gen(action_id, token, _run_phase_gen(action_id, record)))
    finally:
        _phase_end(action_id, token)


def _run_phase_gen(action_id: str, record: dict) -> Async[text]:
    """Drive exactly one pipeline phase of a non-terminal action (caller holds the guard)."""
    action_type = record.get("action_type") or ACTION_TYPE_MANAGED_UPGRADE
    if action_type == ACTION_TYPE_ASSET_PROVISION:
        return (yield from _execute_asset_provision_gen(action_id, record))
    if action_type == ACTION_TYPE_RELEASE:
        return (yield from _execute_release_gen(action_id, record))
    if action_type == ACTION_TYPE_SNAPSHOT_RESTORE:
        return (yield from _execute_restore_gen(action_id, record))
    if action_type == ACTION_TYPE_CONTROLLER_GRANT:
        return (yield from _execute_controller_grant_gen(action_id, record))

    status = record.get("status", "")
    if status == STATUS_APPROVED:
        status = STATUS_PRE_FLIGHT

    cycles_buffer = _cfg_int("install_cycles_buffer", DEFAULT_INSTALL_CYCLES_BUFFER)
    config_bake_window = _cfg_int("bake_window_seconds", DEFAULT_BAKE_WINDOW_SECONDS)
    bake_window = action_bake_window_seconds(record, config_bake_window)

    try:
        if status == STATUS_PRE_FLIGHT:
            record["status"] = STATUS_PRE_FLIGHT
            _save_action(record)
            ok, detail = yield from phase_pre_flight_gen(record, cycles_buffer=cycles_buffer)
            if not ok:
                record["status"] = STATUS_REJECTED_PREFLIGHT
                _save_action(record)
                return _err(detail)
            record["status"] = STATUS_STOPPING
            _save_action(record)
            _arm_resume_timer(action_id, 0)
            return _ok(action_id=action_id, status=STATUS_STOPPING)

        if status == STATUS_STOPPING:
            ok, stopped, detail = yield from phase_stop_gen(record)
            if not ok:
                problems = yield from restart_canisters_gen(stopped)
                record["status"] = yield from rollback_outcome_gen(record, STATUS_FAILED_STOP, problems)
                _save_action(record)
                return _err(detail)
            record["status"] = STATUS_SNAPSHOTTING
            _save_action(record)
            _arm_resume_timer(action_id, 0)
            return _ok(action_id=action_id, status=STATUS_SNAPSHOTTING)

        if status == STATUS_SNAPSHOTTING:
            ok, detail = yield from phase_snapshot_gen(record)
            if not ok:
                problems = yield from restart_canisters_gen(record["affected_canisters"])
                record["status"] = yield from rollback_outcome_gen(record, STATUS_FAILED_SNAPSHOT, problems)
                _save_action(record)
                return _err(detail)
            record["status"] = STATUS_UPGRADING
            record["upgrade_index"] = int(record.get("upgrade_index") or 0)
            _save_action(record)
            _arm_resume_timer(action_id, 0)
            return _ok(action_id=action_id, status=STATUS_UPGRADING)

        if status == STATUS_UPGRADING:
            check_test_trap(_config, STATUS_UPGRADING, int(record.get("upgrade_index") or 0))
            upgraded_count = int(record.get("upgrade_index") or 0)
            missing = unsnapshotted(record, upgraded_count)
            if missing:  # a member is upgraded only with a snapshot to go back to
                result, detail = "failed", f"no snapshot of {', '.join(missing)}: not upgraded"
                append_phase_log(record, phase_entry("UPGRADE", _now(), "failed", detail))
            else:
                result, detail = yield from phase_upgrade_step_gen(record, _config)
            _save_action(record)
            if result == "failed":
                upgraded_count = int(record.get("upgrade_index") or 0)
                # The member whose install failed may have taken the new module all the same (an answer can be lost):
                # it goes back too, unless the action never touched it for want of a snapshot.
                touched = min(upgraded_count + (0 if missing else 1), len(record["payload"]["targets"]))
                problems = yield from revert_upgraded_gen(record, touched)
                problems += yield from restart_canisters_gen(record["affected_canisters"])
                undone = STATUS_FAILED_SNAPSHOT if missing and not upgraded_count else STATUS_REVERTED_PARTIAL_FAILURE
                record["status"] = yield from rollback_outcome_gen(record, undone, problems)
                _save_action(record)
                return _err(detail)
            if result == "done":
                record["status"] = STATUS_STARTING
                _save_action(record)
                _arm_resume_timer(action_id, 0)
                return _ok(action_id=action_id, status=STATUS_STARTING)
            _arm_resume_timer(action_id, 0)
            return _ok(
                action_id=action_id,
                status=STATUS_UPGRADING,
                upgrade_index=int(record.get("upgrade_index") or 0),
            )

        if status == STATUS_STARTING:
            ok, detail = yield from phase_start_gen(record)
            if not ok:
                problems = yield from full_revert_and_restart_gen(record)
                record["status"] = yield from rollback_outcome_gen(record, STATUS_REVERTED_PARTIAL_FAILURE, problems)
                _save_action(record)
                return _err(detail)
            record["status"] = STATUS_VERIFYING
            _save_action(record)
            _arm_resume_timer(action_id, 0)
            return _ok(action_id=action_id, status=STATUS_VERIFYING)

        if status == STATUS_VERIFYING:
            ok, detail = yield from phase_verify_gen(record)
            if not ok:
                problems = yield from full_revert_and_restart_gen(record)
                record["status"] = yield from rollback_outcome_gen(record, STATUS_REVERTED_FAILED_VERIFY, problems)
                _save_action(record)
                return _err(detail)
            record["status"] = STATUS_FINALIZING
            record["bake_window_seconds"] = bake_window
            record["bake_until"] = _now() + bake_window * 1_000_000_000
            _save_action(record)
            delay = bake_window
            _arm_resume_timer(action_id, delay)
            return _ok(action_id=action_id, status=STATUS_FINALIZING, bake_until=record["bake_until"])

        if status == STATUS_FINALIZING:
            bake_until = int(record.get("bake_until") or 0)
            stored_bake = record.get("bake_window_seconds")
            effective_bake = int(stored_bake) if stored_bake is not None else bake_window
            if effective_bake > 0 and _now() < bake_until:
                delay = max(1, (bake_until - _now()) // 1_000_000_000)
                _arm_resume_timer(action_id, delay)
                return _ok(action_id=action_id, status=STATUS_FINALIZING, waiting=True)
            ok, _ = finalize_hook_log(record, _post_upgrade_hook)
            if not ok:
                problems = yield from full_revert_and_restart_gen(record)
                record["status"] = yield from rollback_outcome_gen(record, STATUS_REVERTED_FAILED_VERIFY, problems)
                _save_action(record)
                return _err("post-upgrade validation hook failed")
            yield from _keep_newest_snapshots_gen(record, record["affected_canisters"], record.get("snapshot_refs"))
            record["status"] = STATUS_COMPLETE
            _save_action(record)
            return _ok(action_id=action_id, status=STATUS_COMPLETE)

        return _err(f"unexpected status: {status}")
    except Exception as exc:
        _log.error(f"execute_action error: {exc}")
        return _err(f"{exc} :: {traceback.format_exc()[-400:]}")


def _execute_asset_provision_gen(action_id: str, record: dict) -> Async[text]:
    """Asset-provision pipeline: APPROVED → PROVISIONING (batched, self-pumping) → COMPLETE."""
    status = record.get("status", "")
    if status == STATUS_APPROVED:
        record["status"] = STATUS_PROVISIONING
        _save_action(record)
        status = STATUS_PROVISIONING
    if status != STATUS_PROVISIONING:
        return _err(f"unexpected status: {status}")

    try:
        result, detail = yield from asset_provision_step_gen(_config, record)
    except Exception as exc:
        _log.error(f"asset provision error: {exc}")
        record["status"] = STATUS_FAILED_PROVISION
        _save_action(record)
        return _err(f"{exc} :: {traceback.format_exc()[-400:]}")

    if result == "done":
        record["status"] = STATUS_COMPLETE
        _save_action(record)
        return _ok(action_id=action_id, status=STATUS_COMPLETE)

    _save_action(record)
    # Self-pump the remaining batches so callers need not poll execute_action.
    _arm_resume_timer(action_id, 0)
    state = record.get("provision") or {}
    return _ok(
        action_id=action_id,
        status=STATUS_PROVISIONING,
        target_index=int(state.get("target_index") or 0),
        file_index=int(state.get("file_index") or 0),
    )


RELEASE_OUTCOME_STATUS = {
    "rejected": STATUS_REJECTED_PREFLIGHT,
    "abandoned": STATUS_FAILED_STAGING,
    "rolled_back": STATUS_ROLLED_BACK,
    "needs_attention": STATUS_NEEDS_ATTENTION,
}


def _execute_release_gen(action_id: str, record: dict) -> Async[text]:
    """One step of a stand release; re-arms itself until the release ends."""
    rel = record["release_state"]
    not_before = int(record["payload"].get("not_before") or 0)
    if record.get("status") == STATUS_APPROVED and not_before > _now():
        _arm_resume_timer(action_id, max(1, (not_before - _now()) // 1_000_000_000))
        return _ok(action_id=action_id, status=STATUS_APPROVED, scheduled_at=not_before)
    try:
        result = yield from release_step_gen(_config, record)
    except Exception as exc:
        _log.error(f"release {action_id} error: {exc}")
        return _err(f"{exc} :: {traceback.format_exc()[-400:]}")
    if result == "failed":
        record["status"] = RELEASE_OUTCOME_STATUS[rel["outcome"]]
        _save_action(record)
        return _err(record.get("release_error") or "release failed")
    if result == "done":
        _remember_snapshots(record, rel.get("snapshots"))
        for ids in (rel.get("pruned") or {}).values():
            _forget_snapshots(ids)
        record["status"] = STATUS_COMPLETE
        _save_action(record)
        return _ok(action_id=action_id, status=STATUS_COMPLETE)
    record["status"] = current_status(rel)
    _save_action(record)
    delay = 0
    if result == "wait":
        delay = max(1, (int(rel["wait_until"]) - _now()) // 1_000_000_000)
    _arm_resume_timer(action_id, delay)
    return _ok(action_id=action_id, status=record["status"], step=int(rel["cursor"]), steps=len(rel["plan"]))


def _snapshot_label(record: dict) -> str:
    if record.get("action_type") == ACTION_TYPE_RELEASE:
        return f"before {record.get('release_label') or 'a release'}"
    if record.get("action_type") == ACTION_TYPE_SNAPSHOT_RESTORE:
        label = record["payload"].get("label")
        return f"before {label}" if label else "before restoring snapshots"
    targets = (record.get("payload") or {}).get("targets") or []
    names = sorted({(t.get("registry_path") or "").rsplit("/", 1)[-1].removesuffix(".gz").removesuffix(".wasm")
                    for t in targets} - {""})
    return f"before upgrading to {', '.join(names)}" if names else "before an upgrade"


SNAPSHOT_ORIGIN_MAX = 1024  # the size of an entry of _snapshot_origins


def snapshot_origin(cid: str, action_id: str, action_type: str, label: str) -> str:
    """The entry of _snapshot_origins for a snapshot: its label is cut so that the entry fits, also for an action
    whose texts were not bounded when it was filed."""
    def entry(text):
        return json.dumps({"canister_id": cid, "action_id": action_id, "action_type": action_type, "label": text})

    if len(entry(label).encode()) <= SNAPSHOT_ORIGIN_MAX:
        return entry(label)
    kept, longest = 0, len(label)  # the longest start of the label that fits, with "…" after it
    while kept < longest:
        middle = (kept + longest + 1) // 2
        if len(entry(label[:middle] + "…").encode()) <= SNAPSHOT_ORIGIN_MAX:
            kept = middle
        else:
            longest = middle - 1
    return entry(label[:kept] + "…")


def _remember_snapshots(record: dict, refs: dict | None) -> None:
    label = _snapshot_label(record)
    for cid, snap in (refs or {}).items():
        if snap:
            _snapshot_origins.insert(snap, snapshot_origin(
                cid, record["action_id"], record.get("action_type") or ACTION_TYPE_MANAGED_UPGRADE, label))


def _forget_snapshots(ids) -> None:
    for snap in ids or []:
        if _snapshot_origins.contains_key(snap):
            _snapshot_origins.remove(snap)


def _keep_newest_snapshots_gen(record: dict, canister_ids: list[str], refs: dict | None) -> Async[None]:
    """After a successful action: remember what it took, keep each canister's newest N."""
    from basilisk.canisters.management import management_canister

    _remember_snapshots(record, refs)
    keep = snapshots_keep(record.get("payload"), _config)
    deleted = 0
    for cid in canister_ids:
        try:
            ids = yield from prune_snapshots_gen(management_canister, cid, keep)
        except Exception as exc:
            append_phase_log(record, phase_entry("FINALIZE", _now(), "failed", f"{cid}: could not prune its snapshots: {exc}"))
            continue
        _forget_snapshots(ids)
        deleted += len(ids)
    append_phase_log(record, phase_entry(
        "FINALIZE", _now(), "ok",
        f"each canister keeps its newest {keep} snapshot{'s' * (keep != 1)}{f' ({deleted} older deleted)' if deleted else ''}",
    ))


def _execute_restore_gen(action_id: str, record: dict) -> Async[text]:
    """A snapshot restore runs in one go once approved. One found RESTORING was
    interrupted part-way; it is not re-run blindly."""
    from basilisk.canisters.management import management_canister

    if record.get("status") == STATUS_RESTORING:
        record["status"] = STATUS_NEEDS_ATTENTION
        append_phase_log(record, phase_entry("RESTORE", _now(), "failed", "interrupted; check the canisters"))
        _save_action(record)
        return _err("restore was interrupted")
    if record.get("status") != STATUS_APPROVED:
        return _err(f"unexpected status: {record.get('status')}")
    record["status"] = STATUS_RESTORING
    _save_action(record)

    def log(phase, detail, result="ok"):
        append_phase_log(record, phase_entry(phase, _now(), result, detail))

    outcome = yield from restore_gen(management_canister, record, log)
    if outcome == "done":
        yield from _keep_newest_snapshots_gen(record, record["affected_canisters"], record.get("snapshot_refs"))
        record["status"] = STATUS_COMPLETE
    else:
        record["status"] = STATUS_ROLLED_BACK if outcome == "undone" else STATUS_NEEDS_ATTENTION
    _save_action(record)
    if outcome == "done":
        return _ok(action_id=action_id, status=STATUS_COMPLETE)
    return _err("; ".join(record.get("problems") or []) or "restore failed")


def _arm_grant_timer() -> None:
    """One timer for the soonest grant expiry; a due grant whose removal failed is retried a minute on."""
    global _grant_timer
    if _grant_timer is not None:
        try:
            ic.clear_timer(_grant_timer)
        except Exception:  # pragma: no cover - already fired or cleared
            pass
        _grant_timer = None
    due = next_due(list_grants(_grants))
    if due is None:
        return
    secs = (due - _now()) // 1_000_000_000

    def _tick():
        from basilisk.canisters.management import management_canister

        global _grant_timer
        _grant_timer = None
        try:
            done = yield from expire_gen(management_canister, _grants, _now())
            for g, result, detail in done:
                rec = _load_action(g["action_id"])
                if rec is not None:
                    append_phase_log(rec, phase_entry("EXPIRE", _now(), result, detail))
                    _save_action(rec)
                _log.info(detail)
        except Exception as exc:  # pragma: no cover - defensive
            _log.error(f"grant expiry failed: {exc}")
        _arm_grant_timer()

    _grant_timer = ic.set_timer(Duration(secs if secs >= 0 else GRANT_RETRY_SECS), _tick)


def _execute_controller_grant_gen(action_id: str, record: dict) -> Async[text]:
    """A controller grant runs in one go once approved; re-running it is harmless."""
    from basilisk.canisters.management import management_canister

    if record.get("status") != STATUS_APPROVED:
        return _err(f"unexpected status: {record.get('status')}")
    if not controller_grants_enabled(_config):
        # Turned off since it was filed: nothing may be granted, nothing is left waiting.
        record["problems"] = ["controller grants are not enabled on this baton"]
        record["status"] = STATUS_NEEDS_ATTENTION
        _save_action(record)
        return _err(record["problems"][0])

    def log(phase, detail, result="ok"):
        append_phase_log(record, phase_entry(phase, _now(), result, detail))

    problems = yield from apply_grant_gen(management_canister, _grants, record["payload"], action_id, log)
    _arm_grant_timer()
    record["problems"] = kept_problems(problems)
    record["status"] = STATUS_NEEDS_ATTENTION if problems else STATUS_COMPLETE
    _save_action(record)
    if problems:
        return _err("; ".join(problems))
    return _ok(action_id=action_id, status=STATUS_COMPLETE)


def _scan_and_resume() -> None:
    for aid in open_ids(_open):
        rec = _load_action(aid)
        if rec and is_non_terminal(rec.get("status", "")):
            if rec.get("status") == STATUS_FINALIZING:
                bake_until = int(rec.get("bake_until") or 0)
                delay = max(0, (bake_until - _now()) // 1_000_000_000)
                _arm_resume_timer(aid, delay)
            else:
                _arm_resume_timer(aid, 0)
            return


class InitArgs(Record):
    top_commander: Principal
    # Integration tests only: enables set_test_trap. Fixed at install.
    test_hooks: Opt[bool]


@init
def init_(args: InitArgs) -> void:
    top = args["top_commander"].to_str() if isinstance(args, dict) else args.top_commander.to_str()
    hooks = args.get("test_hooks") if isinstance(args, dict) else getattr(args, "test_hooks", None)
    refuse_anonymous(top, "the top commander")  # the install fails; an upgrade reads no argument
    _config.insert("top_commander", top)
    if hooks is True:
        _config.insert("test_hooks", "1")
    _persist_config_defaults()
    _log.info(f"baton initialized; top_commander={top}{' (test hooks on)' if hooks is True else ''}")


def _index_actions() -> None:
    """Once, on the upgrade to 2.2.0: give the records filed before it their seq and index entries."""
    if _config.get("action_index") == "1":
        return
    stamps = sorted((int((_load_action(aid) or {}).get("proposed_at") or 0), aid) for aid in _actions.keys())
    for _, aid in stamps:
        rec = _load_action(aid)
        if rec and not rec.get("seq"):
            _save_action(rec)
    _config.insert("action_index", "1")


def _index_summaries() -> None:
    """Once, on the upgrade to 2.3.0: a summary for every record filed before it."""
    if _config.get("action_summaries") == "1":
        return
    for aid in _actions.keys():
        if not _summary.contains_key(aid):
            rec = _load_action(aid)
            if rec:
                _store_summary(rec)
    _config.insert("action_summaries", "1")


@post_upgrade
def post_upgrade_() -> void:
    _persist_config_defaults()
    _index_actions()
    _index_summaries()
    _scan_and_resume()
    _arm_grant_timer()
    _log.info("baton post_upgrade: resumed non-terminal actions if any")


@update
def set_commander_policy(policy_json: text) -> text:
    """Top commander only — standing policy for delegate onboarding."""
    try:
        require_top_commander(_caller(), _config)
        policy = parse_policy(policy_json)
        if policy is None:
            if _config.contains_key("commander_policy"):
                _config.remove("commander_policy")
            return _ok(cleared=True)
        validate_policy(policy)
        _config.insert("commander_policy", json.dumps(policy, separators=(",", ":")))
        return _ok(policy=policy)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@query
def get_commander_policy() -> text:
    refusal = _reader_refusal()
    if refusal:
        return refusal
    raw = _config.get("commander_policy")
    if raw is None:
        return json.dumps(None)
    return raw


@update
def add_commander_via_policy(args: text) -> text:
    """Delegate onboarding under standing policy. JSON: {principal, capabilities}."""
    try:
        caller = _caller()
        policy = parse_policy(_config.get("commander_policy"))
        if policy is None or find_delegate(caller, policy) is None:  # before the argument is read; one answer for both
            return _err("caller not in commander policy delegates")
        if len(args) > INGRESS_ARG_MAX:
            return _err(f"add_commander_via_policy takes at most {INGRESS_ARG_MAX} characters")
        params = json.loads(args)
        principal = params["principal"].strip()
        caps = params.get("capabilities") or []
        policy_allows_add(caller, principal, caps, policy)
        apply_add_commander(_commanders, principal, caps, get_top_commander(_config))
        return _ok(principal=principal, capabilities=caps, via="policy")
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def set_test_trap(args: text) -> text:
    """Top commander only — integration-test hook. JSON: {phase, after_index, message?} or null.
    Refused unless the baton was installed with ``test_hooks = opt true``."""
    try:
        require_top_commander(_caller(), _config)
        if _config.get("test_hooks") != "1":
            return _err("test hooks are off (install the baton with test_hooks = opt true)")
        if args.strip() in ("", "null"):
            if _config.contains_key("test_trap"):
                _config.remove("test_trap")
            return _ok(cleared=True)
        params = json.loads(args)
        if params is None:
            if _config.contains_key("test_trap"):
                _config.remove("test_trap")
            return _ok(cleared=True)
        _config.insert("test_trap", json.dumps(params, separators=(",", ":")))
        return _ok(trap=params)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def add_commander(args: text) -> text:
    """Top commander only. JSON: {principal, capabilities: [str], weight?: int}.

    ``weight`` (default 1) is what this commander's approval counts for against
    the policy threshold: an orchestra multisig with weight 2 passes a 2-of
    policy alone, while two weight-1 commanders must agree."""
    try:
        caller = _caller()
        require_top_commander(caller, _config)  # before the argument is read
        if len(args) > INGRESS_ARG_MAX:
            return _err(f"add_commander takes at most {INGRESS_ARG_MAX} characters")
        params = json.loads(args)
        principal = params["principal"].strip()
        refuse_anonymous(principal, "a commander")
        caps = params.get("capabilities") or []
        for c in caps:
            if c not in ALL_CAPABILITIES:
                return _err(f"unknown capability: {c}")
        weight = int(params.get("weight", 1))
        if weight < 1:
            return _err("weight must be a positive integer")
        _commanders.insert(principal, encode_record(new_commander(principal, caps, weight)))
        return _ok(principal=principal, capabilities=caps, weight=weight)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def remove_commander(principal: text) -> text:
    try:
        require_top_commander(_caller(), _config)
        principal = principal.strip()
        if _commanders.contains_key(principal):
            _commanders.remove(principal)
        return _ok(removed=principal)
    except AuthError as e:
        return _err(str(e))


@query
def list_commanders() -> text:
    refusal = _reader_refusal()
    if refusal:
        return refusal
    out = []
    for key in _commanders.keys():
        raw = _commanders.get(key)
        if raw:
            out.append(decode_record(raw))
    return json.dumps(out)


@update
def add_managed_canister(canister_id: text) -> text:
    """Register a canister this Baton controls.

    Requires ``manage_managed_canisters`` (top commander always allowed).
    """
    try:
        require_capability(_caller(), CAP_MANAGE_MANAGED, _commanders, _config)
        cid = canister_id.strip()
        _managed.insert(cid, "1")
        return _ok(canister_id=cid)
    except AuthError as e:
        return _err(str(e))


@update
def remove_managed_canister(canister_id: text) -> text:
    try:
        require_capability(_caller(), CAP_MANAGE_MANAGED, _commanders, _config)
        cid = canister_id.strip()
        if _managed.contains_key(cid):
            _managed.remove(cid)
        return _ok(removed=cid)
    except AuthError as e:
        return _err(str(e))


@query
def list_managed_canisters() -> text:
    refusal = _reader_refusal()
    if refusal:
        return refusal
    return json.dumps(sorted(_managed.keys()))


@update
def set_config(args: text) -> text:
    """Top commander only. JSON: {bake_window_seconds?, accelerant_days?, action_expiry_days?,
    install_cycles_buffer?, snapshots_keep?, wasm_store_canister_id?, upgrade_approval_policy?,
    controller_grants?, controller_grant_approval_policy?, public_read?, readers?}.

    ``controller_grants`` (bool, default off) lets ``propose_controller_grant`` file
    anything: leave it off wherever production canisters are managed.
    ``controller_grant_approval_policy`` is the policy those actions need.

    ``wasm_store_canister_id`` is Casals' `casals-store` certified-assets store,
    the source of every WASM / bundle Baton installs. ``snapshots_keep`` is how
    many snapshots each managed canister keeps when a proposal does not say.
    ``public_read`` (bool) lets anyone read the baton's state; ``readers``
    (principals, replacing the list) lets those read it while it is private."""
    try:
        require_top_commander(_caller(), _config)
        params = json.loads(args)
        for key in ("bake_window_seconds", "accelerant_days", "action_expiry_days", "install_cycles_buffer"):
            if key in params:
                value = int(params[key])
                if value < 0:
                    return _err(f"{key} must be non-negative")
                if key == "bake_window_seconds" and value > MAX_BAKE_WINDOW_SECONDS:
                    return _err(f"bake_window_seconds is at most {MAX_BAKE_WINDOW_SECONDS} (30 days)")
                _config.insert(key, str(value))
        if "snapshots_keep" in params:
            _config.insert("snapshots_keep", str(parse_snapshots_keep(params["snapshots_keep"])))
        if "public_read" in params:
            if not isinstance(params["public_read"], bool):
                return _err("public_read must be true or false")
            _config.insert("public_read", "1" if params["public_read"] else "0")
        if "controller_grants" in params:
            if not isinstance(params["controller_grants"], bool):
                return _err("controller_grants must be true or false")
            _config.insert("controller_grants", "1" if params["controller_grants"] else "0")
        if "readers" in params:
            try:
                readers = parse_readers(params["readers"])
            except ValueError as e:
                return _err(str(e))
            _config.insert("readers", json.dumps(readers))
        if "upgrade_approval_policy" in params:
            policy = parse_approval_policy(params["upgrade_approval_policy"])
            _config.insert(
                "upgrade_approval_policy",
                json.dumps(policy, separators=(",", ":")),
            )
        if "controller_grant_approval_policy" in params:
            policy = parse_approval_policy(
                params["controller_grant_approval_policy"], DEFAULT_CONTROLLER_GRANT_APPROVAL_POLICY)
            _config.insert("controller_grant_approval_policy", json.dumps(policy, separators=(",", ":")))
        if "wasm_store_canister_id" in params:
            val = (params.get("wasm_store_canister_id") or "").strip()
            if val:
                _config.insert("wasm_store_canister_id", val)
            elif _config.contains_key("wasm_store_canister_id"):
                _config.remove("wasm_store_canister_id")
        return _ok(config={k: _config.get(k) for k in _config.keys()})
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@query
def get_config() -> text:
    refusal = _reader_refusal()
    if refusal:
        return refusal
    policy_raw = _config.get("upgrade_approval_policy")
    try:
        approval_policy = parse_approval_policy(policy_raw)
    except AuthError:
        approval_policy = dict(DEFAULT_UPGRADE_APPROVAL_POLICY)
    return json.dumps({
        "version": BATON_VERSION,
        "top_commander": _config.get("top_commander"),
        "bake_window_seconds": _cfg_int("bake_window_seconds", DEFAULT_BAKE_WINDOW_SECONDS),
        "accelerant_days": _cfg_int("accelerant_days", DEFAULT_ACCELERANT_DAYS),
        "action_expiry_days": _cfg_int("action_expiry_days", DEFAULT_ACTION_EXPIRY_DAYS),
        "install_cycles_buffer": _cfg_int("install_cycles_buffer", DEFAULT_INSTALL_CYCLES_BUFFER),
        "snapshots_keep": snapshots_keep(None, _config),
        "wasm_store_canister_id": _config.get("wasm_store_canister_id"),
        "upgrade_approval_policy": approval_policy,
        "controller_grants": controller_grants_enabled(_config),
        "controller_grant_approval_policy": configured_approval_policy(
            {"action_type": ACTION_TYPE_CONTROLLER_GRANT}, _config),
        "public_read": _public_read(),
        "readers": config_readers(_config),
        "test_hooks": _config.get("test_hooks") == "1",
    })


@update
def propose_managed_upgrade(args: text) -> text:
    """Requires propose:managed_upgrade. JSON: {affected_canisters, payload}."""
    try:
        caller = _caller()
        require_capability(caller, CAP_PROPOSE, _commanders, _config)
        if _active_action_id():
            return _err("another action is in progress")

        params = json.loads(args)
        affected = [c.strip() for c in params["affected_canisters"]]
        payload = params["payload"]
        validate_targets_in_managed(affected, _managed)
        validate_payload_targets(payload, affected)
        effective_approval_policy({"payload": payload}, _config)

        action_id = _new_action_id(params)
        record = new_action_record(
            action_id=action_id,
            proposed_by=caller,
            proposed_at=_now(),
            affected_canisters=affected,
            payload=payload,
        )
        refused = _file_action(record)
        if refused:
            return _err(refused)
        return _ok(action_id=action_id, status=STATUS_PENDING)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def propose_asset_provision(args: text) -> Async[text]:
    """Requires propose:managed_upgrade. JSON: {affected_canisters, payload}.

    payload.targets: [{canister_id, bundle_namespace, manifest?, extra_files?, grant_commit?}].
    A target without ``manifest`` ({path: sha256}) gets the store's current
    hashes for its bundle; execution ships exactly those files. Approval flows
    through the same policy as managed upgrades (the configured
    upgrade_approval_policy, or a stricter per-payload approval_policy).
    """
    try:
        caller = _caller()
        require_capability(caller, CAP_PROPOSE, _commanders, _config)
        if _active_action_id():
            return _err("another action is in progress")

        params = json.loads(args)
        affected = [c.strip() for c in params["affected_canisters"]]
        payload = params["payload"]
        validate_targets_in_managed(affected, _managed)
        validate_asset_payload(payload, affected)
        refuse_not_before(payload, "an asset provision")
        effective_approval_policy({"payload": payload}, _config)
        action_id = _new_action_id(params)
        yield from pin_manifests_gen(_config, payload)
        if _active_action_id() or _actions.contains_key(action_id):
            return _err("another action was filed meanwhile")

        record = new_action_record(
            action_id=action_id,
            proposed_by=caller,
            proposed_at=_now(),
            affected_canisters=affected,
            payload=payload,
            action_type=ACTION_TYPE_ASSET_PROVISION,
        )
        refused = _file_action(record)
        if refused:
            return _err(refused)
        return _ok(action_id=action_id, status=STATUS_PENDING, action_type=ACTION_TYPE_ASSET_PROVISION)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def propose_release(args: text) -> Async[text]:
    """Requires propose:managed_upgrade. JSON: {payload, action_id?}.

    payload: {release: {label, ...}, members: [{role, canister_id, kind,
    expected_module_hash, wasm?, bundle?, checks?}], maintenance: {wasm,
    message?, title?, duration_seconds?, copy_paths?}, not_before?,
    bake_window_seconds?, approval_policy?}. Every member moves in lockstep
    (see release.py). A bundle without ``manifest`` is pinned to the store's
    current hashes now, so approvers approve fixed content."""
    try:
        caller = _caller()
        require_capability(caller, CAP_PROPOSE, _commanders, _config)
        if _active_action_id():
            return _err("another action is in progress")
        params = json.loads(args)
        payload = params["payload"]
        affected = validate_release_payload(payload, set(_managed.keys()))
        effective_approval_policy({"payload": payload}, _config)
        action_id = _new_action_id(params)
        for m in payload["members"]:
            bundle = m.get("bundle")
            if bundle:  # its hashes, unless the proposal names them, and its content types are pinned now
                files = yield from list_registry_files_gen(_config, bundle["namespace"])
                if bundle.get("manifest") is None:
                    bundle["manifest"] = manifest_from_listing(bundle["namespace"], files)
                bundle["content_types"] = content_types_from_listing(bundle["manifest"], files)
        if _active_action_id() or _actions.contains_key(action_id):
            return _err("another action was filed meanwhile")
        record = new_action_record(
            action_id=action_id,
            proposed_by=caller,
            proposed_at=_now(),
            affected_canisters=affected,
            payload=payload,
            action_type=ACTION_TYPE_RELEASE,
        )
        record["release_label"] = payload["release"]["label"]
        record["bake_window_seconds"] = action_bake_window_seconds(
            record, _cfg_int("bake_window_seconds", DEFAULT_BAKE_WINDOW_SECONDS))
        record["release_state"] = new_release_state(payload)
        refused = _file_action(record)
        if refused:
            return _err(refused)
        return _ok(action_id=action_id, status=STATUS_PENDING, action_type=ACTION_TYPE_RELEASE,
                   steps=len(record["release_state"]["plan"]))
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def propose_snapshot_restore(args: text) -> Async[text]:
    """Requires propose:managed_upgrade. JSON: {payload, action_id?}.

    payload: {targets: [{canister_id, snapshot_id}], label?, snapshots_keep?}.
    Once approved (same policy as upgrades) every target is stopped, snapshotted,
    loaded from its chosen snapshot and started; a failure puts them back."""
    from basilisk.canisters.management import management_canister

    try:
        caller = _caller()
        require_capability(caller, CAP_PROPOSE, _commanders, _config)
        if _active_action_id():
            return _err("another action is in progress")
        params = json.loads(args)
        payload = params["payload"]
        affected = validate_restore_payload(payload, set(_managed.keys()))
        refuse_not_before(payload, "a snapshot restore")
        effective_approval_policy({"payload": payload}, _config)
        action_id = _new_action_id(params)
        for t in payload["targets"]:
            ids = {s["id"] for s in (yield from list_snapshots_gen(management_canister, t["canister_id"]))}
            if t["snapshot_id"] not in ids:
                return _err(f"{t['canister_id']} has no snapshot {t['snapshot_id']}")
        if _active_action_id() or _actions.contains_key(action_id):
            return _err("another action was filed meanwhile")
        record = new_action_record(
            action_id=action_id,
            proposed_by=caller,
            proposed_at=_now(),
            affected_canisters=affected,
            payload=payload,
            action_type=ACTION_TYPE_SNAPSHOT_RESTORE,
        )
        refused = _file_action(record)
        if refused:
            return _err(refused)
        return _ok(action_id=action_id, status=STATUS_PENDING, action_type=ACTION_TYPE_SNAPSHOT_RESTORE)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@update
def propose_controller_grant(args: text) -> text:
    """Requires propose:controller_grant, and the ``controller_grants`` config on. JSON: {payload, action_id?}.

    payload: {targets: [canister_id], principal, revoke?, expires_at?, reason?}.
    Once approved under the controller-grant policy (never the accelerant)
    ``principal`` becomes a controller of every target, or with ``revoke`` stops
    being one if a grant made it so. With ``expires_at`` (ns) the baton removes it
    again then."""
    try:
        caller = _caller()
        require_capability(caller, CAP_PROPOSE_CONTROLLER_GRANT, _commanders, _config)
        if not controller_grants_enabled(_config):
            return _err("controller grants are not enabled on this baton")
        if _active_action_id():
            return _err("another action is in progress")
        params = json.loads(args)
        payload = params["payload"]
        affected = validate_grant_payload(
            payload, set(_managed.keys()), ic.id().to_str(), _config.get("top_commander"), _now())
        refuse_not_before(payload, "a controller grant")
        if payload.get("revoke"):
            ungranted = not_revocable(_grants, payload)
            if ungranted:
                raise ValueError(f"{payload['principal']} was not granted by this baton on: {', '.join(ungranted)}")
        effective_approval_policy({"payload": payload, "action_type": ACTION_TYPE_CONTROLLER_GRANT}, _config)
        action_id = _new_action_id(params)
        record = new_action_record(
            action_id=action_id,
            proposed_by=caller,
            proposed_at=_now(),
            affected_canisters=affected,
            payload=payload,
            action_type=ACTION_TYPE_CONTROLLER_GRANT,
        )
        refused = _file_action(record)
        if refused:
            return _err(refused)
        return _ok(action_id=action_id, status=STATUS_PENDING, action_type=ACTION_TYPE_CONTROLLER_GRANT)
    except AuthError as e:
        return _err(str(e))
    except Exception as e:
        return _err(str(e))


@query
def list_controller_grants() -> text:
    """The controllers grants added: [{canister_id, principal, expires_at, action_id}]."""
    refusal = _reader_refusal()
    if refusal:
        return refusal
    return json.dumps(list_grants(_grants))


@update
def list_snapshots(args: text) -> Async[text]:
    """Readers only (an update: the IC lists snapshots for controllers). JSON:
    {canister_id?}. {snapshots: {cid: [{id, taken_at, size, origin}]}, errors:
    {cid: msg}}, newest first; ``origin`` names the action that took a snapshot
    ({action_id, action_type, label}) or is null for one taken elsewhere."""
    from basilisk.canisters.management import management_canister

    refusal = _reader_refusal()
    if refusal:
        return refusal
    params = json.loads(args) if (args or "").strip() else {}
    wanted = str(params.get("canister_id") or "").strip()
    if wanted and not _managed.contains_key(wanted):
        return _err(f"canister not managed: {wanted}")
    named = _named_reader()
    out, errors = {}, {}
    for cid in [wanted] if wanted else sorted(_managed.keys()):
        listed = None if named else _public_snapshots.get(cid)
        if listed is None or _now() - listed[0] >= PUBLIC_SNAPSHOTS_TTL_NS:
            try:
                snaps, problem = (yield from list_snapshots_gen(management_canister, cid)), ""
                for s in snaps:
                    raw = _snapshot_origins.get(s["id"])
                    s["origin"] = json.loads(raw) if raw else None
            except Exception as exc:
                snaps, problem = None, str(exc)
            listed = (_now(), snaps, problem)
            _public_snapshots[cid] = listed
        if listed[1] is None:
            errors[cid] = listed[2]
        else:
            out[cid] = listed[1]
    return _ok(snapshots=out, errors=errors)


@update
def abort_action(action_id: text) -> Async[text]:
    """Requires execute:managed_upgrade. Stop a stand release.

    Before its window opens nothing was installed: the staging is undone and
    the action ends ABORTED. Inside the window, or while baking afterwards,
    every member goes back to its snapshot (ROLLED_BACK); while baking that
    discards whatever the stand wrote since the window."""
    try:
        require_capability(_caller(), CAP_EXECUTE, _commanders, _config)
    except AuthError as e:
        return _err(str(e))
    aid = action_id.strip()
    record = _load_action(aid)
    if record is None:
        return _err("unknown action")
    if record.get("action_type") != ACTION_TYPE_RELEASE:
        return _err("only stand releases can be aborted; reject a pending action instead")
    if is_terminal(record.get("status", "")) or record.get("status") == STATUS_PENDING:
        return _err(f"action is {record.get('status')}")
    token = _phase_begin(aid)
    if not token:
        return _err("a step of this action is running; try again in a few seconds")
    try:
        return (yield from _claimed_gen(aid, token, _abort_release_gen(aid, record, _caller())))
    finally:
        _phase_end(aid, token)


def _abort_release_gen(aid: str, record: dict, caller: str) -> Async[text]:
    rel = record["release_state"]
    if rel.get("window_ended_at") and int(rel["cursor"]) >= len(rel["plan"]) - 1:
        return _err("the release is cleaning up; it can no longer be rolled back")
    if int(rel["cursor"]) < int(rel["window_from"]) and not rel.get("touched") and not rel.get("stopped"):
        yield from abandon_staging_gen(record)
        record["status"] = STATUS_ABORTED
    else:
        problems = yield from rollback_gen(record)
        rel["problems"] = kept_problems(problems)
        record["status"] = STATUS_NEEDS_ATTENTION if problems else STATUS_ROLLED_BACK
    record["aborted_by"] = caller
    append_phase_log(record, phase_entry("ABORT", _now(), "ok", f"aborted by {caller}"))
    _save_action(record)
    return _ok(action_id=aid, status=record["status"])


@query
def maintenance_status() -> text:
    """Public: the stand's upcoming or running maintenance window, if any.
    {state: none|scheduled|starting|in_progress|done, release, scheduled_at,
    started_at, until_ns, message, title}. Pending proposals are not shown."""
    for aid in open_ids(_open):
        rec = _load_action(aid)
        if (rec and rec.get("action_type") == ACTION_TYPE_RELEASE
                and is_non_terminal(rec.get("status", "")) and rec.get("status") != STATUS_PENDING):
            return json.dumps(maintenance_view(rec, _now()))
    return json.dumps(maintenance_view(None, _now()))


@update
def submit_approval(action_id: text) -> text:
    """A registered commander's vote, counted with its weight. The top commander
    has no bypass here (see approval_policy.is_approval_eligible). Once the
    weighted quorum is met the action is APPROVED and the pipeline starts on a
    timer — nobody has to pump execute_action."""
    try:
        caller = _caller()
        aid = action_id.strip()
        record = _load_action(aid)
        if record is None:
            return _err("unknown action")
        if _expire_if_stale(record):
            return _err(f"action {aid} expired before it was approved")
        if record.get("status") != STATUS_PENDING:
            return _err(f"action not pending: {record.get('status')}")
        policy = effective_approval_policy(record, _config)
        if not is_approval_eligible(caller, policy, _commanders, _config):
            return _err("caller not eligible to approve this action")
        append_approval(record, caller)
        progress = approval_progress(record, policy, _commanders)
        if quorum_met(record, policy, _commanders):
            record["status"] = STATUS_APPROVED
            record["approval_path"] = "governance"
            _save_action(record)
            _arm_resume_timer(aid, 0)
            return _ok(action_id=aid, status=STATUS_APPROVED, **progress)
        _save_action(record)
        return _ok(action_id=aid, status=STATUS_PENDING, **progress)
    except AuthError as e:
        return _err(str(e))


@update
def submit_multisig_accelerant(action_id: text) -> text:
    """Top commander only when accelerant threshold met."""
    try:
        caller = _caller()
        require_top_commander(caller, _config)
        record = _load_action(action_id.strip())
        if record is None:
            return _err("unknown action")
        if _expire_if_stale(record):
            return _err(f"action {action_id.strip()} expired before it was approved")
        days = _cfg_int("accelerant_days", DEFAULT_ACCELERANT_DAYS)
        if not accelerant_eligible(record, days, _now()):
            return _err("accelerant conditions not met")
        record["status"] = STATUS_APPROVED
        record["approval_path"] = "multisig_accelerant"
        _save_action(record)
        _arm_resume_timer(action_id.strip(), 0)
        return _ok(action_id=action_id, status=STATUS_APPROVED, approval_path="multisig_accelerant")
    except AuthError as e:
        return _err(str(e))


@update
def reject_action(action_id: text) -> text:
    try:
        caller = _caller()
        require_capability(caller, CAP_SUBMIT_APPROVAL, _commanders, _config)
        record = _load_action(action_id.strip())
        if record is None:
            return _err("unknown action")
        if record.get("status") != STATUS_PENDING:
            return _err("action not pending")
        record["status"] = STATUS_REJECTED
        _save_action(record)
        return _ok(action_id=action_id, status=STATUS_REJECTED)
    except AuthError as e:
        return _err(str(e))


@update
def execute_action(action_id: text) -> Async[text]:
    try:
        require_capability(_caller(), CAP_EXECUTE, _commanders, _config)
    except AuthError as e:
        return _err(str(e))
    active = _active_action_id()
    aid = action_id.strip()
    if active and active != aid:
        return _err(f"action {active} is already in progress")
    return (yield from _execute_action_gen(aid))


@update
def skip_bake_and_complete(action_id: text) -> Async[text]:
    """Top commander only: finish FINALIZING without waiting for bake_until."""
    try:
        require_top_commander(_caller(), _config)
        aid = action_id.strip()
        record = _load_action(aid)
        if record is None:
            return _err("unknown action")
        if record.get("status") != STATUS_FINALIZING:
            return _err(f"action not in FINALIZING: {record.get('status')}")
        record["bake_window_seconds"] = 0
        record["bake_until"] = _now()
        _save_action(record)
        return (yield from _execute_action_gen(aid))
    except AuthError as e:
        return _err(str(e))


@query
def get_action(action_id: text) -> text:
    refusal = _reader_refusal()
    if refusal:
        return refusal
    record = _load_action(action_id.strip())
    if record is None:
        return _err("unknown action")
    return json.dumps(record)


def _summaries(ids: list[str]) -> list[dict]:
    out = []
    for aid in ids:
        raw = _summary.get(aid)
        if raw is None:
            raw = _actions.get(aid)
            if raw is None:
                continue
            out.append(action_summary(decode_record(raw)))
        else:
            out.append(decode_record(raw))
    return out


@query
def list_actions() -> text:
    """The newest actions (at most action_index.LIST_LATEST), newest first, as summaries (see
    models.action_summary); ``list_actions_page`` goes further back, ``get_action`` returns one in full."""
    refusal = _reader_refusal()
    if refusal:
        return refusal
    return json.dumps(_summaries(newest(_order, None, LIST_LATEST)[0]))


@query
def list_actions_page(args: text) -> text:
    """``{"before": seq, "count": n}``: summaries of the actions filed before ``before`` (from the newest
    when absent), newest first, at most ``count`` (action_index.PAGE_MAX); ``next`` is the ``before`` of
    the page after, null at the oldest."""
    refusal = _reader_refusal()
    if refusal:
        return refusal
    try:
        params = json.loads(args or "{}")
        ids, nxt = newest(_order, params.get("before"), params.get("count") or PAGE_MAX)
    except Exception as e:
        return _err(str(e))
    return _ok(actions=_summaries(ids), next=nxt)


def _status_fields_from_management(st, cid: str) -> dict:
    """Extract cycles report fields from a management canister_status result."""
    cycles = int(st.get("cycles") if isinstance(st, dict) else getattr(st, "cycles", 0))
    freezing = 0
    settings = st.get("settings") if isinstance(st, dict) else getattr(st, "settings", None)
    if settings is not None:
        freezing = int(
            settings.get("freezing_threshold") if isinstance(settings, dict)
            else getattr(settings, "freezing_threshold", 0) or 0
        )
    runtime = "unknown"
    run_st = st.get("status") if isinstance(st, dict) else getattr(st, "status", None)
    if isinstance(run_st, dict):
        for key in ("running", "stopped", "stopping"):
            if key in run_st:
                runtime = key
                break
    elif run_st is not None:
        for key in ("running", "stopped", "stopping"):
            if hasattr(run_st, key):
                runtime = key
                break
    return {
        "canister_id": cid,
        "cycles": cycles,
        "freezing_threshold": freezing,
        "runtime_status": runtime,
    }


@update
def read_cycle_balance(canister_id: text) -> Async[text]:
    """Requires read_cycle_balance capability (read-only native IC data)."""
    from basilisk.canisters.management import management_canister
    from pipeline import _unwrap, _principal

    caller = _caller()
    if not has_capability(caller, CAP_READ_CYCLE_BALANCE, _commanders, _config):
        return _err("missing capability: read_cycle_balance")
    cid = canister_id.strip()
    if not _managed.contains_key(cid):
        return _err(f"canister not managed: {cid}")
    st_res = yield management_canister.canister_status({"canister_id": _principal(cid)})
    st = _unwrap(st_res)
    return _ok(**_status_fields_from_management(st, cid))


@update
def get_managed_balances() -> Async[text]:
    """Requires read_cycle_balance. JSON: {balances: {cid: {...}}, errors: {cid: msg}}."""
    from basilisk.canisters.management import management_canister
    from pipeline import _unwrap, _principal

    caller = _caller()
    if not has_capability(caller, CAP_READ_CYCLE_BALANCE, _commanders, _config):
        return _err("missing capability: read_cycle_balance")
    balances = {}
    errors = {}
    for cid in sorted(_managed.keys()):
        try:
            st_res = yield management_canister.canister_status({"canister_id": _principal(cid)})
            st = _unwrap(st_res)
            balances[cid] = _status_fields_from_management(st, cid)
        except Exception as exc:
            errors[cid] = str(exc)
    return _ok(balances=balances, errors=errors)

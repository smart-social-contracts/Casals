"""Managed-upgrade pipeline — pure helpers + async phase generators."""

import json
from typing import Any, Callable

from basilisk import Async, CallResult, Principal, Service, ic, service_query, text
from basilisk.canisters.management import management_canister

from config import (DEFAULT_INSTALL_CYCLES_BUFFER, MAX_BAKE_WINDOW_SECONDS, MAX_NOT_BEFORE_AHEAD_SECONDS,
                    REGISTRY_PATH_MAX)
from models import (
    proposal_text,
    ACTION_TYPE_CONTROLLER_GRANT,
    STATUS_APPROVED,
    STATUS_NEEDS_ATTENTION,
    STATUS_PENDING,
    STATUS_PRE_FLIGHT,
    append_phase_log,
    phase_entry,
)

# Well-known health probe on managed canisters (query).
# Open question: not all managed canisters may implement this yet.
HEALTH_CHECK_METHOD = "health_check"

# Stop and snapshot run sequentially within each phase so failure attribution
# and rollback ordering match the sequential upgrade phase.
SEQUENTIAL_INTRA_PHASE = True


class _HealthSvc(Service):
    @service_query
    def health_check(self) -> text:
        ...


from registry import registry_install_step_gen
from smoke import run_smoke_test_gen, validate_smoke_test
from snapshots import parse_snapshots_keep


def resume_status_for_execute(status: str) -> str:
    if status in (STATUS_PENDING, STATUS_APPROVED):
        return STATUS_PRE_FLIGHT
    return status


def validate_targets_in_managed(affected: list[str], managed_store) -> None:
    managed = set(managed_store.keys())
    for cid in affected:
        if cid not in managed:
            raise ValueError(f"canister not managed: {cid}")


def validate_payload_targets(payload: dict[str, Any], affected: list[str]) -> None:
    targets = payload.get("targets") or []
    if len(targets) != len(affected):
        raise ValueError("payload.targets must have one entry per affected canister")
    ids_in_payload = {t["canister_id"] for t in targets}
    if set(affected) != ids_in_payload:
        raise ValueError("payload.targets canister_ids must match affected_canisters")
    for target in targets:
        if not (target.get("wasm_hash") or "").strip():
            raise ValueError("each target requires wasm_hash")
        if not (target.get("registry_namespace") or "").strip():
            raise ValueError("each target requires registry_namespace")
        if not (target.get("registry_path") or "").strip():
            raise ValueError("each target requires registry_path")
        proposal_text(target.get("registry_path"), "registry_path", REGISTRY_PATH_MAX, required=True)
        proposal_text(target.get("registry_namespace"), "registry_namespace", REGISTRY_PATH_MAX, required=True)
        smoke = target.get("smoke_test")
        if smoke is not None:
            validate_smoke_test(smoke)
        upgrade_arg(target)
    if payload.get("snapshots_keep") is not None:
        parse_snapshots_keep(payload["snapshots_keep"])
    validate_payload_bake_window(payload)
    refuse_not_before(payload, "a managed upgrade")
    validate_payload_approval_policy(payload)


def validate_payload_bake_window(payload: dict[str, Any]) -> None:
    raw = payload.get("bake_window_seconds")
    if raw is None:
        return
    try:
        secs = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("bake_window_seconds must be a non-negative integer") from exc
    if secs < 0:
        raise ValueError("bake_window_seconds must be non-negative")
    if secs > MAX_BAKE_WINDOW_SECONDS:
        raise ValueError(f"bake_window_seconds is at most {MAX_BAKE_WINDOW_SECONDS} (30 days)")


def refuse_not_before(payload: dict[str, Any], kind: str) -> None:
    """Only a stand release waits for ``not_before``; any other action starts once approved, so it takes none."""
    if payload.get("not_before") is not None:
        raise ValueError(f"not_before is for stand releases only: {kind} starts once it is approved")


def validate_not_before(payload: dict[str, Any], now_ns: int | None = None) -> None:
    """``not_before``: a time in nanoseconds, at most a year ahead, or none."""
    raw = payload.get("not_before")
    if raw is None:
        return
    if type(raw) is not int or raw < 0:
        raise ValueError("not_before must be a timestamp in nanoseconds")
    if raw > (_now() if now_ns is None else now_ns) + MAX_NOT_BEFORE_AHEAD_SECONDS * 1_000_000_000:
        raise ValueError("not_before is at most a year ahead")


def validate_payload_approval_policy(payload: dict[str, Any]) -> None:
    raw = payload.get("approval_policy")
    if raw is None:
        return
    from approval_policy import parse_approval_policy

    parse_approval_policy(raw)


def action_bake_window_seconds(record: dict[str, Any], config_default: int) -> int:
    """Per-proposal bake window from payload, else Baton config default."""
    payload = record.get("payload") or {}
    raw = payload.get("bake_window_seconds")
    if raw is None:
        return config_default
    secs = int(raw)
    if secs < 0:
        raise ValueError("bake_window_seconds must be non-negative")
    return min(secs, MAX_BAKE_WINDOW_SECONDS)  # an action stored before the bound waits no longer than it


def _now() -> int:
    return int(ic.time())


def _principal(cid: str) -> Principal:
    return Principal.from_str(cid)


def _hex_blob(data) -> str:
    if data is None:
        return ""
    if isinstance(data, (bytes, bytearray)):
        return bytes(data).hex()
    if isinstance(data, dict) and "hash" in data:
        return _hex_blob(data["hash"])
    return str(data)


def _unwrap(res):
    """The reply of a call, or a RuntimeError with the IC's reason. A refused call comes back as a value, not as an
    exception: a dict in the canister, an object with ``Ok`` and ``Err`` (one of them None) elsewhere."""
    if isinstance(res, dict):
        if res.get("Err") is not None:
            raise RuntimeError(str(res["Err"]))
        return res.get("Ok")
    if getattr(res, "Err", None) is not None:
        raise RuntimeError(str(res.Err))
    return getattr(res, "Ok", res)


def _call(method: str, arg: dict) -> Async[Any]:
    return _unwrap((yield getattr(management_canister, method)(arg)))


def read_status_gen(cid: str) -> Async[tuple[str, str]]:
    """``(status, module hash)`` of ``cid`` as the IC says now; raises when it cannot be read."""
    st = yield from _call("canister_status", {"canister_id": _principal(cid)})
    module_hash = _hex_blob(st.get("module_hash") if isinstance(st, dict) else getattr(st, "module_hash", None))
    return _status_name(st.get("status") if isinstance(st, dict) else getattr(st, "status", None)), module_hash


def _step_gen(cid: str, method: str, arg: dict, took_effect: Callable[[str, str], bool]) -> Async[str]:
    """One stop, start or snapshot load: "" once it took effect, else why not. A call can fail without an answer
    and still have happened, so after a failure the canister's status decides (``took_effect(status, hash)``)."""
    try:
        yield from _call(method, arg)
        return ""
    except Exception as exc:
        failure = f"{method} {cid}: {exc}"
    try:
        status, module_hash = yield from read_status_gen(cid)
    except Exception:
        return failure
    return "" if took_effect(status, module_hash) else failure


def stop_gen(cid: str) -> Async[str]:
    return (yield from _step_gen(cid, "stop_canister", {"canister_id": _principal(cid)},
                                 lambda status, _h: status == "stopped"))


def start_gen(cid: str) -> Async[str]:
    return (yield from _step_gen(cid, "start_canister", {"canister_id": _principal(cid)},
                                 lambda status, _h: status == "running"))


def load_snapshot_gen(record: dict[str, Any], cid: str) -> Async[str]:
    """Put ``cid`` back on the snapshot the action took of it; "" once it took effect, else why not. Its module
    shows that a load whose answer was lost went through only when the upgrade changed the module: one that kept it
    ran its post_upgrade and changed only data, which no status shows."""
    snap_hex = (record.get("snapshot_refs") or {}).get(cid)
    if not snap_hex:
        return f"load_canister_snapshot {cid}: the action has no snapshot of it"
    before = (record.get("pre_module_hashes") or {}).get(cid) or ""
    target = next((t for t in record["payload"]["targets"] if t["canister_id"] == cid), {})
    telling = bool(before) and (target.get("wasm_hash") or "").lower() != before
    return (yield from _step_gen(cid, "load_canister_snapshot",
                                 {"canister_id": _principal(cid), "snapshot_id": bytes.fromhex(snap_hex)},
                                 lambda _s, module_hash: telling and module_hash == before))


def unsnapshotted(record: dict[str, Any], from_index: int = 0) -> list[str]:
    """Members still to be upgraded that the action has no snapshot of: none of them may be touched."""
    refs = record.get("snapshot_refs") or {}
    return [t["canister_id"] for t in record["payload"]["targets"][from_index:] if not refs.get(t["canister_id"])]


def rollback_outcome_gen(record: dict[str, Any], undone_status: str, problems: list[str]) -> Async[str]:
    """The status a failed action ends in: ``undone_status`` once every step that undid it took effect. Else
    NEEDS_ATTENTION, and the phase log says which step did not and how each member stands: running or not, and on
    which module."""
    if not problems:
        return undone_status
    for problem in problems:
        append_phase_log(record, phase_entry("ROLLBACK", _now(), "failed", problem))
    for cid in record["affected_canisters"]:
        try:
            status, module_hash = yield from read_status_gen(cid)
            detail = f"{cid}: {status}, module {module_hash or 'none'}"
        except Exception as exc:
            detail = f"{cid}: status unreadable ({exc})"
        append_phase_log(record, phase_entry("ROLLBACK", _now(), "failed", detail))
    return STATUS_NEEDS_ATTENTION


def _status_name(status_val) -> str:
    if isinstance(status_val, dict):
        return next(iter(status_val.keys()))
    return str(status_val)


def action_expired(record: dict[str, Any], expiry_days: int, now: int) -> bool:
    """A PENDING or APPROVED action older than ``expiry_days`` (0: never).
    Actions already past PRE_FLIGHT run to the end: stopping one midway
    would strand its canisters."""
    if expiry_days <= 0:
        return False
    if record.get("status") not in (STATUS_PENDING, STATUS_APPROVED):
        return False
    proposed_at = int(record.get("proposed_at") or 0)
    return now - proposed_at > expiry_days * 86_400 * 1_000_000_000


def accelerant_eligible(record: dict[str, Any], accelerant_days: int, now: int) -> bool:
    if record.get("action_type") == ACTION_TYPE_CONTROLLER_GRANT:
        return False  # only its commanders can approve a controller grant
    if record.get("approval_path"):
        return False
    if record.get("status") != STATUS_PENDING:
        return False
    proposed_at = int(record.get("proposed_at") or 0)
    threshold_ns = accelerant_days * 86_400 * 1_000_000_000
    return now - proposed_at >= threshold_ns


def phase_pre_flight_gen(
    record: dict[str, Any],
    *,
    cycles_buffer: int = DEFAULT_INSTALL_CYCLES_BUFFER,
) -> Async[tuple[bool, str]]:
    append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "ok", "enter"))
    targets = record["payload"]["targets"]
    for target in targets:
        cid = target["canister_id"]
        expected_pre = (target.get("expected_module_hash") or "").lower()
        st_res = yield management_canister.canister_status({"canister_id": _principal(cid)})
        try:
            st = _unwrap(st_res)
        except RuntimeError as exc:  # nothing was changed yet: the action ends here instead of staying open
            detail = f"status of {cid} not readable: {exc}"
            append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "failed", detail))
            return False, detail
        module_hash = _hex_blob(st.get("module_hash") if isinstance(st, dict) else getattr(st, "module_hash", None))
        if expected_pre and module_hash != expected_pre.lower():
            detail = f"module_hash drift on {cid}: expected {expected_pre}, got {module_hash}"
            append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "failed", detail))
            return False, detail
        status = _status_name(st.get("status") if isinstance(st, dict) else getattr(st, "status", None))
        if status != "running":
            detail = f"canister {cid} not running (status={status})"
            append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "failed", detail))
            return False, detail
        record.setdefault("pre_module_hashes", {})[cid] = module_hash  # what a snapshot load brings back
        cycles = int(st.get("cycles") if isinstance(st, dict) else getattr(st, "cycles", 0))
        if cycles < cycles_buffer:
            detail = f"insufficient cycles on {cid}: {cycles} < {cycles_buffer}"
            append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "failed", detail))
            return False, detail
    append_phase_log(record, phase_entry("PRE_FLIGHT", _now(), "ok", "all checks passed"))
    return True, ""


def phase_stop_gen(record: dict[str, Any]) -> Async[tuple[bool, list[str], str]]:
    append_phase_log(record, phase_entry("STOP", _now(), "ok", "enter"))
    stopped: list[str] = []
    for cid in record["affected_canisters"]:
        problem = yield from stop_gen(cid)
        if problem:
            detail = f"stop failed on {cid}: {problem}"
            append_phase_log(record, phase_entry("STOP", _now(), "failed", detail))
            return False, stopped, detail
        stopped.append(cid)
        append_phase_log(record, phase_entry("STOP", _now(), "ok", f"stopped {cid}"))
    append_phase_log(record, phase_entry("STOP", _now(), "ok", f"stopped {len(stopped)}"))
    return True, stopped, ""


def restart_canisters_gen(canister_ids: list[str]) -> Async[list[str]]:
    """Start each canister again; why each one that did not start did not."""
    problems = []
    for cid in canister_ids:
        problems += [p for p in [(yield from start_gen(cid))] if p]
    return problems


def phase_snapshot_gen(record: dict[str, Any]) -> Async[tuple[bool, str]]:
    append_phase_log(record, phase_entry("SNAPSHOT", _now(), "ok", "enter"))
    refs = record.setdefault("snapshot_refs", {})
    for cid in record["affected_canisters"]:
        try:
            snap_res = yield management_canister.take_canister_snapshot({"canister_id": _principal(cid)})
            snap = _unwrap(snap_res)
            snap_id = _hex_blob(snap.get("id") if isinstance(snap, dict) else getattr(snap, "id", None))
            if not snap_id:
                raise RuntimeError("the IC named no snapshot")
            refs[cid] = snap_id
            append_phase_log(record, phase_entry("SNAPSHOT", _now(), "ok", f"snapshot {cid}"))
        except Exception as exc:
            detail = f"snapshot failed on {cid}: {exc}"
            append_phase_log(record, phase_entry("SNAPSHOT", _now(), "failed", detail))
            return False, detail
    append_phase_log(record, phase_entry("SNAPSHOT", _now(), "ok", f"snapshots={len(refs)}"))
    return True, ""


def check_test_trap(config_store, phase: str, upgrade_index: int) -> None:
    """Integration-test hook: trap mid-pipeline when config test_trap matches.
    Inert unless the baton was installed with ``test_hooks = opt true``."""
    if not config_store or config_store.get("test_hooks") != "1":
        return
    raw = config_store.get("test_trap")
    if not raw:
        return
    try:
        trap = json.loads(raw)
    except Exception:
        return
    if trap.get("phase") != phase:
        return
    if int(trap.get("after_index", -1)) != upgrade_index:
        return
    ic.trap(trap.get("message", "integration test trap"))


def _encode_install_code_upgrade(canister_id: str, wasm: bytes, arg: bytes, memory_keep: bool = False) -> bytes:
    """Legacy single-shot install_code (small modules only). Prefer registry_install_step_gen."""
    wasm_esc = "".join(f"\\{b:02x}" for b in wasm)
    arg_esc = "".join(f"\\{b:02x}" for b in arg)
    if memory_keep:
        upgrade_mode = (
            "variant { upgrade = opt record { "
            "wasm_memory_persistence = opt variant { keep = null } "
            "} }"
        )
    else:
        upgrade_mode = "variant { upgrade = null }"
    candid = (
        f'(record {{ mode = {upgrade_mode}; canister_id = principal "{canister_id}"; '
        f'wasm_module = blob "{wasm_esc}"; arg = blob "{arg_esc}" }})'
    )
    return ic.candid_encode(candid)


def upgrade_arg(target: dict[str, Any]) -> bytes:
    """The install argument of ``target``: its ``upgrade_args_hex``, an even number of hex digits, or none."""
    text = target.get("upgrade_args_hex")
    if text is None or text == "":
        return b""
    if not isinstance(text, str) or len(text) % 2 or any(ch not in "0123456789abcdefABCDEF" for ch in text):
        raise ValueError("upgrade_args_hex must be text of an even number of hex digits, and nothing else")
    return bytes.fromhex(text)


def phase_upgrade_step_gen(
    record: dict[str, Any],
    config_store=None,
) -> Async[tuple[str, str]]:
    """Upgrade one canister at upgrade_index. Returns (result, detail): ok|failed|done."""
    targets = record["payload"]["targets"]
    idx = int(record.get("upgrade_index") or 0)
    if idx >= len(targets):
        append_phase_log(record, phase_entry("UPGRADE", _now(), "ok", "all upgraded"))
        return "done", ""
    target = targets[idx]
    cid = target["canister_id"]
    reg_path = (target.get("registry_path") or "").strip()
    load_state = None
    upgrade_load = record.get("upgrade_load")
    if isinstance(upgrade_load, dict) and int(upgrade_load.get("target_index", -1)) == idx:
        load_state = upgrade_load.get("state")
    else:
        append_phase_log(record, phase_entry(
            "UPGRADE", _now(), "ok",
            f"target {idx + 1}/{len(targets)}: {cid} ← {reg_path or 'wasm'}",
        ))
    if idx == 0 and not record.get("upgrade_load"):
        append_phase_log(record, phase_entry("UPGRADE", _now(), "ok", "enter"))
    memory_keep = target.get("upgrade_memory_keep", True)
    if isinstance(memory_keep, str):
        memory_keep = memory_keep.lower() not in ("0", "false", "no")
    try:
        # Inside the try: an argument an action stored before it was checked fails this step, which is rolled back.
        arg = upgrade_arg(target)
        phase, new_state = yield from registry_install_step_gen(
            config_store,
            cid,
            target.get("registry_namespace"),
            target.get("registry_path"),
            (target.get("wasm_hash") or "").lower(),
            load_state,
            arg,
            memory_keep,
        )
    except Exception as exc:
        detail = f"missing wasm module for {cid}: {exc}"
        append_phase_log(record, phase_entry("UPGRADE", _now(), "failed", detail))
        record.pop("upgrade_load", None)
        return "failed", detail

    if phase == "loading":
        record["upgrade_load"] = {"target_index": idx, "state": new_state}
        total = int(new_state.get("total") or 0)
        offset = int(new_state.get("offset") or 0)
        chunks = len(new_state.get("chunk_hashes") or [])
        pct = min(100, int(offset * 100 / total)) if total else 0
        append_phase_log(record, phase_entry(
            "UPGRADE", _now(), "ok",
            f"{cid}: uploading chunks {offset}/{total} B ({chunks} chunks, {pct}%)",
        ))
        return "ok", ""

    record.pop("upgrade_load", None)
    record["upgrade_index"] = idx + 1
    append_phase_log(record, phase_entry(
        "UPGRADE", _now(), "ok",
        f"{cid}: installed ← {reg_path or 'wasm'}",
    ))
    return "ok", ""


def revert_upgraded_gen(record: dict[str, Any], up_to_index: int) -> Async[list[str]]:
    """Load the snapshot of each member up to ``up_to_index`` (they are stopped); why each one that is not back is
    not."""
    problems = []
    for target in record["payload"]["targets"][:up_to_index]:
        problems += [p for p in [(yield from load_snapshot_gen(record, target["canister_id"]))] if p]
    return problems


def phase_start_gen(record: dict[str, Any]) -> Async[tuple[bool, str]]:
    append_phase_log(record, phase_entry("START", _now(), "ok", "enter"))
    for cid in record["affected_canisters"]:
        problem = yield from start_gen(cid)
        if problem:
            detail = f"start failed on {cid}: {problem}"
            append_phase_log(record, phase_entry("START", _now(), "failed", detail))
            return False, detail
        append_phase_log(record, phase_entry("START", _now(), "ok", f"started {cid}"))
    append_phase_log(record, phase_entry("START", _now(), "ok", "all started"))
    return True, ""


def _parse_health(body) -> tuple[bool, str]:
    try:
        parsed = json.loads(body) if isinstance(body, str) else body
    except Exception:
        parsed = body
    if isinstance(parsed, dict) and parsed.get("status") == "ok":
        return True, ""
    return False, f"health_check returned {parsed!r}"


def phase_verify_gen(record: dict[str, Any]) -> Async[tuple[bool, str]]:
    append_phase_log(record, phase_entry("VERIFY", _now(), "ok", "enter"))
    by_id = {t["canister_id"]: t for t in record["payload"]["targets"]}
    for cid in record["affected_canisters"]:
        target = by_id[cid]
        expected = (target.get("wasm_hash") or "").lower()
        st_res = yield management_canister.canister_status({"canister_id": _principal(cid)})
        st = _unwrap(st_res)
        module_hash = _hex_blob(st.get("module_hash") if isinstance(st, dict) else getattr(st, "module_hash", None))
        if expected and module_hash != expected.lower():
            detail = f"verify hash mismatch on {cid}: expected {expected}, got {module_hash}"
            append_phase_log(record, phase_entry("VERIFY", _now(), "failed", detail))
            return False, detail
        smoke = target.get("smoke_test")
        if smoke is not None:
            try:
                yield from run_smoke_test_gen(cid, smoke)
                method = (smoke.get("method") or "smoke").strip()
                append_phase_log(record, phase_entry(
                    "VERIFY", _now(), "ok", f"{cid}: smoke {method} passed",
                ))
            except Exception as exc:
                detail = f"smoke test failed on {cid}: {exc}"
                append_phase_log(record, phase_entry("VERIFY", _now(), "failed", detail))
                return False, detail
            continue
        # ``require_health`` is the probe. Older proposals only set
        # ``upgrade_memory_keep``, which used to mean both "keep the Wasm heap"
        # and "call health_check".
        if "require_health" in target:
            require_health = target.get("require_health")
        else:
            require_health = target.get("upgrade_memory_keep", True)
        if isinstance(require_health, str):
            require_health = require_health.lower() not in ("0", "false", "no")
        if not require_health:
            append_phase_log(record, phase_entry("VERIFY", _now(), "ok", f"{cid}: hash verified"))
            continue
        svc = _HealthSvc(_principal(cid))
        hres: CallResult[text] = yield svc.health_check()
        if isinstance(hres, dict):
            if "Err" in hres:
                detail = f"health probe failed on {cid}: {hres['Err']}"
                append_phase_log(record, phase_entry("VERIFY", _now(), "failed", detail))
                return False, detail
            body = hres.get("Ok", hres)
        elif hasattr(hres, "Err"):
            detail = f"health probe failed on {cid}: {hres.Err}"
            append_phase_log(record, phase_entry("VERIFY", _now(), "failed", detail))
            return False, detail
        else:
            body = hres.Ok if hasattr(hres, "Ok") else hres
        ok, herr = _parse_health(body)
        if not ok:
            detail = f"health probe failed on {cid}: {herr}"
            append_phase_log(record, phase_entry("VERIFY", _now(), "failed", detail))
            return False, detail
        append_phase_log(record, phase_entry("VERIFY", _now(), "ok", f"{cid}: health_check passed"))
    append_phase_log(record, phase_entry("VERIFY", _now(), "ok", "all verified"))
    return True, ""


def full_revert_and_restart_gen(record: dict[str, Any]) -> Async[list[str]]:
    """Stop every member, load its snapshot and start it again; why each step that did not take effect did not. A
    member that would not stop is not loaded (a snapshot loads only into a stopped canister)."""
    problems, stopped = [], []
    for cid in record["affected_canisters"]:
        problem = yield from stop_gen(cid)
        problems += [problem] if problem else []
        stopped += [] if problem else [cid]
    for cid in stopped:
        problems += [p for p in [(yield from load_snapshot_gen(record, cid))] if p]
    return problems + (yield from restart_canisters_gen(record["affected_canisters"]))


def finalize_hook_log(record: dict[str, Any], hook: Callable[[dict], tuple[bool, str]] | None) -> tuple[bool, str]:
    append_phase_log(record, phase_entry("FINALIZE", _now(), "ok", "enter"))
    if hook is None:
        append_phase_log(record, phase_entry(
            "FINALIZE", _now(), "ok",
            "WARN: post-upgrade validation hook not registered — proceeding as pass",
        ))
        return True, "hook_not_registered"
    ok, detail = hook(record)
    result = "ok" if ok else "failed"
    append_phase_log(record, phase_entry("FINALIZE", _now(), result, detail))
    return ok, detail

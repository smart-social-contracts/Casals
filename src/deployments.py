"""A deployment moves one canister to another WASM and stays as a row with an id, so anyone who can read the canister
can follow it by its link and see later how it ended. The conductor's timer does the work: the caller may leave.

queued -> snapshot -> install -> check -> done, then undo -> undone if somebody takes it back.
A failed install goes through restore, in the same round, to failed: the snapshot is loaded if the new code had gone in.
While a deployment is active, whatever else would change its canister is refused (src/locks.py)."""

import chain
import locks
import snapshots
from auth import find, readable, reader_scopes
from canisters import install, install_mode, record_running
from content import deploys
from model import Canister, Deployment, Event, Wasm, first
from op import op
from rounds import schedule, step

ERROR_MAX = 2000
RESTORE_TRIES = 3


def enter(d, name):
    d.step = name
    d.log = d.log + [[name, chain.now()]]


def event(d, kind, error=""):
    Event(type=kind, caller=d.undone_by or d.caller, canister_id=d.canister_id, ts=chain.now(),
          payload={"canister": d.canister, "wasm": d.wasm, "deployment": int(d._id), **({"error": error[:1000]} if error else {})})


def close(d, name, kind, error=""):
    """End the deployment in step `name`, and leave its outcome in the audit log."""
    enter(d, name)
    d.active = None
    event(d, kind, error)


def failed(id, error):
    """A round that raised, or that the watchdog gave up on (it trapped, or a call never came back)."""
    d = Deployment.load(id)
    if d is None or not d.active:
        return  # it had ended; only what came after it (pruning snapshots) failed
    c = first(Canister, "canister_id", d.canister_id)
    if d.step in ("install", "check"):
        d.error = error[:ERROR_MAX]
        enter(d, "restore")
        schedule("deploy", id, first=True)
    elif d.step == "restore" and [s for s, _ in d.log].count("restore") < RESTORE_TRIES:
        enter(d, "restore")
        schedule("deploy", id, first=True)
    elif d.step == "restore":
        d.error = f"{d.error}\nPutting the previous version back failed too: {error}"[:ERROR_MAX]
        if c:
            snapshots.taken(c, d.snapshot, f"before the failed upgrade to {d.wasm}")
        close(d, "failed", "canister_upgrade_failed", d.error)
    elif d.step == "undo":
        d.error = f"Undo failed: {error}"[:ERROR_MAX]
        event(d, "canister_undo_failed", error)
        d.undone_by, d.active = "", None
        enter(d, "done")
    else:
        d.error, d.untouched = error[:ERROR_MAX], True
        close(d, "failed", "canister_upgrade_failed", d.error)


def unfinished():
    return [d._id for d in locks.active()]


def running_hash(d):
    return (yield from chain.status(d.canister_id))["module_hash"]


def put_in(d, c, w):
    """Install and check. A round taken up again finds out from the canister whether the code had gone in already."""
    if d.resumed and d.wasm_hash != d.previous_hash and (yield from running_hash(d)) == d.wasm_hash:
        if d.step == "install":
            enter(d, "check")
        c.wasm, c.wasm_hash = w.key, w.sha256
        return
    d.resumed, d.step = True, "install"
    yield from install(c, w, d.mode, lambda: enter(d, "check"))


def put_back(d, c):
    """Load the snapshot, but only if new code went in: the IC leaves a canister as it was when it refuses an install,
    and loading would throw away what the canister saved since. With the same code on both sides the hash cannot tell,
    and only a reinstall can have lost anything."""
    went_in = d.mode == "reinstall" if d.wasm_hash == d.previous_hash else (yield from running_hash(d)) != d.previous_hash
    if went_in:
        yield from chain.snapshot(d.canister_id, "load", d.snapshot)
    c.wasm, c.wasm_hash = d.previous, d.previous_hash
    d.restored, d.untouched = went_in, not went_in
    close(d, "failed", "canister_upgrade_failed", d.error)
    yield from chain.snapshot(d.canister_id, "delete", d.snapshot)


@step("deploy", failed, unfinished)
def advance(id):
    """Run the deployment from the step it is in to its end. Each step is stored before its calls, so a round cut short
    (a trap, the conductor's own upgrade) is taken up again from there."""
    d = Deployment.load(id)
    c = first(Canister, "canister_id", d.canister_id)
    if c is None:
        raise ValueError(f"'{d.canister}' is no longer in the orchestra")
    if d.step == "queued":
        enter(d, "snapshot")
    if d.step == "snapshot":
        reviewed(d)
        record_running(c, (yield from running_hash(d)))  # a snapshot loaded by hand, say, left another label
        d.previous, d.previous_hash = c.wasm, c.wasm_hash
        d.snapshot = yield from chain.snapshot(d.canister_id, "take")
        enter(d, "install")
    if d.step in ("install", "check"):
        try:
            yield from put_in(d, c, reviewed(d))
        except Exception as e:
            if Deployment.load(id).step not in ("install", "check"):
                return True  # the watchdog has given this round up and put the previous version back
            d.error = str(e)[:ERROR_MAX]
            enter(d, "restore")
        else:
            if Deployment.load(id).step != "check":
                c.wasm, c.wasm_hash = d.previous, d.previous_hash
                return True
            snapshots.taken(c, d.snapshot, f"before upgrading to {d.wasm}")
            close(d, "done", "canister_upgrade")
            yield from snapshots.keep_newest(c)
            return True
    if d.step == "restore":
        yield from put_back(d, c)
    elif d.step == "undo":
        if not current(d, c):
            raise ValueError("another version runs now, or the snapshot is gone")
        yield from chain.snapshot(d.canister_id, "load", d.snapshot)
        c.wasm, c.wasm_hash = d.previous, d.previous_hash
        close(d, "undone", "canister_upgrade_undone")
    return True


def reviewed(d):
    """The WASM row, if it still holds the code this deployment was started with."""
    w = find(Wasm, d.wasm)
    if w.sha256 != d.wasm_hash:
        raise ValueError(f"{d.wasm} was authorized again with other code since this deployment was started")
    return w


def start(d):
    d.active = "yes"
    schedule("deploy", d._id)


@op("canister.deploy", at="canister", quiet=True)
def deployment_start(principal, args):
    """Queue an upgrade (or, with ``reinstall``, a fresh install) of ``canister`` to ``wasm``; returns its ``id``."""
    c, w = find(Canister, args["canister"]), find(Wasm, args["wasm"])
    if not c.canister_id or c.canister_id == chain.self_id():
        raise ValueError(f"'{c.name}' cannot be deployed from here")
    locks.check_free(c)
    if deploys.get(c.name, {}).get("status") == "running":
        raise ValueError(f"a content deploy of '{c.name}' is still running")
    d = Deployment(canister=c.name, canister_id=c.canister_id, wasm=w.key, wasm_hash=w.sha256, previous=c.wasm,
                   previous_hash=c.wasm_hash, mode=install_mode(w, args), caller=principal, log=[["queued", chain.now()]])
    start(d)
    return {"id": int(d._id), "canister_id": c.canister_id}


def current(d, c):
    """Whether the canister still runs what this deployment installed, with the snapshot taken before it kept."""
    return c.wasm == d.wasm and c.wasm_hash == d.wasm_hash and d.snapshot in c.snapshot_labels


def undoable(d, c):
    """Only the version that runs now can be taken back, and only while its snapshot is kept."""
    return bool(c and d.step == "done" and current(d, c))


@op("canister.deploy", at="canister", quiet=True)
def deployment_undo(principal, args):
    """Load the snapshot taken before deployment ``id``: the previous version, with its data as it was then."""
    c, d = find(Canister, args["canister"]), Deployment.load(str(int(args["id"])))
    if d is None or d.canister_id != c.canister_id or not undoable(d, c):
        raise ValueError("this deployment cannot be undone any more: another version runs now, or its snapshot is gone")
    locks.check_free(c)
    d.error, d.undone_by = "", principal
    enter(d, "undo")
    start(d)
    return {"id": int(d._id), "canister_id": c.canister_id}


@op("reader", read=True)
def deployment_get(principal, args):
    d = Deployment.load(str(int(args["id"])))
    c = first(Canister, "canister_id", d.canister_id) if d else None
    scopes = reader_scopes(principal)
    if d is None or not (readable(scopes, f"stand:{c.stand.name}") if c else scopes is None):
        raise ValueError(f"no readable deployment {args['id']}")
    return {"id": int(d._id), "canister": c.name if c else d.canister, "canister_id": d.canister_id,
            "stand": c.stand.name if c else "", "section": c.stand.section.name if c else "", "now": chain.now(),
            "undoable": undoable(d, c), **{k: getattr(d, k) for k in (
                "wasm", "wasm_hash", "previous", "previous_hash", "mode", "caller", "undone_by", "step", "log", "error", "restored", "untouched")}}

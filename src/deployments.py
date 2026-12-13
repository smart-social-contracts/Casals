"""A deployment moves one canister to another WASM and stays as a row with an id, so anyone who can read the canister
can follow it by its link and see later how it ended. The conductor's timer does the work: the caller may leave.

queued -> snapshot -> install -> check -> done, then undo -> undone if somebody takes it back.
A failure after the snapshot goes through restore, which puts the previous version back, to failed."""

import chain
import snapshots
from auth import find, readable, reader_scopes
from canisters import install, install_mode
from model import Canister, Deployment, Event, Wasm, first
from op import op
from rounds import schedule, step

ERROR_MAX = 2000


def enter(d, name):
    d.step = name
    d.log = d.log + [[name, chain.now()]]


def close(d, name, event, error=""):
    """End the deployment in step `name`, and leave its outcome in the audit log."""
    enter(d, name)
    d.active = None
    payload = {"canister": d.canister, "wasm": d.wasm, "deployment": int(d._id)}
    Event(type=event, caller=d.undone_by or d.caller, canister_id=d.canister_id, ts=chain.now(),
          payload={**payload, **({"error": error[:1000]} if error else {})})


def failed(id, error):
    d = Deployment.load(id)
    if d is None or not d.active:
        return  # it had ended; only what came after it (pruning snapshots) failed
    if d.step in ("install", "check"):
        d.error = error[:ERROR_MAX]
        enter(d, "restore")
        schedule("deploy", id)
    elif d.step == "restore":
        d.error = f"{d.error}\nPutting the previous version back failed too: {error}"[:ERROR_MAX]
        close(d, "failed", "canister_upgrade_failed", d.error)
    elif d.step == "undo":
        d.error, d.undone_by, d.active = f"Undo failed: {error}"[:ERROR_MAX], "", None
        enter(d, "done")
    else:
        d.error = error[:ERROR_MAX]
        close(d, "failed", "canister_upgrade_failed", d.error)


def active():
    return Deployment.find_by("active", "yes", from_id=1, count=200)[0]


def unfinished():
    return [d._id for d in active()]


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
        d.snapshot = yield from chain.snapshot(d.canister_id, "take")
        enter(d, "install")
    if d.step in ("install", "check"):
        w = find(Wasm, d.wasm)
        if w.sha256 != d.wasm_hash:
            raise ValueError(f"{d.wasm} was authorized again with other code since this deployment was started")
        yield from install(c, w, d.mode, lambda: enter(d, "check"))
        snapshots.taken(c, d.snapshot, f"before upgrading to {d.wasm}")
        close(d, "done", "canister_upgrade")
        yield from snapshots.keep_newest(c)
    elif d.step == "restore":
        yield from chain.snapshot(d.canister_id, "load", d.snapshot)
        d.restored = True
        close(d, "failed", "canister_upgrade_failed", d.error)
        yield from chain.snapshot(d.canister_id, "delete", d.snapshot)
    elif d.step == "undo":
        yield from chain.snapshot(d.canister_id, "load", d.snapshot)
        c.wasm, c.wasm_hash = d.previous, d.previous_hash
        close(d, "undone", "canister_upgrade_undone")
    return True


def start(d):
    d.active = "yes"
    schedule("deploy", d._id)


def check_free(c):
    for d in active():
        if d.canister_id == c.canister_id:
            raise ValueError(f"deployment {d._id} of '{c.name}' is still running")


@op("canister.deploy", at="canister", quiet=True)
def deployment_start(principal, args):
    """Queue an upgrade (or, with ``reinstall``, a fresh install) of ``canister`` to ``wasm``; returns its ``id``."""
    c, w = find(Canister, args["canister"]), find(Wasm, args["wasm"])
    if not c.canister_id or c.canister_id == chain.self_id():
        raise ValueError(f"'{c.name}' cannot be deployed from here")
    check_free(c)
    d = Deployment(canister=c.name, canister_id=c.canister_id, wasm=w.key, wasm_hash=w.sha256, previous=c.wasm,
                   previous_hash=c.wasm_hash, mode=install_mode(w, args), caller=principal, log=[["queued", chain.now()]])
    start(d)
    return {"id": int(d._id), "canister_id": c.canister_id}


def undoable(d, c):
    """Only the version that runs now can be taken back, and only while its snapshot is kept."""
    return bool(c and d.step == "done" and c.wasm == d.wasm and c.wasm_hash == d.wasm_hash and d.snapshot in c.snapshot_labels)


@op("canister.deploy", at="canister", quiet=True)
def deployment_undo(principal, args):
    """Load the snapshot taken before deployment ``id``: the previous version, with its data as it was then."""
    c, d = find(Canister, args["canister"]), Deployment.load(str(int(args["id"])))
    if d is None or d.canister_id != c.canister_id or not undoable(d, c):
        raise ValueError("this deployment cannot be undone any more: another version runs now, or its snapshot is gone")
    check_free(c)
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
                "wasm", "wasm_hash", "previous", "previous_hash", "mode", "caller", "undone_by", "step", "log", "error", "restored")}}

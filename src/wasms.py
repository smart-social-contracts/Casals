import chain
import store
from auth import find, holds
from model import Wasm, check_kind, fitted, orchestra, page_of, size
from op import op

UPLOAD_SECS = 3600
HOLDS_MAX = 20  # uploads one principal keeps open at once
RETRY_SECS = 3600  # after a revoke the store refused (stopped, out of cycles): the sweep tries again

FIELDS = ("path", "sha256", "kind", "type", "memory_keep")


FILES_BYTES = 1_500_000  # UTF-8 bytes of one wasm_files reply, under the 2 MiB of a reply


@op("reader", read=True)
def wasm_list(principal, args):
    """One page of wasm rows (``wasms_from``, ``count``); ``next`` continues it."""
    got, nxt = page_of(Wasm, args, "wasms")
    wasms, nxt = fitted(got, nxt, lambda w: {"key": w.key, **{k: getattr(w, k) for k in FIELDS}})
    return {"wasms": wasms, "next": {"wasms": nxt}}


@op("wasm.authorize")
def wasm_authorize(principal, args):
    if "kind" in args:
        check_kind(args["kind"])
    existed = Wasm[args["key"]] is not None
    w = Wasm[args["key"]] or Wasm(key=args["key"])
    for key in FIELDS:
        if key in args:
            setattr(w, key, args[key])
    return {"key": w.key, "updated": existed}


@op("wasm.authorize")
def wasm_revoke(principal, args):
    find(Wasm, args["key"]).delete()


# The store's Commit permission is one per principal, for the whole canister, so it is revoked only when nothing holds
# it any more: an upload page ("upload:<id>") and the older begin/end pair ("begin") do not take it away from each
# other. Orchestra.store_writers keeps {principal: {holder: until}} in stable memory, so an upgrade forgets no grant.


def writers():
    return orchestra().store_writers


def revoke(who):
    """Take ``who``'s Commit on the store away; the error, if the store refused, else ""."""
    try:
        yield from store.permit(orchestra().store_id, who, False)
        return ""
    except Exception as e:
        return f"{who}: {str(e)[:200]}"


def retry_later(failed):
    """A grant the store did not take back stays out of store_writers, so the sweep's pass over the store's own list
    finds it again: arm that sweep, and say so once in the log."""
    if failed:
        chain.log(f"store Commit: {len(failed)} step(s) of the sweep did not go through, trying again in {RETRY_SECS} s: "
                  f"{failed[0]}")
        arm(RETRY_SECS)


def may_upload(who):
    return holds(who, "wasm.upload", "orchestra")


def expire(now):
    """End every hold that ran out, and every hold of a principal that may no longer upload; revoke the grant of each
    principal left with none. The errors of those the store refused."""
    held = writers()
    live = {who: {h: until for h, until in holders.items() if until > now} for who, holders in held.items()
            if may_upload(who)}
    live = {who: holders for who, holders in live.items() if holders}
    ended = [who for who in held if who not in live]
    if live != held:
        orchestra().store_writers = live
    failed = []
    for who in ended:
        failed += [e for e in [(yield from revoke(who))] if e]
    return failed


armed = []  # when the sweep timer that is set runs; heap only: the conductor sweeps when it starts


def arm(secs):
    """A sweep in ``secs``, unless one is set to run by then: one timer, however many holds."""
    now, due = chain.now(), chain.now() + secs
    if armed and now <= armed[0] <= due:
        return
    armed[:] = [due]
    chain.set_timer(secs, sweep)


def sweep():
    """On a timer, and when the conductor starts (after an upgrade too): end the holds that ran out, then revoke Commit
    from anyone else the store lets write except its controllers, such as a grant an earlier conductor kept only in
    memory. Arms itself again for the next hold to run out, and sooner after a revoke the store refused."""
    if armed and armed[0] <= chain.now():
        armed.clear()  # the sweep that was armed is this one; a stray earlier timer leaves the armed one in place
    store_id = orchestra().store_id
    if not store_id:
        return
    failed = yield from expire(chain.now())
    try:
        keep = set((yield from chain.status(store_id))["controllers"]) | {chain.self_id()}
    except Exception:
        keep = None  # the conductor cannot read the store's controllers: it leaves the store's own list as it is
    if keep is not None:
        try:
            listed = yield from store.permitted(store_id)
            failed = []  # a grant whose revoke failed above is still on the list, so this pass tries it again
        except Exception as e:
            listed, failed = [], failed + [f"the store's list: {str(e)[:200]}"]
        for who in listed:
            if who not in keep and who not in writers():  # read again: a hold may have begun meanwhile
                failed += [e for e in [(yield from revoke(who))] if e]
    retry_later(failed)
    ends = [until for holders in writers().values() for until in holders.values()]
    if ends:
        arm(max(1, min(ends) - chain.now()))


def check_room(principal):
    """Before an upload opens: a principal keeps at most HOLDS_MAX open at once."""
    now = chain.now()
    if sum(until > now for until in writers().get(principal, {}).values()) >= HOLDS_MAX:
        raise ValueError(f"{HOLDS_MAX} uploads of yours are open: finish or close one first")


def drop(who):
    """``who`` may no longer upload (a grant removed or narrowed): its holds end now and the store takes its Commit
    back, without waiting for the hour to run out."""
    if who in writers() and not may_upload(who):
        retry_later((yield from expire(chain.now())))


def hold(principal, holder):
    """Grant ``principal`` Commit on the store for ``holder``, for UPLOAD_SECS from now; returns until when."""
    now = chain.now()
    retry_later((yield from expire(now)))
    if holder not in writers().get(principal, {}):
        check_room(principal)
    held = writers()
    held.setdefault(principal, {})[holder] = now + UPLOAD_SECS
    orchestra().store_writers = held  # before the grant, so that a sweep meanwhile counts it
    yield from store.permit(orchestra().store_id, principal, True)
    arm(UPLOAD_SECS)
    return now + UPLOAD_SECS


def extend(principal, holder):
    """Another UPLOAD_SECS for a holder still working, without a call to the store; returns until when (0: gone)."""
    held = writers()
    if holder not in held.get(principal, {}):
        return 0
    held[principal][holder] = chain.now() + UPLOAD_SECS
    orchestra().store_writers = held
    return held[principal][holder]


def release(principal, holder):
    """``holder`` is done; the grant goes when nothing else of ``principal`` holds it."""
    held = writers()
    mine = held.get(principal, {})
    mine.pop(holder, None)
    if not mine:
        held.pop(principal, None)
    orchestra().store_writers = held
    failed = [e for e in [(yield from revoke(principal))] if e] if not mine else []
    retry_later(failed + (yield from expire(chain.now())))


@op("wasm.upload")
def wasm_upload_begin(principal, args):
    until = yield from hold(principal, "begin")
    return {"store_id": orchestra().store_id, "expires_at": until}


@op("wasm.upload")
def wasm_upload_end(principal, args):
    """Close the upload and report what the store holds: the one file at ``key``, every file under ``prefix``, or
    nothing when the call names neither.

    ``key`` is one call to the store. ``prefix`` pages through every key in the store, 100 a call, so it slows down
    as the store grows (4,573 keys on staging on 19 Dec 2026).
    """
    yield from release(principal, "begin")
    if args.get("key"):
        return {"files": (yield from store.file(orchestra().store_id, args["key"]))}
    if "prefix" not in args:
        return {"files": {}}
    files = yield from store.files(orchestra().store_id, args["prefix"])
    if size(files) > FILES_BYTES:
        raise ValueError(f"the files under {args['prefix']!r} take more than {FILES_BYTES} bytes to list: name a longer "
                         "prefix")
    return {"files": files}

import chain
import store
from auth import find
from model import Wasm, orchestra, page_of
from op import op

UPLOAD_SECS = 3600

FIELDS = ("path", "sha256", "kind", "type", "memory_keep")


@op("reader", read=True)
def wasm_list(principal, args):
    """One page of wasm rows (``wasms_from``, ``count``); ``next`` continues it."""
    got, nxt = page_of(Wasm, args, "wasms")
    return {"wasms": [{"key": w.key, **{k: getattr(w, k) for k in FIELDS}} for w in got], "next": {"wasms": nxt}}


@op("wasm.authorize")
def wasm_authorize(principal, args):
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


def expire(now):
    """Revoke the grant of every principal whose holds have all run out."""
    held = writers()
    ended = [who for who, holders in held.items() if max(holders.values(), default=0) <= now]
    if ended:
        orchestra().store_writers = {who: h for who, h in held.items() if who not in ended}
    for who in ended:
        yield from store.permit(orchestra().store_id, who, False)


def sweep():
    """On a timer, and when the conductor starts (after an upgrade too): end the holds that ran out, then revoke Commit
    from anyone else the store lets write except its controllers, such as a grant an earlier conductor kept only in
    memory. Arms itself again for the next hold to run out."""
    store_id = orchestra().store_id
    if not store_id:
        return
    yield from expire(chain.now())
    try:
        keep = set((yield from chain.status(store_id))["controllers"]) | {chain.self_id()}
        for who in (yield from store.permitted(store_id)):
            if who not in keep and who not in writers():  # read again: a hold may have begun meanwhile
                yield from store.permit(store_id, who, False)
    except Exception:
        pass  # the conductor cannot read the store's controllers: it leaves the store's own list as it is
    ends = [until for holders in writers().values() for until in holders.values()]
    if ends:
        chain.set_timer(max(1, min(ends) - chain.now()), sweep)


def hold(principal, holder):
    """Grant ``principal`` Commit on the store for ``holder``, for UPLOAD_SECS from now; returns until when."""
    now = chain.now()
    yield from expire(now)
    held = writers()
    held.setdefault(principal, {})[holder] = now + UPLOAD_SECS
    orchestra().store_writers = held  # before the grant, so that a sweep meanwhile counts it
    yield from store.permit(orchestra().store_id, principal, True)
    chain.set_timer(UPLOAD_SECS, sweep)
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
    if not mine:
        yield from store.permit(orchestra().store_id, principal, False)
    yield from expire(chain.now())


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
    return {"files": (yield from store.files(orchestra().store_id, args["prefix"]))}

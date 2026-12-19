import chain
import store
from auth import find
from model import Wasm, orchestra, page_of
from op import op

UPLOAD_SECS = 3600
# principal -> {holder: until}. The store's Commit permission is one per principal, for the whole canister, so it is
# revoked only when nothing holds it any more: an upload page ("upload:<id>") and the older begin/end pair ("begin")
# no longer take it away from each other. In memory: an upgrade forgets it, and the grant stays until the next sweep.
holds = {}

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


def expire(now):
    for who in list(holds):
        holds[who] = {h: until for h, until in holds[who].items() if until > now}
        if not holds[who]:
            del holds[who]
            yield from store.permit(orchestra().store_id, who, False)


def hold(principal, holder):
    """Grant ``principal`` Commit on the store for ``holder``, for UPLOAD_SECS from now; returns until when."""
    now = chain.now()
    yield from expire(now)
    yield from store.permit(orchestra().store_id, principal, True)
    holds.setdefault(principal, {})[holder] = now + UPLOAD_SECS
    return holds[principal][holder]


def extend(principal, holder):
    """Another UPLOAD_SECS for a holder still working, without a call to the store; returns until when (0: gone)."""
    if holder not in holds.get(principal, {}):
        return 0
    holds[principal][holder] = chain.now() + UPLOAD_SECS
    return holds[principal][holder]


def release(principal, holder):
    """``holder`` is done; the grant goes when nothing else of ``principal`` holds it."""
    mine = holds.get(principal, {})
    mine.pop(holder, None)
    if not mine:
        holds.pop(principal, None)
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

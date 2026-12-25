"""An upload: artifacts sent to the store from one browser page, kept as a row with an id, so its page
(/artifacts/upload/<id>) shows what was sent, by whom and with which sha256, also after that page closed.

The browser does the sending (create_batch, create_chunk, commit_batch on the store). The conductor grants it the
store's Commit permission for the upload, records each artifact as the page reports it, and reads each WASM's sha256
back from the store itself, so the record does not rest on the page's word for it."""

import chain
import store
import wasms
from model import Event, Upload, clip, orchestra
from op import op

ITEMS_MAX = 25  # one row holds them all, and every read of it parses it whole
TARGET_MAX = 512  # UTF-8 bytes of an artifact's target, and of its name at most 120
ERROR_MAX = 300
KINDS = ("wasm", "bundle")
REPORTED = ("sending", "done", "failed", "skipped")
HEX = set("0123456789abcdef")  # Basilisk's `re` has no compile


def holder(u):
    return f"upload:{u._id}"


def load(id):
    u = Upload.load(str(int(id)))
    if u is None:
        raise ValueError(f"no upload {id}")
    return u


def own(principal, id):
    u = load(id)
    if u.caller != principal:
        raise ValueError(f"upload {id} belongs to someone else")
    return u


def checked(items):
    if not isinstance(items, list) or not 1 <= len(items) <= ITEMS_MAX:
        raise ValueError(f"an upload takes 1 to {ITEMS_MAX} artifacts")
    out = []
    for it in items:
        kind, target, sha = it.get("kind"), str(it.get("target", "")), str(it.get("sha256", ""))
        if len(target.encode()) > TARGET_MAX:
            raise ValueError(f"a target is at most {TARGET_MAX} bytes")
        if kind not in KINDS:
            raise ValueError(f"kind is one of {', '.join(KINDS)}")
        if kind == "wasm" and not target.startswith("/wasm/"):
            raise ValueError(f"a WASM goes under /wasm/, not {target!r}")
        if kind == "bundle" and (not target or target.startswith(("/", "wasm/")) or ".." in target.split("/")):
            raise ValueError(f"{target!r} is not a bundle namespace")
        if len(sha) != 64 or not set(sha) <= HEX:
            raise ValueError(f"{target}: sha256 is 64 hex digits")
        out.append({"name": clip(str(it.get("name") or target), 120), "kind": kind, "target": target,
                    "size": int(it.get("size", 0)), "sha256": sha, "state": "waiting"})
    return out


def view(u):
    return {"id": int(u._id), "caller": u.caller, "started": u.started, "seen": u.seen, "ended": u.ended,
            "items": u.items, "now": chain.now()}


@op("wasm.upload", quiet=True)
def upload_start(principal, args):
    """Open an upload of ``items`` and grant the caller write access to the store for it. With ``id`` instead, take
    up again an upload of the caller's own whose page had closed: the artifacts it had not sent wait again."""
    now = chain.now()
    if args.get("id") is not None:
        u = own(principal, args["id"])
        u.items = [{**it, "state": "waiting"} if it["state"] not in ("done", "skipped") else it for it in u.items]
        u.ended = 0
    else:
        items = checked(args.get("items"))
        wasms.check_room(principal)
        u = Upload(caller=principal, started=now, items=items)
        Event(type="upload_started", caller=principal, ts=now,
              payload={"upload": int(u._id), "artifacts": [it["name"] for it in u.items]})
    u.seen = now
    until = yield from wasms.hold(principal, holder(u))
    return {"id": int(u._id), "store_id": orchestra().store_id, "expires_at": until}


@op("wasm.upload", quiet=True)
def upload_item(principal, args):
    """The page reports artifact ``index`` as sending, done, failed or skipped (already in the store). A WASM reported
    done is read back from the store here: a sha256 other than the one declared marks it failed."""
    u = own(principal, args["id"])
    i, state = int(args["index"]), args["state"]
    if u.ended:
        raise ValueError(f"upload {u._id} has ended")
    if state not in REPORTED or not 0 <= i < len(u.items):
        raise ValueError("no such artifact or state")
    it = u.items[i]
    found = {}
    if state == "done" and it["kind"] == "wasm":
        got = yield from store.file(orchestra().store_id, it["target"])
        found["store_sha256"] = got.get(it["target"], {}).get("sha256", "")
        if found["store_sha256"] != it["sha256"]:
            state, found["error"] = "failed", f"the store holds sha256 {found['store_sha256'][:12] or 'nothing'}, not {it['sha256'][:12]}"
    elif state == "done" and it["kind"] == "bundle":
        found["store_sha256"] = str(args.get("store_sha256", ""))
        found["files"] = int(args.get("files", 0))
    if state == "failed" and "error" not in found:
        found["error"] = clip(str(args.get("error", "")), ERROR_MAX)
    # Read the row again after the call to the store: another report may have been saved meanwhile.
    u = load(args["id"])
    items = u.items
    items[i] = {**items[i], **found, "state": state, "at": chain.now()}
    u.items, u.seen = items, chain.now()
    wasms.extend(principal, holder(u))
    return {"item": items[i]}


@op("wasm.upload", quiet=True)
def upload_finish(principal, args):
    """The page is done: the write access goes, and what was not sent is marked stopped."""
    u = own(principal, args["id"])
    yield from wasms.release(principal, holder(u))
    if not u.ended:
        u.items = [{**it, "state": "stopped"} if it["state"] in ("waiting", "sending") else it for it in u.items]
        u.ended = u.seen = chain.now()
        counts = {}
        for it in u.items:
            counts[it["state"]] = counts.get(it["state"], 0) + 1
        Event(type="upload_finished", caller=principal, ts=u.ended, payload={"upload": int(u._id), **counts, "artifacts": [
            f"{it['name']} {it['state']}" + (f" sha256 {it['sha256'][:12]}" if it["state"] == "done" else "") for it in u.items][:ITEMS_MAX]})
    return view(u)


@op("reader", read=True)
def upload_get(principal, args):
    return view(load(args["id"]))

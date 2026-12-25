import json

import chain
import rounds
from auth import authorize
from model import Canister, Event, first

OPS = {}
# Kept out of the audit: an access code, and a member's notification address (me_set), which only the readers of
# contacts see (orchestra_get).
SECRET = {"code", "email"}
# Basilisk stubs the `types` module.
GENERATOR = type((lambda: (yield))())


def op(perm, at=None, read=False, monitor=False, quiet=False):
    # read: a query, so it cannot call other canisters. quiet: an update that is not audited.
    def wrap(fn):
        OPS[fn.__name__] = {"fn": fn, "perm": perm, "at": at, "read": read, "monitor": monitor, "quiet": quiet}
        return fn
    return wrap


def dispatch(fn, arg):
    name = fn.__name__
    spec = OPS[name]
    try:
        args = json.loads(arg or "{}")
        principal = chain.caller()
        if not spec["read"]:
            rounds.kick()
        authorize(principal, spec, args)
        out = spec["fn"](principal, args)
        if isinstance(out, GENERATOR):
            out = yield from out
        out = out or {}
        if not (spec["read"] or spec["quiet"]):
            audit(name, principal, args, out)
        return json.dumps({"ok": True, **out})
    except KeyError as e:
        return json.dumps({"ok": False, "error": f"missing {e}"})
    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)})


def audit(name, principal, args, out):
    payload = {k: v for k, v in args.items() if k not in SECRET}
    if len(json.dumps(payload)) > 2000:
        payload = {"keys": sorted(payload)}
    cid = out.get("canister_id", "")
    row = first(Canister, "canister_id", cid) if cid else None
    Event(type=name, caller=principal, canister_id=cid, stand_id=row.stand._id if row and row.stand else "",
          payload=payload, ts=chain.now())


def run(gen):
    try:
        next(gen)
    except StopIteration as done:
        return done.value
    raise RuntimeError("a query cannot call other canisters")

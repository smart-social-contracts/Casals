import chain
import rounds
from auth import ARG_MAX, SMALL_ARG_MAX, authorize, too_large
from model import Canister, Event, clip, first, hide_checksums, loads, size, wire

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
        principal = chain.caller()
        if too_large(principal, len(arg.encode())):
            raise ValueError(f"an argument is at most {ARG_MAX} bytes, and {SMALL_ARG_MAX} from a caller without a grant")
        args = loads(arg or "{}")
        args = Args(args) if isinstance(args, dict) else args
        if not spec["read"]:
            rounds.kick()
        authorize(principal, spec, args)
        out = spec["fn"](principal, args)
        if isinstance(out, GENERATOR):
            out = yield from out
        out = out or {}
        if not (spec["read"] or spec["quiet"]):
            audit(name, principal, args, out)
        return wire({"ok": True, **out})
    except KeyError as e:
        return wire({"ok": False, "error": f"missing {e}"})
    except Exception as e:
        return wire({"ok": False, "error": str(e)})


class Args(dict):
    """An op's arguments, noting which of them the op and its permission check read: those are the op's own."""

    def __init__(self, args):
        super().__init__(args)
        self.read = set()

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __contains__(self, key):
        self.read.add(key)
        return super().__contains__(key)

    def items(self):
        self.read.update(super().keys())
        return super().items()


AUDIT_MAX = 2000  # UTF-8 bytes of an event's payload
CUT = 160  # UTF-8 bytes kept of an argument of the op that does not fit whole


def kept(args):
    """What an event keeps of an op's arguments, at most AUDIT_MAX bytes: all of them when they fit. Else the op's own
    arguments first and the smallest first, each whole while it fits, else its first CUT bytes as JSON with its size;
    then whatever else fits whole. The count of arguments left out is under "(dropped)". No access-code checksum is
    kept but the op's own ``principal`` (a grant op's slot, which orchestra_events shows to who may assign it): one in
    a list of grants (orchestra_up) is kept as ``sha256:hidden``."""
    payload = {k: v if k == "principal" else hide_checksums(v) for k, v in dict.items(args) if k not in SECRET}
    if size(payload) <= AUDIT_MAX:
        return payload
    read = getattr(args, "read", set())
    sizes = {k: size({k: v}) for k, v in payload.items()}
    out, left, dropped = {}, AUDIT_MAX - size({"(dropped)": len(payload)}), 0
    for k in sorted(payload, key=lambda k: (k not in read, sizes[k])):
        if sizes[k] <= left:
            out[k], left = payload[k], left - sizes[k]
            continue
        short = {"cut": clip(wire(payload[k]), CUT), "bytes": size(payload[k])} if k in read else None
        if short and size({k: short}) <= left:
            out[k], left = short, left - size({k: short})
        else:
            dropped += 1
    if dropped:
        out["(dropped)"] = dropped
    return out


def audit(name, principal, args, out):
    payload = kept(args)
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

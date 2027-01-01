import hashlib
import os
import re

import ids

ANONYMOUS = "2vxsx-fae"
SELF = "conductor"
state = {}


def reset():
    state.clear()
    state.update(caller=ANONYMOUS, controllers={"ctl"}, now=1_700_000_000, timers=[], balance=10**14,
                 canisters={}, store={}, replies={}, fail={}, trap={}, calls=[])


class Trap(BaseException):
    """A canister trap: no except clause sees it, and the message's changes since its last await are undone."""


def _rounds_heap():
    import rounds

    return {"queue": list(rounds.queue), "armed": list(rounds.armed), "running": dict(rounds.running),
            "timers": list(state["timers"])}


def _roll_back(saved):
    import rounds

    rounds.queue[:], rounds.armed[:], state["timers"][:] = saved["queue"], saved["armed"], saved["timers"]
    rounds.running.clear()
    rounds.running.update(saved["running"])


def gen(fn):
    def run(*args, **kwargs):
        state["calls"].append((fn.__name__,) + args)
        if fn.__name__ in state["fail"]:
            raise Exception(state["fail"].pop(fn.__name__))
        if fn.__name__ in state["trap"]:
            raise Trap(state["trap"].pop(fn.__name__))
        return fn(*args, **kwargs)
        yield
    run.__name__ = fn.__name__
    return run


def caller():
    return state["caller"]


def canonical(text, what="principal"):
    """Test ids are lower-case words joined by dashes, as real principals are; the real rule, from the principal's
    bytes, is ids.canonical (test_ids.py)."""
    if not (isinstance(text, str) and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", text)):
        raise ValueError(f"{what} {text!r} is not a principal in its canonical text")
    return text


def subnet(value):
    return ids.subnet(value, canonical)


def is_canister_id(text):
    """The test world's ids are canister ids, but for a user principal (``user-…``) and the anonymous principal."""
    return text != ANONYMOUS and not text.startswith("user-")


def is_controller(principal):
    return principal in state["controllers"]


def self_id():
    return SELF


def now():
    return state["now"]


def instructions():
    """0, or what a test counts (``state["instructions"]``, a number or a function)."""
    spent = state.get("instructions", 0)
    return spent() if callable(spent) else spent


def balance():
    return state["balance"]


def log(text):
    state.setdefault("log", []).append(text)


def set_timer(secs, cb):
    state["timers"].append((secs, cb))


def run_timers():
    import op

    while due := [t for t in state["timers"] if t[0] < 60]:
        state["timers"].remove(due[0])
        state["committed"] = _rounds_heap()
        try:
            op.run(due[0][1]())
        except Trap:
            _roll_back(state["committed"])


def run_watchdogs():
    for t in [t for t in state["timers"] if t[0] >= 60]:
        state["timers"].remove(t)
        t[1]()


@gen
def commit():
    state["committed"] = _rounds_heap()


def gather(gens):
    """One after another, so a test sees a fixed order; as chain.gather does, every one runs before an error is raised."""
    state["calls"].append(("gather", len(gens)))
    results = []
    for g in gens:
        try:
            results.append((yield from g))
        except Exception as e:
            results.append(e)
    failed = [r for r in results if isinstance(r, Exception)]
    if failed:
        raise failed[0]
    return results


def canister(cid, need_control=True):
    c = state["canisters"][cid]
    if need_control and SELF not in c["controllers"]:
        raise Exception(f"conductor does not control {cid}")
    return c


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(candid):
    return candid.encode()


@gen
def random_bytes():
    return os.urandom(32)


@gen
def create(controllers, cycles, subnet=""):
    cid = f"can-{len(state['canisters']) + 1}"
    state["balance"] -= cycles
    state["canisters"][cid] = {"controllers": list(controllers), "cycles": cycles, "module_hash": "", "status": "running",
                               "subnet": subnet, "snapshots": {}, "viewers": [], "logs": "controllers", "arg": None}
    return cid


@gen
def status(cid):
    c = canister(cid)
    return {k: c[k] for k in ("status", "cycles", "module_hash", "controllers")}


@gen
def update_settings(cid, controllers=None, freezing=None, viewers=None, log_viewers=None):
    c = canister(cid)
    c["controllers"] = list(controllers) if controllers is not None else c["controllers"]
    c["viewers"] = viewers or c["viewers"]
    # "public", "controllers" (the IC's default), or the allowed viewers besides the controllers.
    c["logs"] = (list(log_viewers) or "controllers") if log_viewers is not None else c["logs"]


@gen
def lifecycle(cid, method):
    c = canister(cid)
    if method == "delete_canister":
        del state["canisters"][cid]
    c["status"] = {"start_canister": "running", "stop_canister": "stopped"}.get(method, c["status"])


@gen
def install(cid, wasm, wasm_hash, arg, mode):
    if sha(wasm) != wasm_hash:
        raise Exception("wasm_module_hash mismatch")
    canister(cid).update(module_hash=wasm_hash, arg=arg, mode=mode)


@gen
def install_code(cid, wasm):
    canister(cid)["module_hash"] = sha(wasm)


@gen
def logs(cid):
    c = canister(cid, need_control=False)
    if not ({"conductor"} & {*c["controllers"], *(c["logs"] if isinstance(c["logs"], list) else [])}):
        raise Exception("call failed: Rejection code 4, Caller conductor is not allowed to access canister logs")
    state.get("on_log", list)()
    return [{"idx": i, "ts": i, "text": text} for i, text in enumerate(c.get("log", []))]


@gen
def snapshots(cid):
    c = canister(cid)
    return [{"id": s, "taken_at": i, "size": 1} for i, s in reversed(list(enumerate(c["snapshots"])))]


@gen
def snapshot(cid, action, snap=""):
    c = canister(cid)
    if action == "take":
        state["snap_seq"] = state.get("snap_seq", 0) + 1
        snap = f"snap-{state['snap_seq']}"
        c["snapshots"][snap] = c["module_hash"]
        return snap
    if action == "load":
        c["module_hash"] = c["snapshots"][snap]
    else:
        del c["snapshots"][snap]


@gen
def deposit(cid, cycles):
    state["balance"] -= cycles
    state["canisters"][cid]["cycles"] += cycles


@gen
def deposit_account(owner, cycles):
    state["balance"] -= cycles
    state.setdefault("accounts", {})[owner] = state.get("accounts", {}).get(owner, 0) + cycles


@gen
def convert_icp():
    minted, state["icp"] = state.get("icp", 0) * 100, 0
    state["balance"] += minted
    return minted


@gen
def subnets():
    return ["sub-a", "sub-b"]


@gen
def call(cid, method, candid="()", cycles=0):
    if method == "sweep":
        amount = state["canisters"][cid]["cycles"] - 100_000_000_000
        state["canisters"][cid]["cycles"] -= amount
        state["balance"] += amount
        return "()"
    reply = state["replies"][(cid, method)]
    return reply(candid) if callable(reply) else reply


@gen
def call_text(cid, method, arg=None):
    reply = state["replies"][(cid, method)]
    return reply(arg) if callable(reply) else reply


def assets(cid):
    return state["store"] if cid == "store" else canister(cid).setdefault("assets", {})


class Changed(ValueError):
    """store.Changed, as the fake store raises it."""

    def __init__(self, key, found):
        super().__init__(f"store file {key} is {found[:12] or 'without a sha256'}")
        self.key, self.found = key, found


@gen
def read(cid, key, sha256=None):
    """As store.read: with ``sha256``, the store's own hash of the file must be it."""
    data = assets(cid)[key]
    if sha256 is not None and sha(data) != sha256:
        raise Changed(key, sha(data))
    return data


@gen
def files(cid, prefix=""):
    return {k: {"sha256": sha(v), "type": "application/octet-stream"} for k, v in assets(cid).items() if k.startswith(prefix)}


@gen
def file(cid, key):
    if key not in assets(cid):
        return {}
    data = assets(cid)[key]
    return {key: {"sha256": sha(data), "type": "application/octet-stream", "size": len(data)}}


@gen
def apply(cid, puts, deletes):
    for f in puts:
        assets(cid)[f["key"]] = f["data"]
        state.setdefault("props", {})[(cid, f["key"])] = f["props"]
    for key in deletes:
        del assets(cid)[key]


@gen
def permitted(store_id):
    return [p for p, allow in state.get("permits", {}).items() if allow]


@gen
def permit(store_id, principal, allow):
    state.setdefault("permits", {})[principal] = allow

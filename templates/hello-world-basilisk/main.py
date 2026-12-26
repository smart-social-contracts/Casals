"""Hello-world canister — Basilisk (Python on the IC).

The smallest useful Basilisk canister, plus the one thing a stand's backend
must be able to do in a Casals orchestra: **vote on its own Baton**. The
stand's Baton lists this canister as a commander (`$stand.backend` in the
sheet), so an upgrade the team proposes only runs once this canister approves
it — "the team advises, the user decides". `actions`, `approve` and `reject`
are that vote. There is no `propose`: proposing is the team's side
(`casals upgrade --wasm`).

The vote is the user's: `approve`, `reject` and `set_canister_config_json`
answer only a controller of this canister, or the owner a controller names
(config key `owner`, a principal). Anyone else, the anonymous principal
included, is refused, so no one else casts or blocks this stand's vote.

Config (the Baton's id, set by the sheet's `config` item, and the owner) lives
in stable memory so it survives the upgrades it is there to approve. Build with
`make build-templates`.
"""

import json

from basilisk import (
    Async,
    CallResult,
    Principal,
    Service,
    StableBTreeMap,
    ic,
    query,
    service_query,
    service_update,
    text,
    update,
)
from ic_python_logging import get_logger

# Opt into Basilisk's built-in introspection endpoints so Casals can drive them
# from the dashboard:
#   __browse__ — read-only data introspection (public @query)
#   __shell__  — run Python inside the canister (controller-only @update)
__basilisk_features__ = ["shell", "browse"]


__version__ = "1.5.0"

# The ic-basilisk-toolkit logger writes to the canister log (ic0.debug_print),
# fetchable via the management canister's fetch_canister_logs / `icp canister
# logs`. Logs are only recorded during replicated execution, so `greet` is an
# @update (a non-replicated @query call would not be logged).
_log = get_logger("hello-world")


@query
def health_check() -> text:
    return '{"status":"ok"}'


@update
def greet(name: text) -> text:
    _log.info("greet called with name=" + name)
    return "Hello, " + name + "! (v" + __version__ + ")"


# ── Config ────────────────────────────────────────────────────────────────────
# The same text-JSON protocol product canisters use, so a sheet's `config`
# items converge against it:
#   {"method": "set_canister_config_json", "args": {"baton": "$stand.baton"},
#    "converged_when": {"query": "get_canister_config_json", "equals_args": true}}
# Stable: an upgrade (which this canister approves through that very Baton)
# must not forget where the Baton is.

_store = StableBTreeMap[text, text](memory_id=1, max_key_size=64, max_value_size=4096)
_CONFIG_KEY = "config"


def _config() -> dict:
    raw = _store.get(_CONFIG_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


_ANONYMOUS = "2vxsx-fae"
_REFUSED = "only a controller of this canister or its owner may do this"


_B32 = "abcdefghijklmnopqrstuvwxyz234567"


def _crc32(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def _principal_text(raw: bytes) -> str:
    data = _crc32(raw).to_bytes(4, "big") + raw
    bits = "".join(format(b, "08b") for b in data)
    bits += "0" * (-len(bits) % 5)
    s = "".join(_B32[int(bits[i:i + 5], 2)] for i in range(0, len(bits), 5))
    return "-".join(s[i:i + 5] for i in range(0, len(s), 5))


def _is_principal(value: str) -> bool:
    """Whether ``value`` is a principal's text: base32 in groups of five, its CRC-32 first. Checked here in plain
    Python: the canister's Principal.from_str keeps any text."""
    s = value.replace("-", "")
    if not s or len(value) > 63 or any(c not in _B32 for c in s):
        return False
    bits = "".join(format(_B32.index(c), "05b") for c in s)
    data = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits) - len(bits) % 8, 8))
    return 4 <= len(data) <= 33 and _principal_text(data[4:]) == value


def _allowed() -> bool:
    """A controller of this canister, or the owner a controller named; never the anonymous principal."""
    caller = ic.caller()
    if caller.to_str() == _ANONYMOUS:
        return False
    if ic.is_controller(caller):
        return True
    owner = _config().get("owner")
    return isinstance(owner, str) and owner != "" and owner == caller.to_str()


@update
def set_canister_config_json(args: text) -> text:
    """Only a controller names the owner; its value is a principal, or "" for none."""
    if not _allowed():
        return _err(_REFUSED)
    patch = json.loads(args) if args else {}
    if not isinstance(patch, dict):
        return _err("expected a JSON object")
    if "owner" in patch:
        if not ic.is_controller(ic.caller()):
            return _err("only a controller of this canister names its owner")
        owner = patch["owner"]
        if not isinstance(owner, str):
            return _err('owner must be a principal, or "" for none')
        if owner and not _is_principal(owner):
            return _err('owner must be a principal, or "" for none')
    cfg = _config()
    cfg.update(patch)
    _store.insert(_CONFIG_KEY, json.dumps(cfg))
    return json.dumps({"success": True})


@query
def get_canister_config_json() -> text:
    return json.dumps(_config())


# ── Baton client ──────────────────────────────────────────────────────────────
# The Baton speaks text-JSON. This canister is one of its commanders, so calls
# made *from here* carry the vote; the frontend talks to this canister, never
# to the Baton, for anything that changes state.

class Baton(Service):
    @service_query
    def list_actions(self) -> text: ...

    @service_update
    def submit_approval(self, action_id: text) -> text: ...

    @service_update
    def reject_action(self, action_id: text) -> text: ...


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message})


def _baton():
    bid = (_config().get("baton") or "").strip()
    if not bid:
        raise Exception("no baton configured: set_canister_config_json {\"baton\": <canister id>}")
    return Baton(Principal.from_str(bid))


def _reply(res: CallResult) -> str:
    """The Baton's own JSON reply, or an error envelope when the call failed."""
    err = getattr(res, "Err", None)
    ok = getattr(res, "Ok", None)
    if ok is None and err is not None:
        return _err(f"baton call failed: {err}")
    return ok if isinstance(ok, str) else json.dumps(ok)


@update
def actions() -> Async[text]:
    """The Baton's action list (`list_actions`), as the Baton returns it.
    An update, not a query: a query cannot make inter-canister calls."""
    try:
        res: CallResult[text] = yield _baton().list_actions()
        return _reply(res)
    except Exception as e:
        return _err(str(e))


@update
def approve(action_id: text) -> Async[text]:
    """Cast this stand's vote for a pending Baton action (`submit_approval`).
    Once the Baton's quorum is met it runs the pipeline on its own."""
    if not _allowed():
        return _err(_REFUSED)
    try:
        _log.info("approve action " + action_id)
        res: CallResult[text] = yield _baton().submit_approval(action_id.strip())
        return _reply(res)
    except Exception as e:
        return _err(str(e))


@update
def reject(action_id: text) -> Async[text]:
    """Reject a pending Baton action (`reject_action`)."""
    if not _allowed():
        return _err(_REFUSED)
    try:
        _log.info("reject action " + action_id)
        res: CallResult[text] = yield _baton().reject_action(action_id.strip())
        return _reply(res)
    except Exception as e:
        return _err(str(e))

"""Commander capability checks."""

import json

from models import decode_record

ANONYMOUS_PRINCIPAL = "2vxsx-fae"  # whoever signs nothing


def refuse_anonymous(principal: str, as_what: str) -> None:
    """The anonymous principal is never written as one who commands or reads the baton: anyone could act as it.
    A row that holds it from before still loads, and the top commander can remove it."""
    if str(principal or "").strip() == ANONYMOUS_PRINCIPAL:
        raise ValueError(f"the anonymous principal cannot be {as_what}: anyone could act as it")


class AuthError(Exception):
    pass


def _commander_map(store) -> dict[str, dict]:
    out = {}
    for key in store.keys():
        out[key] = decode_record(store[key])
    return out


def get_top_commander(config_store) -> str:
    raw = config_store.get("top_commander")
    if not raw:
        raise AuthError("top commander not configured")
    return raw


def is_top_commander(caller: str, config_store) -> bool:
    try:
        return caller == get_top_commander(config_store)
    except AuthError:
        return False


def get_commander(caller: str, commanders_store) -> dict | None:
    raw = commanders_store.get(caller)
    if raw is None:
        return None
    return decode_record(raw)


def has_capability(caller: str, capability: str, commanders_store, config_store) -> bool:
    if is_top_commander(caller, config_store):
        return True
    cmd = get_commander(caller, commanders_store)
    if cmd is None:
        return False
    caps = set(cmd.get("capabilities") or [])
    return capability in caps


def require_capability(caller: str, capability: str, commanders_store, config_store) -> None:
    if not has_capability(caller, capability, commanders_store, config_store):
        raise AuthError(f"missing capability: {capability}")


MAX_READERS = 16


def parse_readers(value) -> list[str]:
    """``set_config`` ``readers``: principals (text) that may read the baton's
    state without being commanders. Sorted, without duplicates."""
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        raise ValueError("readers must be a list of principal texts")
    readers = sorted({p.strip() for p in value if p.strip()})
    if len(readers) > MAX_READERS:
        raise ValueError(f"readers holds at most {MAX_READERS} principals")
    for p in readers:
        if len(p) > 63 or not all(c.isalnum() or c == "-" for c in p) or p != p.lower():
            raise ValueError(f"not a principal: {p!r}")
        refuse_anonymous(p, "a reader")
    return readers


def config_readers(config_store) -> list[str]:
    try:
        return json.loads(config_store.get("readers") or "[]")
    except ValueError:
        return []


# The largest argument the Baton takes in an ingress call: a proposal's payload, which an action keeps up to 500 KB of,
# and anything else.
PROPOSAL_ARG_MAX = 520_000
INGRESS_ARG_MAX = 64_000
# Updates that only read, which anyone may call while public_read is on.
PUBLIC_READ_UPDATES = ("list_snapshots",)


def ingress_refusal(caller: str, method: str, size: int, config_store, commanders_store, is_controller: bool = False,
                    public_read: bool = False) -> str:
    """Why the Baton refuses an ingress call before it runs it (inspect_message), "" to take it. It takes calls only
    from those its methods answer: its top commander, its commanders, its readers, its commander-policy delegates and
    its controllers, and anyone for a read while public_read is on; and an argument no larger than its method takes.
    Each method still checks its caller itself: calls from other canisters are not inspected."""
    most = PROPOSAL_ARG_MAX if method.startswith("propose_") else INGRESS_ARG_MAX
    if size > most:
        return f"{method} takes an argument of at most {most} bytes"
    if public_read and method in PUBLIC_READ_UPDATES:
        return ""
    if is_controller or is_top_commander(caller, config_store) or commanders_store.contains_key(caller):
        return ""
    if caller in config_readers(config_store):
        return ""
    from policy import find_delegate, parse_policy  # it imports this module

    try:
        policy = parse_policy(config_store.get("commander_policy"))
    except AuthError:
        policy = None
    if policy and find_delegate(caller, policy) is not None:
        return ""
    return "the Baton takes calls from its commanders, readers, commander-policy delegates and controllers only"


def require_top_commander(caller: str, config_store) -> None:
    if not is_top_commander(caller, config_store):
        raise AuthError("top commander only")

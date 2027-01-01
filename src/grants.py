import hashlib

import chain
from auth import HTTP_ARG_MAX, KEYS, Unauthorized, chain_of, check_delegation, find, grants, holds, keys, known, \
    reader_scopes, readable, too_large
from model import Canister, Grant, clip, fitted, loads, matching, orchestra, page_of, size, wire
import wasms
from op import op

CLAIM_LIMIT, CLAIM_WINDOW = 5, 3600
# Checksums of access codes that have been public: off a local network they open nothing. The same list as
# casals_cli/access_code.py PUBLISHED_ACCESS_CODE_CHECKSUMS (test_grants.py checks that they agree).
PUBLIC_CODES = frozenset({
    "sha256:ccadbf8d475e57765abdd4150b80abaa1cf0467e2c79b2f7f4adebc53d9b0e31",
    "sha256:0ee72a3fff6256024f93326689d0ac6e371020c41cfa925c30e4dfa63b4d9980",
    "sha256:9f312373a497a0003c581ff02e92aa3cf3d27003fd94976119825eab140f7c1d",  # the code docs/OPERATIONS.md shows
})
REPLY_MAX = 4096  # UTF-8 bytes of a call_canister reply shown
REPLY_BYTES = 1_000_000  # UTF-8 bytes of a canister_browse reply passed on
failures = {}


def checksum(code):
    return "sha256:" + hashlib.sha256(code.strip().encode()).hexdigest()


def local():
    """Whether the orchestra runs on a local replica, as its sheet's network says (`casals up` stores it). A conductor
    that cannot tell, one carried over from an earlier release say, is not local."""
    return orchestra().network == "local"


def grantee(text):
    """A grant goes to a principal in its canonical text, or to the slot of an access code's checksum."""
    if text.startswith("sha256:") and len(text) == 71 and set(text[7:]) <= set("0123456789abcdef"):
        if text in PUBLIC_CODES and not local():
            raise ValueError("that access code has been public, so it opens nothing here: mint a new one with "
                             "`casals code new`")
        return text
    return chain.canonical(text, "principal")


def upsert(scope, principal):
    key = f"{scope}|{principal}"
    return Grant[key] or Grant(key=key, scope=scope, principal=principal)


def rescope(old, new):
    for g in matching(Grant, "scope", old):
        if new:
            moved = upsert(new, g.principal)
            moved.permissions, moved.calls = g.permissions, g.calls
        g.delete()


def view(g, principal):
    hidden = g.principal.startswith("sha256:") and not holds(principal, "grant.assign", g.scope)
    return {"scope": g.scope, "principal": "sha256:hidden" if hidden else g.principal,
            "permissions": g.permissions, "calls": g.calls}


def held_calls(principal, scope):
    above = chain_of(scope)
    return [c for g in grants(principal) if g.scope in above for c in g.calls]


@op("reader", read=True)
def grant_list(principal, args):
    """One page of grants (``grants_from``, ``count``); ``next`` continues it."""
    scopes = reader_scopes(principal)
    got, nxt = page_of(Grant, args, "grants")
    grants, nxt = fitted(got, nxt, lambda g: view(g, principal) if readable(scopes, g.scope) else None)
    return {"grants": grants, "next": {"grants": nxt}}


@op("grant.assign", at="scope")
def grant_set(principal, args):
    scope, target = args["scope"], grantee(args["principal"].strip())
    given = args.get("permissions", [])
    if not isinstance(given, list) or not all(isinstance(p, str) for p in given):
        raise ValueError("permissions must be a list of permission names")
    perms = sorted(set(given))
    calls = [{"canister_id": chain.canonical(c["canister_id"], "canister_id"), "method": c["method"]}
             for c in args.get("calls", [])]
    unknown = set(perms) - KEYS - {"*"}
    if unknown:
        raise ValueError(f"unknown permissions: {', '.join(sorted(unknown))}")
    check_delegation(principal, scope, target, perms)
    mine = held_calls(principal, scope)
    if not chain.is_controller(principal) and "*" not in keys(principal, scope) and any(c not in mine for c in calls):
        raise Unauthorized("cannot grant calls you do not hold")
    g = upsert(scope, target)
    g.permissions, g.calls = perms, calls
    yield from ended(target)


def ended(target):
    """What ``target`` holds of the store ends with the grant that let it upload."""
    yield from wasms.drop(target)


@op("grant.assign", at="scope")
def grant_remove(principal, args):
    scope, target = args["scope"], args["principal"].strip()
    check_delegation(principal, scope, target, [])
    g = Grant[f"{scope}|{target}"]
    if g is None:
        raise ValueError(f"no grant for '{target}' at {scope}")
    g.delete()
    yield from ended(target)


CODE_MAX = 256  # characters of an access code: anyone signed in sends one, and it is hashed


def slot_of(code):
    """The grantee that stands for ``code``, which can be an access code of this orchestra."""
    if not isinstance(code, str) or len(code) > CODE_MAX:
        raise ValueError(f"an access code is text of at most {CODE_MAX} characters")
    slot = checksum(code)
    if slot in PUBLIC_CODES and not local():
        raise Exception("this access code has been public, so it opens nothing here; ask for a new one")
    return slot


def redeemable(arg):
    """Whether ``arg()``, an argument of grant_claim, holds an access code that waits to be claimed. It loads no grant."""
    try:
        return Grant.count_by("principal", slot_of(loads(arg())["code"])) > 0
    except Exception:
        return False


def takes(principal, method, size, arg):
    """Whether the conductor runs an ingress message with an argument of ``size`` bytes, read with ``arg()``
    (inspect_message): from a caller it knows, an access code that waits to be claimed from anybody signed in, or a
    request for /version. Queries and calls from canisters are not inspected: op.dispatch checks the size again, and
    each op its caller and what it was sent."""
    if method == "http_request_update":
        return size <= HTTP_ARG_MAX
    return principal != chain.ANONYMOUS and not too_large(principal, size) and (
        known(principal) or method == "grant_claim" and redeemable(arg))


@op("signed")
def grant_claim(principal, args):
    slot = slot_of(args["code"])
    now = chain.now()
    recent = [t for t in failures.get(principal, []) if now - t < CLAIM_WINDOW]
    if len(recent) >= CLAIM_LIMIT:
        raise Exception("too many wrong access codes; try again later")
    slots = grants(slot)
    if not slots:
        if len(failures) > 2000:
            failures.clear()
        failures[principal] = recent + [now]
        raise Exception("invalid or already used access code")
    failures.pop(principal, None)
    scopes = []
    for slot in slots:
        g = upsert(slot.scope, principal)
        g.permissions = sorted(set(g.permissions) | set(slot.permissions))
        g.calls = g.calls + [c for c in slot.calls if c not in g.calls]
        scopes.append(slot.scope)
        slot.delete()
    return {"claimed": scopes}


def check_callable(c, principal, what="call"):
    """The conductor calls a canister as itself only for a controller of the conductor when it is a Baton, a multisig,
    an adopted canister, a system canister or one of the conductor's own (canisters.check_reached): anyone else reaches
    a Baton or a multisig through its proposals."""
    from canisters import check_reached  # here: canisters imports snapshots, which imports batons, which imports this

    check_reached(c, principal, what)


@op("canister.call", at="canister")
def call_canister(principal, args):
    c, method = find(Canister, args["canister"]), args["method"]
    if method.startswith("__"):
        raise Unauthorized("__ methods cannot be called here")
    check_callable(c, principal)
    wanted = {"canister_id": c.canister_id, "method": method}
    if not chain.is_controller(principal) and wanted not in held_calls(principal, f"stand:{c.stand.name}"):
        raise Unauthorized(f"no grant to call {method} on {c.name}")
    reply = yield from chain.call_text(c.canister_id, method, args.get("arg", ""))
    return {"canister_id": c.canister_id, "reply": clip(reply, REPLY_MAX), "truncated": len(reply.encode()) > REPLY_MAX}


@op("canister.browse", at="canister")
def canister_browse(principal, args):
    c = find(Canister, args["canister"])
    check_callable(c, principal, "browse")
    reply = yield from chain.call_text(c.canister_id, "__browse__", wire(args.get("query", {"action": "schema"})))
    if size(reply) > REPLY_BYTES:
        raise ValueError(f"{c.name} answered more than {REPLY_BYTES} bytes")
    try:
        return {"canister_id": c.canister_id, "result": loads(reply)}
    except ValueError:
        raise ValueError(f"{c.name} did not answer JSON: {clip(reply, 300)}") from None

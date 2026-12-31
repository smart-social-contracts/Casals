import chain
from model import Canister, Grant, Section, Stand, indexed, matching, orchestra

KEYS = {
    "canister.create", "canister.deploy", "canister.config", "canister.lifecycle",
    "canister.delete", "canister.call", "canister.browse", "cycles.top_up",
    "stand.create", "stand.edit", "stand.delete", "section.edit",
    "grant.assign", "wasm.upload", "wasm.authorize", "orchestra.settings", "alias.manage",
}


# Bytes of an argument: from a caller the conductor knows (a sheet is the largest, about 35 KB), from anyone else (an
# access code, a name to resolve), and of a request for /version.
ARG_MAX, SMALL_ARG_MAX, HTTP_ARG_MAX = 1_000_000, 4_096, 16_384


class Unauthorized(Exception):
    def __init__(self, why):
        super().__init__(f"unauthorized: {why}")


def find(cls, name):
    row = cls[name]
    if row is None:
        raise ValueError(f"unknown {cls.__name__.lower()} '{name}'")
    return row


def scope_of(at, args):
    if isinstance(at, tuple):
        at = next((a for a in at if a in args), at[0])
    if at is None:
        return "orchestra"
    if at == "scope":
        scope = args["scope"]
        chain_of(scope)
        return scope
    if at == "canister":
        return f"stand:{find(Canister, args['canister']).stand.name}"
    return f"{at}:{find(Section if at == 'section' else Stand, args[at]).name}"


def chain_of(scope):
    if scope == "orchestra":
        return [scope]
    kind, name = scope.split(":", 1)
    if kind == "stand":
        return [scope] + chain_of(f"section:{find(Stand, name).section.name}")
    if kind == "section":
        find(Section, name)
        return [scope, "orchestra"]
    raise ValueError(f"unknown scope '{scope}'")


def grants(principal):
    return matching(Grant, "principal", principal)


def keys(principal, scope):
    above = chain_of(scope)
    return {k for g in grants(principal) if g.scope in above for k in g.permissions}


def holds(principal, key, scope):
    return chain.is_controller(principal) or bool({key, "*"} & keys(principal, scope))


def covers(have, perms):
    return "*" in have or ("*" not in perms and set(perms) <= have)


def is_monitor(principal):
    return principal == orchestra().monitor.get("principal")


def known(principal):
    """Whether ``principal`` is a controller, a grant holder or the monitor. It loads no grant; until the index of
    grants is built, everybody counts as known."""
    return (chain.is_controller(principal) or not indexed(Grant, "principal")
            or Grant.count_by("principal", principal) > 0 or is_monitor(principal))


def too_large(principal, size):
    return size > SMALL_ARG_MAX and not (size <= ARG_MAX and known(principal))


def takes(principal, method, size):
    """Whether the conductor runs an ingress message with an argument of ``size`` bytes (inspect_message): from a caller
    it knows, an access code from anybody signed in, or a request for /version. Queries and calls from canisters are not
    inspected: op.dispatch checks the size again, and each op its caller."""
    if method == "http_request_update":
        return size <= HTTP_ARG_MAX
    return principal != chain.ANONYMOUS and not too_large(principal, size) and (
        method == "grant_claim" or known(principal))


def reader_scopes(principal):
    # None means the whole orchestra.
    if chain.is_controller(principal) or is_monitor(principal):
        return None
    mine = {g.scope for g in grants(principal)}
    if not mine:
        # The hosted monitor (casals-monitor, casals_v07.NOT_A_READER) matches "not a reader" in this reply to tell a
        # withdrawn consent (monitor.principal cleared) from a failed read: reword it together with the monitor.
        raise Unauthorized("not a reader of this orchestra")
    return None if "orchestra" in mine else mine


def readable(scopes, scope):
    return scopes is None or bool(scopes & set(chain_of(scope)))


def authorize(principal, spec, args):
    perm = spec["perm"]
    if perm is None or chain.is_controller(principal):
        return
    if principal == chain.ANONYMOUS:
        raise Unauthorized("sign in first")
    if perm == "signed" or (spec["monitor"] and is_monitor(principal)):
        return
    if perm == "reader":
        return reader_scopes(principal)
    if perm == "reader.all":
        if reader_scopes(principal) is not None:
            raise Unauthorized("needs read access to the whole orchestra")
        return
    if perm == "controller" or not grants(principal):
        raise Unauthorized(f"needs {perm}")
    scope = scope_of(spec["at"], args)
    if not holds(principal, perm, scope):
        at = spec["at"]
        at = next((a for a in at if a in args), at[0]) if isinstance(at, tuple) else at
        if at in ("canister", "stand") and not readable(reader_scopes(principal), scope):
            raise ValueError(f"unknown {at} '{args[at]}'")  # what the caller reads nothing of is not named to it
        raise Unauthorized(f"needs {perm}")


def check_delegation(principal, scope, target, perms):
    if chain.is_controller(principal):
        return
    if target == principal:
        raise Unauthorized("cannot edit your own grant")
    have = keys(principal, scope)
    current = Grant[f"{scope}|{target}"]
    if not covers(have, perms) or (current and not covers(have, current.permissions)):
        raise Unauthorized("a grant cannot exceed your own")
    if current and current.calls and "*" not in have:  # nor change or remove calls the delegate could not give
        above = chain_of(scope)
        mine = [c for g in grants(principal) if g.scope in above for c in g.calls]
        if any(c not in mine for c in current.calls):
            raise Unauthorized("a grant cannot exceed your own: it holds calls you do not")

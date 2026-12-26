import chain
import limits
import progress
from auth import Unauthorized, grants, holds, is_monitor, reader_scopes, readable
from canisters import share_viewers
from model import (Canister, Event, Section, Stand, first, fitted, hide_checksums, orchestra, page_of, reindex_batch,
                   reindex_pending, size)
from op import SECRET, op
from rounds import step
from snapshots import check_keep

SETTABLE = ("name", "description", "currency", "subnets", "reserve", "policy", "monitor", "log_viewer", "snapshots_keep",
            "limits")
SHOWN = ("name", "description", "currency", "reserve", "policy", "subnets", "creatable_subnets", "subnets_at",
         "monitor", "log_viewer", "aliases", "built_at", "balances_at", "store_id", "frontend_id", "multisig_id",
         "snapshots_keep")
CANISTER = ("name", "canister_id", "kind", "wasm", "wasm_hash", "status", "public", "tags", "controllers", "cycles",
            "content", "content_sha256", "snapshot", "adopted", "vouched")
EVENTS_MAX = 2000
EVENTS_BYTES = 1_500_000  # UTF-8 bytes of the events one orchestra_events reply carries, under the 2 MiB a reply may be


def canister_view(c):
    stand = c.stand
    return {**{k: getattr(c, k) for k in CANISTER}, "stand": stand.name, "section": stand.section.name,
            "stand_built_at": stand.built_at, "build_error": stand.build_error}


def stand_view(s):
    return {"name": s.name, "section": s.section.name, "description": s.description, "built_at": s.built_at,
            "build_error": s.build_error, "members": s.members, "release": s.release, "progress": progress.of(s.name),
            "limits": limits.of_stand(s), "created_today": limits.count_today(s.created)}


def section_view(s, scopes):
    return {"name": s.name, "description": s.description, "template": s.template, "limits": s.limits,
            # who last wrote the template: "" for one from before the conductor kept it
            **({"template_by": s.template_by, "template_by_controller": s.template_by_controller}
               if scopes is None else {})}


def tree(scopes, args):
    """The page of canisters ``args`` asks for (``canisters_from``, ``count``) that ``scopes`` reads, and
    where the next page starts."""
    got, nxt = page_of(Canister, args, "canisters")
    return fitted(got, nxt, lambda c: canister_view(c) if readable(scopes, f"stand:{c.stand.name}") else None)


def one_stand(scopes, name):
    """``stand``'s row and canisters, if ``scopes`` reads it: what a caller waiting on one stand needs."""
    st = Stand[name]
    if st is None or not readable(scopes, f"stand:{st.name}"):
        return [], []
    return [canister_view(c) for c in st.canisters], [stand_view(st)]


def visible_sections(scopes):
    """Section names a scoped reader sees: those its grants name, directly or through one of their stands."""
    names = set()
    for scope in scopes:
        kind, _, name = scope.partition(":")
        stand = Stand[name] if kind == "stand" else None
        names |= {name} if kind == "section" else {stand.section.name} if stand else set()
    return names


def sees_contacts(principal):
    return is_monitor(principal) or holds(principal, "orchestra.settings", "orchestra")


@op("reader", read=True)
def orchestra_get(principal, args):
    """One page of each list (``canisters_from``, ``sections_from``, ``stands_from``, ``count``); ``next``
    holds where each continues, None once a list is complete. With ``stand``: only that stand and its
    canisters, no sections."""
    o, scopes = orchestra(), reader_scopes(principal)
    shown = {k: getattr(o, k) for k in SHOWN}
    if args.get("stand"):
        (canisters, stand_rows), sections = one_stand(scopes, args["stand"]), []
        next_canister = next_section = next_stand = None
    else:
        canisters, next_canister = tree(scopes, args)
        sections, next_section = page_of(Section, args, "sections")
        stands, next_stand = page_of(Stand, args, "stands")
        stand_rows, next_stand = fitted(stands, next_stand,
                                        lambda s: stand_view(s) if readable(scopes, f"stand:{s.name}") else None)
    seen = None if scopes is None else visible_sections(scopes)
    sections, next_section = fitted(sections, next_section, lambda s: section_view(s, scopes) if seen is None or
                                    s.name in seen else None)
    return {**shown, "limits": limits.effective(o.limits), "limit_defaults": limits.DEFAULTS,
            "canister_id": chain.self_id(), "scoped": scopes is not None, "canisters": canisters,
            "sections": sections,
            "stands": stand_rows,
            "next": {"canisters": next_canister, "sections": next_section, "stands": next_stand},
            "email": o.contacts.get(principal, ""), "contacts": o.contacts if sees_contacts(principal) else {}}


@op("reader", read=True)
def orchestra_events(principal, args):
    scopes, total = reader_scopes(principal), Event.max_id()
    if args.get("before"):  # the idx of the oldest event a reply had: the ones before it
        total = min(total, int(args["before"]) - 1)
    take = min(int(args.get("take", 100)), EVENTS_MAX)
    evs = Event.load_some(max(1, total - take + 1), take) if total else []
    seen, stands_by_id = {}, {}

    def mine(e):
        """An event is read by the readers of the stand its canister was on when it was written, under whatever name
        that stand has now; a stand no longer there leaves it to readers of the whole orchestra. One written before
        stands were kept goes by the canister's stand now, unless its row is one somebody registered since, unvouched."""
        if scopes is None:
            return True
        if e.stand_id:
            if e.stand_id not in stands_by_id:
                stands_by_id[e.stand_id] = Stand.load(e.stand_id)
            st = stands_by_id[e.stand_id]
            return st is not None and readable(scopes, f"stand:{st.name}")
        cid = e.canister_id
        if cid not in seen:
            c = first(Canister, "canister_id", cid) if cid else None
            seen[cid] = bool(c) and (not c.adopted or c.vouched) and readable(scopes, f"stand:{c.stand.name}")
        return seen[cid]

    assigns = {}

    def may_assign(scope):
        """Whether the reader may assign grants at ``scope``. A scope that names nothing now (a stand or a section
        deleted since, or no scope at all) is one no reader but a controller sees a slot under."""
        if scope not in assigns:
            try:
                assigns[scope] = holds(principal, "grant.assign", scope)
            except Exception:
                assigns[scope] = chain.is_controller(principal)
        return assigns[scope]

    def payload(e):
        """What the audit keeps of an op's arguments, but for what no reader sees: a notification address (kept by
        conductors before this one), and, at any depth, the checksum of an access-code slot for whoever may not assign
        grants where it is (an event from before this conductor, or one carried over from 0.6, may hold one)."""
        out = {k: v for k, v in (e.payload or {}).items() if k not in SECRET}
        return hide_checksums(out, may_assign)

    keep = [e for e in evs if mine(e)
            and args.get("type", e.type) == e.type and args.get("canister_id", e.canister_id) == e.canister_id]
    out, left = [], EVENTS_BYTES
    for e in reversed(keep):
        view = {"idx": e._id, "type": e.type, "caller": e.caller, "canister_id": e.canister_id, "payload": payload(e),
                "ts": e.ts}
        left -= size(view) + 2
        if left < 0:
            return {"events": out, "more": True}  # the newest that fit; a smaller take, or a type, reads the rest
        out.append(view)
    return {"events": out}


def insider(principal):
    """Whoever resolves the orchestra's canisters that are not public: a controller, the monitor, a grant on the whole
    orchestra, or a canister of the orchestra's own (one the conductor created, or a controller adopted), not one
    somebody registered."""
    row = first(Canister, "canister_id", principal)
    return (chain.is_controller(principal) or is_monitor(principal) or any(g.scope == "orchestra" for g in grants(principal))
            or (row is not None and (not row.adopted or row.vouched)))


@step("index", lambda name, error: Event(type="reindex_failed", payload={"error": error[:1000]}, ts=chain.now()),
      reindex_pending)
def reindex(name):
    return reindex_batch()
    yield  # a round step is a generator


@op(None, read=True)
def orchestra_resolve(principal, args):
    section, stand, name = args["path"].split("/") if "path" in args else ("", "", args["name"])
    c = Canister[name]
    if c and section and (c.stand.section.name, c.stand.name) != (section, stand) or c and not (c.public or insider(principal)):
        c = None
    if c is None:
        raise ValueError(f"no resolvable canister '{name}'")
    return {"name": c.name, "canister_id": c.canister_id, "stand": c.stand.name, "section": c.stand.section.name}


def monitor_setting(m):
    """`{principal, url}` with `url` as the monitor's `<base>/v1/<this conductor>`; `{}` for no monitor."""
    principal, url = (m or {}).get("principal", "").strip(), (m or {}).get("url", "").strip().rstrip("/")
    if principal:
        chain.canonical(principal, "monitor principal")
    if url and "/v1/" not in url:
        url = f"{url}/v1/{chain.self_id()}"
    return {"principal": principal, "url": url} if principal else {}


def new_read_key():
    key = yield from chain.random_bytes()
    return key.hex()


def key_for(monitor, before, current):
    """The key a monitor setting leaves: a monitor that is new, or that never got a key (set before keys
    existed), gets a new one; the same monitor keeps its key; no monitor, no key."""
    if not monitor:
        return ""
    if monitor["principal"] != before or not current:
        return (yield from new_read_key())
    return current


def check_reserve(value):
    """The treasury's reserve: cycles the orchestra keeps, a whole number of 0 or more (cycles.treasury takes it from
    the balance)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("reserve must be a whole number of cycles, 0 or more")
    return value


def check_principals(args):
    """The settings that name principals name them in their canonical text: they go into calls to every canister."""
    if args.get("log_viewer"):
        chain.canonical(args["log_viewer"], "log_viewer")
    for subnet in args.get("subnets") or []:
        chain.subnet(subnet)


@op("orchestra.settings")
def orchestra_set(principal, args):
    # The log viewer reads what every canister prints. Choosing it is the conductor's controllers' decision, not one
    # a narrower orchestra.settings grant (a cycles operator, say) should carry.
    if "log_viewer" in args and not chain.is_controller(principal):
        raise Unauthorized("only a controller of the conductor sets the log viewer")
    # The limits bound what grant holders may spend, orchestra.settings holders included.
    if "limits" in args and not chain.is_controller(principal):
        raise Unauthorized("only a controller of the conductor sets limits")
    if "limits" in args:
        limits.clean(args["limits"], whole_orchestra=True)
    if "policy" in args:
        limits.clean_policy(args["policy"])
    if "snapshots_keep" in args:
        check_keep(args["snapshots_keep"])
    if "reserve" in args:
        check_reserve(args["reserve"])
    check_principals(args)
    o = orchestra()
    before = o.monitor.get("principal")
    # Draw the key before the new monitor is assigned: the monitor may read the key as soon as it is set, and an
    # await in between (or a failed raw_rand) would leave it able to read the old one.
    key_after = None
    if "monitor" in args:
        key_after = yield from key_for(monitor_setting(args["monitor"]), before, o.monitor_read_key)
    for key in SETTABLE:
        if key in args:
            setattr(o, key, monitor_setting(args[key]) if key == "monitor" else args[key])
    if key_after is not None:
        o.monitor_read_key = key_after
    # Saving the log viewer re-applies it even when unchanged: that is how canisters made before it was set
    # (or before Casals kept logs private) get it.
    if o.monitor.get("principal") != before or "log_viewer" in args:
        return {"monitor": o.monitor, "log_viewer": o.log_viewer, "unreachable": (yield from share_viewers())}


ALIASES_MAX = 200  # aliases the orchestra's row keeps, which every call loads and orchestra_get sends whole
ALIAS_MAX = 64  # UTF-8 bytes of one


@op("alias.manage")
def alias_set(principal, args):
    """Name a principal (in its canonical text) with printable text of at most ALIAS_MAX bytes; null removes it."""
    aliases, name = orchestra().aliases, args["name"]
    if name is None:
        aliases.pop(args["principal"], None)  # any alias there is, one kept from before these checks too
    else:
        who = chain.canonical(args["principal"], "principal")
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name.encode()) > ALIAS_MAX or not name.isprintable():
            raise ValueError(f"an alias is printable text of at most {ALIAS_MAX} bytes")
        if who not in aliases and len(aliases) >= ALIASES_MAX:
            raise ValueError(f"this orchestra keeps at most {ALIASES_MAX} aliases: remove one first")
        aliases[who] = name
    orchestra().aliases = aliases


EMAIL_MAX = 254  # UTF-8 bytes: the longest address mail can carry (RFC 5321 counts octets)


def check_email(email):
    """An address as the Settings page asks for one: something@domain.tld, with no space or control character."""
    local, at, domain = email.partition("@")
    host, dot, tld = domain.rpartition(".")
    if len(email.encode()) > EMAIL_MAX or not (local and at and host and dot and tld) or "@" in domain or any(
            ch.isspace() or not ch.isprintable() for ch in email):
        raise ValueError(f"not an email address of at most {EMAIL_MAX} bytes")


CONTACTS_PER_SCOPE = 10  # addresses of principals whose grants are on one stand or section only


def check_scope_room(principal, contacts):
    """A principal with no grant on the whole orchestra keeps an address while one of the stands or sections its grants
    are on has fewer than CONTACTS_PER_SCOPE addresses of such principals: who may give grants on a stand can fill
    that stand's share, not everyone else's."""
    if chain.is_controller(principal) or is_monitor(principal):
        return
    mine = {g.scope for g in grants(principal)}
    if "orchestra" in mine:
        return
    taken = {}
    for who in contacts:
        theirs = {g.scope for g in grants(who)}
        if "orchestra" not in theirs:
            for scope in theirs & mine:
                taken[scope] = taken.get(scope, 0) + 1
    if mine and all(taken.get(scope, 0) >= CONTACTS_PER_SCOPE for scope in mine):
        raise ValueError(f"the stands and sections of your grants already have {CONTACTS_PER_SCOPE} notification "
                         "addresses each; a controller of the conductor can remove one with contact_remove")


@op("reader")
def me_set(principal, args):
    """The caller's notification address, kept in the orchestra's row with everyone else's: an empty one removes it."""
    o, email = orchestra(), str(args["email"]).strip()
    contacts = o.contacts
    if email:
        check_email(email)
        most = limits.effective(o.limits)["notification_addresses"]
        if principal not in contacts and len(contacts) >= most:
            raise ValueError(f"this orchestra keeps {most} notification addresses, its limit (notification_addresses); "
                             "a controller of the conductor can remove one with contact_remove or raise the limit")
        if principal not in contacts:
            check_scope_room(principal, contacts)
        contacts[principal] = email
    else:
        contacts.pop(principal, None)
    o.contacts = contacts


@op("controller")
def contact_remove(principal, args):
    """Remove the notification address of ``principal`` (`args["principal"]`), whoever set it."""
    contacts = orchestra().contacts
    if contacts.pop(args["principal"], None) is None:
        raise ValueError(f"no notification address for {args['principal']}")
    orchestra().contacts = contacts


@op("orchestra.settings")
def monitor_key_rotate(principal, args):
    """A new read key; the monitor takes it on its next poll and the old one stops working."""
    o = orchestra()
    if not o.monitor:
        raise ValueError("no monitor is set")
    o.monitor_read_key = yield from new_read_key()


@op("reader.all", read=True)
def monitor_key_get(principal, args):
    """What the monitor checks the bearer of a per-instance route against; the monitor and readers of the whole
    orchestra (whose frontend sends it) may ask. It is not part of any view, so no cache or export holds it."""
    return {"key": orchestra().monitor_read_key}

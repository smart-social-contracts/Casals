import chain
import limits
from auth import KEYS
from canisters import provision, share_viewers
from grants import upsert, view
from model import (Canister, Grant, Section, Stand, Wasm, fitted, keep_governor, keep_row, matching, orchestra, page, page_of,
                   resolve, set_build, wrote)
from op import op
from orchestra import check_principals, monitor_setting, new_read_key
from rounds import schedule, step
from snapshots import check_keep
from stands import build, build_failed, by_controller, members, template_hash, template_row
from stands import check_principals as check_template_principals
from stands import check_template

SETTINGS = ("name", "description", "env", "network", "vars", "store_id", "frontend_id", "multisig_id",
            "reserve", "policy", "currency", "subnets", "monitor", "log_viewer", "snapshots_keep", "limits")
FIELDS = {
    Wasm: ("path", "sha256", "kind", "type", "memory_keep"),
    Grant: ("scope", "principal", "permissions", "calls"),
    Section: ("description", "template", "policy", "subnet", "limits"),
    Stand: ("description", "policy", "subnet", "limits"),
    Canister: ("canister_id", "kind", "wasm", "status", "adopted", "public", "install_arg", "content", "content_sha256",
               "props_sha256", "files", "controllers", "config", "policy", "tags"),
}


def pick(cls, data):
    return {k: data[k] for k in FIELDS[cls] if k in data}


def items(doc):
    for w in doc.get("wasms", []):
        yield Wasm, w["key"], pick(Wasm, w), None
    for sec in doc.get("sections", []):
        yield Section, sec["name"], pick(Section, sec), None
        for st in sec.get("stands", []):
            yield Stand, st["name"], pick(Stand, st), Section[sec["name"]]
            for c in st.get("canisters", []):
                yield Canister, c["name"], pick(Canister, c), Stand[st["name"]]
    for g in doc.get("grants", []):
        yield Grant, f"{g['scope']}|{g['principal']}", pick(Grant, g), None


def plan(doc):
    return [f"{cls.__name__.lower()} {key}" for cls, key, _, _ in items(doc) if cls[key] is None]


@op("controller")
def orchestra_up(principal, args):
    o = orchestra()
    if o.built_at:
        raise ValueError("this orchestra is already built")
    unknown = {k for g in args.get("grants", []) for k in g["permissions"]} - KEYS - {"*"}
    if unknown:
        raise ValueError(f"unknown permissions: {', '.join(sorted(unknown))}")
    if "snapshots_keep" in args:
        check_keep(args["snapshots_keep"])
    check_principals(args)
    for key in ("store_id", "frontend_id", "multisig_id"):
        if args.get(key) and not str(args[key]).startswith("$"):
            chain.canonical(args[key], key)
    for g in args.get("grants", []):
        if not str(g.get("principal", "")).startswith(("$", "sha256:")):
            chain.canonical(g.get("principal"), f"grant at {g.get('scope')}: principal")
    for sec in args.get("sections", []):
        check_template(sec.get("template"), f"the stand template of section '{sec.get('name')}'")
        check_template_principals(sec.get("template"))
    monitor_setting(args.get("monitor"))
    for rung in [args] + [fields for _, _, fields, _ in items(args)]:
        if "limits" in rung:
            limits.clean(rung["limits"], whole_orchestra=rung is args)
        if rung is not args and rung.get("subnet"):
            chain.subnet(rung["subnet"])
        if rung.get("canister_id"):
            chain.canonical(rung["canister_id"], "canister_id")
    todo = plan(args)
    if args.get("dry_run"):
        return {"plan": todo}
    if monitor_setting(args.get("monitor")):
        o.monitor_read_key = yield from new_read_key()
    for key in SETTINGS:
        if key in args:
            setattr(o, key, monitor_setting(args[key]) if key == "monitor" else args[key])
    o.deployer, o.vars = principal, {**o.vars, "$self": chain.self_id()}
    hashes = {}  # one template hash per section, however many stands it has
    for cls, key, fields, parent in items(args):
        if cls[key] is None:
            row = cls(**{cls.__alias__: key}, **fields)
            if cls is Canister and row.adopted:
                row.vouched = True  # the sheet's controller adopts it
            if cls is Section:
                wrote(row, "template_by", principal)  # the sheet's controller, as one
            if cls is Canister:
                wrote(row, "config_by", principal)
            if parent is not None:
                setattr(row, type(parent).__name__.lower(), parent)
            if cls is Canister:
                keep_row(row)  # a Baton or a multisig the sheet names by its code
            if cls is Stand:
                if row.section.name not in hashes:
                    hashes[row.section.name] = template_hash(row.section)
                row.asked_by, row.asked_template = principal, hashes[row.section.name]
    for s in matching(Stand, "state", "failed"):
        if of_the_up(s):
            set_build(s)
    o.up_cursor = 1
    schedule("up", "orchestra")
    return {"plan": todo}


def up_failed(name, error):
    s = next_unbuilt()
    if s:
        build_failed(s.name, error)


def of_the_up(s):
    """A stand the sheet of orchestra_up wrote: asked for by a controller of the conductor. Any other stand, one a grant
    holder adds while the up runs among them, is built by its own stand round, under its limits."""
    return bool(s.asked_by) and chain.is_controller(s.asked_by)


def next_unbuilt():
    """The unbuilt stand of the up with the lowest id, pending or failed."""
    found = [s for state in ("pending", "failed") for s in matching(Stand, "state", state) if of_the_up(s)]
    return min(found, key=lambda s: int(s._id), default=None)


def up_pending():
    return ["orchestra"] if orchestra().deployer and not orchestra().built_at else []


def unprovisioned():
    """A canister of a pending stand that is not on the chain yet. Content and config may name a canister
    of a later stand (`$canister:<name>`), which resolves only once it exists, so `up` creates every
    stand's canisters before it builds any stand."""
    for s in matching(Stand, "state", "pending"):
        if not of_the_up(s):
            continue
        for spec in members(s) if s.section.template else []:
            template_row(s, spec)
        for c in s.canisters:
            if c.status == "created":
                return c
    return None


@step("up", up_failed, up_pending)
def build_all(name):
    s = next_unbuilt()
    if s:
        if s.state == "failed":
            return True
        c = unprovisioned()
        if c:
            try:
                yield from provision(c, controller=by_controller(c.stand))  # as its controller asked, unless rewritten since
            except Exception as e:
                build_failed(c.stand.name, f"{c.name}: {e}")
                return True
            return False
        yield from build(s.name)
        return False
    o = orchestra()
    if o.up_cursor:
        got, nxt = page(Grant, o.up_cursor)
        o.up_cursor = nxt or 0
        for g in got:
            if resolve(g.principal) != g.principal:
                moved = upsert(g.scope, resolve(g.principal))
                moved.permissions, moved.calls = g.permissions, g.calls
                g.delete()
        return False
    yield from share_viewers()
    o.multisig_id, o.built_at = resolve(o.multisig_id), chain.now()
    keep_governor(o.multisig_id, "multisig")
    return True


def export_row(cls, row):
    return {cls.__alias__: getattr(row, cls.__alias__), **{k: getattr(row, k) for k in FIELDS[cls]}}


@op("reader.all", read=True)
def orchestra_export(principal, args):
    """The settings and one page of each list (``wasms_from``, ``grants_from``, ``sections_from``,
    ``stands_from``, ``count``); ``next`` continues each. A section holds the stands of this page that
    belong to it, and a stand whose section is on another page comes under ``{"name"}`` alone: callers
    merge sections by name."""
    o = orchestra()
    wasms, next_wasm = fitted(*page_of(Wasm, args, "wasms"), lambda w: export_row(Wasm, w))
    grants, next_grant = fitted(*page_of(Grant, args, "grants"), lambda g: view(g, principal))
    sections, next_section = fitted(*page_of(Section, args, "sections"), lambda sec: export_row(Section, sec))
    stands, next_stand = fitted(*page_of(Stand, args, "stands"), lambda st: [st.section.name, {
        **export_row(Stand, st), "canisters": [export_row(Canister, c) for c in st.canisters]}])
    by_section = {}
    for section, st in stands:
        by_section.setdefault(section, []).append(st)
    out = [{**sec, "stands": by_section.pop(sec[Section.__alias__], [])} for sec in sections]
    return {**{k: getattr(o, k) for k in SETTINGS}, "deployer": o.deployer, "built_at": o.built_at,
            "wasms": wasms, "grants": grants,
            "sections": out + [{"name": name, "stands": st} for name, st in by_section.items()],
            "next": {"wasms": next_wasm, "grants": next_grant, "sections": next_section, "stands": next_stand}}

import hashlib
import json

import chain
import limits
import progress
from auth import KEYS, Unauthorized, check_delegation, find
from canisters import (check_deposit, check_destroyable, check_policy, check_whitelisted, deposit_for, destroy, hand_off,
                       provision, require_control, target_refusal)
from content import check_files, sync
from grants import rescope, upsert
from locks import check_free
from model import (Canister, Event, Grant, Section, Stand, check_name, first, matching, rename, resolve, set_build,
                   set_writer, size, wrote, writer_controller)
from op import op
from rounds import schedule, step


def members(stand, wanted=None):
    """The template rows of ``stand`` with its optional ``wanted`` members (by default those it has)."""
    wanted = stand.members if wanted is None else wanted
    out = []
    for spec in stand.section.template["canisters"]:
        name = spec["name"].replace("{stand}", stand.name)
        names = [m for m in wanted if numbered(name, m)] if spec.get("optional") else [name]
        out += [{**spec, "name": n} for n in names]
    return out


def numbered(pattern, member):
    """Whether ``member`` is ``pattern`` (a template row's name, its stand filled in) with digits for its `{n}`."""
    pre, _, post = pattern.partition("{n}")
    n = member[len(pre):len(member) - len(post)] if len(member) > len(pre) + len(post) else ""
    return member.startswith(pre) and member.endswith(post) and n.isdigit()


def template_row(stand, spec):
    """The row of ``stand``'s template member ``spec``: the one it has, or a new one. A canister of that name on
    another stand is refused, not taken as this stand's."""
    row = Canister[spec["name"]]
    if row is None:
        return member_row(stand, spec)
    if row.stand is None or row.stand.name != stand.name:
        raise ValueError(f"stand '{stand.name}': its template member '{spec['name']}' is already a canister of "
                         f"stand '{row.stand.name if row.stand else '?'}'")
    return row


def member_row(stand, raw):
    # The name as the template and the stand give it: `$tokens` in it are not resolved, so a build finds the row again.
    name = check_name(raw["name"], f"stand '{stand.name}': member name")
    spec = resolve({k: v for k, v in raw.items() if k not in ("controllers", "config", "name")}, stand)
    # As its writer may set it: a template saved before the conductor checked its members' policies is checked here.
    section = stand.section
    policy = check_policy(spec.get("policy") or {}, section.template_by, section.template_by_controller)
    c = Canister(name=name, wasm=spec["wasm"], kind=spec.get("kind", "backend"), public=spec.get("public", False),
                 install_arg=spec.get("install_arg"), content=spec.get("content", ""),
                 content_sha256=spec.get("content_sha256", ""), files=spec.get("files", {}),
                 controllers=raw.get("controllers", []), config=raw.get("config", []), policy=policy)
    set_writer(c, "config_by", section.template_by, section.template_by_controller)  # the template's writer, as recorded
    c.stand = stand
    return c


def build_failed(name, error):
    set_build(find(Stand, name), 0, error[:1000])
    progress.clear(name)
    Event(type="stand_build_failed", payload={"stand": name, "error": error[:1000]}, ts=chain.now())


def unbuilt():
    return [s.name for s in matching(Stand, "state", "pending") if s.section.template]


TEMPLATE_BYTES = 32_000  # a section's stand template as JSON: it is hashed at each request and in each build round


def check_template(template, what="the stand template"):
    """A template as it is written or built: at most TEMPLATE_BYTES, its members' files within content.FILES_BYTES."""
    if template is None:
        return template
    n = size(template)
    if n > TEMPLATE_BYTES:
        raise ValueError(f"{what} is {n:,} bytes as JSON, at most {TEMPLATE_BYTES:,}")
    for member in (template.get("canisters") or []) if isinstance(template, dict) else []:
        if isinstance(member, dict) and member.get("files"):
            check_files(member["files"], f"{what}: member {member.get('name')}")
    return template


def template_hash(section):
    return hashlib.sha256(json.dumps(section.template or {}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def by_controller(stand):
    """Whether a controller of the conductor asked for the build, of the template as it is: a template written since
    is built under the limits, as any other caller's request is."""
    return bool(stand.asked_by) and chain.is_controller(stand.asked_by) and \
        stand.asked_template == template_hash(stand.section)


@step("stand", build_failed, unbuilt)
def build(name):
    stand = find(Stand, name)
    check_template(stand.section.template, f"the stand template of section '{stand.section.name}'")
    for spec in members(stand) if stand.section.template else []:
        template_row(stand, spec)
    if not by_controller(stand):  # what the template has added since the request is held to the limits too
        limits.check_holding(stand, len(stand.canisters))
    for c in stand.canisters:
        if c.status == "created":
            installed = sum(m.status != "created" for m in stand.canisters)
            progress.note(name, "provision", c.name, installed, len(stand.canisters))
            yield from provision(c, by_controller(stand))
            return False
    for c in stand.canisters:
        if c.status == "installed" and (c.content or c.files) and (yield from sync(c, build=name)):
            return False
    unhanded = [c for c in stand.canisters if c.status == "installed"]
    for done, c in enumerate(unhanded):
        progress.note(name, "hand_off", c.name, done, len(unhanded))
        yield from hand_off(c, stand)
    check_commanders(stand.section.template, stand.section.template_by, f"stand:{stand.name}", stand,
                     stand.section.template_by_controller)
    commanders = [(chain.canonical(resolve(g["principal"], stand), f"template commander {g['principal']!r}"),
                   g["permissions"]) for g in (stand.section.template or {}).get("commanders", [])]
    for who, perms in commanders:
        upsert(f"stand:{stand.name}", who).permissions = perms
    set_build(stand, chain.now())
    progress.clear(name)
    Event(type="stand_built", payload={"stand": name}, ts=chain.now())
    return True


def check_principals(template):
    """A template's commanders name principals in their canonical text, or a `$` placeholder its stands resolve."""
    for g in (template or {}).get("commanders") or []:
        who = g.get("principal") if isinstance(g, dict) else None
        if not isinstance(who, str):
            raise ValueError("a template commander names its principal")
        if not who.startswith("$"):
            chain.canonical(who, "template commander")


def check_commanders(template, writer, scope, stand=None, recorded=""):
    """The commanders of a stand template are grants its writer gives on every stand the template builds: unless a
    controller of the conductor wrote it (as recorded: writer_controller), each holds known keys, no more than the writer
    holds on ``scope``, and is not the writer's own grant. With ``stand``, its principals as the build resolves them
    there."""
    if writer_controller(writer, recorded):
        return
    for g in (template or {}).get("commanders") or []:
        perms = g.get("permissions") if isinstance(g, dict) else None
        if not isinstance(perms, list) or not all(isinstance(p, str) for p in perms):
            raise ValueError("a template commander's permissions are a list of keys")
        unknown = set(perms) - KEYS - {"*"}
        if unknown:
            raise ValueError(f"a template commander holds unknown permissions: {', '.join(sorted(unknown))}")
        if not writer:
            raise Unauthorized("the template's commanders were written before the conductor kept who wrote a template: "
                               "a controller of the conductor saves it again (section_set)")
        check_delegation(writer, scope, resolve(g.get("principal"), stand) if stand else g.get("principal"), perms)


def check_stand(stand):
    for c in stand.canisters:
        check_free(c)


def forget(stand):
    check_stand(stand)
    progress.clear(stand.name)
    for g in matching(Grant, "scope", f"stand:{stand.name}"):
        g.delete()
    for c in list(stand.canisters):
        c.delete()
    stand.delete()


def check_template_targets(template):
    """A template's member config calls that name their target already (not the member itself, nor through {stand} or
    $stand), as anyone but a controller of the conductor writes them: each goes to a canister that is some stand's
    own (canisters.target_refusal), as at the build."""
    for member in (template or {}).get("canisters") or []:
        if not isinstance(member, dict):
            continue
        for call in member.get("config") or []:
            named = call.get("canister") if isinstance(call, dict) else None
            if not isinstance(named, str) or not named or "{stand}" in named or "$stand." in named or "$this" in named:
                continue
            target = resolve(named)
            if "$" in target:
                continue  # a name that resolves to nothing yet: the build checks it
            why = target_refusal(target, first(Canister, "canister_id", target))
            if why:
                raise Unauthorized(f"the stand template: member {member.get('name')}: the config call "
                                   f"{call.get('method')} goes to {target}, {why}")


def edit(row, args, scope, principal):
    # A section's or stand's own editor would otherwise lift what bounds it.
    if "limits" in args and not chain.is_controller(principal):
        raise Unauthorized("only a controller of the conductor sets limits")
    own_limits = limits.clean(args["limits"]) if "limits" in args else None
    before = row.template if "template" in args and isinstance(row, Section) else None
    if "template" in args and isinstance(row, Section):
        check_template(args["template"])
        check_principals(args["template"])
        check_commanders(args["template"], principal, f"{scope}:{row.name}")
        for member in (args["template"] or {}).get("canisters") or []:
            if isinstance(member, dict) and member.get("policy"):
                check_policy(member["policy"], principal)  # each member's, as a canister's own (canister_set)
        if not chain.is_controller(principal):
            check_template_targets(args["template"])
    if "policy" in args:
        check_policy(args["policy"], principal)
    if "name" in args:
        check_name(args["name"], f"{scope} name")
        if type(row)[args["name"]]:
            raise ValueError(f"'{args['name']}' already exists")
        rescope(f"{scope}:{row.name}", f"{scope}:{args['name']}")
        rename(row, args["name"])
        if isinstance(row, Stand) and not chain.is_controller(principal):
            row.created_by = principal  # the name is now theirs: whoever creates a stand of it does not grow this one
    if "subnet" in args:
        check_whitelisted(chain.subnet(args["subnet"]))
    for key in {"description", "policy", "subnet", "template"} & args.keys():
        setattr(row, key, args[key])
    if "template" in args and isinstance(row, Section):
        # Its members' calls go only to stands' own canisters, and stay on their stand unless this principal holds `*`
        # on the whole orchestra: checked here for what names a canister already (check_template_targets) and at each
        # build for all of it (canisters.check_config, with the writer recorded here).
        wrote(row, "template_by", principal, changed=args["template"] != before)
    if own_limits is not None:
        row.limits = own_limits


@op("controller")
def section_create(principal, args):
    check_name(args["name"], "section name")
    if Section[args["name"]]:
        raise ValueError(f"section '{args['name']}' already exists")
    edit(Section(name=args["name"]), {k: v for k, v in args.items() if k != "name"}, "section", principal)


@op("section.edit", at="section")
def section_set(principal, args):
    edit(find(Section, args["section"]), args, "section", principal)


@op("controller", at="section")
def section_delete(principal, args):
    section = find(Section, args["section"])
    if section.stands:
        raise ValueError(f"section '{section.name}' still has stands")
    rescope(f"section:{section.name}", None)
    section.delete()


@op("stand.create", at="section")
def stand_create(principal, args):
    section, stand = find(Section, args["section"]), Stand[args["name"]]
    if stand and stand.section.name != section.name:
        raise ValueError(f"stand '{stand.name}' is in section '{stand.section.name}'")
    if stand and stand.created_by and stand.created_by != principal and not chain.is_controller(principal):
        raise ValueError(f"stand '{stand.name}' exists, and was made or renamed by someone else: stand_create grows only "
                         "a stand of the caller's own (stand_grow adds members to another)")
    created = stand is None
    if created:
        check_name(args["name"], "stand name")
        subnet = chain.subnet(args.get("subnet", ""))
        check_whitelisted(subnet)
        stand = Stand(name=args["name"], description=args.get("description", ""), subnet=subnet, created_by=principal)
        stand.section = section
    try:
        grow(stand, args.get("members", []), principal, rebuild=created)
    except ValueError:
        if created:  # refused: no stand is left behind
            stand.delete()
        raise
    return {"name": stand.name, "members": stand.members, "created": created}


@op("stand.create", at="stand")
def stand_grow(principal, args):
    """Add ``members`` (optional template rows, e.g. ``{stand}-quarter-2``) to the built ``stand``: what the
    stand's own backend calls with the ``stand.create`` grant its template gives it on the stand."""
    stand = find(Stand, args["stand"])
    if not stand.section.template:
        raise ValueError(f"stand '{stand.name}' has no template to grow from")
    unknown = [m for m in args.get("members", []) if not optional(stand, m.replace("{stand}", stand.name))]
    if unknown:
        raise ValueError(f"{', '.join(unknown)}: not an optional row of the '{stand.section.name}' template")
    grow(stand, args.get("members", []), principal)
    return {"name": stand.name, "members": stand.members}


def optional(stand, member):
    for spec in stand.section.template["canisters"]:
        if spec.get("optional") and numbered(spec["name"].replace("{stand}", stand.name), member):
            return True
    return False


def grow(stand, members, principal, rebuild=False):
    """Record ``members`` on ``stand`` and build what is missing; a failed build is retried."""
    wanted = sorted(set(stand.members) | {m.replace("{stand}", stand.name) for m in members})
    if stand.section.template and (rebuild or wanted != stand.members or stand.build_error):
        check_template(stand.section.template, f"the stand template of section '{stand.section.name}'")
        if not chain.is_controller(principal):
            check_growth(stand, wanted)
        stand.members, stand.asked_by, stand.asked_template = wanted, principal, template_hash(stand.section)
        set_build(stand)
        schedule("stand", stand.name)


def check_growth(stand, wanted):
    """Refuse at once what the build would refuse later: more canisters than the stand's limits, or deposits that
    would take the treasury under its reserve."""
    rows = {c.name: c for c in stand.canisters}
    planned = members(stand, wanted)
    new = [spec for spec in planned if not (rows.get(spec["name"]) and rows[spec["name"]].canister_id)]
    limits.check_holding(stand, len(set(rows) | {spec["name"] for spec in planned}))
    limits.check_creations(stand, len(new))
    check_deposit(sum(deposit_for(spec.get("policy"), stand) for spec in new), False,
                  f"{len(new)} canister{'s' * (len(new) != 1)} on stand '{stand.name}'")


@op("stand.edit", at="stand")
def stand_set(principal, args):
    edit(find(Stand, args["stand"]), args, "stand", principal)


@op("stand.delete", at="stand")
def stand_delete(principal, args):
    forget(find(Stand, args["stand"]))


@op("stand.delete", at="stand")
def stand_destroy(principal, args):
    stand, swept = find(Stand, args["stand"]), 0
    check_stand(stand)
    for c in stand.canisters:
        check_destroyable(c, principal)
    yield from require_control(stand.canisters)
    for c in list(stand.canisters):
        swept += yield from destroy(c)
    forget(stand)
    return {"swept": swept}

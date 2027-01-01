
import chain
import limits
import locks
import snapshots
import store
from auth import Unauthorized, find, holds, is_monitor, keys, reader_scopes, readable
from content import check_files, check_hash, check_page
import sweeper
from model import (GOVERNANCE, Canister, Event, Stand, Wasm, check_kind, check_name, clip, each, first, governor_kind,
                   install_text, keep_governor, keep_row, kept_governor, loads, orchestra, rename, resolve, size,
                   wrote, writer_controller)
from op import op

CREATE_CYCLES = 2_000_000_000_000  # the default deposit; a policy's "create" overrides it (create_deposit)
LOG_BYTES = 1_000_000  # UTF-8 bytes of the lines one canister_logs reply carries
LOG_LINE = 10_000  # and of one line, about
SETTABLE = {"public", "files", "content", "content_sha256", "install_arg", "config", "policy", "tags"}


def install(c, w, mode, installed=None):
    """`installed` is called once the code is in, before it is checked."""
    wasm = yield from store.read(orchestra().store_id, w.path)
    arg = install_text(c)
    # Kept before the install: from then on a Baton's or a multisig's code may run there, whatever the row says.
    keep_governor(c.canister_id, governor_kind(w.key), c.stand._id if c.stand else "")
    yield from chain.install(c.canister_id, wasm, w.sha256, arg, mode)
    if installed:
        installed()
    actual = (yield from chain.status(c.canister_id))["module_hash"]
    if actual != w.sha256:
        raise Exception(f"{c.name}: module hash {actual or 'none'}, expected {w.sha256}")
    c.wasm, c.wasm_hash = w.key, actual


def record_running(c, module_hash):
    """Make the canister's row say what runs, when something other than an install changed it."""
    if module_hash and module_hash != c.wasm_hash:
        w = first(Wasm, "sha256", module_hash)
        c.wasm, c.wasm_hash = w.key if w else c.wasm, module_hash
        keep_row(c)


def viewers():
    monitor = orchestra().monitor.get("principal")
    return [chain.self_id()] + [monitor] * bool(monitor)


def log_viewers():
    """Canister logs carry whatever a canister's code writes into them, so they are never public: the controllers,
    the conductor (canister_logs), also once it has handed the canister off, and the orchestra's log viewer, if one
    is set, read them."""
    viewer = orchestra().log_viewer
    return [chain.self_id()] + [viewer] * bool(viewer)


def share_viewers():
    """Give every canister the conductor still controls the current status viewers, and the log viewer to those it
    created: an adopted canister's log setting stays as its owner set it. Name the canisters it cannot change."""
    unreachable = []
    for c in each(Canister):
        if c.canister_id and c.canister_id != chain.self_id():
            try:
                yield from chain.update_settings(c.canister_id, viewers=viewers(),
                                                 log_viewers=None if c.adopted else log_viewers())
            except Exception:
                unreachable.append(c.name)
    return unreachable


def create_deposit(c):
    """The cycles a new canister is created with: the first ``create`` on its policy rungs (canister, stand,
    section, orchestra), else CREATE_CYCLES. The IC keeps the creation fee out of it (0.5 TC on a 13-node
    subnet, more on larger ones); the rest is the canister's first balance."""
    return deposit_for(c.policy, c.stand)


def deposit_for(policy, stand):
    for rung in (policy, stand.policy, stand.section.policy, orchestra().policy):
        if (rung or {}).get("create"):
            return int(rung["create"])
    return CREATE_CYCLES


def check_policy(policy, principal, recorded=""):
    """A cycle policy written by ``principal``: its shape (limits.clean_policy), and, unless a controller of the
    conductor writes it (or, with ``recorded``, wrote it: writer_controller), a creation deposit no larger than the
    orchestra's own (CREATE_CYCLES where it names none)."""
    limits.clean_policy(policy)
    most = orchestra().policy.get("create") or CREATE_CYCLES
    if policy.get("create", 0) > most and not writer_controller(principal, recorded):
        raise Unauthorized(f"a policy's creation deposit is at most the orchestra's, {tc(most)}, unless a controller of "
                           "the conductor sets it")
    return policy


def tc(cycles):
    return f"{cycles / 1e12:g} TC"


def check_deposit(amount, controller, what):
    """A creation leaves the treasury its reserve, unless a controller of the conductor asks for it, and then it may
    take only the default deposit out of the reserve: whoever may edit one stand's policy could otherwise spend it."""
    reserve = orchestra().reserve
    spendable = chain.balance() - reserve
    if amount > max(CREATE_CYCLES if controller else 0, spendable):
        advice = " or lower its creation deposit" if controller else ", or a controller of the conductor creates it"
        raise ValueError(f"creating {what} takes {tc(amount)} and would leave the treasury under its reserve of "
                         f"{tc(reserve)} ({tc(max(spendable, 0))} above it): add cycles to the treasury{advice}")
    return amount


def still(c):
    """``c`` as it is after an await, or None when it was deleted meanwhile: a deleted row is not written back."""
    return Canister.load(c._id)


def provision(c, controller=False):
    """Create ``c`` on the chain if it is not there yet, then install it. Unless ``controller`` (a controller of the
    conductor asked), the creation is held to the treasury's reserve and to its stand's daily limit."""
    if not c.canister_id:
        subnet = c.stand.subnet or c.stand.section.subnet
        check_whitelisted(subnet, allow_none=False)
        amount = check_deposit(create_deposit(c), controller, c.name)
        if not controller:
            limits.check_creations(c.stand, 1)
        # Counted before the await, so that two creations in flight on one stand cannot both pass the check.
        c.stand.created = limits.counted(c.stand.created, 1)
        try:
            cid = yield from chain.create([chain.self_id()], amount, subnet)
        except Exception:
            c.stand.created = limits.counted(c.stand.created, -1)
            raise
        row = still(c)
        if row is None:
            raise ValueError(f"'{c.name}' was deleted while its canister {cid} was created: that canister is the "
                             "conductor's, with no row; a controller of the conductor registers or deletes it")
        c = row
        c.canister_id = cid
    yield from install(c, find(Wasm, c.wasm), "reinstall" if c.wasm_hash else "install")
    yield from chain.update_settings(c.canister_id, viewers=viewers(), log_viewers=log_viewers())
    if (c := still(c)) is None:
        return
    c.status = "installed"


def answer(reply):
    """A config call's JSON reply, or {} for one that is not an object of JSON."""
    try:
        got = loads(reply)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def configure(c, call):
    target = call.get("canister") or c.canister_id
    if call.get("text"):
        reply = yield from chain.call_text(target, call["method"], call["arg"])
        failed = reply.startswith("{") and answer(reply).get("ok") is False
    else:
        reply = yield from chain.call(target, call["method"], call["arg"])
        failed = any(tag in reply.split("=")[0].lower() for tag in ("err", "5_048_165"))  # untyped replies hash labels
    if failed:
        raise Exception(f"{c.name}.{call['method']}: {clip(reply, 300)}")


def stand_controllers(c, stand):
    """Every stand canister, quarters included, keeps the orchestra's multisig as a controller."""
    wanted = resolve(c.controllers or [], stand, c.canister_id)
    multisig = resolve(orchestra().multisig_id, stand, c.canister_id)
    if stand and multisig and "$" not in multisig and multisig not in wanted:
        wanted = (wanted or [chain.self_id()]) + [multisig]
    return wanted


def check_ids(c, stand, config, controllers):
    """Every canister and controller named outright, not by a placeholder, is a principal in its canonical text."""
    this = c.canister_id or "$this"
    for call in resolve(config or [], stand, this):
        if call.get("canister") and call["canister"] != this:
            chain.canonical(call["canister"], f"{c.name}: config call {call.get('method')} canister")
    for p in resolve(controllers or [], stand, this):
        if p != this:
            chain.canonical(p, f"{c.name}: controller")


# The management canister, the ICP ledger, the cycles minting canister and the cycles ledger (as chain.py names them).
SYSTEM = frozenset({"aaaaa-aa", "ryjl3-tyaaa-aaaaa-aaaba-cai", "rkp4c-7iaaa-aaaaa-aaaca-cai", "um5iw-rqaaa-aaaaq-qaaba-cai"})


def never_own():
    """The canisters no stand holds, whoever registered them: the management canister, the ledgers and the cycles
    minting canister, the conductor, its store and its page, and the orchestra's multisig."""
    o = orchestra()
    return SYSTEM | ({chain.self_id(), o.store_id, o.frontend_id, resolve(o.multisig_id)} - {""})


def own(row):
    """Whether ``row``'s canister is its stand's own: one the conductor created, or one a controller of the conductor
    adopted. A row somebody else registered proves nothing about the canister it names."""
    return bool(row.canister_id) and (not row.adopted or row.vouched) and row.canister_id not in never_own()


def check_reach(c, stand, config, controllers):
    """Config calls go to the canister or another canister of its stand's own, and its controllers are those, the
    conductor or the orchestra's multisig. The conductor runs the calls as itself, so without this whoever may create on
    one stand would act on every canister the conductor controls."""
    this = c.canister_id or "$this"  # before the canister exists
    # The canister itself counts as the stand's own only as any other row does: one somebody registered does not.
    own_ids = ({this} if not c.adopted or own(c) else set()) | {m.canister_id for m in stand.canisters if own(m)}
    for call in resolve(config or [], stand, this):
        target = call.get("canister") or this
        if target not in own_ids:
            raise Unauthorized(f"{c.name}: the config call {call.get('method')} goes to {target}, not to a canister of "
                               f"stand '{stand.name}'; only a controller of the conductor or an orchestra-wide * grant "
                               "reaches another stand's own canisters")
    keep = own_ids | {chain.self_id(), resolve(orchestra().multisig_id)}
    for p in resolve(controllers or [], stand, this):
        if p not in keep:
            raise Unauthorized(f"{c.name}: controller {p} is not the canister, a canister of stand '{stand.name}', the "
                               "conductor or the multisig; only a controller of the conductor or an orchestra-wide * "
                               "grant names other controllers")


BATON_CODE = GOVERNANCE[0]


def governed(row):
    """A Baton or a multisig (governance), or an adopted canister with no wasm: the conductor does not know what runs
    there."""
    return governance(row) or (row.adopted and not row.wasm)


def target_refusal(target, row, new=False):
    """Why a config call of anyone but a controller of the conductor does not go to ``target`` (``row`` its row, None
    when the orchestra has none; ``new`` for the canister being created), or "" when it may. The conductor makes the
    call as itself, so it goes only to a canister that is some stand's own and runs code the conductor knows: the line
    check_reached draws for calls through the conductor."""
    # By the kept ids too: a Baton whose row was dropped has no row to say what it is.
    if target == resolve(orchestra().multisig_id) or kept_governor(target) is not None or (row is not None and governed(row)):
        return ("a Baton, a multisig or an adopted canister, which acts on its own proposals and approvals; only a "
                "controller of the conductor configures it")
    if new:
        return ""
    if target in never_own():
        return ("a system canister or one of the conductor's own, which no stand holds; only a controller of the "
                "conductor configures it")
    if row is None:
        return "no canister of this orchestra; only a controller of the conductor configures a canister outside it"
    if not own(row):
        return ("a canister somebody registered and no controller of the conductor vouched for; only a controller of "
                "the conductor configures it")
    return ""


def check_governance(c, stand, config):
    """Where a config call of anyone but a controller of the conductor goes, an orchestra-wide `*` grant included: only
    to a canister that is some stand's own (own) and runs code the conductor knows that is not a Baton's or a
    multisig's (target_refusal). Not to a Baton or a multisig, which govern other canisters and act on their own
    proposals and approvals (the conductor is a Baton's top commander, so a call it makes there would set the Baton's
    commanders and policies without the approvals); not to a system canister or one of the conductor's own; not to a
    canister outside the orchestra, nor to a row nobody vouched for. Within that line, check_reach keeps anyone without
    an orchestra-wide `*` grant on the canister's own stand."""
    this = c.canister_id or "$this"
    for call in resolve(config or [], stand, this):
        target = call.get("canister") or this
        row = c if target == this else first(Canister, "canister_id", target)
        why = target_refusal(target, row, new=row is c and not c.canister_id)
        if why:
            raise Unauthorized(f"{c.name}: the config call {call.get('method')} goes to {target}, {why}")


def governance(row):
    """A Baton or a multisig: a canister that governs others, and acts on its own proposals and approvals. Known by its
    row's wasm, by the orchestra's multisig, or by the ids the conductor keeps of every Baton and multisig it created,
    installed or was told of (model.Governor): a row dropped and registered again names no code, and the id still counts."""
    cid = row.canister_id
    return row.wasm.startswith(GOVERNANCE) or bool(cid) and (cid == resolve(orchestra().multisig_id)
                                                             or kept_governor(cid) is not None)


def check_reached(c, principal, what):
    """The conductor calls, browses, starts, stops, snapshots or restores a canister as itself, for anyone but a
    controller of the conductor, only when it is its stand's own (own) and runs code the conductor knows that is not a
    Baton's or a multisig's (governed): it acts as their controller, and on a Baton as its top commander."""
    if chain.is_controller(principal):
        return
    if governed(c) or not own(c):
        raise Unauthorized(f"'{c.name}' is a Baton, a multisig, an adopted canister or one of the conductor's own "
                           f"canisters: only a controller of the conductor may {what} it through the conductor")


def check_acts(c, principal, what):
    """The conductor does not ``what`` its own canister, nor, for anyone but a controller of the conductor, a Baton or a
    multisig: anyone else reaches those through their proposals and approvals."""
    if c.canister_id and c.canister_id == chain.self_id():
        raise ValueError(f"'{c.name}' is the conductor's own canister: it does not {what} itself")
    if governance(c) and not chain.is_controller(principal):
        raise Unauthorized(f"'{c.name}' is a Baton or a multisig: only a controller of the conductor may {what} it here; "
                           "anyone else goes through its proposals")


def check_deployable(c, principal, w=None):
    """Code goes onto a canister the conductor runs. Not onto the conductor itself, and onto a Baton, a multisig or an
    adopted canister (whose code is its owner's) only for a controller of the conductor; nor does anyone else make a
    canister one by installing a Baton's or a multisig's code on it."""
    if not c.canister_id:
        raise ValueError(f"'{c.name}' cannot be deployed from here")
    check_acts(c, principal, "install code on")
    if governed(c) and not chain.is_controller(principal):
        raise Unauthorized(f"'{c.name}' is an adopted canister: only a controller of the conductor installs code on it")
    if w is not None and w.key.startswith(GOVERNANCE) and not chain.is_controller(principal):
        raise Unauthorized(f"{w.key} is a Baton's or a multisig's code: only a controller of the conductor installs it "
                           f"on '{c.name}'")


def check_config(c, stand, config, controllers, by, recorded=""):
    """What ``by`` may have the conductor do with ``config`` and ``controllers`` on ``c``. Whether ``by`` is a controller
    of the conductor is what was recorded when they wrote them (``recorded``, writer_controller); by is "" on a row kept
    from before config_by. Anyone else's config calls go only to a stand's own canisters (check_governance); a `*` grant
    on the whole orchestra, as it stands now, reaches other stands' own canisters and names other controllers, and
    without one they stay on the canister's own stand (check_reach)."""
    controller = writer_controller(by, recorded)
    if not controller:
        check_governance(c, stand, config)
    if not (controller or (bool(by) and "*" in keys(by, "orchestra"))):
        check_reach(c, stand, config, controllers)


def hand_off(c, stand=None):
    stand = stand or c.stand
    check_config(c, stand, c.config, c.controllers, c.config_by, c.config_by_controller)
    for call in resolve(c.config, stand, c.canister_id):
        yield from configure(c, call)
    if (c := still(c)) is None:
        return
    controllers = stand_controllers(c, stand)
    if controllers:
        c.controllers = controllers
        yield from chain.update_settings(c.canister_id, controllers=controllers)
        if (c := still(c)) is None:
            return
    c.status = "ready"


def require_control(cs):
    """Destroy needs the conductor as controller; a handed-off canister is governed elsewhere."""
    governed = []
    for c in cs:
        try:
            c.canister_id and (yield from chain.status(c.canister_id))
        except Exception:
            governed.append(c.name)
    if governed:
        raise ValueError(f"{', '.join(governed)}: governed by {orchestra().multisig_id or 'its controllers'}, "
                         "not the conductor; the conductor cannot destroy it")


def check_whitelisted(subnet, allow_none=True):
    """A subnet the orchestra's whitelist (``subnets``) has, when it has one."""
    subnets = orchestra().subnets
    if subnets and subnet not in subnets and not (allow_none and not subnet):
        raise ValueError(f"subnet '{subnet}' is not in the whitelist")


def check_destroyable(c, principal):
    """The conductor does not destroy itself. Anyone but a controller of the conductor destroys a stand's own canisters
    only: not a Baton, a multisig, one of the conductor's canisters or one somebody registered."""
    check_acts(c, principal, "destroy")
    if not chain.is_controller(principal) and (c.canister_id in never_own() or not own(c)):
        raise Unauthorized(f"'{c.name}' is not its stand's own (one of the conductor's, or one somebody registered): "
                           "only a controller of the conductor destroys it")


def destroy(c):
    locks.check_free(c)
    cid = c.canister_id
    yield from chain.update_settings(cid, freezing=0)
    yield from chain.install_code(cid, sweeper.module())
    yield from chain.lifecycle(cid, "start_canister")
    swept = (yield from chain.status(cid))["cycles"] - sweeper.RESERVE
    if swept > 0:
        yield from chain.call(cid, "sweep")
    yield from chain.lifecycle(cid, "stop_canister")
    yield from chain.lifecycle(cid, "delete_canister")
    c.delete()
    return max(swept, 0)


def unused(name):
    check_name(name, "canister name")
    if Canister[name]:
        raise ValueError(f"canister '{name}' already exists")
    return name


def new_canister(args, **fields):
    c = Canister(name=unused(args["name"]), **fields)
    c.stand = find(Stand, args["stand"])
    return c


@op("canister.create", at="stand")
def canister_create(principal, args):
    w = find(Wasm, args["wasm"])
    controller = chain.is_controller(principal)
    if not controller:
        stand = find(Stand, args["stand"])
        limits.check_holding(stand, len(stand.canisters) + 1)
        if w.key.startswith(BATON_CODE) and any(c.wasm.startswith(BATON_CODE) for c in stand.canisters):
            raise Unauthorized(f"stand '{stand.name}' has its Baton: only a controller of the conductor creates "
                               "another")
    c = new_canister(args, wasm=w.key, kind=w.kind, install_arg=args.get("install_arg"),
                     controllers=args.get("controllers", []), config=args.get("config", []))
    wrote(c, "config_by", principal)
    try:
        check_ids(c, c.stand, c.config, c.controllers)  # before any cycles go into it
        check_config(c, c.stand, c.config, c.controllers, principal)
        yield from provision(c, controller)
    except Exception:
        if not c.canister_id:  # refused or failed before it existed: nothing to keep a row for
            c.delete()
        raise
    yield from hand_off(c, c.stand)
    return {"canister_id": c.canister_id}


@op("canister.create", at="stand")
def canister_register(principal, args):
    """Adopt an existing canister into a stand. It counts as the stand's own (its config calls, controllers, top-ups)
    only when a controller of the conductor adopts it; a controller who registers a row already adopted, in the stand
    and under the name it has, vouches for it."""
    cid = args["canister_id"]
    chain.canonical(cid, "canister_id")  # so that one canister has one text to be found by
    kind = check_kind(args.get("kind", "backend"))
    if cid in never_own():
        raise ValueError(f"{cid} is a system canister or one of the conductor's own, and no stand holds it")
    if not chain.is_canister_id(cid):
        raise ValueError(f"{cid} is not a canister id (a user's principal, or the anonymous one): only a canister is "
                         "registered")
    controller = chain.is_controller(principal)
    known = first(Canister, "canister_id", cid)
    if known and known.adopted and controller:
        here = known.stand.name if known.stand else ""
        if (here, known.name) != (args["stand"], args["name"]):
            # Not the row the controller meant: whoever registered it chose its stand, and would get it as its own.
            raise ValueError(f"{cid} is already in the orchestra as '{known.name}' on stand '{here}', not as "
                             f"'{args['name']}' on stand '{args['stand']}': a controller vouches for a row only in "
                             "its stand and under its name; delete it or register it as it is")
        known.vouched = True
        return {"canister_id": cid, "name": known.name, "vouched": True}
    if known:  # or whoever may deploy on one stand could reach another's
        named = f" as '{known.name}'" if known.stand and readable(reader_scopes(principal), f"stand:{known.stand.name}") \
            else ""
        raise ValueError(f"{cid} is already in the orchestra{named}")
    if not controller:
        stand = find(Stand, args["stand"])
        limits.check_holding(stand, len(stand.canisters) + 1)
    c = new_canister(args, canister_id=cid, kind=kind, adopted=True, vouched=controller,
                     status="ready")
    return {"canister_id": c.canister_id}


@op("canister.config", at="canister")
def canister_set(principal, args):
    c = find(Canister, args["canister"])
    if args.get("policy") and c.canister_id == chain.self_id():
        raise ValueError("the conductor is the treasury: its floor is the orchestra's reserve, not a policy")
    if "install_arg" in args and (governed(c) or governance(c)) and not chain.is_controller(principal):
        raise Unauthorized(f"'{c.name}' is a Baton, a multisig or an adopted canister: only a controller of the "
                           "conductor sets its install argument")
    if "policy" in args:
        check_policy(args["policy"], principal)
    stand = find(Stand, args["stand"]) if "stand" in args else c.stand
    if stand is not c.stand and stand.name != c.stand.name:
        if not holds(principal, "canister.config", f"stand:{stand.name}"):
            raise Unauthorized("needs canister.config on the new stand")
        if not chain.is_controller(principal):
            if c.canister_id and c.canister_id in never_own():
                raise Unauthorized(f"'{c.name}' is one of the conductor's canisters: only a controller of the "
                                   "conductor moves it to another stand")
            limits.check_holding(stand, len(stand.canisters) + 1)
    if "config" in args:
        check_ids(c, stand, args["config"], c.controllers)
        check_config(c, stand, args["config"], c.controllers, principal)
    if "name" in args:
        unused(args["name"])
    check_hash(args.get("content_sha256", ""))
    if "files" in args:
        check_files(args["files"], c.name)
    # Every check above, before anything is written: a refused call changes nothing.
    if stand is not c.stand:
        c.stand = stand
    if "config" in args:
        wrote(c, "config_by", principal, changed=args["config"] != c.config)
    if "name" in args:
        rename(c, args["name"])
    if "content" in args and args["content"] != c.content:
        c.content_sha256 = ""  # another bundle: its own hash, or the one its first round ships
    for key in SETTABLE & args.keys():
        setattr(c, key, args[key])
    return {"canister_id": c.canister_id}


def install_mode(w, args):
    return "reinstall" if args.get("reinstall") else "keep" if w.memory_keep == "true" else "upgrade"


@op("canister.deploy", at=("canister", "stand"))
def canister_upgrade(principal, args):
    w = find(Wasm, args["wasm"])
    if "canister" in args:
        targets = [find(Canister, args["canister"])]
    else:  # a whole stand: its members, not the Baton, the multisig or adopted canisters that govern or own themselves
        targets = [c for c in find(Stand, args["stand"]).canisters
                   if c.canister_id and c.canister_id != chain.self_id() and not governed(c) and not governance(c)]
        if not targets:
            raise ValueError(f"stand '{args['stand']}' has no canister the conductor upgrades")
    mode = install_mode(w, args)
    for c in targets:
        check_deployable(c, principal, w)
        check_page(c)
        locks.check_free(c)
    held = []
    try:
        for c in targets:
            locks.hold(c)
            held.append(c)
        yield from upgrade(principal, targets, w, mode)
    finally:
        for c in held:
            locks.release(c)
    return {"upgraded": [c.name for c in targets], "wasm_hash": w.sha256,
            "canister_id": targets[0].canister_id if "canister" in args else ""}


def went_in(cid, before, target, mode):
    """Whether a failed install changed the canister. The IC leaves it as it was when it refuses one, and loading the
    snapshot then would throw away what the canister saved since. With the same code on both sides the hash cannot
    tell, and only a reinstall can have lost anything."""
    return mode == "reinstall" if before == target else (yield from chain.status(cid))["module_hash"] != before


def upgrade(principal, targets, w, mode):
    """All of `targets` on `w`, or none: a failure loads the snapshot of every one that had changed."""
    taken = []
    for c in targets:
        record_running(c, (yield from chain.status(c.canister_id))["module_hash"])
        taken.append((c, c.wasm, c.wasm_hash, (yield from chain.snapshot(c.canister_id, "take"))))
    try:
        for c in targets:
            yield from install(c, w, mode)
    except Exception as e:
        for c, *_ in taken:
            Event(type="canister_upgrade_failed", caller=principal, canister_id=c.canister_id,
                  payload={"canister": c.name, "wasm": w.key, "error": clip(str(e), 1000)}, ts=chain.now())
        for c, wasm, wasm_hash, snap in taken:
            if (yield from went_in(c.canister_id, wasm_hash, w.sha256, mode)):
                yield from chain.snapshot(c.canister_id, "load", snap)
            yield from chain.snapshot(c.canister_id, "delete", snap)
            c.wasm, c.wasm_hash = wasm, wasm_hash
        raise Exception(f"rolled back: {e}")
    for c, _, _, snap in taken:
        snapshots.taken(c, snap, f"before upgrading to {w.key}")
        yield from snapshots.keep_newest(c)


@op("controller", at="canister")
def canister_controllers(principal, args):
    c, wanted = find(Canister, args["canister"]), args["controllers"]
    if not wanted or not (args.get("force") or {chain.self_id(), orchestra().multisig_id} & set(wanted)):
        raise ValueError("controllers must keep the conductor or the multisig (or pass force)")
    locks.check_free(c)
    yield from chain.update_settings(c.canister_id, controllers=wanted)
    if (row := still(c)) is not None:
        row.controllers = wanted
    return {"canister_id": c.canister_id}


@op("canister.lifecycle", at="canister")
def canister_start(principal, args):
    c = find(Canister, args["canister"])
    check_acts(c, principal, "start")
    check_reached(c, principal, "start")
    yield from chain.lifecycle(c.canister_id, "start_canister")
    if (row := still(c)) is not None:
        row.status = "ready"
    return {"canister_id": c.canister_id}


@op("canister.lifecycle", at="canister")
def canister_stop(principal, args):
    c = find(Canister, args["canister"])
    check_acts(c, principal, "stop")
    check_reached(c, principal, "stop")
    yield from chain.lifecycle(c.canister_id, "stop_canister")
    if (row := still(c)) is not None:
        row.status = "stopped"
    return {"canister_id": c.canister_id}


def log_line(text):
    """``text``, or the start and the end of a long one: a traceback says at its end what went wrong."""
    short = clip(text, LOG_LINE)
    return text if short == text else f"{clip(text, LOG_LINE // 2)} [...] {text[-LOG_LINE // 8:]}"


@op("reader.all", quiet=True)
def canister_logs(principal, args):
    """The newest lines of a canister's log, oldest first, read by the conductor for a reader of the whole orchestra. Not
    for the monitor, which is one too: it reads the logs the IC lets it read as the log viewer, and no others."""
    c = find(Canister, args["canister"])
    if is_monitor(principal):
        raise Unauthorized("the monitor reads logs only from the IC, as the log viewer")
    name, cid, me = c.name, c.canister_id, chain.self_id()
    try:
        rows = yield from chain.logs(cid)
    except Exception as e:
        if "not allowed" not in str(e):
            raise
        raise ValueError(f"Casals may not read the log of '{name}'. A controller of that canister can allow it "
                         "(docs/OPERATIONS.md, Canister logs): "
                         f"icp canister settings update {cid} --add-log-viewer {me} -n ic")
    lines, left = [], LOG_BYTES
    for row in reversed(rows):
        line = {**row, "text": log_line(row["text"])}
        left -= size(line) + 2
        if left < 0:
            break
        lines.append(line)
    return {"canister_id": cid, "lines": lines[::-1], "more": len(lines) < len(rows)}


@op("canister.lifecycle", at="canister")
def canister_snapshot(principal, args):
    c = find(Canister, args["canister"])
    check_acts(c, principal, "snapshot")
    check_reached(c, principal, "snapshot")
    locks.check_free(c)  # pruning could delete the snapshot a deployment goes back to
    name, snap = c.name, (yield from chain.snapshot(c.canister_id, "take"))
    if (c := still(c)) is None:
        raise ValueError(f"'{name}' was deleted while it was snapshotted: its snapshot {snap} stays on the canister")
    c.snapshot = snap
    snapshots.taken(c, snap, "taken from Casals")
    yield from snapshots.keep_newest(c)
    return {"canister_id": c.canister_id, "snapshot_id": snap}


@op("canister.lifecycle", at="canister")
def canister_restore(principal, args):
    c = find(Canister, args["canister"])
    check_acts(c, principal, "restore")
    check_reached(c, principal, "restore")
    locks.check_free(c)
    yield from chain.snapshot(c.canister_id, "load", args.get("snapshot_id") or c.snapshot)
    record_running(c, (yield from chain.status(c.canister_id))["module_hash"])
    return {"canister_id": c.canister_id}


@op("canister.delete", at="canister")
def canister_delete(principal, args):
    """Drop a canister's row; the canister stays as it is. A Baton's or a multisig's row only for a controller of the
    conductor: its id stays kept (governance) all the same."""
    c = find(Canister, args["canister"])
    if governance(c):
        check_acts(c, principal, "drop the row of")
    locks.check_free(c)
    c.delete()
    return {"canister_id": c.canister_id}


@op("controller", at="canister")
def canister_destroy(principal, args):
    c = find(Canister, args["canister"])
    check_destroyable(c, principal)
    yield from require_control([c])
    cid = c.canister_id
    return {"canister_id": cid, "swept": (yield from destroy(c))}

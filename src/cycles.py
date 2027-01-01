import chain
import limits
from auth import find, holds, is_monitor, reader_scopes, readable
from canisters import own, tc
from model import Canister, Event, Stand, each, fitted, orchestra, page_of, resolve
from op import op

SUBNET_SECS = 3600
TOPUP_UNIT = 1_000_000_000_000  # what one top-up is on a canister whose policy names no top-up amount


def is_treasury(c):
    return c.canister_id == chain.self_id()


def policy(c):
    if is_treasury(c):
        return {"min": 0, "topup": 0}
    rungs = [r for r in (c.policy, c.stand.policy, c.stand.section.policy, orchestra().policy) if isinstance(r, dict)]
    return {k: next((r[k] for r in rungs if isinstance(r.get(k), int) and r.get(k)), 0) for k in ("min", "topup")}


def treasury():
    o = orchestra()
    return {"balance": chain.balance(), "reserve": o.reserve, "spendable": max(0, chain.balance() - o.reserve)}


def convert_icp():
    """Turn the treasury's ICP into cycles: the cycles minted, and why some ICP was not converted ("" when all was). The
    ledger block of a transfer is kept until the minting canister gives its final answer: an earlier block without one is
    asked about again first, and no more ICP is sent meanwhile."""
    minted, why = 0, ""
    for block in orchestra().icp_blocks:
        got, no = yield from settle(block)
        minted, why = minted + got, no or why
    if not orchestra().icp_blocks and (block := (yield from chain.send_icp())) is not None:
        orchestra().icp_blocks = [*orchestra().icp_blocks, block]
        got, no = yield from settle(block)
        minted, why = minted + got, no or why
    return minted, why


def settle(block):
    try:
        got = yield from chain.notify_top_up(block)
    except Exception as e:
        got = f"the ICP of ledger block {block} is not converted yet, the next refresh asks again: {e}"
    else:
        orchestra().icp_blocks = [b for b in orchestra().icp_blocks if b != block]
        if isinstance(got, str):
            got = f"the ICP of ledger block {block} was not converted: {got[:300]}"
    if isinstance(got, int):
        return got, ""
    chain.log(f"casals: {got}")
    return 0, got


def spend(cid, amount):
    if amount > treasury()["spendable"]:
        raise ValueError(f"insufficient treasury: need {amount}, spendable {treasury()['spendable']}")
    yield from chain.deposit(cid, amount)


def row(c):
    out = {"name": c.name, "canister_id": c.canister_id, "stand": c.stand.name, "section": c.stand.section.name,
           "cycles": c.cycles, **policy(c)}
    if is_treasury(c):
        return {**out, "treasury": True, "reserve": orchestra().reserve}
    return {**out, "topups_today": limits.count_today(c.topups),
            "topups_per_day": limits.of_stand(c.stand)["canister_topups_per_day"]}


def topup_size(c):
    """What one of a canister's daily top-ups is, in cycles: the orchestra's own top-up amount (its policy, which
    only orchestra.settings sets), or 1 TC. Not the canister's, stand's or section's policy, which their commanders
    set: the daily limit counts cycles, not top-ups of a size the caller chose."""
    return orchestra().policy.get("topup") or TOPUP_UNIT


def check_topup(c, principal, amount):
    """How many of the canister's top-ups for the day ``amount`` uses: its size in top-ups of ``topup_size``, rounded
    up, so that a large amount is not one top-up. Past the daily limit it is refused, unless a controller of the
    conductor asks; the first refusal of a day goes into the events, where the Activity page shows it."""
    most, used, size = limits.of_stand(c.stand)["canister_topups_per_day"], limits.count_today(c.topups), topup_size(c)
    needed = -(-amount // size)
    if chain.is_controller(principal) or used + needed <= most:
        return needed
    if c.topups.get("noted") != limits.today():
        c.topups = {**c.topups, "noted": limits.today()}
        Event(type="topup_limit_reached", caller=principal, canister_id=c.canister_id, ts=chain.now(),
              payload={"canister": c.name, "stand": c.stand.name, "canister_topups_per_day": most})
    left = max(most - used, 0)
    raise ValueError(f"'{c.name}' may get {most} top-ups of {tc(size)} a day (canister_topups_per_day); it had {used} "
                     f"today and this one counts as {needed}, so {left} ({tc(left * size)}) are left until midnight UTC. "
                     "A controller of the conductor tops it up, or raises the limit with stand_set {stand, limits}")


@op("reader", read=True)
def cycles_get(principal, args):
    """The treasury and one page of canisters (``canisters_from``, ``count``); ``next`` continues it. With
    ``canister`` (a name): only that canister's row."""
    scopes = reader_scopes(principal)
    if args.get("canister"):
        got, nxt = [c for c in [Canister[args["canister"]]] if c is not None], None
    else:
        got, nxt = page_of(Canister, args, "canisters")
    rows, nxt = fitted(got, nxt, lambda c: row(c) if readable(scopes, f"stand:{c.stand.name}") else None)
    return {"treasury": treasury(), "balances_at": orchestra().balances_at, "canisters": rows, "next": {"canisters": nxt}}


REFRESH_SECS = 60  # how often a reader of part of the orchestra makes the conductor read balances again
refreshed = {}  # principal → when its last refresh read balances (kept in memory: an upgrade starts it again)


@op("reader")
def cycles_refresh(principal, args):
    """Read the balances again: of every canister for a reader of the whole orchestra or the monitor, who also has the
    treasury's ICP converted; of the canisters the caller reads for anyone else, at most once a minute each."""
    scopes = reader_scopes(principal)
    whole = scopes is None
    if not whole:
        if 0 <= chain.now() - refreshed.get(principal, -REFRESH_SECS) < REFRESH_SECS:
            return {**cycles_get(principal, args), "converted": 0}
        if len(refreshed) > 2000:
            refreshed.clear()
        refreshed[principal] = chain.now()
    converted, why = (yield from convert_icp()) if whole else (0, "")
    ids = [(c._id, c.canister_id) for c in each(Canister) if c.canister_id and readable(scopes, f"stand:{c.stand.name}")]
    for rid, cid in ids:
        if cid == chain.self_id():
            cycles = chain.balance()
        else:
            try:
                cycles = (yield from chain.status(cid))["cycles"]
            except Exception:  # an adopted canister the conductor does not control
                continue
        c = Canister.load(rid)  # after the await: a row deleted meanwhile is not written again
        if c is not None and c.canister_id == cid:
            c.cycles = cycles
    if whole:
        orchestra().balances_at = chain.now()
    return {**cycles_get(principal, args), "converted": converted, **({"not_converted": why} if why else {})}


def refillable(c, principal):
    """Whether the treasury's cycles go to ``c`` for ``principal``: a stand's own canister (canisters.own), not one
    somebody registered; the orchestra's store, page and multisig for the monitor and whoever tops up across the
    whole orchestra; any canister for a controller of the conductor."""
    if chain.is_controller(principal) or own(c):
        return True
    o = orchestra()
    return c.canister_id in {o.store_id, o.frontend_id, resolve(o.multisig_id)} - {""} and (
        is_monitor(principal) or holds(principal, "cycles.top_up", "orchestra"))


@op("cycles.top_up", at=("canister", "stand"), monitor=True)
def cycles_top_up(principal, args):
    if "canister" in args:
        targets = [find(Canister, args["canister"])]
        if is_treasury(targets[0]):
            raise ValueError("the conductor is the treasury: it cannot top itself up")
        if not refillable(targets[0], principal):
            raise ValueError(f"'{targets[0].name}' is not its stand's own (one somebody registered): only a controller "
                             "of the conductor sends it the treasury's cycles")
    else:  # the stand's own canisters: the treasury does not refill what somebody else registered there
        targets = [c for c in find(Stand, args["stand"]).canisters if not is_treasury(c) and refillable(c, principal)]
    amounts = []
    for i, c in enumerate(targets):
        p = policy(c)
        if is_monitor(principal):
            cycles = (yield from chain.status(c.canister_id))["cycles"]
            c = targets[i] = Canister.load(c._id)  # after the await: the row as it is now, or None if it went
            if c is None:
                amounts.append(0)
                continue
            c.cycles = cycles
            amounts.append(p["topup"] if c.cycles < p["min"] else 0)
        else:
            amounts.append(int(args.get("amount", p["topup"])))
    # Every limit checked, and every use counted, in one step before any cycles move: a top-up in flight meanwhile
    # sees what this one is about to send, to every canister of the stand.
    targets = [Canister.load(c._id) if c is not None else None for c in targets]
    uses = [check_topup(c, principal, amount) if c is not None and amount > 0 else 0
            for c, amount in zip(targets, amounts)]
    for c, amount, use in zip(targets, amounts, uses):
        if c is not None and amount > 0:
            c.topups = limits.counted(c.topups, use)
    out = []
    for k, (c, amount, use) in enumerate(zip(targets, amounts, uses)):
        if c is None:
            continue
        if amount > 0:
            c = Canister.load(c._id)  # the previous target's await may have outlived this row
            if c is None:
                continue
            try:
                yield from spend(c.canister_id, amount)
            except Exception:
                uncount(list(zip(targets, amounts, uses))[k:])  # this one and the ones not reached
                raise
            c = Canister.load(c._id)
            if c is None:
                continue
            c.cycles += amount
        out.append({"canister": c.name, "topped_up": amount})
    return {"topped_up": out, "treasury": treasury()}


def uncount(rest):
    """Take back what was counted for the top-ups that did not happen."""
    for c, amount, use in rest:
        if c is not None and amount > 0:
            c = Canister.load(c._id)
            if c is not None:
                c.topups = limits.counted(c.topups, -use)


@op("controller")
def cycles_send(principal, args):
    yield from convert_icp()
    amount = treasury()["spendable"] if args.get("all") else int(args["amount"])
    if "account" in args:
        if amount > treasury()["spendable"]:
            raise ValueError(f"insufficient treasury: spendable {treasury()['spendable']}")
        yield from chain.deposit_account(args["account"], amount)
        return {"account": args["account"], "sent": amount, "treasury": treasury()}
    yield from spend(args["canister_id"], amount)
    return {"canister_id": args["canister_id"], "sent": amount, "treasury": treasury()}


def refresh_subnets():
    chain.set_timer(SUBNET_SECS, refresh_subnets)
    o = orchestra()
    o.creatable_subnets, o.subnets_at = (yield from chain.subnets()), chain.now()


@op(None, read=True)
def subnet_list(principal, args):
    o = orchestra()
    return {"subnets": o.subnets or o.creatable_subnets}

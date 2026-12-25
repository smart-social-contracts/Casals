import chain
import limits
from auth import find, holds, is_monitor, reader_scopes, readable
from canisters import own, tc
from model import Canister, Event, Stand, each, orchestra, page_of, resolve
from op import op

SUBNET_SECS = 3600
TOPUP_UNIT = 1_000_000_000_000  # what one top-up is on a canister whose policy names no top-up amount


def is_treasury(c):
    return c.canister_id == chain.self_id()


def policy(c):
    if is_treasury(c):
        return {"min": 0, "topup": 0}
    rungs = [c.policy, c.stand.policy, c.stand.section.policy, orchestra().policy]
    return {k: next((r[k] for r in rungs if r.get(k)), 0) for k in ("min", "topup")}


def treasury():
    o = orchestra()
    return {"balance": chain.balance(), "reserve": o.reserve, "spendable": max(0, chain.balance() - o.reserve)}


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
    return {"treasury": treasury(), "balances_at": orchestra().balances_at,
            "canisters": [row(c) for c in got if readable(scopes, f"stand:{c.stand.name}")],
            "next": {"canisters": nxt}}


@op("reader")
def cycles_refresh(principal, args):
    converted = yield from chain.convert_icp()
    for c in each(Canister):
        if c.canister_id == chain.self_id():
            c.cycles = chain.balance()
        elif c.canister_id:
            try:
                c.cycles = (yield from chain.status(c.canister_id))["cycles"]
            except Exception:  # an adopted canister the conductor does not control
                pass
    orchestra().balances_at = chain.now()
    return {**cycles_get(principal, args), "converted": converted}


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
    for c in targets:
        p = policy(c)
        if is_monitor(principal):
            c.cycles = (yield from chain.status(c.canister_id))["cycles"]
            amounts.append(p["topup"] if c.cycles < p["min"] else 0)
        else:
            amounts.append(int(args.get("amount", p["topup"])))
    uses = [check_topup(c, principal, amount) if amount > 0 else 0  # every limit before any cycles move
            for c, amount in zip(targets, amounts)]
    out = []
    for c, amount, use in zip(targets, amounts, uses):
        if amount > 0:
            # Counted before the await, so that two top-ups in flight cannot both pass the limit.
            c.topups = limits.counted(c.topups, use)
            try:
                yield from spend(c.canister_id, amount)
            except Exception:
                c.topups = limits.counted(c.topups, -use)
                raise
            c.cycles += amount
        out.append({"canister": c.name, "topped_up": amount})
    return {"topped_up": out, "treasury": treasury()}


@op("controller")
def cycles_send(principal, args):
    yield from chain.convert_icp()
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

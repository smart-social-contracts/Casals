import chain
import limits
from auth import find, is_monitor, reader_scopes, readable
from model import Canister, Event, Stand, each, orchestra, page_of
from op import op

SUBNET_SECS = 3600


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


def check_topup(c, principal):
    """Refuse a top-up past the canister's daily limit, unless a controller of the conductor asks. The first refusal
    of a day goes into the events, where the Activity page shows it."""
    most = limits.of_stand(c.stand)["canister_topups_per_day"]
    if chain.is_controller(principal) or limits.count_today(c.topups) < most:
        return
    if c.topups.get("noted") != limits.today():
        c.topups = {**c.topups, "noted": limits.today()}
        Event(type="topup_limit_reached", caller=principal, canister_id=c.canister_id, ts=chain.now(),
              payload={"canister": c.name, "stand": c.stand.name, "canister_topups_per_day": most})
    raise ValueError(f"'{c.name}' had its {most} top-ups for today; its limit (canister_topups_per_day) is {most}. "
                     "It is topped up again after midnight UTC, or a controller of the conductor tops it up or raises "
                     "the limit with stand_set {stand, limits}")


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


@op("cycles.top_up", at=("canister", "stand"), monitor=True)
def cycles_top_up(principal, args):
    if "canister" in args:
        targets = [find(Canister, args["canister"])]
        if is_treasury(targets[0]):
            raise ValueError("the conductor is the treasury: it cannot top itself up")
    else:
        targets = [c for c in find(Stand, args["stand"]).canisters if not is_treasury(c)]
    amounts = []
    for c in targets:
        p = policy(c)
        if is_monitor(principal):
            c.cycles = (yield from chain.status(c.canister_id))["cycles"]
            amounts.append(p["topup"] if c.cycles < p["min"] else 0)
        else:
            amounts.append(int(args.get("amount", p["topup"])))
    for c, amount in zip(targets, amounts):  # every limit before any cycles move
        if amount > 0:
            check_topup(c, principal)
    out = []
    for c, amount in zip(targets, amounts):
        if amount > 0:
            # Counted before the await, so that two top-ups in flight cannot both pass the limit.
            c.topups = limits.counted(c.topups, 1)
            try:
                yield from spend(c.canister_id, amount)
            except Exception:
                c.topups = limits.counted(c.topups, -1)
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

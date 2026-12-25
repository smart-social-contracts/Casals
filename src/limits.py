"""What a stand may take from the treasury without a controller: how many canisters it holds, how many it creates
in a day (each takes a creation deposit), and how many top-ups each of its canisters gets in a day. And, for the whole
orchestra, how many notification addresses it keeps.

A limit is set orchestra-wide, on a section (for its stands) or on one stand, by the sheet or by a controller of the
conductor; the nearest rung that sets it wins, else DEFAULTS. A controller's own request is never held to them."""

import chain
from model import orchestra

DAY = 86_400
# The largest stand known on 24 Dec 2026 is a realm with 85 quarters: 88 canisters. A realm allows 500 quarters, so
# one that grows past 128 canisters needs a controller to raise its stand's limit. The hosted monitor already mails
# about a canister refilled 3 times in a day; 8 leaves more than twice that.
# Notification addresses: one per grant holder who asks for notices; the conductors known keep fewer than ten.
DEFAULTS = {"stand_canisters": 128, "stand_creations_per_day": 10, "canister_topups_per_day": 8,
            "notification_addresses": 100}
ORCHESTRA_ONLY = {"notification_addresses"}  # one list for the whole orchestra, so no section or stand sets it


def clean(patch, whole_orchestra=False):
    """A rung's limits as given by the sheet or a controller: whole numbers from 0, keys from DEFAULTS."""
    if not isinstance(patch, dict):
        raise ValueError("limits is an object")
    unknown = sorted(set(patch) - set(DEFAULTS))
    if unknown:
        raise ValueError(f"unknown limits: {', '.join(unknown)} (known: {', '.join(sorted(DEFAULTS))})")
    misplaced = [] if whole_orchestra else sorted(set(patch) & ORCHESTRA_ONLY)
    if misplaced:
        raise ValueError(f"limits {', '.join(misplaced)}: set for the whole orchestra only")
    for key, value in patch.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"limits.{key} is a whole number from 0")
    return dict(patch)


def effective(*rungs):
    """Each limit from the nearest rung (first in ``rungs``) that sets it, else its default."""
    return {key: next((r[key] for r in rungs if r and key in r), default) for key, default in DEFAULTS.items()}


def of_stand(stand):
    rungs = effective(stand.limits, stand.section.limits, orchestra().limits)
    return {key: value for key, value in rungs.items() if key not in ORCHESTRA_ONLY}


def today():
    return chain.now() // DAY


def count_today(counter):
    """``counter`` is ``{"day", "count"}``; a count from an earlier day is 0."""
    return counter.get("count", 0) if counter.get("day") == today() else 0


def counted(counter, step):
    return {"day": today(), "count": max(0, count_today(counter) + step)}


def check_holding(stand, holding):
    """Refuse a request that would leave ``stand`` with more than its limit of canisters."""
    most = of_stand(stand)["stand_canisters"]
    if holding > most:
        raise ValueError(f"stand '{stand.name}' would hold {holding} canisters; its limit (stand_canisters) is {most}. "
                         "A controller of the conductor can raise it with stand_set {stand, limits}")


POLICY_KEYS = ("min", "topup", "create")


def clean_policy(policy):
    """A cycle policy as the conductor reads it: some of min, topup and create, each a whole number of cycles."""
    if not isinstance(policy, dict) or set(policy) - set(POLICY_KEYS) or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in policy.values()):
        raise ValueError(f"a policy is an object of {', '.join(POLICY_KEYS)}, each a whole number of cycles")
    return policy


def check_creations(stand, adding):
    """Refuse a request that would create more canisters on ``stand`` today than its limit allows."""
    most, made = of_stand(stand)["stand_creations_per_day"], count_today(stand.created)
    if made + adding > most:
        raise ValueError(f"stand '{stand.name}' has created {made} canisters today and asks for {adding} more; its "
                         f"limit (stand_creations_per_day) is {most}. Ask again after midnight UTC, or a controller "
                         "of the conductor can raise it with stand_set {stand, limits}")

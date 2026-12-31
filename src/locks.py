"""One thing at a time per canister. A deployment (src/deployments.py) works in the background over many messages, so
whatever else would change its canister or the snapshot it goes back to is refused until it has ended."""

import chain
from model import Deployment

UPGRADE_MAX = 900  # seconds; a direct upgrade still marked after this long trapped, which skips its clean-up
upgrading = {}  # canister id -> when a direct upgrade, page deploy or destroy of it began; heap only, a restart ends those too


def active():
    """Every deployment still running, however many: 200 a page of the field's index."""
    out, start = [], 1
    while start:
        got, start = Deployment.find_by("active", "yes", from_id=start, count=200)
        out += got
    return out


def check_free(c):
    for d in active():
        if d.canister_id == c.canister_id:
            raise ValueError(f"deployment {d._id} of '{c.name}' is still running")
    if chain.now() - upgrading.get(c.canister_id, -UPGRADE_MAX) < UPGRADE_MAX:
        raise ValueError(f"an upgrade of '{c.name}' is still running")


def hold(c):
    check_free(c)
    upgrading[c.canister_id] = chain.now()


def release(c):
    upgrading.pop(c.canister_id, None)

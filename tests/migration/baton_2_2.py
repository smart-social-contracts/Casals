"""Upgrade a released Baton (orchestration-baton@2.2.0, the template the stands on staging run) to this branch's build,
on PocketIC, with actions it filed before, and check that they read back the same.

    python3 tests/migration/baton_2_2.py --old seed/templates/orchestration-baton@2.2.0.wasm.gz --new <baton wasm>

1. Install the release with a plain test principal as its top commander, give it an empty canister to manage, and
   file two managed upgrades through its own calls: one it rejects, one left open.
2. Upgrade it in place to this branch's build (an upgrade takes no argument): both actions read back with the same
   status, payload, canisters, proposer and time (get_action), and the listing names both, newest first.
3. Use it: the open action is rejected, and a new one is filed.
4. Upgrade it again and, as the very first call after that, file an action without an action_id: the Baton makes the
   id with no randomness, which a canister does not have in its first messages after an upgrade (basilisk 0.15.2
   raises until its generator is seeded). Approved, the action's first rounds run too.
5. The same right after an install of this branch's build on a canister of its own: its first call takes a canister
   to manage, its second files an action without an action_id, and the action's first rounds run once approved.
   (On PocketIC the generator is seeded before an install call returns, so only step 4 meets the window: there a
   Baton that made ids with uuid4 is refused, and this one is not.)

Plain test principals only. Exits 1 and names each failed check when anything differs.
"""

import argparse
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.candid import Types, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

from pic import CONTROLLER, Conductor  # noqa: E402

INIT = Types.Record({"top_commander": Types.Principal})
KEPT = ("action_id", "status", "payload", "affected_canisters", "proposed_by", "proposed_at")
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAILED {what}: got {got!r}, want {want!r}")


def record(reply):
    """An action as get_action gives it, whichever way the release wraps it."""
    rec = reply.get("action", reply) if isinstance(reply, dict) else {}
    return {k: rec.get(k) for k in KEPT}


def plain(path):
    """The module itself: a released template is stored gzipped."""
    data = Path(path).read_bytes()
    if data[:2] != b"\x1f\x8b":
        return path
    out = tempfile.NamedTemporaryFile(suffix=".wasm", dir="/dev/shm" if os.path.isdir("/dev/shm") else None,
                                      delete=False)
    out.write(gzip.decompress(data))
    out.close()
    return out.name


def upgrade_of(target, path):
    return {"affected_canisters": [target], "payload": {"targets": [{
        "canister_id": target, "registry_namespace": "wasm", "registry_path": path, "wasm_hash": "ab" * 32}]}}


def first_rounds(baton, filed, when):
    """Approve ``filed`` (as a commander of weight 1) and let its first rounds run: none needs random bytes."""
    aid = str(filed.get("action_id"))
    check(f"the action filed {when} has an id", bool(filed.get("action_id")), True)
    check(f"the top commander votes {when}", baton.text("add_commander", json.dumps({
        "principal": CONTROLLER, "capabilities": ["propose:managed_upgrade", "submit_approval:managed_upgrade"]})).get("ok"), True)
    check(f"the action filed {when} is approved", baton.text("submit_approval", aid).get("ok"), True)
    for _ in range(5):
        baton.wait()
    action = baton.text("get_action", aid, query=True)
    check(f"its first rounds {when} ran, and none asked for random bytes",
          (action.get("status") not in ("PENDING", "APPROVED", None), "random" in json.dumps(action).lower()),
          (True, False))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True)
    p.add_argument("--new", required=True)
    a = p.parse_args()
    old = plain(a.old)
    try:
        baton = Conductor()  # a canister of its own on PocketIC, as pic.py makes the conductor's
        arg = encode([{"type": INIT, "value": {"top_commander": Principal.from_str(CONTROLLER).bytes}}])
        check("install the release", baton.install(old, "install", arg), "")
        target = baton._new().to_str()
        check("a canister to manage", baton.text("add_managed_canister", target).get("ok"), True)

        first = baton.text("propose_managed_upgrade", json.dumps(upgrade_of(target, "app@2")))
        check("the release files an action", first.get("ok"), True)
        check("and rejects it", baton.text("reject_action", str(first.get("action_id"))).get("ok"), True)
        second = baton.text("propose_managed_upgrade", json.dumps(upgrade_of(target, "app@3")))
        check("the release files another, left open", second.get("ok"), True)
        ids = [str(first.get("action_id")), str(second.get("action_id"))]
        before = {i: record(baton.text("get_action", i, query=True)) for i in ids}
        check("one rejected, one open", [before[i]["status"] for i in ids][0] != before[ids[1]]["status"], True)

        check("upgrade to this branch", baton.install(a.new, "upgrade"), "")
        after = {i: record(baton.text("get_action", i, query=True)) for i in ids}
        for i in ids:
            check(f"action {i} reads back the same", after[i], before[i])
        listed = baton.text("list_actions", None, query=True)
        check("the listing names both, newest first",
              [str(s.get("action_id")) for s in listed if str(s.get("action_id")) in ids], ids[::-1])

        check("the open action is rejected now", baton.text("reject_action", ids[1]).get("ok"), True)
        third = baton.text("propose_managed_upgrade", json.dumps(upgrade_of(target, "app@4")))
        check("a new action is filed", third.get("ok"), True)

        # A canister has no random bytes in its first messages after an upgrade (basilisk 0.15.2 refuses them until
        # its generator is seeded): an action id needs none, so the first call after an upgrade can be a proposal.
        check("and rejected", baton.text("reject_action", str(third.get("action_id"))).get("ok"), True)
        check("upgrade again", baton.install(a.new, "upgrade"), "")
        fresh = baton.text("propose_managed_upgrade", json.dumps(upgrade_of(target, "app@5")))
        check("the first call after an upgrade files an action with no action_id given", fresh.get("ok") or fresh.get("error"), True)
        first_rounds(baton, fresh, "after the upgrade")

        new = Conductor()
        check("install this branch's build", new.install(a.new, "install", arg), "")
        managed = new._new().to_str()
        check("the first call after the install takes a canister to manage",
              new.text("add_managed_canister", managed).get("ok"), True)
        filed = new.text("propose_managed_upgrade", json.dumps(upgrade_of(managed, "app@6")))
        check("the second files an action with no action_id given", filed.get("ok") or filed.get("error"), True)
        first_rounds(new, filed, "after the install")
    finally:
        if old != a.old:
            os.unlink(old)
    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

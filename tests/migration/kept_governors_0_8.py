"""Upgrade a released 0.8 conductor with Baton rows to this branch, on PocketIC, and check that it keeps the id of every
Baton and multisig its rows and its records name, whatever row names one afterwards.

    python3 tests/migration/kept_governors_0_8.py --old <released conductor wasm> --new <this branch's wasm>

1. Install the release, and orchestra_up a sheet as casals up sends one: the multisig, and two stands with a Baton and a
   backend each, all canisters of PocketIC's the conductor controls, adopted with their code's labels. A grant of *
   on the whole orchestra to a principal that is not a controller of the conductor.
2. On the release, a controller drops the second Baton's row: only the audit of orchestra_up still names it. Then
   64 canisters registered on another stand, each with some 400 KB of files: large rows after the Batons' (the
   release's audit cuts an op's arguments past 2000 characters to their names, so its events are small).
3. Upgrade to this branch and let its rounds run (the backfill of the kept ids after an upgrade, which reads one row
   at a time within a budget per message): no round traps (no reindex_failed event).
4. A controller drops the first Baton's row and the multisig's too. For the holder of *: a config call to either
   Baton's id or to the multisig's is refused as a Baton's or a multisig's (by their kept ids). One to a canister of
   its own stand is refused while that canister's row is one adopted on the release that no controller vouched for,
   and taken once a controller vouches for it (canister_register of the known row); one to a canister no row and no
   record names is refused as no canister of the orchestra, and taken from a controller. Each Baton registered
   again under another name is refused to call_canister, canister_browse and canister_stop, and its row to
   canister_delete. A controller still reaches it.

Plain test principals only (pic.CONTROLLER and self-authenticating principals made from fixed seeds). Exits 1 and
names each failed check.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.principal import Principal  # noqa: E402

from pic import CONTROLLER, Conductor, principal  # noqa: E402

OPS = principal("orchestra-wide-operator")
BATON, MULTISIG = "orchestration-baton@2.2.0", "orchestration-multisig@1.8.0"
REFUSED = ("a Baton, a multisig or an adopted canister", "is a Baton, a multisig, an adopted canister or one of the "
           "conductor's own canisters: only a controller", "is a Baton or a multisig: only a controller")
BIG_ROWS, BIG_BYTES = 64, 400_000
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(got, sort_keys=True)[:600]}\n  want: {json.dumps(want, sort_keys=True)[:600]}")


def refused(what, reply):
    if not any(r in ((reply or {}).get("error") or "") for r in REFUSED):
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(reply)[:600]}\n  want a refusal")


def refused_with(what, reply, text):
    if text not in ((reply or {}).get("error") or ""):
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(reply)[:600]}\n  want a refusal with: {text}")


def ok(reply, what):
    if not (isinstance(reply, dict) and reply.get("ok") is True):
        raise SystemExit(f"{what}: {reply}")
    return reply


def canister_of_its_own(c):
    """A canister of PocketIC's that the conductor controls (with the test's controller)."""
    cid = c.pic.create_canister(settings={"controllers": [[Principal.from_str(CONTROLLER).bytes, c.id.bytes]],
                                          "compute_allocation": [], "memory_allocation": [], "freezing_threshold": []})
    c.pic.add_cycles(cid, 10**13)
    return cid.to_str()


def sheet(ids):
    stand = lambda n: {"name": f"s{n}", "canisters": [  # noqa: E731
        {"name": f"s{n}-baton", "canister_id": ids[f"b{n}"], "adopted": True, "wasm": BATON, "status": "ready"},
        {"name": f"s{n}-api", "canister_id": ids[f"a{n}"], "adopted": True, "wasm": "app@1", "status": "ready"}]}
    return {"name": "staging", "env": "staging", "network": "ic", "multisig_id": ids["m"],
            "sections": [{"name": "Gov", "stands": [{"name": "gov", "canisters": [
                {"name": "multisig", "canister_id": ids["m"], "adopted": True, "wasm": MULTISIG, "status": "ready"}]}]},
                {"name": "Product", "stands": [stand(1), stand(2)]}],
            "grants": [{"scope": "orchestra", "principal": OPS, "permissions": ["*"]}]}


def settle(c, rounds=40):
    for _ in range(rounds):
        c.wait()


def to(cid):
    return [{"canister": cid, "method": "add_commander", "text": True, "arg": "{}"}]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True, help="a released 0.8 conductor wasm")
    p.add_argument("--new", required=True)
    a = p.parse_args()
    print("old", hashlib.sha256(Path(a.old).read_bytes()).hexdigest(), "new",
          hashlib.sha256(Path(a.new).read_bytes()).hexdigest())
    c = Conductor()
    check("install the release", c.install(a.old, "install"), "")
    c.wait()
    ids = {k: canister_of_its_own(c) for k in ("m", "b1", "a1", "b2", "a2")}
    ok(c.run("orchestra_up", sheet(ids)), "up, with the multisig and two Batons adopted")
    settle(c, 10)
    shown = {x["name"]: x.get("wasm") for x in c.run("orchestra_get", {}, query=True).get("canisters", [])}
    check("the release shows the Baton rows", (shown.get("s1-baton"), shown.get("s2-baton")), (BATON, BATON))
    ok(c.run("canister_delete", {"canister": "s2-baton"}), "the release drops the second Baton's row")
    ok(c.run("stand_create", {"section": "Product", "name": "big"}), "a stand for large rows")
    for n in range(BIG_ROWS):
        ok(c.run("canister_register", {"stand": "big", "name": f"big-{n}", "canister_id": canister_of_its_own(c)}),
           f"large row {n}")
        ok(c.run("canister_set", {"canister": f"big-{n}", "files": {"/big.txt": f"{n:03}" + "x" * BIG_BYTES}}),
           f"its files {n}")
    check("upgrade to this branch", c.install(a.new, "upgrade"), "")
    settle(c, 120)
    c.wait(seconds=1000)  # past the rounds' watchdog (900 s), which reports a round that trapped
    settle(c, 5)
    check("no round of the upgrade trapped", [e.get("payload") for e in c.run(
        "orchestra_events", {"type": "reindex_failed"}, query=True).get("events", [])], [])

    ok(c.run("canister_delete", {"canister": "s1-baton"}), "a controller drops the first Baton's row")
    ok(c.run("canister_delete", {"canister": "multisig"}), "and the multisig's")
    for name, cid in (("the first Baton (its row kept until after the upgrade)", ids["b1"]),
                      ("the second Baton (named by the audit only)", ids["b2"]), ("the multisig", ids["m"])):
        refused(f"a config call of the * holder to {name}", c.run("canister_set", {"canister": "s1-api",
                                                                                   "config": to(cid)}, OPS))
    own_call = {"canister": "s1-api", "config": [{"method": "configure", "arg": "()"}]}
    refused_with("a config call of the * holder to a canister of its own stand that no controller vouched for",
                 c.run("canister_set", own_call, OPS),
                 "a canister somebody registered and no controller of the conductor vouched for")
    check("a controller vouches for that canister", c.run(
        "canister_register", {"stand": "s1", "name": "s1-api", "canister_id": ids["a1"]}).get("vouched"), True)
    ok(c.run("canister_set", own_call, OPS), "the same call of the * holder, once a controller vouched for the canister")
    outside = {"canister": "s1-api", "config": to(canister_of_its_own(c))}
    refused_with("a config call of the * holder to a canister no row and no record names",
                 c.run("canister_set", outside, OPS), "no canister of this orchestra")
    ok(c.run("canister_set", outside), "the same call from a controller")
    for n in ("1", "2"):
        ok(c.run("canister_register", {"stand": "s1", "name": f"again-{n}", "canister_id": ids[f"b{n}"]}, OPS),
           f"the * holder registers Baton {n} again")
        for op, extra in (("call_canister", {"method": "add_commander", "arg": "{}"}), ("canister_browse", {}),
                          ("canister_stop", {})):
            refused(f"{op} of the * holder on Baton {n} registered again", c.run(op, {"canister": f"again-{n}", **extra}, OPS))
        refused(f"the * holder drops Baton {n}'s new row", c.run("canister_delete", {"canister": f"again-{n}"}, OPS))
        reached = c.run("canister_stop", {"canister": f"again-{n}"})
        check(f"a controller stops Baton {n}", reached.get("ok"), True)

    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

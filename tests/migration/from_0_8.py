"""Upgrade a released Casals 0.7.1 or 0.8 conductor (or one of this branch's, f755540 as staging runs it) to this
branch, on PocketIC, and check that it keeps its rows and then holds them to this branch's rules with their defaults.
An old conductor of this branch refuses an upper-case id and a public code's slot, and vouches for a controller's
register: the test opens none of those there, and expects the vouching.

    python3 tests/migration/from_0_8.py --old <released conductor wasm> --new <this branch's wasm>

1. Install the release and fill it through its own calls: `orchestra_up` as `casals up` sends it for staging (env
   staging, network ic), a section, two stands, canisters registered on them (canisters of PocketIC's that the
   conductor controls), stand and orchestra grants with a call, a canister policy and tags, a reserve, a monitor, a
   notification address, a wasm row, one canister registered under its id in upper case, which these releases
   accept, and two open slots for access codes that have been public. No limit is set.
2. Upgrade to this branch: every field the release exported, and every canister row it showed, reads back the same;
   the network is still ic.
3. Use it: the limits show their defaults; a creation that would take the treasury under its reserve, or past a
   stand's creations for the day, is refused; a canister registered before the upgrade gets no refill until a
   controller registers it again, and then the monitor's ninth refill of it in a day is refused; an id in
   another text is refused; a grant on one stand reaches no other; an access-code checksum of a code that has been
   public is refused; an emoji sent as CPython's json writes it and a lone escaped surrogate are read on the canister
   as the character and U+FFFD; the row with the upper-case id reads back, cannot be acted on, and is replaced by deleting it
   and registering its canonical id; a code that has been public claims nothing, its open slot reads back and is
   removed, and a new code is claimed once; a message the conductor does not accept leaves its balance as it was.
4. Upgrade again: nothing changes, and an HTTP gateway verifies the answer to GET /version.

Plain test principals only (pic.CONTROLLER and self-authenticating principals made from fixed seeds). Exits 1 and
names each failed check when anything differs.
"""

import argparse
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.principal import Principal  # noqa: E402

from pic import CONTROLLER, Conductor, principal  # noqa: E402

ANN = principal("web-stand-operator")
OPS = principal("orchestra-settings-operator")
MONITOR = principal("the-monitor")
BOB = principal("claims-a-code")
PUBLIC_CODE = "sha256:0ee72a3fff6256024f93326689d0ac6e371020c41cfa925c30e4dfa63b4d9980"  # a code that has been public
EXAMPLE_CODE = "casals"  # the example code this repository publishes (its checksum is on the same list)
DEFAULTS = {"stand_canisters": 128, "stand_creations_per_day": 10, "canister_topups_per_day": 8,
            "notification_addresses": 100}
TC = 10**12
failures = []
KEPT_SLOTS = [True]  # emptied when the old conductor opens no slot for a code that has been public (this branch's do not)


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(got, sort_keys=True)[:600]}\n  want: {json.dumps(want, sort_keys=True)[:600]}")


def contains(what, reply, text):
    got = (reply or {}).get("error") or ""
    if text not in got:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(reply)[:600]}\n  want an error with: {text}")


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


def checksum(code):
    return "sha256:" + hashlib.sha256(code.strip().encode()).hexdigest()


def open_slots(c):
    """The open slots of access codes (grants to a checksum), as the controller sees them."""
    grants = c.run("grant_list", {}, query=True).get("grants", [])
    return sorted((g["scope"], g["principal"], tuple(g["permissions"])) for g in grants
                  if g["principal"].startswith("sha256:"))


def fill(c):
    ok(c.run("orchestra_up", {"name": "staging", "env": "staging", "network": "ic"}), "up, as casals up for staging")
    c.wait()
    web, api, loud = (canister_of_its_own(c) for _ in range(3))
    ok(c.run("section_create", {"name": "Product", "description": "the product"}), "section")
    for stand in ("web", "api"):
        ok(c.run("stand_create", {"section": "Product", "name": stand}), f"stand {stand}")
    ok(c.run("canister_register", {"stand": "web", "name": "web-frontend", "canister_id": web, "kind": "frontend"}),
       "register web")
    ok(c.run("canister_register", {"stand": "api", "name": "api-backend", "canister_id": api}), "register api")
    upper = c.run("canister_register", {"stand": "api", "name": "loud", "canister_id": loud.upper()})
    if "not a principal in its canonical text" in (upper.get("error") or ""):  # a conductor of this branch, as the old
        ok(c.run("canister_register", {"stand": "api", "name": "loud", "canister_id": loud}), "register its canonical id")
        loud = None  # no upper-case row to carry over
    else:
        ok(upper, "register an upper-case id")
    ok(c.run("grant_set", {"scope": "stand:web", "principal": ANN,
                           "permissions": ["canister.create", "canister.config", "cycles.top_up", "stand.edit"],
                           "calls": [{"canister_id": web, "method": "greet"}]}), "stand grant")
    ok(c.run("grant_set", {"scope": "orchestra", "principal": OPS, "permissions": ["orchestra.settings"]}),
       "orchestra grant")
    ok(c.run("canister_set", {"canister": "web-frontend", "tags": ["site"], "policy": {"min": 10**16, "topup": 10**9}}),
       "policy and tags")
    ok(c.run("orchestra_set", {"reserve": TC, "monitor": {"principal": MONITOR, "url": "https://monitor.test"}}),
       "reserve and monitor")
    ok(c.run("me_set", {"email": "ann@example.org"}, ANN), "notification address")
    ok(c.run("wasm_authorize", {"key": "app@1", "path": "/wasm/app@1", "sha256": "ab" * 32}), "wasm row")
    for scope, code in (("stand:web", PUBLIC_CODE), ("stand:api", checksum(EXAMPLE_CODE))):
        slot = c.run("grant_set", {"scope": scope, "principal": code, "permissions": ["canister.config"]})
        if "has been public" in (slot.get("error") or ""):  # a conductor of this branch, as the old: none is opened
            KEPT_SLOTS.clear()
            continue
        ok(slot, f"an open slot at {scope} for a code that has been public")
    return web, api, loud


def rows(c):
    """Every row the conductor exports, keyed, and the canister rows orchestra_get shows (wasm_hash, status, …)."""
    doc = c.run("orchestra_export", {}, query=True)
    out = {("setting", k): v for k, v in doc.items() if k not in ("ok", "wasms", "grants", "sections", "next")}
    out.update({("wasm", w["key"]): w for w in doc.get("wasms", [])})
    out.update({("grant", f"{g['scope']}|{g['principal']}"): g for g in doc.get("grants", [])})
    for sec in doc.get("sections", []):
        out[("section", sec["name"])] = {k: v for k, v in sec.items() if k != "stands"}
        for st in sec.get("stands", []):
            out[("stand", st["name"])] = {k: v for k, v in st.items() if k != "canisters"}
            out.update({("canister", cn["name"]): cn for cn in st.get("canisters", [])})
    view = c.run("orchestra_get", {}, query=True)
    out.update({("shown", cn["name"]): cn for cn in view.get("canisters", [])})
    return out


def kept(before, after):
    """Every key of every row from before, with its value from before (fields added since are extra)."""
    for key, row in before.items():
        if key not in after:
            check(f"{key} is still there", None, row)
        elif isinstance(row, dict):
            check(f"{key} reads back", {k: after[key].get(k) for k in row}, row)
        else:
            check(f"{key} reads back", after[key], row)


def use(c, web, api, loud):
    view = c.run("orchestra_get", {}, query=True)
    check("limits on their defaults", view.get("limits"), DEFAULTS)
    check("each stand on the defaults, nothing created today",
          {s["name"]: (s.get("limits"), s.get("created_today")) for s in view.get("stands", [])},
          {st: ({k: v for k, v in DEFAULTS.items() if k != "notification_addresses"}, 0) for st in ("web", "api")})
    names = sorted(cn["name"] for cn in view.get("canisters", []))

    balance = c.run("cycles_get", {}, query=True)["treasury"]["balance"]
    ok(c.run("orchestra_set", {"reserve": balance}), "a reserve as large as the treasury")
    contains("a grant holder's creation keeps the reserve",
             c.run("canister_create", {"stand": "web", "name": "new-1", "wasm": "app@1"}, ANN),
             "would leave the treasury under its reserve")
    ok(c.run("orchestra_set", {"reserve": TC}), "the reserve as before")
    ok(c.run("stand_set", {"stand": "web", "limits": {"stand_creations_per_day": 0}}), "no creations on web today")
    contains("a stand's creations for the day", c.run("canister_create", {"stand": "web", "name": "new-2",
                                                                          "wasm": "app@1"}, ANN),
             "stand_creations_per_day) is 0")
    ok(c.run("stand_set", {"stand": "web", "limits": {}}), "web back on the defaults")
    contains("a stand's limits are a controller's", c.run("stand_set", {"stand": "web", "limits": {}}, ANN),
             "only a controller of the conductor sets limits")
    check("nothing was created", sorted(cn["name"] for cn in c.run("orchestra_get", {}, query=True)["canisters"]),
          names)

    first = c.run("cycles_top_up", {"canister": "web-frontend"}, MONITOR)
    vouched_before = loud is None  # an old conductor of this branch: its controller's register vouched already
    if vouched_before:
        check("a canister a controller registered before the upgrade is vouched for, and refilled",
              first.get("topped_up", [{}])[0].get("topped_up"), 10**9)
    else:
        contains("a canister registered before the upgrade gets no refill", first, "is not its stand's own")
    check("a controller registers it again, which vouches for it", c.run("canister_register", {
        "stand": "web", "name": "web-frontend", "canister_id": web, "kind": "frontend"}).get("vouched"), True)
    left = 7 if vouched_before else 8  # the day's eight, the first one counted when it was refilled above
    refills = [c.run("cycles_top_up", {"canister": "web-frontend"}, MONITOR) for _ in range(left + 1)]
    check("eight refills a day", [r.get("topped_up", [{}])[0].get("topped_up") for r in refills[:left]], [10**9] * left)
    contains("the ninth is refused", refills[left], "may get 8 top-ups")
    events = c.run("orchestra_events", {"type": "topup_limit_reached"}, query=True).get("events", [])
    check("the operator sees it once", len(events), 1)

    contains("an id in another text", c.run("canister_register", {"stand": "api", "name": "again",
                                                                   "canister_id": api.upper()}),
             "is not a principal in its canonical text")
    contains("a grant on one stand reaches no other",
             c.run("canister_create", {"stand": "web", "name": "new-3", "wasm": "app@1",
                                       "config": [{"canister": api, "method": "set", "arg": "()"}]}, ANN),
             f"the config call set goes to {api}")
    contains("a code that has been public", c.run("grant_set", {"scope": "stand:web", "principal": PUBLIC_CODE,
                                                                 "permissions": ["*"]}), "has been public")

    # JSON as CPython's json.dumps writes an emoji (an escaped surrogate pair), and a lone escaped surrogate: the
    # canister reads them as the character and as U+FFFD, keeps them, and sends them back.
    sent = '{"section": "Product", "description": "\\ud83d\\ude00 and \\udc00"}'
    check("escaped surrogates in an argument", c.text("section_set", sent).get("ok"), True)
    check("read on the canister as their characters", next(s["description"] for s in c.run(
        "orchestra_get", {}, query=True)["sections"] if s["name"] == "Product"), "\U0001F600 and \ufffd")

    if loud:  # an old conductor that took the upper-case id
        contains("the upper-case row cannot be acted on", c.run("canister_start", {"canister": "loud"}),
                 f"is not a principal in its canonical text (did you mean {loud}?)")
        ok(c.run("canister_delete", {"canister": "loud"}), "delete the upper-case row")
        ok(c.run("canister_register", {"stand": "api", "name": "loud", "canister_id": loud}), "register its canonical id")
    check("the canonical row acts", c.run("canister_start", {"canister": "loud"}).get("ok"), True)

    slots = [("stand:api", checksum(EXAMPLE_CODE), ("canister.config",)),
             ("stand:web", PUBLIC_CODE, ("canister.config",))] if KEPT_SLOTS else []
    check("the open slots read back", open_slots(c), slots)
    contains("a code that has been public claims nothing", c.run("grant_claim", {"code": EXAMPLE_CODE}, ANN),
             "has been public")
    check("nor is its message accepted from a stranger", c.refused("grant_claim", {"code": EXAMPLE_CODE}, BOB), True)
    check("the claimer holds nothing", [g for g in c.run("grant_list", {}, query=True)["grants"]
                                        if g["principal"] == BOB], [])
    check("its slot is still there", open_slots(c), slots)
    for scope, code, _ in slots:
        ok(c.run("grant_remove", {"scope": scope, "principal": code}), f"remove the open slot at {scope}")
    check("the open slots are removed", open_slots(c), [])
    code = secrets.token_urlsafe(24)  # a new code, made here and kept nowhere
    ok(c.run("grant_set", {"scope": "stand:web", "principal": checksum(code), "permissions": ["canister.config"]}),
       "an open slot for a new code")
    check("only the new code is accepted from someone signed in without a grant", [
        c.refused("grant_claim", sent, who) for who, sent in (
            (BOB, {"code": code + "x"}), (BOB, {"code": 1}), (BOB, {"code": code, "x": "x" * 5000}),
            ("2vxsx-fae", {"code": code}))], [True] * 4)
    check("a new code is claimed", c.run("grant_claim", {"code": code}, BOB).get("claimed"), ["stand:web"])
    check("its holder has the slot's grant", [(g["scope"], g["permissions"]) for g in
                                              c.run("grant_list", {}, query=True)["grants"] if g["principal"] == BOB],
          [("stand:web", ["canister.config"])])
    contains("a new code is claimed once", c.run("grant_claim", {"code": code}, ANN), "invalid or already used")

    stranger = principal("holds-no-grant")
    check("only messages from callers the conductor knows are run", [
        c.refused(method, {"code": "x" * size}, who) for who, method, size in (
            (stranger, "me_set", 1), (stranger, "grant_claim", 1), (stranger, "http_request", 1),
            (ANN, "grant_claim", 1_000_000), (ANN, "grant_claim", 5000), (BOB, "me_set", 1),
            (MONITOR, "cycles_refresh", 5000), (CONTROLLER, "grant_claim", 5000))], [True] * 4 + [False] * 4)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True, help="a released conductor wasm (v0.7.1, v0.8.x)")
    p.add_argument("--new", required=True)
    a = p.parse_args()
    print("old", hashlib.sha256(Path(a.old).read_bytes()).hexdigest(), "new",
          hashlib.sha256(Path(a.new).read_bytes()).hexdigest())
    c = Conductor()
    check("install the release", c.install(a.old, "install"), "")
    c.wait()
    web, api, loud = fill(c)
    before = rows(c)
    if loud:
        check("the release kept the upper-case id", before[("canister", "loud")]["canister_id"], loud.upper())

    check("upgrade to this branch", c.install(a.new, "upgrade"), "")
    c.wait()
    kept(before, rows(c))
    network = c.run("orchestra_export", {}, query=True).get("network")
    print("network after the upgrade:", json.dumps(network))
    check("the network is still the one casals up stored", network, "ic")
    use(c, web, api, loud)
    c.wait()
    after_use = rows(c)

    check("upgrade to this branch again", c.install(a.new, "upgrade"), "")
    c.wait()
    check("the second upgrade changes nothing", rows(c), after_use)
    status, body = c.get("/version?now")
    check("an HTTP gateway verifies the version", (status, json.loads(body).get("canister")), (200, "casals_backend"))
    check("and nothing else", c.get("/")[0], 503)

    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

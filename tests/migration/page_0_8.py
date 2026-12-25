"""The page of a released conductor (0.8.1-rc4) on this branch's backend: what an operator does on the day the backend
is upgraded ahead of the page.

    python3 tests/migration/page_0_8.py --old <released conductor wasm> --new <this branch's wasm>

The release is installed and filled as tests/migration/from_0_8.py fills it. Then the calls the released page makes
for sign-in, the canister list, Commanders and the audit log (frontend/src/lib/api.ts at v0.8.1-rc4: the same
methods, the same arguments, its paging of 25 rows) run once on the release and once after the upgrade, as the
controller, as a commander of one stand and as a newcomer who redeems an access code. Each call must succeed or fail
as it did on the release, and each reply must still carry every field the release's reply carried, with the same
type. Then the way back: the release installed again over this branch keeps every row it had and answers the same
calls as before, and a stand's own limit set on this branch is there again after the next upgrade. Exits 1 and names
each difference.

Plain test principals only (pic.CONTROLLER and self-authenticating principals made from fixed seeds).
"""

import argparse
import hashlib
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import from_0_8 as filled  # noqa: E402  (sets POCKET_IC_BIN as the other migration tests do)
from pic import CONTROLLER, Conductor, principal  # noqa: E402

PAGE = 25  # frontend/src/lib/pages.ts PAGE
# Fields this branch keeps out of a reply on purpose: the notification address a me_set event of the release logged
# (only readers of contacts see addresses, in orchestra_get).
HIDDEN = {("me_set[].payload", "email")}
ANONYMOUS = "2vxsx-fae"
differences = []


def checksum(code):
    return "sha256:" + hashlib.sha256(code.strip().encode()).hexdigest()


def read_all(c, method, args, sender):
    """frontend/src/lib/pages.ts readAll: pages of PAGE rows, continued through `next` until every list is done."""
    got = c.run(method, {**args, "count": PAGE}, sender, query=True)
    out = dict(got)
    while isinstance(got, dict) and got.get("ok") is not False and any((got.get("next") or {}).values()):
        more = {f"{k}_from": v for k, v in got["next"].items()}
        got = c.run(method, {**args, **more, "count": PAGE}, sender, query=True)
        for k, v in got.items():
            if isinstance(v, list):
                out[k] = out.get(k, []) + v
    out.pop("next", None)
    return out


def shape(value):
    """The fields and types of a reply: a list's rows merged into one shape."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        merged = {}
        for row in value:
            s = shape(row)
            if isinstance(s, dict) and isinstance(merged, dict):
                merged = {**s, **merged}
            else:
                merged = s
        return [merged] if value else []
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return "null" if value is None else type(value).__name__


def by_type(reply):
    """An events reply with its events grouped by type: each type has a payload of its own, and two windows of the
    log hold different types."""
    if not (isinstance(reply, dict) and isinstance(reply.get("events"), list)):
        return reply
    grouped = {}
    for e in reply["events"]:
        grouped.setdefault(e.get("type"), []).append(e)
    return {**{k: v for k, v in reply.items() if k != "events"}, "events by type": grouped}


def covers(where, new, old):
    """Every field of the release's reply is in this branch's, with the same type."""
    if isinstance(old, dict):
        if not isinstance(new, dict):
            differences.append(f"{where}: was an object, now {new}")
            return
        for k, v in old.items():
            if k not in new and where.endswith("events by type"):
                continue  # a type this window of the log does not hold; the event types step checks them all
            if k not in new and any(where.endswith(w) and k == f for w, f in HIDDEN):
                continue
            if k not in new:
                differences.append(f"{where}.{k}: gone")
            else:
                covers(f"{where}.{k}", new[k], v)
    elif isinstance(old, list):
        if not isinstance(new, list):
            differences.append(f"{where}: was a list, now {new}")
        elif old and new:
            covers(f"{where}[]", new[0], old[0])
        elif old and not new:
            differences.append(f"{where}: had rows, now none")
    elif old != "null" and new != old:
        differences.append(f"{where}: was {old}, now {new}")


def day(c, tag, web):
    """One operator's day on the released page; returns {step: (ok, shape)}."""
    newcomer, commander = principal(f"newcomer-{tag}"), principal(f"new-commander-{tag}")
    out = {}

    def step(name, reply):
        ok = not (isinstance(reply, dict) and reply.get("ok") is False)
        out[name] = (ok, shape(by_type(reply)), (reply or {}).get("error", "") if not ok else "")
        return reply

    def view(name, sender):  # api.ts loadView: orchestra_get and grant_list, read whole
        step(f"{name}: orchestra_get", read_all(c, "orchestra_get", {}, sender))
        step(f"{name}: grant_list", read_all(c, "grant_list", {}, sender))

    # Before sign-in the layout reads the orchestra's name with no identity (routes/+layout.svelte).
    step("before sign-in: orchestra_get", read_all(c, "orchestra_get", {}, ANONYMOUS))
    # Sign-in: the login gate reads the view as the identity that signs in (auth.ts _verifyLoginAccess).
    view("sign-in, controller", CONTROLLER)
    view("sign-in, commander of a stand", filled.ANN)
    view("sign-in, newcomer", newcomer)
    # The canister list (routes/+page.svelte).
    step("canister list: orchestra_events", c.run("orchestra_events", {"take": 20}, CONTROLLER, query=True))
    step("canister list: wasm_list", read_all(c, "wasm_list", {}, CONTROLLER))
    step("canister list: cycles_get", read_all(c, "cycles_get", {}, CONTROLLER))
    # Commanders (routes/commanders/+page.svelte): assign, change permissions and calls, a code, remove.
    step("commanders: assign", c.run("grant_set", {"scope": "stand:web", "principal": commander,
                                                   "permissions": ["canister.config"]}))
    step("commanders: permissions", c.run("grant_set", {"scope": "stand:web", "principal": commander,
                                                        "permissions": ["canister.config", "canister.call"],
                                                        "calls": []}))
    step("commanders: calls", c.run("grant_set", {"scope": "stand:web", "principal": commander,
                                                  "permissions": ["canister.config", "canister.call"],
                                                  "calls": [{"canister_id": web, "method": "greet"}]}))
    view("commanders, after the changes", CONTROLLER)
    step("commanders: remove", c.run("grant_remove", {"scope": "stand:web", "principal": commander}))
    code = secrets.token_urlsafe(24)  # the page mints a code in the browser and sends its checksum
    step("commanders: by access code", c.run("grant_set", {"scope": "stand:api", "principal": checksum(code),
                                                           "permissions": ["*"]}))
    # The newcomer redeems it (auth.ts claimAccessCode), then signs in again.
    step("sign-in, newcomer: grant_claim", c.run("grant_claim", {"code": code}, newcomer))
    view("sign-in, newcomer with the code's grant", newcomer)
    # The audit log (routes/activity/+page.svelte): every type, then one type.
    events = step("audit log: orchestra_events", c.run("orchestra_events", {"take": 200}, CONTROLLER, query=True))
    kinds = sorted({e.get("type") for e in (events or {}).get("events", []) if e.get("type")})
    out["audit log: event types"] = (True, kinds, "")
    step("audit log: one type", c.run("orchestra_events", {"take": 200, "type": "grant_set"}, CONTROLLER, query=True))
    step("audit log, commander of a stand", c.run("orchestra_events", {"take": 200}, filled.ANN, query=True))
    return out


def settle(c):
    """Rounds until every stand is built, so that the rows read later do not change underneath."""
    for _ in range(10):
        if all(s.get("built_at") for s in c.run("orchestra_get", {}, query=True).get("stands", [])):
            return
        c.wait()
    raise SystemExit("the stands are not built")


def compare(before, after, when):
    """Each call succeeds or fails as on the release, and keeps every field of its reply."""
    for name, (ok_then, shape_then, error_then) in before.items():
        ok_now, shape_now, error_now = after[name]
        if ok_now != ok_then:
            differences.append(f"{when}, {name}: {'succeeded' if ok_then else 'failed'} on the release, "
                               f"{'succeeds' if ok_now else 'fails'} now ({error_now or error_then})")
        elif name == "audit log: event types":
            gone = sorted(set(shape_then) - set(shape_now))
            if gone:
                differences.append(f"{when}, {name}: no longer logged: {gone}")
        else:
            covers(f"{when}, {name}", shape_now, shape_then)
        print(f"{'ok  ' if ok_now else 'err '} {when}: {name}" + (f"  ({error_now})" if error_now else ""))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True, help="a released conductor wasm (v0.8.1-rc4)")
    p.add_argument("--new", required=True)
    a = p.parse_args()
    print("old", hashlib.sha256(Path(a.old).read_bytes()).hexdigest(), "new",
          hashlib.sha256(Path(a.new).read_bytes()).hexdigest())
    c = Conductor()
    if c.install(a.old, "install"):
        raise SystemExit("the release does not install")
    c.wait()
    web, _, _ = filled.fill(c)
    settle(c)
    before = day(c, "release", web)
    c.wait()
    rows_then = filled.rows(c)
    if c.install(a.new, "upgrade"):
        raise SystemExit("the upgrade is refused")
    c.wait()
    compare(before, day(c, "branch", web), "after the upgrade")

    # The way back: the release installed again over this branch keeps the rows it had and answers its page. A
    # stand's own limit, which the release does not know, is there again after the next upgrade.
    filled.ok(c.run("stand_set", {"stand": "web", "limits": {"stand_creations_per_day": 3}}), "a limit of the stand")
    c.wait()
    refused = c.install(a.old, "upgrade")
    if refused:
        differences.append(f"the way back to the release is refused: {refused[:300]}")
    else:
        c.wait()
        filled.kept(rows_then, filled.rows(c))
        differences.extend(f"after the way back, {f}" for f in filled.failures)
        compare(before, day(c, "back", web), "after the way back")
        c.wait()
        if c.install(a.new, "upgrade"):
            differences.append("the upgrade after the way back is refused")
        else:
            c.wait()
            web_stand = [st for st in c.run("orchestra_get", {}, query=True)["stands"] if st["name"] == "web"]
            got = web_stand[0].get("limits", {}).get("stand_creations_per_day") if web_stand else None
            if got != 3:
                differences.append(f"upgraded again, the stand's own limit is {got}, not 3")

    for d in differences:
        print("DIFF", d)
    print(f"{len(differences)} difference(s)" if differences else
          "the released page's calls answer as before, after the upgrade and after the way back")
    sys.exit(1 if differences else 0)


if __name__ == "__main__":
    main()

"""Templates saved by controllers who stay and by controllers who leave, across an upgrade and a hand-off, on PocketIC.

    python3 tests/migration/template_writers.py --old <the f755540 conductor wasm> --new <this branch's wasm>

Whether a template's writer is a controller of the conductor is recorded when they save it (template_by_controller);
a row from before the record is asked as before. Each template has one member, a Baton (orchestration-baton@2.5.0,
the seed's) that the conductor configures with a call of its own once it is installed, which only a controller's
template may send.

1. On the old conductor: the test's controller saves template A; a second controller saves template B and is then
   removed as a controller.
2. Upgrade. A stand of A builds. A stand of B is refused, as before the upgrade: its row has no record, and B's writer
   is no controller now.
3. The second controller, made a controller again, saves template C. The test's controller saves A again (as
   `casals upgrade --templates` would), unchanged. A tenant holds stand.create on both sections.
4. The conductor's controllers are set to the multisig alone (a stand-in canister), as `casals up` hands it off.
   The tenant orders a stand of C and one of A: both build, their Batons configured.

Plain test principals only. Exits 1 and names each failed check.
"""

import argparse
import gzip
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

from content_full_size import Net  # noqa: E402
from pic import CONTROLLER, principal  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "seed" / "templates"
BATON = "orchestration-baton@2.5.0"
SECOND, TENANT = principal("a-second-controller"), principal("a-tenant")
_CANISTER = Types.Record({"canister_id": Types.Principal})
_CONTROLLERS = Types.Record({"canister_id": Types.Principal,
                             "settings": Types.Record({"controllers": Types.Opt(Types.Vec(Types.Principal))})})
TEMPLATE = {"canisters": [{"name": "{stand}-baton", "wasm": BATON, "kind": "backend",
                           "install_arg": '(record { top_commander = principal "$self" })',
                           "config": [{"method": "set_config", "text": True, "arg": '{"bake_window_seconds": 0}'}]}]}
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(got, default=str)[:600]}\n  want: {json.dumps(want, default=str)[:600]}")


def ok(reply, what):
    if not (isinstance(reply, dict) and reply.get("ok") is True):
        raise SystemExit(f"{what}: {reply}")
    return reply


def controllers(net, *who):
    net.management(net.c.id, "update_settings", _CONTROLLERS, {
        "canister_id": net.c.id.bytes, "settings": {"controllers": [[Principal.from_str(p).bytes for p in who]]}})


def field_id(name):
    """The Candid id of a record field, as an untyped decode names it (_<id>)."""
    h = 0
    for byte in name.encode():
        h = (h * 223 + byte) % 2**32
    return h


def module_hash(net, canister):
    status = decode(net.management(canister, "canister_status", _CANISTER, {"canister_id": canister.bytes}))[0]["value"]
    found = next(v for k, v in status.items() if k in ("module_hash", f"_{field_id('module_hash')}"))  # decoded untyped
    return bytes(found[0]).hex() if found else None


def stand(net, section, name, who=CONTROLLER):
    """Order a stand of ``section``'s template as ``who`` and let it build: its build_error, "" once built."""
    ok(net.c.run("stand_create", {"section": section, "name": name}, who), f"stand {name}")
    for _ in range(120):
        row = next((s for s in net.c.run("orchestra_get", {}, query=True, sender=who).get("stands", [])
                    if s["name"] == name), {})
        if row.get("built_at") or row.get("build_error"):
            return row.get("build_error") or ""
        net.c.wait()
    return "the build did not end"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--old", required=True, help="the f755540 conductor wasm")
    p.add_argument("--new", required=True, help="this branch's conductor wasm")
    a = p.parse_args()
    net = Net(a.old)
    c = net.c
    store = net.canister()
    net.install(store, gzip.decompress((TEMPLATES / "certified-assets@0.3.0.wasm.gz").read_bytes()))
    baton = (TEMPLATES / f"{BATON}.wasm.gz").read_bytes()  # installed as it is, gzipped
    probe = net.canister()
    net.install(probe, baton, encode([{"type": Types.Record({"top_commander": Types.Principal}),
                                       "value": {"top_commander": Principal.from_str(CONTROLLER).bytes}}]))
    sha = module_hash(net, probe)  # what the IC reports for it, as the conductor's install checks
    net.store(store, f"/wasm/{BATON}", baton, "application/wasm")
    ok(c.run("orchestra_up", {"name": "writers", "env": "local", "network": "local", "store_id": store.to_str()}), "up")
    c.wait()
    ok(c.run("wasm_authorize", {"key": BATON, "path": f"/wasm/{BATON}", "sha256": sha, "kind": "backend"}), "the Baton")

    controllers(net, CONTROLLER, SECOND)
    for name, who in (("Stays", CONTROLLER), ("Left", SECOND), ("After", CONTROLLER)):
        ok(c.run("section_create", {"name": name}), f"section {name}")
    ok(c.run("section_set", {"section": "Stays", "template": TEMPLATE}), "A, by the test's controller")
    ok(c.run("section_set", {"section": "Left", "template": TEMPLATE}, SECOND), "B, by a second controller")
    controllers(net, CONTROLLER)  # the second controller leaves

    check("upgrade to this branch", c.install(a.new, "upgrade"), "")
    c.wait()
    check("a stand of A, saved by a controller who stays, builds", stand(net, "Stays", "a1"), "")
    refused = stand(net, "Left", "b1")
    check("a stand of B, saved before the upgrade by a controller who has left, is refused as before",
          "a Baton, a multisig or an adopted canister" in refused, True)

    controllers(net, CONTROLLER, SECOND)
    ok(c.run("section_set", {"section": "After", "template": TEMPLATE}, SECOND), "C, by the second controller")
    ok(c.run("section_set", {"section": "Stays", "template": TEMPLATE}), "A again, unchanged, by the test's controller")
    sections = {s["name"]: s for s in c.run("orchestra_get", {}, query=True).get("sections", [])}
    check("the records", {n: (sections[n].get("template_by"), sections[n].get("template_by_controller"))
                          for n in ("Stays", "Left", "After")},
          {"Stays": (CONTROLLER, "yes"), "Left": (SECOND, ""), "After": (SECOND, "yes")})
    for section in ("After", "Stays"):
        ok(c.run("grant_set", {"scope": f"section:{section}", "principal": TENANT, "permissions": ["stand.create"]}),
           f"a tenant's grant on {section}")
    multisig = net.canister()
    controllers(net, multisig.to_str())  # the hand-off: the multisig alone controls the conductor

    check("after the hand-off, a stand the tenant orders of C builds", stand(net, "After", "c1", TENANT), "")
    check("and one of A, saved again by its controller after the upgrade", stand(net, "Stays", "a2", TENANT), "")
    rows = {x["name"]: x for x in c.run("orchestra_get", {}, query=True, sender=TENANT).get("canisters", [])}
    check("their Batons are ready", (rows.get("c1-baton", {}).get("status"), rows.get("a2-baton", {}).get("status")),
          ("ready", "ready"))

    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

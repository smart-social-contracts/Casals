"""The e2e scenarios. Each takes an `Orchestra` (run_e2e.py) and raises `Fail`."""

from __future__ import annotations

import json
import os
import shutil
import urllib.request

from casals_cli.multisig import propose
from casals_cli.release import TERMINAL
from casals_cli.replica import canister_http_url
from casals_cli.sheetv2 import CONDUCTOR_NAMES
from run_e2e import ENV, REPO, Fail, sh

ACCESS_CODE_ALIAS, ACCESS_CODE, CLAIMER = "invited_operator", "casals", "casals-e2e-claimer"
LOG_VIEWER = "casals-e2e-log-viewer"


def check_controllers(o) -> None:
    for c in o.view()["canisters"]:
        if c["controllers"] and sorted(o.ic.read_controllers(c["canister_id"]) or []) != sorted(c["controllers"]):
            raise Fail(f"{c['name']}: live controllers differ from the row {c['controllers']}")


def own_adopted(o) -> dict[str, str]:
    """The sheet's own `mode: adopted` members (not the conductor's three) and the ids its bindings give them."""
    bindings = o.sheet["environments"][ENV].get("bindings", {})
    return {c["name"]: bindings.get(c["name"], "") for s in o.sheet.get("sections") or []
            for st in s.get("stands") or [] for c in st.get("canisters") or [] if c.get("mode") == "adopted"}


def fresh(o) -> None:
    """The first `up`, unattended. With adopted canisters, --yes alone is refused before anything is created (the
    question about adopting them is answered only by --adopt), then --yes --adopt builds. Without, --yes builds."""
    adopted = own_adopted(o)
    if adopted:
        before = {cid: sorted(o.ic.read_controllers(cid) or []) for cid in adopted.values()}
        out = o.refused("up", o.sheet_path, "--yes")
        if "pass --adopt" not in out or "Nothing was changed" not in out:
            raise Fail(f"up --yes with adopted canisters {sorted(adopted)} was not refused for want of --adopt:\n"
                       f"{out[-1200:]}")
        after = {cid: sorted(o.ic.read_controllers(cid) or []) for cid in adopted.values()}
        if after != before:
            raise Fail(f"the refused up changed the adopted canisters' controllers: {before} -> {after}")
        if os.path.exists(os.path.join(o.home, f"{o.name}.{ENV}.json")):
            raise Fail("the refused up left conductor bindings: a conductor was created")
        o.casals("up", o.sheet_path, "--yes", "--adopt")
    else:
        o.casals("up", o.sheet_path, "--yes")
    view = o.view()
    unready = [c["name"] for c in view["canisters"] if c["status"] != "ready"]
    if unready or not view["built_at"]:
        raise Fail(f"not built: {unready}")
    check_controllers(o)


def idempotent(o) -> None:
    ids, hashes = o.ids(), o.hashes()
    if not o.casals("up", o.sheet_path, "--yes").get("built"):
        raise Fail("a second up did not report the orchestra as built")
    if o.ids() != ids or o.hashes() != hashes:
        raise Fail("a second up changed canisters")


def set_log_viewer(o, value: str) -> None:
    """Only a controller of the conductor names the log viewer: the deployer directly where it is one, else the
    multisig, through a `CallCanister` proposal (the corpus multisigs execute at one signature)."""
    args = {"log_viewer": value}
    res = o.call("orchestra_set", args)
    if res.get("ok"):
        return
    if "only a controller" not in res.get("error", ""):
        raise Fail(f"orchestra_set log_viewer={value!r}: {res}")
    pid, status = propose(o.ic, o.view()["multisig_id"],
                          f'variant {{ CallCanister = record {{ canister = principal "{o.backend()}"; '
                          f'method = "orchestra_set"; arg_json = {json.dumps(json.dumps(args))} }} }}')
    if status != "executed":
        raise Fail(f"multisig proposal #{pid} (log_viewer={value!r}) is {status}")


def adopted_names(o) -> set[str]:
    """Rows Casals did not create: the conductor's own canisters and the sheet's `mode: adopted` members."""
    members = {c["name"] for s in o.sheet.get("sections") or [] for st in s.get("stands") or []
               for c in st.get("canisters") or [] if c.get("mode") == "adopted"}
    return set(CONDUCTOR_NAMES.values()) | members


def private_logs(o) -> None:
    """No canister of the orchestra shows its logs to the anonymous principal. Once the log viewer is saved it reads
    the logs of every canister the conductor created and controls, and of no adopted one; cleared, it reads none. The
    conductor reads its own log, and that of every canister it created or controls, all the while."""
    def reads(cid: str, identity: str) -> bool:
        return o.icp("canister", "logs", cid, identity=identity, check=False).returncode == 0

    canisters = o.view()["canisters"]
    public = [c["name"] for c in canisters if reads(c["canister_id"], "anonymous")]
    if public:
        raise Fail(f"the anonymous principal reads the logs of {public}")
    sh("icp", "identity", "new", LOG_VIEWER, "--storage", "plaintext", check=False)
    viewer = sh("icp", "identity", "principal", "--identity", LOG_VIEWER).stdout.strip()
    adopted = adopted_names(o)
    controlled = [c for c in canisters if c["canister_id"] and c["canister_id"] != o.backend()
                  and o.backend() in (o.ic.read_controllers(c["canister_id"]) or [])]
    mine = {c["name"] for c in controlled} | {c["name"] for c in canisters if c["canister_id"] and c["name"] not in adopted}
    for value in (viewer, ""):
        set_log_viewer(o, value)
        for name in sorted(mine | {CONDUCTOR_NAMES["backend"]}):
            if not isinstance((res := o.call("canister_logs", {"canister": name})).get("lines"), list):
                raise Fail(f"log_viewer={value!r}: the conductor does not read the log of {name}: {res}")
        wrong = [c["name"] for c in controlled
                 if reads(c["canister_id"], LOG_VIEWER) is not (bool(value) and c["name"] not in adopted)]
        if wrong:
            raise Fail(f"log_viewer={value!r}: the log viewer's access is wrong on {wrong} (adopted: {sorted(adopted)})")


def export_roundtrip(o) -> None:
    doc = o.casals("export", o.sheet_path)
    exported = {c["name"]: c["canister_id"] for s in doc["sections"] for st in s["stands"] for c in st["canisters"]}
    if exported != o.ids():
        raise Fail(f"export does not list the live canisters: {sorted(set(exported) ^ set(o.ids()))}")


def templates(o) -> list[dict]:
    return [s for s in o.sheet["sections"] if (s.get("arrangements") or {}).get("stand_template")]


def runtime_stand(o) -> None:
    for sec in templates(o):
        tmpl, name = sec["arrangements"]["stand_template"], "tenant-e2e"
        numbered = [c["name"] for c in tmpl["canisters"] if c.get("optional")]
        for n, created in (("1", True), ("2", False)):
            res = o.call("stand_create", {"section": sec["name"], "name": name, "members": [m.replace("{n}", n) for m in numbered]})
            if not res.get("ok") or res["created"] is not created:
                raise Fail(f"stand_create {name} (member {n}): {res}")
            want = {c["name"].replace("{stand}", name).replace("{n}", n) for c in tmpl["canisters"]}
            o.wait(f"stand {name}", lambda: built(o, name, want))
        check_controllers(o)


def built(o, stand: str, want: set[str]) -> bool:
    rows = [c for c in o.view()["canisters"] if c["stand"] == stand]
    if any(c["build_error"] for c in rows):
        raise Fail(f"stand {stand}: {rows[0]['build_error']}")
    return want <= {c["name"] for c in rows if c["status"] == "ready"} and all(c["stand_built_at"] for c in rows)


def sole_members(o) -> list[dict]:
    view = o.view()
    batons = {c["stand"]: c for c in view["canisters"] if c["wasm"].startswith("orchestration-baton@")}
    return [c for c in view["canisters"] if c["stand"] in batons and c["controllers"]
            and batons[c["stand"]]["canister_id"] in c["controllers"] and view["canister_id"] not in c["controllers"]
            and c["wasm"].startswith("hello-world-rust@")]


def baton_upgrade(o) -> None:
    members, ms = sole_members(o), o.view()["multisig_id"]
    if not members:
        return
    changed = json.loads(json.dumps(o.sheet))
    changed["registry"]["wasms"].append({"family": "hello-world-rust", "version": "1.0.1",
                                         "source": "local:seed/templates/hello-world-rust@1.0.1.wasm.gz"})
    path = o.write("upgrade.json", changed)
    for version, sheet in (("1.0.1", path), ("1.0.0", path)):
        before = o.hashes()
        res = o.casals("upgrade", sheet, "--wasm", f"hello-world-rust@{version}")
        for row in res["rows"]:
            if row["result"] != "pending":
                raise Fail(f"a sole-handed member must become a baton proposal: {row}")
        for baton_id, action_id in {(r["baton_id"], r["action_id"]) for r in res["rows"]}:
            action = (f'variant {{ CallCanister = record {{ canister = principal "{baton_id}"; '
                      f'method = "submit_approval"; arg_json = "{action_id}" }} }}')
            pid, status = propose(o.ic, ms, action)
            if status != "executed":
                raise Fail(f"multisig proposal #{pid} is {status}")
        names = {r["canister"] for r in res["rows"]}
        o.wait(f"baton upgrade to {version}", lambda: all(o.hashes()[n] != before[n] for n in names), 10)
        for baton_id, action_id in {(r["baton_id"], r["action_id"]) for r in res["rows"]}:
            o.wait(f"baton action {action_id}", lambda: baton_done(o, baton_id, action_id), 10)
        for stand in {m["stand"] for m in members}:
            o.call("baton_sync", {"stand": stand})
        rows = {c["name"]: c for c in o.view()["canisters"]}
        stale = [n for n in names if rows[n]["wasm"] != f"hello-world-rust@{version}"]
        if stale:
            raise Fail(f"baton_sync left Casals' rows behind the baton's upgrade to {version}: {stale}")


def baton_done(o, baton_id: str, action_id: str) -> bool:
    """The baton takes one action at a time: the next proposal waits for this one to finish."""
    res = o.call("baton_action", {"canister_id": baton_id, "action_id": action_id})
    status = ((res.get("action") or {}) if res.get("ok", True) else {}).get("status")
    if status in TERMINAL and status != "COMPLETE":
        raise Fail(f"baton action {action_id} ended {status}")
    return status == "COMPLETE"


def release_stand(o) -> str | None:
    """The stand this scenario releases: one whose Baton runs stand releases (orchestration-baton 2.x), with the
    `<stand>-backend` and `<stand>-frontend` it moves, in an orchestra with a bundle to build the release from. Each
    other stand with such a Baton is named, with why it is left out; the stand-release orchestra must have one."""
    bundles = (o.sheet.get("registry") or {}).get("bundles") or []
    for sec in o.sheet["sections"]:
        for st in sec.get("stands") or []:
            if not any(c["wasm"].startswith("orchestration-baton@2.") for c in st["canisters"]):
                continue
            names = {c["name"] for c in st["canisters"]}
            missing = [n for n in (f"{st['name']}-backend", f"{st['name']}-frontend") if n not in names]
            why = f"it has no {' and no '.join(missing)}" if missing else "" if bundles else "the sheet has no bundle"
            if not why:
                return st["name"]
            print(f"    stand_release: stand {st['name']} left out: {why}")
    if o.name == "stand-release":
        raise Fail("stand-release has no stand the release scenario fits")
    return None


def stand_release(o) -> None:
    stand = release_stand(o)
    if stand is None:
        return
    rows = {c["name"]: c for c in o.view()["canisters"] if c["stand"] == stand}
    backend, frontend = f"{stand}-backend", f"{stand}-frontend"
    rel = os.path.join(o.home, "release")
    os.makedirs(rel, exist_ok=True)
    shutil.copy(os.path.join(REPO, "seed", "templates", "hello-world-rust@1.0.1.wasm.gz"),
                os.path.join(rel, "hello_backend.wasm.gz"))
    dist = os.path.join(o.home, "release-dist")
    src = next(b for b in o.sheet["registry"]["bundles"])["source"].removeprefix("local:")
    shutil.copytree(src, dist, dirs_exist_ok=True)
    open(os.path.join(dist, "release.txt"), "w").write("hello 2.0.0\n")
    o.casals("bundle", dist, "-o", os.path.join(rel, "hello_frontend.tgz"))
    checks = os.path.join(o.home, "checks.json")

    def build(version: str, contains: str) -> str:
        json.dump({"frontend": {"http": [{"path": "/release.txt", "contains": contains}]}}, open(checks, "w"))
        out = os.path.join(rel, f"casals-release-{version}.json")
        o.casals("release", "build", "--product", "hello", "--version", version,
                 "--wasm", f"backend={rel}/hello_backend.wasm.gz", "--family", "backend=hello-world-rust",
                 "--bundle", f"frontend={rel}/hello_frontend.tgz", "--checks", checks, "-o", out, check=False)
        if not o.casals("release", "verify", out)["ok"]:
            raise Fail(f"release verify {out} failed")
        return out

    good, bad = build("2.0.0", "hello 2.0.0"), build("2.0.1", "NOT SERVED")
    preview = o.casals("upgrade", o.sheet_path, "--release", good, "--stand", stand, "--dry-run")["stands"][0]
    if {m["role"]: m["change"] for m in preview["members"]} != {"backend": "upgrade", "frontend": "upgrade"}:
        raise Fail(f"dry run: {preview}")

    before = o.hashes()
    res = o.casals("upgrade", o.sheet_path, "--release", good, "--stand", stand, "--wait",
                   "--message", "Upgrading to hello 2.0.0", "--duration", "5", "--bake", "0")
    if res["stands"][0]["result"] != "complete":
        raise Fail(f"release {good}: {res}")
    after = o.hashes()
    if after[backend] == before[backend] or after[frontend] != before[frontend]:
        raise Fail(f"the backend must move and the frontend keep its module: {before} → {after}")
    if b"hello 2.0.0" not in (o.serves(frontend, "/release.txt") or b"") or not o.serves(frontend, "/canister_ids.js"):
        raise Fail("the frontend does not serve the release bundle with its per-deployment files")
    view = o.view()
    rows = {c["name"]: c for c in view["canisters"]}
    if rows[backend]["wasm"] != "hello-world-rust@2.0.0" or not rows[frontend]["content"].startswith("release/hello/2.0.0/"):
        raise Fail(f"the conductor did not record the release: {rows[backend]['wasm']}, {rows[frontend]['content']}")
    if next(s for s in view["stands"] if s["name"] == stand)["release"] != "hello@2.0.0":
        raise Fail("the stand does not show its release")

    res = o.casals("upgrade", o.sheet_path, "--release", bad, "--stand", stand, "--wait", "--bake", "0", check=False)
    if res.get("stands", [{}])[0].get("result") != "rolled_back":
        raise Fail(f"a failing frontend check must roll the stand back: {res}")
    if o.hashes() != after or b"hello 2.0.0" not in (o.serves(frontend, "/release.txt") or b""):
        raise Fail("after the rollback the stand does not run 2.0.0 again")
    if "already runs" not in o.casals("upgrade", o.sheet_path, "--release", good, "--stand", stand, "--dry-run",
                                      check=False)["stands"][0].get("error", ""):
        raise Fail("a stand on 2.0.0 must report that it already runs it")


def content_change(o) -> None:
    bundles = o.sheet["registry"].get("bundles") or []
    if not bundles:
        return
    entry = bundles[0]
    new_dir = os.path.join(o.home, "dist-v2")
    shutil.copytree(entry["source"].removeprefix("local:"), new_dir, dirs_exist_ok=True)
    open(os.path.join(new_dir, "v2.txt"), "w").write("only in v2\n")
    # Past a list page (100 keys), each file carrying its .ic-assets headers, and one file of two chunks:
    # the realm frontend (138 files) stalled at 100 when every round re-parsed the applied properties.
    # A round writes its files at the same time: every one must come back with its own bytes.
    os.makedirs(os.path.join(new_dir, "bulk"), exist_ok=True)
    bulk = {f"/bulk/f{i:03}.js": f"export const n = {i};\n".encode() for i in range(150)}
    bulk["/bulk/big.bin"] = bytes(range(256)) * 10_000
    for page, data in bulk.items():
        open(new_dir + page, "wb").write(data)
    packed = o.casals("bundle", new_dir, "-o", os.path.join(o.home, "v2.tgz"))
    changed = json.loads(json.dumps(o.sheet))
    changed["registry"]["bundles"].append({"path": entry["path"] + "-v2", "source": "local:" + os.path.join(o.home, "v2.tgz"),
                                          "sha256": packed["bundle_sha256"]})
    for sec in changed["sections"]:
        for st in sec.get("stands") or []:
            for c in st["canisters"]:
                if c.get("content") == entry["path"]:
                    c["content"] = entry["path"] + "-v2"
    path = o.write("content.json", changed)
    frontends = [c["name"] for c in o.view()["canisters"] if c.get("content") == entry["path"]]
    for ns, sheet, present in ((entry["path"] + "-v2", path, True), (entry["path"], o.sheet_path, False)):
        res = o.casals("upgrade", sheet, "--content", ns)
        if {r["result"] for r in res["rows"]} != {"synced"}:
            raise Fail(f"upgrade --content {ns}: {res['rows']}")
        for name in frontends:
            for page in ("/v2.txt", "/bulk/f149.js", "/bulk/big.bin"):
                if (o.serves(name, page) is not None) is not present:
                    raise Fail(f"{name}: {page} {'missing' if present else 'still served'} after {ns}")
        for name in frontends if present else []:
            wrong = [page for page, data in bulk.items() if o.serves(name, page) != data]
            if wrong:
                raise Fail(f"{name}: {len(wrong)} files differ from the bundle after {ns}, e.g. {wrong[:3]}")
        if present and os.path.exists(os.path.join(new_dir, ".ic-assets.json5")):
            for name in frontends:
                for page in ("/index.html", "/v2.txt"):
                    url = canister_http_url(o.ids()[name], page)
                    if not urllib.request.urlopen(url, timeout=10).headers.get("Content-Security-Policy"):
                        raise Fail(f"{name}{page}: no Content-Security-Policy from .ic-assets.json5")


def access_code(o) -> None:
    checksum = (o.sheet["environments"][ "local"].get("principals") or {}).get(ACCESS_CODE_ALIAS)
    if not checksum:
        return
    grants = lambda: o.call("grant_list", query=True)["grants"]  # noqa: E731
    slot = next((g for g in grants() if g["principal"] == checksum and g["scope"].startswith("stand:")), None)
    if slot is None:
        raise Fail(f"no unclaimed {ACCESS_CODE_ALIAS} slot on a stand: {grants()}")
    sh("icp", "identity", "new", CLAIMER, "--storage", "plaintext", check=False)
    claimer = sh("icp", "identity", "principal", "--identity", CLAIMER).stdout.strip()
    if o.call("grant_claim", {"code": "NOT-IT"}, identity=CLAIMER).get("ok") is not False:
        raise Fail("a wrong code was accepted")
    res = o.call("grant_claim", {"code": ACCESS_CODE}, identity=CLAIMER)
    if not res.get("ok") or slot["scope"] not in res["claimed"]:
        raise Fail(f"claim failed: {res}")
    if o.call("grant_claim", {"code": ACCESS_CODE}, identity=CLAIMER).get("ok") is not False:
        raise Fail("the code was not spent")
    if not o.call("grant_remove", {"scope": slot["scope"], "principal": claimer}).get("ok"):
        raise Fail("grant_remove failed")
    if any(g["principal"] == claimer and g["scope"] == slot["scope"] for g in grants()):
        raise Fail("the claimer still holds the grant")


def cycles_and_snapshot(o) -> None:
    res = o.call("cycles_refresh")
    if res.get("ok") is False or not any(c["cycles"] for c in res["canisters"]):
        raise Fail(f"cycles_refresh read no balance: {res}")
    view = o.view()
    target = next((c for c in view["canisters"] if c["status"] == "ready" and c["wasm"].startswith("hello-world")
                   and view["canister_id"] in c["controllers"]), None)
    if target is None:
        return
    before = o.hashes()[target["name"]]
    for method in ("canister_snapshot", "canister_restore"):
        res = o.call(method, {"canister": target["name"]})
        if not res.get("ok"):
            raise Fail(f"{method} {target['name']}: {res}")
    if o.hashes()[target["name"]] != before:
        raise Fail("restoring the last snapshot changed the module")


SCENARIOS = [fresh, idempotent, private_logs, stand_release, content_change, runtime_stand, baton_upgrade,
             access_code, cycles_and_snapshot, export_roundtrip]

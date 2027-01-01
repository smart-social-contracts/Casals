"""Stand release on PocketIC, with plain test principals: the four cases of
packages/orchestration/baton/tests/test_release_integration.py, which needs icp-cli's local network and its identities.

    python3 tests/migration/baton_release.py --baton <baton wasm>

A Motoko backend (tests/fixtures/managed_canister, built here with moc) and a certified-assets frontend
(seed/templates/hello-world-frontend.wasm.gz) move together through a Baton release, with the maintenance canister
(seed/templates/casals-maintenance@1.0.1.wasm.gz) in between; the artifacts come from a casals-store
(certified-assets@0.3.0):

1. a release completes: the maintenance page and ic-domains are served during the window, then the backend runs v2,
   the frontend serves the v2 bundle with its headers, what only v1 had is gone, ic-domains is kept, each member keeps
   the snapshot taken before, and the maintenance window is over;
2. a snapshot restore takes both members back to v1;
3. a release whose frontend check fails rolls the whole stand back, and the frontend takes new batches again;
4. a release proposed against a module the backend does not run is rejected at pre-flight;
5. the maintenance canister takes updates from its controllers only, and what it does not accept costs it nothing.

The pages are read by calling http_request on the asset canister as a query: status, body, content type and the
certification headers are checked, not the certificate itself. The full certificate check, through an HTTP gateway,
stays with the icp-cli version, which orchestration-integration.yml runs. Exits 1 and names each failed check.
"""

import argparse
import base64
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

from pic import CONTROLLER, new_pocket_ic, principal  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "packages" / "orchestration" / "baton" / "tests" / "fixtures"
TEMPLATES = ROOT / "seed" / "templates"
MOC = os.environ.get("MOC", os.path.expanduser("~/.cache/mops/moc/1.9.0/moc"))
CORE = os.environ.get("MOTOKO_CORE", os.path.expanduser("~/.cache/mops/packages/core@2.5.0/src"))
NS = "release-tests"
BUNDLE_NS = f"{NS}/frontend-2"
V1_INDEX = b"<html><body>stand v1</body></html>"
V2_FILES = {
    "index.html": (b"<html><body>stand v2</body></html>", "text/html"),
    "assets/app.js": (b"console.log('v2');\n" * 50, "text/javascript"),
}
TERMINAL = ("COMPLETE", "ROLLED_BACK", "NEEDS_ATTENTION", "FAILED_STAGING", "REJECTED_PREFLIGHT")
WINDOW = ("MAINTENANCE", "STOPPING", "UPGRADING", "STARTING", "VERIFYING")
CHUNK = 1_000_000
BLOB = Types.Vec(Types.Nat8)
_HASH = Types.Record({"hash": BLOB})
_UPLOAD = Types.Record({"canister_id": Types.Principal, "chunk": BLOB})
_INSTALL = Types.Record({
    "mode": Types.Variant({"install": Types.Null, "reinstall": Types.Null, "upgrade": Types.Opt(Types.Record({
        "skip_pre_upgrade": Types.Opt(Types.Bool),
        "wasm_memory_persistence": Types.Opt(Types.Variant({"keep": Types.Null, "replace": Types.Null}))}))}),
    "target_canister": Types.Principal, "store_canister": Types.Opt(Types.Principal), "chunk_hashes_list": Types.Vec(_HASH),
    "wasm_module_hash": BLOB, "arg": BLOB, "sender_canister_version": Types.Opt(Types.Nat64)})
_CANISTER = Types.Record({"canister_id": Types.Principal})
_CONTROLLERS = Types.Record({"canister_id": Types.Principal,
                             "settings": Types.Record({"controllers": Types.Opt(Types.Vec(Types.Principal))})})
_STORE = Types.Record({"key": Types.Text, "content_type": Types.Text, "content_encoding": Types.Text, "content": BLOB,
                       "sha256": Types.Opt(BLOB)})
_HTTP_REQUEST = Types.Record({"url": Types.Text, "method": Types.Text, "body": BLOB,
                              "headers": Types.Vec(Types.Tuple(Types.Text, Types.Text)),
                              "certificate_version": Types.Opt(Types.Nat16)})
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAILED {what}: got {got!r}, want {want!r}")


def label(name):
    """The Candid field id of ``name``, as an untyped decode names the field (``_<id>``)."""
    h = 0
    for b in name.encode():
        h = (h * 223 + b) % 2**32
    return f"_{h}"


def field(record, name):
    return record[name] if name in record else record[label(name)]


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Net:
    """One PocketIC instance; every call as the controller of the canisters made here, a plain test principal."""

    def __init__(self):
        self.pic = new_pocket_ic()
        self.me = Principal.from_str(CONTROLLER)
        self.holder = self.canister()

    def canister(self):
        self.pic.set_sender(self.me)
        cid = self.pic.create_canister(settings={"controllers": [[self.me.bytes]], "compute_allocation": [],
                                                 "memory_allocation": [], "freezing_threshold": []})
        self.pic.add_cycles(cid, 10**15)
        return cid

    def management(self, canister, method, typ, value):
        self.pic.set_sender(self.me)
        effective = {"CanisterId": base64.b64encode(canister.bytes).decode()}
        return bytes(self.pic.update_call_with_effective_principal(None, effective, method,
                                                                    encode([{"type": typ, "value": value}])))

    def install(self, canister, wasm: bytes, arg=None, gzipped=False):
        """``wasm`` installed as it is (its module hash is its sha256), in chunks through the holder's chunk store."""
        data = gzip.compress(wasm, mtime=0) if gzipped else wasm
        hashes = []
        for i in range(0, len(data), CHUNK):
            reply = self.management(self.holder, "upload_chunk", _UPLOAD, {"canister_id": self.holder.bytes,
                                                                            "chunk": data[i:i + CHUNK]})
            hashes.append({"hash": decode(reply, _HASH)[0]["value"]["hash"]})
        for _ in range(10):
            try:
                self.management(canister, "install_chunked_code", _INSTALL, {
                    "mode": {"install": None}, "target_canister": canister.bytes, "store_canister": [self.holder.bytes],
                    "chunk_hashes_list": hashes, "wasm_module_hash": hashlib.sha256(data).digest(),
                    "arg": encode([]) if arg is None else arg, "sender_canister_version": []})
                break
            except Exception as e:  # noqa: BLE001 - the replica's reject text is what the check reports
                if "CanisterInstallCodeRateLimited" not in str(e):
                    raise
                for _ in range(10):
                    self.pic.tick()
        self.management(self.holder, "clear_chunk_store", _CANISTER, {"canister_id": self.holder.bytes})

    def add_controller(self, canister, also):
        self.management(canister, "update_settings", _CONTROLLERS, {
            "canister_id": canister.bytes, "settings": {"controllers": [[self.me.bytes, also.bytes]]}})

    def module_hash(self, canister):
        status = decode(self.management(canister, "canister_status", _CANISTER, {"canister_id": canister.bytes}))[0]
        found = field(status["value"], "module_hash")
        return bytes(found[0]).hex() if found else None

    def text(self, canister, method, arg="", query=False):
        """A ``(text) -> (text)`` method, or ``() -> (text)`` when ``arg`` is None; JSON replies decoded."""
        self.pic.set_sender(self.me)
        call = self.pic.query_call if query else self.pic.update_call
        args = encode([]) if arg is None else encode([{"type": Types.Text, "value": arg}])
        out = decode(bytes(call(canister, method, args)))[0]["value"]
        try:
            return json.loads(out)
        except ValueError:
            return out

    def store(self, canister, key, data, content_type):
        self.pic.set_sender(self.me)
        self.pic.update_call(canister, "store", encode([{"type": _STORE, "value": {
            "key": key, "content_type": content_type, "content_encoding": "identity", "content": data,
            "sha256": [hashlib.sha256(data).digest()]}}]))
        return sha(data)

    def page(self, canister, path):
        """(status, headers in lower case, body) of ``path``, from the asset canister's http_request, as a query."""
        self.pic.set_sender(self.me)
        reply = decode(bytes(self.pic.query_call(canister, "http_request", encode([{"type": _HTTP_REQUEST, "value": {
            "url": path, "method": "GET", "body": b"", "headers": [], "certificate_version": [2]}}]))))[0]["value"]
        headers = {}
        for h in field(reply, "headers"):
            k, v = (h["_0"], h["_1"]) if isinstance(h, dict) else h
            headers[k.lower()] = v
        return int(field(reply, "status_code")), headers, bytes(field(reply, "body"))


def moc_build(source_dir: Path, out: Path) -> bytes:
    work = out / source_dir.name
    shutil.copytree(source_dir / "src", work / "src")
    shutil.copytree(CORE, work / "core")
    subprocess.run([MOC, "--package", "core", "core", "-o", "m.wasm", "src/main.mo"], cwd=work, check=True,
                   capture_output=True, timeout=110)
    return (work / "m.wasm").read_bytes()


class Stand:
    def __init__(self, net, baton_wasm: bytes, tmp: Path):
        self.net = net
        self.v1 = moc_build(FIXTURES / "managed_canister", tmp)
        self.v2 = moc_build(FIXTURES / "managed_canister_v2", tmp)
        self.frontend = gzip.decompress((TEMPLATES / "hello-world-frontend.wasm.gz").read_bytes())
        self.store = net.canister()
        net.install(self.store, gzip.decompress((TEMPLATES / "certified-assets@0.3.0.wasm.gz").read_bytes()))
        self.maintenance = gzip.decompress((TEMPLATES / "casals-maintenance@1.0.1.wasm.gz").read_bytes())
        self.maint_hash = net.store(self.store, f"/{NS}/casals-maintenance.wasm", self.maintenance, "application/wasm")
        net.store(self.store, "/baton-tests/managed_v2.wasm", self.v2, "application/wasm")
        for path, (data, ct) in V2_FILES.items():
            net.store(self.store, f"/{BUNDLE_NS}/{path}", data, ct)
        self.baton = net.canister()
        init = encode([{"type": Types.Record({"top_commander": Types.Principal}), "value": {"top_commander": net.me.bytes}}])
        net.install(self.baton, baton_wasm, init, gzipped=True)
        check("the Baton takes its store", (net.text(self.baton, "set_config", json.dumps(
            {"bake_window_seconds": 0, "install_cycles_buffer": 1_000_000_000,
             "wasm_store_canister_id": self.store.to_str()})) or {}).get("ok"), True)
        # The top commander gets no approval bypass: as in the icp-cli version, it is registered as a weight-1
        # commander, so the 1-of default policy passes on its own approval.
        check("the top commander may approve", net.text(self.baton, "add_commander", json.dumps({
            "principal": net.me.to_str(),
            "capabilities": ["propose:managed_upgrade", "submit_approval:managed_upgrade"]})).get("ok"), True)
        self.count = 0

    def members(self):
        net = self.net
        be, fe = net.canister(), net.canister()
        net.install(be, self.v1)
        net.install(fe, self.frontend)
        for key, data, ct in (("/index.html", V1_INDEX, "text/html"), ("/old.txt", b"only in v1", "text/plain"),
                              ("/.well-known/ic-domains", b"stand.example.org", "text/plain")):
            net.store(fe, key, data, ct)
        for cid in (be, fe):
            net.add_controller(cid, self.baton)
            check(f"{cid.to_str()} is managed", net.text(self.baton, "add_managed_canister", cid.to_str()).get("ok"), True)
        return be, fe

    def payload(self, be, fe, http_checks=None):
        return {
            "release": {"label": "stand@2.0.0"},
            "members": [
                {"role": "backend", "canister_id": be.to_str(), "kind": "backend",
                 "expected_module_hash": self.net.module_hash(be),
                 "wasm": {"namespace": "baton-tests", "path": "managed_v2.wasm", "module_hash": sha(self.v2),
                          "memory_keep": True}},
                {"role": "frontend", "canister_id": fe.to_str(), "kind": "frontend",
                 "expected_module_hash": self.net.module_hash(fe),
                 "bundle": {"namespace": BUNDLE_NS,
                            "props": {"/index.html": {"headers": {"x-casals-release": "2.0.0"}, "max_age": 60}}},
                 "checks": {"http": http_checks if http_checks is not None else [
                     {"path": "/index.html", "contains": "stand v2"}]}},
            ],
            "maintenance": {"wasm": {"namespace": NS, "path": "casals-maintenance.wasm", "module_hash": self.maint_hash},
                            "message": "Upgrading the stand", "duration_seconds": 300},
        }

    def run(self, method, payload, action_type, watch=None, steps=1500):
        """Propose, approve as the top commander and run the action to its end; (record, maintenance page seen)."""
        self.count += 1
        action_id = f"{action_type}-{self.count}"
        res = self.net.text(self.baton, method, json.dumps({"action_id": action_id, "payload": payload}))
        check(f"{action_id} is proposed", (res.get("ok"), res.get("action_type")), (True, action_type))
        check(f"{action_id} is approved", self.net.text(self.baton, "submit_approval", action_id).get("ok"), True)
        seen = False
        for _ in range(steps):
            self.net.pic.advance_time(1_000_000_000)
            self.net.pic.tick()
            action = self.net.text(self.baton, "get_action", action_id, query=True)
            if watch is not None and not seen and action.get("status") in WINDOW:
                status, _headers, body = self.net.page(watch, "/index.html")
                if status == 503 and b"Powered by Casals" in body:
                    seen = True
                    check("ic-domains is served during the window", self.net.page(watch, "/.well-known/ic-domains")[::2],
                          (200, b"stand.example.org"))
            if action.get("status") in TERMINAL:
                return action, seen
        failures.append(f"{action_id} did not end")
        print(f"FAILED {action_id} did not end: {json.dumps(action)[:600]}")
        return action, seen


def lockstep(stand):
    net = stand.net
    be, fe = stand.members()
    action, seen = stand.run("propose_release", stand.payload(be, fe), "stand_release", watch=fe)
    check("the release completes", action.get("status"), "COMPLETE")
    if action.get("status") != "COMPLETE":
        print(json.dumps((action.get("phase_log") or [])[-6:], indent=1)[:2000])
        return None
    check("the backend runs v2", net.module_hash(be), sha(stand.v2))
    status, headers, body = net.page(fe, "/index.html")
    check("v2 is served", (status, b"stand v2" in body, headers.get("content-type")), (200, True, "text/html"))
    check("with its headers", (headers.get("x-casals-release"), "max-age=60" in (headers.get("cache-control") or "")),
          ("2.0.0", True))
    check("and certified", "ic-certificate" in headers, True)
    status, _headers, body = net.page(fe, "/old.txt")
    check("what only v1 had is gone", status != 200 and b"only in v1" not in body, True)
    status, headers, body = net.page(fe, "/assets/app.js")
    check("a new file is served", (status, body, headers.get("content-type")),
          (200, V2_FILES["assets/app.js"][0], "text/javascript"))
    check("ic-domains is kept", net.page(fe, "/.well-known/ic-domains")[2], b"stand.example.org")
    phases = [e.get("phase") for e in action.get("phase_log") or []]
    check("the window and the restore ran", ("MAINTENANCE" in phases, "RESTORE" in phases), (True, True))
    kept = net.text(stand.baton, "list_snapshots", "{}").get("snapshots") or {}
    for cid in (be, fe):
        rows = kept.get(cid.to_str()) or []
        check(f"{cid.to_str()} keeps the snapshot taken before", [(s["origin"]["action_id"], s["origin"]["label"])
                                                                  for s in rows],
              [(action.get("action_id"), "before stand@2.0.0")])
    check("the window is over", net.text(stand.baton, "maintenance_status", None, query=True).get("state"), "none")
    # The icp-cli version skips when the window passes between two polls; here time moves only when this script ticks.
    check("the maintenance page is served during the window", seen, True)
    return be, fe, {cid.to_str(): (kept.get(cid.to_str()) or [{}])[0].get("id") for cid in (be, fe)}


def revert(stand, released):
    net = stand.net
    be, fe, snaps = released
    payload = {"targets": [{"canister_id": cid.to_str(), "snapshot_id": snaps[cid.to_str()]} for cid in (be, fe)],
               "label": "reverting to stand@1", "snapshots_keep": 2}
    action, _ = stand.run("propose_snapshot_restore", payload, "snapshot_restore")
    check("the restore completes", action.get("status"), "COMPLETE")
    check("the backend runs v1 again", (net.module_hash(be), (action.get("restored") or {}).get(be.to_str())),
          (sha(stand.v1), sha(stand.v1)))
    check("v1 is served again", net.page(fe, "/index.html")[::2], (200, V1_INDEX))
    kept = net.text(stand.baton, "list_snapshots", json.dumps({"canister_id": be.to_str()})).get("snapshots") or {}
    check("both snapshots are kept", [s["origin"]["label"] for s in kept.get(be.to_str()) or []],
          ["before reverting to stand@1", "before stand@2.0.0"])


def failed_check(stand):
    net = stand.net
    be, fe = stand.members()
    before = net.module_hash(be)
    payload = stand.payload(be, fe, http_checks=[{"path": "/index.html", "contains": "NOT-IN-THE-PAGE"}])
    action, _ = stand.run("propose_release", payload, "stand_release")
    check("a failed frontend check rolls the stand back", action.get("status"), "ROLLED_BACK")
    check("the backend runs what it ran", net.module_hash(be), before)
    check("v1 is served", net.page(fe, "/index.html")[::2], (200, V1_INDEX))
    net.pic.set_sender(net.me)
    try:
        net.pic.update_call(fe, "create_batch", encode([{"type": Types.Record({}), "value": {}}]))
        takes = True
    except Exception as e:  # noqa: BLE001
        takes = str(e)[:200]
    check("the frontend takes new batches again", takes, True)


def drift(stand):
    net = stand.net
    be, fe = stand.members()
    payload = stand.payload(be, fe)
    payload["members"][0]["expected_module_hash"] = "00" * 32
    action, _ = stand.run("propose_release", payload, "stand_release")
    check("a release against another module is rejected at pre-flight", action.get("status"), "REJECTED_PREFLIGHT")
    check("and v1 is served", net.page(fe, "/index.html")[2], V1_INDEX)


def maintenance_page(stand):
    net, page = stand.net, stand.net.canister()
    net.install(page, stand.maintenance)
    status = encode([{"type": Types.Record({"message": Types.Text}), "value": {"message": "back at noon"}}])
    before = net.pic.get_cycles_balance(page)
    for who in (Principal.anonymous(), Principal.from_str(principal("holds-no-page"))):
        for method, arg in (("set_status", status), ("set_status", b"x" * 1_000_000), ("status", encode([]))):
            net.pic.set_sender(who)
            try:
                net.pic.update_call(page, method, arg)
                said = "taken"
            except Exception as e:  # noqa: BLE001 - the replica's reject text says who refused
                said = str(e)
            check(f"the page takes no {method} from {who}", "Canister rejected the message" in said, True)
    check("which cost it nothing", net.pic.get_cycles_balance(page), before)
    net.pic.set_sender(net.me)
    net.pic.update_call(page, "set_status", status)
    status, _headers, body = net.page(page, "/")
    check("its controller sets the message", (status, b"back at noon" in body), (503, True))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--baton", required=True, help="the Baton wasm to test")
    a = p.parse_args()
    for tool in (MOC, CORE, os.environ["POCKET_IC_BIN"]):
        if not os.path.exists(tool):
            sys.exit(f"needs {tool} (MOC, MOTOKO_CORE, POCKET_IC_BIN)")
    base = "/dev/shm" if os.path.isdir("/dev/shm") else None
    with tempfile.TemporaryDirectory(prefix="baton-release-", dir=base) as tmp:
        stand = Stand(Net(), Path(a.baton).read_bytes(), Path(tmp))
        released = lockstep(stand)
        if released:
            revert(stand, released)
        else:
            failures.append("the restore needs the release")
        failed_check(stand)
        drift(stand)
        maintenance_page(stand)
    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

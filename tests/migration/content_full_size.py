"""Ship a website of real size with this branch's conductor, on PocketIC: a stand build and a content_deploy each write
every file of it, and the target holds each file under the sha256 the store holds it with.

    python3 tests/migration/content_full_size.py --new <this branch's conductor wasm>

The site: 160 files, about 9.4 MB, generated: one file of 1.5 MB (more than 1 MiB), and its first 25 files, the first
round of a build, about 2 MB (a realm's frontend round was 25 files of 1.7 MB). The conductor hashes no file's bytes
(content.sync): a round that did ran out of instructions on the canister.

1. Install the conductor, a store (certified-assets@0.3.0) with the site under site/v1 and the frontend's wasm, and
   orchestra_up naming the store.
2. A section whose template has one frontend member shipping site/v1; stand_create builds it: every file arrives,
   with the store's sha256.
3. content_deploy of site/v1 onto a second frontend: every file arrives, with the store's sha256. Asked while the first
   round runs, content_status says "running"; so it does when the site is deployed again after a "done".
4. content_deploy onto a third frontend, and one file changed in the store after its first round: the round that
   reaches the file is refused ("it changed in the store since"), and that file is not written.

Plain test principals only. Exits 1 and names each failed check.
"""

import argparse
import base64
import gzip
import hashlib
import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

from pic import CONTROLLER, Conductor  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "seed" / "templates"
FRONTEND = "hello-world-frontend@1.0.0"
NS = "site/v1"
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
_STORE = Types.Record({"key": Types.Text, "content_type": Types.Text, "content_encoding": Types.Text, "content": BLOB,
                       "sha256": Types.Opt(BLOB)})
_LIST_ARG = Types.Record({"start": Types.Opt(Types.Nat), "length": Types.Opt(Types.Nat)})
_ENTRIES = Types.Vec(Types.Record({"key": Types.Text, "content_type": Types.Text, "encodings": Types.Vec(Types.Record({
    "content_encoding": Types.Text, "sha256": Types.Opt(BLOB), "length": Types.Nat, "modified": Types.Int}))}))
failures = []


def check(what, got, want):
    if got != want:
        failures.append(what)
        print(f"FAIL {what}\n  got:  {json.dumps(got, sort_keys=True, default=str)[:600]}\n  want: {json.dumps(want, sort_keys=True, default=str)[:600]}")


def ok(reply, what):
    if not (isinstance(reply, dict) and reply.get("ok") is True):
        raise SystemExit(f"{what}: {reply}")
    return reply


def site():
    """160 files, about 9.4 MB: the first of 1.5 MB, the next 24 of 20 KB (the first round, about 2 MB), the rest of
    55 KB, of bytes that do not compress."""
    rnd = random.Random(20261225)
    files = {"/assets/0000-big.js": (rnd.randbytes(1_500_000), "text/javascript")}
    for i in range(1, 25):
        files[f"/assets/{i:04}.js"] = (rnd.randbytes(20_000), "text/javascript")
    for i in range(25, 159):
        files[f"/assets/{i:04}.css"] = (rnd.randbytes(55_000), "text/css")
    files["/index.html"] = (b"<html><body>a site of real size</body></html>", "text/html")
    return files


class Net:
    def __init__(self, conductor_wasm):
        self.c = Conductor()
        self.pic, self.me = self.c.pic, Principal.from_str(CONTROLLER)
        check("install the conductor", self.c.install(conductor_wasm, "install"), "")
        self.c.wait()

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

    def install(self, canister, wasm, arg=None):
        holder, hashes = self.c.holder, []
        for i in range(0, len(wasm), CHUNK):
            reply = self.management(holder, "upload_chunk", _UPLOAD, {"canister_id": holder.bytes, "chunk": wasm[i:i + CHUNK]})
            hashes.append({"hash": decode(reply, _HASH)[0]["value"]["hash"]})
        self.management(canister, "install_chunked_code", _INSTALL, {
            "mode": {"install": None}, "target_canister": canister.bytes, "store_canister": [holder.bytes],
            "chunk_hashes_list": hashes, "wasm_module_hash": hashlib.sha256(wasm).digest(),
            "arg": encode([]) if arg is None else arg,
            "sender_canister_version": []})
        self.management(holder, "clear_chunk_store", Types.Record({"canister_id": Types.Principal}),
                        {"canister_id": holder.bytes})

    def store(self, canister, key, data, content_type):
        self.pic.set_sender(self.me)
        self.pic.update_call(canister, "store", encode([{"type": _STORE, "value": {
            "key": key, "content_type": content_type, "content_encoding": "identity", "content": data,
            "sha256": [hashlib.sha256(data).digest()]}}]))

    def files(self, canister_id):
        """{key: (sha256, length)} of an asset canister's identity encodings, read with its own `list`."""
        out, start = {}, 0
        while True:
            self.pic.set_sender(self.me)
            page = decode(bytes(self.pic.query_call(Principal.from_str(canister_id), "list", encode([{
                "type": _LIST_ARG, "value": {"start": [start], "length": []}}]))), _ENTRIES)[0]["value"]
            for e in page:
                for enc in e["encodings"]:
                    if enc["content_encoding"] == "identity" and enc["sha256"]:
                        out[e["key"]] = (bytes(enc["sha256"][0]).hex(), int(enc["length"]))
            start += len(page)
            if len(page) < 100:
                return out


def settle(net, done, steps=600):
    """Rounds until ``done()`` says so; the number of waits it took."""
    for n in range(steps):
        if done():
            return n
        net.c.wait()
    return steps


def holds_the_site(net, what, canister_id, files):
    on = net.files(canister_id)
    want = {k: (hashlib.sha256(v).hexdigest(), len(v)) for k, (v, _) in files.items()}
    check(f"{what}: every file, under its sha256", {k: on.get(k) for k in want}, want)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--new", required=True, help="this branch's conductor wasm")
    a = p.parse_args()
    files = site()
    print(f"site: {len(files)} files, {sum(len(v) for v, _ in files.values()):,} bytes; first round "
          f"{sum(len(files[k][0]) for k in sorted(files)[:25]):,} bytes")
    net = Net(a.new)
    store = net.canister()
    net.install(store, gzip.decompress((TEMPLATES / "certified-assets@0.3.0.wasm.gz").read_bytes()))
    frontend = gzip.decompress(gzip.decompress((TEMPLATES / "hello-world-frontend.wasm.gz").read_bytes()))
    net.store(store, f"/wasm/{FRONTEND}", frontend, "application/wasm")
    for key, (data, ct) in files.items():
        net.store(store, f"/{NS}{key}", data, ct)
    c = net.c
    ok(c.run("orchestra_up", {"name": "site", "env": "local", "network": "local", "store_id": store.to_str()}), "up")
    c.wait()
    ok(c.run("wasm_authorize", {"key": FRONTEND, "path": f"/wasm/{FRONTEND}", "sha256": hashlib.sha256(frontend).hexdigest(),
                                "kind": "frontend"}), "the frontend's wasm")

    ok(c.run("section_create", {"name": "Sites", "template": {"canisters": [
        {"name": "{stand}-web", "wasm": FRONTEND, "kind": "frontend", "content": NS}]}}), "a section of sites")
    ok(c.run("stand_create", {"section": "Sites", "name": "s1"}), "a stand of it")

    def built():
        row = next((s for s in c.run("orchestra_get", {}, query=True).get("stands", []) if s.get("name") == "s1"), {})
        return row.get("built_at") or row.get("build_error")

    print("stand build: waits", settle(net, built))
    row = next(s for s in c.run("orchestra_get", {}, query=True)["stands"] if s["name"] == "s1")
    check("the stand is built", (bool(row.get("built_at")), row.get("build_error")), (True, ""))
    web = next(x for x in c.run("orchestra_get", {}, query=True)["canisters"] if x["name"] == "s1-web")
    holds_the_site(net, "the stand build", web["canister_id"], files)

    ok(c.run("section_create", {"name": "Misc"}), "a section without a template")
    ok(c.run("stand_create", {"section": "Misc", "name": "misc"}), "a stand of it")
    for name in ("web2", "web3"):
        ok(c.run("canister_create", {"stand": "misc", "name": name, "wasm": FRONTEND}), f"frontend {name}")

    def deployed(name):
        def done():
            d = next((d for d in c.run("content_status", {}, query=True).get("deploys", []) if d["canister"] == name), {})
            return d.get("status") in ("done", "failed") and d
        return done

    def watched_deploy(what):
        """content_deploy onto web2, and what content_status said of it after each round of the subnet until it answered."""
        seen, tick = [], net.pic.tick

        def look():
            tick()
            seen.extend((d["status"], d["remaining"]) for d in c.run("content_status", {}, query=True)["deploys"]
                        if d["canister"] == "web2" and (d["status"], d["remaining"]) not in seen[-1:])
        net.pic.tick = look
        try:
            answer = ok(c.run("content_deploy", {"canister": "web2", "namespace": NS}), what)
        finally:
            net.pic.tick = tick
        check(f"{what}: running from its start", seen, [("running", None), (answer["status"], answer["remaining"])])
        return answer

    first = watched_deploy("content_deploy onto web2")
    print("content_deploy: first round leaves", first.get("remaining"), "files; waits", settle(net, deployed("web2")))
    check("the deploy ends done", deployed("web2")().get("status"), "done")
    web2 = next(x for x in c.run("orchestra_get", {}, query=True)["canisters"] if x["name"] == "web2")
    holds_the_site(net, "content_deploy", web2["canister_id"], files)
    net.store(store, f"/{NS}/index.html", b"<html><body>its second version</body></html>", "text/html")
    check("one file changed: done in the first round", watched_deploy("content_deploy onto web2 again")["status"], "done")
    net.store(store, f"/{NS}/index.html", *files["/index.html"])

    late = sorted(files)[100]
    ok(c.run("content_deploy", {"canister": "web3", "namespace": NS}), "content_deploy onto web3")
    net.store(store, f"/{NS}{late}", b"other bytes, after the listing", "text/css")
    settle(net, deployed("web3"))
    d = deployed("web3")() or {}
    check("a file changed in the store since the listing is refused",
          (d.get("status"), "it changed in the store since" in (d.get("error") or "")), ("failed", True))
    web3 = next(x for x in c.run("orchestra_get", {}, query=True)["canisters"] if x["name"] == "web3")
    check("and not written", late in net.files(web3["canister_id"]), False)

    print(f"{len(failures)} check(s) failed" if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

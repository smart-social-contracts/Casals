"""A Casals conductor on PocketIC, for the upgrade tests: install, upgrade in place and downgrade, as a controller.

The conductor's wasm is larger than one ingress message, so it is installed the way icp-cli does it: gzipped,
uploaded in chunks to the chunk store of a canister of its own, then installed from the chunks.
"""

import base64
import gzip
import hashlib
import json
import time
from pathlib import Path

import requests
from ic.candid import Types, decode, encode
from ic.principal import Principal
from pocket_ic import PocketIC
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

CHUNK = 1_000_000
CONTROLLER = Principal.self_authenticating(b"casals-migration-test-controller").to_str()
_HASH = Types.Record({"hash": Types.Vec(Types.Nat8)})
_UPLOAD = Types.Record({"canister_id": Types.Principal, "chunk": Types.Vec(Types.Nat8)})
_INSTALL = Types.Record({
    "mode": Types.Variant({"install": Types.Null, "reinstall": Types.Null, "upgrade": Types.Opt(Types.Record({
        "skip_pre_upgrade": Types.Opt(Types.Bool),
        "wasm_memory_persistence": Types.Opt(Types.Variant({"keep": Types.Null, "replace": Types.Null}))}))}),
    "target_canister": Types.Principal,
    "store_canister": Types.Opt(Types.Principal),
    "chunk_hashes_list": Types.Vec(_HASH),
    "wasm_module_hash": Types.Vec(Types.Nat8),
    "arg": Types.Vec(Types.Nat8),
    "sender_canister_version": Types.Opt(Types.Nat64),
})


def principal(seed):
    return Principal.self_authenticating(seed.encode()).to_str()


def new_pocket_ic():
    """A PocketIC instance whose requests wait while the server is busy with a round. A round that takes long, such as
    the install of a large wasm on a loaded machine, makes it answer 409 to anything else, which the client takes as
    an error. Only a 409 is tried again, for up to ten minutes: a server that is gone, or a request it refuses, fails
    at once."""
    pic = PocketIC()
    busy = Retry(total=None, connect=0, read=0, redirect=0, other=0, status=600, status_forcelist=(409,),
                 allowed_methods=None, backoff_factor=0.05, backoff_max=1, raise_on_status=True)
    pic.server.request_client.mount("http://", HTTPAdapter(max_retries=busy))
    return pic


class Conductor:
    def __init__(self):
        self.pic = new_pocket_ic()
        self.pic.set_sender(Principal.from_str(CONTROLLER))
        self.id = self._new()
        self.holder = self._new()

    def _new(self):
        cid = self.pic.create_canister(settings={"controllers": [[Principal.from_str(CONTROLLER).bytes]],
                                                 "compute_allocation": [], "memory_allocation": [],
                                                 "freezing_threshold": []})
        self.pic.add_cycles(cid, 10**15)
        return cid

    def _management(self, method, typ, value):
        self.pic.set_sender(Principal.from_str(CONTROLLER))
        effective = {"CanisterId": base64.b64encode(self.id.bytes).decode()}
        return self.pic.update_call_with_effective_principal(None, effective, method, encode([{"type": typ, "value": value}]))

    def install(self, wasm_path, mode, arg=None):
        """``mode``: "install" or "upgrade"; ``arg``: the Candid-encoded argument, none by default. Returns the error
        text of a refused install, else ''."""
        data = gzip.compress(Path(wasm_path).read_bytes(), mtime=0)
        hashes = []
        for i in range(0, len(data), CHUNK):
            reply = self._management("upload_chunk", _UPLOAD, {"canister_id": self.holder.bytes, "chunk": data[i:i + CHUNK]})
            hashes.append({"hash": decode(bytes(reply), _HASH)[0]["value"]["hash"]})
        for _ in range(10):  # the replica rate-limits installs right after one another; rounds let it through
            try:
                self._management("install_chunked_code", _INSTALL, {
                    "mode": {mode: None} if mode != "upgrade" else {"upgrade": []}, "target_canister": self.id.bytes,
                    "store_canister": [self.holder.bytes], "chunk_hashes_list": hashes,
                    "wasm_module_hash": hashlib.sha256(data).digest(), "arg": encode([]) if arg is None else arg,
                    "sender_canister_version": []})
                return ""
            except Exception as e:  # noqa: BLE001 - the replica's reject text is what the caller reports
                if "CanisterInstallCodeRateLimited" not in str(e):
                    return str(e)
                for _ in range(10):
                    self.pic.tick()
        return "rate limited"

    def text(self, method, arg="", sender=CONTROLLER, query=False):
        """A ``(text) -> (text)`` or ``() -> (text)`` method; JSON replies are decoded."""
        self.pic.set_sender(Principal.from_str(sender))
        payload = encode([{"type": Types.Text, "value": arg}] if arg is not None else [])
        call = self.pic.query_call if query else self.pic.update_call
        out = decode(bytes(call(self.id, method, payload)))[0]["value"]
        try:
            return json.loads(out)
        except ValueError:
            return out

    def run(self, method, args=None, sender=CONTROLLER, query=False):
        """A conductor op of this version: JSON in, JSON out."""
        return self.text(method, json.dumps(args or {}), sender, query)

    def refused(self, method, args, sender):
        """Whether the conductor turns the message away before it runs (inspect_message), at no cost to it."""
        balance = self.pic.get_cycles_balance(self.id)
        try:
            self.run(method, args, sender)
        except Exception as e:  # noqa: BLE001 - the replica's reject text says who refused
            return "Canister rejected the message" in str(e) and self.pic.get_cycles_balance(self.id) == balance
        return False

    def get(self, path):
        """(status, body) of GET ``path`` through PocketIC's HTTP gateway, which verifies what the conductor certifies."""
        self.pic.set_time(time.time_ns())  # a gateway takes no certificate older than five minutes
        self.pic.tick()
        made = self.pic.server.request_client.post(f"{self.pic.server.url}/http_gateway", json={
            "forward_to": {"PocketIcInstance": self.pic.instance_id}}).json()["Created"]
        got = requests.get(f"http://127.0.0.1:{made['port']}{path}", headers={"Host": f"{self.id.to_str()}.localhost"},
                           timeout=60)
        return got.status_code, got.text

    def wait(self, seconds=2, ticks=5):
        self.pic.advance_time(seconds * 10**9)
        for _ in range(ticks):
            self.pic.tick()

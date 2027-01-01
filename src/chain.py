import base64
import hashlib

from basilisk import Duration, Principal, ic
from basilisk.canisters.management import management_canister as mgmt

import ids

ANONYMOUS = "2vxsx-fae"
MGMT = "aaaaa-aa"
CMC = "rkp4c-7iaaa-aaaaa-aaaca-cai"
LEDGER = "ryjl3-tyaaa-aaaaa-aaaba-cai"
CYCLES_LEDGER = "um5iw-rqaaa-aaaaq-qaaba-cai"
ICP_FEE = 10_000
ESCAPES = {"n": b"\n", "r": b"\r", "t": b"\t", '"': b'"', "\\": b"\\", "'": b"'"}
GATHER_LIMIT = 600  # seconds; under rounds.WATCHDOG (900), which this module cannot import


def caller():
    return ic.caller().to_str()


def is_controller(principal):
    return principal != ANONYMOUS and ic.is_controller(Principal.from_str(principal))


def self_id():
    return ic.id().to_str()


def now():
    return ic.time() // 1_000_000_000


def balance():
    return int(ic.canister_balance128())


def log(text):
    """A line in the conductor's canister log, which its controllers and log viewer read."""
    ic.print(text)


def instructions():
    """Instructions this message has run since its last await."""
    return int(ic.performance_counter(0))


def commit():
    """An await with no effect: state changed before it survives a trap after it."""
    yield mgmt.raw_rand()


def random_bytes():
    """32 bytes from the management canister's `raw_rand`."""
    return bytes(ok((yield mgmt.raw_rand())))


def text_arg():
    """The argument of the message inspected, when it is one text as clients encode it, of up to 16 KB; else ""."""
    raw = bytes(ic.arg_data_raw())
    return raw[9 if raw[7] > 127 else 8:].decode() if raw.startswith(b"DIDL\0\1q") else ""


# What an HTTP gateway verifies of the answer to GET /version: its status, its content type and its body.
VERIFIED = ("default_certification(ValidationArgs{certification:Certification{no_request_certification:Empty{},"
            "response_certification:ResponseCertification{certified_response_headers:"
            'ResponseHeaderList{headers:["Content-Type"]}}}})')


def sha256(data):
    return hashlib.sha256(data).digest()


def certified(body):
    """(root hash, tree) that certify JSON ``body`` as the answer to GET /version (HTTP gateway protocol, response
    verification version 2): a hash tree with that one path, in CBOR, and what its canister sets as certified data."""
    head = sorted(sha256(name) + sha256(value) for name, value in (
        (b":ic-cert-status", b"\xc8\x01"), (b"content-type", b"application/json"),  # the status: 200, in LEB128
        (b"ic-certificateexpression", VERIFIED.encode())))
    root, tree = sha256(b"\x10ic-hashtree-leaf"), b"\x82\x03\x40"
    for label in (sha256(sha256(b"".join(head)) + sha256(body)), b"", sha256(VERIFIED.encode()), b"<$>", b"version",
                  b"http_expr"):
        root = sha256(b"\x13ic-hashtree-labeled" + label + root)
        tree = b"\x83\x02" + (b"\x58\x20" if len(label) == 32 else bytes([64 + len(label)])) + label + tree
    return root, tree


def proof(tree):
    """The headers of an answer that ``tree`` certifies."""
    parts = (("certificate", ic.data_certificate() or b""), ("tree", tree),
             ("expr_path", b"\x83\x69http_expr\x67version\x63<$>"))
    return [("IC-CertificateExpression", VERIFIED), ("IC-Certificate", ", ".join(
        f"{name}=:{base64.b64encode(data).decode()}:" for name, data in parts) + ", version=2")]


def set_timer(secs, cb):
    return ic.set_timer(Duration(secs), cb)


def gather(gens):
    """The results of the generators `gens`, run at the same time; once all have finished, the first error is raised."""
    # A generator awaits one call at a time, but a timer callback that is a generator runs as a task of its own
    # (rounds.tick relies on it too), so each one started from a timer keeps its calls in flight beside the others'.
    # A task cannot wake this one, so it polls with commit(); a task that traps never reports, so the wait ends after
    # GATHER_LIMIT. The timers keep their callbacks, and so `outcomes`, which holds every result: it is emptied
    # before this returns or raises.
    outcomes = {}

    def start(i, gen):
        def task():
            try:
                outcomes[i] = yield from gen
            except Exception as e:
                outcomes[i] = e
        set_timer(0, task)

    for i, gen in enumerate(gens):
        start(i, gen)
    started = now()
    while len(outcomes) < len(gens):
        if now() - started > GATHER_LIMIT:
            missing = len(gens) - len(outcomes)
            outcomes.clear()
            raise Exception(f"{missing} of {len(gens)} tasks never finished")
        yield from commit()
    results = [outcomes[i] for i in range(len(gens))]
    outcomes.clear()
    failed = [r for r in results if isinstance(r, Exception)]
    if failed:
        raise failed[0]
    return results


def ok(res):
    if getattr(res, "Err", None) is not None:
        raise Exception(f"call failed: {res.Err}")
    return getattr(res, "Ok", res)


canonical, subnet = ids.canonical, ids.subnet  # the checks every op makes on the ids a caller gives
is_canister_id = ids.is_canister_id


def pid(text):
    """A principal for a call; only its canonical text gets this far (ids.py)."""
    return Principal.from_str(canonical(text))


def lit(text):
    """A principal as Candid text."""
    return f'principal "{canonical(text)}"'


def target(cid):
    return {"canister_id": pid(cid)}


def blob(data):
    return '"' + "".join(f"\\{b:02x}" for b in data) + '"'


def principals(items):
    return "vec { " + "; ".join(lit(p) for p in items) + " }"


def encode(candid):
    return bytes(ic.candid_encode(candid))


def call(cid, method, candid="()", cycles=0):
    res = yield ic.call_raw(pid(cid), method, ic.candid_encode(candid), cycles)
    return ic.candid_decode(ok(res))


def call_text(cid, method, arg=None):
    # arg None: a method that takes no argument.
    candid = "()" if arg is None else '("' + arg.replace("\\", "\\\\").replace('"', '\\"') + '")'
    reply = yield from call(cid, method, candid)
    return unquote(reply)


def unquote(decoded):
    body, out, i = decoded[decoded.index('"') + 1:decoded.rindex('"')], bytearray(), 0
    while i < len(body):
        if body[i] != "\\":
            out += body[i].encode()
            i += 1
        elif body[i + 1] in ESCAPES:
            out += ESCAPES[body[i + 1]]
            i += 2
        elif body[i + 1] == "u":
            end = body.index("}", i)
            out += chr(int(body[i + 3:end], 16)).encode()
            i = end + 1
        else:
            out.append(int(body[i + 1:i + 3], 16))
            i += 3
    return out.decode()


def first_principal(text):
    start = text.find('principal "') + 11
    if start < 11:
        raise Exception(text[:300])
    return text[start:text.index('"', start)]


def create(controllers, cycles, placement=""):
    placement = subnet(placement)
    if not placement:
        settings = {"controllers": [pid(c) for c in controllers]}
        return ok((yield mgmt.create_canister({"settings": settings}).with_cycles(cycles)))["canister_id"].to_str()
    kind = placement[5:] if placement.startswith("type:") else ""
    # Candid text: the subnet comes from callers, so only a canonical principal or an ASCII alphanumeric type goes in.
    selection = (f'Filter = record {{ subnet_type = opt "{kind}" }}' if kind
                 else f"Subnet = record {{ subnet = {lit(placement)} }}")
    reply = yield from call(CMC, "create_canister", f"(record {{ subnet_selection = opt variant {{ {selection} }}; "
                            f"settings = opt record {{ controllers = opt {principals(controllers)} }} }})", cycles)
    return first_principal(reply)


def status(cid):
    s = ok((yield mgmt.canister_status(target(cid))))
    return {"status": next(iter(s["status"])), "cycles": int(s["cycles"]),
            "module_hash": bytes(s["module_hash"]).hex() if s["module_hash"] else "",
            "controllers": [c.to_str() for c in s["settings"]["controllers"]]}


def log_visibility(viewers):
    return f"variant {{ allowed_viewers = {principals(viewers)} }}" if viewers else "variant { controllers }"


def update_settings(cid, controllers=None, freezing=None, viewers=None, log_viewers=None):
    """``log_viewers``: who besides the controllers reads the canister's logs ([] for no one); None leaves it."""
    parts = [f"controllers = opt {principals(controllers)}" if controllers is not None else "",
             f"freezing_threshold = opt ({freezing} : nat)" if freezing is not None else "",
             f"status_visibility = opt variant {{ allowed_viewers = {principals(viewers)} }}" if viewers else "",
             f"log_visibility = opt {log_visibility(log_viewers)}" if log_viewers is not None else ""]
    settings = "; ".join(p for p in parts if p)
    yield from call(MGMT, "update_settings", f"(record {{ canister_id = {lit(cid)}; settings = record {{ {settings} }} }})")


def lifecycle(cid, method):
    yield from call(MGMT, method, f"(record {{ canister_id = {lit(cid)} }})")


def install(cid, wasm, wasm_hash, arg, mode):
    yield from lifecycle(cid, "clear_chunk_store")
    hashes = []
    for i in range(0, len(wasm), 1 << 20):
        up = ok((yield mgmt.upload_chunk({"canister_id": pid(cid), "chunk": wasm[i:i + (1 << 20)]})))
        hashes.append(f"record {{ hash = blob {blob(bytes(up['hash']))} }}")
    mode = ("variant { upgrade = opt record { wasm_memory_persistence = opt variant { keep } } }"
            if mode == "keep" else f"variant {{ {mode} }}")
    yield from call(MGMT, "install_chunked_code", f"(record {{ mode = {mode}; target_canister = {lit(cid)}; "
                    f'store_canister = opt {lit(cid)}; chunk_hashes_list = vec {{ {"; ".join(hashes)} }}; '
                    f"wasm_module_hash = blob {blob(bytes.fromhex(wasm_hash))}; "
                    f"arg = blob {blob(ic.candid_encode(arg))} }})")
    yield from lifecycle(cid, "clear_chunk_store")


def install_code(cid, wasm):
    ok((yield mgmt.install_code({"mode": {"reinstall": None}, "canister_id": pid(cid),
                                 "wasm_module": wasm, "arg": b""})))


def snapshots(cid):
    """Newest first: [{id, taken_at, size}]."""
    rows = ok((yield mgmt.list_canister_snapshots(target(cid)))) or []
    out = [{"id": bytes(r["id"]).hex(), "taken_at": int(r["taken_at_timestamp"]), "size": int(r["total_size"])}
           for r in rows]
    return sorted(out, key=lambda s: s["taken_at"], reverse=True)


def snapshot(cid, action, snap=""):
    if action == "take":
        return bytes(ok((yield mgmt.take_canister_snapshot(target(cid))))["id"]).hex()
    method = mgmt.load_canister_snapshot if action == "load" else mgmt.delete_canister_snapshot
    ok((yield method({**target(cid), "snapshot_id": bytes.fromhex(snap)})))


def deposit(cid, cycles):
    yield from call(MGMT, "deposit_cycles", f"(record {{ canister_id = {lit(cid)} }})", cycles)


def deposit_account(owner, cycles):
    yield from call(CYCLES_LEDGER, "deposit",
                    f"(record {{ to = record {{ owner = {lit(owner)}; subaccount = null }}; memo = null }})", cycles)


def label(name):
    """How an untyped reply names the field `name`: by its candid hash, e.g. `5_035_232`."""
    h = 0
    for ch in name.encode():
        h = (h * 223 + ch) % 2**32
    return f"{h:_}"


def number(reply, marker):
    marker = marker if marker in reply or not marker.isidentifier() else label(marker)
    if marker not in reply:
        raise Exception(reply[:300])
    return int("".join(ch for ch in reply.split(marker, 1)[1].split(":")[0] if ch.isdigit()))


def all_principals(text):
    return [part.split('"', 1)[0] for part in text.split('principal "')[1:]]


def account(owner, sub=bytes(32)):
    return bytes.fromhex(Principal.from_str(owner).to_account_id(sub).to_str()[2:])


def convert_icp():
    me = Principal.from_str(self_id()).bytes
    reply = yield from call(LEDGER, "account_balance", f"(record {{ account = blob {blob(account(self_id()))} }})")
    e8s = number(reply, "e8s") - ICP_FEE
    if e8s <= ICP_FEE:
        return 0
    to = account(CMC, bytes([len(me)]) + me + bytes(31 - len(me)))
    reply = yield from call(LEDGER, "transfer", f"(record {{ memo = 1347768404 : nat64; amount = record {{ e8s = {e8s} "
                            f": nat64 }}; fee = record {{ e8s = {ICP_FEE} : nat64 }}; from_subaccount = null; "
                            f"to = blob {blob(to)}; created_at_time = null }})")
    reply = yield from call(CMC, "notify_top_up", f'(record {{ block_index = {number(reply, "Ok")} : nat64; '
                            f'canister_id = principal "{self_id()}" }})')
    return number(reply, "Ok")


def subnets():
    found = all_principals((yield from call(CMC, "get_default_subnets")))
    for entry in (yield from call(CMC, "get_principals_authorized_to_create_canisters_to_subnets")).split("record {")[1:]:
        named = all_principals(entry)
        found += named[1:] if named and named[0] == self_id() else []
    return sorted(set(found))

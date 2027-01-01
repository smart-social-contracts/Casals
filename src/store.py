import json

from basilisk import Opt, Principal, Record, Service, Variant, Vec, blob, nat, service_query, service_update, text, void

import chain

CHUNK = 1_900_000


class Permission(Variant, total=False):
    Commit: void


class GrantArg(Record):
    to_principal: Principal
    permission: Permission


class RevokeArg(Record):
    of_principal: Principal
    permission: Permission


class ListPermitted(Record):
    permission: Permission


class ListArgs(Record):
    start: Opt[nat]
    length: Opt[nat]


class Encoding(Record):
    content_encoding: text
    sha256: Opt[blob]
    length: nat
    modified: int


class Entry(Record):
    key: text
    content_type: text
    encodings: Vec[Encoding]


class GetArg(Record):
    key: text
    accept_encodings: Vec[text]


class Asset(Record):
    content: blob
    content_type: text
    content_encoding: text
    sha256: Opt[blob]
    total_length: nat


class ChunkArg(Record):
    key: text
    content_encoding: text
    index: nat
    sha256: Opt[blob]


class Chunk(Record):
    content: blob


class KeyArg(Record):
    key: text


class ChunkIn(Record):
    batch_id: nat
    content: blob


class ChunkOut(Record):
    chunk_id: nat


class Assets(Service):
    @service_update
    def grant_permission(self, arg: GrantArg) -> void: ...

    @service_update
    def revoke_permission(self, arg: RevokeArg) -> void: ...

    @service_update
    def list_permitted(self, arg: ListPermitted) -> Vec[Principal]: ...

    @service_update
    def create_chunk(self, arg: ChunkIn) -> ChunkOut: ...

    @service_update
    def delete_asset(self, arg: KeyArg) -> void: ...

    @service_query
    def list(self, arg: ListArgs) -> Vec[Entry]: ...

    @service_query
    def get(self, arg: GetArg) -> Asset: ...

    @service_query
    def get_chunk(self, arg: ChunkArg) -> Chunk: ...


class Changed(ValueError):
    """The store holds ``key`` with another sha256 than the one asked for (``found``, "" for none)."""

    def __init__(self, key, found):
        super().__init__(f"store file {key} is {found[:12] or 'without a sha256'}")
        self.key, self.found = key, found


def read(store_id, key, sha256=None):
    """``key``'s bytes as the store holds them. With ``sha256`` (hex), only the file of that hash: the store gives its own
    sha256 of the file with the first chunk, and refuses each later chunk asked for under another (get_chunk), so a
    file that changed in between is never put together. Nothing is hashed here: hashlib costs some 85,000 instructions a
    byte on the canister, and the asset canister that takes the bytes checks them against the sha256 it is given."""
    svc = Assets(Principal.from_str(store_id))
    got = chain.ok((yield svc.get({"key": key, "accept_encodings": ["identity"]})))
    if sha256 is not None and (bytes(got["sha256"]).hex() if got["sha256"] else "") != sha256:
        raise Changed(key, bytes(got["sha256"]).hex() if got["sha256"] else "")
    pieces, size = [bytes(got["content"])], len(got["content"])
    while size < got["total_length"]:
        arg = {"key": key, "content_encoding": "identity", "index": len(pieces), "sha256": got["sha256"]}
        pieces.append(bytes(chain.ok((yield svc.get_chunk(arg)))["content"]))
        if not pieces[-1]:
            raise ValueError(f"{key}: the store sent an empty chunk {len(pieces) - 1} of {got['total_length']} bytes")
        size += len(pieces[-1])
    return b"".join(pieces)


MAX_LISTED = 20_000  # keys a listing of a canister the conductor does not run follows: one that never ends is not followed


def files(canister_id, prefix=""):
    """Every key of an asset canister, then those under ``prefix``. The orchestra's own store, which keeps the bundles
    of every version shipped, is listed to its end; any other canister to MAX_LISTED keys."""
    from model import orchestra  # here: model's modules import this one

    most = None if canister_id == orchestra().store_id else MAX_LISTED
    entries, page = [], None
    while page is None or len(page) == 100:  # the asset canister lists 100 keys a page
        page = chain.ok((yield Assets(Principal.from_str(canister_id)).list({"start": len(entries), "length": None})))
        entries += page
        if most is not None and len(entries) > most:
            raise ValueError(f"{canister_id} lists more than {most} files")
    return {e["key"]: {"sha256": bytes(enc["sha256"]).hex(), "type": e["content_type"]}
            for e in entries if e["key"].startswith(prefix)
            for enc in e["encodings"] if enc["content_encoding"] == "identity" and enc["sha256"]}


def file(canister_id, key):
    """`files()` for one key: a single `get` instead of paging through every key in the store.

    The store keeps the sha256 it computed when it committed the file. `get` also returns the first chunk, which is
    the price of asking for one file by name. A key the store does not hold gives an empty dict, as `files()` would.
    """
    try:
        got = chain.ok((yield Assets(Principal.from_str(canister_id)).get({"key": key, "accept_encodings": ["identity"]})))
    except Exception:
        return {}
    sha = got["sha256"]
    if got["content_encoding"] != "identity" or not sha:
        return {}
    return {key: {"sha256": bytes(sha).hex(), "type": got["content_type"], "size": int(got["total_length"])}}


def lit(s):
    return json.dumps(s, ensure_ascii=False)


def some(value, show=lit):
    return "null" if value is None else f"opt {show(value)}"


def new_asset(f):
    from content import checked_props  # here: content imports this module

    p = checked_props(f["props"], f["key"])
    headers = "vec { " + "; ".join(f"record {{ {lit(k)}; {lit(v)} }}" for k, v in sorted((p.get("headers") or {}).items())) + " }"
    return (f'(record {{ key = {lit(f["key"])}; content_type = {lit(f["type"])}; '
            f'max_age = {some(p.get("max_age"), lambda n: f"({n} : nat64)")}; headers = {some(p.get("headers") or None, lambda _: headers)}; '
            f'enable_aliasing = {some(p.get("enable_aliasing"))}; allow_raw_access = {some(p.get("allow_raw_access"))} }})')


def asset_content(f, chunk_ids):
    ids = "; ".join(f"({i} : nat)" for i in chunk_ids)
    return (f'(record {{ key = {lit(f["key"])}; content_encoding = "identity"; chunk_ids = vec {{ {ids} }}; '
            f'sha256 = opt blob {chain.octets(bytes.fromhex(f["sha256"]))} }})')


def put(canister_id, batch, f):
    """One file: its chunks, then its asset with its properties (only create_asset sets them all)."""
    svc = Assets(Principal.from_str(canister_id))
    ids = []
    for i in range(0, max(len(f["data"]), 1), CHUNK):
        ids.append(chain.ok((yield svc.create_chunk({"batch_id": batch, "content": f["data"][i:i + CHUNK]})))["chunk_id"])
    if f["replace"]:
        chain.ok((yield svc.delete_asset({"key": f["key"]})))
    # Candid text: Basilisk's typed encoding lost the optional header list.
    yield from chain.call(canister_id, "create_asset", new_asset(f))
    yield from chain.call(canister_id, "set_asset_content", asset_content(f, ids))


def apply(canister_id, puts, deletes):
    """Every file in `puts` uploaded at the same time, then `deletes` removed."""
    svc = Assets(Principal.from_str(canister_id))
    batch = chain.number((yield from chain.call(canister_id, "create_batch", "(record {})")), "=") if puts else 0
    yield from chain.gather([put(canister_id, batch, f) for f in puts])
    for key in deletes:
        chain.ok((yield svc.delete_asset({"key": key})))


def permitted(store_id):
    """Who holds Commit on the store."""
    got = chain.ok((yield Assets(Principal.from_str(store_id)).list_permitted({"permission": {"Commit": None}})))
    return [p.to_str() for p in got]


def permit(store_id, principal, allow):
    svc = Assets(Principal.from_str(store_id))
    if allow:
        chain.ok((yield svc.grant_permission({"to_principal": Principal.from_str(principal), "permission": {"Commit": None}})))
    else:
        chain.ok((yield svc.revoke_permission({"of_principal": Principal.from_str(principal), "permission": {"Commit": None}})))

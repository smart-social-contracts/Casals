"""The committee on a local PocketIC, with made-up principals: what it takes and refuses, and the upgrade from the
released build (v0.8.1-rc4) with open and finished proposals in its state.

Both wasms are built with moc from source (this folder's ``src/`` and the tag's) in a temporary folder, under
/dev/shm when there is one. Two stand-in canisters answer for a Baton and the conductor. Skipped when moc, the
Motoko core package or a PocketIC server is missing; MOC, MOTOKO_CORE and POCKET_IC_BIN point at them.

    cd packages/orchestration/multisig && python3 -m pytest -o addopts="" tests/test_pocketic.py

COMMITTEE_UNDER_TEST=released runs the same tests against the released build, to see which it fails.
"""

from __future__ import annotations

import base64
import os
import pathlib
import shutil
import subprocess
import tarfile
import io
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO = ROOT.parents[2]
RELEASED = "v0.8.1-rc4"
MOC = os.environ.get("MOC", os.path.expanduser("~/.cache/mops/moc/1.9.0/moc"))
CORE = os.environ.get("MOTOKO_CORE", os.path.expanduser("~/.cache/mops/packages/core@2.5.0/src"))
POCKET_IC_BIN = os.environ.get("POCKET_IC_BIN", os.path.expanduser("~/.cache/dfinity/versions/0.31.0/pocket-ic"))

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(MOC) and os.path.isdir(CORE) and os.path.isfile(POCKET_IC_BIN)),
    reason="needs moc, the Motoko core package and a PocketIC server",
)

ic = pytest.importorskip("ic")
pytest.importorskip("pocket_ic")
from ic.candid import Types, decode, encode  # noqa: E402
from ic.principal import Principal  # noqa: E402

P, BLOB, TEXT, NAT = Types.Principal, Types.Vec(Types.Nat8), Types.Text, Types.Nat


def _blob_fast_path():
    """A blob in one piece: ic-py writes and reads ``vec nat8`` a byte at a time (its reader copies the rest of
    the reply at each byte), too slow for modules of hundreds of KB. Same wire format."""
    import leb128
    from ic.candid import leb128uDecode

    BLOB.covariant = lambda x: isinstance(x, (bytes, bytearray, list))
    BLOB.encodeValue = lambda val: leb128.u.encode(len(val)) + bytes(val)

    def decode_value(b, t):
        BLOB.checkType(t)
        return bytes(b.read(leb128uDecode(b)))

    BLOB.decodeValue = decode_value


_blob_fast_path()

# A stand-in for a Baton and the conductor: it keeps the last text it was sent.
STANDIN = """
persistent actor {
  var last : Text = "";
  public func add_commander(t : Text) : async Text { last := t; "{\\"ok\\":true}" };
  public func stand_destroy(t : Text) : async Text { last := t; "{\\"ok\\":true}" };
  public func destroy_stand(t : Text) : async Text { last := "destroy_stand " # t; "{\\"ok\\":true}" };
  public func number(_t : Text) : async Nat { 7 };
  public query func got() : async Text { last };
};
"""
# One whose add_commander replies with a number where the committee expects text: decoding the reply traps.
WRONG = """
persistent actor {
  public func add_commander(_t : Text) : async Nat { 7 };
};
"""

# A signer that is a canister: a call between canisters of one subnet may carry more than an ingress message.
BIG_SIGNER = """
import Array "mo:core/Array";
import Blob "mo:core/Blob";
import Principal "mo:core/Principal";
persistent actor {
  public func propose_big(committee : Principal, size : Nat) : async Nat {
    let c = actor (Principal.toText(committee)) : actor {
      propose : shared ({ #UpgradeBaton : { baton_id : Principal; wasm_module : Blob; arg : Blob } }, ?Nat) -> async Nat;
    };
    let wasm_module = Blob.fromArray(Array.tabulate<Nat8>(size, func(_) { 0 }));
    await c.propose(#UpgradeBaton({ baton_id = committee; wasm_module; arg = "" }), null);
  };
};
"""

ACTION_CASES = {
    "UpgradeBaton": Types.Record({"baton_id": P, "wasm_module": BLOB, "arg": BLOB}),
    "UpdateBatonSettings": Types.Record({"baton_id": P, "add_controllers": Types.Vec(P),
                                         "remove_controllers": Types.Vec(P)}),
    "SetCanisterControllers": Types.Record({"canister_id": P, "controllers": Types.Vec(P)}),
    "AddCommander": Types.Record({"baton_id": P, "commander": P, "capabilities": Types.Vec(TEXT)}),
    "RemoveCommander": Types.Record({"baton_id": P, "commander": P}),
    "SetPolicy": Types.Record({"baton_id": P, "policy_json": TEXT}),
    "ManageSigners": Types.Record({"add": Types.Vec(P), "remove": Types.Vec(P), "new_threshold": Types.Opt(NAT)}),
    "DestroyStand": Types.Record({"casals_backend": P, "stand": TEXT}),
    "DestroyCanister": Types.Record({"casals_backend": P, "canister_id": P}),
    "DestroyCanisters": Types.Record({"canister_ids": Types.Vec(P), "casals_backend": P}),
    "ApplySheet": Types.Record({"casals_backend": P, "plan_hash": TEXT, "confirm_destructive": Types.Bool,
                                "max_items": NAT}),
    "CallCanister": Types.Record({"canister": P, "method": TEXT, "arg_json": TEXT}),
    "UpgradeCanister": Types.Record({"canister_id": P, "store": P, "key": TEXT, "sha256": BLOB, "arg": BLOB,
                                     "wasm_memory_keep": Types.Bool}),
}
STATUS = Types.Variant({k: Types.Null for k in ("pending", "executing", "executed", "rejected", "failed", "expired")})
PROPOSAL = Types.Record({
    "id": NAT, "action": Types.Variant(ACTION_CASES), "proposed_by": P, "approvals": Types.Vec(P),
    "status": STATUS, "created_at": Types.Int, "expires_at": Types.Int, "result": Types.Opt(TEXT),
})
RESULT = Types.Variant({"ok": Types.Null, "err": TEXT})
EVENT = Types.Record({"at": Types.Int, "kind": TEXT, "detail": TEXT})


def texts(principals) -> list[str]:
    return [p if isinstance(p, str) else p.to_str() for p in principals]


def person(name: str) -> str:
    return Principal.self_authenticating(f"made-up {name}".encode()).to_str()


CONTROLLER, A, B, C, STRANGER = (person(n) for n in ("controller", "a", "b", "c", "stranger"))
ANONYMOUS = "2vxsx-fae"


def _moc(*args) -> None:
    subprocess.run([MOC, "--package", "core", CORE, *map(str, args)], check=True, capture_output=True, timeout=110)


def _build_committee(src: pathlib.Path, out: pathlib.Path) -> tuple[bytes, pathlib.Path]:
    work = out / "src"
    shutil.copytree(src, work)
    _moc("-o", out / "sweeper.wasm", work / "sweeper.mo")
    blob = '"' + "".join(f"\\{b:02x}" for b in (out / "sweeper.wasm").read_bytes()) + '"'
    (work / "SweepWasm.mo").write_text(f"module {{\n  public let wasm : Blob = {blob};\n}};\n")
    _moc("--stable-types", "-o", out / "committee.wasm", work / "main.mo")
    return (out / "committee.wasm").read_bytes(), out / "committee.most"


def _build_actor(source: str, out: pathlib.Path, name: str) -> bytes:
    (out / f"{name}.mo").write_text(source)
    _moc("-o", out / f"{name}.wasm", out / f"{name}.mo")
    return (out / f"{name}.wasm").read_bytes()


@pytest.fixture(scope="module")
def wasms():
    base = "/dev/shm" if os.path.isdir("/dev/shm") else None
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="committee-test-", dir=base))
    try:
        released_src = tmp / "released"
        archive = subprocess.run(["git", "-C", str(REPO), "archive", RELEASED, "packages/orchestration/multisig/src"],
                                 check=True, capture_output=True, timeout=60).stdout
        tarfile.open(fileobj=io.BytesIO(archive)).extractall(released_src)
        (tmp / "new").mkdir()
        (tmp / "old").mkdir()
        new, new_most = _build_committee(ROOT / "src", tmp / "new")
        old, old_most = _build_committee(released_src / "packages/orchestration/multisig/src", tmp / "old")
        compatible = subprocess.run([MOC, "--stable-compatible", str(old_most), str(new_most)],
                                    capture_output=True, text=True, timeout=60)
        if os.environ.get("COMMITTEE_UNDER_TEST") == "released":  # to see which of these the released build fails
            new = old
        yield {"new": new, "released": old, "compatible": compatible,
               "standin": _build_actor(STANDIN, tmp, "standin"), "wrong": _build_actor(WRONG, tmp, "wrong"),
               "big_signer": _build_actor(BIG_SIGNER, tmp, "big_signer")}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def pic():
    os.environ["POCKET_IC_BIN"] = POCKET_IC_BIN
    from pocket_ic import PocketIC

    instance = PocketIC()
    yield instance
    del instance


def _install(pic, wasm: bytes) -> str:
    pic.set_sender(Principal.from_str(CONTROLLER))
    cid = pic.create_canister(settings={"controllers": [[CONTROLLER]], "compute_allocation": [],
                                        "memory_allocation": [], "freezing_threshold": []})
    pic.add_cycles(cid, 10**14)
    pic.install_code(cid, wasm, [])
    return cid.to_str()


def _upgrade(pic, cid: str, wasm: bytes) -> None:
    keep = b"enhanced-orthogonal-persistence" in wasm
    options = Types.Opt(Types.Record({"skip_pre_upgrade": Types.Opt(Types.Bool),
                                      "wasm_memory_persistence": Types.Opt(Types.Variant({"keep": Types.Null,
                                                                                          "replace": Types.Null}))}))
    arg = Types.Record({"wasm_module": BLOB, "canister_id": P, "arg": BLOB,
                        "mode": Types.Variant({"install": Types.Null, "reinstall": Types.Null, "upgrade": options})})
    value = {"wasm_module": wasm, "canister_id": cid, "arg": encode([]),
             "mode": {"upgrade": [{"skip_pre_upgrade": [], "wasm_memory_persistence": [{"keep": None}] if keep else []}]}}
    pic.set_sender(Principal.from_str(CONTROLLER))
    target = Principal.from_str(cid)
    pic.update_call_with_effective_principal(None, {"CanisterId": base64.b64encode(target.bytes).decode()},
                                             "install_code", encode([{"type": arg, "value": value}]))


def _call(pic, cid: str, method: str, args: list, ret: list, sender: str, query: bool = False):
    pic.set_sender(Principal.from_str(sender))
    raw = (pic.query_call if query else pic.update_call)(Principal.from_str(cid), method, encode(args))
    return [v["value"] for v in decode(raw, ret)]


def action(kind: str, value: dict) -> dict:
    return {"type": Types.Variant({kind: ACTION_CASES[kind]}), "value": {kind: value}}


class Committee:
    def __init__(self, pic, cid):
        self.pic, self.cid = pic, cid

    def configure(self, signers, threshold, sender=CONTROLLER):
        return _call(self.pic, self.cid, "configure", [{"type": Types.Vec(P), "value": signers},
                                                        {"type": NAT, "value": threshold},
                                                        {"type": NAT, "value": 604800}], [RESULT], sender)[0]

    def propose(self, kind, value, sender=A):
        return _call(self.pic, self.cid, "propose", [action(kind, value), {"type": Types.Opt(NAT), "value": []}],
                     [NAT], sender)[0]

    def approve(self, pid, sender):
        return _call(self.pic, self.cid, "approve", [{"type": NAT, "value": pid}], [RESULT], sender)[0]

    def reject(self, pid, sender):
        return _call(self.pic, self.cid, "reject", [{"type": NAT, "value": pid}], [RESULT], sender)[0]

    def proposal(self, pid):
        return _call(self.pic, self.cid, "get_proposal", [{"type": NAT, "value": pid}], [Types.Opt(PROPOSAL)], A,
                     query=True)[0][0]

    def status(self, pid):
        return next(iter(self.proposal(pid)["status"]))

    def listing(self):
        return _call(self.pic, self.cid, "list_proposals", [], [Types.Vec(PROPOSAL)], A, query=True)[0]

    def page(self, before, count):
        ret = Types.Record({"proposals": Types.Vec(PROPOSAL), "next": Types.Opt(NAT)})
        return _call(self.pic, self.cid, "list_proposals_page", [{"type": Types.Opt(NAT), "value": before},
                                                                  {"type": NAT, "value": count}], [ret], A,
                     query=True)[0]

    def events(self):
        return _call(self.pic, self.cid, "list_events", [], [Types.Vec(EVENT)], A, query=True)[0]


def _committee(pic, wasm, signers=(A, B, C), threshold=2) -> Committee:
    committee = Committee(pic, _install(pic, wasm))
    assert "ok" in committee.configure(list(signers), threshold)
    return committee


def _standin(pic, wasm) -> str:
    return _install(pic, wasm)


def _got(pic, cid) -> str:
    return _call(pic, cid, "got", [], [TEXT], A, query=True)[0]


def _refused(fn) -> str:
    with pytest.raises(Exception) as err:
        fn()
    return str(err.value)


def test_the_released_state_is_compatible(wasms):
    assert wasms["compatible"].returncode == 0, wasms["compatible"].stderr


def test_a_stranger_is_refused_before_the_committee_runs_the_call(pic, wasms):
    committee = _committee(pic, wasms["new"])
    small = {"canister_id": committee.cid, "controllers": [A]}
    for fn in (lambda: committee.propose("SetCanisterControllers", small, sender=STRANGER),
               lambda: committee.approve(0, STRANGER), lambda: committee.reject(0, STRANGER),
               lambda: committee.configure([STRANGER], 1, sender=STRANGER),
               lambda: _call(pic, committee.cid, "set_public_read", [{"type": TEXT, "value": "true"}], [TEXT],
                             STRANGER),
               lambda: _call(pic, committee.cid, "list_proposals", [], [Types.Vec(PROPOSAL)], STRANGER)):
        message = _refused(fn)
        assert "assert" not in message.lower() and "reject" in message.lower(), message
    assert committee.propose("SetCanisterControllers", small, sender=A) == 0  # a signer's call is taken


def test_controllers_that_would_leave_a_canister_to_no_one_or_to_anyone_are_refused(pic, wasms):
    committee = _committee(pic, wasms["new"])
    for controllers in ([], [A, ANONYMOUS]):
        message = _refused(lambda: committee.propose("SetCanisterControllers",
                                                     {"canister_id": committee.cid, "controllers": controllers}))
        assert "controller" in message, message
    message = _refused(lambda: committee.propose("UpdateBatonSettings", {"baton_id": committee.cid,
                                                                         "add_controllers": [ANONYMOUS],
                                                                         "remove_controllers": []}))
    assert "anonymous" in message, message
    assert committee.listing() == []


def test_a_capability_the_baton_could_not_name_is_refused_and_the_one_sent_is_the_one_approved(pic, wasms):
    committee = _committee(pic, wasms["new"], threshold=1)
    baton = _standin(pic, wasms["standin"])
    sneaky = 'submit_approval:managed_upgrade"],"weight":1000,"principal":"' + STRANGER + '","x":["'
    message = _refused(lambda: committee.propose("AddCommander", {"baton_id": baton, "commander": B,
                                                                  "capabilities": [sneaky]}))
    assert "not a Baton capability" in message, message
    pid = committee.propose("AddCommander", {"baton_id": baton, "commander": B,
                                             "capabilities": ["propose:managed_upgrade"]})
    assert committee.status(pid) == "executed"
    assert _got(pic, baton) == '{"principal":"' + B + '","capabilities":["propose:managed_upgrade"]}'


def test_destroy_stand_calls_stand_destroy_with_the_name_as_one_json_string(pic, wasms):
    committee = _committee(pic, wasms["new"], threshold=1)
    conductor = _standin(pic, wasms["standin"])
    pid = committee.propose("DestroyStand", {"casals_backend": conductor, "stand": 'demo","stand":"other'})
    assert committee.status(pid) == "executed", committee.proposal(pid)
    assert _got(pic, conductor) == '{"stand":"demo\\",\\"stand\\":\\"other"}'


def test_apply_sheet_is_no_longer_taken(pic, wasms):
    committee = _committee(pic, wasms["new"], threshold=1)
    message = _refused(lambda: committee.propose("ApplySheet", {"casals_backend": committee.cid, "plan_hash": "h",
                                                                "confirm_destructive": False, "max_items": 1}))
    assert "no longer supported" in message, message


def test_a_call_that_ran_is_executed_whatever_its_reply(pic, wasms):
    committee = _committee(pic, wasms["new"], threshold=1)
    target = _standin(pic, wasms["standin"])
    pid = committee.propose("CallCanister", {"canister": target, "method": "number", "arg_json": "{}"})
    proposal = committee.proposal(pid)
    assert next(iter(proposal["status"])) == "executed", proposal
    assert "not text" in proposal["result"][0]


def test_an_action_that_traps_while_it_runs_ends_failed(pic, wasms):
    committee = _committee(pic, wasms["new"], threshold=1)
    wrong = _standin(pic, wasms["wrong"])
    try:
        pid = committee.propose("AddCommander", {"baton_id": wrong, "commander": B,
                                                 "capabilities": ["propose:managed_upgrade"]})
    except Exception:
        pid = 0
    proposal = committee.proposal(pid)
    assert next(iter(proposal["status"])) == "failed", proposal
    assert "stopped part-way" in proposal["result"][0]


def test_a_signer_removed_and_added_again_approves_anew(pic, wasms):
    committee = _committee(pic, wasms["new"])
    target = _standin(pic, wasms["standin"])
    x = committee.propose("CallCanister", {"canister": target, "method": "got", "arg_json": ""}, sender=A)
    out = committee.propose("ManageSigners", {"add": [], "remove": [A], "new_threshold": []}, sender=B)
    committee.approve(out, C)
    back = committee.propose("ManageSigners", {"add": [A], "remove": [], "new_threshold": []}, sender=B)
    committee.approve(back, C)
    assert committee.status(back) == "executed"
    assert texts(committee.proposal(x)["approvals"]) == []
    committee.approve(x, B)  # with A's approval from before, this would be the second
    assert committee.status(x) == "pending"


def test_after_the_upgrade_a_signer_removed_before_it_and_added_again_approves_anew(pic, wasms):
    committee = _committee(pic, wasms["released"])
    target = _standin(pic, wasms["standin"])
    x = committee.propose("CallCanister", {"canister": target, "method": "got", "arg_json": ""}, sender=A)
    out = committee.propose("ManageSigners", {"add": [], "remove": [A], "new_threshold": []}, sender=B)
    committee.approve(out, C)
    _upgrade(pic, committee.cid, wasms["new"])
    back = committee.propose("ManageSigners", {"add": [A], "remove": [], "new_threshold": []}, sender=B)
    committee.approve(back, C)
    assert texts(committee.proposal(x)["approvals"]) == []
    committee.approve(x, B)
    assert committee.status(x) == "pending"


def test_a_signer_has_at_most_twenty_open_proposals(pic, wasms):
    committee = _committee(pic, wasms["new"])
    for _ in range(20):
        committee.propose("SetCanisterControllers", {"canister_id": committee.cid, "controllers": [A]})
    message = _refused(lambda: committee.propose("SetCanisterControllers", {"canister_id": committee.cid,
                                                                          "controllers": [A]}))
    assert "at most 20 open proposals" in message, message
    committee.propose("SetCanisterControllers", {"canister_id": committee.cid, "controllers": [A]}, sender=B)


def test_large_proposals_do_not_make_the_listing_fail(pic, wasms):
    committee = _committee(pic, wasms["new"])
    module = bytes(900_000)  # four of them make a reply of 3.6 MB; a page holds about 1.5 MB
    for _ in range(4):
        committee.propose("UpgradeBaton", {"baton_id": committee.cid, "wasm_module": module, "arg": b""})
    first = committee.listing()
    assert 1 <= len(first) < 4
    seen, before = [], []
    while True:
        page = committee.page(before, 200)
        seen += [p["id"] for p in page["proposals"]]
        if not page["next"]:
            break
        before = page["next"]
    assert seen == [3, 2, 1, 0]


def test_a_proposal_that_fits_a_reply_is_taken_and_listed_and_a_larger_one_is_refused(pic, wasms):
    committee = _committee(pic, wasms["new"])
    pid = committee.propose("UpgradeBaton", {"baton_id": committee.cid, "wasm_module": bytes(1_800_000), "arg": b""})
    listed = committee.listing()
    assert [p["id"] for p in listed] == [pid]
    assert len(listed[0]["action"]["UpgradeBaton"]["wasm_module"]) == 1_800_000
    message = _refused(lambda: committee.propose("UpgradeBaton", {"baton_id": committee.cid,
                                                                  "wasm_module": bytes(1_950_000), "arg": b""}))
    assert "use UpgradeCanister" in message, message
    assert [p["id"] for p in committee.listing()] == [pid]


def test_a_proposal_too_large_for_a_reply_stored_before_is_listed_without_its_module(pic, wasms):
    signer = _install(pic, wasms["big_signer"])
    committee = _committee(pic, wasms["released"], signers=(A, B, signer))
    big = _call(pic, signer, "propose_big", [{"type": P, "value": committee.cid}, {"type": NAT, "value": 2_500_000}],
                [NAT], A)[0]
    small = committee.propose("SetCanisterControllers", {"canister_id": committee.cid, "controllers": [A]})
    _upgrade(pic, committee.cid, wasms["new"])
    listed = {p["id"]: p for p in committee.listing()}
    assert sorted(listed) == sorted([big, small])
    assert listed[big]["action"]["UpgradeBaton"]["wasm_module"] == b""
    assert "left out of this listing" in listed[big]["result"][0]
    assert "ok" in committee.reject(big, B) and committee.listing()[-1]["id"] == big


def test_the_upgrade_from_the_released_build_keeps_every_proposal_and_ends_one_left_running(pic, wasms):
    committee = _committee(pic, wasms["released"])
    target = _standin(pic, wasms["standin"])
    wrong = _standin(pic, wasms["wrong"])
    call = {"canister": target, "method": "got", "arg_json": ""}
    executed = committee.propose("CallCanister", call)
    committee.approve(executed, B)
    pending = committee.propose("CallCanister", call)
    rejected = committee.propose("CallCanister", call)
    committee.reject(rejected, B)
    failed = committee.propose("CallCanister", {"canister": target, "method": "number", "arg_json": ""})
    committee.approve(failed, B)
    stuck = committee.propose("AddCommander", {"baton_id": wrong, "commander": B, "capabilities": ["read"]})
    try:
        committee.approve(stuck, B)
    except Exception:
        pass
    before = {p["id"]: next(iter(p["status"])) for p in committee.listing()}
    assert before == {executed: "executed", pending: "pending", rejected: "rejected", failed: "failed",
                      stuck: "executing"}, before
    events = len(committee.events())

    _upgrade(pic, committee.cid, wasms["new"])

    after = {p["id"]: next(iter(p["status"])) for p in committee.listing()}
    assert after == {**before, stuck: "failed"}, after
    assert "running when the committee was upgraded" in committee.proposal(stuck)["result"][0]
    assert len(committee.events()) == events + 1
    signers = _call(pic, committee.cid, "list_signers", [],
                    [Types.Record({"signers": Types.Vec(P), "threshold": NAT})], A, query=True)[0]
    assert sorted(texts(signers["signers"])) == sorted([A, B, C]) and signers["threshold"] == 2
    committee.approve(pending, B)
    assert committee.status(pending) == "executed"

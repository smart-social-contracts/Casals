"""One text per principal: the conductor takes a canister id or a principal from a caller only in the text computed
from its bytes. ids.py is the rule; the real chain.py applies it to everything it writes into a call."""

import importlib.util
import os
import pathlib
import sys
import types

import pytest

import ids
from fake_chain import state
from kit import call
from model import Canister, Section, orchestra
from test_canisters import catalog, created
from test_stands import tenants

LEDGER = "ryjl3-tyaaa-aaaaa-aaaba-cai"  # bytes 00 00 00 00 00 00 00 02 01 01


def test_the_text_is_computed_from_the_bytes():
    assert ids.text_of(bytes.fromhex("00000000000000020101")) == LEDGER
    assert ids.text_of(b"") == "aaaaa-aa" and ids.text_of(b"\x04") == "2vxsx-fae"
    for text in (LEDGER, "aaaaa-aa", "2vxsx-fae", "rkp4c-7iaaa-aaaaa-aaaca-cai", "um5iw-rqaaa-aaaaq-qaaba-cai"):
        assert ids.canonical(text) == text and ids.text_of(ids.raw_of(text)) == text


def test_it_agrees_with_ic_py():
    principal = pytest.importorskip("ic.principal").Principal
    for n in range(ids.MAX_BYTES + 1):
        raw = os.urandom(n)
        assert ids.text_of(raw) == principal(raw).to_str()


@pytest.mark.parametrize("text, hint", [
    (LEDGER.upper(), LEDGER),
    (LEDGER.replace("-", ""), LEDGER),
    (LEDGER[:-1] + "j", LEDGER),  # the same bytes, with the unused bits of the last digit set
    ("-aaaaa-aa", "aaaaa-aa"),
    (LEDGER + '" }; x = principal "aaaaa-aa', None),
    (LEDGER[:-1] + "a", None),  # another checksum
    ("", None),
    (ids.text_of(bytes(30)), None),  # longer than a principal
    (None, None),
])
def test_any_other_text_is_refused_and_the_refusal_names_the_text(text, hint):
    with pytest.raises(ValueError) as refused:
        ids.canonical(text, "canister_id")
    assert "is not a principal in its canonical text" in str(refused.value)
    assert (f"did you mean {hint}?" in str(refused.value)) if hint else "did you mean" not in str(refused.value)


def test_a_subnet_is_a_principal_or_a_type():
    assert ids.subnet("") == "" and ids.subnet("type:fiduciary") == "type:fiduciary"
    assert ids.subnet(LEDGER) == LEDGER
    for bad in ('type:x" }', "type:fidüciary", LEDGER.upper()):
        with pytest.raises(ValueError):
            ids.subnet(bad)


@pytest.fixture
def real_chain(monkeypatch):
    """src/chain.py over a stub of the Basilisk runtime, recording the calls it would make."""
    made = []
    ic = types.SimpleNamespace(call_raw=lambda *a: made.append(a), candid_encode=lambda text: text)
    basilisk = types.ModuleType("basilisk")
    basilisk.Duration, basilisk.ic = (lambda secs: secs), ic
    basilisk.Record = basilisk.Service = object
    basilisk.Vec, basilisk.blob, basilisk.nat64, basilisk.service_update = list, bytes, int, staticmethod
    basilisk.Principal = types.SimpleNamespace(from_str=lambda text: made.append(("from_str", text)) or text)
    management = types.ModuleType("basilisk.canisters.management")
    management.management_canister = types.SimpleNamespace()
    for name, stub in (("basilisk", basilisk), ("basilisk.canisters", types.ModuleType("basilisk.canisters")),
                       ("basilisk.canisters.management", management), ("ids", ids)):
        monkeypatch.setitem(sys.modules, name, stub)
    spec = importlib.util.spec_from_file_location("real_chain", pathlib.Path(ids.__file__).with_name("chain.py"))
    chain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chain)
    return chain, made


@pytest.mark.parametrize("step", [
    lambda c, cid: c.update_settings(cid, controllers=[LEDGER]),
    lambda c, cid: c.update_settings(LEDGER, controllers=[cid]),
    lambda c, cid: c.update_settings(LEDGER, viewers=[cid]),
    lambda c, cid: c.update_settings(LEDGER, log_viewers=[cid]),
    lambda c, cid: c.lifecycle(cid, "stop_canister"),
    lambda c, cid: c.logs(cid),
    lambda c, cid: c.deposit(cid, 1),
    lambda c, cid: c.deposit_account(cid, 1),
    lambda c, cid: c.call(cid, "anything"),
    lambda c, cid: c.call_text(cid, "anything"),
    lambda c, cid: c.create([LEDGER], 1, cid),
    lambda c, cid: c.install(cid, b"", "00", "()", "install"),
])
def test_the_real_chain_writes_no_other_text_into_a_call(real_chain, step):
    chain, made = real_chain
    for bad in (LEDGER.upper(), LEDGER + '" }; canister_id = principal "aaaaa-aa'):
        with pytest.raises(ValueError, match="canonical text"):
            next(step(chain, bad))
    assert made == []


def test_the_real_chain_creates_on_a_subnet_type_only_of_letters_and_digits(real_chain):
    chain, made = real_chain
    with pytest.raises(ValueError, match="letters and digits"):
        next(chain.create([LEDGER], 1, 'type:x" }; settings = null; y = opt "'))
    assert made == []


def test_the_real_chain_reads_log_lines_that_are_not_text(real_chain):
    chain, made = real_chain
    chain.Logs = lambda mgmt: types.SimpleNamespace(fetch_canister_logs=lambda arg: (mgmt, arg))
    asking = chain.logs(LEDGER)
    assert next(asking) == ("aaaaa-aa", {"canister_id": LEDGER})
    with pytest.raises(StopIteration) as done:
        asking.send({"canister_log_records": [{"idx": 7, "timestamp_nanos": 1_798_000_000_900_000_000, "content": b"caf\xc3"}]})
    assert done.value.value == [{"idx": 7, "ts": 1_798_000_000, "text": "caf\ufffd"}]


def test_an_id_is_registered_only_in_its_canonical_text():
    cid = created()
    for other_text in (cid.upper(), f"{cid}-", f'{cid}" }}; x = principal "aaaaa-aa'):
        out = call("canister_register", stand="d2", name="again", canister_id=other_text)
        assert "is not a principal in its canonical text" in out["error"], other_text
    assert Canister["again"] is None
    assert "already in the orchestra as 'api'" in call("canister_register", stand="d2", name="again",
                                                       canister_id=cid)["error"]


def test_grants_name_canonical_principals_and_canisters():
    catalog()
    out = call("grant_set", scope="stand:d1", principal="ANN", permissions=["canister.call"])
    assert "principal 'ANN' is not a principal in its canonical text" in out["error"]
    out = call("grant_set", scope="stand:d1", principal="ann", permissions=["canister.call"],
               calls=[{"canister_id": "C1-ID", "method": "go"}])
    assert "canister_id 'C1-ID'" in out["error"]
    assert call("grant_set", scope="stand:d1", principal="sha256:" + "ab" * 32, permissions=["canister.call"])["ok"]
    assert "sha256:x" in call("grant_set", scope="stand:d1", principal="sha256:x", permissions=["*"])["error"]
    assert call("grant_set", scope="stand:d1", principal="ann", permissions=["canister.call"],
                calls=[{"canister_id": "c1-id", "method": "go"}])["ok"]


def test_a_new_canister_names_canonical_controllers_and_targets_before_it_is_created():
    catalog()
    out = call("canister_create", stand="d1", name="x", wasm="app@1", controllers=["$self", "MSIG"])
    assert "x: controller 'MSIG'" in out["error"]
    out = call("canister_create", stand="d1", name="x", wasm="app@1",
               config=[{"canister": 'aaaaa-aa" }', "method": "go", "arg": "()"}])
    assert "x: config call go canister" in out["error"]
    assert not state["canisters"] and Canister["x"] is None
    assert "config call go canister" in call("canister_set", canister="c1",
                                             config=[{"canister": "AAAAA-AA", "method": "go", "arg": "()"}])["error"]


def test_subnets_and_the_principals_of_the_settings_are_canonical():
    tenants()
    bad_type = 'type:x" }; settings = null; y = opt "'
    assert "letters and digits" in call("stand_create", section="Tenants", name="t1", subnet=bad_type)["error"]
    assert "subnet 'SUB-A'" in call("stand_create", section="Tenants", name="t1", subnet="SUB-A")["error"]
    assert "subnet 'SUB-A'" in call("stand_set", stand="d1", subnet="SUB-A")["error"]
    assert "subnet 'SUB-A'" in call("section_set", section="s1", subnet="SUB-A")["error"]
    assert "subnet 'SUB-A'" in call("orchestra_set", subnets=["sub-b", "SUB-A"])["error"]
    assert "monitor principal 'MON'" in call("orchestra_set", monitor={"principal": "MON", "url": "https://m"})["error"]
    assert "log_viewer 'v w'" in call("orchestra_set", log_viewer="v w")["error"]
    assert orchestra().subnets == [] and orchestra().monitor == {"principal": "mon"} and Section["s1"].subnet == ""
    assert call("stand_create", section="Tenants", name="t1", subnet="type:fiduciary")["ok"]
    assert call("orchestra_set", subnets=["sub-a"], log_viewer="viewer")["ok"]


def test_the_sheet_names_canonical_ids():
    from test_up import setup, sheet

    setup()
    doc = sheet()
    doc["sections"][1]["stands"][0]["canisters"].append({"name": "old", "canister_id": "OLD-ID", "adopted": True})
    assert "canister_id 'OLD-ID'" in call("orchestra_up", **doc)["error"]
    doc = sheet(subnets=["SUB"])
    assert "subnet 'SUB'" in call("orchestra_up", **doc)["error"]
    doc = sheet()
    doc["sections"][1]["subnet"] = "type:a b"
    assert "letters and digits" in call("orchestra_up", **doc)["error"]
    assert Section["App"] is None


def test_a_canister_id_is_an_opaque_id():
    assert ids.is_canister_id("ryjl3-tyaaa-aaaaa-aaaba-cai") and ids.is_canister_id("lcbqk-5qaaa-aaaai-ravda-cai")
    for text in ("aaaaa-aa", "2vxsx-fae", "x5a7t-3syrx-klefo-c6ohm-gw4qj-lnkre-xv4fo-lxzw3-mpvz2-j4wr2-vae", "not a principal"):
        assert not ids.is_canister_id(text), text

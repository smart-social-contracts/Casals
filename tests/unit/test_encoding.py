"""Text as the canister's runtime writes and reads it. Its json.dumps writes non-ASCII as it is, so one character of
text can take four bytes of a reply or of stable memory; its json.loads reads an escaped surrogate pair (what
CPython's json.dumps sends for an emoji) as two lone surrogates, which no stable map can keep. Bounds are in UTF-8
bytes, and no lone surrogate comes out of the conductor's reading of anybody's JSON."""
import json
from unittest import mock

import pytest

import op
import orchestra as orchestra_ops
from casals_cli.util import candid_text_arg, raw_json
from fake_chain import state
from kit import call, grant, world
from model import Event, Section, each
from test_canisters import catalog

DUMPS, LOADS = json.dumps, json.loads
EMOJI = "\U0001F600"  # four bytes of UTF-8


def lone(value):
    if isinstance(value, str):
        return any("\ud800" <= ch <= "\udfff" for ch in value)
    if isinstance(value, dict):
        return any(lone(k) or lone(v) for k, v in value.items())
    if isinstance(value, list):
        return any(lone(v) for v in value)
    return False


@pytest.fixture
def canister_json():
    """json as the canister's runtime has it: dumps writes non-ASCII as it is; a lone surrogate that loads would
    hand over traps, as storing one would."""
    def dumps(*args, **kwargs):
        kwargs["ensure_ascii"] = False
        return DUMPS(*args, **kwargs)

    def loads(*args, **kwargs):
        got = LOADS(*args, **kwargs)
        if lone(got):
            raise SystemError("dictobject.c:2337: bad argument to internal function")
        return got

    with mock.patch.object(json, "dumps", dumps), mock.patch.object(json, "loads", loads):
        yield


def sent(name, caller="ctl", /, **args):
    """An op called as the CLI before this release sent its arguments: CPython's json.dumps, non-ASCII escaped."""
    state["caller"] = caller
    return LOADS(op.run(op.dispatch(op.OPS[name]["fn"], DUMPS(args, ensure_ascii=True))))


def test_escaped_surrogate_pairs_in_arguments_are_read_as_their_character(canister_json):
    world()
    assert sent("section_set", section="s1", description=f"Caf\u00e9 {EMOJI}")["ok"]
    assert Section["s1"].description == f"Caf\u00e9 {EMOJI}"
    assert sent("section_set", section="s1", description="\ud83d alone")["ok"]
    assert Section["s1"].description == "\ufffd alone"
    assert sent("section_set", section="s1", description="\\ud83d is text")["ok"]
    assert Section["s1"].description == "\\ud83d is text"


def test_the_cli_sends_non_ascii_as_it_is():
    arg = candid_text_arg(DUMPS({"description": f"Caf\u00e9 {EMOJI}", "path": "a\\ud83d"}))
    assert "\\\\u" not in arg.replace("\\\\\\\\", "") and EMOJI in arg and "\u00e9" in arg
    assert raw_json("not json \\u00e9") == "not json \\u00e9"
    assert raw_json(DUMPS("\ud83d")) == DUMPS("\ud83d")  # a lone surrogate cannot be sent raw: it stays escaped


def test_replies_of_other_canisters_are_read_as_their_characters(canister_json):
    catalog()
    grant("ann", "stand:d1", "canister.browse")
    state["replies"][("c1-id", "__browse__")] = DUMPS({"name": EMOJI, "odd": "\udc00"}, ensure_ascii=True)
    assert call("canister_browse", "ann", canister="c1")["result"] == {"name": EMOJI, "odd": "\ufffd"}
    state["replies"][("c1-id", "__browse__")] = "<html>"
    assert "did not answer JSON" in call("canister_browse", "ann", canister="c1")["error"]


def test_an_audit_event_is_at_most_its_bytes_with_four_byte_text(canister_json):
    world()
    assert call("section_set", section="s1", description=EMOJI * 1500, pad=EMOJI * 1500)["ok"]
    [ev] = [e for e in each(Event) if e.type == "section_set"]
    assert len(json.dumps(ev.payload).encode()) <= op.AUDIT_MAX
    assert ev.payload["section"] == "s1" and ev.payload["description"]["bytes"] == 6002
    assert ev.payload["(dropped)"] == 1 and "pad" not in ev.payload


def test_an_event_keeps_the_ops_own_arguments_whatever_else_is_sent():
    world()
    call("grant_set", scope="stand:d1", principal="ann", permissions=[], note="x" * 3000)
    [ev] = list(each(Event))
    assert ev.payload == {"scope": "stand:d1", "principal": "ann", "permissions": [], "(dropped)": 1}
    call("grant_set", scope="stand:d1", principal="bob", permissions=[], **{f"k{i}": i for i in range(600)})
    ev = list(each(Event))[-1]
    assert (ev.payload["scope"], ev.payload["principal"]) == ("stand:d1", "bob") and ev.payload["(dropped)"] > 0
    assert len(json.dumps(ev.payload, ensure_ascii=False).encode()) <= op.AUDIT_MAX


def test_a_reply_and_an_error_are_cut_in_bytes_on_a_character(canister_json):
    catalog()
    grant("ann", "stand:d1", "canister.call", calls=[{"canister_id": "c1-id", "method": "ping"}])
    state["replies"][("c1-id", "ping")] = EMOJI * 5000
    got = call("call_canister", "ann", canister="c1", method="ping")
    assert got["truncated"] and got["reply"] == EMOJI * 1024 and len(got["reply"].encode()) == 4096
    from model import clip, set_build, Stand
    assert clip("a" + EMOJI, 3) == "a"
    set_build(Stand["d1"], 0, EMOJI * 2000)
    assert len(Stand["d1"].build_error.encode()) == 2000


def test_an_address_is_at_most_254_bytes(canister_json):
    world()
    grant("ann", "stand:d1", "canister.tag")
    local = EMOJI * 62  # 248 bytes
    assert call("me_set", "ann", email=f"{local}@x.org")["ok"]
    assert "at most 254 bytes" in call("me_set", "ann", email=f"{local}a@x.org")["error"]


def test_the_events_of_one_reply_are_at_most_its_bytes(canister_json, monkeypatch):
    world()
    for n in range(12):
        Event(type="section_set", caller="ctl", payload={"description": EMOJI * 400, "n": n}, ts=n)
    monkeypatch.setattr(orchestra_ops, "EVENTS_BYTES", 8000)
    got = call("orchestra_events", take=12)
    assert got["more"] is True and len(json.dumps(got["events"]).encode()) <= 8000
    assert [e["payload"]["n"] for e in got["events"]] == list(range(11, 11 - len(got["events"]), -1))
    monkeypatch.setattr(orchestra_ops, "EVENTS_BYTES", 10**6)
    assert "more" not in call("orchestra_events", take=12) and len(call("orchestra_events", take=12)["events"]) == 12


def test_a_template_hash_is_the_same_on_every_runtime(canister_json):
    from stands import template_hash
    world()
    Section["s1"].template = {"description": EMOJI}
    on_canister = template_hash(Section["s1"])
    with mock.patch.object(json, "dumps", DUMPS):
        assert template_hash(Section["s1"]) == on_canister


def test_asset_properties_go_to_the_store_as_utf8():
    from casals_cli.ic_assets import PROPERTIES_FILE, properties_file
    policy = DUMPS([{"match": "**/*", "headers": {"X-Name": f"Caf\u00e9 {EMOJI}"}}]).encode()
    text = properties_file({".ic-assets.json5": policy, "index.html": b""})[PROPERTIES_FILE].decode("utf-8")
    assert "\\u" not in text and f'"X-Name": "Caf\u00e9 {EMOJI}"' in text


def test_a_list_of_a_reply_is_at_most_its_bytes_and_its_next_page_goes_on(canister_json, monkeypatch):
    import model
    from model import Canister, Stand
    world()
    for n in range(30):
        c = Canister(name=f"x{n}", canister_id=f"x{n}-id", tags=[EMOJI * 100])
        c.stand = Stand["d1"]
    monkeypatch.setattr(model, "LIST_BYTES", 5000)
    names, start = [], 1
    while start:
        got = call("orchestra_get", canisters_from=start, sections_from=None, stands_from=None)
        assert len(json.dumps(got["canisters"]).encode()) <= 5000
        names += [c["name"] for c in got["canisters"]]
        start = got["next"]["canisters"]
    assert names == ["c1", "c2"] + [f"x{n}" for n in range(30)]


def test_a_listing_of_store_files_is_at_most_its_bytes(canister_json, monkeypatch):
    import wasms
    catalog()
    state["store"].update({f"/app/{EMOJI * 20}{n}.js": b"x" for n in range(40)})
    monkeypatch.setattr(wasms, "FILES_BYTES", 2000)
    assert "name a longer prefix" in call("wasm_upload_end", prefix="/app/")["error"]
    monkeypatch.setattr(wasms, "FILES_BYTES", 10**6)
    assert len(call("wasm_upload_end", prefix="/app/")["files"]) == 40


def test_reading_json_of_others_is_cpythons_reading_with_lone_surrogates_as_u_fffd():
    import random

    from model import loads

    def fixed(value):
        if isinstance(value, str):
            return "".join("\ufffd" if "\ud800" <= ch <= "\udfff" else ch for ch in value)
        if isinstance(value, dict):
            return {fixed(k): fixed(v) for k, v in value.items()}
        return [fixed(v) for v in value] if isinstance(value, list) else value

    pieces = ["a", "\u00e9", EMOJI, "\ud83d", "\ude00", "\\", '"', "\\ud83d", "\\u", "u", "\n", "\x00", "\udbff\udfff"]
    rng = random.Random(25122026)
    for _ in range(3000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
        for doc in ({"k": text, text: [text]}, text):
            for wire_text in (DUMPS(doc), DUMPS(doc, ensure_ascii=False)):
                assert loads(wire_text) == fixed(LOADS(wire_text)), wire_text

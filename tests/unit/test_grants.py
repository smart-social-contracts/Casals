import pathlib
import re

import grants
from casals_cli.access_code import PUBLISHED_ACCESS_CODE_CHECKSUMS, code_checksum
from fake_chain import ANONYMOUS
from grants import checksum
from kit import call, grant, world
from model import Event, Grant, each

ROOT = pathlib.Path(__file__).resolve().parents[2]
# The form `casals code new` prints (casals_cli/commands.py): four groups of five from its alphabet.
CODE = re.compile(r"\b[A-HJKMNP-TV-Z2-9]{5}(?:-[A-HJKMNP-TV-Z2-9]{5}){3}\b")


def test_controller_sets_and_lists_a_grant():
    world()
    assert call("grant_set", scope="stand:d1", principal="ann", permissions=["canister.deploy"])["ok"]
    assert call("grant_list")["grants"] == [
        {"scope": "stand:d1", "principal": "ann", "permissions": ["canister.deploy"], "calls": []}]


def test_unknown_permission_and_scope():
    world()
    assert "unknown permissions: nope" in call("grant_set", scope="stand:d1", principal="ann", permissions=["nope"])["error"]
    assert "unknown stand 'x'" in call("grant_set", scope="stand:x", principal="ann")["error"]
    assert "unknown scope" in call("grant_set", scope="realm:x", principal="ann")["error"]


def test_bounded_delegation():
    world()
    grant("lead", "section:s1", "grant.assign", "canister.deploy")
    grant("boss", "stand:d1", "*")
    ok = call("grant_set", "lead", scope="stand:d1", principal="ann", permissions=["canister.deploy"])
    assert ok["ok"]
    for perms in (["canister.create"], ["*"]):
        assert "exceed" in call("grant_set", "lead", scope="stand:d1", principal="ann", permissions=perms)["error"]
    assert "own grant" in call("grant_set", "lead", scope="section:s1", principal="lead")["error"]
    assert "exceed" in call("grant_remove", "lead", scope="stand:d1", principal="boss")["error"]
    assert call("grant_remove", "lead", scope="stand:d1", principal="ann")["ok"]
    assert "no grant" in call("grant_remove", scope="stand:d1", principal="ann")["error"]


def test_calls_are_bounded_by_the_callers_calls():
    world()
    mine = {"canister_id": "c1-id", "method": "ping"}
    grant("lead", "section:s1", "grant.assign", calls=[mine])
    other = {"canister_id": "c1-id", "method": "drop"}
    assert "calls you do not hold" in call("grant_set", "lead", scope="stand:d1", principal="ann", calls=[other])["error"]
    assert call("grant_set", "lead", scope="stand:d1", principal="ann", calls=[mine])["ok"]


def test_access_code_slot_is_hidden_then_claimed_once():
    world()
    slot = checksum("open sesame")
    call("grant_set", scope="section:s1", principal=slot, permissions=["stand.create"])
    grant("ann", "section:s1", "canister.deploy")
    grant("lead", "orchestra", "grant.assign")
    assert {g["principal"] for g in call("grant_list", "ann")["grants"]} == {"ann", "sha256:hidden"}
    assert slot in {g["principal"] for g in call("grant_list", "lead")["grants"]}
    assert call("grant_claim", "ann", code=" open sesame ")["claimed"] == ["section:s1"]
    assert call("grant_list", "ann")["grants"][0]["permissions"] == ["canister.deploy", "stand.create"]
    assert "already used" in call("grant_claim", "bob", code="open sesame")["error"]
    assert all("open sesame" not in str(e.payload) for e in list(each(Event)))


def test_an_access_code_is_checked_as_it_is_sent():
    grant(checksum("n\u00fc" * 128), "orchestra", "*")
    grant(checksum("x" * 257), "orchestra", "*")  # longer than a code may be
    for arg, right in (('{"code": "%s"}' % ("n\u00fc" * 128), True), ('{"code": "%s"}' % ("n\\u00fc" * 128), True),
                       ('{"code": "%s"}' % ("x" * 257), False), ('{"code": 1}', False), ('["code"]', False),
                       ("{}", False), ("", False)):
        assert grants.redeemable(lambda: arg) == right, arg


def test_claims_are_rate_limited():
    for _ in range(5):
        assert "invalid" in call("grant_claim", "bob", code="guess")["error"]
    assert "too many" in call("grant_claim", "bob", code="guess")["error"]


def test_failure_memory_is_bounded():
    import grants

    grants.failures.update({str(i): [] for i in range(2001)})
    call("grant_claim", "bob", code="guess")
    assert list(grants.failures) == ["bob"]


def test_scoped_reader_sees_only_its_scope():
    world()
    grant("ann", "section:s2", "*")
    grant("bob", "stand:d1", "canister.deploy")
    assert [g["principal"] for g in call("grant_list", "ann")["grants"]] == ["ann"]
    assert "not a reader" in call("grant_list", "zed")["error"]
    # the hosted monitor reads this reply of orchestra_get as a withdrawn consent (casals-monitor NOT_A_READER)
    assert call("orchestra_get", "zed") == {"ok": False, "error": "unauthorized: not a reader of this orchestra"}
    assert "sign in" in call("grant_claim", ANONYMOUS, code="x")["error"]


def test_a_code_that_has_been_public_opens_nothing_off_a_local_network():
    import grants
    from casals_cli.access_code import PUBLISHED_ACCESS_CODE_CHECKSUMS, code_checksum
    from model import Grant, orchestra

    assert grants.PUBLIC_CODES == PUBLISHED_ACCESS_CODE_CHECKSUMS
    world()
    public = code_checksum("casals")  # the example code this repository publishes
    Grant(key=f"section:s1|{public}", scope="section:s1", principal=public, permissions=["*"])  # an open slot
    Grant(key="section:s1|ann", scope="section:s1", principal="ann", permissions=["*"])  # claimed before
    for network in ("ic", ""):  # "": a conductor that cannot tell
        orchestra().network = network
        assert not grants.redeemable(lambda: '{"code": "casals"}')
        assert "has been public" in call("grant_claim", "bob", code="casals")["error"]
        assert "has been public" in call("grant_set", scope="section:s1", principal=public, permissions=["*"])["error"]
    assert Grant[f"section:s1|{public}"] and not Grant["section:s1|bob"] and Grant["section:s1|ann"]
    orchestra().network = "local"
    assert grants.redeemable(lambda: '{"code": "casals"}')
    assert call("grant_claim", "bob", code="casals")["claimed"] == ["section:s1"]
    assert not grants.redeemable(lambda: '{"code": "casals"}')


def test_a_delegate_does_not_change_or_remove_call_grants_it_cannot_give():
    world()
    grant("lead", "section:s1", "grant.assign", "canister.call")
    grant("ann", "stand:d1", "canister.call", calls=[{"canister_id": "c1-id", "method": "admin"}])
    out = call("grant_set", "lead", scope="stand:d1", principal="ann", permissions=["canister.call"])
    assert "it holds calls you do not" in out["error"]
    assert "it holds calls you do not" in call("grant_remove", "lead", scope="stand:d1", principal="ann")["error"]
    assert Grant["stand:d1|ann"].calls == [{"canister_id": "c1-id", "method": "admin"}]
    grant("lead", "section:s1", "grant.assign", "canister.call", calls=[{"canister_id": "c1-id", "method": "admin"}])
    assert call("grant_remove", "lead", scope="stand:d1", principal="ann")["ok"]  # calls it holds itself


def test_permissions_are_a_list_of_names():
    world()
    for bad in ({}, {"canister.deploy": 1}, "canister.deploy", [1], [["canister.deploy"]], None):
        out = call("grant_set", scope="stand:d1", principal="ann", permissions=bad)
        assert "permissions must be a list of permission names" in out["error"], bad
    assert Grant["stand:d1|ann"] is None
    assert not [e for e in each(Event) if e.type == "grant_set"]
    assert call("grant_set", scope="stand:d1", principal="ann", permissions=["canister.deploy"])["ok"]


def shown_codes():
    files = [*sorted((ROOT / "docs").rglob("*.md")), ROOT / "README.md", ROOT / "AGENTS.md",
             *sorted((ROOT / "casals_cli").rglob("*.py")), *sorted((ROOT / "casals_cli").rglob("*.json"))]
    return {(f.relative_to(ROOT).as_posix(), code) for f in files for code in CODE.findall(f.read_text())}


def test_every_code_the_docs_and_the_cli_show_is_public():
    """Every access code the documentation and the CLI show is on the list of public codes, so that it opens nothing off
    a local network: the conductor's (grants.PUBLIC_CODES) and the CLI's (access_code.PUBLISHED_ACCESS_CODE_CHECKSUMS)."""
    shown = shown_codes()
    assert ("docs/OPERATIONS.md", "K7MQ2-XTR4V-9BCDF-HJ3NP") in shown
    for where, code in sorted(shown):
        assert code_checksum(code) in grants.PUBLIC_CODES, (where, code)
        assert code_checksum(code) in PUBLISHED_ACCESS_CODE_CHECKSUMS, (where, code)


def test_the_example_slot_code_is_public():
    assert code_checksum("casals") in grants.PUBLIC_CODES == PUBLISHED_ACCESS_CODE_CHECKSUMS

"""What me_set keeps in the orchestra's row: one address per caller, an address of at most 254 characters, and at
most notification_addresses of them; a controller removes anyone's."""

import pytest

from kit import call, grant
from model import Event, each, orchestra
from test_canisters import catalog


@pytest.mark.parametrize("bad", ["a" * 250 + "@x.org", "x" * 1_900_000, "no-at-sign.org", "a@nodot", "@x.org",
                                 "a@.org", "a@x.", "a@b@x.org", "a b@x.org", "a@x.org\nBcc: b@y.org", "a@x.org\x00"])
def test_an_address_is_short_and_one_address(bad):
    catalog()
    grant("ann", "stand:d1", "canister.deploy")
    assert "not an email address of at most 254 characters" in call("me_set", "ann", email=bad)["error"]
    assert orchestra().contacts == {}


def test_normal_use_saves_changes_and_removes_ones_own_address():
    catalog()
    grant("ann", "stand:d1", "canister.deploy")
    assert call("me_set", "ann", email=" ann@example.org ")["ok"]
    assert call("me_set", "ann", email="ann+casals@mail.example.co.uk")["ok"]
    assert orchestra().contacts == {"ann": "ann+casals@mail.example.co.uk"}
    assert call("orchestra_get", "ann")["email"] == "ann+casals@mail.example.co.uk"
    assert call("me_set", "ann", email="")["ok"] and orchestra().contacts == {}


def test_the_orchestra_keeps_at_most_its_limit_of_addresses():
    catalog()
    assert call("orchestra_set", limits={"notification_addresses": 2})["ok"]
    for who in ("ann", "bob", "cy"):
        grant(who, "stand:d1", "canister.deploy")
    assert call("me_set", "ann", email="ann@x.org")["ok"] and call("me_set", "bob", email="bob@x.org")["ok"]
    out = call("me_set", "cy", email="cy@x.org")
    assert "keeps 2 notification addresses, its limit (notification_addresses)" in out["error"]
    assert "contact_remove" in out["error"] and "cy" not in orchestra().contacts
    assert call("me_set", "bob", email="bob@y.org")["ok"]  # changing one's own is no new address
    assert call("orchestra_get")["limits"]["notification_addresses"] == 2


def test_the_address_limit_is_for_the_whole_orchestra_only():
    catalog()
    out = call("stand_set", stand="d1", limits={"notification_addresses": 5})
    assert "notification_addresses: set for the whole orchestra only" in out["error"]
    assert "notification_addresses" not in call("orchestra_get")["stands"][0]["limits"]


def test_a_controller_removes_an_address_and_the_removal_is_recorded():
    catalog()
    grant("ann", "stand:d1", "canister.deploy")
    grant("ops", "orchestra", "*")
    orchestra().contacts = {"ann": "x" * 1_900_000}  # stored before addresses were checked
    assert "unauthorized" in call("contact_remove", "ops", principal="ann")["error"]
    assert call("contact_remove", principal="ann")["ok"] and orchestra().contacts == {}
    assert [e.payload for e in each(Event) if e.type == "contact_remove"] == [{"principal": "ann"}]
    assert "no notification address for ann" in call("contact_remove", principal="ann")["error"]

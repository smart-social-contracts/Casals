from kit import call, world
from model import Event, Grant, each


def test_permissions_are_a_list_of_names():
    world()
    for bad in ({}, {"canister.deploy": 1}, "canister.deploy", [1], [["canister.deploy"]], None):
        out = call("grant_set", scope="stand:d1", principal="ann", permissions=bad)
        assert "permissions must be a list of permission names" in out["error"], bad
    assert Grant["stand:d1|ann"] is None
    assert not [e for e in each(Event) if e.type == "grant_set"]
    assert call("grant_set", scope="stand:d1", principal="ann", permissions=["canister.deploy"])["ok"]

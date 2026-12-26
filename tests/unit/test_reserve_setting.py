from kit import call, grant
from model import orchestra
from test_canisters import created


def test_the_reserve_is_a_whole_number_of_zero_or_more():
    created()
    grant("ann", "orchestra", "orchestra.settings")
    assert call("orchestra_set", "ann", reserve=0)["ok"] and orchestra().reserve == 0
    assert call("orchestra_set", "ann", reserve=2 * 10**12)["ok"] and orchestra().reserve == 2 * 10**12
    for bad in (None, -1, 1.5, "2", True, [], {}):
        out = call("orchestra_set", "ann", reserve=bad)
        assert "reserve must be a whole number of cycles, 0 or more" in out["error"], bad
    assert orchestra().reserve == 2 * 10**12
    assert call("cycles_get")["ok"]

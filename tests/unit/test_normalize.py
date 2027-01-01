import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from casals_cli.normalize import normalize  # noqa: E402


def test_template_creator_gets_stand_create_on_its_section():
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "sections": [{"name": "Deployments", "arrangements": {"stand_template": {
                 "name_pattern": "*", "created_by": "aaaaa-aa", "canisters": []}}, "stands": []}]}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])
    assert {"scope": "section:Deployments", "principal": "aaaaa-aa", "permissions": ["stand.create"],
            "calls": []} in doc["grants"]


def test_a_canister_cycles_block_becomes_its_policy():
    baton = {"name": "{stand}-baton", "wasm": "orchestration-baton@2.0.1", "cycles": {"min_balance_tc": 5}}
    web = {"name": "web", "wasm": "w", "cycles": {"min_balance_tc": 1, "top_up_tc": 2.5}}
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "cycles": {"min_balance_tc": 0.5, "top_up_tc": 1},
             "sections": [{"name": "Deployments", "arrangements": {"stand_template": {"canisters": [baton]}},
                           "stands": [{"name": "s1", "canisters": [web, {"name": "api", "wasm": "w"}]}]}]}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])
    TC = 10**12
    assert doc["policy"] == {"min": TC // 2, "topup": TC}
    sec = next(s for s in doc["sections"] if s["name"] == "Deployments")
    assert sec["template"]["canisters"][0]["policy"] == {"min": 5 * TC, "topup": 5 * TC}
    web_row, api_row = sec["stands"][0]["canisters"]
    assert web_row["policy"] == {"min": TC, "topup": int(2.5 * TC)} and "policy" not in api_row


def test_a_kind_default_covers_canisters_without_their_own_policy():
    baton = {"name": "{stand}-baton", "wasm": "b", "cycles": {"min_balance_tc": 5}}
    tmpl_api = {"name": "{stand}-backend", "wasm": "w", "kind": "backend"}
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "cycles": {"min_balance_tc": 0.5, "backend": {"min_balance_tc": 1}},
             "governance": {"multisig": {"wasm": "m", "signers": ["aaaaa-aa"]}},
             "sections": [{"name": "Deployments", "arrangements": {"stand_template": {"canisters": [baton, tmpl_api]}},
                           "stands": [{"name": "s1", "canisters": [{"name": "api", "wasm": "w"},
                                                                   {"name": "web", "wasm": "w", "kind": "frontend"}]}]}]}
    ids = {"casals-backend": "ryjl3-tyaaa-aaaaa-aaaba-cai", "casals-store": "r7inp-6aaaa-aaaaa-aaabq-cai"}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids=ids, uploads=[])
    TC = 10**12
    rows = {c["name"]: c for s in doc["sections"] for st in s["stands"] for c in st["canisters"]}
    tmpl = {c["name"]: c for c in next(s for s in doc["sections"] if s["name"] == "Deployments")["template"]["canisters"]}
    assert rows["api"]["policy"] == rows["multisig"]["policy"] == {"min": TC, "topup": TC}
    assert tmpl["{stand}-backend"]["policy"] == {"min": TC, "topup": TC}
    assert tmpl["{stand}-baton"]["policy"] == {"min": 5 * TC, "topup": 5 * TC}
    assert "policy" not in rows["web"] and "policy" not in rows["casals-store"] and "policy" not in rows["casals-backend"]
    assert doc["policy"] == {"min": TC // 2, "topup": TC // 2}


def test_mainnet_defaults_to_the_hosted_monitor():
    from casals_cli.sheetv2 import HOSTED_MONITOR_URL, validate

    def monitor(env_cfg):
        sheet = {"version": 2, "name": "t", "environments": {"e": env_cfg}, "sections": []}
        assert not any("monitor" in e for e in validate(sheet, "e"))
        return normalize(sheet, "e", deployer="2vxsx-fae", ids={}, uploads=[])["monitor"]

    assert monitor({"network": "ic"}) == {"principal": "", "url": HOSTED_MONITOR_URL}
    assert monitor({"network": "ic", "monitor": False}) == {}
    assert monitor({"network": "local"}) == {}
    own = {"principal": "aaaaa-aa", "url": "https://mon.example"}
    assert monitor({"network": "ic", "monitor": own}) == own


def test_the_environment_names_who_reads_canister_logs():
    from casals_cli.sheetv2 import validate

    def log_viewer(env_cfg):
        sheet = {"version": 2, "name": "t", "environments": {"e": env_cfg}, "sections": []}
        errors = [e for e in validate(sheet, "e") if "log_viewer" in e]
        return errors or normalize(sheet, "e", deployer="2vxsx-fae", ids={}, uploads=[])["log_viewer"]

    assert log_viewer({"network": "ic"}) == ""
    assert log_viewer({"network": "ic", "log_viewer": "aaaaa-aa"}) == "aaaaa-aa"
    assert log_viewer({"network": "ic", "log_viewer": "ops"}) == ["environments.e.log_viewer must be a principal"]
    assert log_viewer({"network": "ic", "log_viewer": None}) == ["environments.e.log_viewer must be a principal"]


def test_up_asks_the_monitor_for_its_principal_and_registers(monkeypatch):
    import io
    import json
    import urllib.request

    from casals_cli import up

    seen = []

    def urlopen(req, timeout=0):
        url = req if isinstance(req, str) else req.full_url
        seen.append(url)
        if url.endswith("/v1/service"):
            if "down" in url:
                raise OSError("unreachable")
            return io.BytesIO(json.dumps({"principal": "mon"}).encode())
        res = io.BytesIO(b"{}")
        res.status = 201
        return res

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert up.monitor_principal({"principal": "", "url": "https://m"}) == {"principal": "mon", "url": "https://m"}
    assert up.monitor_principal({"principal": "", "url": "https://down"}) == {}
    assert up.monitor_principal({"principal": "p", "url": "https://x"})["principal"] == "p"
    assert "registered" in up.register_monitor({"monitor": {"url": "https://m/v1/abc"}}, "abc")
    assert seen[-1] == "https://m/v1/instances"
    assert up.register_monitor({"monitor": {}}, "abc") == "no monitor"


def test_conductor_canisters_share_status_before_the_hand_off():
    from casals_cli.bindings import Bindings
    from casals_cli.ic import RecordingIc
    from casals_cli.up import hand_off_conductor

    ic = RecordingIc()
    ids = {"casals-backend": "be", "casals-frontend": "fe", "casals-store": "st"}
    ic.controllers = {"be": ["dep"], "fe": ["dep"], "st": ["be"]}
    bindings = Bindings(sheet_name="t", env="local", network_url="", deployer="dep", conductor=ids)
    sheet = {"conductor": {"backend": {"controllers": ["$multisig"]}, "frontend": {"controllers": ["$self"]}}}
    hand_off_conductor(ic, sheet, bindings, "dep", {"multisig_id": "ms", "monitor": {"principal": "mon"}})
    viewers = [(a[0], k["viewers"]) for op, a, k in ic.calls if op == "set_status_viewers"]
    assert viewers == [("be", ["be", "mon"]), ("fe", ["be", "mon"])]
    assert [a for op, a, _ in ic.calls if op == "add_log_viewer"] == [("be", "be"), ("fe", "be")]
    assert ic.controllers["be"] == ["ms"] and ic.controllers["fe"] == ["be"]


def test_a_public_log_needs_no_viewer(monkeypatch):
    from casals_cli.ic import IcClient

    def icp(self, argv, **_):
        assert argv[-2:] == ["--add-log-viewer", "be"]
        raise RuntimeError(said)

    monkeypatch.setattr(IcClient, "icp", icp)
    ic = IcClient(env="local", identity="x")
    said = "Error: Log visibility is currently public, so there is no allowed viewers list for --add-log-viewer to edit."
    ic.add_log_viewer("fe", "be")
    said = "Error: not a controller"
    with pytest.raises(RuntimeError, match="not a controller"):
        ic.add_log_viewer("fe", "be")


def test_the_sheet_sets_how_many_snapshots_to_keep():
    from casals_cli.sheetv2 import validate

    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}}, "sections": []}
    assert normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])["snapshots_keep"] == 2
    sheet["snapshots"] = {"keep": 4}
    assert normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])["snapshots_keep"] == 4
    for bad, message in (({"keep": 10}, "snapshots.keep must be"), ({"keep": True}, "snapshots.keep must be"),
                         ([], "snapshots must be an object")):
        assert any(message in e for e in validate({**sheet, "snapshots": bad})), bad
    assert not any("snapshots" in e for e in validate(sheet))


def _baton_sheet(env_cfg):
    baton = {"commanders": ["aaaaa-aa"], "threshold": 1, "manages": "*", "hand_off": True}
    return {"version": 2, "name": "t", "environments": {"staging": {"network": "local", **env_cfg}},
            "sections": [{"name": "S", "stands": [{"name": "s1", "baton": baton, "canisters": [
                {"name": "s1-baton", "wasm": "b"}]}]}]}


def _baton_set_config(sheet):
    doc = normalize(sheet, "staging", deployer="2vxsx-fae", ids={}, uploads=[])
    calls = next(c for s in doc["sections"] for st in s["stands"] for c in st["canisters"])["config"]
    return [json.loads(c["arg"]) for c in calls if c["method"] == "set_config"][0]


def test_the_environment_decides_whether_batons_take_controller_grants():
    assert _baton_set_config(_baton_sheet({}))["controller_grants"] is False
    assert _baton_set_config(_baton_sheet({"controller_grants": True}))["controller_grants"] is True


def test_controller_grants_are_refused_in_production():
    from casals_cli.sheetv2 import validate

    def grant_errors(env, value):
        sheet = _baton_sheet({"controller_grants": value})
        sheet["environments"] = {env: {"network": "local", "controller_grants": value}}
        return [e for e in validate(sheet, env) if "controller_grants" in e]

    assert grant_errors("staging", True) == [] and grant_errors("production", False) == []
    assert grant_errors("production", True) == ["environments.production.controller_grants is not allowed in production"]
    assert grant_errors("staging", "yes") == ["environments.staging.controller_grants must be true or false"]


def test_create_tc_sets_the_deposit_a_new_canister_gets():
    from casals_cli.sheetv2 import validate

    TC = 10**12
    tmpl_quarter = {"name": "{stand}-quarter-{n}", "wasm": "w", "kind": "backend", "optional": True}
    baton = {"name": "{stand}-baton", "wasm": "b", "cycles": {"min_balance_tc": 5}}
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "cycles": {"min_balance_tc": 0.5, "backend": {"min_balance_tc": 0.25, "create_tc": 0.8}},
             "sections": [{"name": "Deployments", "arrangements": {"stand_template": {"canisters": [baton, tmpl_quarter]}},
                           "stands": []}]}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])
    tmpl = next(s for s in doc["sections"] if s["name"] == "Deployments")["template"]["canisters"]
    assert tmpl[1]["policy"] == {"min": TC // 4, "topup": TC // 4, "create": int(0.8 * TC)}
    assert "create" not in tmpl[0]["policy"]  # the baton's own block: the conductor's default deposit
    assert "create" not in doc["policy"]
    assert normalize({**sheet, "cycles": {"create_tc": 1}}, "local", deployer="2vxsx-fae", ids={},
                     uploads=[])["policy"] == {"create": TC}
    assert not any("create_tc" in e for e in validate(sheet))
    low = {**sheet, "cycles": {"backend": {"create_tc": 0.5}}}
    assert any("cycles.backend.create_tc must be at least 0.6" in e for e in validate(low))


def test_the_sheet_sets_what_a_stand_may_create_without_a_controller():
    from casals_cli.sheetv2 import validate

    tmpl = {"name_pattern": "*", "created_by": "aaaaa-aa", "canisters": [{"name": "{stand}-backend", "wasm": "w"}],
            "limits": {"stand_canisters": 20}}
    sheet = {"version": 2, "name": "t", "environments": {"local": {"network": "local"}},
             "limits": {"$comment": "ours", "stand_creations_per_day": 5},
             "sections": [{"name": "Deployments", "arrangements": {"stand_template": tmpl},
                           "stands": [{"name": "s1", "limits": {"stand_canisters": 3}, "canisters": []}]}]}
    doc = normalize(sheet, "local", deployer="2vxsx-fae", ids={}, uploads=[])
    sec = next(s for s in doc["sections"] if s["name"] == "Deployments")
    assert doc["limits"] == {"stand_creations_per_day": 5} and sec["limits"] == {"stand_canisters": 20}
    assert sec["stands"][0]["limits"] == {"stand_canisters": 3}
    assert normalize({**sheet, "limits": None}, "local", deployer="2vxsx-fae", ids={}, uploads=[])["limits"] == {}
    assert not any("limits" in e for e in validate(sheet))
    tmpl["limits"] = {"stand_cycles": 1}
    sheet["sections"][0]["stands"][0]["limits"] = {"stand_canisters": -1}
    errors = [e for e in validate({**sheet, "limits": []}) if "limit" in e]
    assert errors == ["limits must be an object",
                      "sections[0].arrangements.stand_template.limits.stand_cycles: unknown limit "
                      "(known: stand_canisters, stand_creations_per_day, canister_topups_per_day, "
                      "notification_addresses)",
                      "sections[0].stands[0].limits.stand_canisters must be a whole number from 0"]


def test_a_checksum_whose_code_is_public_opens_nothing_off_a_local_network():
    from casals_cli.access_code import is_published_code
    from casals_cli.sheetv2 import validate

    public = "sha256:0ee72a3fff6256024f93326689d0ac6e371020c41cfa925c30e4dfa63b4d9980"
    assert is_published_code(public) and is_published_code(public.upper().replace("SHA256", "sha256"))
    fresh = "sha256:" + "5" * 64
    for network, refused in (("ic", True), ("local", False)):
        sheet = {"version": 2, "name": "t", "environments": {"remote": {"network": network, "principals": {
                     "admin": public, "new": fresh}}},
                 "conductor": {"commanders": [{"principal": "$principal:admin", "permissions": "*"},
                                              {"principal": "$principal:new", "permissions": "*"},
                                              {"principal": public, "permissions": "*"}]},
                 "sections": []}
        errors = [e for e in validate(sheet, "remote") if "access-code checksum is of a code that is public" in e]
        assert [e.split(":")[0] for e in errors] == ([
            "environments.remote.principals.admin", "conductor.commanders[0].principal",
            "conductor.commanders[2].principal"] if refused else []), network
        assert all("casals code new" in e for e in errors)

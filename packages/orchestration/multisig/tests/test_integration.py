"""Integration tests for the Multisig canister on a local replica."""

import json
import re

import pytest

import os
import subprocess

from conftest import (
    CASALS_ROOT,
    MULTISIG_ROOT,
    build_multisig,
    call,
    create_detached,
    ensure_identity,
    icp,
    identity_principal,
    install_baton,
    install_multisig,
    parse_nat_output,
    replica,
)


# What icp prints when the committee's inspect_message turns an ingress call away: it takes propose, approve and
# reject from its signers, configure and set_public_read from its controllers, and nothing else from anyone else.
INGRESS_REFUSED = "canister_inspect_message explicitly refused message"


def _candid_int(record_text, field: str) -> int:
    """Read an int field out of raw candid record text (opt records stay unparsed)."""
    m = re.search(rf"\b{field}\s*=\s*([\d_]+)\s*:\s*int", str(record_text))
    assert m, f"no int field {field!r} in {record_text!r}"
    return int(m.group(1).replace("_", ""))


@pytest.fixture(scope="session")
def multisig_env(replica):
    deployer = identity_principal()
    multisig_id = install_multisig([deployer], threshold=1)
    baton_id = install_baton(multisig_id)
    return {
        "multisig_id": multisig_id,
        "baton_id": baton_id,
        "deployer": deployer,
    }


class TestMultisigThreshold:
    def test_single_signer_propose_executes(self, multisig_env):
        orch = ensure_identity("orch-msig-commander")
        proposal_id = parse_nat_output(call(
            multisig_env["multisig_id"],
            "propose",
            f'(variant {{ AddCommander = record {{ baton_id = principal "{multisig_env["baton_id"]}"; commander = principal "{orch}"; capabilities = vec {{ "propose:managed_upgrade" }} }} }}, null)',
        ))
        prop = call(multisig_env["multisig_id"], "get_proposal", f"({proposal_id} : nat)")
        commanders = call(multisig_env["baton_id"], "list_commanders")
        assert orch in [c["principal"] for c in commanders], f"proposal={prop!r}, commanders={commanders}"

    def test_custom_proposal_expiry(self, multisig_env):
        orch = ensure_identity("orch-msig-commander-expiry")
        proposal_id = parse_nat_output(call(
            multisig_env["multisig_id"],
            "propose",
            f'(variant {{ AddCommander = record {{ baton_id = principal "{multisig_env["baton_id"]}"; commander = principal "{orch}"; capabilities = vec {{ "propose:managed_upgrade" }} }} }}, opt (3600 : nat))',
        ))
        prop = call(multisig_env["multisig_id"], "get_proposal", f"({proposal_id} : nat)")
        delta = _candid_int(prop, "expires_at") - _candid_int(prop, "created_at")
        assert delta == 3600 * 1_000_000_000, f"proposal={prop!r}"

    def test_non_signer_cannot_propose(self, multisig_env):
        ensure_identity("orch-unprivileged-msig")
        with pytest.raises(RuntimeError, match=INGRESS_REFUSED):
            call(
                multisig_env["multisig_id"],
                "propose",
                f'(variant {{ AddCommander = record {{ baton_id = principal "{multisig_env["baton_id"]}"; commander = principal "aaaaa-aa"; capabilities = vec {{ "propose:managed_upgrade" }} }} }}, null)',
                identity="orch-unprivileged-msig",
            )


class TestMultisigPolicy:
    def test_set_policy_reaches_baton(self, multisig_env):
        orch = ensure_identity("orch-msig-policy")
        policy_json = json.dumps({
            "delegates": [{
                "principal": orch,
                "may_grant_capabilities": ["propose:managed_upgrade"],
            }],
        }).replace('"', '\\"')
        call(
            multisig_env["multisig_id"],
            "propose",
            f'(variant {{ SetPolicy = record {{ baton_id = principal "{multisig_env["baton_id"]}"; policy_json = "{policy_json}" }} }}, null)',
        )
        stored = call(multisig_env["baton_id"], "get_commander_policy")
        if isinstance(stored, str):
            parsed = json.loads(stored)
        else:
            parsed = stored
        assert parsed["delegates"][0]["principal"] == orch


class TestMultisigApplySheet:
    """Requires local replica — not run when port 8000 is owned elsewhere."""

    def test_apply_sheet_is_no_longer_taken(self, multisig_env):
        # The variant stays so that stored proposals load; propose refuses a new one and files nothing.
        ms = multisig_env["multisig_id"]
        before = _newest_proposal(ms)
        with pytest.raises(RuntimeError, match="ApplySheet is no longer supported"):
            call(
                ms,
                "propose",
                f'(variant {{ ApplySheet = record {{ casals_backend = principal "{multisig_env["baton_id"]}"; '
                f'plan_hash = "deadbeef"; confirm_destructive = false; max_items = 5 : nat }} }}, null)',
            )
        assert _newest_proposal(ms) == before


class TestMultisigCallCanister:
    """Requires local replica — not run when port 8000 is owned elsewhere."""

    def test_call_canister_proposal(self, multisig_env):
        target = multisig_env["baton_id"]
        # Candid text: the JSON's quotes must stay escaped inside the string.
        arg = '{\\"ping\\":true}'
        proposal_id = parse_nat_output(call(
            multisig_env["multisig_id"],
            "propose",
            f'(variant {{ CallCanister = record {{ canister = principal "{target}"; '
            f'method = "list_commanders"; arg_json = "{arg}" }} }}, null)',
        ))
        prop = icp([
            "canister", "call", multisig_env["multisig_id"], "get_proposal",
            f"({proposal_id} : nat)", "-n", "local",
        ]).stdout
        assert proposal_id >= 0
        assert "CallCanister" in prop, prop


class TestMultisigUpgradeSafety:
    def test_signers_survive_upgrade(self, multisig_env):
        signers_before = call(multisig_env["multisig_id"], "list_signers")
        wasm = build_multisig()
        icp([
            "canister", "install", multisig_env["multisig_id"],
            "--wasm", wasm, "--mode", "upgrade", "--args", "()",
            "-n", "local", "-y",
        ])
        signers_after = call(multisig_env["multisig_id"], "list_signers")
        assert str(signers_before) == str(signers_after)

    def test_a_1_7_multisig_keeps_its_proposals_and_events_and_pages_them(self, replica):
        import gzip
        import tempfile

        seed = os.path.join(CASALS_ROOT, "seed", "templates", "orchestration-multisig@1.7.0.wasm.gz")
        with tempfile.NamedTemporaryFile(suffix=".wasm", delete=False) as tmp, gzip.open(seed) as gz:
            tmp.write(gz.read())
        ms = create_detached()
        icp(["canister", "install", ms, "--wasm", tmp.name, "--mode", "install", "-n", "local", "-y"])
        call(ms, "configure", f'(vec {{ principal "{identity_principal()}" }} : vec principal, 1 : nat, 604800 : nat)')
        for _ in range(3):
            _propose(ms, f'variant {{ CallCanister = record {{ canister = principal "{ms}"; '
                         f'method = "set_public_read"; arg_json = "maybe" }} }}')
        events = icp(["canister", "call", ms, "list_events", "()", "--query", "-n", "local"]).stdout

        icp(["canister", "install", ms, "--wasm", build_multisig(), "--mode", "upgrade", "--args", "()",
             "-n", "local", "-y"])

        def page(method, args):
            out = icp(["canister", "call", ms, method, args, "--query", "-n", "local"]).stdout
            nxt = re.search(r"next = opt \(?([\d_]+)", out)
            return out, (int(nxt.group(1).replace("_", "")) if nxt else None)

        first, nxt = page("list_proposals_page", "(null, 2 : nat)")
        assert re.findall(r"\bid = ([\d_]+)", first) == ["2", "1"] and nxt == 1, first
        second, nxt = page("list_proposals_page", f"(opt ({nxt} : nat), 2 : nat)")
        assert re.findall(r"\bid = ([\d_]+)", second) == ["0"] and nxt is None, second
        assert _status(ms, 1) in ("executed", "failed")
        logged = events.count("kind =")
        assert icp(["canister", "call", ms, "list_events", "()", "--query", "-n", "local"]).stdout == events
        newest, nxt = page("list_events_page", "(null, 1 : nat)")
        assert newest.count("kind =") == 1 and nxt == logged - 1, newest
        assert "1.9.0" in icp(["canister", "call", ms, "version", "()", "--query", "-n", "local"]).stdout


def _status(multisig_id: str, proposal_id: int, identity=None) -> str:
    args = ["canister", "call", multisig_id, "get_proposal", f"({proposal_id} : nat)", "--query", "-n", "local"]
    if identity:
        args += ["--identity", identity]
    out = icp(args).stdout
    m = re.search(r"status = variant \{ (\w+) \}", out)
    assert m, out
    return m.group(1)


def _newest_proposal(multisig_id: str):
    """The newest proposal's id, None if there is none."""
    out = icp(["canister", "call", multisig_id, "list_proposals_page", "(null, 1 : nat)", "--query",
               "-n", "local"]).stdout
    ids = re.findall(r"\bid = ([\d_]+)", out)
    return int(ids[0].replace("_", "")) if ids else None


def _propose(multisig_id: str, action: str, identity=None) -> int:
    return parse_nat_output(call(multisig_id, "propose", f"({action}, null)", identity=identity))


def _fresh_multisig(signers: list[str], threshold: int) -> str:
    """A multisig with its own signer set (the session one has a single signer)."""
    return install_multisig(signers, threshold=threshold)


def _ping_action(target: str) -> str:
    # CallCanister sends one text argument and accepts any text reply; Basilisk
    # refuses extra arguments, so the method must take exactly one text.
    return (f'variant {{ CallCanister = record {{ canister = principal "{target}"; '
            f'method = "get_action"; arg_json = "ping" }} }}')


def _controllers(canister_id: str) -> set[str]:
    out = icp(["canister", "status", canister_id, "-n", "local"]).stdout
    # icp >= 1.5 prints one "controller: <principal>" line each; older
    # versions list them comma-separated on the "Controllers:" line.
    each = re.findall(r"^\s*controller:\s*(\S+)\s*$", out, flags=re.M)
    if each:
        return set(each)
    line = next(row for row in out.splitlines() if "Controllers:" in row)
    return {p.strip() for p in line.split("Controllers:", 1)[1].split(",") if p.strip()}


class TestMultisigHardening:
    def test_configure_needs_a_controller(self, replica):
        # An outsider's ingress call is turned away before configure runs. configure checks its caller again for
        # calls from canisters, which are not inspected; no test covers that yet.
        cid = create_detached()
        icp(["canister", "install", cid, "--wasm", build_multisig(), "--mode", "install", "-n", "local", "-y"])
        outsider = ensure_identity("orch-msig-outsider")
        with pytest.raises(RuntimeError, match=INGRESS_REFUSED):
            call(cid, "configure", f'(vec {{ principal "{outsider}" }} : vec principal, 1 : nat, 604800 : nat)',
                 identity="orch-msig-outsider")
        me = identity_principal()
        res = call(cid, "configure", f'(vec {{ principal "{me}" }} : vec principal, 1 : nat, 604800 : nat)')
        assert "ok" in str(res) and "err" not in str(res), res  # the outsider configured nothing

    def test_duplicate_signers_are_refused(self, replica):
        cid = create_detached()
        icp(["canister", "install", cid, "--wasm", build_multisig(), "--mode", "install", "-n", "local", "-y"])
        me = identity_principal()
        res = call(cid, "configure", f'(vec {{ principal "{me}"; principal "{me}" }} : vec principal, 1 : nat, 604800 : nat)')
        assert "duplicate signer" in str(res), res

    def test_concurrent_approvals_execute_once(self, multisig_env):
        b = ensure_identity("orch-msig-b")
        c = ensure_identity("orch-msig-c")
        ms = _fresh_multisig([multisig_env["deployer"], b, c], threshold=2)
        pid = _propose(ms, _ping_action(multisig_env["baton_id"]))
        assert _status(ms, pid) == "pending"
        procs = [
            subprocess.Popen(
                ["icp", "canister", "call", ms, "approve", f"({pid} : nat)", "--identity", who, "-n", "local"],
                cwd=CASALS_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for who in ("orch-msig-b", "orch-msig-c")
        ]
        outs = [p.communicate(timeout=300)[0] for p in procs]
        assert sum("not pending" in o for o in outs) == 1, outs
        assert _status(ms, pid) == "executed"
        events = icp(["canister", "call", ms, "list_events", "()", "--query", "-n", "local"]).stdout
        assert events.count(f'detail = "proposal {pid}"') == 1, events

    def test_a_removed_signers_approval_stops_counting(self, multisig_env):
        b = ensure_identity("orch-msig-b")
        c = ensure_identity("orch-msig-c")
        ms = _fresh_multisig([multisig_env["deployer"], b, c], threshold=2)
        pid = _propose(ms, _ping_action(multisig_env["baton_id"]), identity="orch-msig-b")
        drop_b = _propose(ms, f'variant {{ ManageSigners = record {{ add = vec {{}}; remove = vec {{ principal "{b}" }}; new_threshold = null }} }}')
        call(ms, "approve", f"({drop_b} : nat)", identity="orch-msig-c")
        assert _status(ms, drop_b) == "executed"
        call(ms, "approve", f"({pid} : nat)", identity="orch-msig-c")
        assert _status(ms, pid) == "pending", "b's approval must not count once b is no longer a signer"

    def test_proposals_are_private_until_public_read(self, multisig_env):
        ms = multisig_env["multisig_id"]
        _propose(ms, _ping_action(multisig_env["baton_id"]))
        ensure_identity("orch-msig-outsider")
        with pytest.raises(RuntimeError, match="unauthorized"):
            icp(["canister", "call", ms, "list_proposals", "()", "--query", "--identity", "orch-msig-outsider", "-n", "local"])
        # set_public_read checks its caller again for calls from canisters, which are not inspected; no test covers
        # that yet.
        with pytest.raises(RuntimeError, match=INGRESS_REFUSED):
            call(ms, "set_public_read", "true", identity="orch-msig-outsider")
        with pytest.raises(RuntimeError, match="unauthorized"):
            icp(["canister", "call", ms, "list_proposals", "()", "--query", "--identity", "orch-msig-outsider", "-n", "local"])
        assert call(ms, "set_public_read", "true").get("ok") is True
        try:
            out = icp(["canister", "call", ms, "list_proposals", "()", "--query", "--identity", "orch-msig-outsider", "-n", "local"]).stdout
            assert "CallCanister" in out
        finally:
            assert call(ms, "set_public_read", "false").get("ok") is True

    def test_baton_refusal_fails_the_proposal(self, multisig_env):
        ms = multisig_env["multisig_id"]
        pid = _propose(ms, f'variant {{ AddCommander = record {{ baton_id = principal "{multisig_env["baton_id"]}"; '
                           f'commander = principal "{multisig_env["deployer"]}"; capabilities = vec {{ "no:such-capability" }} }} }}')
        assert _status(ms, pid) == "failed"

    def test_update_baton_settings_adds_and_removes(self, multisig_env):
        ms, baton = multisig_env["multisig_id"], multisig_env["baton_id"]
        icp(["canister", "settings", "update", baton, "--add-controller", ms, "-n", "local", "-f"])
        extra = ensure_identity("orch-msig-extra-controller")
        before = _controllers(baton)

        def update(add, remove):
            vec = lambda ps: "; ".join(f'principal "{p}"' for p in ps)  # noqa: E731
            return _propose(ms, f'variant {{ UpdateBatonSettings = record {{ baton_id = principal "{baton}"; '
                                f'add_controllers = vec {{ {vec(add)} }}; remove_controllers = vec {{ {vec(remove)} }} }} }}')

        assert _status(ms, update([extra], [])) == "executed"
        assert _controllers(baton) == before | {extra}
        assert _status(ms, update([], [extra])) == "executed"
        assert _controllers(baton) == before
        assert _status(ms, update([], sorted(before))) == "failed"
        assert _controllers(baton) == before

    def test_only_a_controller_may_sweep(self, replica):
        build_multisig()
        sweeper = os.path.join(MULTISIG_ROOT, ".icp", "cache", "artifacts", "sweeper")
        cid = create_detached()
        icp(["canister", "install", cid, "--wasm", sweeper, "--mode", "install", "-n", "local", "-y"])
        ensure_identity("orch-msig-outsider")
        with pytest.raises(RuntimeError, match="only a controller"):
            icp(["canister", "call", cid, "sweep", f'(principal "{cid}", 1 : nat)',
                 "--identity", "orch-msig-outsider", "-n", "local"])

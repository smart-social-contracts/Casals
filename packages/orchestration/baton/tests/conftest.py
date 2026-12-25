"""Shared integration-test helpers for Baton + Multisig."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import pytest

BATON_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CASALS_ROOT = os.path.abspath(os.path.join(BATON_ROOT, "..", "..", ".."))
MULTISIG_ROOT = os.path.abspath(os.path.join(BATON_ROOT, "..", "multisig"))
WASM_STORE_TEMPLATE = os.path.join(CASALS_ROOT, "seed", "templates", "certified-assets@0.3.0.wasm.gz")
FIXTURES = os.path.join(BATON_ROOT, "tests", "fixtures")
MANAGED_V1 = os.path.join(FIXTURES, "managed_canister", ".icp", "cache", "artifacts", "managed_canister")
MANAGED_V2 = os.path.join(FIXTURES, "managed_canister_v2", ".icp", "cache", "artifacts", "managed_canister_v2")
REGISTRY_NS = "baton-tests"
REGISTRY_V1_PATH = "managed_v1.wasm"
REGISTRY_V2_PATH = "managed_v2.wasm"


# The deployer identity for calls that name none. Defaults to icp's default
# identity; set this on workstations whose default is a hardware (HSM) key so
# the suite signs with a plaintext local identity instead.
DEFAULT_IDENTITY = os.environ.get("CASALS_TEST_IDENTITY") or None


def icp(args, cwd=CASALS_ROOT, check=True, timeout=300, identity=None):
    cmd = ["icp"] + args
    # Only subcommands that sign take --identity (`identity`, `build`, `network`
    # do not); everything else runs as the given (or default test) identity.
    if args and args[0] not in ("identity", "build", "network"):
        identity = identity or DEFAULT_IDENTITY
        if identity and "--identity" not in args:
            cmd.extend(["--identity", identity])
    result = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"icp {' '.join(args)} failed:\nstdout: {result.stdout[-1200:]}\nstderr: {result.stderr[-1200:]}"
        )
    return result


def candid_text(s: str) -> str:
    escaped = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'("{escaped}")'


_CANDID_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "'": "'"}


def candid_unescape(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _CANDID_ESCAPES:
            out.append(_CANDID_ESCAPES[s[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_nat_output(res) -> int:
    if isinstance(res, int):
        return res
    text = str(res).strip()
    m = re.search(r"\((\d+)\s*:?\s*nat\)", text)
    if m:
        return int(m.group(1))
    if text.isdigit():
        return int(text)
    raise AssertionError(f"expected nat, got {res!r}")


def parse_icp_output(output: str):
    text = output.strip()
    first = text.find('"')
    last = text.rfind('"')
    if first != -1 and last > first:
        inner = candid_unescape(text[first + 1:last])
        try:
            return json.loads(inner)
        except Exception:
            return inner
    if text.startswith("(") and "variant" not in text and "record" not in text:
        try:
            return json.loads(text.strip("()").strip())
        except Exception:
            pass
    return text


INGRESS_REFUSED = "Canister rejected the message"


def refused(canister: str, method: str, arg=None, identity=None, *, error: str):
    """Whether ``identity`` is refused ``method`` in one of exactly two ways: the Baton turns the call away at ingress
    (inspect_message, for whoever its methods do not answer; icp-cli sends even a query as an update when the canister
    has no Candid interface), or the method itself replies {ok: false} with ``error`` in its error."""
    try:
        res = call(canister, method, arg, identity=identity)
    except RuntimeError as e:
        return INGRESS_REFUSED in str(e)
    return isinstance(res, dict) and res.get("ok") is False and bool(error) and error in res.get("error", "")


def query_refused(canister: str, method: str, arg=None, identity=None, *, error: str):
    """Whether the query ``method`` itself answers ``identity`` with {ok: false} and ``error`` in its error. Sent as a
    query, as a reader's agent sends it: a query is not inspected at ingress, so the method's own check answers."""
    res = call(canister, method, arg, identity=identity, query=True)
    return isinstance(res, dict) and res.get("ok") is False and bool(error) and error in res.get("error", "")


def call(canister: str, method: str, arg=None, cwd=CASALS_ROOT, identity=None, query=False):
    cmd = ["canister", "call", canister, method]
    args_file = None
    if arg is not None:
        if isinstance(arg, str) and arg.strip().startswith("("):
            candid_arg = arg.strip()
        else:
            candid_arg = candid_text(arg)
        if len(candid_arg) > 100_000:
            fd, args_file = tempfile.mkstemp(suffix=".did", text=True)
            os.write(fd, candid_arg.encode())
            os.close(fd)
            cmd.extend(["--args-file", args_file])
        else:
            cmd.append(candid_arg)
    else:
        cmd.append("()")
    if identity:
        cmd.extend(["--identity", identity])
    if query:
        cmd.append("--query")
    cmd.extend(["-n", "local"])
    try:
        return parse_icp_output(icp(cmd, cwd=cwd).stdout)
    finally:
        if args_file:
            os.unlink(args_file)


def identity_principal(identity=None) -> str:
    args = ["identity", "principal"]
    identity = identity or DEFAULT_IDENTITY
    if identity:
        args.extend(["--identity", identity])
    out = icp(args).stdout.strip()
    return out.split()[-1]


def ensure_identity(name: str) -> str:
    """Create a plaintext identity if missing; return its principal."""
    icp(["identity", "new", name, "--storage", "plaintext"], check=False)
    return identity_principal(name)


def build_baton():
    env = os.environ.copy()
    env["CANISTER_CANDID_PATH"] = os.path.join(BATON_ROOT, "baton.did")
    r = subprocess.run(
        ["python3", "-m", "basilisk", "baton", "src/main.py"],
        cwd=BATON_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        env=env,
    )
    if r.returncode != 0:
        pytest.fail(f"basilisk build failed:\n{r.stderr[-1200:]}")
    return os.path.join(BATON_ROOT, ".basilisk", "baton", "baton.wasm")


def install_wasm_store() -> str:
    """Deploy a casals-store store (stock certified-assets) on the local replica."""
    import gzip

    with open(WASM_STORE_TEMPLATE, "rb") as f:
        wasm = gzip.decompress(f.read())
    tmp = tempfile.NamedTemporaryFile(prefix="casals-store-", suffix=".wasm", delete=False)
    tmp.write(wasm)
    tmp.close()
    cid = create_detached()
    try:
        icp(["canister", "install", cid, "--wasm", tmp.name, "--mode", "install", "-n", "local", "-y"])
    finally:
        os.unlink(tmp.name)
    return cid


def upload_store_file(store_id: str, namespace: str, path: str, file_path: str) -> str:
    """Put a file into the store at /<namespace>/<path> through the batch API
    (Casals' CLI client); return its sha256 hex."""
    sys.path.insert(0, CASALS_ROOT)
    from casals_cli import wasm_store as _ws
    from casals_cli.ic import IcClient

    with open(file_path, "rb") as f:
        data = f.read()
    sha = hashlib.sha256(data).hexdigest()
    _ws.upload_bytes(IcClient(env="local", identity=DEFAULT_IDENTITY, project_root=CASALS_ROOT), store_id, namespace, path, data, sha, "application/wasm")
    return sha


def build_multisig():
    env = os.environ.copy()
    env["PATH"] = f"{subprocess.check_output(['npm', 'config', 'get', 'prefix'], text=True).strip()}/bin:" + env.get("PATH", "")
    subprocess.run(["mops", "install"], cwd=MULTISIG_ROOT, check=True, capture_output=True, timeout=120)
    icp(["build", "sweeper"], cwd=MULTISIG_ROOT)
    embed = os.path.join(MULTISIG_ROOT, "scripts", "embed_sweeper_wasm.py")
    subprocess.run([sys.executable, embed], cwd=MULTISIG_ROOT, check=True, timeout=30)
    icp(["build", "multisig"], cwd=MULTISIG_ROOT)
    path = os.path.join(MULTISIG_ROOT, ".icp", "cache", "artifacts", "multisig")
    if not os.path.exists(path):
        pytest.fail(f"multisig artifact not found at {path}")
    return path


def build_managed_wasms():
    env = os.environ.copy()
    if shutil.which("mops"):
        env["PATH"] = f"{subprocess.check_output(['npm', 'config', 'get', 'prefix'], text=True).strip()}/bin:" + env.get("PATH", "")
    for d in ("managed_canister", "managed_canister_v2"):
        root = os.path.join(FIXTURES, d)
        artifact = MANAGED_V1 if d == "managed_canister" else MANAGED_V2
        if os.path.exists(artifact):
            continue
        if not shutil.which("mops"):
            pytest.fail(f"missing fixture wasm {artifact} and mops is not installed")
        subprocess.run(["mops", "install"], cwd=root, check=True, capture_output=True, timeout=120)
        icp(["build", d if d != "managed_canister_v2" else "managed_canister_v2"], cwd=root)
    assert os.path.exists(MANAGED_V1), MANAGED_V1
    assert os.path.exists(MANAGED_V2), MANAGED_V2
    return MANAGED_V1, MANAGED_V2


def create_detached() -> str:
    out = icp(["canister", "create", "--detached", "-n", "local"]).stdout
    m = re.search(r"ID\s+([a-z0-9-]+)", out)
    if not m:
        raise RuntimeError(f"could not parse canister id: {out!r}")
    return m.group(1)


def install_baton(top_commander: str, test_hooks: bool = True) -> str:
    wasm = build_baton()
    cid = create_detached()
    hooks = "; test_hooks = opt true" if test_hooks else ""
    init_arg = f'(record {{ top_commander = principal "{top_commander}"{hooks} }})'
    icp(["canister", "install", cid, "--wasm", wasm, "--mode", "install", "--args", init_arg, "-n", "local", "-y"])
    return cid


def install_multisig(signers: list[str], threshold: int = 1) -> str:
    wasm = build_multisig()
    cid = create_detached()
    icp(["canister", "install", cid, "--wasm", wasm, "--mode", "install", "-n", "local", "-y"])
    signer_vec = "; ".join(f'principal "{s}"' for s in signers)
    res = call(cid, "configure", f"(vec {{ {signer_vec} }} : vec principal, {threshold} : nat, 604800 : nat)")
    if (isinstance(res, dict) and "err" in res) or "variant{err=" in "".join(str(res).split()):
        raise AssertionError(f"configure failed: {res}")
    return cid


def module_hash(canister_id: str) -> str:
    out = icp(["canister", "status", canister_id, "-n", "local"], check=False).stdout
    m = re.search(r"Module hash:\s*0x([0-9a-fA-F]+)", out)
    return m.group(1).lower() if m else ""


def wasm_file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def read_wasm_hex(path: str) -> str:
    with open(path, "rb") as f:
        return f.read().hex()


def setup_managed_canister(baton_id: str, wasm_path: str) -> tuple[str, str]:
    """Create a canister, install wasm, give the baton control, register it.

    The deployer is intentionally KEPT as a co-controller. The pipeline only
    requires the baton to *be* a controller, not the sole one, and the IC
    rejects `canister status` from non-controllers (IC0542) — so dropping the
    deployer here would make ``module_hash`` return '' and every
    upgrade-verification assertion compare against an empty string.
    """
    cid = create_detached()
    icp(["canister", "install", cid, "--wasm", wasm_path, "--mode", "install", "-n", "local", "-y"])
    icp(["canister", "settings", "update", cid, "--add-controller", baton_id, "-n", "local", "-f"])
    icp(["canister", "start", cid, "-n", "local", "-y"], check=False)
    mh = module_hash(cid)
    ok(call(baton_id, "add_managed_canister", cid))
    return cid, mh


def ok(res):
    assert isinstance(res, dict), res
    assert res.get("ok") is True, res
    return res


def ensure_replica():
    r = icp(["network", "ping", "local"], check=False)
    if r.returncode != 0:
        icp(["network", "start", "-d"], check=False)
        deadline = time.time() + 120
        while time.time() < deadline:
            if icp(["network", "ping", "local"], check=False).returncode == 0:
                break
            time.sleep(2)


@pytest.fixture(scope="session")
def replica():
    ensure_replica()
    build_managed_wasms()
    yield


@pytest.fixture(scope="session")
def deploy_principal(replica):
    return identity_principal()


@pytest.fixture(scope="session")
def registry_env(replica):
    """casals-store store with test fixture WASMs uploaded."""
    registry_id = install_wasm_store()
    v1_hash = upload_store_file(registry_id, REGISTRY_NS, REGISTRY_V1_PATH, MANAGED_V1)
    v2_hash = upload_store_file(registry_id, REGISTRY_NS, REGISTRY_V2_PATH, MANAGED_V2)
    return {
        "registry_id": registry_id,
        "namespace": REGISTRY_NS,
        "v1_path": REGISTRY_V1_PATH,
        "v2_path": REGISTRY_V2_PATH,
        "v1_hash": v1_hash,
        "v2_hash": v2_hash,
    }


@pytest.fixture(scope="session")
def baton_env(replica, deploy_principal, registry_env):
    """Baton with deploy principal as top commander, test-friendly config."""
    baton_id = install_baton(deploy_principal)
    ok(call(baton_id, "set_config", json.dumps({
        "bake_window_seconds": 0,
        "install_cycles_buffer": 1_000_000_000,
        "wasm_store_canister_id": registry_env["registry_id"],
    })))
    # The top commander gets no approval bypass (approval_policy.is_approval_eligible):
    # like a sheet's `baton.commanders: ["$self", ...]`, the deployer is registered
    # as a weight-1 voter so the 1-of default policy passes on its own approval.
    ok(call(baton_id, "add_commander", json.dumps({
        "principal": deploy_principal,
        "capabilities": ["propose:managed_upgrade", "submit_approval:managed_upgrade"],
    })))
    approver = "approver-principal-001"
    ok(call(baton_id, "add_commander", json.dumps({
        "principal": approver,
        "capabilities": ["propose:managed_upgrade", "submit_approval:managed_upgrade"],
    })))
    return {
        "baton_id": baton_id,
        "approver": approver,
        "deployer": deploy_principal,
        "v1_wasm": MANAGED_V1,
        "v2_wasm": MANAGED_V2,
        **registry_env,
    }


def propose_upgrade(baton_id, canisters_hashes_targets, registry_env=None, smoke_test=None):
    """canisters_hashes_targets: list of (cid, pre_hash, post_hash)."""
    if registry_env is None:
        raise ValueError("registry_env is required")
    affected = [c[0] for c in canisters_hashes_targets]
    targets = []
    for cid, pre, post in canisters_hashes_targets:
        target = {
            "canister_id": cid,
            "expected_module_hash": pre,
            "wasm_hash": post,
            "registry_namespace": registry_env["namespace"],
            "registry_path": registry_env["v2_path"],
            "upgrade_args_hex": "",
        }
        if smoke_test is not None:
            target["smoke_test"] = smoke_test
        targets.append(target)
    action_id = f"upgrade-{affected[0][:8]}-{uuid.uuid4().hex[:8]}"
    ok(call(baton_id, "propose_managed_upgrade", json.dumps({
        "action_id": action_id,
        "affected_canisters": affected,
        "payload": {"targets": targets},
    })))
    ok(call(baton_id, "submit_approval", action_id))
    return action_id


def run_execute(baton_id, action_id):
    return call(baton_id, "execute_action", action_id)


def finish_action(baton_id, action_id):
    """Run execute until COMPLETE (one pipeline phase per call)."""
    for _ in range(60):
        res = run_execute(baton_id, action_id)
        if isinstance(res, dict) and res.get("status") == "COMPLETE":
            return res
        if isinstance(res, dict) and res.get("ok") is False and "already in progress" not in res.get("error", ""):
            if res.get("status") == "COMPLETE":
                return res
        time.sleep(0.3)
    action = call(baton_id, "get_action", action_id)
    if isinstance(action, str):
        action = json.loads(action)
    pytest.fail(f"action did not complete: {action}")

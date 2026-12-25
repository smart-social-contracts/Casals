"""A scratch operator for the CLI's `up`: a sheet with local sources, RecordingIc and FakeAssetStore (no network)."""

import hashlib
import json
import os
import tempfile

CONDUCTOR = b"\0asm\x01\0\0\0CONDUCTOR"
WASMS = {"backend.wasm": CONDUCTOR, "store.wasm": b"\0asm\x01\0\0\0STORE", "hello.wasm": b"\0asm\x01\0\0\0HELLO"}


def operator(tmp_path, monkeypatch) -> str:
    """A sheet folder under ``tmp_path``, with its own CASALS_HOME and temp folder."""
    root = tmp_path / "sheet"
    (root / "ui").mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "tmp").mkdir()
    monkeypatch.setenv("CASALS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    for name, body in WASMS.items():
        (root / name).write_bytes(body)
    (root / "ui" / "index.html").write_text("<html>ui</html>")
    return str(root)


def sheet() -> dict:
    return {
        "version": 2, "name": "scratch",
        "environments": {"local": {"network": "local", "principals": {"operator": "$deployer"},
                                   "cycles": {"min_balance_tc": 0.5, "budget_tc": 100}}},
        "conductor": {
            "backend": {"wasm": "casals-backend", "kind": "backend", "mode": "managed", "controllers": ["$deployer"]},
            "frontend": {"wasm": "casals-frontend", "kind": "frontend", "mode": "managed", "content": "frontend/ui",
                         "controllers": ["$self", "$deployer"]},
            "store": {"wasm": "certified-assets@0.3.0", "kind": "frontend", "mode": "managed",
                      "controllers": ["$self", "$deployer"]},
            "commanders": [{"principal": "$deployer", "permissions": "*"}]},
        "registry": {
            "wasms": [{"family": "casals-backend", "version": "main", "source": "local:backend.wasm",
                       "sha256": hashlib.sha256(CONDUCTOR).hexdigest()},
                      {"family": "certified-assets", "version": "0.3.0", "source": "local:store.wasm"},
                      {"family": "hello", "version": "1.0.0", "source": "local:hello.wasm"}],
            "bundles": [{"path": "frontend/ui", "source": "local:ui"}]},
        "sections": [{"name": "App", "stands": [{"name": "Hello", "canisters": [
            {"name": "hello-backend", "mode": "managed", "kind": "backend", "wasm": "hello@1.0.0",
             "controllers": ["$self"]}]}]}],
        "cycles": {"min_balance_tc": 0.5, "conductor_min_balance_tc": 2.0},
    }


def chain(root: str):
    """A RecordingIc whose new conductor answers orchestra_up and orchestra_get, and its store."""
    from casals_cli.ic import RecordingIc
    from casals_cli.wasm_store import FakeAssetStore

    ic = RecordingIc(env="local", project_root=root)
    store = FakeAssetStore()
    ic.candid.update(store.handlers())
    ic.cycles["__deployer__"] = 10**15
    ic.updates[("new-canister-001", "orchestra_up")] = {"ok": True, "plan": []}
    ic.queries[("new-canister-001", "orchestra_get")] = {"ok": True, "canisters": [], "built_at": 1}
    return ic, store


def write(root: str, doc: dict) -> str:
    path = os.path.join(root, "casals.json")
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
    return path

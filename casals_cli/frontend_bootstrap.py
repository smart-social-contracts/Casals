"""Asset-canister frontend bootstrap via a per-orchestra icp project."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import urllib.parse

from casals_cli.sheetv2 import CONDUCTOR_NAMES

from casals_cli.bindings import bindings_dir
from casals_cli.bundle import refuse_links
from casals_cli.util import child_env, own_checkout
from casals_cli.multisig import ensure_control

ASSET_CANISTERS = {
    "frontend": {
        "icp_name": "casals_frontend",
        "conductor_name": CONDUCTOR_NAMES["frontend"],
        "backend": ("casals_backend", CONDUCTOR_NAMES["backend"]),
        "dist_rel": "dist",
        "build_cmd": (
            ["npm", "--prefix", "frontend", "ci"],
            ["npm", "--prefix", "frontend", "run", "build"],
        ),
    },
}

def icp_project_dir(sheet_name: str, env: str) -> str:
    safe = sheet_name.replace("/", "_")
    return os.path.join(bindings_dir(), "projects", f"{safe}.{env}")


def dir_content_hash(path: str) -> str:
    """SHA-256 over relative paths + file bytes (sorted for stability)."""
    if not os.path.isdir(path):
        raise FileNotFoundError(f"asset directory not found: {path}")
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            fp = os.path.join(root, name)
            rel = os.path.relpath(fp, path).replace(os.sep, "/")
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            with open(fp, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
    return digest.hexdigest()


def ensure_asset_build(key: str, project_root: str, progress=None) -> str:
    """Build frontend assets if missing; return absolute dist path. Only in the Casals checkout this CLI runs from:
    elsewhere the folder's own dist or build would be taken for the conductor's UI."""
    if not own_checkout(project_root):
        raise RuntimeError(f"the sheet names no bundle for the conductor's UI (conductor.frontend.content and its "
                           f"registry.bundles row), and the UI is built or taken from disk only in the Casals checkout "
                           f"this CLI runs from, not in {project_root}: name the release's UI bundle")
    spec = ASSET_CANISTERS[key]
    dist_path = os.path.join(project_root, spec["dist_rel"])
    if os.path.isdir(dist_path) and os.listdir(dist_path):
        return os.path.abspath(dist_path)
    if progress:
        progress(f"  building {spec['dist_rel']}…")
    for cmd in spec["build_cmd"]:
        result = subprocess.run(cmd, cwd=project_root, capture_output=True, text=True, timeout=900, env=child_env())
        if result.returncode != 0:
            raise RuntimeError(
                f"{' '.join(cmd)} failed:\nstdout: {result.stdout[-800:]}\nstderr: {result.stderr[-800:]}"
            )
    if not os.path.isdir(dist_path):
        raise FileNotFoundError(f"expected build output at {dist_path}")
    return os.path.abspath(dist_path)


LOCAL_ORIGINS = ("http://localhost:*", "http://127.0.0.1:*", "http://*.localhost:*")
_CSP_HEADER = re.compile(r'("Content-Security-Policy"\s*:\s*")([^"]*)(")')


def with_local_origins(policy_text: str) -> str:
    """The `.ic-assets.json5` text with the local replica's origins added to
    connect-src and img-src. The shipped policy has none; only a deploy to a
    local network gets them."""
    def widen(csp: str) -> str:
        out = []
        for directive in (d.strip() for d in csp.split(";")):
            if not directive:
                continue
            parts = directive.split()
            if parts[0] in ("connect-src", "img-src"):
                parts += [o for o in LOCAL_ORIGINS if o not in parts]
            out.append(" ".join(parts))
        return "; ".join(out) + ";"

    return _CSP_HEADER.sub(lambda m: m.group(1) + widen(m.group(2)) + m.group(3), policy_text)


def _is_local_network(network_url: str) -> bool:
    host = urllib.parse.urlparse(network_url or "").hostname or ""
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def write_icp_project(
    project_dir: str, casals_dist: str, env: str, network_url: str, conductor_ids: dict[str, str]
) -> None:
    """Write icp.yaml for the Casals UI asset canister (no build steps).

    The project declares environment ``env`` as *connected* to ``network_url`` so
    `icp deploy` talks to the same replica/mainnet the rest of `casals up` uses.
    The asset sync plugin only accepts relative, symlink-free dirs, so the dist
    is copied into the project directory. The UI finds its backend through the
    `ic_env` cookie, which the asset canister builds at install time from the
    `PUBLIC_CANISTER_ID:*` environment variables declared here.
    """
    os.makedirs(project_dir, exist_ok=True)
    for sub in ("cache", "data"):  # icp-cli `link --force` fails if these are missing
        os.makedirs(os.path.join(project_dir, ".icp", sub, "mappings"), exist_ok=True)
    dists = {"casals_frontend": casals_dist}
    for icp_name, target in dists.items():
        dest = os.path.join(project_dir, f"{icp_name}_dist")
        shutil.rmtree(dest, ignore_errors=True)
        refuse_links(target)
        shutil.copytree(target, dest, symlinks=True)
        refuse_links(dest)
        policy = os.path.join(dest, ".ic-assets.json5")
        if _is_local_network(network_url) and os.path.isfile(policy):
            with open(policy, encoding="utf-8") as f:
                text = f.read()
            with open(policy, "w", encoding="utf-8") as f:
                f.write(with_local_origins(text))
    root_key = "mainnet" if env in ("ic", "production") or "icp0.io" in (network_url or "") else "fetch"
    settings = ""
    canisters = ""
    for spec in ASSET_CANISTERS.values():
        if spec["icp_name"] not in dists:
            continue
        icp_backend, conductor_backend = spec["backend"]
        backend_id = conductor_ids.get(conductor_backend, "")
        if backend_id:
            settings += f"""      {spec["icp_name"]}:
        environment_variables:
          "PUBLIC_CANISTER_ID:{icp_backend}": {backend_id}
"""
        canisters += f"""
  - name: {spec["icp_name"]}
    recipe:
      type: "@dfinity/asset-canister@v2.2.0"
      sha256: 81fa060e6f2059660e57f05c60cd0e18033a51908441db969932657294218ea8
      configuration:
        dir: {spec["icp_name"]}_dist
"""
    content = f"""# Generated by casals up — private icp project for one orchestra
networks:
  - name: {env}
    mode: connected
    url: {network_url}
    root-key: {root_key}

environments:
  - name: {env}
    network: {env}
    settings:
{settings}
canisters:{canisters}"""
    path = os.path.join(project_dir, "icp.yaml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def asset_bootstrap_controllers(deployer: str, backend_id: str = "") -> list[str]:
    """Controllers for a conductor asset canister right after bootstrap.

    The deployer must be able to finish the install. The conductor must also
    be a controller, or ``sync_assets`` is planned as a multisig item the CLI
    never applies, and the controller hand-off waits behind it forever.
    """
    out = [deployer]
    backend_id = (backend_id or "").strip()
    if backend_id and backend_id not in out:
        out.append(backend_id)
    return out


def bootstrap_asset_canister(
    ic,
    bindings,
    *,
    key: str,
    project_dir: str,
    dist_path: str,
    deployer: str,
    multisig_id: str = "",
    progress=None,
) -> None:
    """Link detached id → deploy asset wasm + sync; idempotent on unchanged dist."""
    spec = ASSET_CANISTERS[key]
    icp_name = spec["icp_name"]
    conductor_name = spec["conductor_name"]
    dist_hash = dir_content_hash(dist_path)
    stored_dist_hash = bindings.asset_dist_hashes.get(icp_name, "")
    existing_id = bindings.conductor.get(conductor_name, "")
    stored_module_hash = bindings.conductor_module_hashes.get(conductor_name, "")

    live_hash = ic.read_module_hash(existing_id) if existing_id else None
    if existing_id and live_hash is None and not ic.canister_exists(existing_id):
        if progress:
            progress(f"  {conductor_name}: {existing_id} is not on this network; creating anew")
        existing_id = ""
    has_live_module = live_hash is not None

    if existing_id and has_live_module and stored_module_hash:
        if live_hash.lower() != stored_module_hash.lower():
            if progress:
                progress(f"  {conductor_name}: module hash drift, redeploying assets")
            ensure_control(ic, existing_id, deployer, multisig_id)
            ic.icp_project(project_dir, ["canister", "link", icp_name, existing_id, "--force"])
            ic.icp_project(
                project_dir,
                ["deploy", icp_name, "--no-create", "--mode", "upgrade", "-y"],
                timeout=900,
            )
            live_hash = ic.read_module_hash(existing_id)
            if live_hash:
                bindings.conductor_module_hashes[conductor_name] = live_hash
            bindings.asset_dist_hashes[icp_name] = dist_hash
            bindings.save()
            return
        elif dist_hash == stored_dist_hash:
            if progress:
                progress(f"  {conductor_name}: {existing_id} (skip — dist unchanged)")
            return
        else:
            if progress:
                progress(f"  {conductor_name}: syncing assets (dist changed)")
            ensure_control(ic, existing_id, deployer, multisig_id)
            ic.icp_project(project_dir, ["sync", icp_name], timeout=900)
            bindings.asset_dist_hashes[icp_name] = dist_hash
            bindings.save()
            return

    if existing_id and has_live_module and not stored_module_hash:
        bindings.conductor_module_hashes[conductor_name] = live_hash or ""
        if dist_hash != stored_dist_hash:
            if progress:
                progress(f"  {conductor_name}: syncing assets (dist changed)")
            ensure_control(ic, existing_id, deployer, multisig_id)
            ic.icp_project(project_dir, ["sync", icp_name], timeout=900)
        elif progress:
            progress(f"  {conductor_name}: {existing_id} (recorded module hash)")
        bindings.asset_dist_hashes[icp_name] = dist_hash
        bindings.save()
        return

    if progress:
        progress(f"  {conductor_name}: create + deploy assets")
    cid = existing_id or ic.create_detached()
    bindings.conductor[conductor_name] = cid
    bindings.save()  # persist before install: a failure later must not orphan the canister
    ic.settings_update(cid, set_controllers=[deployer])
    ic.icp_project(project_dir, ["canister", "link", icp_name, cid, "--force"])
    ic.icp_project(
        project_dir,
        ["deploy", icp_name, "--no-create", "--mode", "install", "-y"],
        timeout=900,
    )
    # `icp deploy` leaves the deployer as the only controller. Put the conductor
    # back on before planning, so it can sync this dist itself.
    ic.settings_update(
        cid,
        set_controllers=asset_bootstrap_controllers(
            deployer, bindings.conductor.get(CONDUCTOR_NAMES["backend"], ""),
        ),
    )
    live_hash = ic.read_module_hash(cid)
    bindings.conductor[conductor_name] = cid
    if live_hash:
        bindings.conductor_module_hashes[conductor_name] = live_hash
    bindings.asset_dist_hashes[icp_name] = dist_hash
    bindings.save()

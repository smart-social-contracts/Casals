"""`registry.wasms` source resolution and chunked upload to the WASM store.

The sheet's ``registry`` block names the artifacts (family, version, source);
`casals up` resolves each one (local file, `build:` target, URL, GitHub
release), gunzips it, and seeds the raw module into the `casals-store`
certified-assets canister (``casals_cli.wasm_store``) at
``/<namespace>/<family>@<version>.wasm.gz`` — the same (namespace, path) the
conductor's install path (``src/wasm_store.py``) reads."""

from __future__ import annotations

import hashlib
import mimetypes
import os

from casals_cli.sheetv2 import CONDUCTOR_NAMES, WASM_NAMESPACE, registry_path, store_key, store_namespace_prefix
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass

from casals_cli import bundle as _bundle
from casals_cli import wasm_store as _store
from casals_cli.ic_assets import properties_file
from casals_cli.util import MAX_ARTIFACT_BYTES, child_env, gunzip, open_url, own_checkout

CHUNK_BYTES = 1024 * 1024
LOCAL_ROOTS_ENV = "CASALS_LOCAL_ROOTS"
RELEASE_RE = re.compile(r"^release:([^/]+)/([^@]+)@([^:]+):(.+)$")

BUILD_TARGETS = {
    "casals_backend": ("make", "build-backend"),
}

WASM_PATHS = {
    "casals_backend": ".basilisk/casals_backend/casals_backend.wasm",
}

SOURCE_DIRS = {  # a build is skipped while its wasm is newer than everything here
    "casals_backend": ["src", "casals_backend.did"],
}


@dataclass
class ResolvedArtifact:
    family: str
    version: str
    data: bytes
    sha256: str
    path: str
    wasm_type: str | None = None
    is_frontend_asset: bool = False
    icp_canister: str | None = None


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_source(
    source: str,
    *,
    sheet_dir: str,
    project_root: str,
    expected_sha256: str | None = None,
) -> tuple[bytes, str]:
    """Resolve a registry source string to (bytes, sha256 hex)."""
    src = (source or "").strip()
    data: bytes

    if src.startswith("local:"):
        path = local_source_path(src[6:], sheet_dir=sheet_dir, project_root=project_root)
        if os.path.getsize(path) > MAX_ARTIFACT_BYTES:
            raise ValueError(f"local source {path} is larger than {MAX_ARTIFACT_BYTES} bytes")
        with open(path, "rb") as f:
            raw = f.read()
        data = gunzip(raw) if path.endswith(".gz") else raw
    elif src.startswith("build:"):
        canister = src[6:].strip()
        data = _build_canister_artifact(canister, project_root)
    elif src.startswith("https://") or src.startswith("http://"):
        raw = _http_get(src)
        data = gunzip(raw) if src.endswith(".gz") else raw
    elif src.startswith("release:"):
        data = _download_github_release(src)
    else:
        raise ValueError(f"unsupported registry source: {source!r}")

    digest = sha256_hex(data)
    if expected_sha256 and expected_sha256.lower() != digest:
        raise ValueError(
            f"sha256 mismatch for {source}: expected {expected_sha256}, got {digest}"
        )
    return data, digest


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def local_source_path(rel: str, *, sheet_dir: str, project_root: str, what: str = "local source",
                      exists=os.path.isfile) -> str:
    """The file a ``local:`` source names. Relative paths resolve against the
    sheet's directory, then the project root, and the result (symlinks
    resolved) must lie inside one of them or a directory the operator lists
    in ``CASALS_LOCAL_ROOTS``: a sheet cannot pick files off the rest of the disk."""
    candidates = [rel] if os.path.isabs(rel) else [os.path.join(sheet_dir, rel), os.path.join(project_root, rel)]
    found = [c for c in candidates if exists(c)]
    if not found:
        raise FileNotFoundError(f"{what} not found: {' or '.join(candidates)}")
    extra = [p for p in (os.environ.get(LOCAL_ROOTS_ENV) or "").split(os.pathsep) if p.strip()]
    roots = [os.path.realpath(r) for r in (sheet_dir, project_root, *extra)]
    for path in found:
        if any(_inside(os.path.realpath(path), r) for r in roots):
            return path
    raise ValueError(
        f"{what} {rel!r} resolves outside the sheet's directory and the project "
        f"({roots[0]}, {roots[1]}); add its directory to {LOCAL_ROOTS_ENV} to allow it"
    )

def _newest_mtime(paths: list[str]) -> float:
    newest = 0.0
    for p in paths:
        for root, _dirs, files in os.walk(p) if os.path.isdir(p) else [(os.path.dirname(p), [], [os.path.basename(p)])]:
            for f in files:
                if not f.endswith(".pyc"):
                    newest = max(newest, os.path.getmtime(os.path.join(root, f)))
    return newest


def _build_canister_artifact(canister: str, project_root: str) -> bytes:
    if not own_checkout(project_root):
        raise RuntimeError(f"build:{canister} builds only in the Casals checkout this CLI runs from, not in "
                           f"{project_root}: name the artifact by release:, https:// or local: instead")
    import basilisk  # the toolchain is an input too

    wasm = os.path.join(project_root, WASM_PATHS.get(canister, ""))
    inputs = [os.path.join(project_root, d) for d in SOURCE_DIRS.get(canister, [])] + [os.path.dirname(basilisk.__file__)]
    up_to_date = os.path.isfile(wasm) and os.path.getmtime(wasm) > _newest_mtime(inputs)
    if canister in BUILD_TARGETS and BUILD_TARGETS[canister] and not up_to_date:
        make_target = BUILD_TARGETS[canister][1]
        result = subprocess.run(
            ["make", make_target],
            cwd=project_root,
            capture_output=True,
            text=True,
            timeout=900,
            env=child_env(),
        )
        if result.returncode != 0:
            raise RuntimeError(f"make {make_target} failed:\n{result.stderr[-800:]}")
    wasm_rel = WASM_PATHS.get(canister)
    if wasm_rel:
        path = os.path.join(project_root, wasm_rel)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"built wasm not found: {path}")
        with open(path, "rb") as f:
            return f.read()
    raise ValueError(f"unknown build canister: {canister}")


def release_asset_url(source: str) -> str:
    """``release:owner/repo@tag:asset`` → the GitHub release download URL."""
    m = RELEASE_RE.match((source or "").strip())
    if not m:
        raise ValueError(f"invalid release source: {source}")
    owner, repo, tag, asset = m.group(1), m.group(2), m.group(3), m.group(4)
    if tag == "latest":
        # GitHub's newest published (non-draft) release; the row then records the sha256 actually fetched.
        return f"https://github.com/{owner}/{repo}/releases/latest/download/{asset}"
    return f"https://github.com/{owner}/{repo}/releases/download/{tag}/{asset}"


def _http_get(url: str, limit: int | None = None) -> bytes:
    """GET ``url``, at most ``limit`` bytes. A failure names the URL; urllib's own error does not."""
    limit = MAX_ARTIFACT_BYTES if limit is None else limit
    try:
        with open_url(url, timeout=120) as resp:
            length = resp.headers.get("Content-Length") or ""
            if length.isdigit() and int(length) > limit:
                raise RuntimeError(f"{url} is {length} bytes, more than the {limit}-byte limit")
            data = resp.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"could not retrieve {url}: HTTP {exc.code} {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"could not retrieve {url}: {exc.reason}") from exc
    if len(data) > limit:
        raise RuntimeError(f"{url} is larger than the {limit}-byte limit")
    return data


def _download_github_release(source: str) -> bytes:
    url = release_asset_url(source)
    asset = url.rsplit("/", 1)[-1]
    raw = _http_get(url)
    return gunzip(raw) if asset.endswith(".gz") else raw


def resolve_bundle(source: str, *, sheet_dir: str, project_root: str) -> dict[str, bytes]:
    """A `registry.bundles` source as bundle files (docs/BUNDLES.md): `local:` a
    dist directory or a `.tgz`; `https://` / `release:` a `.tgz`. Validated —
    unsafe paths, a missing index.html or a manifest that disagrees with the
    files are errors here, before anything reaches the store."""
    src = (source or "").strip()
    if src.startswith("local:"):
        path = local_source_path(src[6:], sheet_dir=sheet_dir, project_root=project_root,
                                 what="bundle source", exists=os.path.exists)
        return _bundle.read_bundle(path)
    if src.startswith("https://") or src.startswith("http://"):
        return _bundle.read_tgz(_http_get(src))[0]
    if src.startswith("release:"):
        return _bundle.read_tgz(_http_get(release_asset_url(src)))[0]
    raise ValueError(f"registry.bundles: unsupported source {source!r} (local:<dir|.tgz>, https://…tgz, release:…)")


def iter_registry_entries(sheet: dict) -> list[ResolvedArtifact]:
    """Resolve all registry.wasms entries from a sheet (no upload)."""
    registry = sheet.get("registry") or {}
    wasms = registry.get("wasms") or []
    out: list[ResolvedArtifact] = []
    for entry in wasms:
        if not isinstance(entry, dict):
            continue
        family = str(entry.get("family") or "")
        version = str(entry.get("version") or "")
        source = str(entry.get("source") or "")
        expected = (entry.get("sha256") or "").strip() or None
        data, digest = resolve_source(
            source,
            sheet_dir=".",
            project_root=os.getcwd(),
            expected_sha256=expected,
        )
        icp_name = None
        if source.startswith("build:"):
            icp_name = source[6:].strip()
        out.append(
            ResolvedArtifact(
                family=family,
                version=version,
                data=data,
                sha256=digest,
                path=registry_path(family, version),
                wasm_type=entry.get("wasm_type"),
                is_frontend_asset=icp_name == "casals_frontend",
                icp_canister=icp_name,
            )
        )
    return out


def bound_store_hashes(ic, bindings: dict, namespace: str) -> dict[str, str]:
    """path → sha256 for ``namespace`` from the bound casals-store store; {}
    when the bindings carry no store id."""
    store_id = (bindings.get(CONDUCTOR_NAMES["store"]) or "").strip()
    return _store.store_file_hashes(ic, store_id, namespace) if store_id else {}


# ── upload target ────────────────────────────────────────────────────────────


class StoreTarget:
    """The `casals-store` certified-assets store (binary Candid batch API)."""

    label = "wasm store"

    def __init__(self, ic, canister_id: str) -> None:
        self.ic = ic
        self.canister_id = canister_id
        self._keys: set[str] | None = None

    def file_hashes(self, namespace: str) -> dict[str, str]:
        entries = _store.list_entries(self.ic, self.canister_id)
        self._keys = {e["key"] for e in entries}
        prefix = store_namespace_prefix(namespace)
        return {e["key"][len(prefix):]: e["sha256"] for e in entries if e["key"].startswith(prefix) and len(e["key"]) > len(prefix)}

    def upload(self, namespace: str, path: str, data: bytes, sha256: str, content_type: str = "application/wasm",
               *, meter=None, meter_label: str = "") -> str:
        key = store_key(namespace, path)
        exists = (key in self._keys) if self._keys is not None else None

        def on_chunk(i: int, n: int) -> None:
            if meter is not None:
                meter.advance(1, f"{meter_label} chunk {i}/{n}" if meter_label else f"chunk {i}/{n}")

        digest = _store.upload_bytes(
            self.ic, self.canister_id, namespace, path, data, sha256, content_type,
            exists=exists, on_chunk=on_chunk if meter is not None else None,
        )
        if self._keys is not None:
            self._keys.add(key)
        return digest

    def delete(self, namespace: str, path: str) -> None:
        _store.delete_file(self.ic, self.canister_id, namespace, path)
        if self._keys is not None:
            self._keys.discard(store_key(namespace, path))


def pin_local_rows(sheet: dict, verdicts: list[dict], *, sheet_path: str, project_root: str,
                   dry_run: bool = False) -> list[dict]:
    """For each row pins.check_pins called "local, not pinned": hash what it resolves to now and write that sha256
    into the row (in ``sheet``, for this run), so the plan shows the hash of what is installed and every later read
    of the source is compared with it. A build: row is not built in a dry run. Returns one line per row."""
    from casals_cli.pins import LOCAL  # pins imports this module

    sheet_dir = os.path.dirname(os.path.abspath(sheet_path))
    names = {(v["kind"], v["row"]) for v in verdicts if v["result"] == LOCAL}
    registry = sheet.get("registry") or {}
    out = []
    for kind, entries in (("wasm", registry.get("wasms") or []), ("bundle", registry.get("bundles") or [])):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            row = f"{entry.get('family')}@{entry.get('version')}" if kind == "wasm" else str(entry.get("path") or "")
            if (kind, row) not in names:
                continue
            source = str(entry.get("source") or "").strip()
            if dry_run and source.startswith("build:"):
                out.append({"kind": kind, "row": row, "sha256": "", "detail": "local build, not built (dry run)"})
                continue
            if kind == "wasm":
                _, digest = resolve_source(source, sheet_dir=sheet_dir, project_root=project_root)
            else:
                digest = _bundle.bundle_hash(_bundle.file_hashes(
                    resolve_bundle(source, sheet_dir=sheet_dir, project_root=project_root)))
            entry["sha256"] = digest
            out.append({"kind": kind, "row": row, "sha256": digest, "detail": "local build, not pinned"})
    return out


def ensure_registry_uploads(
    ic,
    sheet: dict,
    *,
    sheet_path: str,
    project_root: str,
    store_id: str,
    namespace: str = WASM_NAMESPACE,
    progress=None,
    meter=None,
    dry_run: bool = False,
) -> list[dict]:
    """Upload missing/changed wasms to the store and write each entry's
    ``sha256`` in ``sheet`` to the artifact actually uploaded: what the
    conductor then plans against is exactly this build. Returns summary rows
    (one per artifact).

    A row's ``sha256`` is an optional checksum: when declared, a source that
    resolves to anything else is an error (``resolve_source`` raises); when
    absent, whatever the source resolves to is what gets uploaded.

    With ``dry_run`` nothing is written: sources are resolved and hashed and compared with the store's listing, and the
    rows say what a run would upload or delete. A ``build:`` source is not built: its row says so."""
    if not (store_id or "").strip():
        raise RuntimeError("no WASM store bound: the casals-store canister has no id (declare conductor.store)")
    targets = [StoreTarget(ic, store_id)]
    sheet_dir = os.path.dirname(os.path.abspath(sheet_path))
    rows: list[dict] = []
    registry = sheet.get("registry") or {}
    resolved: list[tuple[dict, str, str, str, bytes, str]] = []
    for entry in registry.get("wasms") or []:
        if not isinstance(entry, dict):
            continue
        family = str(entry.get("family") or "")
        version = str(entry.get("version") or "")
        source = str(entry.get("source") or "")
        if dry_run and source.strip().startswith("build:"):
            rows.append({"family": family, "version": version, "path": registry_path(family, version),
                         "sha256": str(entry.get("sha256") or ""), "store": "store", "kind": "wasm", "bytes": 0,
                         "action": "not built (dry run)"})
            continue
        data, digest = resolve_source(
            source,
            sheet_dir=sheet_dir,
            project_root=project_root,
            expected_sha256=(entry.get("sha256") or "").strip() or None,
        )
        entry["sha256"] = digest
        resolved.append((entry, family, version, registry_path(family, version), data, digest))

    for target in targets:
        existing = target.file_hashes(namespace)
        for _entry, family, version, path, data, digest in resolved:
            chunks = max(1, (len(data) + CHUNK_BYTES - 1) // CHUNK_BYTES)
            row = {"family": family, "version": version, "path": path, "sha256": digest,
                   "store": target.label, "kind": "wasm", "bytes": len(data)}
            if existing.get(path, "") == digest:
                if progress:
                    progress(f"  {family}@{version}: already in the {target.label} (sha256 {digest[:12]}…), skipped")
                rows.append({**row, "action": "skipped"})
                continue
            if dry_run:
                rows.append({**row, "action": "would upload"})
                continue
            if progress:
                progress(f"  {family}@{version}: uploading {len(data) / 1_048_576:.1f} MB in {chunks} chunk(s) "
                         f"to the {target.label} (sha256 {digest[:12]}…)")
            target.upload(namespace, path, data, digest)
            rows.append({**row, "action": "uploaded"})
        for entry in registry.get("bundles") or []:
            if not isinstance(entry, dict):
                continue
            published = publish_bundle(target, entry, sheet_dir=sheet_dir, project_root=project_root,
                                       progress=progress, meter=meter, dry_run=dry_run)
            if progress and not dry_run:
                n_up = sum(1 for r in published if r["action"] == "uploaded")
                n_del = sum(1 for r in published if r["action"] == "deleted")
                progress(f"  publish {entry.get('path')} → {target.label}: bundle {str(entry.get('sha256'))[:12]}…, "
                         f"{len(published) - n_del} file(s), {n_up} uploaded, {len(published) - n_up - n_del} unchanged"
                         + (f", {n_del} removed" if n_del else ""))
            rows.extend(published)
    return rows


def publish_bundle(target, entry: dict, *, sheet_dir: str, project_root: str, progress=None, meter=None,
                   dry_run: bool = False) -> list[dict]:
    """`registry.bundles` entry: the bundle at `source` becomes namespace `path`
    in ``target`` — exactly. Files with the same sha256 are skipped, changed
    or new ones uploaded, files the store has that left the bundle deleted,
    so the namespace's bundle hash equals the bundle's. The entry's `sha256`
    (the bundle hash) is an optional checksum — a source that hashes to
    anything else is an error — and is written back to the entry, as for
    wasms."""
    ns = str(entry.get("path") or "")
    bare = ns.strip().strip("/")
    if not bare or bare == WASM_NAMESPACE or bare.startswith(WASM_NAMESPACE + "/") or \
            any(p in ("", ".", "..") for p in bare.split("/")):
        raise ValueError(f"registry.bundles: {ns!r} is not a bundle folder of the store; publishing it would replace "
                         "what else the store holds")
    files = resolve_bundle(str(entry.get("source") or ""), sheet_dir=sheet_dir, project_root=project_root)
    hashes = _bundle.file_hashes(files)
    digest = _bundle.bundle_hash(hashes)
    expected = (entry.get("sha256") or "").strip().lower()
    if expected and expected != digest:
        raise ValueError(f"bundle sha256 mismatch for {ns}: expected {expected}, source is {digest}")
    entry["sha256"] = digest
    files = {**files, **properties_file(files)}
    hashes = _bundle.file_hashes(files)
    existing = target.file_hashes(ns)
    plan = _bundle.diff(existing, hashes)
    uploads = [p for p in sorted(hashes) if p in plan["upload"]]
    if dry_run:  # what a run would change, nothing written
        return [{"family": ns, "version": "", "path": f"{ns}/{path}", "sha256": hashes[path], "store": target.label,
                 "bundle_sha256": digest, "kind": "bundle", "action": "would upload" if path in uploads else "skipped"}
                for path in sorted(hashes)] + \
               [{"family": ns, "version": "", "path": f"{ns}/{path}", "sha256": existing.get(path, ""),
                 "store": target.label, "bundle_sha256": digest, "kind": "bundle", "action": "would delete"}
                for path in plan["delete"]]
    if meter is not None:
        from casals_cli.wasm_store import CHUNK_BYTES
        chunk_units = sum(max(1, (len(files[p]) + CHUNK_BYTES - 1) // CHUNK_BYTES) for p in uploads)
        # One unit per store chunk or deletion, plus one per bundle file for the
        # later canister sync (adjusted if that hop is larger than the bundle).
        meter.add(chunk_units + len(plan["delete"]) + len(files), f"store {ns}")
        meter.note(ns, len(files))
    rows = []
    for path in sorted(hashes):
        action = "skipped"
        if path in plan["upload"]:
            ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
            kw = {"content_type": ctype}
            if meter is not None:
                kw["meter"] = meter
                kw["meter_label"] = f"store {ns}/{path}"
            target.upload(ns, path, files[path], hashes[path], **kw)
            action = "uploaded"
        rows.append({"family": ns, "version": "", "path": f"{ns}/{path}", "action": action,
                     "sha256": hashes[path], "store": target.label, "bundle_sha256": digest, "kind": "bundle"})
    for path in plan["delete"]:
        target.delete(ns, path)
        if meter is not None:
            meter.advance(1, f"store delete {ns}/{path}")
        rows.append({"family": ns, "version": "", "path": f"{ns}/{path}", "action": "deleted",
                     "sha256": existing.get(path, ""), "store": target.label, "bundle_sha256": digest,
                     "kind": "bundle"})
    return rows


"""casals pins — a sheet's release pins against each release's signed checksums.

A ``registry.wasms`` or ``registry.bundles`` row whose source is ``release:<owner>/<repo>@<tag>:<asset>`` pins a
sha256: for a wasm the module (the decompressed wasm), for a bundle its bundle hash. The release lists both in its
checksum file, as ``(module)`` and ``(bundle)`` lines, and the release key signs that file. This command downloads
the checksum file and its signature for every release the sheet names, checks the signature against the release key
that ships with Casals, and compares each row's pin with the release's line.

It reads public files only: no identity, no canister, and it changes nothing. For the ``production`` environment a
row without a sha256, or one that takes ``@latest``, is refused, since nothing could check what it installs.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from casals_cli.registry import RELEASE_RE
from casals_cli.sheetv2 import strip_comments
from casals_cli.util import emit_error, emit_json, load_json_file

# The release key's primary fingerprint (smart-social-contracts/.github, pgp-key.asc and sign-release.sh). The key
# itself is release-key.asc beside this file.
RELEASE_KEY_FINGERPRINT = "6B7B038DEB77849F1F615E67CA38831314D6AA09"
RELEASE_KEY = Path(__file__).with_name("release-key.asc")
LINE = re.compile(r"^([0-9a-f]{64})\s+\*?(\S+)\s*\((module|bundle)\)\s*$")
SUMS_MAX = 1 << 20  # a checksum file or signature is a few KB


def fetch_url(url: str) -> bytes | None:
    """The file at ``url``, or None when there is none (404)."""
    request = urllib.request.Request(url, headers={"User-Agent": "casals-cli"})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            data = reply.read(SUMS_MAX + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if len(data) > SUMS_MAX:
        raise ValueError(f"{url} is larger than a checksum file or signature can be")
    return data


def pinned_rows(sheet: dict) -> list[dict]:
    """Every registry row: what it is, where it comes from and what it pins."""
    registry = strip_comments(sheet).get("registry") or {}
    rows = [{"kind": "wasm", "row": f"{w.get('family')}@{w.get('version')}", "source": str(w.get("source") or ""),
             "sha256": str(w.get("sha256") or "").strip().lower()} for w in registry.get("wasms") or []]
    rows += [{"kind": "bundle", "row": str(b.get("path") or ""), "source": str(b.get("source") or ""),
              "sha256": str(b.get("sha256") or "").strip().lower()} for b in registry.get("bundles") or []]
    return rows


def signed_sums(owner: str, repo: str, tag: str, fetch, key: bytes, fingerprint: str) -> tuple[dict, str]:
    """``({(asset, kind): sha256}, "")`` from the release's checksum file once its signature by ``fingerprint``
    holds, else ``({}, why not)``."""
    base = f"https://github.com/{owner}/{repo}/releases/download/{tag}/"
    for name in (f"checksums-{tag}.txt", "checksums.txt"):
        sums = fetch(base + name)
        if sums is not None:
            break
    else:
        return {}, f"{owner}/{repo} {tag} has no checksum file"
    sig = fetch(base + name + ".asc")
    if sig is None:
        return {}, f"{owner}/{repo} {tag}: {name} is not signed (no {name}.asc)"
    signer = gpg_signer(sums, sig, key)
    if signer != fingerprint:
        return {}, f"{owner}/{repo} {tag}: {name}.asc is not a valid signature by {fingerprint} (got {signer or 'none'})"
    lines = {}
    for raw in sums.decode("utf-8", "replace").splitlines():
        m = LINE.match(raw.strip())
        if m:
            lines[(m.group(2), m.group(3))] = m.group(1)
    return lines, ""


def gpg_signer(data: bytes, sig: bytes, key: bytes) -> str:
    """The primary fingerprint of a valid signature ``sig`` over ``data`` by ``key``, "" when there is none. A keyring
    of its own holds only ``key``."""
    with tempfile.TemporaryDirectory() as home:
        for name, content in (("data", data), ("data.asc", sig), ("key.asc", key)):
            Path(home, name).write_bytes(content)
        env = {**os.environ, "GNUPGHOME": home}
        try:
            subprocess.run(["gpg", "--batch", "--quiet", "--import", "key.asc"], cwd=home, env=env,
                           capture_output=True, check=True, timeout=60)
            out = subprocess.run(["gpg", "--batch", "--status-fd", "1", "--verify", "data.asc", "data"], cwd=home,
                                 env=env, capture_output=True, text=True, timeout=60).stdout
        except FileNotFoundError:
            raise RuntimeError("gpg is needed to check the release signatures; install GnuPG")
        finally:
            subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True, check=False)
    valid = [line.split() for line in out.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    return valid[0][-1] if valid else ""


def check_pins(sheet: dict, env: str, fetch=fetch_url, key: bytes | None = None,
               fingerprint: str = RELEASE_KEY_FINGERPRINT) -> list[dict]:
    """One result per registry row: ``ok``, ``unpinned`` (no sha256 or ``@latest``, outside production),
    ``refused`` (the same in production), ``not a release`` (nothing signed to compare with), or ``failed``."""
    key = RELEASE_KEY.read_bytes() if key is None else key
    production, releases, out = env == "production", {}, []
    for row in pinned_rows(sheet):
        m = RELEASE_RE.match(row["source"])
        tag = m.group(3) if m else ""
        if tag == "latest" or not row["sha256"]:
            why = "takes @latest" if tag == "latest" else "pins no sha256"
            out.append({**row, "result": "refused" if production else "unpinned",
                        "detail": f"{why}: nothing can check what it installs"})
            continue
        if not m:
            out.append({**row, "result": "not a release", "detail": "no signed checksums to compare with"})
            continue
        owner, repo, asset = m.group(1), m.group(2), m.group(4)
        if (owner, repo, tag) not in releases:
            releases[(owner, repo, tag)] = signed_sums(owner, repo, tag, fetch, key, fingerprint)
        lines, problem = releases[(owner, repo, tag)]
        kind = "module" if row["kind"] == "wasm" else "bundle"
        listed = lines.get((asset, kind))
        if problem:
            out.append({**row, "result": "failed", "detail": problem})
        elif listed is None:
            out.append({**row, "result": "failed", "detail": f"{owner}/{repo} {tag} lists no ({kind}) line for {asset}"})
        elif listed != row["sha256"]:
            out.append({**row, "result": "failed",
                        "detail": f"pins {row['sha256'][:12]}, the signed release says {listed[:12]} for {asset}"})
        else:
            out.append({**row, "result": "ok", "detail": f"signed {owner}/{repo} {tag}: {asset}"})
    return out


def summary(rows: list[dict]) -> dict:
    """How many rows were checked against a signed release, and how many could not be: a sheet whose rows are not
    from releases passes, and says so."""
    counts = {result: sum(r["result"] == result for r in rows) for result in ("ok", "failed", "refused", "unpinned",
                                                                               "not a release")}
    unchecked = counts["not a release"] + counts["unpinned"]
    line = (f"{counts['ok'] + counts['failed']} checked ({counts['failed']} failed), {counts['refused']} refused, "
            f"{unchecked} not checked ({counts['not a release']} not from a release, {counts['unpinned']} unpinned)")
    return {"checked": counts["ok"] + counts["failed"], "failed": counts["failed"], "refused": counts["refused"],
            "not_checked": unchecked, "line": line}


def cmd_pins(args) -> None:
    rows = check_pins(load_json_file(args.sheet), args.env)
    counts = summary(rows)
    if getattr(args, "json", False):
        emit_json({"ok": not any(r["result"] in ("failed", "refused") for r in rows), "rows": rows,
                   "summary": counts})
    else:
        for r in rows:
            print(f"{r['result']:13} {r['kind']:6} {r['row']:45} {r['detail']}")
        print(counts["line"])
    bad = [r for r in rows if r["result"] in ("failed", "refused")]
    if bad:
        emit_error(f"{len(bad)} of {len(rows)} registry row(s) failed the check", rows=bad)

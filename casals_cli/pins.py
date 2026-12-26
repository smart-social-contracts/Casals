"""casals pins — a sheet's release pins against each release's signed checksums.

A ``registry.wasms`` or ``registry.bundles`` row whose source is ``release:<owner>/<repo>@<tag>:<asset>`` pins a
sha256: for a wasm the module (the decompressed wasm), for a bundle its bundle hash. The release lists both in its
checksum file, as ``(module)`` and ``(bundle)`` lines, and the release key signs that file. This command downloads
the checksum file and its signature for every release the sheet names, checks the signature against the release key
that ships with Casals, and compares each row's pin with the release's line.

It reads public files only: no identity, no canister, and it changes nothing. ``casals up`` and ``casals upgrade``
take the same verdicts from the same code (enforce) before anything is installed. They depend on the environment's
network, not on its name. On any network but ``local``:

- a remote row (``release:``, ``https://``) without a sha256, one that takes ``@latest``, and any ``http://`` row are
  refused, since nothing could check what they install (a redirect from https to http is refused when fetching);
- a ``release:`` row is checked against the release's signed checksum file: a line that differs from the pin, a bad
  signature or one by another key, and a check that could not be made are refused. A release with no signed checksum
  file at all is refused unless the operator names that row with ``--allow-unsigned <family@version>``; it is then
  installed pinned by its sha256 only, and the plan says so;
- a ``local:`` or ``build:`` row (bytes from the operator's own machine) may omit its sha256: the plan shows the
  sha256 of what it installs, marked as a local build, and that is what is installed. One that pins a sha256 is
  compared.

On a ``local`` network nothing is refused for a missing pin; rows are reported.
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
from casals_cli.sheetv2 import env_block, strip_comments
from casals_cli.util import emit_error, emit_json, load_json_file, open_url

# The release key's primary fingerprint (smart-social-contracts/.github, pgp-key.asc and sign-release.sh). The key
# itself is release-key.asc beside this file.
RELEASE_KEY_FINGERPRINT = "6B7B038DEB77849F1F615E67CA38831314D6AA09"
RELEASE_KEY = Path(__file__).with_name("release-key.asc")
LINE = re.compile(r"^([0-9a-f]{64})\s+\*?(\S+)\s*(?:\((module|bundle)\))?\s*$")
SUMS_MAX = 1 << 20  # a checksum file or signature is a few KB
REMOTE = ("release:", "https://", "http://")
ALLOWED = "unsigned, allowed"
LOCAL = "local, not pinned"
REFUSING = ("refused", "failed")


def fetch_url(url: str) -> bytes | None:
    """The file at ``url``, or None when there is none (404)."""
    request = urllib.request.Request(url, headers={"User-Agent": "casals-cli"})
    try:
        with open_url(request, timeout=60) as reply:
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


def local_network(sheet: dict, env: str) -> bool:
    """Whether ``env`` runs on a local replica: its ``network`` is "local". Every other network is held to pins."""
    return str(env_block(sheet, env).get("network") or "").strip().lower() == "local"


def signed_sums(owner: str, repo: str, tag: str, fetch, key: bytes, fingerprint: str) -> tuple[dict, str, str]:
    """``({(asset, kind): sha256}, "", "")`` from the release's checksum file once its signature by ``fingerprint``
    holds, else ``({}, why not, how)``: how is "unsigned" when the release has no signed checksum file (a clean 404
    for the file or its signature) and "failed" for anything else (a bad signature, another key, a check that could not
    be made)."""
    return signed_checksums(f"https://github.com/{owner}/{repo}/releases/download/{tag}/",
                            (f"checksums-{tag}.txt", "checksums.txt"), f"{owner}/{repo} {tag}", fetch, key, fingerprint)


def signed_checksums(base: str, names, what: str, fetch, key: bytes, fingerprint: str) -> tuple[dict, str, str]:
    """signed_sums for the first of ``names`` under ``base`` (a release, or the folder of an https file):
    ``{(file, "module"|"bundle"|"file"): sha256}`` once its signature by ``fingerprint`` holds."""
    try:
        for name in names:
            sums = fetch(base + name)
            if sums is not None:
                break
        else:
            return {}, f"{what} has no checksum file", "unsigned"
        sig = fetch(base + name + ".asc")
    except Exception as exc:  # noqa: BLE001 - network or server: nothing was checked
        return {}, f"{what}: the signed checksums could not be read ({exc})", "failed"
    if sig is None:
        return {}, f"{what}: {name} is not signed (no {name}.asc)", "unsigned"
    signer = gpg_signer(sums, sig, key)
    if signer != fingerprint:
        return {}, f"{what}: {name}.asc is not a valid signature by {fingerprint} (got {signer or 'none'})", "failed"
    lines = {}
    for raw in sums.decode("utf-8", "replace").splitlines():
        m = LINE.match(raw.strip())
        if m:
            lines[(m.group(2), m.group(3) or "file")] = m.group(1)
    return lines, "", ""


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


def check_pins(sheet: dict, env: str, fetch=None, key: bytes | None = None,
               fingerprint: str = RELEASE_KEY_FINGERPRINT, allow_unsigned=()) -> list[dict]:
    """One verdict per registry row, by ``env``'s network (see the module): ``ok`` (a signed release confirms the
    pin), ``pinned`` (a sha256 and nothing signed to compare with), ``unsigned, allowed`` (a release with no signed
    checksum file, named in ``allow_unsigned``), ``local, not pinned`` (a local: or build: row without a sha256, off a
    local network), ``unpinned`` (on a local network), ``refused`` or ``failed``. A name in ``allow_unsigned`` that is
    not such a row raises ValueError."""
    fetch = fetch or fetch_url
    key = RELEASE_KEY.read_bytes() if key is None else key
    local, releases, out = local_network(sheet, env), {}, []
    allowed = list(allow_unsigned or [])
    rows = pinned_rows(sheet)
    for name in allowed:
        if name not in {r["row"] for r in rows}:
            raise ValueError(f"--allow-unsigned {name}: no registry row {name} (family@version) among the rows this "
                             "run checks")
    for row in rows:
        source = row["source"].strip()
        m = RELEASE_RE.match(source)
        tag = m.group(3) if m else ""
        problems = (["is fetched over plain http"] if source.startswith("http://") else []) + \
                   (["takes @latest"] if tag == "latest" or (source.startswith(REMOTE) and "@latest" in source) else []) + \
                   (["pins no sha256"] if not row["sha256"] and (source.startswith(REMOTE) or local) else [])
        if problems:
            out.append({**row, "result": "unpinned" if local else "refused",
                        "detail": f"{', '.join(problems)}: nothing can check what it installs"})
            continue
        if not source.startswith(REMOTE):
            out.append({**row, "result": "pinned" if row["sha256"] else LOCAL,
                        "detail": "pinned by sha256, from this machine" if row["sha256"] else
                        "local build, not pinned: the plan shows the sha256 of what it installs"})
            continue
        if not m:
            out.append({**row, "result": "pinned", "detail": "pinned by sha256 only: no signed checksums to compare with"})
            continue
        owner, repo, asset = m.group(1), m.group(2), m.group(4)
        if (owner, repo, tag) not in releases:
            releases[(owner, repo, tag)] = signed_sums(owner, repo, tag, fetch, key, fingerprint)
        lines, problem, how = releases[(owner, repo, tag)]
        kind = "module" if row["kind"] == "wasm" else "bundle"
        listed = lines.get((asset, kind))
        if how == "unsigned" and row["row"] in allowed:
            out.append({**row, "result": ALLOWED, "detail": f"release not signed, pinned by sha256 only ({problem})"})
        elif how == "unsigned":
            out.append({**row, "result": "refused", "detail": f"{problem}; to install it pinned by its sha256 only, "
                        f"name it: --allow-unsigned {row['row']}"})
        elif problem:
            out.append({**row, "result": "failed", "detail": problem})
        elif listed is None:
            out.append({**row, "result": "failed", "detail": f"{owner}/{repo} {tag} lists no ({kind}) line for {asset}"})
        elif listed != row["sha256"]:
            out.append({**row, "result": "failed",
                        "detail": f"pins {row['sha256'][:12]}, the signed release says {listed[:12]} for {asset}"})
        else:
            out.append({**row, "result": "ok", "detail": f"signed {owner}/{repo} {tag}: {asset}"})
    for name in allowed:
        got = next(r for r in out if r["row"] == name)
        if got["result"] != ALLOWED:
            raise ValueError(f"--allow-unsigned {name}: that row does not need it ({got['result']}: {got['detail']}); "
                             "it names only a release row with a sha256 whose release has no signed checksum file")
    return out


def enforce(sheet: dict, env: str, allow_unsigned=(), fetch=None, key: bytes | None = None,
            fingerprint: str = RELEASE_KEY_FINGERPRINT) -> list[dict]:
    """What `up` and `upgrade` check before anything is installed: on a local network nothing (and no row may be
    named --allow-unsigned); elsewhere check_pins, and a refused or failed row stops the run."""
    if local_network(sheet, env):
        if allow_unsigned:
            raise ValueError(f"--allow-unsigned {', '.join(allow_unsigned)}: {env} is a local network, where no row "
                             "needs it")
        return []
    rows = check_pins(sheet, env, fetch=fetch, key=key, fingerprint=fingerprint, allow_unsigned=allow_unsigned)
    bad = [r for r in rows if r["result"] in REFUSING]
    if bad:
        raise RuntimeError(f"{len(bad)} registry row(s) refused on {env} (network "
                           f"{env_block(sheet, env).get('network')!r}); nothing was installed:\n  "
                           + "\n  ".join(f"{r['result']} {r['kind']} {r['row']}: {r['detail']}" for r in bad))
    return rows


def summary(rows: list[dict]) -> dict:
    """How many rows were checked against a signed release, and how many could not be: a sheet whose rows are not
    from releases passes, and says so."""
    counts = {result: sum(r["result"] == result for r in rows)
              for result in ("ok", "failed", "refused", "unpinned", "pinned", ALLOWED, LOCAL)}
    unchecked = counts["pinned"] + counts[ALLOWED] + counts[LOCAL] + counts["unpinned"]
    line = (f"{counts['ok'] + counts['failed']} checked ({counts['failed']} failed), {counts['refused']} refused, "
            f"{unchecked} not checked ({counts['pinned']} pinned by sha256 only, {counts[ALLOWED]} unsigned release(s) "
            f"allowed, {counts[LOCAL]} local build(s) not pinned, {counts['unpinned']} unpinned)")
    return {"checked": counts["ok"] + counts["failed"], "failed": counts["failed"], "refused": counts["refused"],
            "not_checked": unchecked, "line": line}


def cmd_pins(args) -> None:
    rows = check_pins(load_json_file(args.sheet), args.env, allow_unsigned=list(getattr(args, "allow_unsigned", None) or []))
    counts = summary(rows)
    if getattr(args, "json", False):
        emit_json({"ok": not any(r["result"] in ("failed", "refused") for r in rows), "rows": rows,
                   "summary": counts})
    else:
        for r in rows:
            print(f"{r['result']:17} {r['kind']:6} {r['row']:45} {r['detail']}")
        print(counts["line"])
    bad = [r for r in rows if r["result"] in REFUSING]
    if bad:
        emit_error(f"{len(bad)} of {len(rows)} registry row(s) failed the check", rows=bad)

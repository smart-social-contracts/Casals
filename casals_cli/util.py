"""Shared CLI utilities (Candid encoding, JSON output)."""

from __future__ import annotations

import gzip
import io
import json
import os
import shlex
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.request
from typing import Any

# Official install docs — do not embed a command here; the repo is the source.
ICP_CLI_REPO = "https://github.com/dfinity/icp-cli"

# A downloaded, read or inflated wasm or bundle; the IC's own wasm limit is 100 MiB.
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024


def gunzip(data: bytes, limit: int = MAX_ARTIFACT_BYTES) -> bytes:
    """``gzip.decompress`` that refuses to inflate past ``limit`` bytes."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
        out = g.read(limit + 1)
    if len(out) > limit:
        raise ValueError(f"gzip data inflates past the {limit}-byte limit")
    return out


# Control and format characters (escape sequences, bidi overrides, zero-width ones) and line separators: text that
# comes from a conductor or a canister shows them written out, so that it cannot rewrite or hide what a terminal shows.
HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})


def shown(text: Any, lines: bool = False) -> str:
    """``text`` as a terminal may show it: each control or format character written as an escape (``\\x1b``,
    ``\\u202e``). ``lines`` keeps line breaks and tabs, for a message of several lines."""
    out = []
    for ch in str(text):
        if lines and ch in "\n\t":
            out.append(ch)
        elif unicodedata.category(ch) in HIDDEN:
            out.append(f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def command_line(*fields: Any) -> str:
    """A command line to copy into a shell: every field quoted for the shell (shlex.quote) and shown with no control
    character, whatever a conductor put in it."""
    return " ".join(shlex.quote(shown(f)) for f in fields)


def missing_icp_cli_message() -> str:
    return f"casals needs icp-cli on PATH. See {ICP_CLI_REPO}"


# What a child process other than icp never gets: the hardware key's PIN, the file that holds it, and access tokens or
# other secrets named as such. icp itself is run with the whole environment.
SECRET_NAMES = frozenset({"DFX_HSM_PIN", "ICP_IDENTITY_PASSWORD_FILE"})
SECRET_PARTS = ("TOKEN", "SECRET", "PASSWORD", "PASSPHRASE", "API_KEY", "PRIVATE_KEY", "CREDENTIAL")


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for a child process that is not icp (make, npm, gpg): this process's, without the hardware
    key's PIN, its password file, and any variable whose name says token, secret, password, passphrase or key."""
    env = {k: v for k, v in os.environ.items()
           if k not in SECRET_NAMES and not any(part in k.upper() for part in SECRET_PARTS)}
    env.update(extra or {})
    return env


def run_icp_cmd(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` for an ``icp …`` argv, with the whole environment. Missing binary → repo pointer."""
    try:
        return subprocess.run(cmd, **kwargs)
    except FileNotFoundError as exc:
        name = cmd[0] if cmd else ""
        if name == "icp" or getattr(exc, "filename", None) in (None, "icp"):
            raise RuntimeError(missing_icp_cli_message()) from exc
        raise

_CANDID_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\", "'": "'"}


def candid_unescape(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _CANDID_ESCAPES:
            out.append(_CANDID_ESCAPES[s[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_icp_output(output: str):
    text = output.strip()
    first, last = text.find('"'), text.rfind('"')
    if first != -1 and last > first:
        inner = candid_unescape(text[first + 1:last])
        try:
            return json.loads(inner)
        except Exception:
            return inner
    try:
        return json.loads(text.strip("()").strip())
    except Exception:
        return text


def raw_json(text: str) -> str:
    """JSON text with its non-ASCII as it is, not as \\u escapes, which is how the conductor's runtime reads it
    (escaped surrogate pairs, which json.dumps writes for an emoji, are not). Text that is not JSON is left as it is."""
    if "\\u" not in text:
        return text
    try:
        raw = json.dumps(json.loads(text), ensure_ascii=False)
        raw.encode("utf-8")  # a lone surrogate stays escaped
    except (ValueError, UnicodeError):
        return text
    return raw


def candid_text_arg(json_str: str) -> str:
    escaped = raw_json(json_str).replace("\\", "\\\\").replace('"', '\\"')
    return f'("{escaped}")'


def emit_json(data, *, indent: int | None = 2) -> None:
    print(json.dumps(data, indent=indent, sort_keys=True))


def emit_error(message: str, **extra) -> None:
    payload = {"ok": False, "error": message, **extra}
    print(json.dumps(payload, indent=2), file=sys.stderr)
    sys.exit(1)


def load_json_file(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def tc_to_cycles(tc: float) -> int:
    return int(float(tc) * 1_000_000_000_000)


def cycles_to_tc(cycles: int) -> float:
    return cycles / 1_000_000_000_000


class _NoDowngrade(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to https once the request was https: an http hop would let anyone on the path change
    what is downloaded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.lower().startswith("https://") and not newurl.lower().startswith("https://"):
            raise urllib.error.URLError(f"refused a redirect from {req.full_url} to {newurl}: not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_NoDowngrade)


def open_url(request, timeout: float):
    """urllib's urlopen, except that a redirect from https to http is refused."""
    return _OPENER.open(request, timeout=timeout)


def own_checkout(project_root: str) -> bool:
    """Whether ``project_root`` is the Casals checkout this CLI itself runs from. Only there does the CLI build
    (make, npm) or take a file of the checkout that no registry row names: with `pip install`, the working folder is
    whatever repository the operator stands in, and its build code is not the CLI's."""
    here = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    return (os.path.realpath(project_root) == here and os.path.isfile(os.path.join(here, "casals_cli", "main.py"))
            and os.path.isdir(os.path.join(here, "seed", "templates")))

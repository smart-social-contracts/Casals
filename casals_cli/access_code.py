"""Invite access codes — pure, standard library only.

A commander slot may be declared before anyone knows the principal that
will hold it: the sheet (``environments.<env>.principals``) or a runtime
``set_commander`` call lists ``sha256:<hex>`` — the checksum of a secret
code — in place of a principal. Whoever presents the code to
``claim_commander`` becomes that commander. The checksum is the only thing
ever stored; the plaintext code lives with the person it was handed to.
"""

from __future__ import annotations

import hashlib

CODE_CHECKSUM_PREFIX = "sha256:"
_HEX = frozenset("0123456789abcdef")


def is_code_checksum(value) -> bool:
    """True when ``value`` is written in the ``sha256:<hex>`` slot form
    (regardless of whether the hex part is well-formed)."""
    return isinstance(value, str) and value.strip().lower().startswith(CODE_CHECKSUM_PREFIX)


def normalize_code_checksum(value: str) -> str:
    """Canonical ``sha256:<64 lowercase hex>``; raises ValueError otherwise."""
    v = (value or "").strip().lower()
    if not v.startswith(CODE_CHECKSUM_PREFIX):
        raise ValueError(f"invalid access-code checksum {value!r}: expected {CODE_CHECKSUM_PREFIX}<64 hex>")
    digest = v[len(CODE_CHECKSUM_PREFIX):]
    if len(digest) != 64 or not set(digest) <= _HEX:
        raise ValueError(f"invalid access-code checksum {value!r}: expected {CODE_CHECKSUM_PREFIX}<64 hex>")
    return CODE_CHECKSUM_PREFIX + digest


def code_checksum(code: str) -> str:
    """``sha256:<hex>`` of a code exactly as typed (surrounding whitespace stripped)."""
    return CODE_CHECKSUM_PREFIX + hashlib.sha256((code or "").strip().encode("utf-8")).hexdigest()


# Digests of access codes that have been public, so they open nothing on a real network. The first is the example
# code this repository publishes, ``code_checksum("casals")``: every access-code slot in casals.json (local),
# casals_cli/examples/ and tests/e2e/orchestras/ uses it. The last is the code docs/OPERATIONS.md and `casals code`'s
# help show (tests/unit/test_public_codes.py checks that every code the docs and the CLI show is here). Hardcoded so
# validation does not scan the tree. A local network may still use them. Any other network must not put them on a
# commanders principal or a principals alias.
PUBLISHED_ACCESS_CODE_CHECKSUMS = frozenset({
    "sha256:ccadbf8d475e57765abdd4150b80abaa1cf0467e2c79b2f7f4adebc53d9b0e31",
    "sha256:0ee72a3fff6256024f93326689d0ac6e371020c41cfa925c30e4dfa63b4d9980",
    "sha256:9f312373a497a0003c581ff02e92aa3cf3d27003fd94976119825eab140f7c1d",  # the code docs/OPERATIONS.md shows
})


def is_published_code(value) -> bool:
    """True for the checksum of an access code this repository publishes."""
    if not is_code_checksum(value):
        return False
    try:
        return normalize_code_checksum(value) in PUBLISHED_ACCESS_CODE_CHECKSUMS
    except ValueError:
        return False


def checksums_equal(a: str, b: str) -> bool:
    """Constant-time comparison of two checksum strings."""
    a_b = (a or "").encode("utf-8")
    b_b = (b or "").encode("utf-8")
    if len(a_b) != len(b_b):
        return False
    acc = 0
    for x, y in zip(a_b, b_b):
        acc |= x ^ y
    return acc == 0

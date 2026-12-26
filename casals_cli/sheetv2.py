"""Sheet v2 — pure validation, placeholder resolution, and navigation helpers.

Standard library only; safe to import from the Basilisk canister and the CLI.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterator

from casals_cli.access_code import (
    PUBLISHED_ACCESS_CODE_CHECKSUMS,
    is_code_checksum,
    normalize_code_checksum,
)
from casals_cli.permissions import unknown_permission_keys


SCHEMA_VERSION = 2

MODES = frozenset({"managed", "adopted"})
KINDS = frozenset({"backend", "frontend"})
UPGRADES = frozenset({"upgrade", "reinstall"})
# `conductor.store` is the artifact store: a certified-assets canister holding
# every wasm and frontend bundle Casals installs (issue #48). It replaced the
# Basilisk file-registry pair (`file_registry` / `file_registry_frontend`),
# which a sheet may no longer declare — validation names the replacement.
CONDUCTOR_KEYS = ("backend", "frontend", "store")
REQUIRED_CONDUCTOR_KEYS = ("backend", "frontend", "store")
STORE_CONDUCTOR_KEY = "store"
LEGACY_CONDUCTOR_KEYS = ("file_registry", "file_registry_frontend")
CONDUCTOR_NAMES = {
    "backend": "casals-backend",
    "frontend": "casals-frontend",
    "store": "casals-store",
}
# Canister names of the retired file-registry pair; `ensure_core_layout` pools
# any rows still carrying them so the canisters are recycled, not leaked.
LEGACY_CONDUCTOR_NAMES = ("file-registry", "file-registry-frontend")
# Every canister lives on a stand. The sheet's top-level `conductor` and
# `governance` blocks are homed on one synthetic infra section (`Casals`) with
# two stands: `conductor` (casals-backend/-frontend, casals-store) and
# `governance` (multisig).
# `conductor.commanders` are kept on the section.
SYNTHETIC_SECTION_CONDUCTOR = "Casals"
TEMPLATE_STAND: dict = {"__template__": True}  # stand context marker: `$stand.*` stays a token
SYNTHETIC_STAND_CONDUCTOR = "conductor"
SYNTHETIC_SECTION_GOVERNANCE = SYNTHETIC_SECTION_CONDUCTOR
SYNTHETIC_STAND_GOVERNANCE = "governance"
SYNTHETIC_STANDS = frozenset({SYNTHETIC_STAND_CONDUCTOR, SYNTHETIC_STAND_GOVERNANCE})
MULTISIG_NAME = "multisig"
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_ENV_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.")
_BARE_PLACEHOLDERS = ("$multisig", "$self", "$deployer", "$this")
_PREFIXED_PLACEHOLDERS = ("$canister:", "$principal:", "$stand.", "$env.")
# `baton.hand_off`: false/absent = no hand-off; true = the baton co-controls
# what it manages (Casals stays a controller); "sole" = the baton is the
# controller — Casals installs, writes content/files while it still controls
# the canister, then hands over and leaves (the sheet must not list $self on
# managed members; a member may list $this to keep its exit key; a sheet may
# also list $deployer, as this demo orchestra does).
HAND_OFF_SOLE = "sole"
# The hosted monitor an `ic` environment uses unless its sheet names another or `"monitor": false`.
# `casals up` reads its principal from `<url>/v1/service`.
HOSTED_MONITOR_URL = "https://service.ic-casals.tech"


def _is_wasm_ref(value: str) -> bool:
    """`family` or `family@version`; names are [A-Za-z0-9._-] and start alphanumeric."""
    parts = value.split("@")
    if len(parts) > 2:
        return False
    for part in parts:
        if not part or not part[0].isalnum() or not set(part) <= _NAME_CHARS:
            return False
    return True


def find_placeholder_tokens(text: str) -> list[str]:
    """Placeholder tokens in ``text``, in order (no regex: the canister has none)."""
    tokens: list[str] = []
    i = 0
    while True:
        i = text.find("$", i)
        if i < 0:
            return tokens
        rest = text[i:]
        token = None
        if rest.startswith("${"):  # `${canister:x}` delimits a placeholder inside a word (URLs)
            end = rest.find("}")
            inner = "$" + rest[2:end]
            if end > 2 and find_placeholder_tokens(inner) == [inner]:
                token = rest[:end + 1]
        if token is None:
            for bare in _BARE_PLACEHOLDERS:
                if rest.startswith(bare) and not (len(rest) > len(bare) and rest[len(bare)] in _NAME_CHARS):
                    token = bare
                    break
        if token is None:
            for prefix in _PREFIXED_PLACEHOLDERS:
                if rest.startswith(prefix):
                    chars = _ENV_CHARS if prefix == "$env." else _NAME_CHARS
                    j = len(prefix)
                    while j < len(rest) and rest[j] in chars:
                        j += 1
                    if j > len(prefix):
                        token = rest[:j]
                    break
        if token is None:
            i += 1
            continue
        tokens.append(token)
        i += len(token)


def _as_text(value: Any) -> str:
    """A resolved value spliced into a string: text as is, anything else as
    JSON (`true`, `3`, `null`) so it reads the same in JS, JSON and Candid."""
    return value if isinstance(value, str) else json.dumps(value)


def _unbrace(token: str) -> str:
    return "$" + token[2:-1] if token.startswith("${") else token


class UnresolvedPlaceholder(Exception):
    """A placeholder could not be resolved."""

    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path
        super().__init__(f"unresolved placeholder {name!r} at {path}")


class ResolveContext:
    """Runtime bindings used when resolving placeholders."""

    def __init__(self, deployer=None, self_id=None, canister_ids=None, env_values=None):
        self.deployer = deployer
        self.self_id = self_id
        self.canister_ids = dict(canister_ids or {})
        self.env_values = dict(env_values or {})


def find_placeholders(value: Any) -> set[str]:
    """Return every placeholder token found in nested dict/list/str values."""
    found: set[str] = set()
    if isinstance(value, str):
        found.update(_unbrace(t) for t in find_placeholder_tokens(value))
    elif isinstance(value, dict):
        for v in value.values():
            found.update(find_placeholders(v))
    elif isinstance(value, list):
        for item in value:
            found.update(find_placeholders(item))
    return found


WASM_NAMESPACE = "wasm"  # store namespace for every wasm; shared by CLI and canister


def registry_path(family: str, version: str | None) -> str:
    """Path of a wasm inside WASM_NAMESPACE: one rule, shared by CLI and canister."""
    return f"{family}@{version or 'main'}.wasm.gz"


def store_key(namespace: str, path: str) -> str:
    """Asset key of a (namespace, path) pair in the `casals-store` store. The
    registry's two-level address maps onto one key, so catalog rows keep their
    `registry_namespace` / `registry_path` whichever store serves them."""
    ns = (namespace or "").strip().strip("/")
    p = (path or "").strip().lstrip("/")
    return f"/{ns}/{p}" if ns else f"/{p}"


BUNDLE_MANIFEST = ".casals-bundle.json"  # metadata inside a bundle; never hashed, never served


def _is_hex64(value) -> bool:
    """A 64-hex digest. Written without ``re`` on purpose: the canister's
    ``re`` (RustPython) lacks ``fullmatch``."""
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)


def bundle_hash(hashes: dict) -> str:
    """The bundle hash of docs/BUNDLES.md: sha256 of the sorted ``sha256sum``
    listing (``"<sha256>  <path>\n"`` per file). One rule, shared by the CLI,
    the conductor and (re-implemented) the browser."""
    text = "".join(f"{hashes[p]}  {p}\n" for p in sorted(hashes) if p != BUNDLE_MANIFEST)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def publish_hashes(sheet: dict) -> dict:
    """``{namespace: bundle sha256}`` for every `registry.bundles` row that
    declares one (in a stored sheet: the bundle last uploaded / shipped)."""
    out = {}
    for entry in (sheet.get("registry") or {}).get("bundles") or []:
        if isinstance(entry, dict) and entry.get("path") and entry.get("sha256"):
            out[str(entry["path"])] = str(entry["sha256"]).strip().lower()
    return out


def store_namespace_prefix(namespace: str) -> str:
    """Key prefix under which every file of ``namespace`` lives in the store."""
    ns = (namespace or "").strip().strip("/")
    return f"/{ns}/" if ns else "/"


def wasm_ref(s: str) -> tuple[str, str | None]:
    """Split a wasm reference into ``(family, version|None)``."""
    text = (s or "").strip()
    if "@" in text:
        family, version = text.split("@", 1)
        return family, version
    return text, None


def strip_comments(obj: Any) -> Any:
    """A copy of ``obj`` without its ``$comment`` keys, at any depth."""
    if isinstance(obj, dict):
        return {k: strip_comments(v) for k, v in obj.items() if not _is_comment_key(k)}
    if isinstance(obj, list):
        return [strip_comments(v) for v in obj]
    return obj


def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, compact separators, ASCII-only, no
    ``$comment`` keys. Comments never reach the conductor or the sheet hash."""
    return json.dumps(strip_comments(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sheet_hash(sheet: dict) -> str:
    """SHA-256 hex digest of the sheet's canonical JSON."""
    return hashlib.sha256(canonical_json(sheet).encode("utf-8")).hexdigest()


def environments(sheet: dict) -> list[str]:
    """Return environment names declared in the sheet."""
    envs = sheet.get("environments")
    if not isinstance(envs, dict):
        return []
    return sorted(envs.keys())


def env_block(sheet: dict, env: str) -> dict:
    """Return ``environments.<env>`` or an empty dict."""
    envs = sheet.get("environments")
    if not isinstance(envs, dict):
        return {}
    block = envs.get(env)
    return block if isinstance(block, dict) else {}


def env_monitor(sheet: dict, env: str) -> dict | None:
    """``environments.<env>.monitor`` as ``{"principal", "url"}`` (the
    monitor's base URL, no trailing slash): the sheet's, else the hosted one on
    ``ic`` with an empty principal. ``None`` for ``"monitor": false`` or a local network."""
    env_cfg = env_block(sheet, env)
    hosted = {"url": HOSTED_MONITOR_URL} if env_cfg.get("network") == "ic" else None
    block = env_cfg.get("monitor", hosted)
    if not isinstance(block, dict):
        return None
    return {
        "principal": (block.get("principal") or "").strip(),
        "url": (block.get("url") or "").strip().rstrip("/"),
    }


def env_public_read(sheet: dict, env: str) -> bool:
    """``environments.<env>.public_read``: anonymous callers may read the
    orchestra. Missing is ``False``."""
    return env_block(sheet, env).get("public_read") is True


def env_controller_grants(sheet: dict, env: str) -> bool:
    """``environments.<env>.controller_grants``: the Batons accept controller-grant
    proposals. Missing is ``False``; validation refuses it on ``production``."""
    return env_block(sheet, env).get("controller_grants") is True


def declared_subnet(spec: dict | None) -> tuple[str, str]:
    """``(subnet, subnet_type)`` written on one section or stand. Missing is empty."""
    if not isinstance(spec, dict):
        return ("", "")
    return ((spec.get("subnet") or "").strip(), (spec.get("subnet_type") or "").strip())


def target_subnet(section: dict | None, stand: dict | None) -> tuple[str, str]:
    """Where new canisters in ``stand`` are created.

    Precedence: stand subnet principal, stand subnet type, section principal,
    section type. An explicit principal on the same object drops that object's
    type. ``("", "")`` means the conductor's own subnet.
    """
    dsub, dtype = declared_subnet(stand)
    if dsub:
        return (dsub, "")
    if dtype:
        return ("", dtype)
    ssub, stype = declared_subnet(section)
    if ssub:
        return (ssub, "")
    if stype:
        return ("", stype)
    return ("", "")


def subnet_selection_active(sheet: dict, env: str) -> bool:
    """Sheet placement applies on the IC. A local replica is one subnet."""
    network = (env_block(sheet, env).get("network") or "").strip().lower()
    return network != "local"


def placement_for(sheet: dict, env: str, section_name: str, stand_name: str) -> tuple[str, str] | None:
    """Resolved placement for a sheet stand, or ``None`` when this create should
    use the conductor's subnet (local network, or a conductor/governance canister
    that the sheet does not place)."""
    if not subnet_selection_active(sheet, env):
        return None
    section_name = (section_name or "").strip()
    stand_name = (stand_name or "").strip()
    for section in sheet.get("sections") or []:
        if not isinstance(section, dict) or (section.get("name") or "").strip() != section_name:
            continue
        for stand in section.get("stands") or []:
            if isinstance(stand, dict) and (stand.get("name") or "").strip() == stand_name:
                return target_subnet(section, stand)
        return target_subnet(section, {})
    return None


def canister_names(sheet: dict) -> list[str]:
    """Return every canister name in sheet order."""
    return [name for _, _, name, _ in _iter_named_canisters(sheet)]


def find_canister(sheet: dict, name: str) -> tuple[dict, dict, dict, str] | None:
    """Return ``(section, stand, canister, logical_name)`` or ``None``."""
    for section, stand, cname, canister in _iter_named_canisters(sheet):
        if cname == name:
            return section, stand, canister, cname
    return None


def stand_of(sheet: dict, name: str) -> dict | None:
    """Return the stand dict containing ``name``, or ``None``."""
    found = find_canister(sheet, name)
    if not found:
        return None
    return found[1]


def baton_hand_off_mode(baton) -> str:
    """`""` (no hand-off), `"co"` (`hand_off: true`) or `"sole"`."""
    if not isinstance(baton, dict):
        return ""
    v = baton.get("hand_off")
    if v == HAND_OFF_SOLE:
        return HAND_OFF_SOLE
    return "co" if v is True else ""


def baton_manages(stand: dict) -> list[dict]:
    """Stand members named by `baton.manages`: a list of roles, or `"*"` for
    every member but the baton itself (numbered, runtime-minted ones included)."""
    baton = stand.get("baton")
    if not isinstance(baton, dict):
        return []
    manages = baton.get("manages")
    if manages == "*":
        return [c for c in stand.get("canisters") or []
                if isinstance(c, dict) and not (c.get("name") or "").endswith("-baton")]
    if not isinstance(manages, list):
        return []
    out: list[dict] = []
    for role in manages:
        for m in stand_members(stand, role):
            if m not in out:
                out.append(m)
    return out


def sole_managed_names(stand: dict) -> set[str]:
    """Names of members whose only IC controller, after install, is the baton
    (plus `$this` when the member lists it). Empty unless `hand_off` is `"sole"`."""
    if baton_hand_off_mode((stand or {}).get("baton")) != HAND_OFF_SOLE:
        return set()
    return {(m.get("name") or "") for m in baton_manages(stand)}


def baton_managed_members(stand: dict) -> list[dict]:
    """Stand members the baton controls (co- or sole): `baton.manages` when `hand_off` is set."""
    if not baton_hand_off_mode(stand.get("baton")) or stand_member(stand, "baton") is None:
        return []
    return baton_manages(stand)


def baton_commanders(baton: dict) -> list[dict]:
    """`baton.commanders` normalized to `[{principal, weight}]`, sorted by principal.
    A bare principal weighs 1; `{"principal": "$multisig", "weight": 2}` can pass
    the threshold alone."""
    out: dict[str, int] = {}
    for entry in (baton or {}).get("commanders") or []:
        if isinstance(entry, dict):
            p = str(entry.get("principal") or "").strip()
            try:
                w = int(entry.get("weight", 1))
            except (TypeError, ValueError):
                w = 1
        else:
            p, w = str(entry or "").strip(), 1
        if p:
            out[p] = max(out.get(p, 0), w)
    return [{"principal": p, "weight": out[p]} for p in sorted(out)]


def stand_member(stand: dict, role: str) -> dict | None:
    """The canister in ``stand`` playing ``role``: name suffix `-<role>`
    (`-baton`, `-token`, …); for `backend`/`frontend` the `kind` also counts,
    batons excluded."""
    role = (role or "").strip().lower()
    if not role:
        return None
    canisters = [c for c in (stand.get("canisters") or []) if isinstance(c, dict)]
    for canister in canisters:
        if canister.get("name", "").endswith("-" + role):
            return canister
    if role in ("backend", "frontend"):
        for canister in canisters:
            if canister.get("kind") == role and not canister.get("name", "").endswith("-baton"):
                return canister
    return None


def stand_members(stand: dict, role: str) -> list[dict]:
    """Every canister in ``stand`` playing ``role``, numbered ones included
    (`-worker` matches `alpha-worker-1`, `alpha-worker-2`)."""
    role = (role or "").strip().lower()
    if not role:
        return []
    one = stand_member(stand, role)
    out = [one] if one else []
    for c in stand.get("canisters") or []:
        if not isinstance(c, dict) or c is one:
            continue
        head, _, tail = c.get("name", "").rpartition("-")
        if tail.isdigit() and head.endswith("-" + role):
            out.append(c)
    return out


def iter_canisters(sheet: dict) -> Iterator[tuple[dict, dict, str, dict]]:
    """Yield ``(section, stand, name, canister)`` for every declared canister.

    Conductor entries appear under synthetic section ``Casals`` / stand
    ``conductor``; governance ``multisig`` under ``System`` / ``governance``.
    """
    return _iter_named_canisters(sheet)


def resolve(sheet: dict, env: str, ctx: ResolveContext) -> dict:
    """Return a deep copy of ``sheet`` with all placeholders resolved."""
    result, _unresolved = resolve_partial(sheet, env, ctx, partial=False)
    return result


def resolve_partial(
    sheet: dict,
    env: str,
    ctx: ResolveContext,
    *,
    partial: bool = True,
) -> tuple[dict, set[str]]:
    """Resolve placeholders; when ``partial`` is True, leave unknowns in place."""
    unresolved: set[str] = set()
    env_data = _env_lookup_root(sheet, env, ctx)

    def resolve_value(value: Any, path: str, stand: dict | None, this: str | None = None) -> Any:
        if isinstance(value, dict):
            return {k: resolve_value(v, f"{path}.{k}", stand, this) for k, v in value.items()}
        if isinstance(value, list):
            return [resolve_value(v, f"{path}[{i}]", stand, this) for i, v in enumerate(value)]
        if not isinstance(value, str):
            return value
        tokens = find_placeholder_tokens(value)
        if not tokens:
            return value
        if len(tokens) == 1 and value == tokens[0]:
            try:
                return _resolve_token(tokens[0], path, stand, env_data, ctx, this)
            except UnresolvedPlaceholder as exc:
                if partial:
                    unresolved.add(exc.name)
                    return value
                raise
        out = value
        for token in sorted(set(tokens), key=len, reverse=True):  # `$env.a.bc` before its prefix `$env.a.b`
            try:
                replacement = _resolve_token(token, path, stand, env_data, ctx, this)
            except UnresolvedPlaceholder as exc:
                if partial:
                    unresolved.add(exc.name)
                    continue
                raise
            if not isinstance(replacement, (str, int, float, bool)) and replacement is not None:
                raise UnresolvedPlaceholder(token, path)
            out = out.replace(token, _as_text(replacement))
        return out

    copied = json.loads(json.dumps(sheet))
    for section, stand, name, canister in _iter_named_canisters(copied):
        _resolve_canister_tree(canister, "canister", stand, resolve_value, name)
    if isinstance(copied.get("conductor"), dict):
        for key in CONDUCTOR_KEYS:
            block = copied["conductor"].get(key)
            if isinstance(block, dict):
                _resolve_canister_tree(block, f"conductor.{key}", None, resolve_value, CONDUCTOR_NAMES[key])
        if "commanders" in copied["conductor"]:
            copied["conductor"]["commanders"] = resolve_value(
                copied["conductor"]["commanders"], "conductor.commanders", None
            )
        if "settings" in copied["conductor"]:
            copied["conductor"]["settings"] = resolve_value(
                copied["conductor"]["settings"], "conductor.settings", None
            )
    gov = copied.get("governance")
    if isinstance(gov, dict) and isinstance(gov.get("multisig"), dict):
        _resolve_canister_tree(gov["multisig"], "governance.multisig", None, resolve_value, MULTISIG_NAME)
    if isinstance(copied.get("domains"), list):
        copied["domains"] = resolve_value(copied["domains"], "domains", None)
    if isinstance(copied.get("cycles"), dict):
        copied["cycles"] = resolve_value(copied["cycles"], "cycles", None)
    for i, section in enumerate(copied.get("sections") or []):
        if not isinstance(section, dict):
            continue
        spath = f"sections[{i}]"
        if "commanders" in section:
            section["commanders"] = resolve_value(section["commanders"], f"{spath}.commanders", None)
        for field in ("subnet", "subnet_type"):
            if field in section:
                section[field] = resolve_value(section[field], f"{spath}.{field}", None)
        tmpl = section_arrangement(section)
        if isinstance(tmpl, dict):
            akey = arrangement_field(section)
            for j, canister in enumerate(tmpl.get("canisters") or []):
                if isinstance(canister, dict):
                    # `$this` stays a token too: the member is rendered per stand later
                    _resolve_canister_tree(
                        canister, f"{spath}.{akey}.canisters[{j}]", TEMPLATE_STAND, resolve_value, None
                    )
            if "controllers" in tmpl:
                tmpl["controllers"] = resolve_value(
                    tmpl["controllers"], f"{spath}.{akey}.controllers", TEMPLATE_STAND
                )
            if "commanders" in tmpl:
                tmpl["commanders"] = resolve_value(
                    tmpl["commanders"], f"{spath}.{akey}.commanders", TEMPLATE_STAND
                )
            if "created_by" in tmpl:
                tmpl["created_by"] = resolve_value(
                    tmpl["created_by"], f"{spath}.{akey}.created_by", None
                )
            for field in ("subnet", "subnet_type"):
                if field in tmpl:
                    tmpl[field] = resolve_value(tmpl[field], f"{spath}.{akey}.{field}", TEMPLATE_STAND)
        for j, stand in enumerate(section.get("stands") or []):
            if not isinstance(stand, dict):
                continue
            stpath = f"{spath}.stands[{j}]"
            if "commanders" in stand:
                stand["commanders"] = resolve_value(stand["commanders"], f"{stpath}.commanders", stand)
            for field in ("subnet", "subnet_type"):
                if field in stand:
                    stand[field] = resolve_value(stand[field], f"{stpath}.{field}", stand)
            if isinstance(stand.get("baton"), dict):
                stand["baton"] = resolve_value(stand["baton"], f"{stpath}.baton", stand)
            for k, canister in enumerate(stand.get("canisters") or []):
                if isinstance(canister, dict):
                    _resolve_canister_tree(
                        canister, f"{stpath}.canisters[{k}]", stand, resolve_value, canister.get("name")
                    )
    _materialize_ic_domains(copied)
    return copied, unresolved


IC_DOMAINS_FILE = "/.well-known/ic-domains"


def _materialize_ic_domains(sheet: dict) -> None:
    """A frontend named in `domains` serves `/.well-known/ic-domains` listing its
    hosts (the gateway reads it to register a custom domain). It is derived here
    so the hosts live in the sheet, never in a dist. Wildcards and empty hosts
    (an environment without a domain) are skipped."""
    hosts: dict[str, list[str]] = {}
    for dom in sheet.get("domains") or []:
        host = (dom.get("host") or "").strip() if isinstance(dom, dict) else ""
        if host and "*" not in host and dom.get("canister"):
            hosts.setdefault(dom["canister"], []).append(host)
    for name, names in hosts.items():
        found = find_canister(sheet, name)
        if found and found[2].get("kind") == "frontend":
            found[2].setdefault("files", {})[IC_DOMAINS_FILE] = "\n".join(names) + "\n"


def validate(sheet: dict, env: str | None = None) -> list[str]:
    """Validate structural sheet v2 rules; return human-readable error messages."""
    errors: list[str] = []

    if not isinstance(sheet, dict):
        return ["sheet must be a JSON object"]
    if sheet.get("version") != SCHEMA_VERSION:
        errors.append(f"version must be {SCHEMA_VERSION}")

    names: dict[str, str] = {}
    env_names = environments(sheet)
    env_targets = [env] if env else env_names

    _validate_environments(sheet, env_targets, errors)
    _validate_registry(sheet, env, errors)
    _validate_cycles_block(sheet.get("cycles"), "cycles", errors)
    for kind in ("backend", "frontend"):
        if kind in (sheet.get("cycles") or {}):
            _validate_cycles_block(sheet["cycles"][kind], f"cycles.{kind}", errors)
    _validate_snapshots_block(sheet.get("snapshots"), errors)
    _validate_limits_block(sheet.get("limits"), "limits", errors, top=True)
    conductor = sheet.get("conductor")
    if not isinstance(conductor, dict):
        errors.append("conductor must be an object")
    else:
        for key in CONDUCTOR_KEYS:
            path = f"conductor.{key}"
            block = conductor.get(key)
            if block is None and key not in REQUIRED_CONDUCTOR_KEYS:
                continue
            if not isinstance(block, dict):
                errors.append(
                    f"{path} must be an object"
                    + (" (the casals-store canister; see issue #48)" if key == STORE_CONDUCTOR_KEY else "")
                )
                continue
            cname = CONDUCTOR_NAMES[key]
            _register_name(names, cname, path, errors)
            _validate_canister(block, path, errors, in_sections=False)
            _check_raw_principals(block, path, errors)
        if "wasms" in conductor:
            errors.append("conductor.wasms was renamed to conductor.store")
        if isinstance(conductor.get("store"), dict) and (conductor["store"].get("kind") or "frontend") != "frontend":
            errors.append("conductor.store.kind must be frontend (a certified-assets canister)")
        for key in LEGACY_CONDUCTOR_KEYS:
            if key in conductor:
                errors.append(
                    f"conductor.{key} is no longer supported: the file-registry was replaced by the "
                    "casals-store canister (conductor.store); remove the block and its registry.wasms row"
                )
        if "commanders" in conductor:
            _validate_commanders(conductor["commanders"], "conductor.commanders", errors)

    governance = sheet.get("governance")
    if governance is not None:
        if not isinstance(governance, dict):
            errors.append("governance must be an object")
        else:
            multisig = governance.get("multisig")
            if not isinstance(multisig, dict):
                errors.append("governance.multisig must be an object")
            else:
                _register_name(names, MULTISIG_NAME, "governance.multisig", errors)
                _validate_canister(multisig, "governance.multisig", errors, in_sections=False)
                _check_raw_principals(multisig, "governance.multisig", errors)
            for key in governance:
                if key != "multisig":
                    errors.append(f"governance.{key}: unknown field")

    sections = sheet.get("sections")
    if not isinstance(sections, list):
        errors.append("sections must be a list")
        sections = []

    for si, section in enumerate(sections):
        spath = f"sections[{si}]"
        if not isinstance(section, dict):
            errors.append(f"{spath} must be an object")
            continue
        _check_raw_principals(section, spath, errors)
        _validate_subnet_fields(section, spath, errors)
        if "commanders" in section:
            _validate_commanders(section["commanders"], f"{spath}.commanders", errors)
        if "stand_template" in section or "arrangement" in section:
            errors.append(
                f"{spath}: a section's new-stand configuration is arrangements.stand_template"
            )
        if "arrangements" in section:
            block = section["arrangements"]
            if not isinstance(block, dict):
                errors.append(f"{spath}.arrangements must be an object")
            else:
                _validate_stand_template(
                    block.get("stand_template"), spath, names, errors, key="arrangements.stand_template"
                )
        for sj, stand in enumerate(section.get("stands") or []):
            stpath = f"{spath}.stands[{sj}]"
            if not isinstance(stand, dict):
                errors.append(f"{stpath} must be an object")
                continue
            _check_raw_principals(stand, stpath, errors)
            _validate_subnet_fields(stand, stpath, errors)
            _validate_limits_block(stand.get("limits"), f"{stpath}.limits", errors)
            if "commanders" in stand:
                _validate_commanders(stand["commanders"], f"{stpath}.commanders", errors)
            if "baton" in stand and stand["baton"] is not None:
                _validate_baton(stand["baton"], f"{stpath}.baton", errors, stand)
            for ck, canister in enumerate(stand.get("canisters") or []):
                cpath = f"{stpath}.canisters[{ck}]"
                if not isinstance(canister, dict):
                    errors.append(f"{cpath} must be an object")
                    continue
                cname = canister.get("name")
                if isinstance(cname, str):
                    _register_name(names, cname, cpath, errors)
                _validate_canister(
                    canister, cpath, errors, in_sections=True,
                    sole_managed=isinstance(cname, str) and cname in sole_managed_names(stand),
                )
                _check_raw_principals(canister, cpath, errors)
            if isinstance(stand.get("baton"), dict):
                _check_raw_principals(stand["baton"], f"{stpath}.baton", errors)

    if isinstance(conductor, dict):
        backend = conductor.get("backend")
        if isinstance(backend, dict):
            _validate_lockout_conductor(backend.get("controllers"), conductor.get("commanders"), errors)
    _validate_lockout_self_only(sheet, names, errors)

    _validate_domains(sheet.get("domains"), names, errors)
    _validate_env_principals(sheet, errors)

    for target_env in env_targets:
        _validate_published_access_codes(sheet, target_env, errors)
        _validate_placeholders_for_env(sheet, target_env, names, errors)

    return errors


# ── internal helpers ────────────────────────────────────────────────────────


def _iter_named_canisters(sheet: dict):
    conductor = sheet.get("conductor")
    if isinstance(conductor, dict):
        section = {"name": SYNTHETIC_SECTION_CONDUCTOR}
        stand = {"name": SYNTHETIC_STAND_CONDUCTOR}
        for key in CONDUCTOR_KEYS:
            block = conductor.get(key)
            if isinstance(block, dict):
                yield section, stand, CONDUCTOR_NAMES[key], block
    governance = sheet.get("governance")
    if isinstance(governance, dict):
        multisig = governance.get("multisig")
        if isinstance(multisig, dict):
            section = {"name": SYNTHETIC_SECTION_GOVERNANCE}
            stand = {"name": SYNTHETIC_STAND_GOVERNANCE}
            yield section, stand, MULTISIG_NAME, multisig
    for section in sheet.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for stand in section.get("stands") or []:
            if not isinstance(stand, dict):
                continue
            for canister in stand.get("canisters") or []:
                if isinstance(canister, dict):
                    yield section, stand, canister.get("name", ""), canister


def _register_name(names: dict[str, str], name: str, path: str, errors: list[str]) -> None:
    if not name:
        errors.append(f"{path}.name is required")
        return
    if name in names:
        errors.append(f"{path}.name duplicates canister {name!r} (first at {names[name]})")
    else:
        names[name] = path


def _validate_canister(canister: dict, path: str, errors: list[str], *, in_sections: bool,
                       sole_managed: bool = False) -> None:
    mode = canister.get("mode", "managed")
    if mode not in MODES:
        errors.append(f"{path}.mode must be one of {sorted(MODES)}")
    kind = canister.get("kind")
    if kind not in KINDS:
        errors.append(f"{path}.kind must be one of {sorted(KINDS)}")
    wasm = canister.get("wasm")
    if not isinstance(wasm, str) or not _is_wasm_ref(wasm):
        errors.append(f"{path}.wasm must be family or family@version")
    upgrade = canister.get("upgrade", "upgrade")
    if upgrade not in UPGRADES:
        errors.append(f"{path}.upgrade must be one of {sorted(UPGRADES)}")
    if upgrade == "reinstall" and not canister.get("allow_destructive"):
        errors.append(f"{path}: upgrade reinstall requires allow_destructive: true")
    if canister.get("retire") is True and not canister.get("allow_destructive"):
        errors.append(f"{path}: retire: true requires allow_destructive: true")
    controllers = canister.get("controllers")
    if not isinstance(controllers, list) or not controllers:
        errors.append(f"{path}.controllers must be a non-empty list")
    elif not all(isinstance(c, str) and c.strip() for c in controllers):
        errors.append(f"{path}.controllers entries must be non-empty strings")
    elif (canister.get("name") or "").endswith("-baton"):
        # A baton exists so that upgrades of its stand need its commanders'
        # approval. Casals as IC controller could reinstall the baton and void
        # that; Casals only ever operates it as `top_commander`. Casals installs
        # the baton at creation and then drops itself (set_controllers, self last).
        if "$self" in controllers:
            errors.append(
                f"{path}.controllers must not include $self: Casals operates a baton as top_commander, "
                "never as IC controller (baton upgrades go through the multisig)"
            )
        # The baton is the only path to upgrade its stand; the one key that can
        # reinstall a broken baton is the orchestra's multisig (the signers).
        if "$multisig" not in controllers:
            errors.append(
                f"{path}.controllers must include $multisig: only the governance multisig "
                "may reinstall a baton (declare governance.multisig)"
            )
    if "commanders" in canister:
        _validate_commanders(canister["commanders"], f"{path}.commanders", errors)
    if "grants" in canister:
        _validate_asset_grants(canister["grants"], f"{path}.grants", errors)
    if "config" in canister:
        if not isinstance(canister["config"], list):
            errors.append(f"{path}.config must be a list")
        else:
            for i, entry in enumerate(canister["config"]):
                _validate_config_entry(entry, f"{path}.config[{i}]", errors)
    if "health" in canister:
        _validate_health(canister["health"], f"{path}.health", errors)
    if "cycles" in canister and isinstance(canister["cycles"], dict):
        _validate_cycles_block(canister["cycles"], f"{path}.cycles", errors)
    if in_sections and not canister.get("name"):
        errors.append(f"{path}.name is required")
    if "content" in canister and not (isinstance(canister["content"], str) and canister["content"].strip()):
        errors.append(f"{path}.content must be a registry.bundles path")
    files = canister.get("files")
    if files is not None and not (
        isinstance(files, dict)
        and all(isinstance(k, str) and k.startswith("/") and isinstance(v, str) for k, v in files.items())
    ):
        errors.append(f"{path}.files must map '/key' to text")
    elif isinstance(files, dict):
        from casals_cli.bundle import BundleError, check_path  # bundle imports this module

        for key in files:
            try:
                check_path(key[1:])
            except BundleError:
                errors.append(f"{path}.files: {key!r} must be '/' and a path of named segments (no '', '.' or '..')")
    if "content" in canister or files:
        if kind != "frontend":
            errors.append(f"{path}: content/files are for kind frontend")
        if isinstance(controllers, list) and "$self" not in controllers and not sole_managed:
            errors.append(f"{path}: content/files need $self among controllers (Casals writes the assets)")
    if "optional" in canister and not isinstance(canister["optional"], bool):
        errors.append(f"{path}.optional must be a boolean")
    if "public" in canister and not isinstance(canister["public"], bool):
        errors.append(f"{path}.public must be a boolean")
    if "{n}" in (canister.get("name") or "") and not canister.get("optional"):
        errors.append(f"{path}.name: numbered members ({{n}}) must be optional")


_ASSET_PERMISSIONS = {"Commit", "Prepare", "ManagePermissions"}


def _validate_asset_grants(value: Any, path: str, errors: list[str]) -> None:
    """Permissions Casals grants on this canister while it still controls it.

    Used so a stand's backend holds certified-assets ``Commit`` before sole
    hand-off. The installer only checks that list; being an IC controller
    does not satisfy it.
    """
    if not isinstance(value, list):
        errors.append(f"{path} must be a list")
        return
    for i, grant in enumerate(value):
        gp = f"{path}[{i}]"
        if not isinstance(grant, dict):
            errors.append(f"{gp} must be an object")
            continue
        if not isinstance(grant.get("principal"), str) or not grant["principal"].strip():
            errors.append(f"{gp}.principal must be a string")
        if grant.get("permission") not in _ASSET_PERMISSIONS:
            errors.append(f"{gp}.permission must be one of {sorted(_ASSET_PERMISSIONS)}")


def _validate_config_entry(entry: Any, path: str, errors: list[str]) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{path} must be an object")
        return
    if not isinstance(entry.get("method"), str):
        errors.append(f"{path}.method must be a string")
    if "args" not in entry:
        errors.append(f"{path}.args is required")
    if "converged_when" in entry:
        _validate_converged_when(entry["converged_when"], f"{path}.converged_when", errors)


def _validate_converged_when(value: Any, path: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return
    if not isinstance(value.get("query"), str):
        errors.append(f"{path}.query must be a string")
    if "equals_args" in value and not isinstance(value["equals_args"], bool):
        errors.append(f"{path}.equals_args must be a boolean")
    if "contains" in value and not isinstance(value["contains"], dict):
        errors.append(f"{path}.contains must be an object")
    if sum(k in value for k in ("equals_args", "contains", "equals")) > 1:
        errors.append(f"{path}: use one of equals_args, contains, equals")


def _validate_health(value: Any, path: str, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append(f"{path} must be a list")
        return
    for i, entry in enumerate(value):
        ep = f"{path}[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{ep} must be an object")
            continue
        has_query = "query" in entry
        has_http = "http" in entry
        if has_query == has_http:
            errors.append(f"{ep} must have exactly one of query or http")
            continue
        if has_query:
            if not isinstance(entry.get("query"), str):
                errors.append(f"{ep}.query must be a string")
            if "expect" not in entry:
                errors.append(f"{ep}.expect is required for query health checks")
        if has_http:
            if not isinstance(entry.get("http"), str):
                errors.append(f"{ep}.http must be a string")
            status = entry.get("status")
            if not isinstance(status, int):
                errors.append(f"{ep}.status must be an integer")


def _validate_subnet_fields(spec: dict, path: str, errors: list[str]) -> None:
    """``subnet`` is a principal (or ``$principal:`` alias); ``subnet_type`` is a CMC type."""
    for field in ("subnet", "subnet_type"):
        if field in spec and spec[field] is not None and not isinstance(spec[field], str):
            errors.append(f"{path}.{field} must be a string")


def _validate_commanders(value: Any, path: str, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append(f"{path} must be a list")
        return
    for i, entry in enumerate(value):
        ep = f"{path}[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{ep} must be an object")
            continue
        if not isinstance(entry.get("principal"), str):
            errors.append(f"{ep}.principal must be a string")
        if not isinstance(entry.get("permissions"), str):
            errors.append(f"{ep}.permissions must be a string")
        else:
            try:
                bad = unknown_permission_keys(entry.get("permissions"))
            except ValueError as exc:
                errors.append(f"{ep}.permissions: {exc}")
            else:
                if bad:
                    errors.append(f"{ep}.permissions: unknown permission: {', '.join(bad)}")
        if "calls" in entry and entry["calls"] is not None:
            _validate_calls(entry["calls"], f"{ep}.calls", errors)


def _validate_calls(calls: Any, path: str, errors: list[str]) -> None:
    """A commander's `calls`: what a `canister.call` grant may call, `[{"canister": ..., "method": ...}]`. A method
    that starts with `__` is refused: shell and browse have permissions of their own."""
    if not isinstance(calls, list):
        errors.append(f"{path} must be a list of {{\"canister\", \"method\"}}")
        return
    for i, call in enumerate(calls):
        if not (isinstance(call, dict) and isinstance(call.get("canister"), str) and call["canister"].strip()
                and isinstance(call.get("method"), str) and call["method"].strip()):
            errors.append(f"{path}[{i}] must be {{\"canister\": <id or $canister:name>, \"method\": <name>}}")
        elif call["method"].strip().startswith("__"):
            errors.append(f"{path}[{i}].method: {call['method']!r} starts with '__' (shell and browse have their "
                          "own permissions)")


def _validate_baton(value: Any, path: str, errors: list[str], stand: dict | None = None) -> None:
    """`baton` is policy only: the baton canister is a regular `-baton` member of the stand."""
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return
    for field in ("commanders", "threshold", "manages", "hand_off"):
        if field not in value:
            errors.append(f"{path}.{field} is required")
    cmds = value.get("commanders")
    if cmds is not None:
        if not isinstance(cmds, list) or not cmds:
            errors.append(f"{path}.commanders must be a non-empty list")
        else:
            for i, entry in enumerate(cmds):
                ep = f"{path}.commanders[{i}]"
                if isinstance(entry, str):
                    if not entry.strip():
                        errors.append(f"{ep} must be a principal or placeholder")
                elif isinstance(entry, dict):
                    if not (isinstance(entry.get("principal"), str) and entry["principal"].strip()):
                        errors.append(f"{ep}.principal must be a string")
                    w = entry.get("weight", 1)
                    if not isinstance(w, int) or isinstance(w, bool) or w < 1:
                        errors.append(f"{ep}.weight must be a positive integer")
                    for k in entry:
                        if k not in ("principal", "weight"):
                            errors.append(f"{ep}.{k}: unknown field")
                else:
                    errors.append(f"{ep} must be a principal or {{principal, weight}}")
    threshold = value.get("threshold")
    if threshold is not None and (not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 1):
        errors.append(f"{path}.threshold must be a positive integer")
    elif isinstance(threshold, int) and isinstance(cmds, list) and cmds:
        total = sum(c["weight"] for c in baton_commanders(value))
        if threshold > total:
            errors.append(f"{path}.threshold {threshold} exceeds the commanders' total weight {total}")
    manages = value.get("manages")
    if manages is not None and manages != "*" and not (
        isinstance(manages, list) and all(isinstance(r, str) and r.strip() for r in manages)
    ):
        errors.append(f"{path}.manages must be a list of member roles or \"*\"")
    hand_off = value.get("hand_off")
    if "hand_off" in value and not (isinstance(hand_off, bool) or hand_off == HAND_OFF_SOLE):
        errors.append(f"{path}.hand_off must be true, false or \"{HAND_OFF_SOLE}\"")
    if stand is not None:
        member = stand_member(stand, "baton")
        if member is None:
            errors.append(f"{path}: stand has no '-baton' canister")
        elif (member.get("install_arg") or {}).get("top_commander") != "$self":
            errors.append(f"{path}: the baton canister's install_arg.top_commander must be $self (Casals configures it)")
        if hand_off == HAND_OFF_SOLE and member is not None:
            # Sole hand-off: after install the baton (plus the member itself, when it
            # keeps `$this`) is the controller. Casals (`$self`) would be a way
            # around the baton's approvals. A sheet may still list `$deployer`
            # (this demo orchestra does, so the deploying identity can reach
            # every canister). A frontend may still declare content/files:
            # Casals writes them while provisioning, then leaves.
            for m in baton_manages(stand):
                mname = m.get("name") or "?"
                ctls = m.get("controllers") if isinstance(m.get("controllers"), list) else []
                if "$self" in ctls:
                    errors.append(
                        f"{path}: hand_off \"{HAND_OFF_SOLE}\" but managed member {mname} lists $self "
                        "among its controllers (the baton, and optionally $this, control it)"
                    )


def arrangement_field(section: dict) -> str:
    """``arrangements.stand_template`` when this section has one, else ``""``."""
    if isinstance(section, dict) and "arrangements" in section:
        return "arrangements.stand_template"
    return ""


def replace_section_arrangement(sheet: dict, section_name: str, arrangements) -> dict:
    """Copy ``sheet`` with one section's ``arrangements`` replaced.

    ``arrangements`` is ``{"stand_template": {...}}``, or ``None`` to remove it.
    A top-level ``stand_template`` on that section is dropped.
    """
    name = (section_name or "").strip()
    if not name:
        raise ValueError("section is required")
    out = json.loads(json.dumps(sheet or {}))
    found = None
    for section in out.get("sections") or []:
        if isinstance(section, dict) and (section.get("name") or "") == name:
            found = section
            break
    if found is None:
        raise ValueError(f"unknown section '{name}'")
    found.pop("stand_template", None)
    found.pop("arrangement", None)
    if arrangements is None:
        found.pop("arrangements", None)
        return out
    if not isinstance(arrangements, dict) or not isinstance(arrangements.get("stand_template"), dict):
        raise ValueError("arrangements must be an object with stand_template")
    found["arrangements"] = arrangements
    return out


def section_arrangement(section: dict) -> dict | None:
    """The section's new-stand configuration, or ``None`` when it has none.

    The only sheet syntax is ``arrangements.stand_template``.
    """
    if not isinstance(section, dict):
        return None
    block = section.get("arrangements")
    tmpl = block.get("stand_template") if isinstance(block, dict) else None
    return tmpl if isinstance(tmpl, dict) else None


def _validate_stand_template(value: Any, spath: str, names: dict[str, str], errors: list[str], *, key: str = "stand_template") -> None:
    path = f"{spath}.{key}"
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return
    if not isinstance(value.get("name_pattern"), str):
        errors.append(f"{path}.name_pattern must be a string")
    if not isinstance(value.get("created_by"), str):
        errors.append(f"{path}.created_by must be a string")
    canisters = value.get("canisters")
    if not isinstance(canisters, list) or not canisters:
        errors.append(f"{path}.canisters must be a non-empty list")
    else:
        for i, canister in enumerate(canisters):
            cpath = f"{path}.canisters[{i}]"
            if not isinstance(canister, dict):
                errors.append(f"{cpath} must be an object")
                continue
            cname = canister.get("name")
            if isinstance(cname, str) and "*" not in cname:
                _register_name(names, cname, cpath, errors)
            _validate_canister(
                canister, cpath, errors, in_sections=True,
                sole_managed=(canister.get("name") or "") in sole_managed_names(value),
            )
    if "controllers" in value and not isinstance(value["controllers"], list):
        errors.append(f"{path}.controllers must be a list")
    if "commanders" in value:
        _validate_commanders(value["commanders"], f"{path}.commanders", errors)
    _validate_subnet_fields(value, path, errors)
    _validate_limits_block(value.get("limits"), f"{path}.limits", errors)
    if isinstance(value.get("baton"), dict):
        _validate_baton(value["baton"], f"{path}.baton", errors, value)


def _validate_environments(sheet: dict, env_targets: list[str], errors: list[str]) -> None:
    envs = sheet.get("environments")
    if not isinstance(envs, dict) or not envs:
        errors.append("environments must be a non-empty object")
        return
    for env_name in env_targets:
        block = envs.get(env_name)
        path = f"environments.{env_name}"
        if not isinstance(block, dict):
            errors.append(f"{path} must be an object")
            continue
        if not isinstance(block.get("network"), str):
            errors.append(f"{path}.network is required")
        if "public_read" in block and not isinstance(block["public_read"], bool):
            errors.append(f"{path}.public_read must be true or false")
        if "controller_grants" in block:
            if not isinstance(block["controller_grants"], bool):
                errors.append(f"{path}.controller_grants must be true or false")
            elif block["controller_grants"] and env_name == "production":
                errors.append(f"{path}.controller_grants is not allowed in production")
        if "cycles" in block and isinstance(block["cycles"], dict):
            _validate_cycles_block(block["cycles"], f"{path}.cycles", errors)
        if "monitor" in block:
            _validate_monitor_block(block["monitor"], f"{path}.monitor", errors)
        if "log_viewer" in block and not (isinstance(block["log_viewer"], str) and _is_principal_text(block["log_viewer"])):
            errors.append(f"{path}.log_viewer must be a principal")
        # `bindings` names the ids of adopted canisters: code Casals never installs.
        bindings = block.get("bindings", {})
        if not isinstance(bindings, dict):
            errors.append(f"{path}.bindings must be an object")
            continue
        for cname, cid in bindings.items():
            found = find_canister(sheet, cname)
            if not found or not isinstance(cid, str) or not cid.strip():
                errors.append(f"{path}.bindings.{cname}: unknown canister or empty id")
            elif cid.strip().startswith("$"):
                errors.append(f"{path}.bindings.{cname}: an adopted canister is named by its id, not by {cid.strip()!r}")
            elif (found[2].get("mode") or "managed") != "adopted":
                errors.append(f"{path}.bindings.{cname}: only adopted canisters take a declared id")


def _is_principal_text(text: str) -> bool:
    groups = text.split("-")
    return len(groups[0]) == 5 and all(
        0 < len(g) <= 5 and all(c in "abcdefghijklmnopqrstuvwxyz234567" for c in g) for g in groups
    )


def _validate_monitor_block(block, path: str, errors: list[str]) -> None:
    """``{"principal": <monitor principal>, "url": <monitor base URL>}``. The
    conductor's ``monitor_service_url`` is ``<url>/v1/<conductor id>``. ``false``
    turns off the hosted default."""
    if block is False:
        return
    if not isinstance(block, dict):
        errors.append(f"{path} must be an object or false")
        return
    unknown = sorted(k for k in block if k not in ("principal", "url") and not k.startswith("$"))
    if unknown:
        errors.append(f"{path}: unknown field(s) {', '.join(unknown)}")
    principal = block.get("principal")
    if not isinstance(principal, str) or not _is_principal_text(principal.strip()):
        errors.append(f"{path}.principal must be a principal id")
    url = block.get("url")
    host = url.strip().partition("://")[2].split("/")[0] if isinstance(url, str) else ""
    if not isinstance(url, str) or not url.strip().startswith(("https://", "http://")) or not host or " " in host:
        errors.append(f"{path}.url must be an http(s) URL")
    elif "/v1/" in url:
        errors.append(f"{path}.url is the monitor's base URL; the conductor appends /v1/<conductor id>")


def _is_namespace(ns: str) -> bool:
    """A store folder a bundle is published under: named segments, no '', '.' or '..'."""
    parts = ns.split("/")
    return bool(ns) and "\\" not in ns and all(p not in ("", ".", "..") for p in parts)


def _validate_registry(sheet: dict, env: str | None, errors: list[str]) -> None:
    registry = sheet.get("registry")
    if not isinstance(registry, dict):
        errors.append("registry must be an object")
        return
    wasms = registry.get("wasms")
    if not isinstance(wasms, list) or not wasms:
        errors.append("registry.wasms must be a non-empty list")
        return
    for i, entry in enumerate(wasms):
        path = f"registry.wasms[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{path} must be an object")
            continue
        for field in ("family", "version", "source"):
            if not isinstance(entry.get(field), str):
                errors.append(f"{path}.{field} is required")
    if "publish" in registry:
        errors.append("registry.publish was renamed to registry.bundles")
    bundles = registry.get("bundles", [])
    if not isinstance(bundles, list):
        errors.append("registry.bundles must be a list")
        return
    published = set()
    namespaces: list[str] = []
    for i, entry in enumerate(bundles):
        path = f"registry.bundles[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{path} must be an object")
            continue
        for field in ("path", "source"):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                errors.append(f"{path}.{field} is required")
        ns = str(entry.get("path") or "").strip().strip("/")
        if isinstance(entry.get("path"), str) and entry["path"].strip() and not _is_namespace(ns):
            errors.append(f"{path}.path must name a folder of the store ('a/b', named segments): publishing a "
                          "bundle replaces everything under its path")
        elif ns == WASM_NAMESPACE or ns.startswith(WASM_NAMESPACE + "/"):
            errors.append(f"{path}.path may not be or start with '{WASM_NAMESPACE}/': the store keeps the wasms there")
        else:
            for other in namespaces:
                if ns == other or ns.startswith(other + "/") or other.startswith(ns + "/"):
                    errors.append(f"{path}.path {ns!r} overlaps the bundle path {other!r}: publishing one would "
                                  "replace the other's files")
            namespaces.append(ns)
        declared = entry.get("sha256")
        if declared is not None and not _is_hex64(declared):
            errors.append(f"{path}.sha256 must be a 64-hex bundle hash (docs/BUNDLES.md)")
        published.add(entry.get("path"))
    for _section, _stand, name, canister in iter_canisters(sheet):
        content = canister.get("content")
        if content and content not in published:
            errors.append(f"canister {name}: content '{content}' has no registry.bundles entry")


CREATE_TC_MIN = 0.6  # a creation deposit must cover the IC's fee (0.5 TC on a 13-node subnet) and an install


def _validate_cycles_block(value: Any, path: str, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return
    numeric_keys = (
        "min_balance_tc", "top_up_tc", "budget_tc", "conductor_min_balance_tc", "create_tc",
    )
    for key in numeric_keys:
        if key in value and not isinstance(value[key], (int, float)):
            errors.append(f"{path}.{key} must be a number")
    create = value.get("create_tc")
    if isinstance(create, (int, float)) and create < CREATE_TC_MIN:
        errors.append(f"{path}.create_tc must be at least {CREATE_TC_MIN}: the IC keeps 0.5 TC of every creation on a "
                      "13-node subnet (more on larger ones), and the canister needs the rest to install")
    if "reuse_pool" in value and not isinstance(value["reuse_pool"], bool):
        errors.append(f"{path}.reuse_pool must be a boolean")


SNAPSHOTS_KEEP_MAX = 9  # the IC holds 10 per canister; an upgrade takes one before pruning
LIMITS = ("stand_canisters", "stand_creations_per_day", "canister_topups_per_day", "notification_addresses")
LIMITS_TOP_ONLY = ("notification_addresses",)  # the conductor's src/limits.py, DEFAULTS and ORCHESTRA_ONLY


def _validate_limits_block(value: Any, path: str, errors: list[str], top: bool = False) -> None:
    """What a stand may create without a controller (docs/SHEET.md, `limits`): top-level, on a stand template or on
    a stand."""
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{path} must be an object")
        return
    for key, number in value.items():
        if _is_comment_key(key):
            continue
        if key not in LIMITS:
            errors.append(f"{path}.{key}: unknown limit (known: {', '.join(LIMITS)})")
        elif key in LIMITS_TOP_ONLY and not top:
            errors.append(f"{path}.{key}: set in the top-level limits only")
        elif isinstance(number, bool) or not isinstance(number, int) or number < 0:
            errors.append(f"{path}.{key} must be a whole number from 0")


def _validate_snapshots_block(value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append("snapshots must be an object")
        return
    keep = value.get("keep")
    if keep is not None and (isinstance(keep, bool) or not isinstance(keep, int)
                             or not 1 <= keep <= SNAPSHOTS_KEEP_MAX):
        errors.append(f"snapshots.keep must be a whole number from 1 to {SNAPSHOTS_KEEP_MAX}")


def _validate_domains(value: Any, names: dict[str, str], errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        errors.append("domains must be a list")
        return
    for i, entry in enumerate(value):
        path = f"domains[{i}]"
        if not isinstance(entry, dict):
            errors.append(f"{path} must be an object")
            continue
        if not isinstance(entry.get("host"), str):
            errors.append(f"{path}.host must be a string")
        target = entry.get("canister")
        if not isinstance(target, str):
            errors.append(f"{path}.canister must be a string")
        elif target not in names:
            errors.append(f"{path}.canister refers to unknown canister {target!r}")


def _check_raw_principals(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, str) and _looks_like_raw_principal(value):
        errors.append(
            f"{path}: raw principal {value!r} belongs in environments.<env>.principals"
        )
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_raw_principals(v, f"{path}.{k}", errors)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _check_raw_principals(item, f"{path}[{i}]", errors)


def _looks_like_raw_principal(value: str) -> bool:
    """True when ``value`` is in IC principal text form: dash-separated groups of
    five base32 chars and a 2–3 char tail (a canister id such as `aaaaa-aa`)."""
    segments = value.strip().lower().split("-")
    if len(segments) < 2:
        return False
    body, last = segments[:-1], segments[-1]
    alphabet = set("abcdefghijklmnopqrstuvwxyz234567")
    return (all(len(seg) == 5 and set(seg) <= alphabet for seg in body)
            and 2 <= len(last) <= 3 and set(last) <= alphabet)


def _validate_lockout_conductor(controllers: Any, commanders: Any, errors: list[str]) -> None:
    """Someone other than Casals itself must be able to operate the conductor once the
    sheet is applied: a principal controller, or (when only the multisig controls it)
    a declared conductor commander who can call plan/apply."""
    if not isinstance(controllers, list):
        return
    principal = any(c == "$deployer" or (isinstance(c, str) and c.startswith("$principal:")) for c in controllers)
    if not principal and "$multisig" not in controllers:
        errors.append("conductor.backend.controllers must include $multisig, $principal:*, or $deployer")
    elif not principal and not commanders:
        errors.append(
            "conductor.backend is controlled only by $multisig and conductor.commanders is empty: "
            "after apply nobody but the multisig could call plan/apply"
        )


def _validate_lockout_self_only(sheet: dict, names: dict[str, str], errors: list[str]) -> None:
    for section, stand, cname, canister in _iter_named_canisters(sheet):
        controllers = canister.get("controllers")
        if not isinstance(controllers, list) or len(controllers) != 1:
            continue
        only = controllers[0]
        path = names.get(cname, cname)
        if only == f"$canister:{cname}" or only == "$this":
            errors.append(f"{path}.controllers must not consist only of itself")
        elif only == "$self" and cname == CONDUCTOR_NAMES["backend"]:
            errors.append(f"{path}.controllers must not be only $self")


def _validate_placeholders_for_env(
    sheet: dict, env: str, names: dict[str, str], errors: list[str]
) -> None:
    env_data = env_block(sheet, env)
    principals = env_data.get("principals") or {}
    if not isinstance(principals, dict):
        principals = {}

    def check(value: Any, path: str, stand: dict | None, in_canister: bool = False) -> None:
        if isinstance(value, str):
            for token in find_placeholders(value):
                _check_placeholder(
                    token, path, env, names, principals, env_data, stand, errors, in_canister
                )
        elif isinstance(value, dict):
            for k, v in value.items():
                if _is_comment_key(k):
                    continue
                check(v, f"{path}.{k}", stand, in_canister)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                check(item, f"{path}[{i}]", stand, in_canister)

    # Conductor and governance blocks are yielded by _iter_named_canisters too
    # (on their synthetic stands), so this is the one walk over every canister.
    for section, stand, cname, canister in _iter_named_canisters(sheet):
        base = names.get(cname, cname)
        _walk_for_placeholders(canister, base, stand, check)
    conductor = sheet.get("conductor")
    if isinstance(conductor, dict):
        for field in ("commanders", "settings"):
            if field in conductor:
                check(conductor[field], f"conductor.{field}", None)
    if isinstance(sheet.get("domains"), list):
        check(sheet["domains"], "domains", None)
    if isinstance(sheet.get("cycles"), dict):
        check(sheet["cycles"], "cycles", None)
    for si, section in enumerate(sheet.get("sections") or []):
        if not isinstance(section, dict):
            continue
        if "commanders" in section:
            check(section["commanders"], f"sections[{si}].commanders", None)
        for field in ("subnet", "subnet_type"):
            if field in section:
                check(section[field], f"sections[{si}].{field}", None)
        for sj, stand in enumerate(section.get("stands") or []):
            if not isinstance(stand, dict):
                continue
            stpath = f"sections[{si}].stands[{sj}]"
            if "commanders" in stand:
                check(stand["commanders"], f"{stpath}.commanders", stand)
            for field in ("subnet", "subnet_type"):
                if field in stand:
                    check(stand[field], f"{stpath}.{field}", stand)
            if isinstance(stand.get("baton"), dict):
                check(stand["baton"], f"{stpath}.baton", stand)
        tmpl = section_arrangement(section)
        if isinstance(tmpl, dict):
            akey = arrangement_field(section)
            # `$stand.<role>` inside the arrangement refers to the rendered stand, with every member present.
            sample = instantiate_template_stand(tmpl, "stand", [c.get("name", "").replace("{n}", "1") for c in tmpl.get("canisters") or [] if isinstance(c, dict)])
            for i, canister in enumerate(tmpl.get("canisters") or []):
                if isinstance(canister, dict):
                    _walk_for_placeholders(
                        canister, f"sections[{si}].{akey}.canisters[{i}]", sample, check
                    )
            if isinstance(tmpl.get("baton"), dict):
                check(tmpl["baton"], f"sections[{si}].{akey}.baton", sample)
            for field in ("created_by", "controllers", "subnet", "subnet_type"):
                if field in tmpl:
                    check(tmpl[field], f"sections[{si}].{akey}.{field}", None)
            if "commanders" in tmpl:
                check(tmpl["commanders"], f"sections[{si}].{akey}.commanders", sample)


def _is_comment_key(key: Any) -> bool:
    """`$comment` (and `$comment_*`) entries are prose, not configuration."""
    return isinstance(key, str) and key.startswith("$comment")


def _walk_for_placeholders(obj: Any, path: str, stand: dict | None, check) -> None:
    """Placeholders inside one canister block (`$this` is legal only here)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _is_comment_key(k):
                continue
            check(v, f"{path}.{k}", stand, True)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            check(v, f"{path}[{i}]", stand, True)
    else:
        check(obj, path, stand, True)


def _check_placeholder(
    token: str,
    path: str,
    env: str,
    names: dict[str, str],
    principals: dict,
    env_data: dict,
    stand: dict | None,
    errors: list[str],
    in_canister: bool = False,
) -> None:
    if token == "$deployer":
        if env == "production" and "$deployer" not in principals.values():
            errors.append(
                f"{path}: $deployer is not allowed in production "
                "(unless listed in environments.production.principals)"
            )
        return
    if token == "$this":
        if not in_canister:
            errors.append(f"{path}: $this (the canister's own id) is only meaningful inside a canister block")
        return
    if token.startswith("$principal:"):
        alias = token.split(":", 1)[1]
        if alias not in principals:
            errors.append(
                f"{path}: {token} unresolved in environments.{env}.principals"
            )
        elif is_code_checksum(principals[alias]) and not _is_commander_principal_path(path):
            errors.append(
                f"{path}: {token} is an access-code checksum in environments.{env}.principals; "
                "it may only be used as a commanders[].principal"
            )
        return
    if token.startswith("$canister:"):
        target = token.split(":", 1)[1]
        if target not in names:
            errors.append(f"{path}: {token} refers to unknown canister {target!r}")
        return
    if token.startswith("$stand."):
        role = token.split(".", 1)[1]
        if stand is None:
            errors.append(f"{path}: {token} requires a stand context")
        elif stand_member(stand, role) is None:
            errors.append(f"{path}: {token} has no matching canister in stand")
        return
    if token.startswith("$env."):
        key = token[5:]
        if _env_get(env_data, key) is _MISSING:
            errors.append(
                f"{path}: {token} unresolved in environments.{env}"
            )
        return


_MISSING = object()


def _is_commander_principal_path(path: str) -> bool:
    """True for ``….commanders[<i>].principal`` — the only place an access-code
    alias may appear (baton ``commanders`` are bare principals and do not qualify)."""
    head, sep, tail = path.rpartition(".")
    if sep != "." or tail != "principal":
        return False
    base, br, idx = head.rpartition("[")
    return (br == "[" and idx.endswith("]") and idx[:-1].isdigit()
            and base.endswith(".commanders") and not base.endswith(".baton.commanders"))


def _is_published_access_checksum(value: Any) -> bool:
    """True when ``value`` is a well-formed checksum of a code this repo publishes."""
    if not isinstance(value, str) or not is_code_checksum(value):
        return False
    try:
        canon = normalize_code_checksum(value)
    except ValueError:
        return False
    return canon in PUBLISHED_ACCESS_CODE_CHECKSUMS


def _commander_uses_published_checksum(value: Any, principals: dict) -> bool:
    """A commander principal is either a raw checksum or a ``$principal:`` alias."""
    if _is_published_access_checksum(value):
        return True
    if not isinstance(value, str):
        return False
    token = value.strip()
    if not token.startswith("$principal:"):
        return False
    alias = token.split(":", 1)[1]
    return _is_published_access_checksum(principals.get(alias))


def _iter_commander_principals(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Every ``commanders`` principal in the sheet (orchestra, section, stand, baton)."""
    if isinstance(value, dict):
        for key, child in value.items():
            if _is_comment_key(key):
                continue
            child_path = f"{path}.{key}" if path else key
            if key == "commanders" and isinstance(child, list):
                for i, entry in enumerate(child):
                    entry_path = f"{child_path}[{i}]"
                    if isinstance(entry, str):
                        yield entry_path, entry
                    elif isinstance(entry, dict) and "principal" in entry:
                        yield f"{entry_path}.principal", entry.get("principal")
            else:
                yield from _iter_commander_principals(child, child_path)
    elif isinstance(value, list):
        for i, child in enumerate(value):
            yield from _iter_commander_principals(child, f"{path}[{i}]")


def _validate_published_access_codes(sheet: dict, env: str, errors: list[str]) -> None:
    """Refuse a published access-code checksum on any network other than local.

    The digests live in ``access_code.PUBLISHED_ACCESS_CODE_CHECKSUMS``. The
    error text names the slot, not the code.
    """
    network = (env_block(sheet, env).get("network") or "").strip().lower()
    if network == "local":
        return
    principals = env_block(sheet, env).get("principals")
    if not isinstance(principals, dict):
        principals = {}
    for alias, value in principals.items():
        if _is_comment_key(alias):
            continue
        if _is_published_access_checksum(value):
            errors.append(
                f"environments.{env}.principals.{alias}: access-code checksum is of a code that is public "
                f"and is refused on network {network!r}: mint a new one with `casals code new`"
            )
    for path, principal in _iter_commander_principals(sheet):
        if _commander_uses_published_checksum(principal, principals):
            errors.append(
                f"{path}: access-code checksum is of a code that is public "
                f"and is refused on network {network!r}: mint a new one with `casals code new`"
            )


def _validate_env_principals(sheet: dict, errors: list[str]) -> None:
    """``environments.<env>.principals`` values are principals, placeholders,
    or well-formed access-code checksums (``sha256:<64 hex>``)."""
    envs = sheet.get("environments")
    if not isinstance(envs, dict):
        return
    for env, data in envs.items():
        principals = data.get("principals") if isinstance(data, dict) else None
        if not isinstance(principals, dict):
            continue
        for alias, value in principals.items():
            if is_code_checksum(value):
                try:
                    normalize_code_checksum(value)
                except ValueError as exc:
                    errors.append(f"environments.{env}.principals.{alias}: {exc}")


def _env_get(data: dict, dotted: str) -> Any:
    cur: Any = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _env_lookup_root(sheet: dict, env: str, ctx: ResolveContext) -> dict:
    if ctx.env_values:
        return ctx.env_values
    return env_block(sheet, env)


def _resolve_token(
    token: str,
    path: str,
    stand: dict | None,
    env_data: dict,
    ctx: ResolveContext,
    this: str | None = None,
) -> Any:
    token = _unbrace(token)
    if token == "$multisig":
        cid = ctx.canister_ids.get(MULTISIG_NAME)
        if not cid:
            raise UnresolvedPlaceholder(token, path)
        return cid
    if token == "$this":
        # The canister's own id; a template member keeps the token until rendered.
        if stand is TEMPLATE_STAND:
            return token
        cid = ctx.canister_ids.get(this or "") if this else None
        if not cid:
            raise UnresolvedPlaceholder(token, path)
        return cid
    if token == "$self":
        if not ctx.self_id:
            raise UnresolvedPlaceholder(token, path)
        return ctx.self_id
    if token == "$deployer":
        if not ctx.deployer:
            raise UnresolvedPlaceholder(token, path)
        return ctx.deployer
    if token.startswith("$canister:"):
        name = token.split(":", 1)[1]
        cid = ctx.canister_ids.get(name)
        if not cid:
            raise UnresolvedPlaceholder(token, path)
        return cid
    if token.startswith("$stand."):
        if stand is TEMPLATE_STAND:
            return token  # a template is rendered per stand later; keep the token
        if stand is None:
            raise UnresolvedPlaceholder(token, path)
        role = token.split(".", 1)[1]
        member = stand_member(stand, role)
        if not member:
            raise UnresolvedPlaceholder(token, path)
        cid = ctx.canister_ids.get(member.get("name", ""))
        if not cid:
            raise UnresolvedPlaceholder(token, path)
        return cid
    if token.startswith("$principal:"):
        alias = token.split(":", 1)[1]
        principals = env_data.get("principals") if isinstance(env_data, dict) else None
        if not isinstance(principals, dict) or alias not in principals:
            raise UnresolvedPlaceholder(token, path)
        val = principals[alias]
        if isinstance(val, str) and val.startswith("$"):
            return _resolve_token(val, path, stand, env_data, ctx)
        return val
    if token.startswith("$env."):
        key = token[5:]
        val = _env_get(env_data, key)
        if val is _MISSING:
            raise UnresolvedPlaceholder(token, path)
        if isinstance(val, str):  # an env value may itself hold placeholders (a portal URL with a canister id)
            for inner in find_placeholder_tokens(val):
                val = val.replace(inner, _as_text(_resolve_token(inner, path, stand, env_data, ctx)))
        return val
    raise UnresolvedPlaceholder(token, path)


def _resolve_canister_tree(canister: dict, path: str, stand: dict | None, resolve_value, this: str | None) -> None:
    for key, val in list(canister.items()):
        canister[key] = resolve_value(val, f"{path}.{key}", stand, this)


def glob_match(name: str, pattern: str) -> bool:
    """`*` wildcard match (stand_template.name_pattern); no other glob syntax."""
    parts = pattern.split("*")
    if len(parts) == 1:
        return name == pattern
    if not name.startswith(parts[0]) or not name.endswith(parts[-1]):
        return False
    pos = len(parts[0])
    for part in parts[1:-1]:
        idx = name.find(part, pos)
        if idx < 0:
            return False
        pos = idx + len(part)
    return pos <= len(name) - len(parts[-1])


def template_member_match(template_name: str, member: str, stand_name: str) -> dict | None:
    """Does `member` (given as `{stand}-token`, `e2e-token`, `{stand}-worker-3`, …)
    name the template canister `template_name`? Returns the substitutions
    (`{"n": "3"}` for numbered members) or None."""
    pattern = template_name.replace("{stand}", stand_name)
    member = member.replace("{stand}", stand_name)
    if "{n}" not in pattern:
        return {} if member == pattern else None
    prefix, suffix = pattern.split("{n}", 1)
    middle = member[len(prefix):len(member) - len(suffix)] if suffix else member[len(prefix):]
    if member.startswith(prefix) and member.endswith(suffix) and middle.isdigit():
        return {"n": middle}
    return None


def template_members(template: dict, stand_name: str, members: list[str] | None) -> list[tuple[dict, dict]]:
    """The template canisters a stand gets, as `(canister, substitutions)`:
    every required one, plus each `optional: true` one named in `members`
    (numbered members — `{n}` in the template name — once per number)."""
    out: list[tuple[dict, dict]] = []
    for c in template.get("canisters") or []:
        if not isinstance(c, dict):
            continue
        if not c.get("optional"):
            out.append((c, {}))
            continue
        chosen: dict[str, dict] = {}
        for m in members or []:
            subs = template_member_match(c.get("name", ""), m, stand_name)
            if subs is not None:
                chosen[subs.get("n", "")] = subs
        out.extend((c, chosen[n]) for n in sorted(chosen, key=lambda n: int(n or 0)))
    return out


def unknown_members(template: dict, stand_name: str, members: list[str]) -> list[str]:
    """Members that name no `optional: true` template canister."""
    optional = [c for c in template.get("canisters") or [] if isinstance(c, dict) and c.get("optional")]
    return [m for m in members
            if not any(template_member_match(c.get("name", ""), m, stand_name) is not None for c in optional)]


def instantiate_template_stand(template: dict, stand_name: str, members: list[str] | None = None) -> dict:
    """An arrangement rendered for one stand: `{stand}` (and `{n}` for
    numbered members) substituted in every string of each canister — names,
    install args, files. `optional: true` canisters are kept only when named
    in `members`."""
    canisters = []
    for c, subs in template_members(template, stand_name, members):
        text = json.dumps({k: v for k, v in c.items() if k != "optional"})
        for key, val in subs.items():
            text = text.replace("{" + key + "}", val)
        canisters.append(json.loads(text))
    spec = {k: v for k, v in template.items() if k in ("commanders", "baton", "subnet", "subnet_type")}
    spec = json.loads(json.dumps(spec).replace("{stand}", stand_name))
    spec["canisters"] = [json.loads(json.dumps(c).replace("{stand}", stand_name)) for c in canisters]
    spec["name"] = stand_name
    return spec


def materialize(sheet: dict, live_stands: dict[str, dict]) -> dict:
    """Copy of the sheet where every live stand (name → {section, members})
    matching a section's arrangement is a declared stand, and the
    template's `created_by` holds `stand.create` on the section. Planner,
    oracle and `show` all reason about this one declared world."""
    out = json.loads(json.dumps(sheet))
    for section in out.get("sections") or []:
        tmpl = section_arrangement(section)
        if not isinstance(tmpl, dict):
            continue
        if tmpl.get("created_by"):
            section["commanders"] = [*(section.get("commanders") or []),
                                     {"principal": tmpl["created_by"], "permissions": ["stand.create"]}]
        stands = section.setdefault("stands", [])
        declared = {st.get("name") for st in stands}
        for name, live in sorted(live_stands.items()):
            if live.get("section") == section.get("name") and name not in declared \
                    and glob_match(name, tmpl.get("name_pattern") or ""):
                stands.append(instantiate_template_stand(tmpl, name, live.get("members")))
    return out

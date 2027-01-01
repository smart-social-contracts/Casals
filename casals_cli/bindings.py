"""Runtime bindings: sheet name → canister id per environment."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from casals_cli.sheetv2 import CONDUCTOR_NAMES
from casals_cli.ic import query_all



def bindings_dir() -> str:
    """`$CASALS_HOME` (tests, CI) or `~/.casals`."""
    return os.environ.get("CASALS_HOME") or os.path.expanduser("~/.casals")


@dataclass
class Bindings:
    sheet_name: str
    env: str
    network_url: str
    deployer: str
    conductor: dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    backend_id: str = ""
    icp_project_dir: str = ""
    conductor_module_hashes: dict[str, str] = field(default_factory=dict)
    asset_dist_hashes: dict[str, str] = field(default_factory=dict)
    access_codes: dict[str, str] = field(default_factory=dict)  # alias → checksum of the code `up` minted for it
    lent_to: str = ""  # the deployer, while ship.py has it among the conductor's controllers for an install

    @property
    def casals_backend_id(self) -> str:
        return self.backend_id or self.conductor.get(CONDUCTOR_NAMES["backend"], "")

    def path(self) -> str:
        safe = self.sheet_name.replace("/", "_")
        return os.path.join(bindings_dir(), f"{safe}.{self.env}.json")

    def to_dict(self) -> dict[str, Any]:
        return {
            "sheet_name": self.sheet_name,
            "env": self.env,
            "network_url": self.network_url,
            "deployer": self.deployer,
            "conductor": dict(self.conductor),
            "backend_id": self.backend_id or self.casals_backend_id,
            "created_at": self.created_at or datetime.now(timezone.utc).isoformat(),
            "icp_project_dir": self.icp_project_dir,
            "conductor_module_hashes": dict(self.conductor_module_hashes),
            "asset_dist_hashes": dict(self.asset_dist_hashes),
            "access_codes": dict(self.access_codes),
            "lent_to": self.lent_to,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Bindings":
        conductor = data.get("conductor") or {}
        backend = (data.get("backend_id") or conductor.get(CONDUCTOR_NAMES["backend"]) or "").strip()
        return cls(
            sheet_name=str(data.get("sheet_name") or ""),
            env=str(data.get("env") or ""),
            network_url=str(data.get("network_url") or ""),
            deployer=str(data.get("deployer") or ""),
            conductor={k: str(v) for k, v in conductor.items()},
            created_at=str(data.get("created_at") or ""),
            backend_id=backend,
            icp_project_dir=str(data.get("icp_project_dir") or ""),
            conductor_module_hashes={
                k: str(v) for k, v in (data.get("conductor_module_hashes") or {}).items()
            },
            asset_dist_hashes={
                k: str(v) for k, v in (data.get("asset_dist_hashes") or {}).items()
            },
            access_codes={k: str(v) for k, v in (data.get("access_codes") or {}).items()},
            lent_to=str(data.get("lent_to") or ""),
        )

    def save(self) -> None:
        os.makedirs(bindings_dir(), exist_ok=True)
        if not self.created_at:
            self.created_at = datetime.now(timezone.utc).isoformat()
        with open(self.path(), "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)
            f.write("\n")

    def remove(self) -> None:
        path = self.path()
        if os.path.exists(path):
            os.remove(path)


def load_bindings(sheet_name: str, env: str) -> Bindings | None:
    b = Bindings(sheet_name=sheet_name, env=env, network_url="", deployer="")
    path = b.path()
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return Bindings.from_dict(json.load(f))


def resolve_backend_id(bindings: Bindings | None, conductor_override: str | None) -> str:
    if conductor_override:
        return conductor_override.strip()
    if bindings and bindings.casals_backend_id:
        return bindings.casals_backend_id
    return ""


def live_bindings(ic, sheet_name: str, env: str, conductor_override: str | None = None) -> tuple[str, dict[str, str]]:
    """(backend id, name → canister id) for an orchestra: local bindings file + the
    conductor's `get_bindings` (stand canisters are only known to the conductor)."""
    local = load_bindings(sheet_name, env)
    backend = resolve_backend_id(local, conductor_override)
    if not backend:
        raise RuntimeError("no conductor; run casals up or pass --conductor")
    ids = dict(local.conductor) if local else {}
    res = query_all(ic, backend, "orchestra_get")
    if isinstance(res, dict) and res.get("ok"):
        ids.update({c["name"]: c["canister_id"] for c in res.get("canisters") or [] if c.get("canister_id")})
    ids[CONDUCTOR_NAMES["backend"]] = backend
    return backend, ids


def other_orchestras(ic, sheet_name: str, env: str) -> dict[str, str]:
    """canister id → "<sheet> <env>" for every other orchestra bound on this machine on ``ic``'s network: its
    conductor's canisters from its bindings file and, when its conductor answers, the canisters it lists."""
    out: dict[str, str] = {}
    folder = bindings_dir()
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, fn), encoding="utf-8") as f:
                other = Bindings.from_dict(json.load(f))
        except (OSError, ValueError, AttributeError):
            continue
        if not other.sheet_name or (other.sheet_name, other.env) == (sheet_name, env):
            continue
        if other.network_url and other.network_url.rstrip("/") != ic.network_url.rstrip("/"):
            continue
        label = f"{other.sheet_name} {other.env}"
        ids = [*other.conductor.values(), other.casals_backend_id]
        try:
            res = query_all(ic, other.casals_backend_id, "orchestra_get") if other.casals_backend_id else None
        except Exception:  # noqa: BLE001 - a conductor that does not answer still owns its bindings' canisters
            res = None
        if isinstance(res, dict) and res.get("ok"):
            ids += [c.get("canister_id") for c in res.get("canisters") or []]
        out.update({cid: label for cid in ids if cid})
    return out


ORCHESTRA_REF = "$orchestra:"


def resolve_orchestra_refs(ic, sheet: dict, env: str) -> dict:
    """Replace each ``$orchestra:<sheet>/<canister>`` value under
    ``environments.<env>`` with that canister's id in the same environment of
    the other orchestra (its bindings file + conductor). The conductor stores
    the resolved sheet; other environments stay as written."""
    envs = sheet.get("environments")
    if not isinstance(envs, dict) or not isinstance(envs.get(env), dict):
        return sheet
    found: dict[str, dict[str, str]] = {}

    def lookup(ref: str) -> str:
        other, sep, name = ref[len(ORCHESTRA_REF):].partition("/")
        if not other or not sep or not name:
            raise RuntimeError(f"{ref}: expected {ORCHESTRA_REF}<sheet>/<canister>")
        if other not in found:
            local = load_bindings(other, env)
            if not local or not local.casals_backend_id:
                raise RuntimeError(f"{ref}: no {other} orchestra in {env}; deploy {other} {env} first")
            if local.network_url and local.network_url.rstrip("/") != ic.network_url.rstrip("/"):
                raise RuntimeError(f"{ref}: the {other} {env} bindings belong to {local.network_url}, not {ic.network_url}")
            found[other] = live_bindings(ic, other, env)[1]
        cid = found[other].get(name)
        if not cid:
            raise RuntimeError(f"{ref}: {other} {env} has no canister {name!r}")
        return cid

    def walk(value: Any) -> Any:
        if isinstance(value, str) and value.startswith(ORCHESTRA_REF):
            return lookup(value)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    # An adopted canister's id in `bindings` is written as an id: validation refuses a reference there.
    resolved = {k: (v if k == "bindings" else walk(v)) for k, v in envs[env].items()}
    if resolved == envs[env]:
        return sheet
    return {**sheet, "environments": {**envs, env: resolved}}


NEW_ACCESS_CODE = "$new_access_code"


def _stored_principals(ic, sheet_name: str, env: str) -> dict:
    """The checksums `up` kept in the bindings file for the codes it minted on this network."""
    bindings = load_bindings(sheet_name, env)
    same = bindings and bindings.network_url.rstrip("/") == ic.network_url.rstrip("/")
    return bindings.access_codes if same else {}


def resolve_new_access_codes(ic, sheet: dict, env: str, *, conductor_override: str | None = None,
                             mint: bool = False) -> tuple[dict, dict[str, str]]:
    """Replace each ``"$new_access_code"`` alias under ``environments.<env>.principals``
    with an access-code checksum. The one in the bindings file wins, so a re-run
    keeps the slot; otherwise ``mint`` draws a fresh code. Returns the sheet and the
    codes minted by this call (alias → plaintext), which nothing else ever stores."""
    from casals_cli.access_code import code_checksum, normalize_code_checksum

    envs = sheet.get("environments")
    block = envs.get(env) if isinstance(envs, dict) else None
    principals = block.get("principals") if isinstance(block, dict) else None
    if not isinstance(principals, dict):
        return sheet, {}
    pending = [alias for alias, value in principals.items() if value == NEW_ACCESS_CODE]
    if not pending:
        return sheet, {}

    from casals_cli.commands import generate_access_code

    name = str(sheet.get("name") or "")
    stored = _stored_principals(ic, name, env)
    resolved = dict(principals)
    minted: dict[str, str] = {}
    for alias in pending:
        where = f"environments.{env}.principals.{alias}"
        if alias in stored:
            try:
                resolved[alias] = normalize_code_checksum(stored[alias])
            except ValueError:
                raise RuntimeError(
                    f"{where}: the bindings file holds {stored[alias]!r}, not a checksum; "
                    f"write the stored sha256: value in place of {NEW_ACCESS_CODE}"
                ) from None
            if mint:
                print(f"{alias}: the code an earlier run printed stays; for a new one, delete its access_codes entry in "
                      f"{Bindings(name, env, '', '').path()}", file=sys.stderr)
            continue
        if not mint:
            raise RuntimeError(f"{where}: {NEW_ACCESS_CODE} has no code yet; run casals up first")
        code = generate_access_code()
        resolved[alias] = code_checksum(code)
        minted[alias] = code
    return {**sheet, "environments": {**envs, env: {**block, "principals": resolved}}}, minted


def find_bindings_for_env(env: str, conductor: str | None = None) -> Bindings | None:
    """Locate a bindings file for ``env``, optionally matching ``conductor``."""
    if not os.path.isdir(bindings_dir()):
        return None
    matches: list[Bindings] = []
    suffix = f".{env}.json"
    for fname in os.listdir(bindings_dir()):
        if not fname.endswith(suffix):
            continue
        path = os.path.join(bindings_dir(), fname)
        try:
            with open(path, encoding="utf-8") as f:
                b = Bindings.from_dict(json.load(f))
        except (OSError, json.JSONDecodeError, TypeError):
            continue
        if conductor:
            cid = conductor.strip()
            if b.backend_id != cid and b.casals_backend_id != cid:
                continue
        matches.append(b)
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    if conductor:
        return matches[0]
    raise RuntimeError(
        f"multiple bindings for env {env!r}; pass --conductor or run from a named sheet"
    )

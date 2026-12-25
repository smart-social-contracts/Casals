#!/usr/bin/env python3
"""Build the Baton, the committee (multisig) and the Motoko hello-world from this checkout, on pinned tools only, into
seed/templates/orchestration-baton@<BATON_VERSION>.wasm.gz, seed/templates/orchestration-multisig@<CODE_VERSION>.wasm.gz
and seed/templates/hello-world-motoko@<its `let version`>.wasm.gz.

    python3 scripts/build_orchestration.py              # build; refuse to write new code under an existing name
    python3 scripts/build_orchestration.py --check      # build, and compare with the committed artifacts
    python3 scripts/build_orchestration.py --version baton|multisig|hello-world-motoko   # the version the source names
    python3 scripts/build_orchestration.py --out /dev/shm/x   # a test build: anywhere but seed/templates

The Baton: ic-basilisk 0.15.1 (this Python's, checked) on that release's CPython template, pinned by sha256 in
scripts/basilisk_template.py, with PYTHONHASHSEED=0. To move it to another ic-basilisk (0.15.2 for the final build),
change two values there, BATON_BASILISK_VERSION and BATON_TEMPLATE_SHA256 (that release's template digest), and
nothing else; the venv that runs this script then needs that ic-basilisk. The committee and the hello-world: moc 1.9.0
and the Motoko core package 2.5.0 (their mops.toml), each checked against the sha256 pinned here. Each is built in a fresh folder outside the checkout, and the
candid:service metadata is written here, not by another tool. The same commit gives the same bytes: an artifact's
module sha256 is what the build prints and what --check compares.

An artifact is named by the version its source names. A file of that name with other code is never overwritten: a change
to the source takes a new version.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BATON_DIR = ROOT / "packages" / "orchestration" / "baton"
MULTISIG_DIR = ROOT / "packages" / "orchestration" / "multisig"
HELLO_MOTOKO_DIR = ROOT / "templates" / "hello-world-motoko"
OUT_DIR = ROOT / "seed" / "templates"

MOC_VERSION = "1.9.0"
# The moc 1.9.0 binary mops installs on Linux x86-64 (~/.cache/mops/moc/1.9.0/moc).
MOC_SHA256 = "1471130aa389be2ebde2f2db38166c3d4b66ddf20b06cd9f41e1bf45e11d43d7"
CORE_VERSION = "2.5.0"
# The core package's src/ as mops installs it (~/.cache/mops/packages/core@2.5.0/src): sha256 over each file's path and
# sha256, in path order (tree_sha256 below).
CORE_TREE_SHA256 = "b603579de0e94e37cee06faec500a503d5411f0f693f761cdf6f8e3ba02f9898"


def template_pins():
    spec = importlib.util.spec_from_file_location("basilisk_template", ROOT / "scripts" / "basilisk_template.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def baton_version() -> str:
    found = re.search(r'^BATON_VERSION = "([^"]+)"', (BATON_DIR / "src" / "config.py").read_text(), re.M)
    if not found:
        raise SystemExit("packages/orchestration/baton/src/config.py names no BATON_VERSION")
    return found.group(1)


def multisig_version() -> str:
    found = re.search(r'let CODE_VERSION : Text = "([^"]+)"', (MULTISIG_DIR / "src" / "main.mo").read_text())
    if not found:
        raise SystemExit("packages/orchestration/multisig/src/main.mo names no CODE_VERSION")
    return found.group(1)


def hello_motoko_version() -> str:
    found = re.search(r'^ *let version = "([^"]+)";', (HELLO_MOTOKO_DIR / "src" / "main.mo").read_text(), re.M)
    if not found:
        raise SystemExit("templates/hello-world-motoko/src/main.mo names no `let version`")
    return found.group(1)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_sha256(folder: Path) -> str:
    lines = "".join(f"{sha256(p.read_bytes())}  {p.relative_to(folder).as_posix()}\n"
                    for p in sorted(folder.rglob("*")) if p.is_file())
    return sha256(lines.encode())


def leb(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def unleb(data: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        byte = data[i]
        n, i, shift = n | (byte & 0x7F) << shift, i + 1, shift + 7
        if not byte & 0x80:
            return n, i


def with_candid(wasm: bytes, did: str) -> bytes:
    """``wasm`` with its candid:service metadata (custom section `icp:public candid:service`, as the IC reads it) being
    ``did``: any candid:service section it had is left out, the new one goes last."""
    if wasm[:8] != b"\0asm\x01\0\0\0":
        raise SystemExit("not a wasm module")
    out, i = bytearray(wasm[:8]), 8
    while i < len(wasm):
        start, kind = i, wasm[i]
        size, body = unleb(wasm, i + 1)
        end = body + size
        if kind == 0:
            length, at = unleb(wasm, body)
            if wasm[at:at + length].decode("utf-8", "replace") in ("icp:public candid:service", "icp:private candid:service"):
                i = end
                continue
        out += wasm[start:end]
        i = end
    name = b"icp:public candid:service"
    payload = leb(len(name)) + name + did.encode()
    return bytes(out + b"\0" + leb(len(payload)) + payload)


def run(cmd, cwd: Path, env=None) -> None:
    done = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"{' '.join(map(str, cmd))} failed:\n{done.stdout[-2000:]}{done.stderr[-2000:]}")


def build_baton(work: Path) -> bytes:
    pins = template_pins()
    want, _ = pins.pin("baton")
    try:
        have = importlib.metadata.version("ic-basilisk")
    except importlib.metadata.PackageNotFoundError:
        have = "none"
    if have != want:
        raise SystemExit(f"the Baton is built on ic-basilisk {want} (its template is pinned by sha256), and this Python "
                         f"({sys.executable}) has ic-basilisk {have}. Run this from a venv with ic-basilisk=={want} "
                         "ic-basilisk-toolkit==0.5.3 ic-python-logging==0.3.4; nothing was built.")
    template = pins.ensure(which="baton")
    shutil.copytree(BATON_DIR / "src", work / "src")
    env = {**os.environ, "PYTHONHASHSEED": "0", "BASILISK_TEMPLATE_WASM": str(template),
           "CANISTER_CANDID_PATH": "./baton.did"}
    run([sys.executable, "-m", "basilisk", "baton", "src/main.py"], work, env)
    run([sys.executable, ROOT / "scripts" / "fix_asset_permission_did.py", work / "baton.did"], work)
    return with_candid((work / ".basilisk" / "baton" / "baton.wasm").read_bytes(), (work / "baton.did").read_text())


def moc_and_core() -> tuple[Path, Path]:
    moc = Path(os.environ.get("MOC") or Path.home() / ".cache" / "mops" / "moc" / MOC_VERSION / "moc")
    core = Path(os.environ.get("MOTOKO_CORE") or Path.home() / ".cache" / "mops" / "packages" / f"core@{CORE_VERSION}" / "src")
    if not moc.is_file() or sha256(moc.read_bytes()) != MOC_SHA256:
        raise SystemExit(f"the committee is built with moc {MOC_VERSION} (sha256 {MOC_SHA256}); {moc} is "
                         f"{'missing' if not moc.is_file() else 'another binary'}. `mops install` in "
                         "packages/orchestration/multisig puts the pinned one there; MOC names another path.")
    if not core.is_dir() or tree_sha256(core) != CORE_TREE_SHA256:
        raise SystemExit(f"the committee is built with the Motoko core package {CORE_VERSION} (tree sha256 "
                         f"{CORE_TREE_SHA256}); {core} is {'missing' if not core.is_dir() else 'other files'}. "
                         "`mops install` in packages/orchestration/multisig puts it there; MOTOKO_CORE names another path.")
    return moc, core


def build_multisig(work: Path) -> bytes:
    """moc writes the paths it is given into the module (trap and assertion texts), so it is given only paths relative
    to the work folder: the source and the core package are copied into it, under fixed names."""
    moc, core = moc_and_core()
    shutil.copytree(MULTISIG_DIR / "src", work / "src")
    shutil.copytree(core, work / "core")
    compile_ = [moc, "--package", "core", "core"]
    run([*compile_, "-o", "sweeper.wasm", "src/sweeper.mo"], work)
    blob = "".join(f"\\{b:02x}" for b in (work / "sweeper.wasm").read_bytes())
    (work / "src" / "SweepWasm.mo").write_text("// Generated by scripts/build_orchestration.py — do not edit by hand.\n"
                                               f'module {{\n  public let wasm : Blob = "{blob}";\n}};\n')
    run([*compile_, "--omit-metadata", "candid:service", "-o", "multisig.wasm", "src/main.mo"], work)
    return with_candid((work / "multisig.wasm").read_bytes(), (MULTISIG_DIR / "multisig.did").read_text())


def build_hello_motoko(work: Path) -> bytes:
    """As the committee: relative paths only, the core package copied in."""
    moc, core = moc_and_core()
    shutil.copytree(HELLO_MOTOKO_DIR / "src", work / "src")
    shutil.copytree(core, work / "core")
    run([moc, "--package", "core", "core", "--omit-metadata", "candid:service", "-o", "hello.wasm", "src/main.mo"], work)
    return with_candid((work / "hello.wasm").read_bytes(), (HELLO_MOTOKO_DIR / "hello_world_motoko.did").read_text())


BUILDS = {"baton": ("orchestration-baton", baton_version, build_baton),
          "multisig": ("orchestration-multisig", multisig_version, build_multisig),
          "hello-world-motoko": ("hello-world-motoko", hello_motoko_version, build_hello_motoko)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="compare with the committed artifacts; write nothing")
    p.add_argument("--out", type=Path, default=OUT_DIR, help="where the artifacts go (default seed/templates)")
    p.add_argument("--only", choices=sorted(BUILDS), action="append", help="build only this one (repeatable)")
    p.add_argument("--version", choices=sorted(BUILDS), help="print the version the source names, and stop")
    a = p.parse_args(argv)
    if a.version:
        print(BUILDS[a.version][1]())
        return 0
    failed = False
    for which in a.only or sorted(BUILDS):
        family, version, build = BUILDS[which]
        name = f"{family}@{version()}.wasm.gz"
        base = "/dev/shm" if os.path.isdir("/dev/shm") else None
        with tempfile.TemporaryDirectory(prefix=f"{which}-build-", dir=base) as tmp:
            wasm = build(Path(tmp))
        target = (OUT_DIR if a.check else a.out) / name
        kept = gzip.decompress(target.read_bytes()) if target.is_file() else None
        print(f"  {name:38} module sha256 {sha256(wasm)}  {len(wasm)} bytes")
        if a.check:
            if kept is None:
                print(f"    seed/templates has no {name}: the source names {version()}; build it with "
                      "scripts/build_orchestration.py and commit it", file=sys.stderr)
                failed = True
            elif kept != wasm:
                print(f"    the committed {name} is module {sha256(kept)}, not what this source builds", file=sys.stderr)
                failed = True
            continue
        if kept is not None and kept != wasm:
            print(f"    {target} holds other code (module {sha256(kept)}): a change to the source takes a new "
                  "version; nothing written", file=sys.stderr)
            failed = True
            continue
        a.out.mkdir(parents=True, exist_ok=True)
        if kept is None:
            target.write_bytes(gzip.compress(wasm, compresslevel=9, mtime=0))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

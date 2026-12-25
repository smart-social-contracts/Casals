"""The conductor's modules import only what its runtime has: its own modules, basilisk, ic-python-db, and the few
standard modules below. The canister's CPython (basilisk 0.14.2) has no re module, for one: a conductor that imports
it traps on install and on upgrade, which no test on the host shows (tests/migration/from_0_8.py does, on PocketIC)."""

import ast
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
STANDARD = {"json", "hashlib", "base64", "typing"}  # those the conductor runs with today, on the canister
LIBRARIES = {"basilisk", "ic_python_db"}


def imported(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module.split(".")[0]


def test_the_conductor_imports_only_what_its_runtime_has():
    own = {p.stem for p in SRC.glob("*.py")}
    for path in sorted(SRC.glob("*.py")):
        unknown = set(imported(path)) - own - STANDARD - LIBRARIES
        assert not unknown, f"{path.name} imports {sorted(unknown)}: is it in the canister's runtime?"

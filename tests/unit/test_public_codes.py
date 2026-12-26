"""Every access code the documentation and the CLI show is on the list of public codes, so that it opens nothing off
a local network: the conductor's (grants.PUBLIC_CODES) and the CLI's (access_code.PUBLISHED_ACCESS_CODE_CHECKSUMS)."""

import pathlib
import re

import grants
from casals_cli.access_code import PUBLISHED_ACCESS_CODE_CHECKSUMS, code_checksum

ROOT = pathlib.Path(__file__).resolve().parents[2]
# The form `casals code new` prints (casals_cli/commands.py): four groups of five from its alphabet.
CODE = re.compile(r"\b[A-HJKMNP-TV-Z2-9]{5}(?:-[A-HJKMNP-TV-Z2-9]{5}){3}\b")


def shown_codes():
    files = [*sorted((ROOT / "docs").rglob("*.md")), ROOT / "README.md", ROOT / "AGENTS.md",
             *sorted((ROOT / "casals_cli").rglob("*.py")), *sorted((ROOT / "casals_cli").rglob("*.json"))]
    return {(f.relative_to(ROOT).as_posix(), code) for f in files for code in CODE.findall(f.read_text())}


def test_every_code_the_docs_and_the_cli_show_is_public():
    shown = shown_codes()
    assert ("docs/OPERATIONS.md", "K7MQ2-XTR4V-9BCDF-HJ3NP") in shown
    for where, code in sorted(shown):
        assert code_checksum(code) in grants.PUBLIC_CODES, (where, code)
        assert code_checksum(code) in PUBLISHED_ACCESS_CODE_CHECKSUMS, (where, code)


def test_the_example_slot_code_is_public():
    assert code_checksum("casals") in grants.PUBLIC_CODES == PUBLISHED_ACCESS_CODE_CHECKSUMS

"""A commander's `calls` are checked by the CLI itself: validation imports nothing from the working folder."""

import json
import os
import subprocess
import sys

import cli_kit
from casals_cli import sheetv2


def with_calls(calls):
    doc = cli_kit.sheet()
    doc["conductor"]["commanders"].append({"principal": "$deployer", "permissions": "canister.call", "calls": calls})
    return doc


def test_well_formed_calls_pass():
    assert sheetv2.validate(with_calls([{"canister": "$canister:hello-backend", "method": "greet"}]), "local") == []


def test_malformed_calls_are_named():
    errors = sheetv2.validate(with_calls([{"canister": "", "method": "greet"}, {"canister": "x"}, "greet",
                                          {"canister": "x", "method": "__shell__"}]), "local")
    assert [e for e in errors if ".calls[" in e and "must be" in e][:3] and any("'__shell__'" in e for e in errors)
    assert any(".calls must be a list" in e for e in sheetv2.validate(with_calls("greet"), "local"))


def test_a_commanders_module_in_the_working_folder_is_not_run(tmp_path):
    (tmp_path / "commanders.py").write_text("open('ran', 'w').write('yes')\n")
    (tmp_path / "sheet.json").write_text(json.dumps(with_calls([{"canister": "x", "method": "greet"}])))
    root = os.path.dirname(os.path.dirname(os.path.abspath(sheetv2.__file__)))
    code = ("import json, sys; sys.path.insert(0, ''); sys.path.insert(1, %r); from casals_cli import sheetv2; "
            "print(sheetv2.validate(json.load(open('sheet.json')), 'local'))" % root)
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]" and not (tmp_path / "ran").exists()

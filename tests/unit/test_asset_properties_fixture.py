"""The browser upload writes `.casals-assets.json` as the CLI does: frontend/src/lib/assetProperties.ts is checked
against golden files beside the fixture folders (frontend/src/lib/fixtures), and this checks that
casals_cli/ic_assets.py still writes those files, so the two cannot drift apart unnoticed."""
import os

import pytest

from casals_cli.ic_assets import PROPERTIES_FILE, properties_file

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "src", "lib", "fixtures")


def _folder(root):
    files = {}
    for d, _, names in os.walk(root):
        for name in names:
            full = os.path.join(d, name)
            with open(full, "rb") as f:
                files[os.path.relpath(full, root).replace(os.sep, "/")] = f.read()
    return files


@pytest.mark.parametrize("name", ["bundle-with-policy", "bundle-json5-forms"])
def test_the_cli_writes_the_golden_properties_file(name):
    with open(os.path.join(FIXTURES, f"{name}.casals-assets.json"), "rb") as f:
        golden = f.read()
    assert properties_file(_folder(os.path.join(FIXTURES, name)))[PROPERTIES_FILE] == golden

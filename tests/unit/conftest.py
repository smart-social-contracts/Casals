import glob
import importlib
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "..", "src")
sys.path[:0] = [HERE, SRC]
sys.path.append(os.path.join(HERE, "..", ".."))  # casals_cli, for the tests that hold the CLI and the conductor together

import fake_chain  # noqa: E402

sys.modules["chain"] = sys.modules["store"] = fake_chain

from ic_python_db import Database  # noqa: E402

Database.init()
for path in sorted(glob.glob(os.path.join(SRC, "*.py"))):
    name = os.path.basename(path)[:-3]
    if name not in ("main", "chain", "store"):
        importlib.import_module(name)


@pytest.fixture(autouse=True)
def fresh():
    import content
    import grants
    import locks
    import migrate06
    import model
    import progress
    import rounds
    import wasms

    Database.get_instance().clear()
    model._system("indexes", len(model.INDEXES))
    fake_chain.reset()
    for heap in (locks.upgrading, grants.failures, rounds.queue, rounds.armed, rounds.running, content.deploys, content.bundles, progress.builds, migrate06.progress, wasms.armed):
        heap.clear()


@pytest.fixture(scope="module")
def signer(tmp_path_factory):
    """A key of its own, in a keyring of its own, standing in for the release key."""
    if not shutil.which("gpg"):
        pytest.skip("no gpg")
    home = str(tmp_path_factory.mktemp("gnupg"))
    env = {**os.environ, "GNUPGHOME": home}
    subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", "Test Release <release@test.invalid>",
                    "ed25519", "sign", "never"], env=env, check=True, capture_output=True)
    fpr = next(line.split(":")[9] for line in subprocess.run(
        ["gpg", "--batch", "--with-colons", "--list-keys"], env=env, check=True, capture_output=True,
        text=True).stdout.splitlines() if line.startswith("fpr:"))
    key = subprocess.run(["gpg", "--batch", "--armor", "--export", fpr], env=env, check=True, capture_output=True).stdout

    def sign(data: bytes) -> bytes:
        return subprocess.run(["gpg", "--batch", "--armor", "--detach-sign", "--local-user", fpr], input=data, env=env,
                              check=True, capture_output=True).stdout

    yield key, fpr, sign
    subprocess.run(["gpgconf", "--kill", "all"], env=env, check=False, capture_output=True)

"""casals pins: a sheet's release pins against the release's checksum file, signed by the release key."""

import os
import shutil
import subprocess

import pytest

from casals_cli import pins

MODULE, BUNDLE = "11" * 32, "22" * 32
BASE = "https://github.com/smart-social-contracts/Casals/releases/download/v1.0.0/"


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


def sheet(**rows):
    wasm = {"family": "casals-backend", "version": "1.0.0", "sha256": MODULE,
            "source": "release:smart-social-contracts/Casals@v1.0.0:casals-backend-v1.0.0.wasm.gz"}
    bundle = {"path": "frontend/casals-ui/1.0.0", "sha256": BUNDLE,
              "source": "release:smart-social-contracts/Casals@v1.0.0:casals-frontend-v1.0.0.tar.gz"}
    return {"registry": {"wasms": [{**wasm, **rows.get("wasm", {})}], "bundles": [{**bundle, **rows.get("bundle", {})}]}}


def release(sign, sums=None, signature=True):
    sums = sums or (f"# SHA-256 checksums\n{'33' * 32}  casals-backend-v1.0.0.wasm.gz\n"
                    f"{MODULE}  casals-backend-v1.0.0.wasm.gz (module)\n"
                    f"{BUNDLE}  casals-frontend-v1.0.0.tar.gz (bundle)\n").encode()
    files = {BASE + "checksums.txt": sums}
    if signature:
        files[BASE + "checksums.txt.asc"] = sign(sums) if signature is True else signature
    fetched = []
    return files, lambda url: fetched.append(url) or files.get(url), fetched


def check(signer, sheet_doc, env="production", **kw):
    key, fpr, sign = signer
    files, fetch, fetched = release(sign, **kw)
    return pins.check_pins(sheet_doc, env, fetch=fetch, key=key, fingerprint=fpr), fetched


def results(rows):
    return [(r["row"], r["result"]) for r in rows]


def test_pins_that_the_signed_release_names_pass(signer):
    rows, fetched = check(signer, sheet())
    assert results(rows) == [("casals-backend@1.0.0", "ok"), ("frontend/casals-ui/1.0.0", "ok")]
    assert fetched == [BASE + "checksums-v1.0.0.txt", BASE + "checksums.txt", BASE + "checksums.txt.asc"]


def test_a_pin_the_release_does_not_name_fails(signer):
    rows, _ = check(signer, sheet(wasm={"sha256": "44" * 32}))
    assert results(rows) == [("casals-backend@1.0.0", "failed"), ("frontend/casals-ui/1.0.0", "ok")]
    assert "pins 444444444444, the signed release says 111111111111" in rows[0]["detail"]
    rows, _ = check(signer, sheet(bundle={"source": "release:smart-social-contracts/Casals@v1.0.0:other.tgz"}))
    assert rows[1]["result"] == "failed" and "lists no (bundle) line for other.tgz" in rows[1]["detail"]


def test_a_checksum_file_without_a_valid_signature_proves_nothing(signer):
    _key, _fpr, sign = signer
    for signature, why in ((False, "is not signed"), (sign(b"another file"), "is not a valid signature")):
        rows, _ = check(signer, sheet(), signature=signature)
        assert {r["result"] for r in rows} == {"failed"} and all(why in r["detail"] for r in rows), why
    key, _fpr, sign = signer
    files, fetch, _ = release(sign)
    rows = pins.check_pins(sheet(), "production", fetch=fetch, key=key, fingerprint=pins.RELEASE_KEY_FINGERPRINT)
    assert all("not a valid signature by 6B7B038D" in r["detail"] for r in rows), "only the release key counts"


def test_production_refuses_latest_and_a_missing_hash(signer):
    latest = {"source": "release:smart-social-contracts/Casals@latest:casals-backend.wasm.gz"}
    doc = sheet(wasm=latest, bundle={"sha256": ""})
    assert results(check(signer, doc)[0]) == [("casals-backend@1.0.0", "refused"), ("frontend/casals-ui/1.0.0", "refused")]
    assert results(check(signer, doc, env="staging")[0]) == [("casals-backend@1.0.0", "unpinned"),
                                                              ("frontend/casals-ui/1.0.0", "unpinned")]
    local = sheet(wasm={"source": "local:build/app.wasm.gz"})
    assert check(signer, local)[0][0]["result"] == "not a release"


def test_the_release_key_ships_with_the_cli(tmp_path):
    if not shutil.which("gpg"):
        pytest.skip("no gpg")
    out = subprocess.run(["gpg", "--batch", "--with-colons", "--import-options", "show-only", "--import",
                          str(pins.RELEASE_KEY)], capture_output=True, text=True, check=True,
                         env={**os.environ, "GNUPGHOME": str(tmp_path)}).stdout
    assert f"fpr:::::::::{pins.RELEASE_KEY_FINGERPRINT}:" in out.splitlines()


def test_the_output_ends_with_what_was_not_checked(signer):
    doc = sheet(wasm={"source": "local:build/app.wasm.gz"})
    rows, _ = check(signer, doc)
    assert pins.summary(rows) == {"checked": 1, "failed": 0, "refused": 0, "not_checked": 1, "line":
                                  "1 checked (0 failed), 0 refused, 1 not checked (1 not from a release, 0 unpinned)"}

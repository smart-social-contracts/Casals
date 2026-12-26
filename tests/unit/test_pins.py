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
    # The verdicts go by an environment's network: production and prod are on the main network, dev on a local one.
    envs = {"production": {"network": "ic"}, "prod": {"network": "ic"}, "dev": {"network": "local"}}
    return {"environments": envs,
            "registry": {"wasms": [{**wasm, **rows.get("wasm", {})}], "bundles": [{**bundle, **rows.get("bundle", {})}]}}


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
    rows, _ = check(signer, sheet(), signature=sign(b"another file"))
    assert {r["result"] for r in rows} == {"failed"} and all("is not a valid signature" in r["detail"] for r in rows)
    rows, _ = check(signer, sheet(), signature=False)  # a checksum file with no signature: an unsigned release
    assert {r["result"] for r in rows} == {"refused"} and all("is not signed" in r["detail"] for r in rows)
    key, _fpr, sign = signer
    files, fetch, _ = release(sign)
    rows = pins.check_pins(sheet(), "production", fetch=fetch, key=key, fingerprint=pins.RELEASE_KEY_FINGERPRINT)
    assert all("not a valid signature by 6B7B038D" in r["detail"] for r in rows), "only the release key counts"


@pytest.mark.parametrize("env", ["production", "prod"])
def test_off_a_local_network_latest_a_missing_hash_and_http_are_refused(signer, env):
    latest = {"source": "release:smart-social-contracts/Casals@latest:casals-backend.wasm.gz"}
    doc = sheet(wasm=latest, bundle={"sha256": ""})
    assert results(check(signer, doc, env=env)[0]) == [("casals-backend@1.0.0", "refused"),
                                                       ("frontend/casals-ui/1.0.0", "refused")]
    plain = sheet(wasm={"source": "http://example.test/app.wasm"}, bundle={"source": "https://example.test/ui.tgz"})
    rows = check(signer, plain, env=env)[0]
    assert results(rows) == [("casals-backend@1.0.0", "refused"), ("frontend/casals-ui/1.0.0", "pinned")]
    assert "plain http" in rows[0]["detail"]


def test_on_a_local_network_nothing_is_refused_for_a_pin(signer):
    latest = {"source": "release:smart-social-contracts/Casals@latest:casals-backend.wasm.gz"}
    doc = sheet(wasm=latest, bundle={"sha256": ""})
    assert results(check(signer, doc, env="dev")[0]) == [("casals-backend@1.0.0", "unpinned"),
                                                         ("frontend/casals-ui/1.0.0", "unpinned")]
    assert pins.enforce(doc, "dev") == []


def test_a_local_row_needs_no_pin_off_a_local_network_and_one_with_a_pin_is_pinned(signer):
    doc = sheet(wasm={"source": "build:casals_backend", "sha256": ""}, bundle={"source": "local:dist"})
    assert results(check(signer, doc)[0]) == [("casals-backend@1.0.0", "local, not pinned"),
                                              ("frontend/casals-ui/1.0.0", "pinned")]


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
                                  "1 checked (0 failed), 0 refused, 1 not checked (1 pinned by sha256 only, 0 unsigned "
                                  "release(s) allowed, 0 local build(s) not pinned, 0 unpinned)"}


def unsigned(signer):
    """A release with no checksum file at all: every name is a clean 404."""
    key, fpr, _ = signer
    return lambda url: None, key, fpr


@pytest.mark.parametrize("env", ["production", "prod"])
def test_a_release_with_no_signed_checksums_is_refused_unless_its_row_is_named(signer, env):
    fetch, key, fpr = unsigned(signer)
    rows = pins.check_pins(sheet(), env, fetch=fetch, key=key, fingerprint=fpr)
    assert {r["result"] for r in rows} == {"refused"}
    assert "--allow-unsigned casals-backend@1.0.0" in rows[0]["detail"]
    with pytest.raises(RuntimeError, match="refused"):
        pins.enforce(sheet(), env, fetch=fetch, key=key, fingerprint=fpr)
    rows = pins.enforce(sheet(), env, allow_unsigned=["casals-backend@1.0.0", "frontend/casals-ui/1.0.0"],
                        fetch=fetch, key=key, fingerprint=fpr)
    assert {r["result"] for r in rows} == {"unsigned, allowed"}
    assert all("release not signed, pinned by sha256 only" in r["detail"] for r in rows)


def test_the_flag_names_only_a_row_that_needs_it(signer):
    fetch, key, fpr = unsigned(signer)
    for name in ("casals-backend@2.0.0", "casals-backend", "ic-frontend@1.0.1"):
        with pytest.raises(ValueError, match="no registry row"):
            pins.check_pins(sheet(), "production", fetch=fetch, key=key, fingerprint=fpr, allow_unsigned=[name])
    with pytest.raises(ValueError, match="does not need it"):  # an unsigned release row without a sha256
        pins.check_pins(sheet(wasm={"sha256": ""}), "production", fetch=fetch, key=key, fingerprint=fpr,
                        allow_unsigned=["casals-backend@1.0.0"])
    _key, _fpr, sign = signer
    _, signed_fetch, _ = release(sign)
    with pytest.raises(ValueError, match="does not need it"):  # a signed release
        pins.check_pins(sheet(), "production", fetch=signed_fetch, key=key, fingerprint=fpr,
                        allow_unsigned=["casals-backend@1.0.0"])
    with pytest.raises(ValueError, match="local network"):
        pins.enforce(sheet(), "dev", allow_unsigned=["casals-backend@1.0.0"])


def test_no_flag_lifts_a_bad_line_a_bad_signature_or_a_check_that_could_not_be_made(signer):
    key, fpr, sign = signer
    _, mismatched, _ = release(sign)
    with pytest.raises(ValueError, match="does not need it"):
        pins.check_pins(sheet(wasm={"sha256": "44" * 32}), "production", fetch=mismatched, key=key, fingerprint=fpr,
                        allow_unsigned=["casals-backend@1.0.0"])
    _, badsig, _ = release(sign, signature=sign(b"another file"))
    with pytest.raises(ValueError, match="does not need it"):
        pins.check_pins(sheet(), "production", fetch=badsig, key=key, fingerprint=fpr,
                        allow_unsigned=["casals-backend@1.0.0"])

    def down(url):
        raise RuntimeError("HTTP 503 Service Unavailable")

    rows = pins.check_pins(sheet(), "production", fetch=down, key=key, fingerprint=fpr)
    assert {r["result"] for r in rows} == {"failed"} and all("could not be read" in r["detail"] for r in rows)
    with pytest.raises(ValueError, match="does not need it"):
        pins.check_pins(sheet(), "production", fetch=down, key=key, fingerprint=fpr,
                        allow_unsigned=["casals-backend@1.0.0"])
    with pytest.raises(RuntimeError, match="nothing was installed"):
        pins.enforce(sheet(), "prod", fetch=down, key=key, fingerprint=fpr)


def test_a_redirect_from_https_to_http_is_refused():
    import urllib.error
    import urllib.request

    from casals_cli import util

    handler = util._NoDowngrade()
    req = urllib.request.Request("https://github.com/x/releases/download/v1/a.wasm")
    with pytest.raises(urllib.error.URLError, match="not https"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://evil.test/a.wasm")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/a") is not None

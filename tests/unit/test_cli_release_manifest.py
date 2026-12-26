"""A release manifest read from a release or a URL is listed in the checksum file beside it, signed by the release
key, and is never read over http; it names no local: or build: source; and `release verify` fails when it hashed
nothing."""

import json

import pytest

from casals_cli import registry, release

MANIFEST = {"casals_release": 1, "product": "realm", "version": "1.0.0", "members": {
    "backend": {"kind": "backend", "wasm": {"source": "realm_backend.wasm.gz", "sha256": "a" * 64}}}}
RAW = json.dumps(MANIFEST).encode()
REL = "https://github.com/acme/realm/releases/download/v1.0.0/"


def published(monkeypatch, signer, sums=None, signature=True, raw=RAW, base=REL, names=("checksums.txt",)):
    key, fpr, sign = signer
    sums = sums if sums is not None else f"{release.sha256_hex(raw)}  casals-release.json\n".encode()
    files = {base + "casals-release.json": raw}
    if sums is not False:
        files[base + names[0]] = sums
        if signature:
            files[base + names[0] + ".asc"] = sign(sums) if signature is True else signature
    monkeypatch.setattr(release, "_http_get", lambda url, limit=None: files[url])
    monkeypatch.setattr("casals_cli.pins.RELEASE_KEY_FINGERPRINT", fpr)
    monkeypatch.setattr("casals_cli.pins.RELEASE_KEY", type("K", (), {"read_bytes": staticmethod(lambda: key)}))
    monkeypatch.setattr("casals_cli.pins.fetch_url", lambda url: files.get(url))
    return files


def test_a_manifest_the_signed_release_lists_loads(monkeypatch, signer):
    published(monkeypatch, signer)
    manifest, digest, base = release.load_manifest("release:acme/realm@v1.0.0")
    assert manifest == MANIFEST and digest == release.sha256_hex(RAW) and base == "release:acme/realm@v1.0.0:"


def test_a_manifest_on_an_https_url_needs_the_signed_checksums_beside_it(monkeypatch, signer):
    published(monkeypatch, signer, base="https://example.test/realm/1.0.0/")
    assert release.load_manifest("https://example.test/realm/1.0.0/casals-release.json")[0] == MANIFEST


@pytest.mark.parametrize("case, why", [
    (dict(sums=False), "has no checksum file"),
    (dict(signature=False), "is not signed"),
    (dict(signature=b"-----BEGIN PGP SIGNATURE-----\nnot one\n-----END PGP SIGNATURE-----\n"), "not a valid signature"),
    (dict(sums=b"00" * 32 + b"  other.json\n"), "does not list casals-release.json"),
    (dict(sums=("0" * 64 + "  casals-release.json\n").encode()), "the signed checksums say 000000000000"),
])
def test_a_manifest_the_signed_checksums_do_not_confirm_is_refused(monkeypatch, signer, case, why):
    published(monkeypatch, signer, **case)
    with pytest.raises(ValueError, match=why):
        release.load_manifest("release:acme/realm@v1.0.0")


def test_a_manifest_over_http_is_refused():
    with pytest.raises(ValueError, match="over https"):
        release.load_manifest("http://example.test/casals-release.json")


@pytest.mark.parametrize("source", ["local:/etc", "build:casals_backend", "http://example.test/x.wasm.gz"])
def test_a_remote_manifest_names_no_local_build_or_http_source(source):
    m = {**MANIFEST, "members": {"backend": {"kind": "backend", "wasm": {"source": source, "sha256": "a" * 64}}}}
    for base in ("release:acme/realm@v1.0.0:", "https://example.test/realm/"):
        with pytest.raises(ValueError, match="never local:, build: or http://"):
            release.registry_rows(m, base)
    assert release.registry_rows(m, "local:/home/op/realm/")["wasms"][0]["source"] == source  # a local manifest may


def test_verify_fails_when_it_hashed_nothing(tmp_path):
    (tmp_path / "casals-release.json").write_text(json.dumps(MANIFEST))
    result = release.verify(str(tmp_path / "casals-release.json"))
    assert result["ok"] is False and "nothing was hashed" in result["error"]
    assert [m["result"] for m in result["members"]] == ["not checked"]


def test_verify_passes_when_the_artifacts_match(tmp_path):
    wasm = b"\0asm\x01\0\0\0REALM"
    (tmp_path / "realm_backend.wasm").write_bytes(wasm)
    m = {**MANIFEST, "members": {"backend": {"kind": "backend", "wasm": {
        "source": "realm_backend.wasm", "sha256": registry.sha256_hex(wasm)}}}}
    (tmp_path / "casals-release.json").write_text(json.dumps(m))
    assert release.verify(str(tmp_path / "casals-release.json"))["ok"] is True

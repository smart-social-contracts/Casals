"""Two dialogs of the real page in Chromium, against a real private conductor on a local network of its own:

    python3 tests/e2e/page_dialogs.py [out-dir]     # needs what run_e2e.py needs, and Playwright's Chromium

- #129: a person without a grant signs in, gets the access code field, is refused a wrong code and enters with a right one;
  a read that fails still says so, without the dialog.
- #128: the request of a bundle deploy gets no answer (the reads of its status answer as the Internet Computer does once
  they are too old). The window follows the conductor to "done" and never offers Retry; a copy whose first round fails
  ends as "failed", with Retry.

CASALS_OLD_CONDUCTOR=<wasm> puts that release under the page first; the failure is then left out, as such a conductor
keeps no record of it. Sign-in goes to a stand-in for Internet Identity, which signs the session's delegation with a new
key. Leaves a video and screenshots in the out dir (default: a temp dir, printed).
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("CASALS_REPLICA_PORT", "auto")

from ic.identity import Identity
from ic.utils import to_request_id
from playwright.sync_api import expect, sync_playwright

import run_e2e as e2e
from casals_cli.replica import activate, canister_http_url, healthy, start, stop

CODE = "page-dialogs-one-time-code"
OLD = os.environ.get("CASALS_OLD_CONDUCTOR", "")
TOO_OLD = "Invalid request expiry: Specified ingress_expiry not within expected range"
SIGN_IN = """<script>
addEventListener('message', async ({ data, origin }) => {
  if (data.kind !== 'authorize-client') return;
  const s = await signIn([...data.sessionPublicKey]);
  const bytes = (hex) => Uint8Array.from(hex.match(/../g), (b) => parseInt(b, 16));
  opener.postMessage({ kind: 'authorize-client-success', userPublicKey: bytes(s.user), authnMethod: 'passkey',
    delegations: [{ delegation: { pubkey: Uint8Array.from(data.sessionPublicKey), expiration: BigInt(s.expiration) },
                    signature: bytes(s.signature) }] }, origin);
});
opener.postMessage({ kind: 'authorize-ready' }, '*');
</script>"""
WATCH = """() => { window.shown = []; new MutationObserver(() => { for (const b of document.querySelectorAll('button, pre')) {
  const t = b.textContent.trim(); if (!window.shown.includes(t)) window.shown.push(t); } })
  .observe(document.body, { subtree: true, childList: true, characterData: true }); }"""


def sheet(work: str) -> str:
    """The minimal orchestra with a website on it, and in its store a second bundle of 160 files for that website."""
    with open(os.path.join(e2e.CORPUS, "minimal", "casals.json")) as f:
        doc = json.load(f)
    doc["registry"]["wasms"].append({"family": "hello-world-frontend", "version": "1.0.0",
                                     "source": "local:seed/templates/hello-world-frontend.wasm.gz"})
    doc["registry"]["bundles"] = []
    for version, files in ((1, 2), (2, 160)):
        dist = os.path.join(work, f"site{version}")
        os.makedirs(dist)
        for i in range(files):
            with open(os.path.join(dist, f"f{i:03}.js" if i else "index.html"), "w") as f:
                f.write(f"export const version = {version}, file = {i};\n" * 300)
        doc["registry"]["bundles"].append({"path": f"frontend/site/{version}", "source": f"local:{dist}"})
    doc["sections"][0]["stands"][0]["canisters"].append({
        "name": "site", "mode": "managed", "kind": "frontend", "wasm": "hello-world-frontend@1.0.0",
        "controllers": ["$self", "$deployer"], "content": "frontend/site/1"})
    path = os.path.join(work, "sheet.json")
    with open(path, "w") as f:
        json.dump(doc, f)
    return path


def sign_in(user: Identity, session_key: list[int]) -> dict:
    delegation = {"pubkey": bytes(session_key), "expiration": time.time_ns() + 3600 * 10**9}
    _, signature = user.sign(b"\x1aic-request-auth-delegation" + to_request_id(delegation))
    return {"user": user.der_pubkey.hex(), "expiration": str(delegation["expiration"]), "signature": signature.hex()}


def access_code(page, url: str, person: str, shot) -> None:
    login, dialog = page.get_by_role("button", name="Login with Internet Identity").first, page.get_by_role("dialog")
    page.goto(url)
    page.route("**/query", lambda r: r.abort())
    login.click()
    expect(page.get_by_text("Couldn't check access")).to_be_visible(timeout=60_000)
    expect(dialog).to_have_count(0)
    shot("1-a-failed-read")
    page.unroute("**/query")
    login.click()
    expect(dialog).to_contain_text(person, timeout=60_000)
    page.get_by_label("Access code").fill("wrong")
    page.get_by_role("button", name="Claim access").click()
    expect(dialog.locator("form p.text-red-600")).to_have_text("invalid or already used access code", timeout=60_000)
    shot("2-a-wrong-code")
    page.get_by_label("Access code").fill(CODE)
    page.get_by_role("button", name="Claim access").click()
    expect(dialog).to_have_count(0, timeout=60_000)
    expect(page.get_by_text("hello-backend").first).to_be_visible(timeout=60_000)
    shot("3-the-orchestra")


def open_window(page):
    page.locator("tr", has_text="site").get_by_role("checkbox").check()
    page.get_by_role("button", name="Deploy frontend bundle").click()
    page.get_by_label("Store namespace").fill("frontend/site/2")
    page.get_by_label("Store namespace").press("Tab")
    expect(page.get_by_text("160 file(s)")).to_be_visible(timeout=60_000)
    page.evaluate(WATCH)
    page.route("**/read_state", lambda r: r.fulfill(status=400, body=TOO_OLD))
    return page.get_by_role("button", name="Deploy", exact=True).last


def deploys(page, o, shot) -> None:
    open_window(page).click()
    expect(page.get_by_text("asking the conductor how the copy goes on")).to_be_visible(timeout=60_000)
    shot("4-the-request-got-no-answer")
    expect(page.get_by_text("done · bundle")).to_be_visible(timeout=600_000)
    shot("5-done")
    shown = page.evaluate("window.shown")
    if "Retry" in shown or any("failed" in s for s in shown):
        raise e2e.Fail(f"the window said failed or offered Retry: {shown}")
    if b"version = 2" not in (o.serves("site", "/f159.js") or b""):
        raise e2e.Fail("done, but the site does not serve the second bundle")
    page.get_by_role("button", name="Close", exact=True).last.click()
    page.unroute("**/read_state")
    if OLD:
        return
    page.reload()
    deploy = open_window(page)
    store = o.view()["store_id"]
    data = "".join(f"\\{b:02x}" for b in b"changed since the window read the store")
    o.icp("canister", "call", store, "store", '(record { key = "/frontend/site/2/index.html"; content_type = "text/html"; '
          f'content_encoding = "identity"; content = blob "{data}"; sha256 = null }})')
    deploy.click()
    expect(page.get_by_text("failed: store bundle frontend/site/2 is")).to_be_visible(timeout=600_000)
    expect(page.get_by_role("button", name="Retry")).to_be_enabled()
    shot("6-failed-as-the-conductor-says")


def main() -> None:
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="page-dialogs-")
    work = tempfile.mkdtemp(prefix="page-dialogs-work-")
    replica = activate()
    started = not healthy(replica) and bool(start(replica))
    try:
        e2e.ensure_cycles()
        o = e2e.Orchestra("minimal", sheet(work), work)
        shutil.rmtree(os.path.join(e2e.REPO, "dist"), ignore_errors=True)  # `up` takes an older build of the page as it is
        o.casals("up", o.sheet_path, "--yes")
        if OLD:
            o.icp("canister", "install", o.backend(), "--mode", "upgrade", "--wasm", OLD, "-y")
        slot = {"scope": "orchestra", "principal": "sha256:" + hashlib.sha256(CODE.encode()).hexdigest(), "permissions": ["*"]}
        if not o.call("grant_set", slot).get("ok"):
            raise e2e.Fail("no slot for the access code")
        user = Identity()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(record_video_dir=out, viewport={"width": 1280, "height": 900})
            ctx.expose_function("signIn", lambda key: sign_in(user, key))
            ctx.route("https://identity.ic0.app/**", lambda r: r.fulfill(content_type="text/html", body=SIGN_IN))
            page = ctx.new_page()

            def shot(name: str) -> None:
                page.screenshot(path=os.path.join(out, f"{name}.png"))
            try:
                access_code(page, canister_http_url(o.view()["frontend_id"]), user.sender().to_str(), shot)
                deploys(page, o, shot)
            except Exception:
                shot("failed")
                raise
            finally:
                ctx.close()
                browser.close()
        print(f"ok: the access code and the deploy window; video and screenshots in {out}")
    finally:
        if started:
            stop(replica)


if __name__ == "__main__":
    main()

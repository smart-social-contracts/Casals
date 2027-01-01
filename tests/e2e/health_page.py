"""The Health page in Chromium, fed by a real casals-monitor that watches a real conductor on a local network of its own:

    CASALS_MONITOR_DIR=../casals-monitor CASALS_MONITOR_PYTHON=<python with its requirements> \\
        python3 tests/e2e/health_page.py [out-dir]     # needs what page_dialogs.py needs

What a reader of one section sees, then a reader of the whole orchestra: nothing wrong, a canister that crashes, one that is
stopped, a monitor that no longer checks, a monitor that is gone, a conductor that is stopped; then two logs on the Orchestra
page. The page calls the hosted monitor's address, which its Content-Security-Policy allows; the browser is sent to the local
one. Leaves a video and screenshots in the out dir.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

import page_dialogs as dialogs  # first: it picks a network port of its own
import run_e2e as e2e
from ic.identity import Identity
from monitor_read_key import MONITOR, MONITOR_PYTHON, free_port
from playwright.sync_api import expect, sync_playwright
from scenarios import LOG_VIEWER

from casals_cli.replica import activate, canister_http_url, healthy, start, stop

HOSTED = "https://service.ic-casals.tech"


class Monitor:
    def __init__(self, work: str, network: str):
        self.db, self.port, self.cwd, self.proc = os.path.join(work, "monitor.db"), free_port(), network, None
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self, **env: str) -> None:
        env = {**os.environ, "DB_PATH": self.db, "INSTANCES_FILE": "none.json", "ICP_IDENTITY": LOG_VIEWER, "DEFAULT_NETWORK": "local",
               "PUBLIC_BASE_URLS": HOSTED, "REGISTRATION_ENABLED": "true", "TENANT_READ_ENFORCE": "true", "ALERTS_ENABLED": "false",
               "PAYMASTER_ENABLED": "false", "POLL_INTERVAL_SECS": "60", "HEALTH_INTERVAL_SECS": "60", **env}
        self.proc = subprocess.Popen([MONITOR_PYTHON, "-m", "uvicorn", "--app-dir", os.path.join(MONITOR, "backend"), "app.main:app",
                                      "--port", str(self.port), "--log-level", "warning"], cwd=self.cwd, env=env)
        for _ in range(100):
            try:
                return urllib.request.urlopen(f"{self.url}/health", timeout=1).close()
            except OSError:
                time.sleep(0.2)
        raise e2e.Fail("the monitor did not start")

    def stop(self) -> None:
        if self.proc:
            self.proc.terminate()
            self.proc.wait(30)

    def watch(self, conductor: str) -> None:
        """Known from the start: over HTTP only conductors of the main network register."""
        seed = f"from app import db; db.init_db(); db.upsert_instance(id='{conductor}', canister_id='{conductor}', network='local')"
        subprocess.run([MONITOR_PYTHON, "-c", seed], check=True, cwd=os.path.join(MONITOR, "backend"), env={**os.environ, "DB_PATH": self.db})

    def ago(self, table: str, column: str, secs: int) -> None:
        """Let `secs` seconds have passed since the time in that column."""
        with sqlite3.connect(self.db, timeout=30) as db:
            db.execute(f"UPDATE {table} SET {column} = {column} - ? WHERE {column} > 0", (secs,))

    def forward(self, route) -> None:
        try:
            route.fulfill(response=route.fetch(url=route.request.url.replace(HOSTED, self.url)))
        except Exception:
            route.abort()


def shows(page, tone: str, title: str, secs: int = 240) -> None:
    """Refresh until the headline says so: the monitor looks once a minute."""
    headline, deadline = page.get_by_test_id("health-headline"), time.time() + secs
    while True:
        expect(page.get_by_role("button", name="Refresh")).to_be_enabled(timeout=60_000)
        text = headline.inner_text()
        if title in text and headline.get_attribute("data-tone") == tone:
            return
        if time.time() > deadline:
            raise e2e.Fail(f"the headline is not {tone}, {title!r}, but: {text}")
        page.wait_for_timeout(5_000)
        page.get_by_role("button", name="Refresh").click()


def grant(o, user: Identity, scope: str) -> None:
    if not o.call("grant_set", {"scope": scope, "principal": user.sender().to_str(), "permissions": ["*"]}).get("ok"):
        raise e2e.Fail(f"no grant on {scope}")


def walk(page, o, user: Identity, monitor: Monitor, shot) -> None:
    page.goto(canister_http_url(o.view()["frontend_id"]))
    expect(page.get_by_text("This orchestra is private")).to_be_visible(timeout=60_000)
    page.get_by_role("button", name="Login with Internet Identity").first.click()
    shows(page, "none", "You cannot read the health of this orchestra")
    shot("1-a-reader-of-one-section")
    grant(o, user, "orchestra")
    shows(page, "good", "No problems found")
    shot("2-nothing-wrong")

    hello, problems = o.ids()["hello-backend"], page.get_by_test_id("health-problems")
    o.icp("canister", "call", hello, "greet", "4449444c00017d2a", "--args-format", "hex", check=False)  # (42), where it wants a text
    shows(page, "bad", "1 problem")
    expect(problems).to_contain_text("hello-backend crashed once")
    expect(problems).to_contain_text("failed to decode call arguments")
    shot("3-a-crash")

    o.icp("canister", "stop", hello)
    o.wait("the monitor sees the stopped canister", lambda: sqlite3.connect(monitor.db).execute(
        "SELECT 1 FROM canister WHERE canister_id = ? AND down_since > 0", (hello,)).fetchone(), minutes=3)
    monitor.ago("canister", "down_since", 600)
    shows(page, "bad", "2 problems")
    expect(problems).to_contain_text("hello-backend is stopped")
    shot("4-a-stopped-canister")

    monitor.stop()
    monitor.ago("instance", "last_health_ts", 7200)
    monitor.start(SCHEDULER_ENABLED="false")
    shows(page, "bad", "The last check was 2 hours ago")
    shot("5-the-monitor-no-longer-checks")
    monitor.stop()
    shows(page, "bad", "The monitor does not answer")
    shot("6-the-monitor-is-gone")
    o.icp("canister", "stop", o.backend())
    shows(page, "bad", "Casals itself does not answer")
    shot("7-the-conductor-is-stopped")
    o.icp("canister", "start", o.backend())

    page.get_by_role("link", name="Orchestra", exact=True).first.click()
    expect(page.get_by_text("hello-backend").first).to_be_visible(timeout=60_000)
    if not page.url.endswith("/orchestra"):
        raise e2e.Fail(f"the orchestra is at {page.url}")
    shot("8-the-orchestra")
    for name, line in (("hello-backend", "failed to decode call arguments"), ("casals-backend", "")):
        row = page.get_by_role("row").filter(has=page.get_by_text(name, exact=True)).first
        row.get_by_role("button", name="Show details").click()
        log = page.get_by_test_id("canister-log")
        expect(log).to_contain_text(line or "Canister logs", timeout=60_000)
        expect(log).not_to_contain_text("Couldn't fetch logs")
        shot(f"9-the-log-of-{name}")
        row.get_by_role("button", name="Hide details").click()


def main() -> None:
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="health-page-")
    work = tempfile.mkdtemp(prefix="health-page-work-")
    replica = activate()
    started = not healthy(replica) and bool(start(replica))
    monitor = Monitor(work, replica.home)
    try:
        e2e.ensure_cycles()
        e2e.sh("icp", "identity", "new", LOG_VIEWER, "--storage", "plaintext", check=False)
        viewer = e2e.sh("icp", "identity", "principal", "--identity", LOG_VIEWER).stdout.strip()
        with open(os.path.join(e2e.CORPUS, "minimal", "casals.json")) as f:
            doc = json.load(f)
        doc["environments"]["local"] |= {"log_viewer": viewer, "monitor": False}  # with one, `up` would register at the real address
        path = os.path.join(work, "sheet.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        o = e2e.Orchestra("minimal", path, work)
        shutil.rmtree(os.path.join(e2e.REPO, "dist"), ignore_errors=True)  # `up` takes an older build of the page as it is
        o.casals("up", o.sheet_path, "--yes")
        user = Identity()
        o.call("orchestra_set", {"monitor": {"principal": viewer, "url": f"{HOSTED}/v1/{o.backend()}"}})
        grant(o, user, f"section:{o.view()['sections'][0]['name']}")
        monitor.watch(o.backend())
        monitor.start()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(record_video_dir=out, viewport={"width": 1280, "height": 900})
            ctx.expose_function("signIn", lambda key: dialogs.sign_in(user, key))
            ctx.route("https://identity.ic0.app/**", lambda r: r.fulfill(content_type="text/html", body=dialogs.SIGN_IN))
            ctx.route(f"{HOSTED}/**", monitor.forward)
            page = ctx.new_page()

            def shot(name: str) -> None:
                page.screenshot(path=os.path.join(out, f"{name}.png"), full_page=True)
            try:
                walk(page, o, user, monitor, shot)
            except Exception:
                shot("failed")
                raise
            finally:
                ctx.close()
                browser.close()
        print(f"ok: the Health page with a real monitor; video and screenshots in {out}")
    finally:
        monitor.stop()
        if started:
            stop(replica)


if __name__ == "__main__":
    main()

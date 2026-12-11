"""Browser tests: a real Citadel (`python -m citadel web`) on a free port, driven by Playwright
in Chromium and Firefox.

    pip install -e '.[test,e2e]' && python -m playwright install chromium firefox
    python -m pytest e2e                    # E2E_BROWSERS=chromium to run one browser

The instance is prepared in-process before the server starts (setup, two licenses, one
activated tablet), with the same helpers as the unit tests. Every page a test opens is
watched: a console error, an uncaught exception or a Content-Security-Policy violation fails
the test. On failure a screenshot goes to E2E_ARTIFACTS (default e2e-artifacts/).
"""
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Page, sync_playwright

from citadel.config import Config
from citadel.web.app import create_app
from tests.conftest import PASSWORD, setup_code
from tests.device import Device
from tests.test_licenses import device_for, new_license, secret_of

BROWSERS = os.environ.get("E2E_BROWSERS", "chromium firefox").split()
ARTIFACTS = Path(os.environ.get("E2E_ARTIFACTS", "e2e-artifacts"))
# a system Chromium instead of Playwright's own build (local runs)
CHROMIUM = os.environ.get("E2E_CHROMIUM") or None
USER = "owner"


@dataclass
class Site:
    url: str
    data: Path
    device: Device          # the activated tablet, talking to the live server
    tablet: int
    spare: int              # a license never activated


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    data = tmp_path_factory.mktemp("citadel")
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    cfg = Config(data_dir=data, port=port, host="127.0.0.1", public_url="", trusted_proxies="*")
    app = create_app(cfg)
    c = TestClient(app, base_url=url, headers={"Origin": url}, follow_redirects=False)
    assert c.post("/setup/code", data={"code": setup_code(cfg)}).status_code == 303
    r = c.post("/setup/finish", data={"instance_name": "E2E", "public_url": url, "username": USER,
                                      "password": PASSWORD, "password2": PASSWORD, "locale": "en"})
    assert r.status_code == 303, r.text
    spare = new_license(c, label="Meeting room")
    tablet = new_license(c, label="Reception")
    dev = device_for(c, tablet, TestClient(app, base_url=url, follow_redirects=False))
    assert dev.activate(secret_of(cfg, tablet)).status_code == 200

    env = {**os.environ, "CITADEL_DATA": str(data), "CITADEL_PORT": str(port), "CITADEL_HOST": "127.0.0.1"}
    log = open(data / "web.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "citadel", "web"], env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            try:
                if httpx.get(url + "/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        else:
            pytest.fail("Citadel did not start")
        if proc.poll() is not None:
            pytest.fail("Citadel exited:\n" + (data / "web.log").read_text())
        dev.client = httpx.Client(base_url=url)
        dev.checkin()
        yield Site(url, data, dev, tablet, spare)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="session")
def playwright_():
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session", params=BROWSERS)
def browser(request, playwright_):
    kind = getattr(playwright_, request.param)
    b = kind.launch(executable_path=CHROMIUM) if request.param == "chromium" and CHROMIUM else kind.launch()
    yield b
    b.close()


# reported to the test by the page itself: CSP violations do not always reach the console
WATCH = """
window.__problems = [];
document.addEventListener('securitypolicyviolation',
  e => window.__problems.push('CSP ' + e.violatedDirective + ' ' + (e.blockedURI || 'inline')));
"""


class Watched:
    """A browser context with every page watched for console errors, exceptions and CSP."""

    def __init__(self, browser, site: Site, **opts):
        self.site = site
        self.ctx = browser.new_context(base_url=site.url, viewport={"width": 1400, "height": 900}, **opts)
        self.ctx.add_init_script(WATCH)
        self.problems: list[str] = []
        self.pages: list[Page] = []

    def page(self) -> Page:
        pg = self.ctx.new_page()
        pg.on("console", lambda m: self.problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        pg.on("pageerror", lambda e: self.problems.append(f"exception: {e}"))
        self.pages.append(pg)
        return pg

    def login(self, pg: Page, username=USER, password=PASSWORD) -> Page:
        pg.goto("/login")
        pg.fill("input[name=username]", username)
        pg.fill("input[name=password]", password)
        pg.click("button[type=submit]")
        pg.wait_for_url(lambda u: "/login" not in u)
        return pg

    def check(self):
        for pg in self.pages:
            if pg.is_closed():
                continue
            try:
                self.problems += pg.evaluate("window.__problems || []")
            except Exception:       # navigating, or closed by the test
                pass
        assert not self.problems, "\n".join(self.problems)


@pytest.fixture
def ctx(request, browser, site):
    w = Watched(browser, site)
    yield w
    rep = getattr(request.node, "rep_call", None)
    failed = rep is not None and rep.failed
    if failed:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        for i, pg in enumerate(w.pages):
            if not pg.is_closed():
                pg.screenshot(path=str(ARTIFACTS / f"{request.node.name}-{i}.png"), full_page=True)
    try:
        if not failed:
            w.check()
    finally:
        w.ctx.close()


@pytest.fixture
def another(browser, site):
    """Makes more contexts (other people, other sessions); closed after the test."""
    made: list[Watched] = []

    def make() -> Watched:
        made.append(Watched(browser, site))
        return made[-1]
    yield make
    for w in made:
        w.ctx.close()


@pytest.fixture
def page(ctx) -> Page:
    """A page signed in as the Owner."""
    return ctx.login(ctx.page())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    rep = yield
    if rep.when == "call":
        item.rep_call = rep
    return rep

"""A proxy's login goes to the proxy, never to a website that asks for a password.

Patchright's driver answers every login prompt with the proxy's username and
password (playwright#43326). vibatchium/daemon/driver_guard.py stops that.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from patchright._impl import _driver, _transport
from patchright.async_api import async_playwright

from vibatchium.client import DaemonError
from vibatchium.daemon import browser, driver_guard
from vibatchium.daemon.registry import SessionRegistry

from .local_site import WORDS, Site, Vb

USER, PASSWORD = "paiduser", "paidpass"


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class _Quiet(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def answer(self, status, body=b"", **headers):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


SERVICE_WORKER = b"""
oninstall = () => skipWaiting();
onactivate = (e) => e.waitUntil(clients.claim());
onmessage = (e) => fetch("/login").then((r) => e.source.postMessage(r.status));
"""


class _Site(_Quiet):
    """Asks for a password on /login, notes any it is given, and takes site:pw."""

    def do_GET(self):
        sent = self.headers.get("Authorization")
        if sent:
            self.server.passwords_seen.append(sent)
        if self.path == "/login" and sent != _basic("site", "pw"):
            self.answer(401, b"password please", WWW_Authenticate='Basic realm="site"')
        elif self.path == "/sw.js":
            self.answer(200, SERVICE_WORKER, Content_Type="text/javascript")
        else:
            self.answer(200, b"<title>front page</title>hello", Content_Type="text/html")


class _Proxy(_Quiet):
    """Wants its own login, then sends every host to the local site."""

    def do_GET(self):
        if self.headers.get("Proxy-Authorization") != _basic(USER, PASSWORD):
            self.server.asked += 1
            return self.answer(407, Proxy_Authenticate='Basic realm="proxy"')
        path = "/" + self.path.split("/", 3)[3]
        up = http.client.HTTPConnection("127.0.0.1", self.server.site_port, timeout=10)
        up.request("GET", path, headers={k: v for k, v in self.headers.items()
                                         if not k.lower().startswith("proxy-")})
        r = up.getresponse()
        keep = {k.replace("-", "_"): v for k, v in r.getheaders()
                if k.lower() in ("content-type", "www-authenticate")}
        self.answer(r.status, r.read(), **keep)

    def do_CONNECT(self):
        """The driver's own HTTP client tunnels even plain http through the proxy."""
        if self.headers.get("Proxy-Authorization") != _basic(USER, PASSWORD):
            return self.answer(407, Proxy_Authenticate='Basic realm="proxy"')
        self.close_connection = True
        with socket.create_connection(("127.0.0.1", self.server.site_port)) as up:
            self.connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            threading.Thread(target=_copy, args=(up, self.connection), daemon=True).start()
            _copy(self.connection, up)


def _copy(source, target):
    with contextlib.suppress(OSError):
        while data := source.recv(65536):
            target.sendall(data)


@pytest.fixture
def rig():
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    site.passwords_seen = []
    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    proxy.asked, proxy.site_port = 0, site.server_port
    for s in (site, proxy):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    yield site, proxy
    for s in (site, proxy):
        s.shutdown()
        s.server_close()


def _config(proxy):
    return {"server": f"http://127.0.0.1:{proxy.server_port}",
            "username": USER, "password": PASSWORD}


def _in_session(steps, profile, **launch):
    """Run ``steps(session)`` in a real browser session and return its result."""
    async def go():
        s = await browser.launch_session(profile, headless=True, **launch)
        try:
            return await steps(s)
        finally:
            await browser.close_session(s)
    return asyncio.run(go())


def test_a_website_that_asks_never_gets_the_proxy_login(rig, tmp_path):
    site, proxy = rig

    async def steps(s):
        await s.page.goto("http://site.test/", timeout=20_000)
        title = await s.page.title()
        with contextlib.suppress(Exception):   # Chrome may report the 401 as an error
            await s.page.goto("http://site.test/login", timeout=20_000)
        # The driver has a second HTTP client, which plugins can use.
        for client in (s.context.request, s.page.request):
            assert (await client.get("http://site.test/login")).status == 401
        return title

    assert _in_session(steps, tmp_path / "p", proxy=_config(proxy)) == "front page"
    assert proxy.asked                             # the proxy did get its login
    assert site.passwords_seen == []


def test_a_page_gets_its_401_at_once(rig, tmp_path):
    """Left to Chrome, the prompt would wait for a login box that nobody can see."""
    site, proxy = rig

    async def steps(s):
        await s.page.goto("http://site.test/", timeout=20_000)
        return await asyncio.wait_for(
            s.page.evaluate("fetch('/login').then(r => r.status, e => String(e))"), 10)

    assert _in_session(steps, tmp_path / "p", proxy=_config(proxy)) == 401
    assert site.passwords_seen == []


def test_a_website_login_without_a_proxy_still_works(rig):
    """The guard covers every driver of this process, so also a plugin's own browser."""
    site, _ = rig
    url = f"http://127.0.0.1:{site.server_port}/login"

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page(http_credentials={"username": "site", "password": "pw"})
            found = (await page.goto(url)).status, (await page.request.get(url)).status
            await b.close()
            return found

    assert asyncio.run(go()) == (200, 200)


@pytest.mark.parametrize("given_to", ["browser", "context"])
def test_a_proxy_in_a_plugins_own_browser_is_covered(rig, given_to):
    site, proxy = rig
    own = {"proxy": _config(proxy)}

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch(
                channel="chrome", headless=True, **(own if given_to == "browser" else {}),
                args=["--unsafely-treat-insecure-origin-as-secure=http://site.test"])
            page = await b.new_page(**(own if given_to == "context" else {}))
            await page.goto("http://site.test/", timeout=20_000)
            found = [await page.evaluate("fetch('/login').then(r => r.status)"),
                     await page.evaluate("""async () => {
                         await navigator.serviceWorker.register("/sw.js");
                         const answer = new Promise((done) => {
                             navigator.serviceWorker.onmessage = (e) => done(e.data); });
                         (await navigator.serviceWorker.ready).active.postMessage("go");
                         return answer; }""", isolated_context=False),
                     (await page.request.get("http://site.test/login")).status]
            await b.close()
            return found

    assert asyncio.run(asyncio.wait_for(go(), 40)) == [401, 401, 401]
    assert proxy.asked
    assert site.passwords_seen == []


def _full_disk(*a, **k):
    raise OSError(28, "No space left on device")


def test_a_driver_is_judged_by_its_own_answer(rig, tmp_path, monkeypatch):
    """A later driver that did load the script, a plugin's own, used to vouch for the
    daemon's driver, and the website got the login."""
    site, proxy = rig

    async def go():
        registry = SessionRegistry()
        with monkeypatch.context() as m:
            m.setattr(tempfile, "NamedTemporaryFile", _full_disk)
            daemons_own = await registry._ensure_pw()
        async with async_playwright():
            assert driver_guard.active()
            with pytest.raises(RuntimeError, match="proxy has a login"):
                await browser.launch_session(tmp_path / "p", headless=True, pw=daemons_own,
                                             proxy=_config(proxy))
        await registry._maybe_stop_pw()

    asyncio.run(go())
    assert proxy.asked == 0


def _start_a_driver():
    async def go():
        async with async_playwright():
            pass
    asyncio.run(go())


def test_the_guard_loads_from_any_folder(tmp_path, monkeypatch):
    """A folder like ~/Téléchargements used to stop every driver from starting."""
    folder = tmp_path / 'José\'s "Документы" 用户 \\ tab\there, line\nbreak'
    folder.mkdir()
    script = folder / "driver_guard.cjs"
    script.write_bytes(driver_guard._SCRIPT.read_bytes())
    monkeypatch.setattr(driver_guard, "_SCRIPT", script)
    _start_a_driver()
    assert driver_guard.active()


def test_without_a_temp_folder_only_a_proxy_login_is_refused(monkeypatch):
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _full_disk)
    _start_a_driver()
    assert not driver_guard.active()


def test_without_the_script_only_a_proxy_login_is_refused(tmp_path, monkeypatch):
    """Node refuses to start when the file is gone, say after a checkout of an old version."""
    monkeypatch.setattr(driver_guard, "_SCRIPT", tmp_path / "gone.cjs")
    _start_a_driver()
    assert not driver_guard.active()


def test_an_old_drivers_answer_does_not_count_for_a_new_one():
    """After a restart, a driver that never loaded the script must not pass."""
    _start_a_driver()
    assert driver_guard.active()
    _transport.get_driver_env()      # the next driver is starting and has said nothing yet
    assert not driver_guard.active()


def _driver_node(env, script, *args):
    node, _ = _driver.compute_driver_executable()
    return subprocess.run([node, "-e", script, *args], env=env, capture_output=True, text=True,
                          timeout=30)


PAGES = "const shouldProvideCredentials = this._shouldProvideCredentials(event.request.url);"
CLIENT = "httpCredentials: this._context._options.httpCredentials,"


@pytest.mark.parametrize("lines, ok", [([PAGES, CLIENT], True), ([], False), ([PAGES], False),
                                       ([CLIENT], False), ([PAGES, CLIENT, PAGES], False)])
def test_only_a_driver_with_both_lines_once_gets_an_ok(tmp_path, lines, ok):
    """When a new Patchright changes a line, this answer is all that stops the leak."""
    bundle = tmp_path / "coreBundle.js"
    bundle.write_text("".join(f"/* {line} */" for line in lines) + "console.log('started')")
    r = _driver_node(_transport.get_driver_env(), "require(process.argv[1])", str(bundle))
    assert r.stdout == "started\n", r.stderr
    assert driver_guard.active() is ok


# ─── a tab that closes at once ──────────────────────────────────────────

TABS = "this._networkManager.setRequestInterception(true);"
FORMS = ['eventsHelper.addEventListener(session2, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),',
         "if (this._alreadyTrackedNetworkIds.has(event.networkId)) return;"]


@pytest.mark.parametrize("forms", [FORMS, FORMS[:1], FORMS[1:]], ids=["forms", "no-second", "no-first"])
@pytest.mark.parametrize("tabs", [[TABS], [], [TABS, TABS]], ids=["tabs", "no-tabs", "tabs-twice"])
@pytest.mark.parametrize("proxy", [[PAGES, CLIENT], [PAGES]], ids=["proxy", "no-proxy"])
def test_each_change_is_on_its_own(tmp_path, caplog, proxy, tabs, forms):
    bundle = tmp_path / "coreBundle.js"
    bundle.write_text("function made() {" + "\n".join(f"/* {x} */" for x in [*proxy, *tabs, *forms])
                      + "}\nconsole.log(JSON.stringify(made.toString()))")
    r = _driver_node(_transport.get_driver_env(), "require(process.argv[1])", str(bundle))
    made = json.loads(r.stdout)
    assert ("withhold" in made) is (len(proxy) == 2)
    assert made.count(TABS[:-1] + ".catch(() => {});") == (len(tabs) == 1)
    assert ("frameStartedNavigating" in made, "failRequest" in made) == ((True, True) if forms == FORMS else (False, False))
    assert driver_guard.active() is (len(proxy) == 2)
    said = "\n".join(x.getMessage() for x in caplog.records)
    assert ("proxy login" in said) is (len(proxy) != 2)
    assert (f"end this driver, and all sessions with it: found {len(tabs)} times" in said) is (len(tabs) != 1)
    assert ("sends the form again: found " in said) is (forms != FORMS)


def test_the_installed_driver_has_all_the_lines_once(caplog):
    """The change for tabs goes away with the update to Patchright 1.64.4, which has it."""
    _, cli = _driver.compute_driver_executable()
    text = (Path(cli).parent / "lib" / "coreBundle.js").read_text(encoding="utf-8")
    assert [text.count(x) for x in (PAGES, CLIENT, TABS, *FORMS)] == [1] * 5
    _start_a_driver()
    assert driver_guard.active() and not caplog.records


def test_the_report_is_only_ok_when_all_is_well():
    """A daemon of 0.24.0 that goes on after an update loads this script with its next driver,
    but compares the whole report with "ok". With more in it, it would refuse every proxy that
    has a login, until somebody restarts it."""
    _start_a_driver()
    assert Path(driver_guard._report.name).read_text() == "ok"


@pytest.mark.parametrize("report, safe, logs", [
    ("ok", True, []), ("ok\ntabs: found 0 times", True, ["tab"]), ("found 1 and 0 times", False, ["login"]),
    ("ok\nforms: found 0 and 1 times", True, ["form"]),
    ("found 1 and 0 times\ntabs: found 2 times\nforms: found 0 and 1 times", False, ["login", "tab", "form"]),
    ("?", False, ["login"]), (None, False, ["login"])])
def test_what_each_report_means(tmp_path, monkeypatch, caplog, report, safe, logs):
    """"?": the script was not loaded. None: there is no report."""
    file = None
    if report is not None:
        (tmp_path / "report").write_text(report)
        file = open(tmp_path / "report", "rb")
    monkeypatch.setattr(driver_guard, "_report", file)
    assert driver_guard.active() is safe
    said = [x.getMessage() for x in caplog.records]
    assert [next(w for w in ("login", "tab that", "form") if w in x).split()[0] for x in said] == logs
    if file:
        file.close()


def test_tabs_that_close_at_once_do_not_end_the_driver():
    """The tab of a download closes while the driver still sets it up. That ended the driver,
    and with it the open pages of all sessions. A daemon of its own: if it goes wrong here,
    nothing else goes with it."""
    page = "<title>t</title><a id=f target=_blank href=/file.txt>file</a>" + WORDS
    site = Site({"/": page})
    vb = Vb(site, VIBATCHIUM_SELF_HEAL="0")
    names = [f"tabs-{n}" for n in range(4)]

    def clicks(name):
        def ask(cmd, **args):
            return vb.daemon.call(cmd, args, session=name)
        ask("start", headless=True)
        ask("go", url=site.url + "/", wait_for_render=False)
        for _ in range(100):
            with contextlib.suppress(DaemonError):      # the tab of the last one can close under it
                ask("click", target="#f")
        return ask("title")["title"]
    try:
        with ThreadPoolExecutor(len(names)) as pool:
            assert list(pool.map(clicks, names)) == ["t"] * len(names)
    finally:
        vb.close()
        site.close()


def test_a_lost_report_does_not_stop_the_driver(tmp_path):
    bundle = tmp_path / "coreBundle.js"
    bundle.write_text("console.log('started')")
    env = _transport.get_driver_env()
    driver_guard._report.close()
    r = _driver_node(env, "require(process.argv[1])", str(bundle))
    assert r.stdout == "started\n", r.stderr


def test_the_driver_keeps_the_settings_to_itself(monkeypatch):
    """What the driver starts, Chrome and any program Chrome opens, gets the user's own
    NODE_OPTIONS back. A worker thread, which loads the script again, must survive it."""
    monkeypatch.setenv("NODE_OPTIONS", "--no-warnings")
    env = _transport.get_driver_env()
    r = _driver_node(env, """
        const { Worker } = require("worker_threads");
        const left = [process.env.NODE_OPTIONS, process.env.VIBATCHIUM_DRIVER_GUARD ?? null];
        new Worker("require('worker_threads').parentPort.postMessage('alive')", { eval: true })
          .on("message", (m) => console.log(JSON.stringify([...left, m])));""")
    assert json.loads(r.stdout) == ["--no-warnings", None, "alive"], r.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_chrome_does_not_inherit_the_settings(tmp_path):
    async def steps(s):
        found = []
        for p in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if os.fsencode(tmp_path) in (p / "cmdline").read_bytes():
                    found.append((p / "environ").read_bytes())
        return found

    environments = _in_session(steps, tmp_path / "p")
    assert environments
    assert not any(b"driver_guard" in e or b"VIBATCHIUM_DRIVER_GUARD" in e for e in environments)

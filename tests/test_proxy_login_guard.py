"""A proxy's login goes to the proxy, never to a website that asks for a password.

Patchright's driver used to answer every login prompt with the proxy's username and password
(playwright#43326), and vibatchium changed that as the driver loaded. Since 1.65 it doesn't. The
tests for it stay, and with them those for vibatchium/daemon/driver_guard.py, which still changes
the driver.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import http.client
import http.server
import importlib.metadata
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from patchright._impl import _driver, transport
from patchright.async_api import async_playwright

from vibatchium import cli, client, login, updates
from vibatchium.client import DaemonError
from vibatchium.daemon import browser, driver_guard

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
onmessage = (e) => fetch(e.data).then((r) => e.source.postMessage(r.status));
"""


class _Site(_Quiet):
    """Asks for a password on /login, notes any it is given, and takes site:pw."""

    def do_GET(self):
        sent = self.headers.get("Authorization")
        if sent:
            self.server.passwords_seen.append(sent)
        if self.path.startswith("/login") and sent != _basic("site", "pw"):
            self.server.asked_for.append(self.path)
            self.answer(401, b"password please", WWW_Authenticate='Basic realm="site"')
        elif self.path == "/sw.js":
            self.answer(200, SERVICE_WORKER, Content_Type="text/javascript")
        elif self.path == "/worker.js":
            self.answer(200, b"onmessage = (e) => fetch(e.data);", Content_Type="text/javascript")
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
    site.passwords_seen, site.asked_for = [], []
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
            await s.page.goto("http://site.test/login", timeout=5000)
        # The driver has a second HTTP client, which plugins can use.
        for http_client in (s.context.request, s.page.request):
            assert (await http_client.get("http://site.test/login")).status == 401
        return title

    assert _in_session(steps, tmp_path / "p", proxy=_config(proxy)) == "front page"
    assert proxy.asked                             # the proxy did get its login
    assert site.passwords_seen == []


async def _status(answer):
    try:
        return (await answer).status
    except Exception as exc:  # noqa: BLE001
        return str(exc).splitlines()[0]


@pytest.mark.parametrize("login, status", [(None, 401), ("site", 200)])
def test_every_way_to_ask_gets_the_answer_of_the_site_at_once(rig, tmp_path, login, status):
    """Behind a proxy with a login, Chrome asks the driver what to say to a site that wants a password.
    Without an answer it would wait for a login box that nobody can see."""
    site, proxy = rig
    own = {"http_credentials": {"username": "site", "password": "pw"}} if login else {}

    async def go():
        async with async_playwright() as p:
            c = await p.chromium.launch_persistent_context(
                tmp_path / "p", channel="chrome", headless=True, proxy=_config(proxy), **own,
                args=["--unsafely-treat-insecure-origin-as-secure=http://site.test"])
            page = c.pages[0]
            await page.goto("http://site.test/", timeout=20_000)
            found = await asyncio.wait_for(page.evaluate("""async () => {
                const told = (who, on) => new Promise((done) => { who[on] = (e) => done(e.data); });
                const loads = (tag) => new Promise((done) => {
                    const e = Object.assign(document.createElement(tag), {src: "/login?" + tag});
                    e.onload = () => done("loaded"); e.onerror = () => done("no image");
                    document.body.append(e); });
                const xhr = new XMLHttpRequest();
                xhr.open("GET", "/login?xhr");
                await navigator.serviceWorker.register("/sw.js");
                const worker = (await navigator.serviceWorker.ready).active;
                const answer = told(navigator.serviceWorker, "onmessage");
                worker.postMessage("/login?service-worker");
                return {fetch: (await fetch("/login?fetch")).status,
                        xhr: await new Promise((done) => { xhr.onloadend = () => done(xhr.status); xhr.send(); }),
                        iframe: await loads("iframe"), image: await loads("img"), worker: await answer}; }""",
                isolated_context=False), 10)
            found["page"] = await _status(page.goto("http://site.test/login", timeout=5000))
            for name, asks in (("context.request", c.request), ("page.request", page.request)):
                found[name] = await _status(asks.get("http://site.test/login", timeout=5000))
            await c.close()
            return found

    assert asyncio.run(go()) == {**dict.fromkeys(("fetch", "xhr", "worker", "page", "context.request", "page.request"), status),
                                 "iframe": "loaded", "image": "no image"}
    assert set(site.passwords_seen) == ({_basic("site", "pw")} if login else set())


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
            # Nobody waits for the answers here: what counts is what the site is sent.
            await page.evaluate("""async () => {
                await navigator.serviceWorker.register("/sw.js");
                (await navigator.serviceWorker.ready).active.postMessage("/login?service-worker");
                new Worker("/worker.js").postMessage("/login?worker");
                fetch("/login?page");
                document.body.append(Object.assign(new Image(), {src: "/login?image"}),
                    Object.assign(document.createElement("iframe"), {src: "/login?iframe"})); }""",
                isolated_context=False)
            assert (await page.request.get("http://site.test/login?client")).status == 401
            ways = {"/login?" + way for way in ("service-worker", "worker", "page", "image", "iframe", "client")}
            for _ in range(100):
                if ways <= set(site.asked_for):
                    break
                await asyncio.sleep(0.1)
            assert ways <= set(site.asked_for)
            await asyncio.sleep(1)          # a login would be sent with a second request
            await b.close()

    asyncio.run(asyncio.wait_for(go(), 40))
    assert proxy.asked
    assert site.passwords_seen == []


def _full_disk(*a, **k):
    raise OSError(28, "No space left on device")


def _start_a_driver():
    async def go():
        async with async_playwright():
            pass
    asyncio.run(go())


def _report():
    return Path(driver_guard._report.name).read_text()


def test_the_guard_loads_from_any_folder(tmp_path, monkeypatch):
    """A folder like ~/Téléchargements used to stop every driver from starting."""
    folder = tmp_path / 'José\'s "Документы" 用户 \\ tab\there, line\nbreak'
    folder.mkdir()
    script = folder / "driver_guard.cjs"
    script.write_bytes(driver_guard._SCRIPT.read_bytes())
    monkeypatch.setattr(driver_guard, "_SCRIPT", script)
    _start_a_driver()
    assert _report() == "ok"


def test_without_a_temp_folder_the_changes_are_still_made(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _full_disk)
    env = transport.get_driver_env()
    assert "driver_guard.cjs" in env["NODE_OPTIONS"]
    assert _driver_node(env, "console.log('started')").stdout == "started\n"
    driver_guard.check()
    assert len(caplog.records) == 1


def test_without_the_script_the_driver_starts_all_the_same(tmp_path, monkeypatch, caplog):
    """Node refuses to start when the file is gone, say after a checkout of an old version."""
    monkeypatch.setattr(driver_guard, "_SCRIPT", tmp_path / "gone.cjs")
    _start_a_driver()
    driver_guard.check()
    assert len(caplog.records) == 1


def _driver_node(env, script, *args):
    node, _ = _driver.compute_driver_executable()
    return subprocess.run([node, "-e", script, *args], env=env, capture_output=True, text=True,
                          timeout=30)


def test_the_installed_driver_takes_all_the_changes(caplog):
    _start_a_driver()
    driver_guard.check()
    assert not caplog.records


@pytest.mark.parametrize("bundle, answer", [("_proxyCredentials", "ok"), ("", "a driver from before 1.65")])
def test_a_daemon_from_before_the_update_can_read_the_answer(tmp_path, bundle, answer):
    """0.25 and older go on after an update and load this script with their next driver. They use a
    proxy that has a login only if the answer is "ok", whether or not our changes found their place.
    An old driver, say after a `git pull` without an install, still gives the login to websites."""
    (tmp_path / "coreBundle.js").write_text(f"/* {bundle} */ console.log('started')")
    env = transport.get_driver_env()
    report, options, *_ = json.loads(env["VIBATCHIUM_DRIVER_GUARD"])
    env["VIBATCHIUM_DRIVER_GUARD"] = json.dumps([report, options])      # as they start it
    r = _driver_node(env, "require(process.argv[1])", str(tmp_path / "coreBundle.js"))
    assert r.stdout == "started\n", r.stderr
    assert _report() == answer


def test_calls_of_a_daemon_from_before_the_update_end_at_their_limit(monkeypatch):
    """Its Python side gives the limit with the arguments of a call, where the driver doesn't look."""
    env, send = transport.get_driver_env, transport.PipeTransport.send

    def old_env():
        given = env()
        given["VIBATCHIUM_DRIVER_GUARD"] = json.dumps(json.loads(given["VIBATCHIUM_DRIVER_GUARD"])[:2])
        return given

    def old_send(self, message):
        limit = message.get("metadata", {}).pop("timeout", None)
        if limit is not None:
            message["params"]["timeout"] = limit
        send(self, message)

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch(channel="chrome", headless=True)
            page = await b.new_page()
            with pytest.raises(Exception, match="Timeout 500ms exceeded"):
                await asyncio.wait_for(page.click("#never", timeout=500), 10)
            await b.close()

    monkeypatch.setattr(transport, "get_driver_env", old_env)
    monkeypatch.setattr(transport.PipeTransport, "send", old_send)
    asyncio.run(go())


# As with a Patchright from before 1.65, which has no such module.
OLD = """import sys, patchright.async_api, patchright._impl as i
del i.transport; sys.modules["patchright._impl.transport"] = None
"""


@pytest.mark.parametrize("start", ["any command", "vb show"])
def test_no_daemon_starts_on_a_driver_that_gives_the_login_away(monkeypatch, tmp_path, start):
    monkeypatch.setattr(client, "daemon_is_running", lambda: False)
    monkeypatch.setattr(client, "DAEMON_CMD", [
        sys.executable, "-c", OLD + "from vibatchium.daemon.server import main; main()"])
    monkeypatch.setattr(updates, "driver_too_old", lambda: True)       # in this process
    with pytest.raises(client.DaemonError, match="too old for this version of vibatchium") as error:
        if start == "vb show":
            login._spawn_login_daemon({**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)}, tmp_path / "sock")
        else:
            client.spawn_daemon(wait=20)
    assert str(error.value).endswith(": " + updates.repair_command())


@pytest.mark.parametrize("args, says", [
    (["--version"], "version"), (["update", "--no-setup", "--no-restart"], "installs: "), (["setup", "--help"], "Usage")])
def test_the_commands_that_repair_it_work_with_an_old_driver(args, says):
    """`vb` itself crashed when it loaded the daemon's modules."""
    no_install = """
from subprocess import CompletedProcess
from vibatchium import cli
def _run(cmd, *, capture):
    print("installs:", *cmd)
    return CompletedProcess(cmd, 0, "", "")
cli._run = _run
cli.main()"""
    r = subprocess.run([sys.executable, "-c", OLD + no_install, *args], capture_output=True, text=True, timeout=30,
                       env={**os.environ, "VIBATCHIUM_NO_UPDATE_CHECK": "1"})
    assert r.returncode == 0 and says in r.stdout, (r.stdout, r.stderr)


@pytest.mark.parametrize("editable, pip, command", [
    (True, True, "{exe} -m pip install -e '{repo}[all]'"), (True, False, "uv pip install --python {exe} -e '{repo}[all]'"),
    (False, True, "vb update")], ids=["clone-pip", "clone-uv", "package"])
def test_the_error_has_the_command_for_this_install(monkeypatch, editable, pip, command):
    monkeypatch.setattr(updates, "is_editable", lambda: editable)
    monkeypatch.setattr(updates, "installed_extras", lambda: "[all]")
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if pip and name == "pip" else None)
    repo = Path(updates.__file__).resolve().parents[1]
    assert updates.why_no_daemon().endswith(": " + command.format(exe=sys.executable, repo=repo))


@pytest.mark.parametrize("installed, extras", [
    ("pillow anthropic aiohttp fastapi uvicorn curl_cffi pytest", "[all]"), ("pillow curl_cffi", "[annotate,fetch]"),
    ("pillow fastapi", "[annotate]"), ("", "")])
def test_the_command_names_the_extras_that_are_installed(monkeypatch, installed, extras):
    needs = ['patchright>=1', 'pillow>=13; extra == "annotate"', "curl_cffi>=0.17.1; extra == 'fetch'",
             'fastapi>=0.1; extra == "rest"', 'uvicorn[standard]>=0.2; extra == "rest"', 'pytest>=8; extra == "dev"',
             'ruff>=0.6; extra == "dev"', *(f'{p}>=1; extra == "all"' for p in (
                 "pillow", "anthropic", "aiohttp", "fastapi", "uvicorn[standard]", "curl_cffi"))]

    def distribution(name):
        if name not in installed.split():
            raise importlib.metadata.PackageNotFoundError(name)
        return name
    monkeypatch.setattr(importlib.metadata, "requires", lambda name: needs)
    monkeypatch.setattr(importlib.metadata, "distribution", distribution)
    assert updates.installed_extras() == extras


def test_without_a_package_no_extras_are_named(monkeypatch):
    """vb can also run from its folder alone, for example by PYTHONPATH."""
    def none(name):
        raise importlib.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(importlib.metadata, "requires", none)
    assert updates.installed_extras() == ""
    monkeypatch.setattr(updates, "driver_too_old", lambda: True)
    assert updates.repair_command() in updates.why_no_daemon()


def test_update_repairs_a_clone_whose_packages_are_too_old(monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "_is_editable_install", lambda: True)
    monkeypatch.setattr(updates, "driver_too_old", lambda: True)
    monkeypatch.setattr(updates, "repair_command", lambda: "uv pip install -e '/a b'")
    monkeypatch.setattr(cli, "_run", lambda cmd, *, capture: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    assert cli._update_dist(None)[0] == 0
    assert ran == [["uv", "pip", "install", "-e", "/a b"]]


FORMS = ['eventsHelper.addEventListener(session, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),',
         "_onRequestPaused(sessionInfo, event) {"]


@pytest.mark.parametrize("forms", [FORMS, FORMS[:1], FORMS[1:], FORMS * 2], ids=["both", "no-second", "no-first", "twice"])
def test_a_change_is_made_as_a_whole_or_not_at_all(tmp_path, caplog, forms):
    bundle = tmp_path / "coreBundle.js"
    bundle.write_text("console.log(JSON.stringify((function () {/* _proxyCredentials "
                      + "\n".join(forms) + " */}).toString()))")
    made = _driver_node(transport.get_driver_env(), "require(process.argv[1])", str(bundle)).stdout
    assert ("frameStartedNavigating" in made, "failRequest" in made) == ((True, True) if forms == FORMS else (False, False))
    driver_guard.check()
    said = "\n".join(x.getMessage() for x in caplog.records)
    assert (driver_guard.MISSING["forms"] + ": found " in said) is (forms != FORMS)
    assert "without vibatchium's changes" not in said


def test_only_the_main_frame_of_a_tab_can_come_with_a_request(tmp_path, caplog):
    """In the driver as it is installed. The mistake itself is a race, which nobody can bring about at will."""
    _, driver = _driver.compute_driver_executable()
    place = "requestWillBeSentEvent.frameId && !this._page.frameManager.mainFrame()) {"
    [line] = [x for x in (Path(driver).parent / "lib/coreBundle.js").read_text().splitlines() if place in x]
    bundle = tmp_path / "coreBundle.js"
    bundle.write_text(f"console.log((function () {{/* _proxyCredentials\n{line} */}}).toString())")
    made = _driver_node(transport.get_driver_env(), "require(process.argv[1])", str(bundle)).stdout
    assert place not in made
    assert line.replace(place, "requestWillBeSentEvent.frameId === this._page.delegate._targetId "
                               "&& !this._page.frameManager.mainFrame()) {") in made
    driver_guard.check()
    assert driver_guard.MISSING["tabs"] + ": found" not in "".join(x.getMessage() for x in caplog.records)


def test_each_change_has_its_text_for_the_log():
    names = re.findall(r"^CHANGES\.(\w+) = ", driver_guard._SCRIPT.read_text(), re.M)
    assert sorted(names) == sorted(driver_guard.MISSING)


# ─── a tab that closes at once ──────────────────────────────────────────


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
    env = transport.get_driver_env()
    driver_guard._report.close()
    r = _driver_node(env, "require(process.argv[1])", str(bundle))
    assert r.stdout == "started\n", r.stderr


def test_the_driver_keeps_the_settings_to_itself(monkeypatch):
    """What the driver starts, Chrome and any program Chrome opens, gets the user's own
    NODE_OPTIONS back. A worker thread, which loads the script again, must survive it."""
    monkeypatch.setenv("NODE_OPTIONS", "--no-warnings")
    env = transport.get_driver_env()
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

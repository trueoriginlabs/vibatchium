"""A goal's list of allowed sites holds for redirects, for sessions that start or restart
later, and if it can't be enforced there is no goal and no session."""
from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from vibatchium.daemon import backends
from vibatchium.daemon.browser import (
    BrowserSession,
    close_session,
    ensure_nav_guard,
    launch_session,
    remove_nav_guard,
)
from vibatchium.daemon.server import Daemon
from vibatchium.goals import store as gstore


@pytest.fixture
def site():
    """One server under two names: `localhost` is allowed, `127.0.0.1` is not."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if int(self.headers.get("content-length") or 0):
                self.rfile.read(int(self.headers["content-length"]))
            host = self.headers["Host"].split(":")[0]
            path = self.path.split("?")[0]
            seen.append((host, path))
            port = self.server.server_address[1]
            to = {"/out": f"http://127.0.0.1:{port}/end", "/chain": "/hop", "/hop": "/out",
                  "/inside": "/end", "/post": f"http://127.0.0.1:{port}/end",
                  "/login": f"http://u:pw@127.0.0.1:{port}/cb-path?code=s3cr3t"}.get(path)
            if to:
                self.send_response(307 if path == "/post" else 302)
                self.send_header("Location", to)
                self.end_headers()
                return
            body = (b"<a id=link href=/chain>x</a><a id=tab target=_blank href=/out>x</a>"
                    b"<form method=post action=/post><button id=send>x</button></form>"
                    b"<iframe src=/out?frame></iframe>" if path == "/start" else b"end")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_address[1]}", seen
    srv.shutdown()


@pytest.fixture
async def guarded(tmp_path):
    session = await launch_session(tmp_path, headless=True)
    session.nav_allowlist = {"localhost"}
    await ensure_nav_guard(session)
    yield session
    await close_session(session)


@pytest.mark.parametrize("path", ["/out", "/chain"])
async def test_a_redirect_out_of_the_allowlist_is_stopped(site, guarded, path):
    url, seen = site
    with pytest.raises(Exception, match="BLOCKED"):
        await guarded.page.goto(url + path, timeout=10_000)
    assert ("127.0.0.1", "/end") not in seen


@pytest.mark.parametrize("button", ["#link", "#send", "#tab"])
async def test_a_click_that_is_redirected_out_is_stopped(site, guarded, button):
    url, seen = site
    await guarded.page.goto(url + "/start", timeout=10_000)
    await guarded.page.frames[1].wait_for_load_state()
    assert seen.pop() == ("127.0.0.1", "/end")     # a frame may load from anywhere
    await guarded.page.click(button)
    await guarded.page.wait_for_timeout(1000)
    assert ("127.0.0.1", "/end") not in seen, seen


async def test_redirects_inside_the_allowlist_and_after_the_goal_work(site, guarded):
    url, seen = site
    await guarded.page.goto(url + "/inside", timeout=10_000)
    assert seen[-1] == ("localhost", "/end")
    guarded.nav_allowlist = None
    await remove_nav_guard(guarded)
    await guarded.page.goto(url + "/out", timeout=10_000)
    assert seen[-1] == ("127.0.0.1", "/end")


async def test_a_new_tab_inside_the_allowlist_opens(site, guarded):
    url, _ = site
    await guarded.page.goto(url + "/inside", timeout=10_000)
    async with guarded.context.expect_page(timeout=10_000) as opened:
        await guarded.page.evaluate("() => { window.open('/inside') }")
    tab = await opened.value
    await tab.wait_for_url("**/end", timeout=10_000)


async def test_the_log_names_only_the_blocked_site(site, guarded, caplog):
    url, _ = site
    with caplog.at_level(logging.DEBUG, logger="vibatchium"):
        with pytest.raises(Exception, match="BLOCKED"):
            await guarded.page.goto(url + "/login", timeout=10_000)
        with pytest.raises(Exception, match="BLOCKED"):
            await guarded.page.goto("http://127.0.0.1:1/cb-path?code=s3cr3t", timeout=10_000)
    lines = [r.getMessage() for r in caplog.records if "off-allowlist" in r.getMessage()]
    assert lines and all(line.endswith(" http://127.0.0.1") for line in lines), lines


# ─── no limits, no goal and no session ───────────────────────────────────

class _Cdp:
    def on(self, *a):
        pass

    async def send(self, *a):
        pass

    async def detach(self):
        pass


class _Browser:
    broken = False

    async def new_browser_cdp_session(self):
        if self.broken:
            raise RuntimeError("no CDP here")
        return _Cdp()


class _Context:
    def __init__(self):
        self.pages, self.routes, self.browser = [], [], _Browser()

    async def route(self, pattern, handler):
        self.routes.append(handler)

    async def unroute(self, pattern, handler):
        self.routes.remove(handler)


@pytest.fixture
def goals(tmp_path, monkeypatch):
    """A daemon whose browsers are stand-ins, and a function that calls its verbs."""
    monkeypatch.setattr(gstore, "GOALS_DB", tmp_path / "goals.db")
    d = Daemon()
    d.opened, d.closed = [], []

    async def launch(name, **kw):
        d.opened.append(BrowserSession(pw=None, context=_Context(), page=None,
                                       mode="launch", headless=True))
        return d.opened[-1]

    async def close(sess):
        d.closed.append(sess)

    monkeypatch.setattr(d.registry, "_launch_for", launch)
    monkeypatch.setattr(backends, "close", close)

    async def call(cmd, **args):
        return await d.dispatch({"id": "1", "cmd": cmd, "args": args})

    return d, call


async def test_a_goal_whose_list_cannot_be_enforced_does_not_start(goals, monkeypatch):
    d, call = goals
    sess = (await d.registry.create("S")).session
    monkeypatch.setattr(_Browser, "broken", True)
    g = (await call("goal_new", description="x", session="S", allow_domains="a.test"))["result"]
    r = await call("goal_next")
    assert not r["ok"] and "can't enforce the list of allowed sites" in r["error"]
    assert (await call("goal_show", goal_id=g["id"]))["result"]["status"] == "pending"
    assert sess.context.routes == [] and sess.nav_allowlist is None
    await call("goal_cancel", goal_id=g["id"])
    await call("goal_new", description="no list", session="S")
    assert (await call("goal_next"))["ok"]           # the session is free, and needs no watcher


@pytest.mark.parametrize("bad", [" ", ",", "https://"])
async def test_a_list_that_names_no_site_is_an_error(goals, bad):
    d, call = goals
    await d.registry.create("S")
    await call("goal_new", description="x", session="S", allow_domains=bad)
    r = await call("goal_next")
    assert not r["ok"] and "names no site" in r["error"]


async def test_a_session_that_starts_after_the_goal_gets_its_limits(goals, monkeypatch):
    d, call = goals
    g = (await call("goal_new", description="x", session="S", allow_domains="a.test",
                    caps="nav,content"))["result"]
    assert (await call("goal_next"))["ok"]
    for _ in range(2):                               # started late, then closed and reopened
        entry = await d.registry.create("S")
        assert entry.session.nav_allowlist == {"a.test"}
        assert len(entry.session.context.routes) == 1 and entry.session._nav_guard_cdp
        assert entry.flags["goal_domains"] == "a.test" and entry.flags["goal_caps"] == "nav,content"
        await d.registry.close("S")
    monkeypatch.setattr(_Browser, "broken", True)
    with pytest.raises(RuntimeError, match="can't enforce the list of allowed sites"):
        await d.registry.create("S")
    assert d.registry.get("S") is None and d.closed[-1] is d.opened[-1]
    await call("goal_cancel", goal_id=g["id"])
    entry = await d.registry.create("S")             # no goal: nothing to notice
    assert entry.session.nav_allowlist is None and entry.session.context.routes == []


async def test_a_relaunch_without_the_list_gives_no_session(goals, monkeypatch):
    d, _ = goals
    entry = await d.registry.create("S")
    entry.session.nav_allowlist = {"a.test"}
    old = entry.session
    monkeypatch.setattr(_Browser, "broken", True)
    with pytest.raises(RuntimeError, match="can't enforce the list of allowed sites"):
        await d.registry.relaunch("S")
    assert entry.session is old and d.closed == [old, d.opened[-1]]

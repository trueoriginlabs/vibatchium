"""A goal's allowlist also holds when an allowed site redirects somewhere else."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from vibatchium.daemon.browser import (
    close_session,
    ensure_nav_guard,
    launch_session,
    remove_nav_guard,
)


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
                  "/inside": "/end", "/post": f"http://127.0.0.1:{port}/end"}.get(path)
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

"""Closing a session revives nothing, a dead website is not a daemon error, and
an operator can keep the shared daemon off the desktop."""
from __future__ import annotations

import asyncio
import logging
import types

import pytest

from vibatchium import client
from vibatchium.daemon import browser
from vibatchium.daemon.server import Daemon


class _Page:
    def __init__(self):
        self.closed, self.handlers, self.url = False, [], "about:blank"

    def on(self, _event, fn):
        self.handlers.append(fn)

    def is_closed(self):
        return self.closed

    def die(self):
        self.closed = True
        for fn in self.handlers:
            fn(self)


class _Context:
    def __init__(self):
        self.pages, self.opened = [_Page()], 0

    def on(self, *_):
        pass

    async def new_page(self):
        self.opened += 1
        page = _Page()
        self.pages.append(page)
        return page

    async def close(self):
        for p in list(self.pages):
            p.die()


def _session():
    ctx = _Context()
    s = browser.BrowserSession(pw=None, context=ctx, page=ctx.pages[0],
                               mode="launch", owns_pw=False)
    browser._wire_page_tracking(s)
    return s, ctx


def test_closing_a_session_does_not_reopen_its_last_tab(caplog):
    async def go():
        s, ctx = _session()
        with caplog.at_level(logging.WARNING):
            await browser.close_session(s)
            await asyncio.sleep(0)
        return ctx.opened

    assert asyncio.run(go()) == 0
    assert "revive failed" not in caplog.text


def test_a_last_tab_that_dies_on_its_own_is_still_replaced():
    async def go():
        s, ctx = _session()
        ctx.pages[0].die()
        await s._revive_task
        return ctx.opened, s.page.is_closed()

    assert asyncio.run(go()) == (1, False)


def _dispatch(exc, cmd="fetch"):
    d = Daemon()

    async def boom(_d, _args):
        raise exc

    d._handlers[cmd] = boom
    return asyncio.run(d.dispatch({"id": 1, "cmd": cmd, "args": {}}))


def test_a_dead_website_is_one_warning_line(caplog):
    dns = pytest.importorskip("curl_cffi.requests.exceptions").DNSError
    with caplog.at_level(logging.WARNING):
        r = _dispatch(dns("Could not resolve host: nope.invalid"))
    assert not r["ok"] and "DNSError: Could not resolve host" in r["error"]
    rec = [x for x in caplog.records if "fetch failed" in x.getMessage()]
    assert [(x.levelno, x.exc_info) for x in rec] == [(logging.WARNING, None)]


def test_a_bug_in_fetch_still_logs_a_traceback(caplog):
    with caplog.at_level(logging.WARNING):
        assert not _dispatch(KeyError("oops"))["ok"]
    assert any(x.levelno == logging.ERROR and x.exc_info for x in caplog.records)


@pytest.mark.parametrize("flag, primary, kept", [
    (False, True, True), (True, True, False), (True, False, True)])
def test_display_flag(monkeypatch, tmp_path, flag, primary, kept):
    f = tmp_path / "daemon-no-display"
    if flag:
        f.touch()
    monkeypatch.setattr(client, "NO_DISPLAY_FLAG", f)
    monkeypatch.setattr(client, "IS_PRIMARY_DAEMON", primary)
    names = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
    for k in names:
        monkeypatch.setenv(k, "x")
    seen = {}

    def popen(*_a, **kw):
        seen.update(kw["env"])
        return types.SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(client.subprocess, "Popen", popen)
    monkeypatch.setattr(client, "daemon_is_running", lambda *a, **k: True)
    client.spawn_daemon()
    assert [k in seen for k in names] == [kept] * 3
    assert seen["HOME"]

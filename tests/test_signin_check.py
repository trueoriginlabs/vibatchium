"""`vb login --check`: one look, a clear answer, and one message for the person."""
from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time

import pytest
from click.testing import CliRunner

from vibatchium import signin
from vibatchium.sdk import isolated_daemon

FILL = "<p>" + "Some text of a normal page. " * 8 + "</p>"
PAGES = {
    "in": (200, f"{FILL}<a>Sign out</a> Al@x.test"),
    "out": (302, "/signin"),
    "form": (200, f"{FILL}<input type=password>"),
    "hidden-form": (200, f"{FILL}<input type=password style='display:none'>"),
    "home": (302, "/welcome"),
    "broken": (500, FILL),
    "new-layout": (200, FILL),
    "wall": (200, f"<title>Just a moment...</title>{FILL}<input type=password>"),
    "late": (200, FILL + "<script>setTimeout(()=>document.body.append('Sign out Al@x.test'),2500)</script>"),
}


@pytest.fixture(scope="module")
def site():
    class H(http.server.BaseHTTPRequestHandler):
        shows = "in"

        def do_GET(self):
            code, body = {"/signin": PAGES["form"], "/welcome": (200, FILL),
                          "/job": (200, "<p id=n>0</p>")}.get(self.path) or PAGES[H.shows]
            self.send_response(code)
            if code == 302:
                self.send_header("Location", body)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    H.url = f"http://localhost:{srv.server_port}"
    yield H
    srv.shutdown()


CASES = [("in", None, "ok", "signed in"), ("in", "al@X.test", "ok", "signed in"),
         ("in", "bo@x.test", "wrong_account", "expected account"),
         ("late", "al@x.test", "ok", "signed in"), ("out", None, "needs_login", "password"),
         ("form", None, "needs_login", "password"), ("home", None, "needs_login", "another page"),
         ("hidden-form", None, "unknown", "layout"), ("broken", None, "unknown", "500"),
         ("new-layout", None, "unknown", "layout"), ("wall", None, "unknown", "bot check"),
         ("no answer", None, "unknown", "ERR_")]


@pytest.mark.parametrize("cases", [CASES[:4], CASES[4:8], CASES[8:]])
def test_what_each_page_means(site, monkeypatch, cases):
    from vibatchium.daemon.registry import SessionRegistry
    monkeypatch.setattr(signin, "WAIT_S", 4)

    async def go():
        reg = SessionRegistry()
        got = []
        try:
            page = (await reg.create("vbtest-signin", headless=True, ephemeral=True)).session.page
            for shows, account, *_ in cases:
                site.shows = shows
                base = site.url if shows in PAGES else "http://localhost:9"
                got.append(await signin.judge(page, {
                    "url": base + "/account", "signed_in": "@text:Sign out", "account": account}))
        finally:
            await reg.close_all()
        return got

    got = asyncio.run(go())
    assert [status for status, _ in got] == [c[2] for c in cases]
    assert all(c[3] in why and "localhost" not in why for c, (_, why) in zip(cases, got, strict=True))


@pytest.mark.parametrize("asked, now, gone", [
    ("https://x.test/a", "https://www.x.test/a/?ref=1", False),
    ("https://x.test/a", "https://x.test/login", True),
    ("https://x.test/a", "https://sso.test/a", True),
    ("https://x.test/#/a", "https://x.test/#/login", True)])
def test_moved(asked, now, gone):
    assert signin.moved(asked, now) is gone


def test_a_job_is_left_alone_and_the_person_hears_once(site, tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "vibatchium"
    profile = config / "profiles" / "shop"
    profile.mkdir(parents=True)
    inbox = tmp_path / "inbox"
    (config / "notify").write_text(f"#!/bin/sh\ncat >> {inbox}\necho >> {inbox}\n")
    (config / "notify").chmod(0o700)
    signin.save(profile, site.url + "/account", "@text:Sign out", None)
    login = f"vb login shop --url {site.url}/account"

    with isolated_daemon(home=str(home), warm=False) as d:
        def check():
            return d.call("login_check", session="shop")

        site.shows = "in"
        assert check()["status"] == "ok"
        assert "shop" not in d.call("status")["running_sessions"]       # closed again

        # A job has a page open, with something on it that a reload would lose.
        d.call("go", {"url": site.url + "/job", "wait_for_render": False}, session="shop")
        d.call("eval", {"expr": "document.querySelector('#n').textContent = 'half done'"},
               session="shop")
        site.shows = "out"
        first, second = check(), check()
        assert first["status"] == second["status"] == "needs_login"
        assert (first["notified"], second["notified"]) == ("now", "earlier")
        assert first["message"] == (f"shop: sign in again with "
                                    f"`vb session close shop && {login}`")
        assert inbox.read_text() == first["message"] + "\n"
        assert d.call("text", {"selector": "#n"}, session="shop")["text"] == "half done"
        assert len(d.call("pages", session="shop")["pages"]) == 1

        # Signed in again: the next time counts as new.
        site.shows = "in"
        assert check()["status"] == "ok"
        site.shows = "out"
        (config / "notify").write_text("#!/bin/sh\nexit 3\n")
        failed = check()
        assert failed["notified"] == "failed" and "error (3)" in failed["not_delivered"]
        (config / "notify").write_text(f"#!/bin/sh\ncat > {inbox}\n")
        assert check()["notified"] == "now"                             # so it is tried again


def test_a_program_that_hangs_is_stopped_with_all_it_started(tmp_path, monkeypatch):
    prog = tmp_path / "notify"
    prog.write_text(f"#!/bin/sh\nsh -c 'sleep 3; touch {tmp_path}/late' &\nsleep 60\n")
    prog.chmod(0o700)
    monkeypatch.setattr(signin, "NOTIFY_PROGRAM", prog)
    monkeypatch.setattr(signin, "NOTIFY_TIMEOUT_S", 0.5)
    t0 = time.monotonic()
    assert "did not finish" in asyncio.run(signin.deliver("x"))
    assert time.monotonic() - t0 < 2
    time.sleep(3)
    assert not (tmp_path / "late").exists()


@pytest.mark.parametrize("mode", [0o600, 0o777])
def test_a_program_others_can_change_is_not_run(tmp_path, monkeypatch, mode):
    prog = tmp_path / "notify"
    prog.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    prog.chmod(mode)
    monkeypatch.setattr(signin, "NOTIFY_PROGRAM", prog)
    assert "is not used" in asyncio.run(signin.deliver("x"))
    assert not (tmp_path / "ran").exists()


async def test_a_session_without_a_check_says_how_to_set_one(monkeypatch):
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    out = await Daemon().dispatch({"cmd": "login_check", "id": "1",
                                   "args": {"_session": "vbtest-none"}})
    assert "vb login vbtest-none --url URL --signed-in TARGET" in out["error"]


@pytest.mark.parametrize("status, code", signin.EXIT_CODES.items())
def test_the_cli_ends_with_a_code_for_each_answer(monkeypatch, status, code):
    from vibatchium import cli
    monkeypatch.setattr(cli, "call", lambda verb, session: {"status": status, "reason": "why"})
    r = CliRunner().invoke(cli.cli, ["login", "--check", "shop"], obj={})
    assert (r.exit_code, r.output) == (code, f"{status}: why\n")


def test_the_cli_remembers_the_check_and_plain_login_changes_nothing(tmp_path, monkeypatch):
    from vibatchium import cli, login
    (tmp_path / "shop").mkdir()
    monkeypatch.setattr(cli, "PROFILES_DIR", tmp_path)
    monkeypatch.setattr(login, "run_login", lambda name, url: {"profile": "p", "sock": "s"})

    def run(*args):
        return CliRunner().invoke(cli.cli, ["login", "shop", *args], obj={})
    assert run("--url", "https://x.test/me").exit_code == 0
    assert signin.load(tmp_path / "shop") is None
    assert run("--url", "https://x.test/me", "--signed-in", "#me", "--account", "al").exit_code == 0
    f = tmp_path / "shop" / signin.FILE
    assert json.loads(f.read_text()) == {"url": "https://x.test/me", "signed_in": "#me",
                                         "account": "al", "told": False}
    assert f.stat().st_mode & 0o777 == 0o600
    run("--url", "https://x.test/other")
    assert signin.load(tmp_path / "shop")["url"] == "https://x.test/me"
    for bad in (["--signed-in", "#me"], ["--url", "u", "--account", "al"], ["--check", "--url", "u"],
                ["--url", "u", "--signed-in", "@e3"]):
        assert run(*bad).exit_code == 2

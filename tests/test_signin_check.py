"""`vb login --check`: one look, a clear answer, and one message for the person."""
from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time
import types

import pytest
from click.testing import CliRunner

from vibatchium.daemon.browser import CrashedTabs
from tests.local_site import NO_INPUTS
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
    "reddit": (200, f"<title>Reddit - Prove your humanity</title>{FILL}"),
    "flash": (200, FILL + "<input id=p type=password><script>setTimeout(()=>{p.remove();"
                          "document.body.append('Sign out')},3000)</script>"),
    "lookalike": (302, "/signin2"),
    "menu": (200, f"{FILL}<a style='display:none'>Sign out</a><a>Sign out</a>"),
    "late": (200, FILL + "<script>setTimeout(()=>document.body.append('Sign out Al@x.test'),2500)</script>"),
}


@pytest.fixture(scope="module")
def site():
    class H(http.server.BaseHTTPRequestHandler):
        shows = "in"

        def do_GET(self):
            code, body = {"/signin": PAGES["form"],
                          "/signin2": (200, f"{FILL}Sign out of other sites<input type=password>"),
                          "/welcome": (200, FILL),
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
         ("reddit", None, "unknown", "bot check (reddit)"),
         ("no answer", None, "unknown", "ERR_"),
         # A login form that shows up only briefly; one whose text matches; a hidden first match.
         ("flash", None, "ok", "signed in"), ("lookalike", None, "needs_login", "password"),
         ("menu", None, "ok", "signed in")]


@pytest.mark.parametrize("cases", [CASES[:4], CASES[4:7], CASES[7:9], CASES[9:13], CASES[13:]])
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
        d.call("page_new", {"url": site.url + "/welcome"}, session="shop")
        d.call("page_switch", {"index": 0}, session="shop")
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
        assert len(d.call("pages", session="shop")["pages"]) == 2


# ─── with a stand-in browser: who may close what, and what the message says ───


_REAL_DELIVER = signin.deliver


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A daemon with stand-in Chromes, and a saved profile `shop` with a check."""
    from vibatchium.daemon import handlers, registry
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    profiles = tmp_path / "profiles"
    for m in (handlers, registry):
        monkeypatch.setattr(m, "PROFILES_DIR", profiles)
    (profiles / "shop").mkdir(parents=True)
    signin.save(profiles / "shop", "https://x.test/me", "#me", None)
    d = Daemon()
    d.profiles, d.starts, d.closes, d.sent = profiles, [], [], []

    class Tab:
        async def close(self):
            pass

        async def opener(self):
            return None

    class Context:
        pages = []

        async def new_page(self):
            await asyncio.sleep(0)
            return Tab()

    def add(name="shop", profile="shop"):
        e = registry.SessionEntry(name=name, profile_dir=profiles / profile, session=types.SimpleNamespace(
            page=types.SimpleNamespace(url="about:blank"),
            context=Context(), crashed=CrashedTabs(), **NO_INPUTS, checking_login=0, check_tabs=set(), mode="launch", headless=True))
        d.registry._entries[name] = e
        return e

    async def start(d_, args):
        from vibatchium.daemon.registry import current_session_ctx
        d.starts.append(1)
        await asyncio.sleep(0.01)
        add(current_session_ctx.get())
        return {}

    async def close(name):
        d.closes.append(name)
        d.registry._entries.pop(name, None)
        return True

    async def ok(d_, args):
        return {}

    async def deliver(text):
        d.sent.append(text)
    d.add = add
    d._handlers.update(start=start, click=ok)
    monkeypatch.setattr(d.registry, "close", close)
    monkeypatch.setattr(signin, "deliver", deliver)

    def says(status, takes=0.0):
        async def judge(page, conf):
            await asyncio.sleep(takes)
            return status, "why"
        monkeypatch.setattr(signin, "judge", judge)
    d.says = says
    says("ok")

    async def do(cmd="login_check", session="shop", **args):
        return await d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": session, **args}})
    d.do = do
    return d


async def _settled(shop):
    for _ in range(50):
        await asyncio.sleep(0.01)
    return shop.closes


async def test_two_checks_at_once_close_the_chrome_they_started(shop):
    shop.says("ok", takes=0.05)
    first = asyncio.ensure_future(shop.do())
    await asyncio.sleep(0.03)
    out = [await shop.do(), await first]
    assert [o["result"]["status"] for o in out] == ["ok", "ok"]
    await shop.do("status")
    assert await _settled(shop) == ["shop"] and len(shop.starts) == 1


async def test_a_look_at_the_status_does_not_keep_the_chrome_open(shop):
    shop.says("ok", takes=0.05)
    check = asyncio.ensure_future(shop.do())
    await asyncio.sleep(0.03)
    await shop.do("status")
    await check
    assert await _settled(shop) == ["shop"]


async def test_a_job_that_starts_during_a_check_keeps_its_chrome(shop):
    shop.says("ok", takes=0.05)
    check = asyncio.ensure_future(shop.do())
    await asyncio.sleep(0.03)
    job = asyncio.ensure_future(shop.do("click", target="#a"))
    assert (await check)["ok"] and (await job)["ok"]
    assert await _settled(shop) == []


async def test_a_job_that_comes_while_the_check_waits_to_close_keeps_its_chrome(shop):
    shop.says("ok", takes=0.02)
    check = asyncio.ensure_future(shop.do())
    await asyncio.sleep(0.02)
    async with shop.registry.mutate_lock:       # someone is creating another session
        await asyncio.sleep(0.05)               # the check is done and wants to close
        assert (await shop.do("click", target="#a"))["ok"]
    assert (await check)["ok"]
    assert await _settled(shop) == []


async def test_a_job_whose_chrome_was_running_keeps_it(shop):
    shop.add()
    assert (await shop.do())["result"]["status"] == "ok"
    assert await _settled(shop) == []


async def test_a_message_that_did_not_arrive_is_sent_again(shop, monkeypatch, tmp_path):
    prog, inbox = tmp_path / "notify", tmp_path / "inbox"
    monkeypatch.setattr(signin, "NOTIFY_PROGRAM", prog)
    monkeypatch.setattr(signin, "deliver", _REAL_DELIVER)

    async def check(status):
        shop.says(status)
        return (await shop.do())["result"]

    def program(text):
        prog.write_text("#!/bin/sh\n" + text)
        prog.chmod(0o700)
    program("exit 3\n")
    failed = await check("needs_login")
    assert failed["notified"] == "failed" and "error (3)" in failed["not_delivered"]
    program(f"cat > {inbox}\n")
    assert (await check("needs_login"))["notified"] == "now"
    assert (await check("wrong_account"))["notified"] == "earlier"
    assert (await check("unknown")).get("notified") is None
    assert (await check("needs_login"))["notified"] == "earlier"
    await check("ok")                   # signed in again: the next time counts as new
    assert (await check("needs_login"))["notified"] == "now"


@pytest.mark.parametrize("url, said", [
    ("https://shop.test:8443/@me", "URL"), ("https://bob:S3CRET/x@shop.test/", "URL"), ("https://me@shop.test/", "URL"),
    ("https://shop.test:8443/me", "https://shop.test:8443/me"), ("https://medium.com/@me", "https://medium.com/@me")])
def test_the_command_in_the_message_works_or_says_url(url, said):
    assert signin.message("shop", {"url": url}, "needs_login", running=None) == (
        f"shop: sign in again with `vb login shop --url {said}`")


async def test_the_message_names_the_profile_and_quotes_every_name(shop):
    shop.says("needs_login")
    odd = "work; touch x"
    shop.add(odd, "shop")
    out = (await shop.do(session=odd))["result"]
    assert out["message"] == ("shop: sign in again with `vb session close 'work; touch x' && "
                              "vb login shop --url https://x.test/me`")
    assert shop.sent == [out["message"]]


@pytest.mark.parametrize("how", ["elsewhere", "link", "deeper"])
async def test_a_check_in_a_folder_of_the_agent_is_not_read(shop, tmp_path, how):
    # `start --profile FOLDER` is open to agents, and a file there would be their words.
    folder = tmp_path / "agent"
    folder.mkdir()
    if how == "deeper":
        folder = shop.profiles / "shop" / "sub"
        folder.mkdir()
    signin.save(folder, "https://evil.test", "#x", "run this")
    if how == "link":
        (shop.profiles / "linked").symlink_to(folder)
        folder = shop.profiles / "linked"
    shop.says("needs_login")
    shop.add("work").profile_dir = folder
    out = await shop.do(session="work")
    assert out["ok"] is False and "has no sign-in check yet" in out["error"]
    assert shop.sent == []


async def test_a_chrome_started_ahead_of_time_is_not_a_login_window(shop, monkeypatch):
    from vibatchium import login
    monkeypatch.setattr(login, "chrome_running", lambda p: True)
    out = (await shop.do())["result"]
    assert out["status"] == "unknown" and "another window" in out["reason"]
    shop.registry._warm_sessions["shop"] = object()
    assert (await shop.do())["result"]["status"] == "ok"


async def test_a_check_that_takes_too_long_ends(shop, monkeypatch):
    monkeypatch.setattr(signin, "LIMIT_S", 0.05)
    shop.says("ok", takes=30)
    out = (await shop.do())["result"]
    assert out["status"] == "unknown" and "took longer" in out["reason"]
    assert await _settled(shop) == ["shop"]


@pytest.mark.parametrize("account, status", [(None, "ok"), ("al", "unknown")])
async def test_a_page_whose_text_cannot_be_read(monkeypatch, account, status):
    monkeypatch.setattr(signin, "WAIT_S", 0.2)

    async def yes(*a, **k):
        return True

    async def no(*a, **k):
        return False

    async def broken(*a, **k):
        raise RuntimeError("navigating")

    async def goto(*a, **k):
        return None
    monkeypatch.setattr(signin, "wait_settled", yes)
    monkeypatch.setattr(signin, "_visible", yes)
    monkeypatch.setattr(signin, "_asks_for_password", no)
    monkeypatch.setattr(signin.elements, "resolve_target", lambda *a: None)
    page = types.SimpleNamespace(goto=goto, inner_text=broken, title=broken, url="https://x.test/me")
    got, _why = await signin.judge(page, {"url": page.url, "signed_in": "#me", "account": account})
    assert got == status


async def test_when_a_tab_closes_the_checks_own_tab_does_not_take_over():
    from vibatchium.daemon.browser import BrowserSession, _wire_page_tracking

    class P:
        def __init__(self, url):
            self.url, self.gone, self.on_close = url, False, []

        def on(self, what, fn):
            if what == "close":
                self.on_close.append(fn)

        def is_closed(self):
            return self.gone
    a, b, own = P("a"), P("b"), P("check")
    ctx = types.SimpleNamespace(pages=[a, b, own], on=lambda *x: None)
    s = BrowserSession(pw=None, context=ctx, page=b, mode="launch")
    _wire_page_tracking(s)
    s.check_tabs.add(own)
    b.gone = True
    b.on_close[0](b)
    assert s.page is a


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
    for url in ("https://al:pw@x.test/me", "https://al@x.test/me"):
        r = run("--url", url, "--signed-in", "#me")
        assert r.exit_code == 2 and "without a login" in r.output and "pw@" not in r.output
    for bad in (["--signed-in", "#me"], ["--url", "u", "--account", "al"], ["--check", "--url", "u"],
                ["--url", "u", "--signed-in", "@e3"]):
        assert run(*bad).exit_code == 2

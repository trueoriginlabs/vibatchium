"""Fixes in 0.23.1: saved logins and keys that got out, and commands that blocked others."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import tempfile
import time
import types

import pytest
from click.testing import CliRunner

from vibatchium import extract, fetch, proxy, safety
from vibatchium.daemon import handlers
from vibatchium.daemon import registry as R
from vibatchium.daemon.registry import SessionEntry

from tests.test_no_accidental_deletes import reg  # noqa: F401 — a fixture


async def _hang(*_a, **_k):
    await asyncio.sleep(3600)


@pytest.fixture
def daemon(monkeypatch, tmp_path):
    """A daemon with one session `t`, whose browser is a stand-in that a test fills."""
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    async def cookies():
        return []
    page = types.SimpleNamespace(url="about:blank")
    s = types.SimpleNamespace(page=page, target=page, frame_ref=None, mode="launch", headless=True,
                              context=types.SimpleNamespace(pages=[page], cookies=cookies), profile_dir=tmp_path,
                              checking_login=0, check_tabs=set())
    d.entry = d.registry._entries["t"] = SessionEntry(name="t", profile_dir=tmp_path, session=s)

    async def do(cmd, **args):
        return await d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": "t", **args}})
    d.do = do
    return d


@pytest.fixture
def quick(monkeypatch):
    """Every `bounded` in handlers gives up at once."""
    from vibatchium.daemon.settle import bounded
    monkeypatch.setattr(handlers, "bounded",
                        lambda call, what, timeout_s=0, **kw: bounded(call, what, 0.05, **kw))


# ─── a folder inside a saved profile ────────────────────────────────────


@pytest.mark.parametrize("inside", ["Default", "Default/Network"])
async def test_ephemeral_refuses_a_folder_inside_a_saved_profile(reg, tmp_path, inside):  # noqa: F811
    await reg.create("work")
    await reg.close("work")
    folder = tmp_path / "profiles" / "work" / inside
    folder.mkdir(parents=True, exist_ok=True)
    (tmp_path / "profiles" / "work" / "Default" / "Cookies").write_text("logins")
    with pytest.raises(RuntimeError, match="'work'"):
        await reg.create("tmp", profile_dir=folder, ephemeral=True)
    assert (tmp_path / "profiles" / "work" / "Default" / "Cookies").exists()


async def test_the_refusal_names_the_profile(reg, tmp_path):  # noqa: F811
    await reg.create("work")
    await reg.close("work")
    with pytest.raises(RuntimeError, match="'work' is a saved profile.*vb session delete work"):
        await reg.create("other", profile_dir=tmp_path / "profiles" / "work", ephemeral=True)


# ─── saving and restoring logins ────────────────────────────────────────


async def test_an_exported_login_is_readable_by_its_owner_only(daemon, tmp_path):
    async def storage_state(path=None):
        state = {"cookies": [{"name": "sid", "value": "ü"}], "origins": []}
        if path:                        # what Playwright does
            with open(path, "w") as f:
                json.dump(state, f)
        return state
    daemon.entry.session.context.storage_state = storage_state
    out = tmp_path / "state.json"
    was = os.umask(0o022)
    try:
        assert (await daemon.do("storage_export", path=str(out)))["ok"]
    finally:
        os.umask(was)
    assert out.stat().st_mode & 0o777 == 0o600
    assert json.loads(out.read_text())["cookies"][0]["value"] == "ü"


@pytest.mark.parametrize("cmd", ["storage_export", "checkpoint_save"])
async def test_a_stuck_page_does_not_block_saving_a_login_for_good(daemon, quick, cmd):
    s = daemon.entry.session
    s.context.storage_state = _hang
    s.page.is_closed = lambda: False
    s.page.title = s.page.evaluate = _hang
    out = await asyncio.wait_for(daemon.do(cmd), 5)
    assert out["ok"] is False and "no answer" in out["error"]
    assert not daemon.entry.lock.locked()


async def test_a_stuck_page_does_not_block_a_state_check_for_good(daemon, quick, monkeypatch):
    loc = types.SimpleNamespace(**dict.fromkeys(
        ("is_visible", "is_hidden", "is_enabled", "is_disabled", "is_checked", "is_editable"), _hang))
    monkeypatch.setattr(handlers, "_resolve_target", lambda *a: loc)
    out = await asyncio.wait_for(daemon.do("is", target="#a"), 5)
    assert out["ok"] is False and "no answer" in out["error"]


class _Tab:
    """A tab that notes what is written into which site."""

    def __init__(self, wrote, url="about:blank", moves=None):
        self.wrote, self.url, self.moves = wrote, url, moves or {}

    async def goto(self, url, **kw):
        self.url = self.moves.get(url, url)

    async def evaluate(self, js, items):
        store = "sessionStorage" if "sessionStorage" in js else "localStorage"
        self.wrote += [(self.url, store, i["name"]) for i in items]

    async def close(self):
        pass


def _saved(*urls):
    return {"origins": [{"origin": u, "localStorage": [{"name": f"key{n}", "value": "v"}],
                         "sessionStorage": [{"name": f"tab{n}", "value": "v"}]}
                        for n, u in enumerate(urls)]}


def _browse(daemon, url, moves=None):
    wrote = []
    s = daemon.entry.session
    s.page = s.target = _Tab(wrote, url, moves)

    async def nothing(*a):
        pass

    async def new_page():
        return _Tab(wrote, moves=moves)
    s.context.add_cookies, s.context.new_page = nothing, new_page
    return wrote


@pytest.mark.parametrize("open_page", [
    "https://site.com.evil.net/x", "https://site.com:8443/x", "http://site.com/", "https://site.community/"])
async def test_a_saved_login_is_not_written_into_a_site_with_a_similar_address(daemon, open_page):
    wrote = _browse(daemon, open_page)
    out = await daemon.do("storage_restore", state=_saved("https://site.com"))
    assert out["ok"], out
    assert {url for url, *_ in wrote} == {"https://site.com"}


async def test_a_saved_login_is_not_written_where_the_site_redirects_to(daemon):
    wrote = _browse(daemon, "about:blank", {"https://site.com": "https://other.net/"})
    out = await daemon.do("storage_restore", state=_saved("https://site.com"))
    assert wrote == [] and out["result"]["localStorage_items"] == 0


async def test_the_other_sites_are_restored_too_and_the_open_page_stays(daemon):
    wrote = _browse(daemon, "https://a.test/page")
    page = daemon.entry.session.page
    out = (await daemon.do("storage_restore", state=_saved("https://a.test", "https://b.test")))["result"]
    assert set(wrote) == {("https://a.test/page", "localStorage", "key0"),
                          ("https://a.test/page", "sessionStorage", "tab0"),
                          ("https://b.test", "localStorage", "key1")}
    # sessionStorage belongs to a tab, so the other site's can't be put back; it isn't counted.
    assert (out["localStorage_items"], out["sessionStorage_items"]) == (2, 1)
    assert daemon.entry.session.page is page and page.url == "https://a.test/page"


# ─── proxies ────────────────────────────────────────────────────────────


def test_names_are_looked_up_by_the_proxy():
    out = fetch.proxy_cfg_to_curl(proxy.parse("socks5://al:pw@p.test:1080"))
    assert out["https"] == "socks5h://al:pw@p.test:1080"
    assert fetch.proxy_cfg_to_curl(proxy.parse("http://p.test:80"))["https"] == "http://p.test:80"


@pytest.fixture
def curl(monkeypatch):
    """curl_cffi without a network; notes what is asked for and what this machine looks up."""
    seen = types.SimpleNamespace(asked=[], looked_up=[])

    class Session:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def request(self, method, url, **kw):
            seen.asked.append((url, kw["proxies"]))
            return types.SimpleNamespace(content=b"hi", status_code=200, headers={}, url=url)

    def lookup(host, *a, **k):
        seen.looked_up.append(host)
        return [(2, 1, 6, "", ("93.184.216.34", 0))]
    monkeypatch.setattr(fetch, "load_curl_cffi", lambda verb: types.SimpleNamespace(AsyncSession=Session))
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return seen


async def test_with_a_proxy_the_site_is_not_looked_up_on_this_machine(daemon, curl):
    out = await daemon.do("fetch", url="https://secret-site.test/", cookies=False, user_agent="x",
                          proxy="socks5://p.test:1080")
    assert out["ok"], out
    assert curl.looked_up == ["p.test"]


async def test_with_a_saved_proxy_the_site_is_not_looked_up_either(daemon, curl, tmp_path):
    proxy.save_session_proxy(tmp_path, "socks5://p.test:1080")
    out = await daemon.do("fetch", url="https://secret-site.test/", user_agent="x")
    assert out["ok"], out
    assert curl.looked_up == [] and "socks5h://" in curl.asked[0][1]["https"]


@pytest.mark.parametrize("host", ["127.0.0.1", "127.1", "2130706433", "localhost", "localhost.",
                                  "a.localhost", "169.254.169.254", "[::1]", "10.0.0.1"])
async def test_with_a_proxy_internal_addresses_are_still_refused(daemon, curl, host):
    out = await daemon.do("fetch", url=f"http://{host}/", cookies=False, user_agent="x", proxy="http://p.test:80")
    assert out["ok"] is False and "SSRF guard" in out["error"]
    assert curl.asked == []


@pytest.mark.parametrize("url, user", [
    ("http://al%40x:p%2Fw%23@p.test:80", "al@x"), ("socks5://al%40x:p%2Fw%23@p.test:80", "al@x"),
    ("brightdata://al%40x:p%2Fw%23@zone", "brd-customer-al@x-zone-zone"),
    ("iproyal://al%40x:p%2Fw%23@p.test:80", "al@x"), ("decodo://al%40x:p%2Fw%23@p.test:80", "user-al@x")])
def test_an_encoded_proxy_login_is_decoded_once(url, user):
    cfg = proxy.parse(url)
    assert (cfg["username"], cfg["password"]) == (user, "p/w#")
    assert ":p%2Fw%23@" in fetch.proxy_cfg_to_curl(cfg)["https"]


async def test_a_decoded_proxy_password_shows_up_nowhere(daemon, monkeypatch, caplog, tmp_path):
    caplog.set_level("DEBUG")
    daemon.flags["log_verbs"] = True
    url = "http://al:s3cr%2Ft%23@p.test:1"
    seen = [await daemon.do("proxy_set", url=url), await daemon.do("proxy_info")]

    async def launch(*a, **kw):
        assert kw["proxy"]["password"] == "s3cr/t#"
        raise RuntimeError(f"could not use {url}")
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    monkeypatch.setattr(R.SessionRegistry, "_ensure_pw", lambda self: asyncio.sleep(0))
    with pytest.raises(RuntimeError):
        await daemon.registry.create("p", profile_dir=tmp_path, headless=True)
    text = json.dumps(seen) + "".join(proxy.mask_logins(r.getMessage()) for r in caplog.records)
    assert "s3cr" not in text


async def test_proxy_info_wakes_a_parked_session_and_does_not_block_others(daemon, quick, monkeypatch):
    lifted = []

    async def lift(entry):
        lifted.append(entry.lock.locked())
    monkeypatch.setattr(handlers._freeze, "lift", lift)
    daemon.entry.session.context.new_page = _hang
    out = await asyncio.wait_for(daemon.do("proxy_info"), 5)
    assert out["ok"] and "no answer" in out["result"]["exit_ip_error"]
    assert lifted == [True] and not daemon.registry.mutate_lock.locked()


@pytest.mark.parametrize("args", [
    {"url": "https://slow.test/"}, {"url": "https://x.test/", "proxy": "http://slow.test:80"}])
async def test_a_slow_name_lookup_does_not_stop_the_daemon(daemon, curl, monkeypatch, args):
    def slow(host, *a, **k):
        time.sleep(0.6)
        return []
    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(fetch, "LOOKUP_TIMEOUT_S", 0.3, raising=False)
    longest, stop = 0.0, False

    async def heartbeat():
        nonlocal longest
        while not stop:
            t = time.monotonic()
            await asyncio.sleep(0.01)
            longest = max(longest, time.monotonic() - t)
    beat = asyncio.ensure_future(heartbeat())
    out = await daemon.do("fetch", cookies=False, user_agent="x", **args)
    stop = True
    await beat
    assert longest < 0.25
    assert out["ok"] is False and "looking up" in out["error"] and curl.asked == []


# ─── attach ─────────────────────────────────────────────────────────────


async def test_after_attach_the_users_own_chrome_runs_on_and_answers_its_own_dialogs():
    websockets = pytest.importorskip("websockets.asyncio.client")
    from vibatchium.daemon.browser import attach_session, close_session
    with tempfile.TemporaryDirectory(prefix="vb-attach-", ignore_cleanup_errors=True) as prof:
        p = subprocess.Popen(["google-chrome", "--headless", "--remote-debugging-port=0", "--no-first-run",
                              f"--user-data-dir={prof}", "data:text/html,<title>mine</title>"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            ready = os.path.join(prof, "DevToolsActivePort")
            for _ in range(100):
                if os.path.exists(ready) and open(ready).read().count("\n"):
                    break
                await asyncio.sleep(0.1)
            port = open(ready).read().split()[0]
            s = await attach_session(f"http://127.0.0.1:{port}")
            s.owns_pw, pw = False, s.pw         # as in the daemon, which shares one driver
            await close_session(s)

            import urllib.request
            tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json").read())
            [tab] = [t for t in tabs if t["title"] == "mine"]           # still open
            async with websockets.connect(tab["webSocketDebuggerUrl"]) as ws:
                async def send(n, method, **params):
                    await ws.send(json.dumps({"id": n, "method": method, "params": params}))
                await send(1, "Page.enable")
                await send(2, "Runtime.evaluate", expression="setTimeout(()=>{window.said=confirm('?')},0)")
                await asyncio.sleep(1)          # time enough for vb to dismiss it
                await send(3, "Page.handleJavaScriptDialog", accept=True)
                await asyncio.sleep(0.3)
                await send(4, "Runtime.evaluate", expression="String(window.said)")
                while (m := json.loads(await asyncio.wait_for(ws.recv(), 10))).get("id") != 4:
                    pass
            assert m["result"]["result"]["value"] == "true"
            again = await attach_session(f"http://127.0.0.1:{port}", pw=pw)
            assert "mine" in [await t.title() for t in again.context.pages]
            await close_session(again)
            assert p.poll() is None
            await pw.stop()
        finally:
            p.terminate()
            p.wait()


# ─── long input ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("unit", ["\n", "\r\n", " \n", "\n\t"])
def test_a_long_run_of_blank_lines_is_scanned_quickly(unit):
    t0 = time.monotonic()
    safety.scan_response("text", {"text": unit * 8_000 + "Hello"}, "flag-only")
    assert time.monotonic() - t0 < 1.5


def test_a_long_run_of_spaces_is_turned_into_markdown_quickly():
    t0 = time.monotonic()
    out = extract.html_to_markdown(f"<pre>a{' ' * 80_000}b</pre><p>c  </p>")
    assert time.monotonic() - t0 < 2
    assert "b" in out and "c" in out


async def test_a_large_request_gets_an_answer(daemon, monkeypatch):
    from vibatchium.daemon import server
    monkeypatch.setattr(server, "MAX_REQUEST", 300_000, raising=False)
    with tempfile.TemporaryDirectory(prefix="vb-") as folder:
        monkeypatch.setattr(server, "SOCK_PATH", type(R.PROFILES_DIR)(folder) / "s")
        monkeypatch.setattr(server, "PID_PATH", type(R.PROFILES_DIR)(folder) / "p")
        await daemon._bind_socket()

        async def ask(size):
            r, w = await asyncio.open_unix_connection(str(server.SOCK_PATH), limit=1_000_000)
            w.write(json.dumps({"id": "1", "cmd": "ping", "args": {"x": "a" * size}}).encode() + b"\n")
            line = await asyncio.wait_for(r.readline(), 10)
            w.close()
            return json.loads(line)
        assert (await ask(200_000))["ok"] is True
        for size in (400_000, 3_000_000):
            out = await ask(size)
            assert out["ok"] is False and "too long" in out["error"]
        assert (await ask(10))["ok"] is True
        daemon._server.close()


@pytest.mark.parametrize("url", ["https:/al:pw@x.test/me", "https:al:pw@x.test", "x.test/me",
                                 "ftp://x.test/", "https:///me"])
def test_the_sign_in_check_takes_only_a_real_address(monkeypatch, url):
    from vibatchium import cli, login
    monkeypatch.setattr(login, "run_login", lambda *a, **k: pytest.fail("opened a window"))
    r = CliRunner().invoke(cli.cli, ["login", "shop", "--url", url, "--signed-in", "#me"], obj={})
    assert r.exit_code == 2 and "http" in r.output and "pw" not in r.output

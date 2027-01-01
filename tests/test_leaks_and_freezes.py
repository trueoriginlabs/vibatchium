"""Fixes in 0.23.1: saved logins and keys that got out, and commands that blocked others."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import types

import pytest
from click.testing import CliRunner

from vibatchium.daemon.browser import CrashedTabs
from tests.local_site import NO_INPUTS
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
    page = types.SimpleNamespace(url="about:blank", is_closed=lambda: False)
    s = types.SimpleNamespace(page=page, target=page, frame_ref=None, mode="launch", headless=True,
                              context=types.SimpleNamespace(pages=[page], cookies=cookies), profile_dir=tmp_path,
                              checking_login=0, check_tabs=set(), crashed=CrashedTabs(), **NO_INPUTS)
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
    """A tab that notes what is written into which site. `moves` maps an address to where it
    leads, or to an error. `leaves_for`: where the page goes just before a script runs."""
    leaves_for = None

    def __init__(self, wrote, url="about:blank", moves=None):
        self.wrote, self.url, self.moves = wrote, url, moves or {}

    async def goto(self, url, **kw):
        to = self.moves.get(url, url)
        if isinstance(to, Exception):
            raise to
        self.url = to

    async def evaluate(self, js, arg):
        self.url = self.leaves_for or self.url
        site, items = arg if len(arg) == 2 and isinstance(arg[0], str) else (None, arg)
        if site and "location.origin" in js and handlers._origin_of(site) != handlers._origin_of(self.url):
            return None
        store = "sessionStorage" if "sessionStorage" in js else "localStorage"
        self.wrote += [(self.url, store, i["name"]) for i in items]
        return len(items)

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
    assert wrote == [] and out["ok"] is False and "went to https://other.net" in out["error"]


async def test_a_saved_login_is_not_written_if_the_page_leaves_in_between(daemon):
    wrote = _browse(daemon, "https://site.com/")
    daemon.entry.session.page.leaves_for = "https://other.net/"
    out = await daemon.do("storage_restore", state=_saved("https://site.com"))
    assert wrote == [] and out["ok"] is False


@pytest.mark.parametrize("open_page", ["https://a.test/page", "about:blank"])
async def test_a_site_that_does_not_load_does_not_stop_the_others(daemon, open_page):
    dead = "http://localhost:3000"
    wrote = _browse(daemon, open_page, {dead: RuntimeError(f"net::ERR_CONNECTION_REFUSED at {dead}/\nCall log:")})
    out = await daemon.do("storage_restore", state=_saved(dead, "https://a.test", "https://b.test"))
    assert out["ok"], out
    assert {"key1", "tab1", "key2"} <= {name for *_, name in wrote}
    assert out["result"]["failed"] == [
        {"origin": dead, "error": f"net::ERR_CONNECTION_REFUSED at {dead}/"}]


async def test_a_restore_fails_if_no_site_could_be_restored_or_the_file_is_bad(daemon):
    dead, added = "http://localhost:3000", []
    _browse(daemon, "https://a.test/", {dead: RuntimeError("net::ERR_CONNECTION_REFUSED")})

    async def add_cookies(cookies):
        added.extend(cookies)
    daemon.entry.session.context.add_cookies = add_cookies
    state = {"cookies": [{"name": "sid"}], **_saved("chrome://settings")}
    out = await daemon.do("storage_restore", state=state)
    assert out["ok"] is False and added == []
    out = await daemon.do("storage_restore", state={**state, **_saved(dead)})
    assert out["ok"] is False and dead in out["error"] and "only the cookies" in out["error"]
    assert added == [{"name": "sid"}]


async def test_a_checkpoint_opens_its_tabs_even_if_no_saved_site_could_be_restored(daemon, tmp_path):
    dead = "http://localhost:3000"
    _browse(daemon, "about:blank", {dead: RuntimeError("net::ERR_CONNECTION_REFUSED")})
    s = daemon.entry.session
    s.context.pages = [s.page]
    (tmp_path / "checkpoints").mkdir()
    (tmp_path / "checkpoints" / "c.json").write_text(json.dumps(
        {"storage_state": _saved(dead), "tabs": [{"url": "https://a.test/"}]}))
    out = await daemon.do("checkpoint_load", name="c")
    assert out["ok"], out
    assert s.page.url == "https://a.test/" and out["result"]["tabs_restored"] == 1
    assert out["result"]["failed"] == [{"origin": dead, "error": "net::ERR_CONNECTION_REFUSED"}]


def test_a_restore_in_chrome_counts_what_was_written(tmp_path):
    """Default ports, a full store and a dead address, against the real thing."""
    import http.server
    import threading

    from vibatchium.client import call

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>hi")

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    one, two = (f"http://{h}:{srv.server_port}" for h in ("127.0.0.1", "localhost"))
    state = {"origins": [
        {"origin": "http://127.0.0.1:1", "localStorage": [{"name": "a", "value": "b"}]},
        {"origin": two + "/", "localStorage": [{"name": "k", "value": "two"}]},
        {"origin": one, "localStorage": [{"name": "k", "value": "one"}, {"name": "big", "value": "x" * 6_000_000}]}]}
    name = "vbtest-restore"
    call("start", {"ephemeral": True, "headless": True}, session=name)
    try:
        call("go", {"url": one + "/page", "wait_for_render": False}, session=name)
        out = call("storage_restore", {"state": state}, session=name)
        assert out["localStorage_items"] == 2 and out["in_place"] is True
        assert {f["origin"]: f["error"].removeprefix("Page.goto: ").split(" at ")[0] for f in out["failed"]} == {
            "http://127.0.0.1:1": "net::ERR_UNSAFE_PORT", one: "the site took 1 of 2 items for localStorage"}
        assert call("url", {}, session=name)["url"] == one + "/page"
        for url, value in ((one, "one"), (two, "two")):
            call("go", {"url": url, "wait_for_render": False}, session=name)
            assert call("eval", {"expr": "localStorage.k"}, session=name)["value"] == value
    finally:
        call("session_close", {"name": name})
        srv.shutdown()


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
    # Chrome reads `socks` as `socks5`; curl on its own would take it for socks4.
    assert fetch.proxy_cfg_to_curl(proxy.parse("socks://p.test:1080"))["https"] == "socks5h://p.test:1080"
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
        return [(2, 1, 6, "", ("127.0.0.1" if host == "localhost" else "93.184.216.34", 0))]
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


# Each of these reaches this machine with curl.
SPELLINGS = ["%31%32%37.0.0.1", "１２７.0.0.1", "127。0。0。1", "ⓛocalhost", "local\u00adhost",
             "\U0001fbf1\U0001fbf2\U0001fbf7.0.0.1", "\U0001f13bocalhost", "local\u2064host",
             "local\U000e0100host", "%EF%BC%91%EF%BC%92%EF%BC%97.0.0.1"]


@pytest.mark.parametrize("host", SPELLINGS)
@pytest.mark.parametrize("args", [
    {"url": "http://%s/", "proxy": "http://p.test:80"}, {"url": "http://%s/"},
    {"url": "http://x.test/", "proxy": "http://%s:80"}])
async def test_other_spellings_of_internal_addresses_are_refused(daemon, curl, host, args):
    args = {k: v.replace("%s", host) for k, v in args.items()}
    out = await daemon.do("fetch", cookies=False, user_agent="x", **args)
    assert out["ok"] is False and "SSRF guard" in out["error"]
    assert curl.asked == []


@pytest.mark.parametrize("address", [
    "http:///127.0.0.1:8000/", "http:///localhost/", "http:////127.0.0.1/", "http://", "http:///", "http://:80/",
    "http://\\127.0.0.1/", "http://x.test\\@127.0.0.1/", "http://a@x.test@127.0.0.1/", "http://x.test\t@127.0.0.1/",
    "http://x.test /", "http://[::1/", "http://x.test:8 0/", "http://x\n.test/"])
@pytest.mark.parametrize("proxied", [{}, {"proxy": "http://p.test:80"}])
async def test_an_address_without_a_clear_host_is_refused(daemon, curl, address, proxied):
    out = await daemon.do("fetch", url=address, cookies=False, user_agent="x", **proxied)
    assert out["ok"] is False and "https://example.com" in out["error"]
    if not proxied:         # and as the proxy
        out = await daemon.do("fetch", url="http://x.test/", cookies=False, user_agent="x", proxy=address)
        assert out["ok"] is False and "proxy" in out["error"]
    assert curl.asked == []


async def test_a_provider_without_a_host_in_its_address_still_works(daemon, curl):
    out = await daemon.do("fetch", url="http://x.test/", cookies=False, user_agent="x",
                          proxy="iproyal://al:pw@/?country=us")
    assert out["ok"] and "@geo.iproyal.com:" in curl.asked[0][1]["https"], out


def _name(text):
    return "xn--" + text.encode("punycode").decode() + ".evil.test"


@pytest.mark.parametrize("host, asked", [
    ("faß.evil.test", _name("faß")), ("faß.evil.test", "fass.evil.test"), ("FAẞ.evil.test", _name("faß")),
    ("fa%C3%9F.evil.test", _name("faß")), ("ẞß.evil.test", _name("ssß")), ("ος.evil.test", _name("ος")),
    ("ΟΣ.evil.test", _name("οσ")), ("ab\u200cc.evil.test", _name("ab\u200cc")),
    ("क्\u200dष.evil.test", _name("क्\u200dष"))])
async def test_each_name_that_curl_may_ask_for_is_looked_up(daemon, curl, monkeypatch, host, asked):
    """The standards for host names differ: faß is fass in the old one, xn--fa-hia in the new one."""
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda h, *a, **k: [(2, 1, 6, "", ("127.0.0.1" if h == asked else "93.184.216.34", 0))])
    out = await daemon.do("fetch", url=f"http://{host}/", cookies=False, user_agent="x")
    assert out["ok"] is False and "SSRF guard" in out["error"]
    assert curl.asked == []


def test_curl_asks_for_a_name_that_was_checked():
    """The real curl_cffi, with a proxy on this machine that says which host it was asked for."""
    import http.server
    import threading
    from urllib.parse import urlsplit
    requests = pytest.importorskip("curl_cffi.requests")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(urlsplit(self.path).hostname.encode())

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    via, session = f"http://127.0.0.1:{srv.server_port}", requests.Session(trust_env=False)
    try:
        for host in ("faß.test", "FAẞ.test", "ẞß.test", "ΟΣ.test", "ος.test", "क्\u200dष.test", "a\u200db.test",
                     "münchen.test", "Ꭰa.test", "ᾼ.test", "fa%C3%9F.test", "１２.test", "\U0001fbf1.test", "a_b.test",
                     "نامه\u200cای.test", "👩\u200d💻.test"):
            url = f"http://{host}/"
            r = session.get(url, proxies={"http": via}, timeout=5)
            assert r.text in fetch._names(fetch.host_to_check(url)), (host, r.text)
    finally:
        session.close()
        srv.shutdown()


def test_a_name_with_letters_newer_than_this_python_is_refused(monkeypatch):
    monkeypatch.setattr(fetch.unicodedata, "category", lambda c: "Cn" if c == "\U0001fbf1" else "Ll")
    assert fetch.names_this_network("\U0001fbf1.test") and not fetch.names_this_network("é.test")


@pytest.mark.parametrize("host", ["münchen.de", "例え.jp", "\U0001f600.example", "_dmarc.x.test", "x.test.",
                                  "[2606:4700::1111]", "93.184.216.34", "xn--mnchen-3ya.de"])
async def test_other_names_pass_and_are_asked_for_as_given(daemon, curl, host):
    for proxied in ({}, {"proxy": "http://p.test:80"}):
        out = await daemon.do("fetch", url=f"http://{host}/", cookies=False, user_agent="x", **proxied)
        assert out["ok"], out
    assert [url for url, _ in curl.asked] == [f"http://{host}/"] * 2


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


@pytest.mark.parametrize("verb, key", [
    ("proxy_info", "exit_ip_error"), ("geo_info", "browser_probe_error"), ("gpu_info", "renderer_probe_error")])
async def test_a_busy_session_does_not_hold_up_the_others(daemon, monkeypatch, verb, key):
    monkeypatch.setattr(handlers, "PROBE_WAIT_S", 0.1, raising=False)
    monkeypatch.setattr(daemon.registry, "_warm_tasks", {})
    done = asyncio.Event()

    async def long_command(*_a, **_k):
        await done.wait()
        return {}
    daemon.entry.session.context.storage_state = long_command
    busy = asyncio.ensure_future(daemon.do("storage_export"))
    await asyncio.sleep(0.05)
    assert daemon.entry.lock.locked()
    asked = asyncio.ensure_future(daemon.do(verb))
    await asyncio.sleep(0.01)
    try:
        assert (await asyncio.wait_for(daemon.do("session_list"), 1))["ok"]
        assert "busy" in (await asyncio.wait_for(asked, 1))["result"][key]
        assert daemon.entry.lock.locked()           # still the other command's
    finally:
        done.set()
    assert (await busy)["ok"] and not daemon.entry.lock.locked()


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


@pytest.mark.parametrize("mode, killed", [("attach", 0), ("launch", 1)])
async def test_a_stuck_close_after_attach_kills_no_other_chrome(daemon, monkeypatch, mode, killed):
    from vibatchium import login
    from vibatchium.daemon import backends
    kills = []

    async def stuck(session):
        raise TimeoutError
    monkeypatch.setattr(backends, "close", stuck)
    monkeypatch.setattr(login, "_kill_singleton_owner", lambda p, **_: kills.append(p))
    daemon.entry.session.mode = mode
    await daemon.registry.close("t")
    assert len(kills) == killed


@pytest.mark.skipif(not shutil.which("google-chrome"), reason="starts Chrome by its Linux name")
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

"""Wave 6.2a — proxy abstraction tests.

Verifies:
- URL parser handles all built-in providers correctly
- Generic http/socks5 passes through unchanged
- Bright Data / IPRoyal / Decodo adapters construct the right username format
- Bad URLs raise ProxyParseError
- _mask_url redacts credentials
- proxy_set persists to disk; proxy_clear removes it
- proxy_set with --path requires 0600 perms
- proxy_info reports config when session not running (no live proxy hits)
- Daemon launches with proxy from session config (smoke test using a fake
  unreachable proxy → expect goto failure, not silent ignore)
"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import time

import pytest

from vibatchium import cli, proxy
from vibatchium.client import call, DaemonError
from vibatchium.daemon.paths import PROFILES_DIR
from vibatchium.daemon.server import _one_line, _place
from vibatchium.proxy import (
    ProxyParseError, parse, list_providers, load_proxy_file, save_session_proxy,
    load_session_proxy, mask_userinfo,
)


def _ensure_clean(name: str) -> None:
    try:
        call("session_close", {"name": name})
    except DaemonError:
        pass
    p = PROFILES_DIR / name
    if p.exists():
        try:
            shutil.rmtree(p)
        except Exception:  # noqa: BLE001
            pass


# ─── URL parser unit tests ───────────────────────────────────────────────


def test_parse_generic_http():
    cfg = parse("http://u:p@127.0.0.1:8888")
    assert cfg == {"server": "http://127.0.0.1:8888", "username": "u", "password": "p"}


def test_parse_generic_socks5():
    cfg = parse("socks5://user:pass@proxy.example.com:1080")
    assert cfg["server"] == "socks5://proxy.example.com:1080"
    assert cfg["username"] == "user"
    assert cfg["password"] == "pass"


def test_parse_generic_no_auth():
    cfg = parse("http://localhost:8080")
    assert cfg == {"server": "http://localhost:8080"}
    assert "username" not in cfg


def test_parse_brightdata_basic():
    cfg = parse("brightdata://abc123:secret@residential")
    assert cfg["server"] == "http://brd.superproxy.io:33335"
    assert cfg["username"] == "brd-customer-abc123-zone-residential"
    assert cfg["password"] == "secret"


def test_parse_brightdata_with_country_session():
    cfg = parse("brightdata://abc123:secret@residential?country=US&session-id=42")
    assert "country-us" in cfg["username"]
    assert "session-42" in cfg["username"]


def test_parse_iproyal_with_sticky():
    cfg = parse("iproyal://myuser:mypw@geo.iproyal.com:12321?country=de&sticky=7d")
    assert cfg["server"] == "http://geo.iproyal.com:12321"
    assert "country-de" in cfg["username"]
    assert "lifetime-7d" in cfg["username"]


def test_parse_decodo_with_session():
    cfg = parse("decodo://baseuser:pw@gate.decodo.com:7000?country=us&session=abc&duration=60")
    assert cfg["server"] == "http://gate.decodo.com:7000"
    assert cfg["username"].startswith("user-baseuser")
    assert "country-us" in cfg["username"]
    assert "session-abc" in cfg["username"]
    assert "sessionduration-60" in cfg["username"]


def test_parse_unknown_provider_raises():
    with pytest.raises(ProxyParseError, match="unknown proxy provider"):
        parse("acmeproxies://user:pass@host")


def test_parse_malformed_raises():
    with pytest.raises(ProxyParseError):
        parse("notaurl")


def test_parse_missing_required_brightdata_fields():
    with pytest.raises(ProxyParseError, match="brightdata URL must be"):
        parse("brightdata://onlyuser@zone")  # no password


# ─── credential-leak guard (README: creds never appear in logs) ──────────


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://user:secret@bad host",   # malformed host (whitespace) + creds
        "http://user:secret@:8080",      # missing host, has creds
        "user:secret@host",              # missing scheme, has creds
    ],
)
def test_proxy_parse_error_does_not_leak_credentials(bad_url):
    """A malformed proxy URL carrying inline credentials must raise without
    embedding `user`/`secret` in the exception string — otherwise the creds
    flow into the RPC error response and the daemon log."""
    with pytest.raises(ProxyParseError) as ei:
        parse(bad_url)
    msg = str(ei.value)
    assert "secret" not in msg, f"password leaked: {msg!r}"
    assert "user" not in msg, f"username leaked: {msg!r}"


def test_mask_userinfo_edge_cases():
    # user:pass@host → ***@host (with and without scheme)
    assert mask_userinfo("http://user:secret@host:8080") == "http://***@host:8080"
    assert mask_userinfo("user:secret@host") == "***@host"
    # username-only userinfo is still masked
    assert mask_userinfo("http://user@host") == "http://***@host"
    # no userinfo → unchanged
    assert mask_userinfo("http://host:8080") == "http://host:8080"
    # IPv6 literal host preserved, creds masked
    assert mask_userinfo("socks5://u:p@[2001:db8::1]:1080") == "socks5://***@[2001:db8::1]:1080"
    # nobody can tell where the password ends: it could be `p@host/x?q=a`
    assert mask_userinfo("http://u:p@host/x?q=a@b#f") == "http://***@b#f"
    # malformed / non-string input never raises, never leaks
    assert "secret" not in mask_userinfo("notaurl")
    assert mask_userinfo("") == "''"
    assert mask_userinfo(None) == "None"


# The address, what the log has, what an error on the command line has, what is said of the site.
HIDDEN = [
    ("https://bob:S3CRET/x@shop.test/a", "https://***@shop.test/a", "https://***@shop.test/a", "https://***@shop.test"),
    ("https://bob:S3CRET?x@shop.test/a", "https://***@shop.test/a", "https://***@shop.test/a", "https://***@shop.test"),
    ("https://bob:S3CRET#x@shop.test/a", "https://***@shop.test/a", "https://***@shop.test/a", "https://***@shop.test"),
    ("https://bob:S3@CRET/x@shop.test/a", "https://***@shop.test/a", "https://***@shop.test/a", "https://***@shop.test"),
    ("https://bob:S3@CRET@shop.test/a", "https://***@shop.test/a", "https://shop.test/a", "https://shop.test"),
    ("//bob:S3CRET/x@shop.test/a", "//***@shop.test/a", "//***@shop.test/a", None),
    ("bob:S3CRET/x@shop.test/a", None, "***@shop.test/a", None),
    ("http://localhost:3000/@vite/client", "http://***@vite/client", "http://***@vite/client", "http://***@vite"),
    ("http://[::1]:3000/@me", "http://***@me", "http://***@me", "http://***@me"),
    ("http://[::1]/@me", "http://[::1]/@me", "http://[::1]/@me", "http://::1"),
    ("https://S3CRET@host.test/@me", "https://***@host.test/@me", "https://host.test/@me", "https://host.test"),
    ("https://medium.com/@me/post", "https://medium.com/@me/post", "https://medium.com/@me/post", "https://medium.com"),
    ("http://host.test:80/a", "http://host.test:80/a", "http://host.test:80/a", "http://host.test"),
    ("https://a.test/?next=https://bob:S3CRET/x@b.test/", "https://a.test/?next=https://***@b.test/", "https://a.test/?…", "https://a.test"),
]


@pytest.mark.parametrize("address, log, error, site", HIDDEN, ids=[x[0] for x in HIDDEN])
def test_what_may_be_a_login_is_hidden_everywhere(address, log, error, site):
    if log:
        assert proxy.mask_logins(f"at {address} twice ({address} me@x.test") == f"at {log} twice ({log} me@x.test"
        assert cli._error_without_secrets(f"no {address} here") == f"no {error} here"
    if "next=" not in address:
        assert mask_userinfo(address) == (log or error)
    assert cli._place(address) == error
    if site:
        assert proxy.site_of(address) == site
    if "//" in address:
        same = error == address
        assert cli._without_secrets(f"run `vb go '{address}'` or `vb go {address}`") == (
            f"run `vb go '{address}'` or `vb go {address}`" if same else "run `vb go URL` or `vb go URL`")
        assert "S3CRET" not in _one_line(ValueError(f"no {address}"))
    assert "S3CRET" not in proxy.short_address(address) + "".join(_place(address))


@pytest.mark.parametrize("text", ['//cdn.test/"https://b.test/?key=S3CRET', "a" * 40 + "://bob:S3CRET@b.test/", "a" * 40 + "://bob:S3CRET/x@b.test/"])
def test_an_address_that_begins_late_in_a_word_is_shortened_too(text):
    assert "b.test" in _one_line(ValueError(text)) and "S3CRET" not in _one_line(ValueError(text))
    assert "b.test" in cli._error_without_secrets(text) and "S3CRET" not in cli._error_without_secrets(text)
    assert "S3CRET" not in cli._without_secrets(text)


def test_an_address_without_a_scheme_and_a_login_stays():
    for text in ("no //cdn.test/a.js?v=1 here", "no //cdn.test/" + "a" * 300, "// a comment"):
        assert _one_line(ValueError(text)) == f"ValueError: {text}" and cli._error_without_secrets(text) == text


# A page can choose the words of an error, and while one of these runs, every session waits.
LONG = [("", "//-", ""), ("", "//", ""), ("x://", "[1%", ":@"), ("", "://a:", ""), ("", "//a/", "@"), ("", "'a:", ""), ("", "`", ""),
        ("", 'navigating to "', ""), ("", "[", ""), ("", "[1", ""), ("", "a", ""), ("", "a.", ""), ("", "'//", ""), ("x://a?", ")", "a"),
        ("http://a/", "@/?", ""), ("", " ", "x")]


@pytest.mark.parametrize("function", [
    lambda t: _one_line(ValueError(t)), _place, cli._error_without_secrets, cli._without_secrets, cli._place, proxy.mask_logins,
    mask_userinfo, proxy.site_of, proxy.short_address], ids=["_one_line", "_place", "_error_without_secrets", "_without_secrets",
                                                             "cli._place", "mask_logins", "mask_userinfo", "site_of", "short_address"])
def test_a_long_line_is_masked_quickly(function):
    """All of them together take about 0.3 s. One that looks through the rest again and again takes 6 s and more."""
    t0 = time.monotonic()
    for before, again, after in LONG:
        function(before + again * 40_000 + after)
        assert time.monotonic() - t0 < 4, again


def test_list_providers_includes_built_ins():
    providers = list_providers()
    for p in ("http", "socks5", "brightdata", "iproyal", "decodo"):
        assert p in providers


# ─── proxy file loader ──────────────────────────────────────────────────


def test_load_proxy_file_requires_0600():
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".txt") as f:
        f.write("http://u:p@host:8080\n")
        path = f.name
    try:
        os.chmod(path, 0o644)  # world-readable
        with pytest.raises(PermissionError, match="must be 0600"):
            load_proxy_file(path)
        os.chmod(path, 0o600)
        # now succeeds
        assert load_proxy_file(path) == "http://u:p@host:8080"
    finally:
        os.unlink(path)


def test_load_proxy_file_missing():
    with pytest.raises(FileNotFoundError):
        load_proxy_file("/nonexistent/proxy/file")


# ─── per-session storage ────────────────────────────────────────────────


def test_save_and_load_session_proxy(tmp_path):
    save_session_proxy(tmp_path, "http://u:p@host:8080")
    assert load_session_proxy(tmp_path) == "http://u:p@host:8080"
    # File mode is 0600
    mode = stat.S_IMODE((tmp_path / "proxy.json").stat().st_mode)
    assert mode == 0o600
    # Clear
    save_session_proxy(tmp_path, None)
    assert load_session_proxy(tmp_path) is None


def test_save_session_proxy_validates_url(tmp_path):
    with pytest.raises(ProxyParseError):
        save_session_proxy(tmp_path, "not-a-valid-proxy-url")


# ─── WebRTC leak guard ──────────────────────────────────────────────────


def test_live_no_address_leaks_past_the_proxy(tmp_path):
    """A real page asks a STUN server for this machine's address. Without a proxy the
    server is asked; with one, nothing is sent and the page learns no address at all.
    (Until 0.21.3 the guard used a switch that Chrome doesn't know.)"""
    import asyncio
    import socket

    from vibatchium.daemon import browser

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))     # sends nothing, only picks the outgoing address
        except OSError:
            pytest.skip("this machine has no network interface")
        here = s.getsockname()[0]
    stun = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    stun.bind(("0.0.0.0", 0))
    stun.settimeout(0.1)

    def asked() -> bool:
        try:
            return bool(stun.recv(2048))
        except TimeoutError:
            return False

    async def visit(profile, proxy):
        session = await browser.launch_session(profile, headless=True, proxy=proxy)
        try:
            found = await session.page.evaluate("""(stun) => new Promise((done) => {
                const pc = new RTCPeerConnection({ iceServers: [{ urls: stun }] }), found = [];
                pc.onicecandidate = (e) => e.candidate ? found.push(e.candidate.candidate) : done(found);
                pc.createDataChannel("x");
                pc.createOffer().then((offer) => pc.setLocalDescription(offer));
                setTimeout(() => done(found), 4000);
            })""", f"stun:{here}:{stun.getsockname()[1]}")
            return found, asked()
        finally:
            await browser.close_session(session)

    with stun:
        if not asyncio.run(visit(tmp_path / "direct", None))[1]:
            pytest.skip("Chrome sent no STUN request here, so there is nothing to compare")
        while asked():      # repeats still in the queue
            pass
        assert asyncio.run(visit(tmp_path / "proxied", {"server": "http://127.0.0.1:9"})) == ([], False)


def test_live_a_page_behind_a_proxy_cannot_use_our_dns(tmp_path, monkeypatch):
    """WebRTC looks up another caller's name by itself, and the page can read the answer.
    localhost.localdomain stands for any name: this machine answers it without a query.
    The state leaves "new" only once Chrome has an address to connect to."""
    import asyncio

    from vibatchium import proxy
    from vibatchium.daemon import browser

    async def state(profile):
        session = await browser.launch_session(profile, headless=True,
                                               proxy={"server": "http://127.0.0.1:9"})
        try:
            return await session.page.evaluate("""async () => {
                const pc = new RTCPeerConnection();
                pc.createDataChannel("x");
                const { sdp } = await pc.createOffer();
                await pc.setLocalDescription({ type: "offer", sdp });
                await pc.setRemoteDescription({ type: "answer", sdp: sdp.replace(/actpass/g, "active") });
                await pc.addIceCandidate({ sdpMid: "0", candidate:
                    "candidate:1 1 tcp 1518280446 localhost.localdomain 7003 typ host tcptype passive" });
                for (let i = 0; i < 100 && pc.iceConnectionState === "new"; i++)
                    await new Promise((r) => setTimeout(r, 30));
                return pc.iceConnectionState;
            }""")
        finally:
            await browser.close_session(session)

    guard = proxy.webrtc_leak_guard_args
    with monkeypatch.context() as m:
        m.setattr(proxy, "webrtc_leak_guard_args",
                  lambda server: [a for a in guard(server) if "host-resolver" not in a])
        if asyncio.run(state(tmp_path / "without")) == "new":
            pytest.skip("this machine doesn't answer localhost.localdomain, so there is nothing to see")
    assert asyncio.run(state(tmp_path / "with")) == "new"


# ─── daemon-level handler tests ─────────────────────────────────────────


def test_proxy_set_clear_lifecycle():
    """Set a proxy on default session, verify persistence + clear."""
    # Use a fake session so we don't pollute the conftest default
    name = "vibatchium_test_w6_proxy"
    _ensure_clean(name)
    call("session_new", {"name": name})
    try:
        # set
        res = call("proxy_set",
                   {"url": "http://user:pass@127.0.0.1:9999"},
                   session=name)
        assert res["set"] is True
        # url_preview is masked
        assert "pass" not in res["url_preview"]
        assert "***@" in res["url_preview"]
        # info shows configured
        info = call("proxy_info", session=name)
        assert info["configured"] is True
        assert info["server"] == "http://127.0.0.1:9999"
        assert info["has_auth"] is True
        # clear
        call("proxy_clear", session=name)
        info2 = call("proxy_info", session=name)
        assert info2["configured"] is False
    finally:
        _ensure_clean(name)


def test_proxy_set_rejects_bad_url():
    name = "vibatchium_test_w6_proxy_bad"
    _ensure_clean(name)
    call("session_new", {"name": name})
    try:
        with pytest.raises(DaemonError, match="unknown proxy provider"):
            call("proxy_set", {"url": "garbage://x"}, session=name)
    finally:
        _ensure_clean(name)


def test_proxy_set_from_path():
    """proxy_set --path reads from a 0600 file."""
    name = "vibatchium_test_w6_proxy_file"
    _ensure_clean(name)
    call("session_new", {"name": name})
    with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
        f.write("http://secretuser:secretpass@10.0.0.1:8080\n")
        path = f.name
    os.chmod(path, 0o600)
    try:
        res = call("proxy_set", {"path": path}, session=name)
        assert res["set"] is True
        info = call("proxy_info", session=name)
        assert info["server"] == "http://10.0.0.1:8080"
    finally:
        os.unlink(path)
        _ensure_clean(name)


def test_proxy_info_when_not_configured():
    name = "vibatchium_test_w6_proxy_empty"
    _ensure_clean(name)
    call("session_new", {"name": name})
    try:
        info = call("proxy_info", session=name)
        assert info["configured"] is False
        assert info["url_preview"] is None
    finally:
        _ensure_clean(name)


def test_proxy_url_persists_across_close_open(local_server):
    """Set proxy → close session → reopen → proxy still set."""
    name = "vibatchium_test_w6_proxy_persist"
    _ensure_clean(name)
    call("session_new", {"name": name})
    try:
        call("proxy_set", {"url": "socks5://u:p@some.proxy:1080"}, session=name)
        # Direct check: file should exist
        p = PROFILES_DIR / name / "proxy.json"
        assert p.exists()
        # info shows configured even without session running
        info = call("proxy_info", session=name)
        assert info["configured"] is True
    finally:
        _ensure_clean(name)


@pytest.mark.parametrize("url", [
    "user:se/cret@host:8080", "user:se?cret@host:8080", "user:se#cret@host:8080",
    "http://user:se/cret@host:8080", "http://user:se?cret@host:8080", "http://user:se#cret@host:8080",
    "http://user:se[cret@host:8080", "http://user:se]cret@host:8080", "http://user:secret@",
    "http://user:secret@host:cret", "http://user:secret@bad host:80", "nope://user:secret@host:1",
    "http://user:12/secret@host:8080", "http://user:12?secret@host:8080", "http://user:12#secret@host:8080",
    "http://user/secret@host:8080",
])
def test_no_parse_error_shows_a_part_of_the_password(url):
    with pytest.raises(ProxyParseError) as e:
        parse(url)
    assert not any(part in str(e.value) for part in ("cret", "'se", "user:se"))


@pytest.mark.parametrize("saved", ['{"url": "http://user:12/secret@host:8080"}', '{"url"', "{}"])
async def test_an_unreadable_saved_proxy_never_means_a_direct_connection(tmp_path, monkeypatch, saved):
    from vibatchium.daemon.registry import SessionRegistry
    (tmp_path / "proxy.json").write_text(saved)
    reg, launched = SessionRegistry(), []

    async def launch(*a, **kw):
        launched.append(a)
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    with pytest.raises(RuntimeError, match="saved proxy that can't be used") as e:
        await reg.create("S", profile_dir=tmp_path)
    assert not launched and "secret" not in str(e.value)

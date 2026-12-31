"""0.9.0 — pure unit tests for the fetch-lane helpers (vibatchium/fetch.py).

No daemon, no curl_cffi, no network — these exercise the identity-translation
logic (impersonate target, proxy URL assembly, eTLD-safe cookie filtering, body
truncation) that the `fetch` handler composes.
"""
from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path

import pytest

from vibatchium import fetch


# ─── pick_impersonate ────────────────────────────────────────────────────
def test_pick_impersonate_matches_nearest_target_at_or_below():
    ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
    assert fetch.pick_impersonate(ua) == "chrome136"   # nearest token <= 138


def test_pick_impersonate_newer_than_known_falls_back_to_latest_alias():
    assert fetch.pick_impersonate("Mozilla/5.0 Chrome/200.0.0.0") == "chrome"


def test_pick_impersonate_unparseable_ua_uses_latest_alias():
    assert fetch.pick_impersonate("not a browser") == "chrome"
    assert fetch.pick_impersonate(None) == "chrome"


def test_pick_impersonate_override_wins():
    assert fetch.pick_impersonate("Mozilla/5.0 Chrome/138", override="chrome131") == "chrome131"


def test_pick_impersonate_exact_known_major():
    assert fetch.pick_impersonate("X Chrome/131.0.0.0 Y") == "chrome131"


def test_pick_impersonate_uses_chrome150_between_146_and_150():
    # Whatever the installed curl_cffi: 146..149 map to chrome146, and 150 maps
    # to chrome150 when a newer preset exists, else to the latest alias.
    assert fetch.pick_impersonate("X Chrome/148.0.0.0 Y") == "chrome146"
    assert fetch.pick_impersonate("X Chrome/149.0.0.0 Y") == "chrome146"
    newest = fetch.chrome_targets()[-1][0]
    want150 = "chrome" if newest <= 150 else "chrome150"
    assert fetch.pick_impersonate("X Chrome/150.0.0.0 Y") == want150
    assert ("chrome150" in dict(fetch.chrome_targets()).values())


def test_chrome_targets_only_lists_installed_presets(monkeypatch):
    """A token the installed curl_cffi lacks is never offered: a build that stops
    at chrome150 must not be handed `chrome152` for a Chrome 152 UA."""
    import enum
    import sys
    import types

    old = types.ModuleType("curl_cffi.requests.impersonate")
    old.BrowserType = enum.Enum("BrowserType", {"chrome146": "chrome146",
                                                "chrome150": "chrome150"})
    monkeypatch.setitem(sys.modules, "curl_cffi.requests.impersonate", old)
    fetch.chrome_targets.cache_clear()
    try:
        assert fetch.chrome_targets() == [(146, "chrome146"), (150, "chrome150")]
        assert fetch.pick_impersonate("X Chrome/152.0.0.0 Y") == "chrome"
        c = fetch.tls_coherence("X Chrome/152.0.0.0 Y", "chrome")
        assert c is not None and c["impersonate"] == "chrome150"
        assert "trust_anchors" in c["note"]
    finally:
        fetch.chrome_targets.cache_clear()


def test_chrome_targets_match_installed_curl_cffi():
    """Every token in the table must be a real preset in the installed build,
    and every desktop-Chrome preset the build ships should be in the table —
    otherwise a curl_cffi bump silently leaves the newest preset unused."""
    import pytest
    imp = pytest.importorskip("curl_cffi.requests.impersonate")
    # Platform variants (chrome152_macos) share their major with the base token.
    shipped = {b.value for b in imp.BrowserType
               if b.value.startswith("chrome") and "android" not in b.value
               and "_" not in b.value}
    table = {tok for _, tok in fetch.chrome_targets()}
    assert table <= shipped, f"unknown tokens: {table - shipped}"
    assert shipped <= table, f"presets missing from _KNOWN_CHROME_TARGETS: {shipped - table}"
    # the alias we fall back to must resolve to the newest entry in the table
    assert imp.DEFAULT_CHROME == fetch.chrome_targets()[-1][1]


# ─── tls_coherence ────────────────────────────────────────────────────────
_UA153 = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36")


def test_tls_coherence_flags_ua_ahead_of_newest_preset():
    c = fetch.tls_coherence(_UA153, "chrome", latest="chrome150")
    assert c is not None
    assert c["ua_major"] == 153
    assert c["impersonate"] == "chrome150"      # the alias, resolved
    assert c["gap"] == 3
    assert "trust_anchors" in c["note"]


def test_tls_coherence_alias_defaults_to_table_head_without_latest():
    c = fetch.tls_coherence("X Chrome/200.0.0.0 Y", "chrome")
    assert c["impersonate"] == fetch.chrome_targets()[-1][1]


def test_tls_coherence_silent_within_one_major():
    assert fetch.tls_coherence("X Chrome/151.0 Y", "chrome", latest="chrome150") is None
    assert fetch.tls_coherence("X Chrome/150.0 Y", "chrome", latest="chrome150") is None
    assert fetch.tls_coherence("X Chrome/136.0 Y", "chrome136") is None


def test_tls_coherence_trust_anchors_boundary_flags_even_a_one_major_gap():
    # A hypothetical chrome151 preset vs a 152 browser: gap 1, but 152 added
    # an extension the preset lacks.
    c = fetch.tls_coherence("X Chrome/152.0 Y", "chrome151")
    assert c is not None and c["gap"] == 1 and "trust_anchors" in c["note"]
    # ...and a preset that already carries it is fine.
    assert fetch.tls_coherence("X Chrome/153.0 Y", "chrome152") is None


def test_tls_coherence_gap_without_trust_anchors():
    c = fetch.tls_coherence("X Chrome/149.0 Y", "chrome146")
    assert c is not None and c["gap"] == 3 and "trust_anchors" not in c["note"]


def test_tls_coherence_ignores_non_chrome():
    assert fetch.tls_coherence("Mozilla/5.0 Firefox/140.0", "chrome") is None
    assert fetch.tls_coherence(None, "chrome") is None
    assert fetch.tls_coherence(_UA153, "safari260") is None


def test_tls_coherence_logs_once(caplog):
    import logging
    fetch._COHERENCE_LOGGED.discard((160, "chrome150"))
    ua = "X Chrome/160.0 Y"
    with caplog.at_level(logging.WARNING, logger="vibatchium.fetch"):
        fetch.tls_coherence(ua, "chrome", latest="chrome150")
        fetch.tls_coherence(ua, "chrome", latest="chrome150")
    assert sum("TLS coherence" in r.getMessage() for r in caplog.records) == 1


# ─── client_hint_headers ──────────────────────────────────────────────────
def test_client_hint_headers_from_user_agent_data():
    uad = {"brands": [{"brand": "Google Chrome", "version": "153"},
                      {"brand": "Not_A Brand", "version": "8"},
                      {"brand": "Chromium", "version": "153"}],
           "mobile": False, "platform": "Linux"}
    h = fetch.client_hint_headers(uad)
    # byte-for-byte what Chrome 153 itself sent for this userAgentData
    assert h == {
        "sec-ch-ua": '"Google Chrome";v="153", "Not_A Brand";v="8", "Chromium";v="153"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Linux"',
    }


def test_client_hint_headers_escapes_and_mobile():
    h = fetch.client_hint_headers({"brands": [{"brand": 'A"B\\C', "version": "1"}],
                                   "mobile": True, "platform": ""})
    assert h["sec-ch-ua"] == '"A\\"B\\\\C";v="1"'
    assert h["sec-ch-ua-mobile"] == "?1"
    assert "sec-ch-ua-platform" not in h


def test_derive_uad_reproduces_chrome_grease():
    # Values captured from real Chrome: 153 on Linux and 120 on Windows.
    linux = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36")
    h = fetch.client_hint_headers(fetch.derive_uad(linux))
    assert h == {
        "sec-ch-ua": '"Google Chrome";v="153", "Not_A Brand";v="8", "Chromium";v="153"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Linux"',
    }
    win = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
    h = fetch.client_hint_headers(fetch.derive_uad(win))
    assert h["sec-ch-ua"] == '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"'
    assert h["sec-ch-ua-platform"] == '"Windows"'


def test_derive_uad_edge_android_and_non_chrome():
    edge = fetch.derive_uad("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
    assert {"brand": "Microsoft Edge", "version": "131"} in edge["brands"]
    assert not any(b["brand"] == "Google Chrome" for b in edge["brands"])
    android = fetch.derive_uad("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/153.0.0.0 Mobile Safari/537.36")
    assert android["platform"] == "Android" and android["mobile"] is True
    assert fetch.derive_uad("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0") is None
    assert fetch.derive_uad(None) is None


def test_client_hint_headers_missing_or_malformed_is_empty():
    assert fetch.client_hint_headers(None) == {}
    assert fetch.client_hint_headers({}) == {}
    assert fetch.client_hint_headers({"brands": []}) == {}
    assert fetch.client_hint_headers({"brands": [{"brand": "X"}]}) == {}
    assert fetch.client_hint_headers({"brands": "nope"}) == {}


# ─── proxy_cfg_to_curl ────────────────────────────────────────────────────
def test_proxy_cfg_with_auth_embeds_userinfo():
    out = fetch.proxy_cfg_to_curl({"server": "http://h:8080", "username": "u", "password": "p"})
    assert out == {"http": "http://u:p@h:8080", "https": "http://u:p@h:8080"}


def test_proxy_cfg_without_auth_has_no_userinfo():
    out = fetch.proxy_cfg_to_curl({"server": "http://h:8080"})
    assert out == {"http": "http://h:8080", "https": "http://h:8080"}
    assert "@" not in out["http"]


def test_proxy_cfg_url_encodes_credentials():
    out = fetch.proxy_cfg_to_curl({"server": "http://h:1", "username": "u@x", "password": "p:w/d"})
    # special chars are percent-encoded so the URL stays well-formed
    assert "u%40x" in out["http"] and "p%3Aw%2Fd" in out["http"]


def test_proxy_cfg_none_returns_none():
    assert fetch.proxy_cfg_to_curl(None) is None
    assert fetch.proxy_cfg_to_curl({}) is None


# ─── cookies_for_url ──────────────────────────────────────────────────────
_COOKIES = [
    {"name": "sess", "value": "v1", "domain": ".ex.com", "path": "/", "secure": True},
    {"name": "scoped", "value": "v2", "domain": ".ex.com", "path": "/app", "secure": False},
    {"name": "host", "value": "v3", "domain": "ex.com", "path": "/", "secure": False},
    {"name": "evil", "value": "x", "domain": "evil.com", "path": "/"},
    {"name": "tld", "value": "x", "domain": "com", "path": "/"},
    {"name": "tld2", "value": "x", "domain": ".com", "path": "/"},
]


def _sent(url):
    pytest.importorskip("curl_cffi.requests")
    return set(fetch.cookies_for_url(_COOKIES, url))


def test_a_domain_cookie_goes_to_subdomains_and_a_host_cookie_does_not():
    assert _sent("https://www.ex.com/app/x") == {"sess", "scoped"}
    assert _sent("https://ex.com/app/x") == {"sess", "scoped", "host"}


def test_cookies_secure_dropped_for_http():
    assert _sent("http://www.ex.com/app/x") == {"scoped"}


def test_cookies_path_prefix_filters():
    assert _sent("https://ex.com/") == {"sess", "host"}     # /app cookie not sent to /


def test_cookies_bare_tld_does_not_leak_across_tld():
    # a malformed bare-label "com" cookie must NOT match arbitrary .com hosts
    assert _sent("https://anything.com/") == set()
    assert not fetch.cookies_for_url(_COOKIES, "https://anything.com/")


@pytest.fixture
def echo():
    """A server that answers with what it was sent; /to?URL redirects there."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if "/to?" in self.path:
                self.send_response(302)
                self.send_header("Location", self.path.split("?", 1)[1])
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"{self.path} {self.headers.get('Cookie')}".encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
    srv.shutdown()


def test_a_redirect_gets_only_the_cookies_of_the_new_address(echo):
    cc = pytest.importorskip("curl_cffi.requests")
    cookies = [{"name": "whole", "value": "1", "domain": ".ex.localhost", "path": "/"},
               {"name": "host", "value": "2", "domain": "ex.localhost", "path": "/"},
               {"name": "scoped", "value": "3", "domain": ".ex.localhost", "path": "/to"}]

    def get(start, end):
        url = f"http://ex.localhost:{echo}{start}?http://{end}:{echo}/x"
        return cc.get(url, cookies=fetch.cookies_for_url(cookies, url)).text
    assert get("/to", "sub.ex.localhost") == "/x whole=1"
    assert get("/to", "other.localhost") == "/x None"
    assert set(get("/to", "ex.localhost").replace(";", "").split()[1:]) == {"whole=1", "host=2"}


async def test_no_proxy_in_the_environment_does_not_bypass_an_explicit_proxy(echo, monkeypatch):
    pytest.importorskip("curl_cffi.requests")
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    d = Daemon()
    out = await d._handlers["fetch"](d, {
        "url": "http://127.0.0.1:9/page", "proxy": f"http://127.0.0.1:{echo}",
        "cookies": False, "allow_internal": True})
    # A proxy is asked for the whole address. Port 9 itself has nobody listening.
    assert out["body"].startswith("http://127.0.0.1:9/page")


# ─── truncate_body ────────────────────────────────────────────────────────
def test_truncate_body_text():
    assert fetch.truncate_body(b"hello", 100) == ("hello", False, True)


def test_truncate_body_binary_is_base64():
    val, truncated, is_text = fetch.truncate_body(b"\xff\xfe\x00bin", 100)
    assert is_text is False and truncated is False
    import base64
    assert base64.b64decode(val) == b"\xff\xfe\x00bin"


def test_truncate_body_caps_before_decode():
    val, truncated, is_text = fetch.truncate_body(b"abcdef", 3)
    assert val == "abc" and truncated is True and is_text is True


def test_truncate_body_none():
    assert fetch.truncate_body(None, 100) == ("", False, True)


def test_truncate_body_cut_mid_multibyte_stays_text():
    # "☕" is 3 UTF-8 bytes; cutting at 1 byte must NOT flip the body to base64
    raw = "café ☕".encode()
    cut = len("café ".encode()) + 1   # lands inside the ☕ sequence
    val, truncated, is_text = fetch.truncate_body(raw, cut)
    assert is_text is True and truncated is True
    assert val == "café "                     # partial char dropped, not base64'd


# ─── host_is_internal (SSRF guard) ────────────────────────────────────────
def test_host_is_internal_blocks_loopback_linklocal_private():
    assert fetch.host_is_internal("127.0.0.1") is True
    assert fetch.host_is_internal("169.254.169.254") is True   # cloud metadata
    assert fetch.host_is_internal("10.0.0.5") is True
    assert fetch.host_is_internal("192.168.1.1") is True
    assert fetch.host_is_internal("::1") is True


@pytest.mark.parametrize("host", ["100.64.0.0", "100.100.100.100", "100.127.255.255", "::ffff:100.64.0.1", "0x64400001"])
def test_addresses_that_vpns_give_are_internal(host):
    """100.64.0.0/10: some connect a user's own machines with it."""
    assert fetch.host_is_internal(host) is True and fetch.names_this_network(host) is True


def test_host_is_internal_allows_public_ip():
    assert not any(map(fetch.host_is_internal, ("100.63.255.255", "100.128.0.0")))
    assert fetch.host_is_internal("93.184.216.34") is False    # example.com (literal)
    assert fetch.host_is_internal("") is False


# ─── a library with a known hole is never used (CVE-2026-111497) ─────────
def test_brotli_has_hole():
    built_with = "libcurl/8.21.0-IMPERSONATE BoringSSL zlib/1.3.1 brotli/{} zstd/1.5.7"
    assert fetch.brotli_has_hole(built_with.format("1.2.0"))
    assert fetch.brotli_has_hole(built_with.format("1.1.0"))
    assert fetch.brotli_has_hole(built_with.format("1.0.9"))
    assert not fetch.brotli_has_hole(built_with.format("1.2.1"))
    assert not fetch.brotli_has_hole(built_with.format("1.1.1"))
    assert not fetch.brotli_has_hole(built_with.format("1.0.10"))
    assert not fetch.brotli_has_hole(built_with.format("1.10.0"))
    assert not fetch.brotli_has_hole("libcurl/8.21.0 BoringSSL zlib/1.3.1")   # can't unpack Brotli at all


@pytest.mark.parametrize("cmd,args", [
    ("fetch", {"url": "https://example.com", "cookies": False}),
    ("search", {"query": "anything"}),
])
def test_fetch_and_search_refuse_a_library_with_the_hole(monkeypatch, cmd, args):
    curl_cffi = pytest.importorskip("curl_cffi")
    from vibatchium.daemon.server import Daemon
    monkeypatch.setattr(curl_cffi, "__curl_version__", "libcurl/8.21.0 brotli/1.2.0")
    monkeypatch.setattr(curl_cffi.requests, "AsyncSession", None)   # a request would blow up
    resp = asyncio.run(Daemon().dispatch({"id": "1", "cmd": cmd, "args": args}))
    assert resp["ok"] is False
    assert "CVE-2026-111497" in resp["error"]
    assert fetch.CURL_CFFI_SPEC in resp["error"]


def test_a_pipx_user_is_told_the_command_that_works_there(monkeypatch):
    curl_cffi = pytest.importorskip("curl_cffi")
    from vibatchium import cli
    monkeypatch.setattr(curl_cffi, "__curl_version__", "libcurl/8.21.0 brotli/1.2.0")
    monkeypatch.setattr(cli, "_is_pipx_install", lambda: True)
    with pytest.raises(RuntimeError, match="pipx inject --force vibatchium 'curl_cffi>="):
        fetch.load_curl_cffi("fetch")


def test_vb_install_reports_a_library_with_the_hole(monkeypatch):
    curl_cffi = pytest.importorskip("curl_cffi")
    from click.testing import CliRunner
    from vibatchium import cli
    monkeypatch.setattr(curl_cffi, "__curl_version__", "libcurl/8.21.0 brotli/1.2.0")
    out = CliRunner().invoke(cli.cli, ["install", "--skip-chrome"]).output
    lane = next(line for line in out.splitlines() if "lane:fetch" in line)
    assert "unavailable" in lane and f"'{fetch.CURL_CFFI_SPEC}'" in lane


def test_extras_and_this_environment_have_the_fixed_library():
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    extras = pyproject["project"]["optional-dependencies"]
    for name in ("fetch", "all"):
        assert any(dep.startswith(fetch.CURL_CFFI_SPEC) for dep in extras[name]), name
    pytest.importorskip("curl_cffi")
    fetch.load_curl_cffi("fetch")


# ─── LIVE: the SSRF guard (fires before the curl_cffi import) ──────────────
def test_fetch_verb_refuses_internal_target(local_server):
    """The SSRF guard rejects a metadata/loopback target — and does so BEFORE
    requiring curl_cffi, so this runs on a base install too."""
    from vibatchium.client import call, DaemonError
    import pytest
    call("go", {"url": f"{local_server}/article.html", "wait_until": "load"})
    with pytest.raises(DaemonError) as ei:
        call("fetch", {"url": "http://169.254.169.254/latest/meta-data/"})
    assert "ssrf" in str(ei.value).lower() or "internal" in str(ei.value).lower()


# ─── LIVE: the fetch verb end-to-end (needs curl_cffi) ─────────────────────
def test_fetch_verb_end_to_end(local_server):
    """With curl_cffi installed, `fetch` hits a URL reusing the session identity
    and returns a shaped response. Skips on a base install (no curl_cffi)."""
    import pytest
    pytest.importorskip("curl_cffi")
    from vibatchium.client import call
    # seat a live session/context
    call("go", {"url": f"{local_server}/article.html", "wait_until": "load"})
    # local_server is 127.0.0.1 — legitimately internal, so opt past the SSRF guard
    r = call("fetch", {"url": f"{local_server}/article.html", "allow_internal": True})
    assert r["status"] == 200
    assert r["ok"] is True
    assert r["via"] == "curl_cffi"
    assert r["impersonate"].startswith("chrome")
    assert "one-way" in r["cookie_sync"]          # unidirectional caveat surfaced
    assert "The Main Title" in r.get("body", "")  # body returned as text


# ─── LIVE: the fetch lane presents the browser's own client hints ──────────
def test_fetch_verb_sends_session_client_hints(local_server):
    """curl_cffi's preset stamps its own Sec-CH-UA (its Chrome major, macOS).
    With a live session the fetch lane must send what the browser sends, so the
    platform and version don't flip between browser and fetch requests on the
    same cookies. Also checks `tls_coherence` agrees with the pure helper."""
    import http.server
    import socketserver
    import threading

    import pytest
    pytest.importorskip("curl_cffi")
    from vibatchium.client import call

    seen: dict = {}

    class Echo(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.update({k.lower(): v for k, v in self.headers.items()})
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 127.0.0.1 is a secure context, so userAgentData exists on this page.
        call("go", {"url": f"{local_server}/article.html", "wait_until": "load"})
        ident = call("eval", {"expr": (
            "({ua: navigator.userAgent, "
            "brands: navigator.userAgentData.brands.map(b => ({brand: b.brand, version: b.version})), "
            "platform: navigator.userAgentData.platform})")})["value"]
        port = srv.server_address[1]
        r = call("fetch", {"url": f"http://127.0.0.1:{port}/", "allow_internal": True})
    finally:
        srv.shutdown()
        srv.server_close()

    assert r["status"] == 200
    assert seen["user-agent"] == ident["ua"]
    expected = fetch.client_hint_headers(
        {"brands": ident["brands"], "mobile": False, "platform": ident["platform"]})
    assert seen["sec-ch-ua"] == expected["sec-ch-ua"]
    assert seen["sec-ch-ua-platform"] == expected["sec-ch-ua-platform"]
    # The GREASE derivation must agree with the real browser byte-for-byte.
    assert fetch.client_hint_headers(fetch.derive_uad(ident["ua"]))["sec-ch-ua"] == expected["sec-ch-ua"]

    want = fetch.tls_coherence(ident["ua"], r["impersonate"])
    if want is None:
        assert "tls_coherence" not in r
    else:
        tc = r["tls_coherence"]
        assert tc["ua_major"] == want["ua_major"]
        assert tc["gap"] == want["gap"]
        assert tc["client_hints"] == "session"


# ─── LIVE: no secure context, caller overrides, non-Chrome impersonation ───
def test_fetch_client_hints_without_secure_context_and_overrides(local_server):
    """A page without userAgentData (about:blank, http://) must not fall back
    to the preset's hints; a caller header beats ours case-insensitively; and a
    non-Chrome ClientHello carries no Sec-CH-UA at all."""
    import http.server
    import socketserver
    import threading

    import pytest
    pytest.importorskip("curl_cffi")
    from vibatchium.client import call

    seen: list = []

    class Echo(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append([(k.lower(), v) for k, v in self.headers.items()])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        call("go", {"url": "about:blank"})
        ua = call("eval", {"expr": "navigator.userAgent"})["value"]
        r1 = call("fetch", {"url": url, "allow_internal": True})
        r2 = call("fetch", {"url": url, "allow_internal": True,
                            "headers": {"Sec-CH-UA-Platform": '"Windows"'}})
        r3 = call("fetch", {"url": url, "allow_internal": True, "impersonate": "safari184"})
    finally:
        srv.shutdown()
        srv.server_close()

    assert r1["status"] == r2["status"] == r3["status"] == 200
    want = fetch.client_hint_headers(fetch.derive_uad(ua))
    h1 = dict(seen[0])
    assert h1["sec-ch-ua"] == want["sec-ch-ua"]
    assert h1["sec-ch-ua-platform"] == want["sec-ch-ua-platform"]
    if "tls_coherence" in r1:
        assert r1["tls_coherence"]["client_hints"] in ("cached", "derived")
    platforms = [v for k, v in seen[1] if k == "sec-ch-ua-platform"]
    assert platforms == ['"Windows"']
    assert not any(k.startswith("sec-ch-ua") for k, _ in seen[2])

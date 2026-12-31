"""The request behind `fetch` and `search` (0.27.0): it ends at a limit, and each redirect is
checked like the first address. 127.0.0.1 counts as public here, 127.0.0.2 as private."""
from __future__ import annotations

import http.server
import socket
import threading
import time
import zlib

import pytest

from vibatchium import fetch, proxy, search, transport

pytest.importorskip("curl_cffi.requests")


class Server:
    """`/to/CODE?URL` redirects there, `/split/HOW/CODE?URL` too, with a body in two pieces. `/endless`
    never stops, `/bomb` is small only on the line, `/drip` is slow, `/words` is a page to read.
    All others answer "ok"."""

    def __init__(self, address: str) -> None:
        self.asked: list[tuple] = []
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def head(self, code=200, **more):
                self.send_response(code)
                for k, v in more.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()

            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path, _, query = self.path.partition("?")
                me.asked.append((self.command, self.path, self.headers, body))
                try:
                    if path == "/hop":
                        self.head(302, Location="/end")
                    elif path.startswith("/to/"):
                        self.send_response(int(path[4:]))
                        self.send_header("Location", query)
                        self.send_header("Set-Cookie", "changed=new; Path=/")
                        self.end_headers()
                    elif path.startswith("/split/"):
                        _, _, how, code = path.split("/")
                        half = b"<p>" + b"The page that says it has moved. " * (2200 if how == "large" else 20)
                        kind, one, two = {"chunked": (b"Transfer-Encoding: chunked", b"%x\r\n%s\r\n" % (len(half), half), b"0\r\n\r\n"),
                                          "until close": (b"X-A: b", half, half)}.get(
                                              how, (b"Content-Length: %d" % (2 * len(half)), half, half))
                        self.wfile.write(b"HTTP/1.1 %s Moved\r\nContent-Type: text/html\r\nLocation: %s\r\n%s\r\n\r\n%s" % (
                            code.encode(), query.encode(), kind, one))
                        time.sleep(0.05 if how != "endless" else 30)
                        self.wfile.write(two)
                        self.close_connection = True
                    elif path == "/words":
                        self.head(Content_Type="text/html")
                        self.wfile.write(b"<title>New</title><p>" + b"The words of the new page. " * 80)
                    elif path == "/endless":
                        self.head()
                        while True:
                            self.wfile.write(b"x" * 65536)
                    elif path == "/drip":
                        self.head()
                        for _ in range(100):
                            self.wfile.write(b"x")
                            time.sleep(0.1)
                    elif path == "/bomb":
                        pack = zlib.compressobj(9, zlib.DEFLATED, 31)
                        self.head(Content_Encoding="gzip")
                        self.wfile.write(b"".join(pack.compress(bytes(1 << 20)) for _ in range(60)) + pack.flush())
                    else:
                        self.head()
                        self.wfile.write(b"ok")
                except OSError:
                    pass
            do_POST = do_PUT = do_DELETE = do_HEAD = do_GET

        self.server = http.server.ThreadingHTTPServer((address, 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self.url = f"http://{address}:{self.port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def servers(monkeypatch):
    out = Server("127.0.0.1"), Server("127.0.0.2")
    monkeypatch.setattr(fetch, "_ip_is_internal", lambda ip: str(ip) != "127.0.0.1")
    yield out
    for s in out:
        s.server.shutdown()


@pytest.fixture
def daemon(monkeypatch):
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    d = Daemon()

    async def do(cmd="fetch", **args):
        return await d.dispatch({"id": "1", "cmd": cmd, "args": args})
    d.do = do
    return d


@pytest.fixture
def get(daemon):
    async def do(url, **args):
        return await daemon.do(url=url, cookies=False, **args)
    return do


# ─── the limit ────────────────────────────────────────────────────────────
async def test_an_endless_answer_ends_at_the_limit(servers, get):
    out = await get(servers[0].url + "/endless", max_body=100_000, timeout_ms=5000)
    assert out["ok"] and out["result"]["body"] == "x" * 100_000 and out["result"]["truncated"], out


async def test_what_is_small_on_the_line_is_counted_unpacked(servers, daemon, monkeypatch):
    from vibatchium import transport
    held = []
    read = transport._read

    async def watched(resp, limit):
        got = await read(resp, limit)
        held.append(len(got[0]))
        return got
    monkeypatch.setattr(transport, "_read", watched)
    out = await daemon._handlers["fetch"](daemon, {"url": servers[0].url + "/bomb", "cookies": False, "max_body": 0})
    assert out["truncated"] and held == [50_000_000] == [len(out["body"])]


async def test_no_more_than_the_ceiling_whatever_is_asked_for(servers, get, monkeypatch):
    monkeypatch.setattr("vibatchium.transport.CEILING", 1000)
    for asked in (0, 10**9, -5):
        out = await get(servers[0].url + "/endless", max_body=asked, timeout_ms=5000)
        assert len(out["result"]["body"]) == 1000 and out["result"]["truncated"]


async def test_an_answer_that_just_fits_is_whole(servers, get):
    out = (await get(servers[0].url + "/", max_body=2))["result"]
    assert out["body"] == "ok" and "truncated" not in out


async def test_the_time_limit_is_for_the_whole_answer(servers, get):
    t0 = time.monotonic()
    out = await get(servers[0].url + "/drip", timeout_ms=1000)
    assert not out["ok"] and "within 1 s" in out["error"] and time.monotonic() - t0 < 4, out


async def test_zero_is_no_time_limit(servers, get):
    out = await get(servers[0].url + "/", timeout_ms=0)
    assert out["ok"] and out["result"]["body"] == "ok", out


# ─── redirects are checked ────────────────────────────────────────────────
@pytest.mark.parametrize("steps", [1, 2])
async def test_a_redirect_to_a_private_address_is_refused(servers, get, steps):
    public, private = servers
    out = await get(f"{public.url}/to/302?" * steps + private.url + "/")
    assert not out["ok"] and "a redirect to an internal" in out["error"] and "SSRF guard" in out["error"], out
    assert not private.asked and len(public.asked) == steps
    assert (await get(f"{public.url}/to/302?{private.url}/", allow_internal=True))["ok"]


async def test_a_redirect_to_a_name_that_leads_inside_is_refused(servers, get, monkeypatch):
    public, private = servers
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: real("127.0.0.2" if h == "in.test" else h, *a, **k))
    out = await get(f"{public.url}/to/302?http://in.test:{private.port}/")
    assert not out["ok"] and "SSRF guard" in out["error"] and not private.asked, out


async def test_a_redirect_behind_a_proxy_is_refused(servers, get, monkeypatch):
    """The proxy looks up names, so only an address that says it itself counts."""
    public, _ = servers
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("a lookup on this machine"))
    public.server.RequestHandlerClass.do_GET = _redirecting(public, "http://127.0.0.2/")
    out = await get("http://a.test/", proxy=public.url)
    assert not out["ok"] and "a redirect to an internal" in out["error"], out
    assert [a[1] for a in public.asked] == ["http://a.test/"]


def _redirecting(server, to):
    def answer(self):
        server.asked.append((self.command, self.path))
        self.head(302, Location=to)
    return answer


async def test_a_search_checks_redirects_too(servers, daemon, monkeypatch):
    public, private = servers
    monkeypatch.setitem(search._ENGINE_ENDPOINTS, "ddg", f"{public.url}/to/302?{private.url}/{{q}}")
    out = await daemon.do("search", query="x", engine="ddg")
    assert "SSRF guard" in str(out) and "allow_internal" not in str(out) and not private.asked, out


async def test_a_redirect_to_another_kind_of_address(servers, get):
    out = await get(servers[0].url + "/to/302?file:///etc/hostname")
    assert not out["ok"] and "doesn't follow" in out["error"], out


async def test_redirects_without_an_end(servers, get):
    public = servers[0]
    public.server.RequestHandlerClass.do_GET = _redirecting(public, "/again")
    out = await get(public.url + "/")
    assert not out["ok"] and "30 redirects" in out["error"] and len(public.asked) == 31, out


async def test_redirects_can_be_switched_off(servers, get):
    out = (await get(servers[0].url + "/to/302?/x", allow_redirects=False))["result"]
    assert out["status"] == 302 and out["headers"]["location"] == "/x" and len(servers[0].asked) == 1


# ─── what was looked up is what is used ───────────────────────────────────
@pytest.mark.parametrize("host", ["a.test", "A.Test", "a.test.", "%61.test", "ａ.test", "faß.test", "ος.test",
                                  "x\u200dy.test"])
async def test_curl_uses_the_address_that_was_checked(servers, get, monkeypatch, host):
    """These names don't exist: only the lookup of the check knows them."""
    asked = []

    def lookup(name, *a, **k):
        asked.append(name)
        return [(2, 1, 6, "", ("127.0.0.1", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    out = await get(f"http://{host}:{servers[0].port}/to/302?http://b.test:{servers[0].port}/")
    assert out["ok"] and out["result"]["body"] == "ok" and "b.test" in asked, out
    assert len(asked) == len(set(asked))


@pytest.mark.parametrize("url", ["http://[2606:4700:4700::1111]/", "https://[2606:4700:4700::1111]:8443/x"])
async def test_an_ipv6_address_is_not_pinned(url):
    """curl can't read a pin whose name is one, and there is no name to look up."""
    guard = transport.Guard("fetch", proxied=False)
    assert await guard.check(url) == []
    with pytest.raises(ValueError, match="internal"):
        await guard.check("http://[0:0:0:0:0:0:0:1]/")


async def test_a_name_without_an_address_is_not_asked_for_again(servers, get, monkeypatch):
    def lookup(*a, **k):
        raise socket.gaierror
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    out = await get(f"http://localhost:{servers[0].port}/")     # curl itself would find this one
    assert not out["ok"] and "Could not resolve host" in out["error"] and not servers[0].asked, out


async def test_without_a_session_nothing_is_looked_up(daemon, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    out = await daemon.do(url="https://a.test/")
    assert not out["ok"] and "needs a session" in out["error"], out


# ─── a redirect that arrives in pieces ────────────────────────────────────
# curl says where it leads only when all of its body is there. Until then it looks like a page.
SPLIT = ("length", "chunked", "until%20close", "large")


@pytest.mark.parametrize("how", SPLIT)
@pytest.mark.parametrize("method, code, then", [("GET", 302, "GET"), ("POST", 302, "GET"), ("POST", 307, "POST")])
async def test_a_redirect_in_two_pieces_is_followed(servers, get, how, method, code, then):
    out = await get(f"{servers[0].url}/split/{how}/{code}?/end", method=method, **({"data": "x=1"} if method == "POST" else {}))
    assert out["ok"] and (out["result"]["status"], out["result"]["body"]) == (200, "ok"), out
    assert [(a[0], a[1]) for a in servers[0].asked][1:] == [(then, "/end")]
    assert servers[0].asked[1][3] == (b"x=1" if then == "POST" else b"")


@pytest.mark.parametrize("how", SPLIT)
async def test_a_redirect_in_two_pieces_to_a_private_address_is_refused(servers, get, how):
    out = await get(f"{servers[0].url}/split/{how}/302?{servers[1].url}/secret")
    assert not out["ok"] and "a redirect to an internal" in out["error"] and not servers[1].asked, out


async def test_a_redirect_whose_body_never_ends_is_followed(servers, get):
    out = await get(servers[0].url + "/split/endless/302?/end", timeout_ms=5000)
    assert out["ok"] and out["result"]["body"] == "ok", out


async def test_a_redirect_whose_body_is_broken_is_followed(servers, get):
    servers[0].server.RequestHandlerClass.do_GET = lambda self: (
        self.head(302, Location="/end", Content_Encoding="gzip"), self.wfile.write(b"not packed")
    ) if self.path == "/" else (self.head(), self.wfile.write(b"ok"))
    assert (await get(servers[0].url + "/"))["result"]["body"] == "ok"
    assert "content unencoding" in (await get(servers[0].url + "/", allow_redirects=False))["error"]


async def test_a_redirect_to_two_places_is_an_error(servers, get):
    servers[0].server.RequestHandlerClass.do_GET = lambda self: (
        servers[0].asked.append(self.path), self.send_response(302), self.send_header("Location", "/a"),
        self.send_header("Location", "/b"), self.end_headers())
    assert "Multiple Location" in (await get(servers[0].url + "/"))["error"] and servers[0].asked == ["/"]


async def test_a_redirect_that_is_not_followed_keeps_its_body(servers, get):
    out = await get(servers[0].url + "/split/length/302?/end", allow_redirects=False)
    assert out["result"]["status"] == 302 and len(out["result"]["body"]) == 2 * 663, out


async def test_read_goes_on_to_the_new_page(servers, daemon):
    out = await daemon.do("read", url=servers[0].url + "/split/length/302?/words")
    assert out["ok"] and out["result"]["title"] == "New" and "has moved" not in out["result"]["markdown"], out


async def test_search_goes_on_to_the_results(servers, daemon, monkeypatch):
    monkeypatch.setitem(search._ENGINE_ENDPOINTS, "bing", servers[0].url + "/split/length/302?/end&{q}")
    out = await daemon.do("search", query="x", engine="bing")
    assert out["result"]["attempts"][0]["status"] == 200 and servers[0].asked[1][1] == "/end&x", out


# ─── where a redirect leads ───────────────────────────────────────────────
@pytest.mark.parametrize("base, to, there", [
    ("/a/b?q#f", "/z", "/z"), ("/a/b?q", "z", "/a/z"), ("", "z", "/z"), ("?a/b", "z", "/z"), ("/a/b?q", "?r", "/a/b?r"),
    ("/a/b?q#f", "#g", "/a/b?q#g"), ("/a", "", None), ("/a", "  ", None), ("/a", " /z ", "/z"),
    ("/a", "/a b?c d", "/a%20b?c+d"), ("/a", "/é?é", "/%C3%A9?%C3%A9"), ("/a", "/%41%zz", "/%41%zz"),
    ("/a", "//h.test/x y", "http://h.test/x%20y"), ("/a", "///h.test/", "http://h.test/"),
    ("/a", "http:/h.test/", "http://h.test/"), ("/a", "HTTPS:///h.test/", "HTTPS://h.test/"),
    ("/a", "http://bü.test/ü", "http://bü.test/%C3%BC"), ("/a", "http://h .test/", "http://h .test/"),
    ("/a", "http://", "http://"), ("/a", "http:z", "http:z"), ("/a", "z:80/x", "z:80/x")])
def test_where_a_redirect_leads(base, to, there):
    from curl_cffi.requests import Headers
    got = transport._target("http://a.test" + base, Headers([(b"x-a", b"b"), (b"LOCATION", to.encode())]))
    assert got == ("" if there is None else "http://a.test" + there if there[0] == "/" else there)


async def test_a_first_address_that_only_curl_understands(servers, get):
    out = await get(servers[0].url.replace("//", "///") + "/hop", allow_internal=True)
    assert out["ok"] and [a[1] for a in servers[0].asked] == ["/hop", "/end"], out


@pytest.mark.parametrize("to", ["http://", "http:", "http:x", "https://?a", "//", "////h.test/"])
@pytest.mark.parametrize("inside_too", [False, True])
async def test_a_target_without_a_host_is_an_error_at_once(servers, get, to, inside_too):
    out = await get(servers[0].url + "/to/307?" + to, method="POST", data="pay", allow_internal=inside_too)
    assert not out["ok"] and len(servers[0].asked) == 1, out


@pytest.mark.parametrize("host", ["-a.test", "%2da.test"])
async def test_a_host_that_begins_with_a_hyphen_is_refused(get, monkeypatch, host):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))])
    assert "begin with a -" in (await get(f"http://{host}/"))["error"]


# ─── what a redirect gets ─────────────────────────────────────────────────
@pytest.fixture
def send(servers, monkeypatch):
    """A request to one.test that goes on to one.test or two.test. Gives what those were sent."""
    from curl_cffi import requests

    from vibatchium import transport
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))])
    port = servers[0].port

    async def do(method="GET", code=302, to="two.test", login="", back=False, **kw):
        end = f"http://{to}:{port}/end"
        if back:
            end = f"http://{to}:{port}/to/302?http://one.test:{port}/end"
        url = f"http://{login}one.test:{port}/to/{code}?{end}"
        guard = transport.Guard("fetch", proxied=False)
        await transport.request(requests, method, url, guard=guard, pins=await guard.check(url), timeout_s=5,
                                impersonate="chrome", **kw)
        return servers[0].asked
    return do


def _cookie(name, domain, **more):
    return {"name": name, "value": "1", "domain": domain, "path": "/", **more}


async def test_a_redirect_gets_cookies_that_fit_both_addresses(send):
    jar = [_cookie("one", "one.test"), _cookie("two", "two.test"), _cookie("whole", ".one.test"),
           _cookie("changed", "one.test"), _cookie("far", "one.test", path="/other")]
    first, second = await send(cookies=jar)
    names = [sorted(p.split("=")[0].strip() for p in (h["Cookie"] or "").split(";")) for _, _, h, _ in (first, second)]
    assert names == [["changed", "one", "whole"], [""]]


async def test_a_cookie_that_a_redirect_changes_stays_changed(send):
    _, second = await send(to="one.test", cookies=[_cookie("changed", "one.test"), _cookie("one", "one.test")])
    assert sorted(second[2]["Cookie"].split("; ")) == ["changed=new", "one=1"]


async def test_logins_stay_with_the_first_address(send):
    secrets = {"Authorization": "a", "Cookie": "c=1", "X-Mine": "x"}
    _, away, home = await send(back=True, headers=secrets)
    assert (away[2]["Authorization"], away[2]["X-Mine"], home[2]["Authorization"]) == (None, "x", "a")
    assert "c=1" not in (away[2]["Cookie"] or "")


async def test_a_host_header_stays_with_the_first_address(send, servers):
    _, away, home = await send(back=True, headers={"host": "shop.example"})
    port = servers[0].port
    assert (away[2]["Host"], home[2]["Host"]) == (f"two.test:{port}", "shop.example")


async def test_a_login_in_the_address_goes_along_at_home_only(send, servers):
    _, second = await send(to="one.test", login="al%40x:p%2Fw@")
    assert second[2]["Authorization"] == "Basic YWxAeDpwL3c="
    servers[0].asked.clear()
    assert (await send(login="al:pw@"))[1][2]["Authorization"] is None


async def test_a_login_in_the_target_counts(send, servers):
    def sent():
        return [a[2]["Authorization"] for a in servers[0].asked]
    await send(to="b:2@one.test", login="a:1@")
    assert sent() == ["Basic YTox", "Basic Yjoy"]
    servers[0].asked.clear()
    await send(to="b:2@two.test")
    assert sent() == [None, "Basic Yjoy"]


@pytest.mark.parametrize("method, code, then", [
    ("POST", 301, "GET"), ("POST", 302, "GET"), ("POST", 303, "GET"), ("POST", 307, "POST"), ("POST", 308, "POST"),
    ("PUT", 303, "GET"), ("PUT", 307, "PUT"), ("HEAD", 303, "HEAD")])
async def test_the_method_after_a_redirect(send, method, code, then):
    _, second = await send(method, code, data="x=1", headers={"X-A": "b"})
    assert (second[0], second[3]) == (then, b"x=1" if then == method != "HEAD" else second[3] if then == "HEAD" else b"")


async def test_params_are_for_the_first_address(servers, get):
    assert (await get(servers[0].url + "/hop", params={"a": "b"}))["ok"]
    assert [a[1] for a in servers[0].asked] == ["/hop?a=b", "/end"]


async def test_a_saved_proxy_is_used_after_a_redirect_too(servers, monkeypatch):
    from curl_cffi import requests

    from vibatchium import transport
    public = servers[0]
    seen = public.asked
    guard = transport.Guard("fetch", proxied=True)
    url = "http://one.test/to/302?http://two.test/end"
    # The server is a proxy here: it is asked for whole addresses.
    public.server.RequestHandlerClass.do_GET = lambda self: (
        seen.append(self.path), self.head(302, Location="http://two.test/end") if "one" in self.path else self.head())
    await transport.request(requests, "GET", url, guard=guard, pins=await guard.check(url), timeout_s=5,
                            impersonate="chrome", proxies=fetch.proxy_cfg_to_curl(proxy.parse(public.url)))
    assert seen == [url, "http://two.test/end"]

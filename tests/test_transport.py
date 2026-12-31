"""The plain request of `read` (0.27.0): it ends at a limit, and each redirect is checked like the
first address. 127.0.0.1 counts as public here, 127.0.0.2 as private."""
from __future__ import annotations

import http.server
import socket
import threading
import time
import zlib

import pytest

from vibatchium import fetch, proxy, transport

requests = pytest.importorskip("curl_cffi.requests")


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
            do_HEAD = do_GET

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
def ask():
    async def do(url, *, max_bytes=5_000_000, timeout_s=5, proxies=None):
        guard = transport.Guard("read", proxied=proxies is not None)
        return await transport.request(requests, url, guard=guard, pins=await guard.check(url), timeout_s=timeout_s,
                                       max_bytes=max_bytes, impersonate="chrome", proxies=proxies)
    return do


# ─── the limit ────────────────────────────────────────────────────────────
async def test_an_endless_answer_ends_at_the_limit(servers, ask):
    got = await ask(servers[0].url + "/endless", max_bytes=100_000)
    assert got.content == b"x" * 100_000 and got.cut


async def test_what_is_small_on_the_line_is_counted_unpacked(servers, ask):
    got = await ask(servers[0].url + "/bomb")
    assert len(got.content) == 5_000_000 and got.cut


async def test_an_answer_that_just_fits_is_whole(servers, ask):
    got = await ask(servers[0].url + "/", max_bytes=2)
    assert (got.content, got.cut) == (b"ok", False)


async def test_the_time_limit_is_for_the_whole_answer(servers, ask):
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="no complete answer within 1 s"):
        await ask(servers[0].url + "/drip", timeout_s=1)
    assert time.monotonic() - t0 < 4


# ─── redirects are checked ────────────────────────────────────────────────
@pytest.mark.parametrize("steps", [1, 2])
async def test_a_redirect_to_a_private_address_is_refused(servers, ask, steps):
    public, private = servers
    with pytest.raises(ValueError, match="a redirect to an internal.*SSRF guard"):
        await ask(f"{public.url}/to/302?" * steps + private.url + "/")
    assert not private.asked and len(public.asked) == steps


async def test_a_redirect_to_a_name_that_leads_inside_is_refused(servers, ask, monkeypatch):
    public, private = servers
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, *a, **k: real("127.0.0.2" if h == "in.test" else h, *a, **k))
    with pytest.raises(ValueError, match="SSRF guard"):
        await ask(f"{public.url}/to/302?http://in.test:{private.port}/")
    assert not private.asked


def _redirecting(server, to):
    def answer(self):
        server.asked.append((self.command, self.path))
        self.head(302, Location=to)
    return answer


async def test_a_redirect_behind_a_proxy(servers, ask, monkeypatch):
    """The proxy looks up names, so only an address that says it itself counts. It is used for each step."""
    public, _ = servers
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("a lookup on this machine"))
    way = fetch.proxy_cfg_to_curl(proxy.parse(public.url))
    public.server.RequestHandlerClass.do_GET = lambda self: _redirecting(
        public, "http://b.test/" if "a.test" in self.path else "http://127.0.0.2/")(self)
    with pytest.raises(ValueError, match="a redirect to an internal"):
        await ask("http://a.test/", proxies=way)
    assert [a[1] for a in public.asked] == ["http://a.test/", "http://b.test/"]


async def test_a_redirect_to_another_kind_of_address(servers, ask):
    with pytest.raises(ValueError, match="doesn't follow"):
        await ask(servers[0].url + "/to/302?file:///etc/hostname")


async def test_redirects_without_an_end(servers, ask):
    public = servers[0]
    public.server.RequestHandlerClass.do_GET = _redirecting(public, f"http://al:S3cret@127.0.0.1:{public.port}/again")
    with pytest.raises(ValueError, match="30 redirects") as error:
        await ask(public.url + "/")
    assert len(public.asked) == 31 and "/again" in str(error.value) and "S3cret" not in str(error.value)


# ─── what was looked up is what is used ───────────────────────────────────
@pytest.mark.parametrize("host", ["a.test", "A.Test", "a.test.", "%61.test", "ａ.test", "faß.test", "ος.test",
                                  "x\u200dy.test"])
async def test_curl_uses_the_address_that_was_checked(servers, ask, monkeypatch, host):
    """These names don't exist: only the lookup of the check knows them."""
    asked = []

    def lookup(name, *a, **k):
        asked.append(name)
        return [(2, 1, 6, "", ("127.0.0.1", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    got = await ask(f"http://{host}:{servers[0].port}/to/302?http://b.test:{servers[0].port}/")
    assert got.content == b"ok" and "b.test" in asked
    assert len(asked) == len(set(asked))


@pytest.mark.parametrize("url", ["http://[2606:4700:4700::1111]/", "https://[2606:4700:4700::1111]:8443/x"])
async def test_an_ipv6_address_is_not_pinned(url):
    """curl can't read a pin whose name is one, and there is no name to look up."""
    guard = transport.Guard("read", proxied=False)
    assert await guard.check(url) == []
    with pytest.raises(ValueError, match="internal"):
        await guard.check("http://[0:0:0:0:0:0:0:1]/")


async def test_a_name_without_an_address_is_not_asked_for_again(servers, ask, monkeypatch):
    def lookup(*a, **k):
        raise socket.gaierror
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    with pytest.raises(Exception, match="Could not resolve host"):
        await ask(f"http://localhost:{servers[0].port}/")       # curl itself would find this one
    assert not servers[0].asked


# ─── a redirect that arrives in pieces ────────────────────────────────────
# curl says where it leads only when all of its body is there. Until then it looks like a page.
SPLIT = ("length", "chunked", "until%20close", "large")


@pytest.mark.parametrize("how", SPLIT)
@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
async def test_a_redirect_in_two_pieces_is_followed(servers, ask, how, code):
    got = await ask(f"{servers[0].url}/split/{how}/{code}?/end")
    assert (got.status, got.content, [a[1] for a in servers[0].asked][1:]) == (200, b"ok", ["/end"])


@pytest.mark.parametrize("how", SPLIT)
async def test_a_redirect_in_two_pieces_to_a_private_address_is_refused(servers, ask, how):
    with pytest.raises(ValueError, match="a redirect to an internal"):
        await ask(f"{servers[0].url}/split/{how}/302?{servers[1].url}/secret")
    assert not servers[1].asked


async def test_a_redirect_whose_body_never_ends_is_followed(servers, ask):
    assert (await ask(servers[0].url + "/split/endless/302?/end")).content == b"ok"


async def test_no_first_byte_ends_early(servers, ask, monkeypatch):
    """`read` goes on with a browser then. A redirect without any body looks like this until the connection closes."""
    monkeypatch.setattr(transport, "FIRST_BYTE_S", 0.5)
    servers[0].server.RequestHandlerClass.do_GET = lambda self: (self.head(302, Location="/end"), self.wfile.flush(), time.sleep(3))
    with pytest.raises(TimeoutError, match="no answer within 0.5 s"):
        await ask(servers[0].url + "/")


async def test_a_redirect_to_two_places_is_an_error(servers, ask):
    servers[0].server.RequestHandlerClass.do_GET = lambda self: (
        servers[0].asked.append(self.path), self.send_response(302), self.send_header("Location", "/a"),
        self.send_header("Location", "/b"), self.end_headers())
    with pytest.raises(Exception, match="Multiple Location"):
        await ask(servers[0].url + "/")
    assert servers[0].asked == ["/"]


# ─── where a redirect leads ───────────────────────────────────────────────
@pytest.mark.parametrize("base, to, there", [
    ("/a/b?q#f", "/z", "/z"), ("/a/b?q", "z", "/a/z"), ("", "z", "/z"), ("?a/b", "z", "/z"), ("/a/b?q", "?r", "/a/b?r"),
    ("/a/b?q#f", "#g", "/a/b?q#g"), ("/a", "", None), ("/a", "  ", None), ("/a", " /z ", "/z"),
    ("/a", "/a b?c d", "/a%20b?c+d"), ("/a", "/é?é", "/%C3%A9?%C3%A9"), ("/a", "/%41%zz", "/%41%zz"),
    ("/a", "//h.test/x y", "http://h.test/x%20y"), ("/a", "///h.test/", "http://h.test/"),
    ("/a", "http:/h.test/", "http://h.test/"), ("/a", "HTTPS:///h.test/", "HTTPS://h.test/"),
    ("/a", "http://bü.test/ü", "http://bü.test/%C3%BC"), ("/a", "http://h .test/", "http://h .test/"),
    ("/a//b", "z", "/a//z"), ("//b", "z", "//z"), ("/a", "http://", "http://"), ("/a", "http:z", "http:z"), ("/a", "z:80/x", "z:80/x")])
def test_where_a_redirect_leads(base, to, there):
    from curl_cffi.requests import Headers
    got = transport._target("http://a.test" + base, Headers([(b"x-a", b"b"), (b"LOCATION", to.encode())]))
    assert got == ("" if there is None else "http://a.test" + there if there[0] == "/" else there)


@pytest.mark.parametrize("first, then", [("/a b/r", "/a%20b/end"), ("/é/r?x y", "/%C3%A9/end"), ("/a//r", "/a//end")])
async def test_a_relative_target_after_an_address_that_curl_writes_differently(servers, ask, first, then):
    public = servers[0]
    public.server.RequestHandlerClass.do_GET = lambda self: (
        _redirecting(public, "end")(self) if "/r" in self.path else (public.asked.append(("", self.path)), self.head()))
    await ask(public.url + first)
    assert public.asked[1][1] == then


@pytest.mark.parametrize("to", ["http://", "http:", "http:x", "https://?a", "//", "////h.test/"])
async def test_a_target_without_a_host_is_an_error_at_once(servers, ask, to):
    with pytest.raises(ValueError, match="no host"):
        await ask(servers[0].url + "/to/307?" + to)
    assert len(servers[0].asked) == 1


@pytest.mark.parametrize("host", ["-a.test", "%2da.test"])
async def test_a_host_that_begins_with_a_hyphen_is_refused(ask, monkeypatch, host):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))])
    with pytest.raises(ValueError, match="begin with a -"):
        await ask(f"http://{host}/")


async def test_a_cookie_goes_along_to_the_next_step(servers, ask):
    """Some sites send a visitor in circles without it."""
    await ask(servers[0].url + "/to/302?/end")
    assert servers[0].asked[1][2]["Cookie"] == "changed=new"


async def test_read_goes_on_to_the_new_page(servers, monkeypatch):
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    out = await Daemon().dispatch({"id": "1", "cmd": "read", "args": {"url": servers[0].url + "/split/length/302?/words"}})
    assert out["ok"] and out["result"]["title"] == "New" and "has moved" not in out["result"]["markdown"], out

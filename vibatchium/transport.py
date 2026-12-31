"""The HTTP request behind `fetch` and `search`: one that ends at a limit, and that checks each
redirect like the first address.

curl can follow redirects by itself, but doesn't say where to before it is there. So vb takes one
step at a time and does what curl would do between them.
"""
from __future__ import annotations

import asyncio
import dataclasses
from urllib.parse import unquote, urljoin, urlsplit

from . import fetch as _f

#: No answer is longer than this, whatever the caller asks for: it is held in the daemon's memory.
CEILING = 50_000_000
MAX_REDIRECTS = 30
#: The only `proxies` value that means "no proxy". None and {} let libcurl read HTTP(S)_PROXY and
#: ALL_PROXY out of the environment that the daemon was started with.
DIRECT = {"http": "", "https": ""}
#: The headers of a Chrome that was redirected come in another order. This is the one curl_cffi's
#: presets have for it; they use it only if curl follows by itself.
_ORDER_REDIRECTED = (
    "host,upgrade-insecure-requests,user-agent,accept,sec-fetch-site,sec-fetch-mode,sec-fetch-user,"
    "sec-fetch-dest,sec-ch-ua,sec-ch-ua-mobile,sec-ch-ua-platform,referer,accept-encoding,"
    "accept-language,priority,cookie")


@dataclasses.dataclass
class Reply:
    url: str
    status: int
    headers: dict
    content: bytes
    cut: bool           # there was more


class Guard:
    """Which addresses a request may go to. Without a proxy it looks the name up, and `pins` makes
    curl use what was found: a second lookup could lead elsewhere. With a proxy only the address
    itself counts, since the proxy looks up the names."""

    def __init__(self, verb: str, *, proxied: bool, allow_internal: bool = False, hint: str = "") -> None:
        self.verb, self.proxied, self.allow_internal, self.hint = verb, proxied, allow_internal, hint

    async def check(self, url: str, redirected: bool = False) -> list[str]:
        """The names to pin, as curl wants them."""
        if self.allow_internal:
            return []
        way = "a redirect to " if redirected else ""
        host = _f.host_to_check(url)
        if self.proxied:
            inside, found = _f.names_this_network(host), {}
        else:
            found = await _f.look_up(host)
            inside = _f.leads_inside(found)
        if inside:
            raise ValueError(f"{self.verb} refuses {way}an internal/loopback/link-local target ({host}) "
                             f"— SSRF guard{self.hint}")
        if self.proxied:
            return []
        every = sorted({ip for ips in found.values() for ip in ips})
        if not every:
            try:
                from curl_cffi.requests.exceptions import DNSError
            except ImportError:
                return []       # what to install is said next
            raise DNSError(f"Could not resolve host: {host}", 6)
        port = urlsplit(url).port or (443 if url[:6].lower() == "https:" else 80)
        # A name without an address gets those of the others: curl must not look it up again. And
        # curl takes `a.test.` for another name than `a.test`. An IPv6 address is no name: nothing to look up.
        return [f"{n}:{port}:" + ",".join(f"[{ip}]" if ":" in ip else ip for ip in ips or every)
                for name, ips in found.items() if ":" not in name for n in (name.rstrip("."), name.rstrip(".") + ".")]


def _origin(url: str) -> tuple:
    u = urlsplit(url)
    return u.scheme.lower(), (u.hostname or "").rstrip("."), u.port or {"http": 80, "https": 443}.get(u.scheme.lower())


async def request(cc, method: str, url: str, *, guard: Guard, pins: list[str], timeout_s: float,
                  max_bytes: int = CEILING, impersonate: str, headers: dict | None = None, cookies=(),
                  proxies: dict | None = None, allow_redirects: bool = True, **body) -> Reply:
    """`pins` is what `guard.check(url)` gave. `cookies` are a browser's: a redirect gets those of
    them that were meant for the first address and fit the new one too."""
    limit = min(max_bytes, CEILING) if max_bytes > 0 else CEILING
    first, login, send = url, urlsplit(url), headers or {}
    async with cc.AsyncSession(trust_env=False) as sess:
        if jar := _f.cookies_for_url(cookies, url):
            sess.cookies = jar      # so that a cookie which a redirect changes stays changed
        more: dict = {}
        try:
            async with asyncio.timeout(timeout_s or None):         # 0: no limit
                for _ in range(MAX_REDIRECTS + 1):
                    sess.curl_options = _curl_options(pins, url is not first, impersonate)
                    resp = await sess.request(
                        method, url, impersonate=impersonate, headers=send or None, timeout=timeout_s,
                        proxies=proxies or DIRECT, allow_redirects=False, stream=True, **more, **body)
                    try:
                        to = resp.redirect_url if allow_redirects and 300 <= resp.status_code < 400 else ""
                        content, cut = await _read(resp, 65_536 if to else limit)
                    finally:
                        await resp.aclose()
                    if not to:
                        return Reply(str(resp.url), resp.status_code, dict(resp.headers), content, cut)
                    url = urljoin(url, to)
                    if urlsplit(url).scheme not in ("http", "https"):
                        raise ValueError(f"{guard.verb} doesn't follow a redirect to {url[:200]}")
                    pins = await guard.check(url, redirected=True)
                    body.pop("params", None)            # they were for the first address
                    if resp.status_code == 303 and method != "HEAD" or (
                            resp.status_code in (301, 302) and method == "POST"):
                        method = "GET"
                        body = {}
                    at_home = _origin(url) == _origin(first)
                    more = {"quote": False}             # as curl gave it
                    if not at_home:
                        login = urlsplit("")
                    elif login.username is not None and "@" not in urlsplit(url).netloc:
                        more["auth"] = (unquote(login.username), unquote(login.password or ""))
                    send = {k: v for k, v in (headers or {}).items()
                            if at_home or k.lower() not in ("authorization", "cookie", "host")}
                raise ValueError(f"{guard.verb} gave up after {MAX_REDIRECTS} redirects, the last one to {url[:200]}")
        except TimeoutError:
            raise TimeoutError(f"{guard.verb} had no complete answer within {timeout_s:g} s") from None


async def _read(resp, limit: int) -> tuple[bytes, bool]:
    """Counted after unpacking: 300 KB on the line can be 300 MB here."""
    got = bytearray()
    async for piece in resp.aiter_content():
        got += piece
        if len(got) > limit:
            return bytes(got[:limit]), True
    return bytes(got), False


def _curl_options(pins: list[str], redirected: bool, impersonate: str) -> dict:
    if not pins and not redirected:
        return {}
    from curl_cffi import CurlOpt
    out: dict = {CurlOpt.RESOLVE: pins} if pins else {}
    if redirected and str(impersonate).startswith("chrome"):
        out[CurlOpt.HTTPHEADER_ORDER] = _ORDER_REDIRECTED
    return out

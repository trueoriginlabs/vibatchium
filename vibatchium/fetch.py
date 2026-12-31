"""Pure helpers for the ``fetch`` verb — a curl_cffi-backed authenticated HTTP
lane that reuses a live browser session's identity (cookies + proxy + UA + a
JA3/HTTP2 impersonation target derived from the live Chrome) WITHOUT launching a
renderer or running JavaScript.

Why it exists (0.9.0, competitive-landscape lesson): anti-bot gates score the
TLS ClientHello (JA3) and HTTP/2 frame fingerprint *before any JS runs*. A plain
``requests``/``httpx`` call clears the JS checks but is killed at that layer
because its ClientHello is obviously not Chrome. ``curl_cffi`` (built on
curl-impersonate) reproduces Chrome's ClientHello byte-for-byte, so hitting a
JSON/API/static endpoint behind a login you already established in the browser
is fast, cheap, and fingerprint-correct.

HARD BOUNDARY: no JavaScript. This only defeats the *static* TLS+HTTP2
fingerprint gate — a DataDome/Kasada/Turnstile challenge that needs to *run* an
interrogation script will fail. It is a fast path, not a browser replacement.

This module is import-safe with ZERO optional deps (no ``curl_cffi`` import at
module top) so the helpers are unit-testable without the extra installed; the
handler imports ``curl_cffi`` lazily behind an ImportError guard.
"""
from __future__ import annotations

import asyncio
import base64
import functools
import ipaddress
import logging
import re
import shlex
import socket
import sys
import unicodedata
from urllib.parse import quote, unquote, urlsplit, urlunsplit

log = logging.getLogger("vibatchium.fetch")

#: What `fetch` and `search` need. Builds before 0.17.0 carry a Brotli decoder
#: with a hole (CVE-2026-111497) that lets a web page corrupt the daemon's
#: memory by sending a crafted compressed reply.
CURL_CFFI_SPEC = "curl_cffi>=0.17.1"
#: First release without the hole in each Brotli line, from the CVE record.
_BROTLI_FIXED = {(1, 0): 10, (1, 1): 1, (1, 2): 1}


def brotli_has_hole(curl_version: str) -> bool:
    """Is the Brotli named in a libcurl version string one with the hole?"""
    m = re.search(r"\bbrotli/(\d+)\.(\d+)\.(\d+)", curl_version)
    if not m:
        return False
    major, minor, patch = (int(n) for n in m.groups())
    return patch < _BROTLI_FIXED.get((major, minor), 0)


def refuse_line_breaks(verb: str, method: str, headers: dict) -> None:
    """curl_cffi sends these as they are, so a line break in one would add a second
    request (GHSA-xj76-fvwc-qxqp)."""
    if any(c in f"{k}{v}" for k, v in (*headers.items(), ("", method)) for c in "\r\n\0"):
        raise ValueError(f"{verb} refused: a header or the method contains a line break")


def load_curl_cffi(verb: str):
    """``curl_cffi.requests`` for ``verb``, or a RuntimeError that says what to install.

    A build with the Brotli hole is refused outright. Not asking for Brotli would
    not be enough: a site can send it anyway, and libcurl unpacks it.
    """
    try:
        import curl_cffi
        import curl_cffi.requests as cc
    except ImportError as e:
        problem, cause = f"{verb} needs curl_cffi (the `vibatchium[fetch]` extra)", e
    else:
        if not brotli_has_hole(curl_cffi.__curl_version__):
            return cc
        problem, cause = (f"{verb} won't run on curl_cffi {curl_cffi.__version__}: a web page can "
                          "attack its Brotli decoder (CVE-2026-111497)"), None
    from .cli import _is_pipx_install, _pkg_install_cmd    # late: the CLI imports this module
    exe = shlex.quote(sys.executable)
    how = (f"`{_pkg_install_cmd(repr(CURL_CFFI_SPEC))}`" if _is_pipx_install() else
           f"`uv pip install --python {exe} '{CURL_CFFI_SPEC}'` (or "
           f"`{exe} -m pip install '{CURL_CFFI_SPEC}'`)")
    raise RuntimeError(
        f"{problem}. In the DAEMON's interpreter ({sys.executable}), run {how}, then restart "
        f"the daemon with `vb shutdown` (it starts again on the next call)."
    ) from cause

# curl_cffi-supported Chrome impersonation targets, ascending. Picked to match
# the live Chrome major as closely as possible; if the live Chrome is newer than
# any known token we fall back to the ``"chrome"`` alias (curl_cffi keeps it
# pointed at its newest Chrome target), so coherence degrades gracefully rather
# than pinning a stale fingerprint.
#
# Every desktop-Chrome member of curl_cffi's ``BrowserType`` enum we know of,
# up to the newest release (0.17.1: chrome99 … chrome154). ``chrome_targets()``
# keeps only the tokens the installed build actually ships; handing curl_cffi a
# token it lacks would fail the request. Platform variants (``chrome152_macos``) aren't separate majors.
_KNOWN_CHROME_TARGETS: list[tuple[int, str]] = [
    (99, "chrome99"), (100, "chrome100"), (101, "chrome101"), (104, "chrome104"),
    (107, "chrome107"), (110, "chrome110"), (116, "chrome116"), (119, "chrome119"),
    (120, "chrome120"), (123, "chrome123"), (124, "chrome124"), (131, "chrome131"),
    (133, "chrome133a"), (136, "chrome136"), (142, "chrome142"), (145, "chrome145"),
    (146, "chrome146"), (150, "chrome150"), (151, "chrome151"), (152, "chrome152"),
    (154, "chrome154"),
]
_LATEST_ALIAS = "chrome"


@functools.cache
def chrome_targets() -> list[tuple[int, str]]:
    """``_KNOWN_CHROME_TARGETS`` filtered to the presets of the installed
    curl_cffi. Without curl_cffi (this module must import without it) the full
    list stands; the fetch handler refuses to run in that case anyway."""
    try:
        from curl_cffi.requests.impersonate import BrowserType
        shipped = {b.value for b in BrowserType}
    except Exception:  # noqa: BLE001 — absent, or a layout we don't know
        return list(_KNOWN_CHROME_TARGETS)
    return [t for t in _KNOWN_CHROME_TARGETS if t[1] in shipped] or list(_KNOWN_CHROME_TARGETS)

_CHROME_MAJOR_RE = re.compile(r"Chrome/(\d+)")
_TOKEN_MAJOR_RE = re.compile(r"^chrome(\d+)[a-z]?$")

# Chrome 152 added the TLS ``trust_anchors`` ClientHello extension. curl_cffi
# 0.16.3 has no preset that sends it (only impersonate.pro or hand-set
# curlopts), so a 152+ browser fetched through it presents a ClientHello missing
# an extension the real browser sends. curl_cffi 0.17.0's chrome152 preset does
# send one more extension than chrome150 (measured on tls.peet.ws: 17 vs 16,
# JA4 t13d1517… vs t13d1516…), so with 0.17 a 152+ UA maps to it and this gap
# closes.
TRUST_ANCHORS_MAJOR = 152
# How far the live Chrome may run ahead of the impersonated preset before we
# say so. One major is routine release lag; TLS rarely moves per release.
_COHERENCE_GAP = 1
_COHERENCE_LOGGED: set[tuple[int, str]] = set()


def chrome_major(ua: str | None) -> int | None:
    """The Chrome major version in a UA string, or None if it isn't Chrome."""
    if not ua:
        return None
    m = _CHROME_MAJOR_RE.search(ua)
    return int(m.group(1)) if m else None


def pick_impersonate(ua: str | None, override: str | None = None) -> str:
    """Choose the curl_cffi ``impersonate`` token for a live Chrome UA.

    An explicit ``override`` always wins. Otherwise parse the Chrome major out
    of ``ua`` and map it to the nearest supported token at or below it; if the
    UA is newer than any known target (or unparseable) return the ``"chrome"``
    latest-alias so the JA3 tracks the freshest available Chrome.
    """
    if override:
        return override
    major = chrome_major(ua)
    if major is None:
        return _LATEST_ALIAS
    targets = chrome_targets()
    if major >= targets[-1][0]:
        return _LATEST_ALIAS
    best = targets[0][1]
    for tmajor, token in targets:
        if tmajor <= major:
            best = token
        else:
            break
    return best


def _token_major(token: str | None) -> int | None:
    m = _TOKEN_MAJOR_RE.match(token or "")
    return int(m.group(1)) if m else None


def tls_coherence(ua: str | None, impersonate: str,
                  latest: str | None = None) -> dict | None:
    """Describe a TLS-fingerprint gap between the live Chrome and the preset.

    Returns ``{ua_major, impersonate, gap, note}`` when the browser whose
    cookies/UA we're presenting is newer than the ClientHello we can forge —
    by more than ``_COHERENCE_GAP`` majors, or across the Chrome 152
    ``trust_anchors`` boundary — else None. ``latest`` is what the installed
    curl_cffi resolves the ``"chrome"`` alias to (``DEFAULT_CHROME``); without
    it the alias is assumed to mean the newest entry in ``chrome_targets()``.

    Non-Chrome UAs and non-Chrome presets return None: there is no version
    relationship to compare. Logs once per (ua_major, preset) per process.
    """
    ua_major = chrome_major(ua)
    if ua_major is None:
        return None
    resolved = impersonate
    if impersonate == _LATEST_ALIAS:
        resolved = latest or chrome_targets()[-1][1]
    preset_major = _token_major(resolved)
    if preset_major is None:
        return None
    gap = ua_major - preset_major
    missing_trust_anchors = preset_major < TRUST_ANCHORS_MAJOR <= ua_major
    if gap <= _COHERENCE_GAP and not missing_trust_anchors:
        return None
    parts = [f"session UA is Chrome {ua_major} but the newest TLS preset "
             f"available is {resolved} ({gap} major{'s' if gap != 1 else ''} behind)"]
    if missing_trust_anchors:
        parts.append(f"Chrome {TRUST_ANCHORS_MAJOR}+ sends a TLS trust_anchors "
                     "extension no free curl_cffi preset reproduces, so the "
                     "ClientHello will not match the browser's")
    parts.append("a JA3/JA4-scoring wall can see the mismatch; use the browser "
                 "(`go`) for those targets")
    note = "; ".join(parts)
    key = (ua_major, resolved)
    if key not in _COHERENCE_LOGGED:
        _COHERENCE_LOGGED.add(key)
        log.warning("fetch TLS coherence: %s", note)
    return {"ua_major": ua_major, "impersonate": resolved, "gap": gap, "note": note}


def _sf_string(s: str) -> str:
    """Serialize ``s`` as an RFC 8941 structured-field string."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def client_hint_headers(uad: dict | None) -> dict:
    """Build the low-entropy ``Sec-CH-UA*`` request headers from a page's
    ``navigator.userAgentData`` (``{brands, mobile, platform}``).

    curl_cffi's preset stamps its OWN client hints — chrome150 sends
    ``sec-ch-ua: …v="150"`` and ``sec-ch-ua-platform: "macOS"`` — even when the
    User-Agent is overridden to the session's Linux Chrome 153. The browser on
    the same cookies sends v="153" / "Linux", so a server comparing the two sees
    the platform flip between requests. Taking the values from the live page
    makes the fetch lane say what the browser says. Brand order is preserved:
    Chrome serializes the header from the same list ``brands`` exposes.

    Returns {} when ``uad`` is missing or malformed (``userAgentData`` only
    exists in secure contexts) — the caller then keeps the preset's hints.
    """
    if not isinstance(uad, dict):
        return {}
    brands = uad.get("brands")
    if not isinstance(brands, list) or not brands:
        return {}
    items = []
    for b in brands:
        if not isinstance(b, dict) or not b.get("brand") or b.get("version") is None:
            return {}
        items.append(f"{_sf_string(b['brand'])};v={_sf_string(b['version'])}")
    out = {"sec-ch-ua": ", ".join(items),
           "sec-ch-ua-mobile": "?1" if uad.get("mobile") else "?0"}
    if uad.get("platform"):
        out["sec-ch-ua-platform"] = _sf_string(uad["platform"])
    return out


# Chromium's brand GREASE (components/embedder_support/user_agent_utils.cc):
# deterministic in the major version, so the header a page would expose can be
# rebuilt without one.
_GREASE_CHARS = (" ", "(", ":", "-", ".", "/", ")", ";", "=", "?", "_")
_GREASE_VERSIONS = ("8", "99", "24")
_GREASE_ORDERS = ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0))


def derive_uad(ua: str | None) -> dict | None:
    """``navigator.userAgentData``'s low-entropy fields, rebuilt from a
    Chrome/Edge User-Agent string.

    ``userAgentData`` only exists in secure contexts, so a freshly started
    session (``about:blank``) or an ``http://`` page can't hand fetch its
    hints, and the preset's — another major, and macOS — would go out instead.
    Chrome's brand list is a pure function of the major version (the GREASE
    brand, its version, and the order are all seeded by it), and the platform
    and mobile bit are in the UA itself, so the browser's own values can be
    reproduced exactly. Returns None for anything that isn't Chrome or Edge.
    """
    if not ua:
        return None
    m = re.search(r"Chrome/(\d+)", ua)
    if not m or "OPR/" in ua or "SamsungBrowser" in ua:
        return None
    major = int(m.group(1))
    edge = re.search(r"Edg(?:A|iOS)?/(\d+)", ua)
    brand = ("Microsoft Edge", edge.group(1)) if edge else ("Google Chrome", str(major))
    grease = ("Not" + _GREASE_CHARS[major % 11] + "A"
              + _GREASE_CHARS[(major + 1) % 11] + "Brand",
              _GREASE_VERSIONS[major % 3])
    slots: list = [None, None, None]
    order = _GREASE_ORDERS[major % 6]
    slots[order[0]] = grease
    slots[order[1]] = ("Chromium", str(major))
    slots[order[2]] = brand
    if "Android" in ua:
        platform = "Android"
    elif "CrOS" in ua:
        platform = "Chrome OS"
    elif "Windows" in ua:
        platform = "Windows"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        platform = "macOS"
    elif "Linux" in ua or "X11" in ua:
        platform = "Linux"
    else:
        platform = ""
    return {"brands": [{"brand": b, "version": v} for b, v in slots],
            "mobile": "Mobile" in ua, "platform": platform}


def proxy_cfg_to_curl(cfg: dict | None) -> dict | None:
    """Translate a Playwright proxy dict (``{server, username?, password?}``,
    as returned by ``vibatchium.proxy.parse``) into a curl_cffi ``proxies``
    dict. Returns None when there's no proxy.

    The assembled URL embeds ``user:pass`` userinfo — callers must NEVER log it.
    """
    if not cfg:
        return None
    server = cfg.get("server")
    if not server:
        return None
    # With plain `socks5` curl looks names up on this machine; the h leaves that to the proxy.
    # Chrome reads `socks` as `socks5` and leaves them to the proxy too; for curl it is socks4.
    server = re.sub(r"^socks5?://", "socks5h://", server)
    parts = urlsplit(server if "://" in server else "http://" + server)
    user = cfg.get("username")
    if user:
        pw = cfg.get("password") or ""
        netloc = f"{quote(user, safe='')}:{quote(pw, safe='')}@{parts.hostname or ''}"
        if parts.port:
            netloc += f":{parts.port}"
        url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    else:
        url = server if "://" in server else "http://" + server
    return {"http": url, "https": url}


def cookies_for_url(cookies: list[dict], url: str):
    """The cookies of a Playwright ``context.cookies()`` list that apply to ``url``, as a
    curl_cffi jar. Each keeps the host, path and Secure flag it was set with, so a redirect
    gets only those the browser would send there. (Falsy when empty. A daemon that was
    started before an update passes the result on as it is.)

    Like the browser: a cookie whose domain starts with a dot was set for a whole
    domain and goes to its subdomains too; any other goes only to the exact host that
    set it. A domain with a single label (``.com``) never matches a suffix, so a
    malformed cookie can't leak across an entire TLD. Honors path-prefix and the
    Secure attribute (a Secure cookie is dropped for an ``http://`` URL).
    """
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    scheme = (u.scheme or "").lower()
    path = u.path or "/"
    from curl_cffi.requests.cookies import Cookies, CurlMorsel
    jar = Cookies()
    for c in cookies:
        raw = (c.get("domain") or "").lower()
        dom = raw.lstrip(".")
        if not dom:
            continue
        whole_domain = raw.startswith(".") and "." in dom
        if host != dom and not (whole_domain and host.endswith("." + dom)):
            continue
        cpath = c.get("path") or "/"
        if not (path == cpath or path.startswith(cpath.rstrip("/") + "/") or cpath == "/"):
            continue
        if c.get("secure") and scheme != "https":
            continue
        if c.get("name"):
            jar.jar.set_cookie(CurlMorsel(
                name=c["name"], value=c.get("value", ""), hostname=raw if whole_domain else host,
                subdomains=whole_domain, path=cpath, secure=bool(c.get("secure")), expires=0,
                http_only=False).to_cookiejar_cookie())
    return jar


#: Shared by the customers of a provider, and VPNs between a user's own machines give these out.
_SHARED = ipaddress.ip_network("100.64.0.0/10")


def _ip_is_internal(ip: ipaddress._BaseAddress) -> bool:
    if (getattr(ip, "ipv4_mapped", None) or ip) in _SHARED:
        return True
    return bool(
        ip.is_loopback or ip.is_link_local or ip.is_private
        or ip.is_reserved or ip.is_multicast or ip.is_unspecified
    )


# Characters without a shape of their own (Unicode's Default_Ignorable_Code_Point).
_INVISIBLE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")


_TWO_WAYS = "\u00df\u1e9e\u03c2\u200c\u200d"          # the standards for host names differ on these
# scheme://login@host:port, the host in brackets or without a colon. No white space, control
# characters or backslashes, and one @ at most: there, programs differ on what the host is.
_ADDRESS = re.compile(r"""[a-z][a-z0-9+.-]*://
    (?:[^\x00-\x20\x7f\\/?#@\[\]]*@)?
    (?:\[(?P<ip6>[0-9a-f:.]+(?:%[^\x00-\x20\x7f\\/?#@\[\]]+)?)\] | (?P<name>[^\x00-\x20\x7f\\/?#@\[\]:]+))
    (?::[0-9]*)?
    (?:[/?#].*)?""", re.I | re.S | re.X)


def host_to_check(url: str) -> str:
    """The host of `url`, if curl is sure to take the same one. An address in any other form
    is refused: `http:///127.0.0.1` has no host for Python, but one for curl."""
    try:
        m = _ADDRESS.fullmatch(url)
        if m and urlsplit(url).hostname:
            return m["ip6"] or m["name"]    # not `hostname`: its lower case is another one
    except ValueError:
        pass
    raise ValueError("this address has no host, or one that programs read in different "
                     "ways. It must look like https://example.com/path")


def _small(char: str) -> str:
    """One character in its plain, small form. \u00df, \u1e9e, \u03c2 and joiners stay."""
    if char in _TWO_WAYS:
        return char
    for _ in range(2):              # a small letter can fold again
        char = unicodedata.normalize("NFKC", char).casefold()
    return unicodedata.normalize("NFKC", char)


def _encoded(name: str) -> str:
    return ".".join(x if x.isascii() else "xn--" + x.encode("punycode").decode()
                    for x in re.split("[.\u3002]", unicodedata.normalize("NFC", name)))


def _names(host: str) -> set[str]:
    """The names that curl may ask for when it is given `host`; empty if it can't be a host
    name. For checks only. %31 is 1, and so are the many other forms of a digit or letter in
    Unicode; invisible characters are dropped. There are two standards for such names. curl
    follows the newer one, and the older one where that gives an error: it also turns \u00df into
    ss and \u03c2 into \u03c3, and drops joiners. \u1e9e depends on the version of curl's library. Python's
    codec is the older one, without the letters that came after 2002."""
    try:
        text = unquote(host, errors="strict")
        shown = "".join(c for c in text if c in _TWO_WAYS or not _INVISIBLE.match(c))
        if any(unicodedata.category(c) == "Cn" for c in shown):
            return set()            # newer than this Python: curl may know what it folds to
        shown = "".join(map(_small, shown))
        older = shown.translate({0xdf: "ss", 0x1e9e: "ss", 0x3c2: "\u03c3", 0x200c: None, 0x200d: None})
        codec = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).encode("idna").decode()
        return {codec.lower(), _encoded(older), _encoded(shown.replace("\u1e9e", "ss")),
                _encoded(shown.replace("\u1e9e", "\u00df"))}
    except UnicodeError:
        return set()


def names_this_network(host: str) -> bool:
    """`host_is_internal` without a lookup: addresses, in any spelling, and localhost. For a
    request through a proxy, which looks up the names; doing it here too would tell this
    machine's DNS which site it is."""
    names = _names(host or "")
    return not names or any(map(_names_this_network, names))


def _names_this_network(host: str) -> bool:
    host = host.rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return _ip_is_internal(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:                                                    # 127.1, 0x7f000001, 2130706433
        return _ip_is_internal(ipaddress.ip_address(socket.inet_aton(host)))
    except (OSError, UnicodeError):
        return False


LOOKUP_TIMEOUT_S = 10


async def _in_time(host: str, work):
    """A lookup off the event loop: a slow DNS server stops only this request."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(work, host), LOOKUP_TIMEOUT_S)
    except TimeoutError:
        raise ValueError(f"looking up {host} took longer than {LOOKUP_TIMEOUT_S} s") from None


async def looks_internal(host: str) -> bool:
    return await _in_time(host, host_is_internal)


async def look_up(host: str) -> dict[str, list[str]]:
    """The names that curl may ask for when it is given `host`, each with its addresses."""
    return await _in_time(host, lambda h: {name: _addresses(name) for name in _names(h)})


def leads_inside(found: dict[str, list[str]]) -> bool:
    """Does one of the names of `look_up` lead to an address that isn't public?"""
    return not found or any(_ip_is_internal(ipaddress.ip_address(ip)) for ips in found.values() for ip in ips)


def host_is_internal(host: str) -> bool:
    """True if ``host`` is (or resolves to) a loopback / link-local / private /
    reserved address — the SSRF-sensitive ranges, including the cloud metadata
    endpoint 169.254.169.254. An unresolvable host returns False (let the
    request fail naturally rather than masking a DNS error as an SSRF block);
    one that can't be a host name returns True.
    """
    return bool(host) and leads_inside({name: _addresses(name) for name in _names(host)})


def _addresses(host: str) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host))]            # literal IP
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return []
    out = []
    for info in infos:
        try:
            out.append(str(ipaddress.ip_address(info[4][0].split("%")[0])))     # strip scope id
        except ValueError:
            continue
    return list(dict.fromkeys(out))


def decode_body(raw: bytes, cut: bool) -> tuple[str, bool]:
    """``(value, is_text)`` for a response body. ``cut``: it goes on after ``raw``.

    UTF-8-decodable bytes come back as text; binary comes back base64-encoded
    (the same convention as ``wait_response``).
    """
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        # A size cut can land mid multi-byte char; don't mislabel otherwise-text
        # as binary — back off up to 3 bytes to the last valid UTF-8 boundary.
        if cut:
            for back in range(1, 4):
                try:
                    return raw[:-back].decode("utf-8"), True
                except UnicodeDecodeError:
                    continue
        return base64.b64encode(raw).decode(), False


def truncate_body(raw: bytes | None, max_body: int) -> tuple[str, bool, bool]:
    """``(value, truncated, is_text)``. Only for a daemon of 0.26.0 that was still running when this file came:
    its `fetch` and `search` look for the name here. Can go in 0.28.0."""
    raw = raw or b""
    truncated = bool(max_body) and len(raw) > max_body
    if truncated:
        raw = raw[:max_body]
    for back in range(4 if truncated else 1):       # the cut can be in the middle of a character
        try:
            return raw[:len(raw) - back].decode("utf-8"), truncated, True
        except UnicodeDecodeError:
            continue
    return base64.b64encode(raw).decode(), truncated, False

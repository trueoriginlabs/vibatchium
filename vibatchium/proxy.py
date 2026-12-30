"""Wave 6.2a — proxy abstraction.

Pluggable proxy adapters that turn `provider://user:pass@host?params` URLs
into the Playwright proxy config dict accepted by `launch_persistent_context`.

Built-in providers:
  - http / https / socks5            generic: passed through with no rewrite
  - brightdata                       Bright Data residential/datacenter zones
  - iproyal                          IPRoyal residential pool + sticky sessions
  - decodo                           Decodo (formerly Smartproxy) residential

Per-session model: the proxy is stored at <profile_dir>/proxy.json and applied
at launch time (Playwright accepts proxy config only at launch, not runtime).
To switch a session's proxy: `vb proxy set/clear`, then restart the
session (close + start).

WebRTC leak guard: when a proxy is configured, Chrome may not send WebRTC
traffic around it (see `webrtc_leak_guard_args`), so a page can't learn the
real IP over STUN.

Credential hygiene: support `--proxy-file PATH` (file must be 0600) so the
URL never appears in `ps`/shell history.

Acceptance: see tests/test_wave6_proxy.py.
"""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from pathlib import Path
from collections.abc import Callable
from urllib.parse import parse_qsl, unquote, urlparse

log = logging.getLogger("vibatchium.proxy")


class ProxyParseError(ValueError):
    """Raised when a proxy URL is malformed or addresses an unknown adapter."""


_BAD_HOST = ("missing or invalid host or port in proxy URL. In a login, write / as %2F, "
             "? as %3F, # as %23 and % as %25")
_AUTHORITY = re.compile(r"[^/?#]*")
_HOST6 = re.compile(r"\[[0-9a-f:.]+(?:%[^\[\]]*)?\]", re.I)
_BEGINS = re.compile(r"(?<=:)//|(?<![\w:/])//")
_HEAD = re.compile(r"\s*(?:[a-z][\w+.-]*:)?//", re.I)


def _login_end(text: str, at: int = 0) -> int:
    """Where the login ends in an address whose `//` ends at ``at``: behind its @, or ``at`` if there is none.

    The one rule for all that hides logins. With a ":" before the first / ? or #, up to the last @: the password
    can have these signs in it, and nobody can tell `bob:123/x@shop.test` from a page `/x@shop.test` on port 123.
    Hiding too much is the better mistake. Without one, only an @ before them belongs to a login."""
    authority = _AUTHORITY.match(text, at)[0]
    if ":" in _HOST6.sub("", authority):
        return max(at, text.rfind("@", at) + 1)
    return at + authority.rfind("@") + 1


def _split_login(url: str) -> tuple[str, str, str]:
    """What is before the login, the login with its @, and the rest. ``url`` is nothing but an address, and may
    lack the scheme."""
    head = _HEAD.match(url)
    at = head.end() if head else 0
    end = _login_end(url, at)
    return url[:at], url[at:end], url[end:]


def _mark(login: str, sure: str) -> str:
    """In place of it. One that may be a part of the address is always marked, or the rest would look like
    another address."""
    return "***@" if re.search(r"[/?#]", login) else sure if login else ""


def cut_login(url: str, sure: str = "") -> str:
    """An address without its login. ``sure``: what stands for one that is surely a login."""
    head, login, rest = _split_login(url)
    return head + _mark(login, sure) + rest


def mask_logins(text: str) -> str:
    """`text` with the login of every address in it replaced by ``***``. An address ends at white space."""
    def masked(word: re.Match) -> str:
        word = word[0]
        out, at, last = "", 0, word.rfind("@")
        for begin in _BEGINS.finditer(word, 0, max(last, 0)):
            if begin.end() >= at and (end := _login_end(word, begin.end())) > begin.end():
                out, at = out + word[at:begin.end()] + "***@", end
        return out + word[at:]
    return re.sub(r"\S+", masked, text)


def site_of(url: str) -> str:
    """Scheme and host only: a path or query can hold a login code or a key."""
    if "://" not in url:
        return "an address without a scheme"
    head, login, rest = _split_login(url)
    try:
        return f"{url.partition(':')[0]}://{_mark(login, '')}{(urlparse(head + rest).hostname or '').lower()}"
    except ValueError:
        return "an unreadable address"


def short_address(url: str) -> str:
    """The address of a page for an error or the log: only the site if the rest may hold a login or a key."""
    return url if len(url) < 200 and not any(c in url for c in "@?#") else site_of(url)


def mask_userinfo(url: object) -> str:
    """Return ``url`` with any ``user:pass@`` userinfo replaced by ``***@``.

    Credential hygiene: proxy URLs may embed inline credentials
    (``scheme://user:pass@host:port``). Those must never reach an exception
    message, an RPC error response, or a log line (README: "Credentials never
    appear in logs ... grep-tested in CI"). For text with addresses in it there is
    ``mask_logins``. The result is for people and logs, not an address to open:
    see ``_login_end`` for when it hides a part of the path too.

    Robust to: a missing scheme, no userinfo, an IPv6 literal host, trailing
    path/query/fragment, and malformed/non-string input. It is purely
    string-based so it never raises (even on input that ``urlparse`` chokes on)
    and always returns a string.
    """
    if not isinstance(url, str) or not url:
        # Non-string / empty: surface a repr so the message is still useful,
        # without exposing anything (there are no credentials to leak).
        return repr(url)
    return cut_login(url, "***@")


# ─── adapter registry ──────────────────────────────────────────────────


def _login(parsed) -> tuple[str | None, str | None]:
    """Username and password as the proxy expects them: in an address, characters like / or #
    are written as %2F and %23."""
    return tuple(part and unquote(part) for part in (parsed.username, parsed.password))


def _generic(url: str, parsed) -> dict:
    """http://, https://, socks5:// (or socks://, the same) — pass through unchanged."""
    if not parsed.hostname:
        raise ProxyParseError(_BAD_HOST)
    if any(c.isspace() for c in parsed.hostname):
        raise ProxyParseError(_BAD_HOST)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    cfg = {"server": f"{parsed.scheme}://{parsed.hostname}:{port}"}
    user, password = _login(parsed)
    if user:
        cfg["username"] = user
    if password:
        cfg["password"] = password
    return cfg


def _brightdata(url: str, parsed) -> dict:
    """Bright Data: brightdata://customer-id:password@zone-name?country=us&session=X

    Maps to:
      server   = brd.superproxy.io:33335 (residential gateway)
      username = brd-customer-<id>-zone-<zone>[-country-<cc>][-session-<id>]
      password = <password>
    """
    customer, password = _login(parsed)
    zone = parsed.hostname
    if not (customer and password and zone):
        raise ProxyParseError(
            "brightdata URL must be brightdata://customer-id:password@zone-name"
        )
    params = dict(parse_qsl(parsed.query))
    parts = [f"brd-customer-{customer}", f"zone-{zone}"]
    if "country" in params:
        parts.append(f"country-{params['country'].lower()}")
    if "session-id" in params:
        parts.append(f"session-{params['session-id']}")
    # rotation: omit session-* params → rotates per request
    return {
        "server": "http://brd.superproxy.io:33335",
        "username": "-".join(parts),
        "password": password,
    }


def _iproyal(url: str, parsed) -> dict:
    """IPRoyal: iproyal://user:pass@geo.iproyal.com:12321?country=us&sticky=7d

    Maps to:
      server   = geo.iproyal.com:12321
      username = <user>[_country-<cc>][_lifetime-<sticky>]
      password = <password>
    """
    user, password = _login(parsed)
    if not (user and password):
        raise ProxyParseError(
            "iproyal URL must be iproyal://user:pass@host:port"
        )
    host = parsed.hostname or "geo.iproyal.com"
    port = parsed.port or 12321
    params = dict(parse_qsl(parsed.query))
    suffixes = []
    if "country" in params:
        suffixes.append(f"country-{params['country'].lower()}")
    if "sticky" in params:
        # IPRoyal expects lifetime like "7d", "300s"
        suffixes.append(f"lifetime-{params['sticky']}")
    elif "session" in params:
        suffixes.append(f"session-{params['session']}")
    return {
        "server": f"http://{host}:{port}",
        "username": user if not suffixes else user + "_" + "_".join(suffixes),
        "password": password,
    }


def _decodo(url: str, parsed) -> dict:
    """Decodo (Smartproxy): decodo://user:pass@gate.decodo.com:7000?country=us

    Maps to:
      server   = gate.decodo.com:7000
      username = user-<base-user>[-country-<cc>][-session-<id>][-sessionduration-<sec>]
      password = <password>
    """
    user, password = _login(parsed)
    if not (user and password):
        raise ProxyParseError(
            "decodo URL must be decodo://user:pass@host:port"
        )
    host = parsed.hostname or "gate.decodo.com"
    port = parsed.port or 7000
    params = dict(parse_qsl(parsed.query))
    parts = [f"user-{user}"]
    if "country" in params:
        parts.append(f"country-{params['country'].lower()}")
    if "session" in params:
        parts.append(f"session-{params['session']}")
    if "duration" in params:
        parts.append(f"sessionduration-{params['duration']}")
    return {
        "server": f"http://{host}:{port}",
        "username": "-".join(parts),
        "password": password,
    }


_ADAPTERS: dict[str, Callable] = {
    "http": _generic, "https": _generic, "socks5": _generic, "socks": _generic,
    "brightdata": _brightdata,
    "iproyal": _iproyal,
    "decodo": _decodo,
}


def list_providers() -> list[str]:
    return sorted({k for k in _ADAPTERS if k not in ("http", "https", "socks")} | {"http", "socks5"})


def parse(url: str) -> dict:
    """Turn a `provider://user:pass@host?params` URL into a Playwright proxy
    config dict suitable for `launch_persistent_context(proxy=...)`.

    Raises ProxyParseError on invalid URL or unknown provider.
    """
    # No error repeats any part of the URL: with an unescaped / ? or # in the password,
    # nobody can tell where the password ends.
    if not url or "://" not in url:
        raise ProxyParseError("invalid proxy URL: it must start with a scheme, like http://host:port")
    try:
        parsed = urlparse(url)
        int(parsed.port or 0)    # raises on a port that is not a number
    except ValueError:
        raise ProxyParseError(_BAD_HOST) from None
    if any("@" in part for part in (parsed.path, parsed.params, parsed.query, parsed.fragment)):
        raise ProxyParseError(_BAD_HOST)    # user:12/secret@host reads as host "user"
    scheme = parsed.scheme.lower()
    adapter = _ADAPTERS.get(scheme)
    if adapter is None:
        raise ProxyParseError(
            f"unknown proxy provider {scheme!r}. "
            f"Built-ins: {sorted(_ADAPTERS.keys())}"
        )
    cfg = adapter(url, parsed)
    return cfg


def load_proxy_file(path: str | Path) -> str:
    """Read a proxy URL from a 0600 file. Used to keep creds out of `ps` /
    shell history."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"proxy file not found: {p}")
    mode = stat.S_IMODE(p.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(
            f"proxy file {p} has mode {oct(mode)} — must be 0600 "
            f"(chmod 600 {p})"
        )
    return p.read_text().strip()


# ─── per-session storage ───────────────────────────────────────────────


def session_proxy_path(profile_dir: Path) -> Path:
    return profile_dir / "proxy.json"


def save_session_proxy(profile_dir: Path, url: str | None) -> None:
    """Persist proxy URL on the session's profile dir. Takes effect at next start.
    Passing url=None removes the file."""
    p = session_proxy_path(profile_dir)
    if url is None:
        if p.exists():
            p.unlink()
        return
    # Validate before saving so a bad URL doesn't get persisted
    parse(url)
    p.write_text(json.dumps({"url": url}))
    # 0600 — contains proxy credentials
    os.chmod(p, 0o600)


def load_session_proxy(profile_dir: Path) -> str | None:
    p = session_proxy_path(profile_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())["url"]
    except Exception:  # noqa: BLE001 — not None: that means "no proxy"
        raise ProxyParseError(f"can't read the saved proxy in {p}") from None


# ─── stealth flags (WebRTC leak guard) ────────────────────────────────


def webrtc_leak_guard_args(server: str) -> list[str]:
    """Chrome flags that keep WebRTC from going around the proxy at `server`.

    Apply alongside proxy config — without these, a malicious page can
    discover the real IP via STUN handshake even though all HTTP requests
    are tunneled through the proxy.
    """
    # The names Chrome may still look up: the proxy's own, and pages on this machine, which
    # Chrome opens without the proxy (Playwright sends those through it as well).
    allowed = [urlparse(server).hostname, "localhost", "*.localhost", "127.0.0.1", "::1"]
    return [
        # Chrome, Brave and full Chromium know only the first name, the separate
        # headless shell only the second.
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        # Empty on purpose. A switch here has always replaced Playwright's own list, so
        # a proxied session runs with Chrome's defaults.
        "--disable-features=",
        # WebRTC looks up names with this machine's own DNS and shows the page the answer.
        # For everything else the proxy does the looking up.
        "--host-resolver-rules=MAP * ~NOTFOUND" + "".join(f" , EXCLUDE {n}" for n in allowed),
    ]

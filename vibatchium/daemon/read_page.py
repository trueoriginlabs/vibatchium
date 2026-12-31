"""`read`: a public page as Markdown, asked for as nobody in particular.

First a plain request. If that is refused or isn't enough, a throwaway browser that starts for it and is
gone afterwards. No session is used; of the one that any other command would use here only this is asked:
whether it has a proxy, because without that the request would show the real address.
"""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlsplit

from .. import extract, fetch as _f, read as _r, transport as _t
from . import caller
from .settle import bounded

log = logging.getLogger("vibatchium.read")

_ARGS = frozenset(("url", "proxy", "allow_internal", "max_chars", "timeout_ms"))
_MAX_BYTES = 5_000_000
_QUEUE_S = 60
_HTML = ("text/html", "application/xhtml+xml")
_TEXT = re.compile(r"^(?:text/|application/(?:[\w.+-]*[+])?(?:json|xml|yaml|toml|javascript|x-ndjson)$)")


class PrivateAddress(ValueError):
    """Where nobody goes, whichever way. The user reads this name in front of the error."""


class _Guard(_t.Guard):
    async def check(self, url: str, redirected: bool = False) -> list[str]:
        try:
            return await super().check(url, redirected)
        except ValueError as exc:
            raise PrivateAddress(str(exc)) from None


class _Documents:
    """Checks each page that the browser is about to open, frames and windows included, before anything is
    sent there. Pictures, scripts and what those ask for aren't checked. Chrome looks the names up again
    by itself."""

    def __init__(self, guard: _Guard) -> None:
        self.guard, self.refused, self._under_way = guard, None, set()

    async def watch(self, browser) -> None:
        self.cdp = await browser.new_browser_cdp_session()
        self.cdp.on("Fetch.requestPaused", self._paused)
        await self.cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "http*", "resourceType": "Document"}]})

    def _paused(self, event) -> None:
        task = asyncio.ensure_future(self._decide(event))
        self._under_way.add(task)       # nobody else holds it
        task.add_done_callback(self._under_way.discard)

    async def _decide(self, event) -> None:
        answer = {"requestId": event["requestId"]}
        try:
            await self.guard.check(event["request"]["url"])
        except Exception as exc:  # noqa: BLE001 — what can't be checked isn't opened
            if isinstance(exc, PrivateAddress):
                self.refused = exc
            order, answer = "Fetch.failRequest", {**answer, "errorReason": "AccessDenied"}
        else:
            order = "Fetch.continueRequest"
        try:
            await self.cdp.send(order, answer)
        except Exception as exc:  # noqa: BLE001 — the browser or the page is gone
            log.debug("a page couldn't be let through or stopped: %s", exc)


def _checked(args: dict) -> str:
    if others := sorted(k for k in args if k not in _ARGS and not k.startswith("_")):
        raise ValueError(f"read takes no `{others[0]}`. It asks as nobody, for one page")
    url = args.get("url")
    if not isinstance(url, str) or not re.match(r"https?://", url, re.I):
        raise ValueError("read needs `url`, an address that begins with http:// or https://")
    try:
        login = "@" in urlsplit(url).netloc
    except ValueError:
        raise ValueError("read can't use this address") from None
    if login:
        raise ValueError("read takes no login in the address")
    return url


def _refuse_past_a_proxy(d) -> None:
    from ..proxy import load_session_proxy
    from .paths import session_path
    from .registry import current_session_ctx
    name = current_session_ctx.get()
    if (entry := d.registry.peek(name)) is not None:
        folder = None if entry.session.mode == "attach" else entry.profile_dir
    elif (note := d.registry.starting(name)) is not None:
        folder = None if note.attaches else note.profile_dir
    else:
        folder = session_path(name)
    try:
        if folder is None or not load_session_proxy(folder):
            return
        has = "has a proxy"
    except Exception:  # noqa: BLE001
        has = "has a proxy that can't be read"
    raise ValueError(f"the session {name!r} {has}, and read doesn't use sessions: it would show your own address. "
                     f"Name the proxy (--proxy URL, or `proxy`), or another session (--session)")


async def _quick(url: str, pins: list[str], guard: _Guard, proxies, timeout_s: float) -> tuple[dict | None, str]:
    """The answer, or why it takes a browser."""
    from .backends import is_walled
    from .handlers import BLOCK_STATUSES
    try:
        cc = _f.load_curl_cffi("read")
    except RuntimeError:
        return None, "curl_cffi isn't installed, or not a safe version of it"
    try:
        got = await _t.request(cc, "GET", url, guard=guard, pins=pins, timeout_s=timeout_s, max_bytes=_MAX_BYTES,
                               impersonate=_f._LATEST_ALIAS, proxies=proxies)
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, ValueError) or type(exc).__name__ == "DNSError" or not (
                isinstance(exc, TimeoutError) or type(exc).__module__.startswith("curl_cffi.")):
            raise
        return None, f"a plain request got no answer ({' '.join(str(exc).split())[:200]})"
    headers = {k.lower(): v for k, v in got.headers.items()}
    if got.status in BLOCK_STATUSES:
        return None, f"a plain request was refused with status {got.status}"
    kind = headers.get("content-type", "").partition(";")[0].strip().lower()
    if not kind:
        kind = "text/html" if re.search(rb"<(?:!doctype html|html|head|body|title|p|div)\b", got.content[:2048], re.I) else "text/plain"
    if kind not in _HTML and not _TEXT.match(kind):
        raise ValueError(_no_text(kind, got.url))
    text = _r.decode(got.content, headers.get("content-type", ""), got.cut)
    if text is None:
        return None, "its character set isn't known"
    out = {"url": got.url, "title": "", "status": got.status, "via": "http", "scripts_ran": False}
    if got.cut:
        out["incomplete"] = True
    if kind not in _HTML:
        return {**out, "content_type": kind, "markdown": text.strip()}, ""
    page = await asyncio.to_thread(_r.quick_page, text, got.url, xml=kind != "text/html")
    if headers.get("cf-mitigated") == "challenge" or is_walled(page.title, got.status):
        return None, "the site checks its visitors first"
    if page.thin:
        return None, "without its scripts the page has little text"
    return {**out, **_of(page)}, ""


def _no_text(kind: str, url: str) -> str:
    return f"this isn't a page but {kind}, which read can't turn into text: {url[:200]}"


def _of(page: _r.Page) -> dict:
    out = {"title": page.title, "markdown": page.markdown}
    sig = page.signals
    if sig["structure_loss"]:
        out["structure_loss"] = True
        out["structure_signals"] = {k: sig[k] for k in ("tables", "table_rows", "table_cells", "svg", "canvas", "img")}
    if sig.get("parse_failed"):
        out["parse_failed"] = True
    if page.left_out:
        out["more_text"] = page.left_out
    if page.hidden:
        out["hidden_chars"] = page.hidden
    if left := sig["forms"]:
        out["forms_left_out"] = left
    return out


async def _in_a_browser(d, url: str, guard: _Guard, proxy: str | None, timeout_s: float) -> dict:
    from ..dom_js import KEEP_FORMS_PAGE
    from .browser import GO_DIRECT
    from .handlers import BLOCK_STATUSES, _beside_the_visible_text, _read_html, _read_text
    from .registry import current_session_ctx, get_max_ephemeral
    if get_max_ephemeral() <= 0:
        raise RuntimeError("it takes a browser, and VIBATCHIUM_MAX_EPHEMERAL=0 allows none for a single page")
    documents = _Documents(guard)
    direct = GO_DIRECT.set(not proxy)
    try:
        async with d.one_shot(_QUEUE_S, proxy) as queued_ms:
            caller.stop_if_gone("read")
            entry = d.registry.peek(current_session_ctx.get())
            s = entry.session
            s.checking_login += 1       # keeps a window that the page opens from becoming the active one
            entry.inflight += 1         # keeps the idle-freezer off
            try:
                await documents.watch(s.context.browser)

                async def read():
                    kind = await bounded(s.page.evaluate("document.contentType"), "the kind of the page", 10)
                    if kind not in _HTML:
                        if not _TEXT.match(kind):
                            raise ValueError(_no_text(kind, s.page.url))
                        return kind, await bounded(_read_text(s.page), "the text of the page", 30), {}, 0
                    html, where = await bounded(_read_html(s.page), "the page's HTML", 30), s.page.url
                    page = await asyncio.to_thread(_r.page, html, where)
                    if page.signals["form_chars"] > page.signals["words"]:
                        forms = await bounded(s.page.evaluate(KEEP_FORMS_PAGE), "the page's forms", 10)
                        if keep := extract.forms_to_keep(page.signals, forms):
                            page = await asyncio.to_thread(_r.page, html, where, keep_forms=keep)
                    md, seen = await _beside_the_visible_text(
                        page.markdown, page.signals, lambda: bounded(_read_text(s.page), "the page's text", 30))
                    more = {**_of(page), **seen}
                    if seen.get("plain_text"):      # nothing is left out of that
                        more.pop("more_text", None)
                    elif page.left_out > seen.get("more_text", 0):
                        more["more_text"] = page.left_out
                    return kind, md, more, page.prose

                async with asyncio.timeout(timeout_s + 45):     # a check takes up to 20 s, and a page some to settle
                    said, (kind, md, more, prose), waited_ms, _ = await d.open_and_read(url, read)
            finally:
                entry.inflight -= 1
    except Exception:
        if documents.refused is not None:       # what the browser says about it is less clear
            raise documents.refused from None
        raise
    finally:
        GO_DIRECT.reset(direct)
    if said["url"].startswith("chrome-error:"):
        raise documents.refused or RuntimeError("the page led to another one that didn't open")
    status = said.get("status")
    if status in BLOCK_STATUSES or said.get("walled") and prose < _r.THIN:
        raise RuntimeError("the site refused the browser too" + (f", with status {status}" if status else "")
                           + (f" ({said['walled']})" if said.get("walled") else ""))
    out = {"url": said["url"], "title": said["title"], "status": status, "via": "browser", "scripts_ran": True,
           **more, "markdown": md}
    if kind not in _HTML:
        out["content_type"] = kind
    if said.get("still_rendering"):
        out["still_rendering"] = True
    for key, ms in (("check_waited_ms", waited_ms), ("queued_ms", queued_ms)):
        if ms:
            out[key] = ms
    return out


def register(daemon, proxy_arg) -> None:
    @daemon.handler("read")
    async def _read(d, args):
        """One public page as Markdown. GET, without cookies, headers, data or a login. ``allow_internal``
        is about the address of the proxy only."""
        url = _checked(args)
        proxy = args.get("proxy") or None
        if not proxy:
            _refuse_past_a_proxy(d)
        proxies = await proxy_arg(args, "read")
        timeout_s = max(1, int(args.get("timeout_ms") or 30_000)) / 1000
        limit = max(1, int(args.get("max_chars") or 40_000))
        guard = _Guard("read", proxied=proxies is not None)
        pins = await guard.check(url)
        out, why = await _quick(url, pins, guard, proxies, timeout_s)
        if out is None:
            caller.stop_if_gone("read")
            log.info("read takes a browser: %s", why)
            try:
                out = await _in_a_browser(d, url, guard, proxy, timeout_s)
            except (PrivateAddress, caller.NotDone):
                raise
            except Exception as exc:  # noqa: BLE001
                said = "the page wasn't done in time" if isinstance(exc, TimeoutError) and not str(exc) else str(exc).partition("\n")[0]
                raise RuntimeError(f"read got no page. {why[:1].upper()}{why[1:]}; then the browser: {said}") from exc
            out["why_browser"] = why
        if not out["markdown"]:
            raise RuntimeError(f"there is no text on this page (status {out['status']}, {out['url'][:200]})")
        if len(out["markdown"]) > limit:        # before the scan for instructions: that is for what is given out
            out.update(truncated=True, total_chars=len(out["markdown"]), markdown=out["markdown"][:limit])
        out["chars"] = len(out["markdown"])
        if out.get("more_text", 0) > out["chars"]:      # more than what is given: that comes first
            out = {"more_text": out["more_text"], **out}
        return out

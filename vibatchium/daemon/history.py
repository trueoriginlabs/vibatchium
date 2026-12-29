"""One step back or forward in the pages of a tab.

Chrome names the navigation that it begins for the step, and this follows that one. The driver's
go_back() ends with the next navigation of any kind: with a page that saves its state with
`history.replaceState` while it is left, before the other page is even asked for."""
from __future__ import annotations

import asyncio
import contextlib
import time

from .settle import bounded

STARTED, STOPPED = "Page.frameStartedNavigating", "Page.frameStoppedLoading"
SHOWN, WITHIN = "Page.frameNavigated", "Page.navigatedWithinDocument"
ASKED, ANSWERED, FAILED = "Network.requestWillBeSent", "Network.responseReceived", "Network.loadingFailed"
# These two come from the driver.
IFRAME, CLOSED = "iframe", "closed"

OF_A_STEP = ("history", "restore")      # how the types of its navigations begin

ERROR_PAGE_S = 2.0      # Chrome shows it some milliseconds after the failure
CHANGING_S = 2.0        # for some milliseconds, while a tab changes pages, Chrome doesn't say where it is


class Stayed(RuntimeError):
    """The tab is on the page that it was on."""


def empty_error(url: str) -> RuntimeError:
    """For Chrome's ERR_HTTP_RESPONSE_CODE_FAILURE."""
    return RuntimeError(f"{url} answered with an HTTP error and an empty body, so there is no page to read. "
                        f"That is usually a block on automated clients.")


async def step(tab: Tab, delta: int, timeout_s: float) -> int | None:
    """Go there and wait until that page has begun. Gives the status of the server's answer, or
    None if there was none: a step within the page, or one of an iframe in it."""
    where = "back" if delta < 0 else "forward"
    end = time.monotonic() + timeout_s
    here, pages = await tab.history()
    there = here + delta
    # The first page of a new tab is Chrome's own empty one.
    if not 0 <= there < len(pages) or (there == 0 and pages[0]["url"] == "about:blank"):
        more = "" if len(tab.page.context.pages) < 2 else ". Another tab may have it: `pages` lists them"
        raise Stayed(f"this tab has no page to go {where} to{more}")
    if not await tab.listen(timeout_s):
        raise Stayed(f"the page on this tab hasn't answered within {timeout_s:g}s, so a script of it hangs. vb hasn't "
                     f"begun the step: the tab is still on that page. `go` to another site leaves it")
    if pages[here]["url"] == pages[there]["url"]:       # so an iframe may be what moves
        await tab.listen_to_iframes()
    nav = _Navigation(where, tab.main, pages[here]["url"], pages[there]["url"], await tab.begin(pages[there]["id"]))
    while heard := await tab.next(end - time.monotonic()):
        if heard[0] == STOPPED:
            # It also comes when the page that is left has loaded, or when a page comes from memory:
            # then Chrome's list says that the tab is on its way.
            if heard[1]["frameId"] == nav.frame and not nav.failure and await tab.is_at(here):
                raise Stayed("the tab stayed on its page. If the page asks before it is left, vb was told to "
                             "answer no: `dialog accept` changes that")
        elif nav.ends_with(*heard):
            return nav.answer
        elif nav.failure:
            end = min(end, time.monotonic() + ERROR_PAGE_S)
    if nav.failure:
        raise nav.error()
    return await _give_up(tab, nav, pages[there]["id"], timeout_s)


async def _give_up(tab: Tab, nav: _Navigation, there: int, timeout_s: float) -> int | None:
    """The time is up. Stop the step, else the tab moves later, when nobody expects it."""
    try:
        await tab.ask("Page.stopLoading")
    except Exception as exc:
        if not (_changing(exc) or isinstance(exc, TimeoutError)):
            raise
        raise RuntimeError(f"no answer within {timeout_s:g}s, and the step can't be stopped any more: a script of the "
                           f"page that is left hangs. The tab may still move when that page lets it, so ask `url` "
                           f"before you go on") from exc
    # If the other page has come just now, Chrome has said so before it answered.
    while heard := await tab.next(0):
        by_vb = heard[0] == STOPPED or heard[0] == FAILED and heard[1].get("canceled")
        if not by_vb and nav.ends_with(*heard):
            return nav.answer
    if nav.failure:
        raise nav.error()
    now, pages = await tab.history()
    if pages[now]["id"] == there:
        return nav.answer
    raise Stayed(f"no answer within {timeout_s:g}s, so vb stopped the step: the tab is still on its page. `go` to an "
                 f"address waits longer")


def _changing(exc: Exception) -> bool:
    return "Not attached to an active page" in str(exc)


class Tab:
    """What Chrome and the driver say about a tab, in the order in which they say it.

    ``cache_off``: Chrome's cache is off, as with any `route` rule. Then Chrome doesn't say that it
    hasn't kept the answer to a form, but sends the form again. So this stops it, also for the
    iframes of the page that comes: they load after the step, while this is still open."""

    def __init__(self, page, *, cache_off: bool = False) -> None:
        self.page = page
        self.main = ""      # the number of its main frame
        self._cache_off = cache_off
        self._cdp = None
        self._iframes: list = []            # sessions of those with a process of their own
        self._loads: set[str] = set()       # the numbers of what Chrome loads for a step
        self._answers: set = set()
        self._said: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self) -> Tab:
        self._cdp = await bounded(self.page.context.new_cdp_session(self.page), "history", 10)
        self.page.on("framenavigated", self._navigated)
        self.page.on("close", self._closed)
        try:
            self.main = (await self.ask("Target.getTargetInfo"))["targetInfo"]["targetId"]     # the same number
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_exc) -> None:
        self.page.remove_listener("framenavigated", self._navigated)
        self.page.remove_listener("close", self._closed)
        with contextlib.suppress(Exception):
            await bounded(asyncio.gather(*(cdp.detach() for cdp in (self._cdp, *self._iframes)), return_exceptions=True),
                          "history", 0.2)

    def _navigated(self, frame) -> None:
        if frame.parent_frame:
            self._said.put_nowait((IFRAME, frame.url))

    def _closed(self, _page) -> None:
        self._said.put_nowait((CLOSED, None))

    def _heard(self, what: str, event: dict) -> None:
        if what == STARTED and event["navigationType"].startswith(OF_A_STEP):
            self._loads.add(event["loaderId"])
        self._said.put_nowait((what, event))

    async def listen(self, within_s: float) -> bool:
        """Have Chrome say what happens in the tab. False if the page doesn't answer in time: then
        Chrome might not say either that the other page is there."""
        try:
            await self._listen(self._cdp, within_s)
            return True
        except TimeoutError:
            return False

    async def listen_to_iframes(self) -> None:
        """To those with a process of their own. For the others, opening a session is an error."""
        async def one(frame) -> None:
            cdp = await bounded(self.page.context.new_cdp_session(frame), "history", 2)
            self._iframes.append(cdp)
            await self._listen(cdp, 0.5)
        await asyncio.gather(*(one(f) for f in self.page.frames if f.parent_frame), return_exceptions=True)

    async def _listen(self, cdp, within_s: float) -> None:
        for name in (STARTED, STOPPED, SHOWN, WITHIN, ASKED, ANSWERED, FAILED):
            cdp.on(name, lambda event, name=name: self._heard(name, event))
        calls = [cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}), cdp.send("Page.enable")]
        if self._cache_off:
            cdp.on("Fetch.requestPaused", lambda event: self._paused(cdp, event))
            calls.append(cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]}))
        await bounded(asyncio.gather(*calls), "history", within_s)

    def _paused(self, cdp, event: dict) -> None:
        load, request = event.get("networkId"), {"requestId": event["requestId"]}
        if event["request"]["method"] == "POST" and load in self._loads:
            self._said.put_nowait((FAILED, {"requestId": load, "errorText": "net::ERR_CACHE_MISS"}))
            answer = cdp.send("Fetch.failRequest", {**request, "errorReason": "Failed"})
        else:
            answer = cdp.send("Fetch.continueRequest", request)
        task = asyncio.ensure_future(answer)
        self._answers.add(task)         # asyncio itself holds only a weak reference
        task.add_done_callback(lambda t: (self._answers.discard(t), t.cancelled() or t.exception()))

    async def ask(self, method: str, **params) -> dict:
        return await bounded(self._cdp.send(method, params), "history", 10)

    async def history(self) -> tuple[int, list[dict]]:
        """Where the tab is, or already on its way to, and its pages."""
        end = time.monotonic() + CHANGING_S
        while True:
            try:
                h = await self.ask("Page.getNavigationHistory")
                return h["currentIndex"], h["entries"]
            except Exception as exc:
                if not _changing(exc):
                    raise
                if time.monotonic() > end:
                    raise RuntimeError("the tab is still changing pages: a script of the page that is left may hang. "
                                       "Ask `url` before you go on") from exc
                await asyncio.sleep(0.05)

    async def is_at(self, index: int) -> bool:
        try:
            return (await self.ask("Page.getNavigationHistory"))["currentIndex"] == index
        except Exception as exc:
            if not _changing(exc):
                raise
            return False

    def _all_said(self) -> list[tuple]:
        return [self._said.get_nowait() for _ in range(self._said.qsize())]

    async def begin(self, entry_id: int) -> dict | None:
        """Send the tab there. Gives Chrome's announcement of the navigation: it comes before the
        answer, and before the page that is left can do anything. Chrome has it since 134."""
        self._all_said()        # about something else
        await self.ask("Page.navigateToHistoryEntry", entryId=entry_id)
        early = self._all_said()
        for heard in early:
            self._said.put_nowait(heard)
        # Not what the page or one of its ads began by itself in the same moment.
        begun = [e for what, e in early if what == STARTED and e["navigationType"].startswith(OF_A_STEP)]
        return next((e for e in begun if e["frameId"] == self.main), begun[-1] if begun else None)

    async def next(self, within_s: float) -> tuple | None:
        if self._said.empty() and within_s > 0:
            with contextlib.suppress(TimeoutError):
                return await asyncio.wait_for(self._said.get(), within_s)
        return None if self._said.empty() else self._said.get_nowait()


class _Navigation:
    """The one that Chrome began for the step."""

    def __init__(self, where: str, main: str, from_url: str, to_url: str, begun: dict | None) -> None:
        self.where, self.main = where, main
        self.frame = begun["frameId"] if begun else main
        self.url = begun["url"] if begun else to_url
        self.load = begun["loaderId"] if begun else None        # also the number of its request
        self.within = bool(begun) and begun["navigationType"].endswith("SameDocument")
        # Not announced, and the tab's address stays the same: it seems to be an iframe. A form and the
        # answer to it can have one address too, but then the page is asked for.
        self.unknown_iframe = not begun and from_url == to_url
        self.status: int | None = None
        self.failure: str | None = None

    @property
    def answer(self) -> int | None:
        return self.status if self.frame == self.main else None

    def ends_with(self, what: str, e) -> bool:
        """Is it there now? Raises if it won't be."""
        if what == CLOSED:
            raise RuntimeError("Target page, context or browser has been closed")
        if what == ASKED and not self.load and e.get("type") == "Document" and e.get("frameId") == self.main:
            self.load, self.unknown_iframe = e["loaderId"], False
        elif what == ANSWERED and e["requestId"] == self.load:
            self.status = e["response"]["status"]
        elif what == FAILED and e["requestId"] == self.load:
            self._failed(e)
        elif what == WITHIN and e["frameId"] == self.frame:
            # The page that is left may write its own state or address meanwhile.
            return e.get("navigationType") != "historyApi" and (self.within or not self.load and e["url"] == self.url)
        elif what == SHOWN and e["frame"]["id"] == self.frame:
            if self.load in (None, e["frame"]["loaderId"]) or e.get("type") == "BackForwardCacheRestore":
                if self.failure:
                    raise self.error()
                return True
        elif what == IFRAME:
            return self._ends_with_iframe(e)
        return False

    def _failed(self, e: dict) -> None:
        if self.failure:
            return
        if not e.get("canceled"):
            self.failure = e["errorText"]       # Chrome shows its error page in a moment
        elif self.status:
            raise Stayed(f"the server answered {self.status} and no page to show (an empty answer or a download), "
                         f"so the tab stayed on its page")
        else:
            raise RuntimeError("the step was stopped before the other page was there, for example by a script of the "
                               "page. `url` says where the tab is")

    def _ends_with_iframe(self, url: str) -> bool:
        """If an iframe's new page, or its error page, has another process, only the driver says that
        it is there, and not which iframe it is. Others may load meanwhile, such as ads."""
        failed = url.startswith("chrome-error:")
        if self.unknown_iframe:
            ours = True
        elif self.frame == self.main:
            ours = False
        elif self.failure:
            ours = failed
        else:
            ours = self.status is not None or url == self.url
        if ours and failed:
            raise self.error()
        return ours

    def error(self) -> RuntimeError:
        if self.frame != self.main or self.unknown_iframe:
            if self.failure == "net::ERR_CACHE_MISS":
                return RuntimeError("the iframe that this step changes showed the answer to a form, and Chrome hasn't "
                                    "kept it: it shows Chrome's error page now. The rest of the page is as it was")
            why = f" ({self.failure})" if self.failure else ""
            return RuntimeError(f"the iframe that this step changes didn't load{why}: it shows Chrome's error page now. "
                                f"The rest of the page is as it was")
        if self.failure == "net::ERR_CACHE_MISS":
            return RuntimeError(
                f"that page was the answer to a form, and Chrome hasn't kept it. Don't `reload` now: it would send "
                f"the form again. `{self.where}` once more goes past it, "
                f"`{'forward' if self.where == 'back' else 'back'}` returns to the page before this command if Chrome "
                f"has kept that, and `go` opens another")
        if self.failure == "net::ERR_HTTP_RESPONSE_CODE_FAILURE":
            return empty_error(self.url)
        return RuntimeError(f"that page didn't load: {self.failure}. The tab shows Chrome's error page now")

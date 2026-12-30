"""One step back or forward in the pages of a tab, and `reload`.

Chrome names the navigation that it begins for the step, and this follows that one. The driver's
go_back() ends with the next navigation of any kind: with a page that saves its state with
`history.replaceState` while it is left, before the other page is even asked for."""
from __future__ import annotations

import asyncio
import contextlib
import time

from .settle import bounded
from ..proxy import short_address

STARTED, STOPPED = "Page.frameStartedNavigating", "Page.frameStoppedLoading"
SHOWN, WITHIN = "Page.frameNavigated", "Page.navigatedWithinDocument"
ASKED, ANSWERED, FAILED = "Network.requestWillBeSent", "Network.responseReceived", "Network.loadingFailed"
IFRAME = "iframe"       # this one comes from the driver

OF_A_STEP = ("history", "restore")      # how the types of its navigations begin

ERROR_PAGE_S = 2.0      # Chrome shows it some milliseconds after the failure
COMING_S = 5.0          # after the time limit, for a page whose server has answered
CHANGING_S = 2.0        # for some milliseconds, while a tab changes pages, Chrome doesn't say where it is


class Stayed(RuntimeError):
    """The tab is on the page that it was on."""


def empty_error(url: str) -> RuntimeError:
    """For Chrome's ERR_HTTP_RESPONSE_CODE_FAILURE."""
    return RuntimeError(f"{short_address(url)} answered with an HTTP error and an empty body, so there is no page to read. "
                        f"That is usually a block on automated clients.")


async def refuse_if_nowhere(page, delta: int) -> None:
    """Before anything is done to the page on the tab. The list of the pages comes from the browser, so a
    page that hangs doesn't hold this up."""
    async with _Tab(page) as tab:
        await tab.pages_of_a_step(delta)


async def step(page, delta: int, timeout_s: float) -> int | None:
    """Go there and wait until that page has begun. Gives the status of the server's answer, or
    None if there was none: a step within the page, or one of an iframe in it."""
    where = "back" if delta < 0 else "forward"
    end = time.monotonic() + timeout_s
    async with _Tab(page) as tab:
        here, there, pages = await tab.pages_of_a_step(delta)
        if not await tab.listen(timeout_s):
            raise Stayed(f"the page on this tab hasn't answered within {timeout_s:g}s, so a script of it hangs. vb "
                         f"hasn't begun the step: the tab is still on that page. `go` to another site leaves it")
        if pages[here]["url"] == pages[there]["url"]:       # so an iframe may be what moves
            await tab.listen_to_iframes()
        target = pages[there]["id"]
        nav = _Navigation(where, tab.main, pages[here]["url"], pages[there]["url"], await tab.begin(target))
        if await _arrives(tab, nav, here, end):
            return nav.answer
        # The time is up. Stop the step, else the tab moves later, when nobody expects it. But not if the
        # server has answered: the other page would stay as empty as it is then.
        if nav.status is None and await tab.stop():
            now, pages = await tab.history()
            if pages[now]["id"] == target:
                raise RuntimeError(f"the other page came just when the {timeout_s:g}s were up and vb stopped the step, "
                                   f"so it may be incomplete. `go` to its address loads it whole")
            raise Stayed(f"no answer within {timeout_s:g}s, so vb stopped the step, and with it what the page on the "
                         f"tab was still loading. The tab is still on that page. `go` to an address waits longer")
        if await _arrives(tab, nav, here, time.monotonic() + COMING_S):
            return nav.answer
        raise RuntimeError(f"the tab is on its way to the other page, but hasn't got there within {timeout_s:g}s and "
                           f"{COMING_S:g}s more: a script of the page that is left may hang. The tab may still move, so "
                           f"ask `url` before you go on")


async def _arrives(tab: _Tab, nav: _Navigation, here: int, end: float) -> bool:
    """False if the time is up first."""
    while heard := await tab.next(end - time.monotonic()):
        if heard[0] == STOPPED:
            # It also comes when the page that is left has loaded, or when a page comes from memory:
            # then Chrome's list says that the tab is on its way.
            if heard[1]["frameId"] == nav.frame and not nav.failure and await tab.is_at(here):
                raise Stayed("the tab stayed on its page. If the page asks before it is left, vb was told to "
                             "answer no: `dialog accept` changes that")
        elif nav.ends_with(*heard):
            return True
        elif nav.failure:
            end = min(end, time.monotonic() + ERROR_PAGE_S)
    if nav.failure:
        raise nav.error()
    return False


async def reload(page, wait_until: str, timeout_s: float) -> None:
    """Load the page again, unless it is the answer to a form: Chrome would send that again, without
    a word. Iframes don't matter here, Chrome opens them with the address that the page gives."""
    async with _Hold(page) as hold:
        if not await hold.begin(timeout_s):
            raise Stayed(f"the page on this tab hasn't answered within {timeout_s:g}s, so a script of it hangs. vb "
                         f"hasn't loaded it again: it might be the answer to a form. `go` to another site leaves it")

        async def load() -> None:
            try:
                await page.reload(wait_until=wait_until, timeout=timeout_s * 1000)
            except Exception as exc:
                if hold.stopped == "POST":
                    raise Stayed("this page is the answer to a form, and loading it again would send the form again. "
                                 "So vb didn't, and the tab is still on it. `go` with its address opens it without "
                                 "sending") from exc
                raise

        if await _may_have_worker(page):
            # A worker would send the form itself, where nothing here can stop it. So look first, without
            # the worker, what Chrome asks for, and stop that. It costs no time: no server is asked.
            try:
                async with hold.everything():
                    await load()
                return      # a `route` rule has answered
            except Exception:
                if hold.stopped is None or hold.stopped == "POST":
                    raise
        await load()


# Not whether one controls the page now: a worker that the page has just registered answers its reload.
_HAS_WORKER_JS = """async () => location.protocol === "chrome-error:"
  || !!(navigator.serviceWorker && await navigator.serviceWorker.getRegistration(location.href))"""


async def _may_have_worker(page) -> bool:
    try:
        return await bounded(page.evaluate(_HAS_WORKER_JS), "service worker", 5)
    except Exception:  # noqa: BLE001 — not known
        return True


class _Hold:
    """Holds what Chrome asks for to load the page again, and lets all go but a form. On a session of
    vb's own: without a `route` rule or a proxy with a login the driver holds nothing. Only as long as
    this is open, so a reload by the page itself or by a person stays as it is."""

    def __init__(self, page) -> None:
        self.page = page
        self.stopped: str | None = None     # the method of the request that was stopped
        self._main = ""
        self._loads: set[str] = set()       # the numbers of the page's reloads
        self._all = False
        self._open = True
        self._answers: set = set()

    async def __aenter__(self) -> _Hold:
        self._cdp = await bounded(self.page.context.new_cdp_session(self.page), "reload", 10)
        return self

    async def __aexit__(self, *_exc) -> None:
        self._open = False
        with contextlib.suppress(Exception):    # Chrome lets go what is still held then
            await bounded(self._cdp.detach(), "reload", 0.2)

    async def begin(self, within_s: float) -> bool:
        """False if the page doesn't answer in time."""
        cdp = self._cdp
        cdp.on(STARTED, self._started)
        cdp.on("Fetch.requestPaused", self._paused)
        self._main = (await bounded(cdp.send("Target.getTargetInfo"), "reload", 10))["targetInfo"]["targetId"]
        try:
            await bounded(asyncio.gather(        # a held request has its number only with Network
                cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}), cdp.send("Page.enable"),
                cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})), "reload", within_s)
            return True
        except TimeoutError:
            return False

    @contextlib.asynccontextmanager
    async def everything(self):
        """Stop the page's own request, whatever it is, and have no service worker answer it."""
        await bounded(self._cdp.send("Network.setBypassServiceWorker", {"bypass": True}), "reload", 10)
        self._all = True
        try:
            yield
        finally:
            self._all = False
            await bounded(self._cdp.send("Network.setBypassServiceWorker", {"bypass": False}), "reload", 10)

    def _started(self, event: dict) -> None:
        # An iframe can load itself again at any time, to ask for the state of a payment for example.
        if event["navigationType"].startswith("reload") and event["frameId"] == self._main:
            self._loads.add(event["loaderId"])

    def _paused(self, event: dict) -> None:
        method, request = event["request"]["method"], {"requestId": event["requestId"]}
        if self._open and event.get("networkId") in self._loads and (method == "POST" or self._all):
            self.stopped = method
            # "Aborted" leaves the tab on its page.
            answer = self._cdp.send("Fetch.failRequest", {**request, "errorReason": "Aborted"})
        else:
            answer = self._cdp.send("Fetch.continueRequest", request)
        task = asyncio.ensure_future(answer)
        self._answers.add(task)         # asyncio itself holds only a weak reference
        task.add_done_callback(lambda t: (self._answers.discard(t), t.cancelled() or t.exception()))


def _changing(exc: Exception) -> bool:
    return "Not attached to an active page" in str(exc)


class _Tab:
    """What Chrome and the driver say about a tab, in the order in which they say it."""

    def __init__(self, page) -> None:
        self.page = page
        self.main = ""      # the number of its main frame
        self._cdp = None
        self._iframes: list = []            # sessions of those with a process of their own
        self._said: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self) -> _Tab:
        self._cdp = await bounded(self.page.context.new_cdp_session(self.page), "history", 10)
        self.page.on("framenavigated", self._navigated)
        try:
            self.main = (await self.ask("Target.getTargetInfo"))["targetInfo"]["targetId"]     # the same number
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_exc) -> None:
        self.page.remove_listener("framenavigated", self._navigated)
        with contextlib.suppress(Exception):    # begun and not waited for: the driver is slow to answer while a page loads
            await bounded(asyncio.gather(*(cdp.detach() for cdp in (self._cdp, *self._iframes)), return_exceptions=True),
                          "history", 0)

    def _navigated(self, frame) -> None:
        if frame.parent_frame:
            self._said.put_nowait((IFRAME, frame.url))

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
            cdp.on(name, lambda event, name=name: self._said.put_nowait((name, event)))
        await bounded(asyncio.gather(
            cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}),
            cdp.send("Page.enable")), "history", within_s)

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

    async def pages_of_a_step(self, delta: int) -> tuple[int, int, list[dict]]:
        here, pages = await self.history()
        there = here + delta
        # The first page of a new tab is Chrome's own empty one.
        if not 0 <= there < len(pages) or (there == 0 and pages[0]["url"] == "about:blank"):
            more = "" if len(self.page.context.pages) < 2 else ". Another tab may have it: `pages` lists them"
            raise Stayed(f"this tab has no page to go {'back' if delta < 0 else 'forward'} to{more}")
        return here, there, pages

    async def is_at(self, index: int) -> bool:
        try:
            return (await self.ask("Page.getNavigationHistory"))["currentIndex"] == index
        except Exception as exc:
            if not _changing(exc):
                raise
            return False

    async def stop(self) -> bool:
        """End what the tab is loading. False if a page is just coming, and Chrome can't."""
        try:
            await self.ask("Page.stopLoading")
            return True
        except Exception as exc:
            if not (_changing(exc) or isinstance(exc, TimeoutError)):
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
        self.posts = False      # it would send a form

    @property
    def answer(self) -> int | None:
        return self.status if self.frame == self.main else None

    def ends_with(self, what: str, e) -> bool:
        """Is it there now? Raises if it won't be."""
        if what == ASKED and not self.load and e.get("type") == "Document" and e.get("frameId") == self.main:
            self.load, self.unknown_iframe = e["loaderId"], False
        if what == ASKED and e["requestId"] == self.load:
            self.posts = e["request"]["method"] == "POST"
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
            # Chrome shows its error page in a moment. While a route is set, driver_guard.cjs stops a form.
            stopped = self.posts and e["errorText"] == "net::ERR_FAILED"
            self.failure = "net::ERR_CACHE_MISS" if stopped else e["errorText"]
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
                f"that page was the answer to a form, and Chrome hasn't kept it. `{self.where}` once more goes "
                f"past it, `{'forward' if self.where == 'back' else 'back'}` returns to the page before this command if "
                f"Chrome has kept that, and `go` opens another")
        if self.failure == "net::ERR_HTTP_RESPONSE_CODE_FAILURE":
            return empty_error(self.url)
        return RuntimeError(f"that page didn't load: {self.failure}. The tab shows Chrome's error page now")

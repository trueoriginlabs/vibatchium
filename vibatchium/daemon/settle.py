"""Wait for a page's text to stop changing, within a bounded time.

`domcontentloaded` fires long before a client-rendered page has its content,
and a fixed "more than N characters" check passes on the site header alone:
one shop's search page read 126 characters at that point and 5,069 three
seconds later, another shop's 1,046 then 8,076. Text that stays level is not
enough either: the second shop's sat at 2,275 characters for a full second with
nothing in flight, then jumped to 7,988. So a short page has to hold still for
longer than a long one.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time

from patchright.async_api import TimeoutError as PlaywrightTimeoutError

log = logging.getLogger("vibatchium.settle")

QUIET_MS_LONG = 800      # page already has plenty of text
QUIET_MS_SHORT = 1500    # short page: more likely to be a shell still loading
LONG_PAGE_CHARS = 3000
POLL_MS = 200
# A request older than this stops counting as "still loading". Analytics and
# long polls stay open forever, and would otherwise hold every page to the cap.
YOUNG_REQUEST_S = 1.5
_DATA_REQUESTS = ("xhr", "fetch", "document")

# After an input it is different, as long as the page stays: what was asked for since then is waited
# for, however old. And after the answer the page gets this long to show it, or less if its text has
# changed since.
SHOW_ANSWER_MS = 1000
SHOWN_MS = 400
# Open for longer than this at the next input: a long poll, not an answer somebody waits for.
OLD_REQUEST_S = 10.0

PAGE_CALL_TIMEOUT_S = 10.0

# Polls inside the page, in one call. `s` keeps its state between polls: Playwright
# reuses the arg. It is also the answer, so that a wait can go on where the one before
# it stopped.
#
# `polled` counts the time in which the page could answer. If it was stuck between
# two polls, nothing it wanted to do has happened: that is no quiet time. (Chrome
# slows down the timers of a hidden tab; that is something else.) `level`: how long
# the length has held still. `moved`: when the text last changed at all.
_STILL_JS = """(s) => {
  if (document.body && document.body.tagName === "FRAMESET") return true;  // text is in its frames
  const text = document.body ? document.body.innerText.trim() : "", n = text.length;
  let sum = n;
  for (let i = 0; i < n; i++) sum = (sum * 31 + text.charCodeAt(i)) | 0;
  const now = performance.now();
  if (s.page !== performance.timeOrigin)
    Object.assign(s, {page: performance.timeOrigin, at: now, polled: 0, level: 0, n, sum, moved: null, until: 0});
  const gap = now - s.at, step = gap <= 2 * s.poll || document.hidden ? gap : 0;
  s.at = now;
  s.polled += step;
  s.level += step;
  if (s.sum !== sum) {
    s.sum = sum;
    s.moved = s.polled;
  }
  if (Math.abs(n - s.n) > Math.max(20, s.n * 0.01)) {
    s.n = n;
    s.level = 0;
  }
  if (s.level < (s.n >= s.longPage ? s.quietLong : s.quietShort)) return false;
  if (s.polled < s.until && !(s.moved !== null && s.moved > s.answer && s.polled - s.moved >= s.shown)) return false;
  s.small = s.n <= s.minChars;
  if (!s.small) return s;
  // Mostly a shell that still loads. Not if it is complete and either can't add
  // anything by script or shows a form.
  return s.smallToo && s.n > 0 && document.readyState === "complete" && (!document.scripts.length
    || [...document.querySelectorAll("input, textarea, select")].some(e => e.getClientRects().length)) ? s : false;
}"""


# A captcha wait (75s) and its probes can come first, and the clients hang up at
# 120s: the caller must hear that the input may yet land.
INPUT_TIMEOUT_S = 30.0


def left_s(args: dict, limit_s: float = INPUT_TIMEOUT_S) -> float:
    """The time limit of an input, less what the page has cost by its silence before (captcha_gate.count)."""
    return max(min(1.0, limit_s), limit_s - args.get("_spent_ms", 0) / 1000)


class MayHaveActed(TimeoutError):
    """No answer in time, and nobody knows whether the click or key went out."""


async def bounded(call, what: str, timeout_s: float | None = PAGE_CALL_TIMEOUT_S,
                  *, acts: bool = False):
    """Await a page call that can otherwise wait forever, and the verb with it.

    `evaluate()`, `title()`, `count()`, `content()` and the raw `mouse` and
    `keyboard` calls take no timeout. `screenshot()` and `wait_for_function()`
    take one but overrun it when the page's main thread is stuck (measured with
    patchright 1.61, 2026-12-23).

    A call that runs out of time is left to finish on its own, which it does at
    the latest when the browser closes. Cancelling it instead makes asyncio log
    "Future exception was never retrieved" for each one.

    ``acts`` is for input: the error then warns that it may still land.
    """
    task = asyncio.ensure_future(call)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    done, _ = await asyncio.wait({task}, timeout=timeout_s)
    if not done:
        raise (MayHaveActed if acts else TimeoutError)(
            f"{what}: no answer from the page in {timeout_s:g}s. Its main "
            f"thread is busy or it is navigating"
            + (". The input may still take effect: check the page before "
               "retrying" if acts else ""))
    return task.result()


FONTS_S = 3.0
PICTURE_S = 30.0


async def picture(page, **options) -> bytes:
    """`page.screenshot()`, after a wait for the page's fonts that ends if one never loads. The driver
    would wait for them until its limit, and then give no picture (driver_guard.install stops that)."""
    end, answers = time.monotonic() + PICTURE_S, False
    with contextlib.suppress(Exception):        # the picture itself says what is wrong
        await bounded(page.evaluate(
            "ms => Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, ms))]).then(() => 0)",
            FONTS_S * 1000), "fonts", FONTS_S + 0.5)
        answers = True
    left = end - time.monotonic()
    try:
        return await bounded(page.screenshot(timeout=left * 1000, **options), "screenshot", left + 1)
    except (TimeoutError, PlaywrightTimeoutError) as exc:
        raise TimeoutError(f"no picture within {PICTURE_S:g}s" + (
            ": the page itself answers, so an iframe in it may hang, such as an ad" if answers else "")) from exc


class RequestWatch:
    """The data requests of a page that are still open. It listens over a CDP session of its own
    with only the `Network` domain: for Playwright's request events the driver keeps an object
    per request until the browser closes, and the daemon another one."""

    def __init__(self, page, *, for_action: bool = False) -> None:
        self.page = page
        self.for_action = for_action    # it began with an input: every request since then counts
        self.answered_at: float | None = None
        self.pages = 0                  # how many other pages have come since the input
        self._cdp = None
        self._main_frame = None
        self._page: tuple | None = None     # the last document of the main frame: its request, and when it was answered
        self._live: dict[str, tuple[float, str]] = {}

    def begin(self) -> None:
        """An input is about to happen. What has been open for long has nothing to do with it."""
        now = time.monotonic()
        self._live = {r: (t, kind) for r, (t, kind) in self._live.items() if now - t < self._counts(kind, OLD_REQUEST_S)}
        self.pages = 0

    def _started(self, event) -> None:
        kind = (event.get("type") or "").lower()
        if kind not in _DATA_REQUESTS:
            return
        if kind == "document" and event.get("frameId") == self._main_frame:
            kind = "page"
            self._page = event["requestId"], None
        self._live.setdefault(event["requestId"], (time.monotonic(), kind))     # a redirect comes again

    def _ended(self, event) -> None:
        if self._live.pop(event["requestId"], None):
            self.answered_at = time.monotonic()

    def _finished(self, event) -> None:
        self._ended(event)
        if self._page and event["requestId"] == self._page[0]:
            # Another page is there. (After a download or an empty answer the old one stays, and
            # Chrome says that the request failed.) What the old one has asked for is no matter now.
            answered = self._page[1] or time.monotonic()
            self._live = {r: v for r, v in self._live.items() if v[0] >= answered}
            self._page = None
            self.pages += 1

    def _answered(self, event) -> None:
        if (event.get("type") or "").lower() != "document":
            return
        if self._page and event["requestId"] == self._page[0]:
            self._page = event["requestId"], time.monotonic()
        elif event.get("frameId") != self._main_frame:
            # The rest of a page in an iframe may load in another process, and Chrome doesn't say
            # here when it ends: its server has answered, and that has to do.
            self._ended(event)

    async def start(self) -> RequestWatch:
        try:
            self._cdp = await bounded(self.page.context.new_cdp_session(self.page), "request watch", 5)
            self._cdp.on("Network.requestWillBeSent", self._started)
            self._cdp.on("Network.responseReceived", self._answered)
            self._cdp.on("Network.loadingFinished", self._finished)
            self._cdp.on("Network.loadingFailed", self._ended)
            target = await bounded(self._cdp.send("Target.getTargetInfo"), "request watch", 1)
            self._main_frame = target["targetInfo"]["targetId"]     # the same number
            # A stuck page answers this late, but it is in effect before what comes after it.
            await bounded(self._cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}),
                          "request watch", 1)
        except Exception as exc:  # noqa: BLE001 — then only the text decides
            log.debug("request watch: %s", exc)
        return self

    async def stop(self) -> None:
        cdp, self._cdp = self._cdp, None
        if cdp is not None:
            with contextlib.suppress(Exception):
                await bounded(cdp.detach(), "request watch", 0.5)       # on a stuck page it ends later

    __aenter__ = start

    async def __aexit__(self, *_exc) -> None:
        await self.stop()

    def _counts(self, kind: str, less_than_s: float) -> float:
        """For how long. On another page it is as after `go`: it asks for ads and statistics too."""
        return min(less_than_s, YOUNG_REQUEST_S) if self.pages and kind != "page" else less_than_s

    def open_for(self, less_than_s: float, *kinds: str) -> bool:
        """Is a request open that isn't older than this? A "page" is a document of the main frame."""
        now = time.monotonic()
        return any(now - t < self._counts(kind, less_than_s) and (not kinds or kind in kinds)
                   for t, kind in self._live.values())

    def busy(self, small: bool = False) -> bool:
        if small:
            return bool(self._live)
        return self.open_for(math.inf if self.for_action else YOUNG_REQUEST_S)


async def wait_settled(page, *, cap_ms: int = 5000, min_chars: int = 100,
                       watch: RequestWatch | None = None) -> bool:
    """True once the page has more than `min_chars` of text and it has held
    still, or is complete with less. False at `cap_ms`, so the caller should say
    the page may still be rendering. Never raises: an empty page, a navigation in
    progress or a starved renderer just use up the time.
    """
    began = time.monotonic()
    deadline = began + cap_ms / 1000
    after_input = watch is not None and watch.for_action
    seen_answer = watch.answered_at if after_input else None
    fresh = {"minChars": min_chars, "longPage": LONG_PAGE_CHARS, "poll": POLL_MS, "smallToo": watch is not None,
             "quietLong": QUIET_MS_LONG, "quietShort": QUIET_MS_SHORT, "until": 0, "answer": 0, "shown": SHOWN_MS}
    state = dict(fresh)
    while (remaining := deadline - time.monotonic()) > 0:
        page_no = watch.pages if after_input else 0
        try:
            still = await bounded(page.wait_for_function(
                _STILL_JS, arg=state, polling=POLL_MS, timeout=remaining * 1000),
                "settle", remaining + 0.5)
            state = {**state, **await _state(still)}
        except Exception:  # noqa: BLE001 — timed out, navigating or closed
            await asyncio.sleep(min(POLL_MS / 1000, max(0.0, remaining)))
            continue
        if watch is None:
            return True
        if after_input and watch.pages != page_no:
            state = dict(fresh)     # that was the page before
            continue
        if not after_input or page_no:
            if not watch.busy(state.get("small", False)):
                return True
            state = dict(fresh)     # its answer may change the page: hold still once more
            await asyncio.sleep(POLL_MS / 1000)
            continue
        while watch.busy() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if watch.pages:
            state = dict(fresh)
            continue
        if watch.answered_at == seen_answer:
            if not watch.busy():
                return True
            continue
        # Answers came since the last look. Give the page a moment to show them. The first part of
        # that may have been polled already: what was polled before the answer is at most the time
        # up to then.
        seen_answer = watch.answered_at
        state["answer"] = min(state.get("polled", 0), max(0.0, seen_answer - began) * 1000) - POLL_MS / 2
        state["until"] = state["answer"] + SHOW_ANSWER_MS
        state["quietShort"] = QUIET_MS_LONG     # still the same page, so no shell of a new one
    return False


async def _state(still) -> dict:
    """What the wait in the page has found. In a frameset it only says that it is done."""
    if still is True:
        return {}
    value = await bounded(still.json_value(), "settle", 2)
    await still.dispose()
    return value if isinstance(value, dict) else {}

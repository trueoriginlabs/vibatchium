"""`explore` waits while Cloudflare checks the browser by itself.

The "Just a moment..." page often goes away after some seconds and loads the
real one. `go` returns before that, so its caller can wait; `explore` closes the
browser when it returns, so it has to do the waiting (2026-12-28).
"""
from __future__ import annotations

import asyncio
import contextlib
import time

from . import captcha_gate
from .browser import is_crash_error, page_is_dead
from .settle import bounded

LIMIT_S = 20.0
POLL_S = 0.25
# The box has to be there this long before it counts, in case it only flashes up.
CLICK_AFTER_S = 1.5


def _is_check(answer) -> bool:
    return answer.headers.get("cf-mitigated") == "challenge"


def _bare(url: str) -> str:
    return url.partition("#")[0]


class MainPage:
    """What the site answered for the main page, as a context manager. `newest` has arrived;
    `shown` is the one whose page is there: between the two, the old page can still be read."""

    def __init__(self, session) -> None:
        self.session = session
        self.page = session.page
        self.newest = self.shown = None
        self.saw_check = False      # Cloudflare said so, in any title's language
        self.wants_click = False
        self.gave_up = False        # `wait_out` ended and the check is still there

    def _on_response(self, answer) -> None:
        with contextlib.suppress(Exception):    # some requests have no frame
            if answer.request.is_navigation_request() and answer.frame == self.page.main_frame:
                self.newest = answer
                self.saw_check = self.saw_check or _is_check(answer)

    def _on_navigated(self, frame) -> None:
        """The new page is there, but may still load for long. A page that only changes its own
        address, as the check does, gives this event too."""
        if (self.newest is not None and frame == self.page.main_frame
                and _bare(frame.url) == _bare(self.newest.url)):
            self.shown = self.newest

    def _on_loaded(self, _page) -> None:
        self.shown = self.newest

    def __enter__(self) -> MainPage:
        self.page.on("response", self._on_response)
        self.page.on("framenavigated", self._on_navigated)
        self.page.on("domcontentloaded", self._on_loaded)
        return self

    def __exit__(self, *exc) -> None:
        with contextlib.suppress(Exception):
            self.page.remove_listener("response", self._on_response)
            self.page.remove_listener("framenavigated", self._on_navigated)
            self.page.remove_listener("domcontentloaded", self._on_loaded)

    @property
    def is_check(self) -> bool:
        return self.shown is not None and _is_check(self.shown)

    async def still_there(self) -> None:
        """Raise if the page crashed or its tab closed."""
        await self.session.crashed.known()
        if self.page in self.session.crashed:
            raise RuntimeError("Page crashed")
        if self.page.is_closed():
            raise RuntimeError("the tab closed before its page could be read")

    async def _checking(self) -> bool:
        """By the header, or by the title together with the check's own markup: "Just a moment"
        is also an ordinary title."""
        if self.is_check:
            return True
        kind, err = await captcha_gate.probe(self.page)
        if err is not None and is_crash_error(err):
            await self.still_there()
            if await page_is_dead(self.page):       # else it was only one of its frames
                raise err
        return kind == "cloudflare" or err is not None

    async def _click_wanted(self) -> bool:
        """Is there a box to tick? It is in a closed shadow root in Cloudflare's own frame, where
        a locator still finds it. While the check works by itself there is none."""
        for frame in self.page.frames:
            if frame.url.startswith("https://challenges.cloudflare.com/"):
                with contextlib.suppress(Exception):    # the frame can go at any time
                    box = frame.locator("input[type=checkbox]").first
                    if await bounded(box.is_visible(), "checkbox", 2):
                        return True
        return False

    async def arrived(self) -> None:
        """Wait until the page of the newest answer is there, but not for long: a download never
        becomes a page."""
        end = time.monotonic() + 5
        while self.shown is not self.newest and time.monotonic() < end:
            await asyncio.sleep(0.05)

    async def wait_out(self) -> int:
        """Wait until the check is over, at most LIMIT_S. Returns for how many ms, 0 if there is
        none. Ends early if it wants a click from a person (`wants_click`), and raises if the page
        crashes: a call that is under way then doesn't always end by itself."""
        wait = asyncio.ensure_future(self._wait_out())
        try:
            with self.session.crashed.watch(self.page) as crashed:
                await asyncio.wait({wait, crashed}, return_when=asyncio.FIRST_COMPLETED)
            if wait.done():
                return wait.result()
        finally:
            if not wait.done():
                wait.cancel()
                wait.add_done_callback(lambda w: w.cancelled() or w.exception())
        raise RuntimeError("Page crashed")

    async def _wait_out(self) -> int:
        t0 = time.monotonic()
        if not await self._checking():
            return 0
        box_since = None
        self.gave_up = True
        while (now := time.monotonic()) - t0 < LIMIT_S:
            await self.still_there()
            if not await self._click_wanted():
                box_since = None
            elif box_since is None:
                box_since = now
            elif now - box_since >= CLICK_AFTER_S:
                self.wants_click = True
                break
            await asyncio.sleep(POLL_S)
            if self.shown is self.newest and not await self._checking():
                self.gave_up = False
                break
        await self.still_there()
        return max(1, int((time.monotonic() - t0) * 1000))

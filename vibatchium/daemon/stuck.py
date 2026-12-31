"""A page whose script never ends.

It answers nothing, and Chrome doesn't leave it, not even for another page. It can only be asked, and
its script be ended, over a CDP session that was there before it hung. So each tab gets one when it
comes, with no domain enabled: a page can't notice it."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from urllib.parse import urldefrag

from .history import Stayed
from .settle import bounded

log = logging.getLogger("vibatchium.stuck")

BUSY_S = 3.0        # longer than this without an answer, and the script is ended if the page is left
AGAIN_S = 1.0       # what a page that works again needs for an answer is some milliseconds
PAUSE_S = 0.3       # a timer may start the script anew

BUSY = ("The page doesn't answer: a script keeps it busy, or the tab still waits for the server of another page. `go` "
        "gets away from it")
WAITS = "The tab waits for the server of the next page. `go` gets away from that"
_ANEW, _GOES_ON = "started anew when it was stopped", "couldn't be stopped"
# What it did to a page of which nobody knows yet whether the tab leaves it: a download or an empty answer doesn't.
ENDED = {"script_ended": f"vb ended a script of the page that was on the tab: it hadn't answered for {BUSY_S:g} s"}
STOPPED = {"load_stopped": f"vb stopped what the tab was loading: it hadn't answered for {BUSY_S:g} s"}
STAYS = ("this address leads to the page that is on the tab, and that doesn't answer: a script keeps it busy, or the tab "
         "waits for a server. vb ended nothing. Try again later. `go` to another address gets away, and ends the script")


def _stays(here: str, url: str) -> bool:
    """`go` to this address leaves the page where it is."""
    if url.strip().lower().startswith("javascript:"):
        return True
    (here, part), (there, new) = urldefrag(here), urldefrag(url)
    return "#" in url and here == there and part != new or url == f"{here}#"


class Pulse:
    """The kept sessions of a browser session's tabs."""

    def __init__(self, session) -> None:
        self.session = session
        self._lines: dict = {}      # page -> the task that opens its CDP session
        self.did: dict | None = None        # to the page, for the command that is under way
        self._how = _ANEW                   # `wake` didn't help

    @property
    def why_stays(self) -> str:
        return (f"the page on this tab hangs: a script of it never ends, and {self._how}. The tab is still on that page. "
                f"`go` gets away from it")

    @property
    def why_replaced(self) -> str:
        return (f"a script of the page before never ended, and {self._how}. So vb has closed that tab and opened the "
                f"address in a new one, which has no pages to go back to")

    def keep_all(self) -> None:
        """For a browser that is vb's own. In an attached one, `keep` follows the tabs that vb uses."""
        self.session.context.on("page", self.keep)
        for page in self.session.context.pages:
            self.keep(page)

    def keep(self, page) -> None:
        if page in self._lines:
            return

        async def open_it():
            return await page.context.new_cdp_session(page)
        task = self._lines[page] = asyncio.ensure_future(open_it())
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        page.on("close", self._closed)

    def _closed(self, page) -> None:
        # Gives nothing back: the driver would take the task for the listener's own, and report its
        # error to the next command.
        self._lines.pop(page, None)

    async def let_go(self) -> None:
        lines, self._lines = self._lines, {}
        for line in lines.values():
            with contextlib.suppress(Exception):
                await bounded((await bounded(line, "CDP session", 1)).detach(), "CDP session", 1)

    async def _answers(self, line, within_s: float) -> bool:
        """An error is an answer too. A tab that is just opening has no session yet: also silence."""
        async def ask():
            await (await line).send("Runtime.evaluate", {"expression": "1"})
        try:
            await bounded(ask(), "pulse", within_s)
        except TimeoutError:
            return False
        except Exception as exc:  # noqa: BLE001
            log.debug("pulse: %s", exc)
        return True

    def _asks(self, page):
        """The session to ask, or None if there is nothing to ask."""
        if page.is_closed() or page in self.session.crashed:
            return None
        self.keep(page)
        return self._lines.get(page)

    async def silence(self, page, within_s: float = AGAIN_S) -> str | None:
        """Why the page doesn't answer, or None if it does. It is left as it is: the script may be
        the site's own check."""
        line = self._asks(page)
        if line is None or await self._answers(line, within_s):
            return None
        watch = self.session.input_watch(page)
        return WAITS if watch and watch.open_for(math.inf, "page") else BUSY

    async def wake(self, page, within_s: float = BUSY_S) -> bool:
        """Before the tab leaves this page: end what keeps it from answering. False if that doesn't help.
        `did` says what it was."""
        self.did = None
        line = self._asks(page)
        if line is None or await self._answers(line, min(BUSY_S, within_s)):
            return True
        if not line.done():         # the tab is just opening
            return True
        # While a tab waits for a server Chrome passes nothing on to its page, though no script hangs.
        if await self._tell(line, "Page.stopLoading") and await self._answers(line, AGAIN_S):
            self.did = STOPPED
            return True
        log.warning("a script keeps the page busy for over %gs, and the tab is about to leave it: ending the script", BUSY_S)
        self.did = ENDED
        for _ in range(2):          # seldom, and nobody knows why, the first one changes nothing
            await self._tell(line, "Runtime.terminateExecution")
            if await self._answers(line, AGAIN_S):
                break
        else:
            self._how = _GOES_ON
            return False
        self._how = _ANEW
        await asyncio.sleep(PAUSE_S)
        return await self._answers(line, AGAIN_S)

    async def _tell(self, line, method: str) -> bool:
        try:
            await bounded(line.result().send(method), "pulse", AGAIN_S)
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("%s: %s", method, exc)
            return False

    async def leave(self, page, within_s: float = BUSY_S) -> bool:
        """`wake`, and the next answer says what it did."""
        works = await self.wake(page, within_s)
        if works and self.did and self.session.noticed is not None:
            self.session.noticed.add(self.did)
        return works

    async def get_away(self, url: str) -> bool:
        """`go` is about to leave the page for this address. True if it hangs for good and there is a new
        tab in its place."""
        s = self.session
        old = s.page
        self.did = None
        if _stays(old.url, url):
            if await self.silence(old, BUSY_S):
                raise Stayed(STAYS)
            return False
        if await self.leave(old):
            return False
        self.did = None         # `why_replaced` says it
        new = await bounded(s.context.new_page(), "new tab", 10)
        if old.viewport_size and old.viewport_size != new.viewport_size:
            await bounded(new.set_viewport_size(old.viewport_size), "new tab", 5)
        s.page, s.frame_ref = new, None
        await s.forget_input(old)
        with contextlib.suppress(Exception):
            await bounded(old.close(), "closing the tab", 5)
        log.warning("the page hangs again: its tab is replaced (closed: %s)", old.is_closed())
        if s.noticed is not None:
            s.noticed.add({"tab_replaced": self.why_replaced})
        return True

"""What happened in a session beside the thing that was asked for: a dialog, a new tab, a
download. The next answer brings it as `page_events`."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from .settle import bounded

log = logging.getLogger("vibatchium.noticed")

KEEP = 20
TAB_WAIT_S = 10.0


def short(text: str, n: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n] + "…"


class Noticed:
    def __init__(self, session) -> None:
        self.session = session
        self.accept_from = None         # the page whose next question gets a yes (`accept_dialog`)
        self._events: list = []         # an event, or for a tab a function that gives it when it is told
        self._coming: set[str] = set()  # tabs that a page has opened and that have no address yet
        self._came = asyncio.Event()
        self._new: list = []            # tabs of which vb doesn't know yet who has opened them
        self._cdp = None                # None: Chrome's own early sign for a tab isn't there
        self._tasks: set = set()

    def add(self, event) -> None:
        self._events = [*self._events, event][-KEEP:]

    def take(self) -> list[dict]:
        events, self._events = self._events, []
        return [e for e in (x() if callable(x) else x for x in events) if e]

    def take_over(self, before: Noticed) -> None:
        """After a relaunch: what nobody has heard yet."""
        self._events = [*before.take(), *self._events][-KEEP:]

    async def install(self) -> None:
        s = self.session
        s.context.on("dialog", self._dialog)
        s.context.on("page", self._tab)
        if s.mode != "launch":
            return
        try:
            cdp = s.file_guard or await s.context.browser.new_browser_cdp_session()
            cdp.on("Target.targetCreated", self._created)
            cdp.on("Target.targetDestroyed", self._destroyed)
            await cdp.send("Target.setDiscoverTargets", {"discover": True, "filter": [{"type": "page"}]})
            self._cdp = cdp
        except Exception as exc:  # noqa: BLE001
            log.warning("new tabs are noticed late: %s", exc)

    # ─── tabs ────────────────────────────────────────────────────────────

    def _created(self, event) -> None:
        """Chrome says so before the click ends. Playwright's own event comes as late as the first
        answer of the new page's server."""
        info = event["targetInfo"]
        if info.get("openerId") and not self.session.checking_login:    # vb's own tabs have none
            self._coming.add(info["targetId"])

    def _destroyed(self, event) -> None:
        self._arrived(event["targetId"])

    def _arrived(self, target: str) -> None:
        self._coming.discard(target)
        self._came.set()

    def _tab(self, page) -> None:
        if self.session.checking_login:
            return
        here = asyncio.Event()
        page.once("framenavigated", lambda *_: here.set())
        page.once("close", lambda *_: here.set())
        self._new.append(page)
        task = asyncio.ensure_future(self._follow(page, here))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _follow(self, page, here) -> None:
        """Which tab is it, did a page open it, and has it an address? Chrome answers these when
        the server of the new page has, or when the tab closes."""
        try:
            cdp = await page.context.new_cdp_session(page)
            info = (await cdp.send("Target.getTargetInfo"))["targetInfo"]
            await cdp.detach()
        except Exception as exc:  # noqa: BLE001 — closed at once, like that of a download
            log.debug("new tab: %s", exc)
            return
        finally:
            self._new.remove(page)
        if not info.get("openerId"):
            return
        self.add(lambda: self._told(page))
        if not page.url:
            await here.wait()
        self._arrived(info["targetId"])

    def _told(self, page) -> dict | None:
        if page.url:
            return {"new_tab": page.url, "active": self.session.page is page}
        return None if page.is_closed() else {
            "new_tab": "", "active": self.session.page is page, "still_loading": True}

    async def after_input(self) -> None:
        """If the input has opened a tab, wait until the session is on it and it has an address:
        what comes next would be about the old page otherwise."""
        if self._cdp is None:
            return
        end = time.monotonic() + TAB_WAIT_S
        while True:
            self._came.clear()
            try:        # one round trip: what Chrome said before is here after it
                await bounded(self._cdp.send("Browser.getVersion"), "browser", 2)
            except Exception:  # noqa: BLE001 — the browser is gone, or stuck: the next command says so
                return
            if not self._coming or (left := end - time.monotonic()) <= 0:
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._came.wait(), min(left, 1))
        if self._coming:
            self._coming.clear()        # it is told when it comes, but not waited for again
            if not any(callable(e) for e in self._events):
                self.add({"new_tab": "", "active": self.session.page in self._new, "still_loading": True})

    # ─── dialogs ─────────────────────────────────────────────────────────

    async def _dialog(self, dialog) -> None:
        """Answers every dialog: once vb listens, Playwright doesn't do it any more. Without a
        policy the answers are the ones that Playwright gave."""
        s, kind = self.session, dialog.type
        policy = s.dialog_policy
        ours = dialog.page is s.page        # in an attached Chrome the others are the user's own
        yes = policy.get("action", "accept" if kind == "beforeunload" else "dismiss") == "accept"
        if not yes and kind != "alert" and self.accept_from is not None and dialog.page is self.accept_from:
            yes, self.accept_from = True, None
        try:
            if yes:
                await (dialog.accept(policy["text"]) if policy.get("text") is not None else dialog.accept())
            else:
                await dialog.dismiss()
        except Exception as exc:  # noqa: BLE001 — the tab closed, or the user was faster
            log.debug("dialog: %s", exc)
        if (s.mode == "launch" or ours) and not (kind == "beforeunload" and yes):
            self.add({"dialog": kind, "message": short(dialog.message),
                      "answered": "OK" if kind == "alert" else "yes" if yes else "no"})

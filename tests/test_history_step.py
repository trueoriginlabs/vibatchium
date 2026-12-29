"""0.25.1: which of the things that Chrome says ends a step back, and how. Chrome is made up here: these
moments are hard to hit in a real one (see test_back_forward.py for that)."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from vibatchium.daemon import history

MAIN, LOAD = "main", "load"
TO_ONE = {"frameId": MAIN, "loaderId": LOAD, "url": "http://x/one", "navigationType": "historyDifferentDocument"}
HERE = {"frame": {"id": MAIN, "loaderId": LOAD, "url": "http://x/one"}}
ANSWER = {"requestId": LOAD, "response": {"status": 200}}


class _Chrome:
    """The tab and its session. `says` are the events after the command, each after some seconds;
    those at 0 come before its answer. `moved`: does Chrome's list say that the tab is there, after vb has
    stopped the step? `before` is the address of the page that is left."""
    frames = ()
    stopped = False

    def __init__(self, *says, moved=True, hides=0, before="http://x/two"):
        self.says, self.moved, self.hides, self.before = says, moved, hides, before
        self.context, self.pages, self.at, self.hears, self.said = self, [self], 1, {}, []

    async def new_cdp_session(self, _page):
        return self

    def on(self, name, handler):
        self.hears[name] = handler

    def remove_listener(self, *_):
        pass

    async def detach(self):
        pass

    def _say(self, name, event):
        self.said.append(name)
        self.hears[name](event)

    async def send(self, method, params=None):
        if method == "Target.getTargetInfo":
            return {"targetInfo": {"targetId": MAIN}}
        if method == "Page.getNavigationHistory":
            if self.at != 1 and self.hides:
                self.hides -= 1
                raise RuntimeError("Protocol error: Not attached to an active page")
            return {"currentIndex": self.at, "entries": [{"id": 7, "url": "http://x/one"}, {"id": 8, "url": self.before}]}
        if method == "Page.navigateToHistoryEntry":
            self.at = 0
            for after, name, event in self.says:
                if after:
                    asyncio.get_running_loop().call_later(after, self._say, name, event)
                else:
                    self._say(name, event)
        if method == "Page.stopLoading":
            self.stopped = True
            self.at = 0 if self.moved else 1
        return {}

    async def back(self, timeout_s=1.0):
        return await history.step(self, -1, timeout_s)


async def test_the_announcement_of_something_else_is_not_the_steps():
    """An ad that begins to load in the same moment, and says so later."""
    ad = {"frameId": "ad", "loaderId": "ad", "url": "http://ad/", "navigationType": "differentDocument"}
    own = {**TO_ONE, "frameId": "own", "url": "http://x/child"}
    chrome = _Chrome((0, history.STARTED, own), (0, history.STARTED, ad), (0.1, history.ANSWERED, {**ANSWER, "requestId": "ad"}),
                     (0.1, history.SHOWN, {"frame": {"id": "ad", "loaderId": "ad"}}),
                     (0.4, history.SHOWN, {"frame": {"id": "own", "loaderId": LOAD}}))
    assert await chrome.back() is None and len(chrome.said) == 5


async def test_what_the_page_that_is_left_does_is_not_the_step():
    """It writes its state, also if the step is one within the page, and shows a page of its own."""
    within = {**TO_ONE, "navigationType": "historySameDocument"}
    chrome = _Chrome((0, history.STARTED, within), (0.1, history.WITHIN, {"frameId": MAIN, "url": "http://x/two", "navigationType": "historyApi"}),
                     (0.3, history.WITHIN, {"frameId": MAIN, "url": "http://x/one", "navigationType": "fragment"}))
    assert await chrome.back() is None and len(chrome.said) == 3
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0.1, history.SHOWN, {"frame": {"id": MAIN, "loaderId": "another"}}),
                     (0.3, history.ANSWERED, ANSWER), (0.3, history.SHOWN, HERE))
    assert await chrome.back() == 200


async def test_the_error_comes_when_chromes_error_page_is_there():
    failed = {"requestId": LOAD, "errorText": "net::ERR_EMPTY_RESPONSE", "canceled": False}
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0.1, history.FAILED, failed), (0.4, history.SHOWN, HERE))
    with pytest.raises(RuntimeError, match="ERR_EMPTY_RESPONSE"):
        await chrome.back()
    assert chrome.said[-1] == history.SHOWN


async def test_and_soon_if_chrome_never_shows_one(monkeypatch):
    monkeypatch.setattr(history, "ERROR_PAGE_S", 0.2)
    failed = {"requestId": LOAD, "errorText": "net::ERR_EMPTY_RESPONSE", "canceled": False}
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="ERR_EMPTY_RESPONSE"):
        await _Chrome((0, history.STARTED, TO_ONE), (0, history.FAILED, failed)).back(20)
    assert time.monotonic() - began < 3


@pytest.mark.parametrize("moved, error, says", [
    (True, RuntimeError, "may be incomplete"), (False, history.Stayed, "still on that page")])
async def test_after_the_stop_chromes_own_list_says_where_the_tab_is(moved, error, says):
    """The other page can come in the same moment."""
    with pytest.raises(error, match=says):
        await _Chrome((0, history.STARTED, TO_ONE), moved=moved).back(0.2)


async def test_a_page_whose_server_has_answered_is_not_stopped(monkeypatch):
    monkeypatch.setattr(history, "COMING_S", 0.5)
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0.1, history.ANSWERED, ANSWER), (0.4, history.SHOWN, HERE))
    assert await chrome.back(0.2) == 200 and not chrome.stopped
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0.1, history.ANSWERED, ANSWER))
    with pytest.raises(RuntimeError, match="may still move"):
        await chrome.back(0.2)
    assert not chrome.stopped


async def test_a_page_of_a_restored_tab():
    """After a restart Chrome calls the steps to the pages from before otherwise."""
    ad = {"frameId": "ad", "loaderId": "ad", "url": "http://ad/", "navigationType": "differentDocument"}
    own = {**TO_ONE, "frameId": "own", "url": "http://x/child", "navigationType": "restore"}
    chrome = _Chrome((0, history.STARTED, own), (0, history.STARTED, ad), (0.1, history.SHOWN, {"frame": {"id": "ad", "loaderId": "ad"}}),
                     (0.3, history.SHOWN, {"frame": {"id": "own", "loaderId": LOAD}}))
    assert await chrome.back() is None and len(chrome.said) == 4


async def test_if_the_page_and_an_iframe_move_the_page_counts():
    iframe = {**TO_ONE, "frameId": "own", "loaderId": "other", "url": "http://x/child"}
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0, history.STARTED, iframe),
                     (0.1, history.SHOWN, {"frame": {"id": "own", "loaderId": "other"}}),
                     (0.3, history.ANSWERED, ANSWER), (0.3, history.SHOWN, HERE))
    assert await chrome.back() == 200


def _asked(method="GET"):
    return {"requestId": LOAD, "loaderId": LOAD, "frameId": MAIN, "type": "Document", "request": {"method": method}}


async def test_a_chrome_that_announces_nothing():
    """Before 134. If the address stays the same it seems to be an iframe, until the page is asked for."""
    shown = SimpleNamespace(parent_frame=True, url="http://x/child")
    chrome = _Chrome((0.1, "framenavigated", shown), before="http://x/one")
    assert await chrome.back() is None
    chrome = _Chrome((0.1, history.ASKED, _asked()), (0.2, "framenavigated", shown), (0.3, history.ANSWERED, ANSWER),
                     (0.4, history.SHOWN, HERE), before="http://x/one")
    assert await chrome.back() == 200
    chrome = _Chrome((0.1, "framenavigated", shown), (0.3, history.SHOWN, HERE))     # an ad: the address changes
    assert await chrome.back() is None and len(chrome.said) == 2


@pytest.mark.parametrize("method, says", [("POST", "answer to a form"), ("GET", "ERR_FAILED")])
async def test_a_form_that_the_driver_has_stopped(method, says):
    """See FORMS in driver_guard.cjs. A rule that aborts a page gives the same error."""
    failed = {"requestId": LOAD, "errorText": "net::ERR_FAILED", "canceled": False}
    with pytest.raises(RuntimeError, match=says):
        await _Chrome((0, history.STARTED, TO_ONE), (0, history.ASKED, _asked(method)), (0, history.FAILED, failed),
                      (0.1, history.SHOWN, HERE)).back()


async def test_a_tab_that_is_changing_pages_has_not_stayed():
    chrome = _Chrome((0, history.STARTED, TO_ONE), (0.1, history.STOPPED, {"frameId": MAIN}),
                     (0.3, history.ANSWERED, ANSWER), (0.3, history.SHOWN, HERE), hides=1)
    assert await chrome.back() == 200


@pytest.mark.parametrize("refusals, says, error", [
    (2, "Not attached to an active page", None),
    (10**6, "Not attached to an active page", "still changing pages"),
    (1, "another reason", "another reason"),
])
async def test_chromes_list_of_pages_is_asked_again(monkeypatch, refusals, says, error):
    monkeypatch.setattr(history, "CHANGING_S", 0.3)
    asked = []

    class Session:
        async def send(self, method, params):
            asked.append(method)
            if len(asked) <= refusals:
                raise RuntimeError(says)
            return {"currentIndex": 1, "entries": ["a", "b"]}
    tab = history._Tab(None)
    tab._cdp = Session()
    if error:
        with pytest.raises(RuntimeError, match=error):
            await tab.history()
        assert len(asked) == 1 if says == error else len(asked) > 3
    else:
        assert await tab.history() == (1, ["a", "b"]) and len(asked) == 3

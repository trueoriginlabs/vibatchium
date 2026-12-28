"""Captcha gate: input verbs don't fight a visible captcha challenge.

Before the gate, `vb click` under an open reCAPTCHA challenge retried for the
full 30 s timeout, re-scrolling the page on every attempt, even
while a person was solving it in a `vb login` window.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from vibatchium.daemon.browser import CrashedTabs
from tests.local_site import NO_INPUTS
from vibatchium.client import DaemonError, call
from vibatchium.daemon import captcha_gate
from vibatchium.daemon.server import Daemon


# ─── live daemon (headless: no human window) ────────────────────────────


def test_click_under_open_challenge_fails_fast(local_server):
    call("go", {"url": f"{local_server}/captcha_challenge.html"})
    t0 = time.monotonic()
    with pytest.raises(DaemonError) as ei:
        call("click", {"target": "#go"})
    assert time.monotonic() - t0 < 5, "the gate must refuse, not retry for 30s"
    msg = str(ei.value)
    assert "recaptcha captcha challenge is showing" in msg
    assert "vb show" in msg
    assert call("text", {"target": "#out"})["text"] == ""


def test_reads_still_work_under_open_challenge(local_server):
    call("go", {"url": f"{local_server}/captcha_challenge.html"})
    assert call("title")["title"] == "Captcha challenge fixture"


def test_closed_challenge_does_not_gate(local_server):
    call("go", {"url": f"{local_server}/captcha_closed.html"})
    call("click", {"target": "#go"})
    assert "clicked" in call("text", {"target": "#out"})["text"]


def test_cloudflare_fronted_page_with_a_wall_title_is_not_gated(local_server):
    call("go", {"url": f"{local_server}/captcha_cf_ordinary.html"})
    call("click", {"target": "#go"})
    assert "clicked" in call("text", {"target": "#out"})["text"]


def test_cloudflare_challenge_page_is_refused_after_the_grace(local_server):
    call("go", {"url": f"{local_server}/captcha_cf_challenge.html"})
    t0 = time.monotonic()
    with pytest.raises(DaemonError, match="cloudflare challenge is still showing"):
        call("click", {"target": "#go"})
    assert time.monotonic() - t0 < captcha_gate.HEADLESS_GRACE_S + 8


# ─── the gate itself (fake page, no browser) ────────────────────────────

HANG = object()


class _Page:
    """Each evaluate pops the next verdict: a provider name, None (clear), a
    raw probe dict, an Exception (raised), or HANG (never answers)."""

    def __init__(self, verdicts):
        self.verdicts = list(verdicts)
        self.evals = 0
        self.fronted = False
        self.closed = False

    async def evaluate(self, _js):
        self.evals += 1
        v = self.verdicts.pop(0) if self.verdicts else None
        if v is HANG:
            await asyncio.Event().wait()
        if isinstance(v, Exception):
            raise v
        return v if isinstance(v, dict) else {"kind": v, "title": "a form"}

    async def bring_to_front(self):
        self.fronted = True

    def is_closed(self):
        return self.closed


def _entry(page, *, headless=False):
    context = SimpleNamespace(pages=[page])
    return SimpleNamespace(session=SimpleNamespace(page=page, headless=headless, context=context, crashed=CrashedTabs(), **NO_INPUTS),
                           profile_dir=None, name="s", lock=asyncio.Lock(),
                           inflight=0, frozen=False, freeze_pids=[], unheard=None, page_is_lost=lambda: None)


async def _run(entry, cmd="click"):
    async with captcha_gate.locked(entry, cmd, "s") as waited:
        assert entry.lock.locked()
        return waited


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(captcha_gate, "POLL_S", 0.01)
    monkeypatch.setattr(captcha_gate, "HEADLESS_GRACE_S", 0.2)


@pytest.fixture
def human_daemon(fast, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_DEFAULT_HEADED", "1")


def test_human_window_waits_with_the_lock_released(human_daemon):
    async def main():
        page = _Page(["recaptcha"] * 20 + [None])
        entry = _entry(page)
        task = asyncio.create_task(_run(entry))
        await asyncio.sleep(0.05)
        # A read (screenshot/title) gets the lock while the click waits.
        assert not task.done()
        async with entry.lock:
            assert entry.inflight == 1, "the freezer must keep off"
        out = await task
        assert out["kind"] == "recaptcha" and out["waited_s"] >= 0
        assert page.fronted and not entry.lock.locked() and entry.inflight == 0
    asyncio.run(main())


def test_human_window_gives_up_after_budget(human_daemon, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_CAPTCHA_WAIT_S", "0.05")
    entry = _entry(_Page(["hcaptcha"] * 1000))
    with pytest.raises(captcha_gate.CaptchaPending, match="still showing"):
        asyncio.run(_run(entry, "fill"))
    assert not entry.lock.locked() and entry.inflight == 0


def test_challenge_back_after_relock_is_waited_out_again(human_daemon):
    # Clear while waiting, showing again when re-checked under the lock.
    page = _Page(["recaptcha", None, "recaptcha", None, None])
    out = asyncio.run(_run(_entry(page)))
    assert out["kind"] == "recaptcha" and page.verdicts == []


def test_navigation_mid_wait_is_not_taken_for_cleared(human_daemon):
    page = _Page(["recaptcha", RuntimeError("Execution context was destroyed"),
                  "recaptcha", None, None])
    asyncio.run(_run(_entry(page)))
    assert page.verdicts == [], "an error mid-wait must not end the wait"


def test_closed_page_mid_wait_lets_the_verb_report_it(human_daemon):
    page = _Page(["recaptcha"] * 1000)
    page.closed = True
    asyncio.run(_run(_entry(page)))  # no CaptchaPending: the verb runs


def test_hung_page_does_not_wedge_the_session(fast, monkeypatch):
    monkeypatch.setattr(captcha_gate, "PROBE_TIMEOUT_S", 0.05)
    entry = _entry(_Page([HANG]), headless=True)
    t0 = time.monotonic()
    assert asyncio.run(_run(entry)) is None  # the verb's own timeout applies
    assert time.monotonic() - t0 < 1


def test_headless_refuses_a_grid_at_once(fast):
    entry = _entry(_Page(["recaptcha"] * 10), headless=True)
    with pytest.raises(captcha_gate.CaptchaPending, match="vb show"):
        asyncio.run(_run(entry))
    assert entry.session.page.evals == 1 and not entry.lock.locked()


def test_headless_headed_session_in_show_daemon_is_not_a_human_window(human_daemon):
    with pytest.raises(captcha_gate.CaptchaPending, match="vb show"):
        asyncio.run(_run(_entry(_Page(["recaptcha"]), headless=True)))


def test_headless_waits_out_a_self_clearing_interstitial(fast):
    page = _Page(["datadome", "datadome", None])
    out = asyncio.run(_run(_entry(page, headless=True)))
    assert out["kind"] == "datadome"


def test_headless_interstitial_that_stays_is_refused(fast):
    with pytest.raises(captcha_gate.CaptchaPending, match="still showing.*vb show"):
        asyncio.run(_run(_entry(_Page(["datadome"] * 1000), headless=True)))


def test_headless_raw_pointer_input_is_not_gated(fast):
    page = _Page(["recaptcha"] * 10)
    assert asyncio.run(_run(_entry(page, headless=True), "mouse")) is None
    assert page.evals == 0


def test_raw_pointer_input_waits_for_the_human(human_daemon):
    out = asyncio.run(_run(_entry(_Page(["recaptcha", None, None])), "mouse"))
    assert out["kind"] == "recaptcha"


def test_wall_title_alone_is_not_a_challenge(fast):
    bare = {"kind": None, "title": "Just a moment...", "cf": False, "px": False}
    assert asyncio.run(_run(_entry(_Page([bare]), headless=True))) is None
    cf = {"kind": None, "title": "Just a moment...", "cf": True, "px": False}
    with pytest.raises(captcha_gate.CaptchaPending, match="cloudflare"):
        asyncio.run(_run(_entry(_Page([cf] * 1000), headless=True)))


def test_reads_and_kill_switch_skip_the_gate(human_daemon, monkeypatch):
    page = _Page(["recaptcha"] * 10)
    assert asyncio.run(_run(_entry(page), "text")) is None
    monkeypatch.setenv("VIBATCHIUM_CAPTCHA_GATE", "0")
    assert asyncio.run(_run(_entry(page), "click")) is None
    assert page.evals == 0


@pytest.mark.parametrize("self_heal", ["1", "0"])
def test_daemon_runs_the_verb_after_the_wait(human_daemon, monkeypatch, self_heal):
    monkeypatch.setenv("VIBATCHIUM_SELF_HEAL", self_heal)
    page = _Page(["recaptcha", "recaptcha", None, None])
    ran = []

    async def click(_d, args):
        ran.append(page.verdicts == [])  # only once the challenge is gone
        return {"clicked": args["target"]}

    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    d = Daemon()
    d._handlers["click"] = click
    out = asyncio.run(d._run_session_verb_with_recovery(
        "click", {"target": "#go"}, _entry(page), "s"))
    assert ran == [True]
    assert out["clicked"] == "#go" and out["captcha_waited"]["kind"] == "recaptcha"

"""Captcha gate — input verbs pause for a human instead of fighting a challenge.

A visible captcha challenge (the reCAPTCHA image grid, an hCaptcha challenge,
Arkose, a DataDome captcha, a Cloudflare/PerimeterX interstitial) covers the
page. A click under it fails Playwright's hit test, and Playwright retries for
the whole timeout, re-scrolling the target into view on every attempt: about
60 scroll-jumps per click over 30 s, on a page a human may be trying to solve.
That jitter is a bot tell, and every click fails anyway.

So input verbs take the session lock through :func:`locked`, which checks
first. When a challenge is showing:

* in a ``vb show`` / ``vb login`` daemon (a real window, a human at it) the
  verb waits, touching nothing, until the challenge is gone, then runs. The
  wait happens with ``entry.lock`` RELEASED, so reads (``screenshot``,
  ``title``…) keep working and a second queued verb waits its own budget
  rather than the first one's plus its own. The wait is bounded by
  ``VIBATCHIUM_CAPTCHA_WAIT_S`` (default 75 s: with a verb's own 30 s timeout
  that stays under the client's 120 s socket timeout, so a verb never runs
  after its caller gave up); past it the verb fails with ``CaptchaPending``
  and the caller re-issues once the human is done;
* anywhere else (headless, no human) the verb fails with ``CaptchaPending``
  and the ``vb show`` hand-off command — after a short grace for the
  interstitials that usually clear by themselves (Cloudflare, DataDome).
  Raw coordinate input (``mouse``, ``vision_click``) is not gated there: it
  has no actionability retry to jitter, and with no human to collide with it
  may be the agent's own way through (a Turnstile checkbox).

An unticked reCAPTCHA/hCaptcha checkbox does NOT trip the gate: it covers
nothing, and many forms put it last. ``VIBATCHIUM_CAPTCHA_GATE=0`` turns the
gate off.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time

from . import backends as _backends
from . import caller as _caller
from . import freeze as _freeze

log = logging.getLogger("vibatchium.captcha_gate")

# Verbs that put input into the page (or move it). Reads, navigation and
# session management are not gated.
GATED_VERBS = frozenset({
    "act", "click", "dblclick", "fill", "type", "keys", "press", "hover",
    "focus", "check", "uncheck", "select", "upload", "mouse", "scroll",
    "vision_click", "vision_type", "dismiss_banners",
})
# Raw coordinate input: gated only where a human is solving (see module doc).
RAW_POINTER_VERBS = frozenset({"mouse", "vision_click"})
# Interstitials that usually clear on their own within a few seconds.
SELF_CLEARING = frozenset({"cloudflare", "datadome"})

POLL_S = 1.0
# page.evaluate has no timeout of its own: on a renderer whose main thread is
# busy it blocks indefinitely, where the verb itself would time out.
PROBE_TIMEOUT_S = 5.0
HEADLESS_GRACE_S = 10.0
DEFAULT_WAIT_S = 75.0

# Challenge iframes, by provider. Each is a CHALLENGE frame (the part that
# covers the page), not the inline checkbox anchor. `cf` / `px` mark a real
# Cloudflare / PerimeterX challenge page, so a wall title alone ("Just a
# moment…" is also an ordinary phrase) doesn't count.
_DETECT_JS = r"""
() => {
  const SEL = [
    ['recaptcha', 'iframe[src*="/recaptcha/api2/bframe"], iframe[src*="/recaptcha/enterprise/bframe"]'],
    ['hcaptcha', 'iframe[src*="hcaptcha.com"][src*="frame=challenge"]'],
    ['arkose', 'iframe[src*="arkoselabs.com"], iframe[src*="funcaptcha.com"]'],
    ['datadome', 'iframe[src*="captcha-delivery.com"]'],
  ];
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 50 || r.height < 50) return false;
    // reCAPTCHA parks a closed challenge at top:-10000px, visibility:hidden.
    if (r.bottom <= 0 || r.right <= 0) return false;
    if (r.top >= innerHeight || r.left >= innerWidth) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    for (let a = el; a && a.nodeType === 1; a = a.parentElement) {
      if (parseFloat(getComputedStyle(a).opacity) === 0) return false;
    }
    return true;
  };
  let kind = null;
  for (const [k, sel] of SEL) {
    for (const f of document.querySelectorAll(sel)) {
      if (shown(f)) { kind = k; break; }
    }
    if (kind) break;
  }
  const has = (sel) => !!document.querySelector(sel);
  return {
    kind,
    title: document.title,
    // /orchestrate/ is the challenge page's own script; an ordinary
    // Cloudflare-fronted page loads only challenge-platform/scripts/jsd.
    cf: has('script[src*="/cdn-cgi/challenge-platform/"][src*="/orchestrate/"], #challenge-form, #challenge-stage'),
    px: has('#px-captcha, script[src*="px-cdn.net"], script[src*="px-cloud.net"], iframe[src*="px-cdn.net"]'),
  };
}
"""


class CaptchaPending(RuntimeError):
    """A captcha challenge is up and no human cleared it in time."""


def enabled() -> bool:
    return os.environ.get("VIBATCHIUM_CAPTCHA_GATE", "1").lower() not in (
        "0", "false", "no", "off")


def wait_budget_s() -> float:
    try:
        return max(0.0, float(os.environ.get("VIBATCHIUM_CAPTCHA_WAIT_S",
                                             DEFAULT_WAIT_S)))
    except ValueError:
        return DEFAULT_WAIT_S


def human_window(entry) -> bool:
    """True when the session is a real window someone can solve in: a headed
    session in a `vb show` / `vb login` daemon. (A headed session on an
    ordinary daemon renders off-screen, so nobody can see the challenge.)"""
    sess = getattr(entry, "session", None)
    return (getattr(sess, "headless", True) is False
            and os.environ.get("VIBATCHIUM_DEFAULT_HEADED") == "1")


def _page(entry):
    return getattr(getattr(entry, "session", None), "page", None)


def count(args: dict, began: float) -> None:
    """What a silent page has cost before the command itself belongs to the command's time limit."""
    if (ms := int((time.monotonic() - began) * 1000)) > 200:
        args["_spent_ms"] = args.get("_spent_ms", 0) + ms


async def probe(page, within_s: float = PROBE_TIMEOUT_S) -> tuple[str | None, Exception | None]:
    """``(provider, None)`` for a visible challenge on ``page``, ``(None,
    None)`` for none, ``(None, exc)`` when the page gave no verdict (it is
    navigating, crashed, or too busy to answer in time)."""
    if page is None:
        return None, None
    try:
        r = await asyncio.wait_for(page.evaluate(_DETECT_JS), within_s)
    except Exception as exc:  # noqa: BLE001 — incl. TimeoutError
        return None, exc
    r = r if isinstance(r, dict) else {}
    if r.get("kind"):
        return r["kind"], None
    # DataDome's "you've been blocked" page is a hard block; its solvable form
    # is the captcha-delivery iframe, matched above.
    wall = _backends.is_walled(r.get("title") or "", None)
    if (wall == "cloudflare" and r.get("cf")) or (wall == "perimeterx" and r.get("px")):
        return wall, None
    return None, None


def _applies(entry, cmd: str) -> bool:
    if cmd not in GATED_VERBS or not enabled():
        return False
    return cmd not in RAW_POINTER_VERBS or human_window(entry)


def _handoff(name: str, prof: str) -> str:
    return (f"open it in a real window for a human: `vb session close {name} && "
            f"vb show {prof} --url <this page>` (close it with `vb show --close "
            f"{prof}`)")


async def _wait(entry, cmd: str, name: str, kind: str, t0: float,
                first: bool) -> None:
    """Wait, WITHOUT ``entry.lock``, for the challenge to go. Returns when it
    is gone (or the page can no longer say: the verb then runs and reports
    what it finds); raises CaptchaPending when the verb must not run."""
    human = human_window(entry)
    prof = getattr(getattr(entry, "profile_dir", None), "name", None) or name
    if not human and kind not in SELF_CLEARING:
        log.warning("captcha-gate refused %s session=%s kind=%s (no human window)",
                    cmd, name, kind)
        raise CaptchaPending(
            f"{kind} captcha challenge is showing — `{cmd}` was not run (it "
            f"would only fight the challenge overlay). {_handoff(name, prof)}.")
    budget = wait_budget_s() if human else HEADLESS_GRACE_S
    if first:  # not a re-check after the lock was re-taken
        log.warning("captcha-gate: %s challenge on session=%s — %s paused, waiting "
                    "up to %.0fs%s", kind, name, cmd, budget,
                    " for a human to solve it" if human else " for it to clear")
        if human:
            with contextlib.suppress(Exception):
                await _page(entry).bring_to_front()
    from .browser import is_crash_error
    # Keep the idle-freezer off the renderer while the lock is released.
    entry.inflight += 1
    try:
        while time.monotonic() - t0 < budget:
            await asyncio.sleep(POLL_S)
            _caller.stop_if_gone(cmd)
            page = _page(entry)
            if page is None or page.is_closed():
                return
            now, err = await probe(page)
            if err is None and now is None:
                log.info("captcha-gate: challenge cleared on session=%s after "
                         "%.1fs — running %s", name, time.monotonic() - t0, cmd)
                return
            if err is not None and (isinstance(err, TimeoutError)
                                    or is_crash_error(err)):
                return  # hung or crashed: the verb's own timeout / self-heal
            # A challenge, or a navigation in flight: keep waiting.
    finally:
        entry.inflight -= 1
    if human:
        raise CaptchaPending(
            f"{kind} captcha challenge is still showing after {budget:.0f}s — "
            f"`{cmd}` was not run. Solve it in the open window, then re-issue "
            f"the command.")
    raise CaptchaPending(
        f"{kind} challenge is still showing after {budget:.0f}s — `{cmd}` was "
        f"not run. {_handoff(name, prof)}.")


@contextlib.asynccontextmanager
async def locked(entry, cmd: str, name: str, args: dict | None = None):
    """Hold ``entry.lock`` for a session verb, with the session thawed and,
    for an input verb, no captcha challenge showing. Yields None, or
    ``{"kind", "waited_s"}`` when the verb waited one out."""
    gated = _applies(entry, cmd)
    args = {} if args is None else args
    limit_s = int(args.get("timeout_ms") or 0) / 1000
    within_s = min(PROBE_TIMEOUT_S, limit_s / 2) if limit_s else PROBE_TIMEOUT_S
    t0 = kind = None
    while True:
        await entry.lock.acquire()
        try:
            _caller.stop_if_gone(cmd)       # it may have waited long for its turn
            # 0.16.0: a parked (idle-frozen) session thaws before its verb
            # runs — under the lock, so the freezer can't re-apply mid-verb.
            await _freeze.lift(entry)
            now = None
            if gated:
                began = time.monotonic()
                now, err = await probe(_page(entry), within_s)
                if isinstance(err, TimeoutError):
                    count(args, began)
        except BaseException:
            entry.lock.release()
            raise
        if now is None:
            break
        entry.lock.release()
        first = t0 is None
        if first:
            t0, kind = time.monotonic(), now
        await _wait(entry, cmd, name, now, t0, first)
    try:
        yield (None if t0 is None
               else {"kind": kind, "waited_s": round(time.monotonic() - t0, 1)})
    finally:
        entry.lock.release()


def annotate(result, waited):
    """Add ``captcha_waited`` to a verb's result when it waited one out."""
    if waited and isinstance(result, dict):
        result.setdefault("captcha_waited", waited)
    return result

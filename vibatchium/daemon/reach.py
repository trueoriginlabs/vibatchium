"""Does the mouse reach an iframe of another site?

Until such an iframe has been drawn for the first time, Chrome gives the mouse to the page around
it: a click is lost, and nobody says so. On a page that is slow to draw this can last for seconds,
long after the button in the iframe can be found.

So move there first. As long as a page around hears that move, and hears it on the iframe, the
press would be lost too: wait, and move again. Once the iframe is drawn, the pages around it hear
nothing of the mouse in it. If that can't be found out, because a page is busy or keeps the event
from us, the click goes ahead.

The target itself shouldn't notice: a button can move or be disabled while the mouse is on it. So the
places beside it come first, and if the iframe has the mouse already, nothing moves at all. That also
leaves a menu open that is there only as long as the mouse is on it. A target that fills its iframe has
no place beside it, and does notice: Chrome doesn't tell an iframe that vb's mouse has left it. So the
click follows at once then."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from . import caller as _caller
from .settle import INPUT_TIMEOUT_S, bounded

log = logging.getLogger("vibatchium.reach")

_AGAIN_S = 0.03
_ASK_S = 1.0            # for a page that may be busy
_MOVE_S = 2.0           # `mouse move` has done its work anyway
_BESIDE_S = 1.0         # then the target itself: Playwright makes sure that nothing else is over it

# Both count moves, in our own world, where the page can't see it, and return the function to end it.
# Those that this frame hears:
_HEAR_JS = """() => {
  let n = 0;
  const hear = e => { if (e.isTrusted) n++; }, kinds = ['pointermove', 'mousemove'];
  for (const kind of kinds) addEventListener(kind, hear, true);
  return () => { for (const kind of kinds) removeEventListener(kind, hear, true); return n; };
}"""
# Those that it hears although they are in an iframe in it. Its border and padding are this page's own.
_HEAR_INSTEAD_JS = """() => {
  let n = 0;
  const hear = e => {
    const el = e.composedPath()[0];
    if (!e.isTrusted || !/^i?frame$/i.test(el.tagName)) return;
    const css = getComputedStyle(el), side = name => parseFloat(css['padding' + name]) || 0;
    if (e.offsetX >= side('Left') && e.offsetX < el.clientWidth - side('Right')
      && e.offsetY >= side('Top') && e.offsetY < el.clientHeight - side('Bottom')) n++;
  };
  const kinds = ['pointermove', 'mousemove'];
  for (const kind of kinds) addEventListener(kind, hear, true);
  return () => { for (const kind of kinds) removeEventListener(kind, hear, true); return n; };
}"""

# Is this frame in, or is it, an iframe of another site: is there a page around it that we may not look into?
# Not if it has the mouse: then it gets the next move too. (Without a doctype, `:hover` alone means links only.)
ACROSS_JS = """const across = () => {
    if (document.documentElement.matches(':is(:hover)')) return false;
    try { for (let w = window; w !== w.parent; w = w.parent) w.parent.document; return false; }
    catch { return true; }
  };"""

# Where the target is, and places in its frame that aren't on it nor in a further iframe: the corners, then close
# by. Those where nothing is that one can click come first.
_BESIDE_JS = """(el, scroll) => {
  if (scroll) el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  const w = document.documentElement.clientWidth || innerWidth, h = innerHeight, r = el.getBoundingClientRect();
  const mx = r.left + r.width / 2, my = r.top + r.height / 2, quiet = [], others = [];
  for (const [x, y] of [[3, 3], [w - 4, 3], [3, h - 4], [w - 4, h - 4],
                        [r.left - 4, my], [r.right + 4, my], [mx, r.top - 4], [mx, r.bottom + 4]]) {
    const hit = x >= 0 && y >= 0 && x < w && y < h && document.elementFromPoint(x, y);
    if (!hit || el.contains(hit) || /^i?frame$/i.test(hit.tagName) || hit.closest('label')?.control === el) continue;
    (hit.closest('a, button, input, select, textarea, label, [role], [onclick]') ? others : quiet).push([x, y]);
  }
  return {at: [r.left, r.top], places: [...quiet, ...others]};
}"""

# Is an iframe of another site at this point, or one that may have such a one in it?
_FRAME_AT_JS = """([x, y]) => {
  let el = document.elementFromPoint(x, y), inner;
  while (el && el.shadowRoot && (inner = el.shadowRoot.elementFromPoint(x, y)) && inner !== el) el = inner;
  return !!el && /^i?frame$/i.test(el.tagName) && (!el.contentDocument || !!el.contentDocument.querySelector('iframe, frame'));
}"""


def not_drawn(what: str, limit_ms: int) -> TimeoutError:
    return TimeoutError(f"{what} timed out after {limit_ms}ms: nothing was done. The target is in an iframe that the "
                        f"browser hasn't drawn yet, so the iframe doesn't get the mouse")


async def _listen(where, js: str):
    with contextlib.suppress(Exception):        # busy, or loading another page
        return await bounded(where.evaluate_handle(js), "listening", _ASK_S)


async def _heard(ear) -> int:
    if ear is not None:
        with contextlib.suppress(Exception):
            return await bounded(ear.evaluate("stop => stop()"), "listening", _ASK_S)
    return 0


async def _one_move(page, move, deaf: set, own) -> tuple[bool, bool]:
    """Who heard it: the target's own frame, and a page around in its place?"""
    around = [f for f in page.frames if f.child_frames and f not in deaf]
    ears = await asyncio.gather(*(_listen(f, _HEAR_INSTEAD_JS) for f in around),
                                *([_listen(own, _HEAR_JS)] if own else []))
    deaf.update(f for f, ear in zip(around, ears, strict=False) if ear is None)
    counts = []
    try:
        await move()
    finally:
        counts = await asyncio.gather(*map(_heard, ears))
    return bool(own and counts[-1]), any(counts[:len(around)])


async def reached(page, move, what: str, end: float, own=None) -> bool:
    """Move until the mouse gets where it should, or until that can't be found out. False: at ``end``
    a page around still has it. ``own``: a locator of the target, whose frame should hear it."""
    silent, deaf = 0, set()
    while True:
        heard, instead = await _one_move(page, move, deaf, own)
        if heard:
            return True
        silent = 0 if instead else silent + 1
        if silent == 2:         # one alone may have come too early for everybody
            return True
        _caller.stop_if_gone(what)
        if time.monotonic() >= end:
            return not instead
        await asyncio.sleep(_AGAIN_S if instead else 0)


async def _reached_beside(page, loc, what: str, end: float) -> bool:
    """The same without touching the target. False: it couldn't be found out like that."""
    end, deaf = min(end, time.monotonic() + _BESIDE_S), set()
    for scrolled in (False, True):
        # Scrolled if perhaps all of it was outside of the window.
        seen = await bounded(loc.evaluate(_BESIDE_JS, scrolled, timeout=1000), "listening", _ASK_S)
        box = await loc.bounding_box(timeout=1000)
        if not box:
            return False
        left, top = seen["at"]
        places = [(box["x"] + x - left, box["y"] + y - top) for x, y in seen["places"]]
        while places:
            still = []          # where a page around has the mouse in place of the iframe
            for x, y in places:
                heard, instead = await _one_move(page, _to(page, x, y, what), deaf, loc)
                if heard:
                    return True
                _caller.stop_if_gone(what)
                if time.monotonic() >= end:
                    return False
                if instead:
                    still.append((x, y))
                    await asyncio.sleep(_AGAIN_S)
            places = still
    return False


async def reach(page, loc, what: str, timeout_ms: int, *, across: bool | None = None, limit_ms: int = 0,
                beside: bool = True) -> bool:
    """Before a click on ``loc``. Does nothing if that isn't in an iframe of another site, or if the mouse
    is there already. ``beside``: the target shouldn't notice. True if it had to: Playwright has made sure just
    now that it is visible, holds still and is under the mouse, and may not do so again before the click, because
    it can move from now on: `force`."""
    if len(page.frames) < 2:
        return False
    if across is None:
        across = await bounded(loc.evaluate("() => {" + ACROSS_JS + " return across(); }"), what, timeout_ms / 1000)
    if not across:
        return False
    end = time.monotonic() + timeout_ms / 1000
    if beside:
        try:
            if await _reached_beside(page, loc, what, end):
                return False
        except _caller.NotDone:
            raise
        except Exception as exc:  # noqa: BLE001 — what is wrong with the target, the next step says better
            log.debug("no place beside the target of %s: %s", what, exc)

    async def move():
        await loc.hover(timeout=max(200, int((end - time.monotonic()) * 1000)))
    if not await reached(page, move, what, end, own=loc):
        raise not_drawn(what, limit_ms or timeout_ms)
    # One that the mouse has disabled is no longer what Playwright saw.
    return beside and await bounded(loc.is_enabled(), what, _ASK_S)


async def reach_point(page, x: float, y: float, what: str, approach=None) -> int:
    """Before a click at a point of the page: does nothing unless an iframe of another site is there.
    ``approach`` goes there first, in its own way. Returns how many seconds are left of the click's limit."""
    end = time.monotonic() + INPUT_TIMEOUT_S
    if await _frame_at(page, x, y):
        if approach:
            await approach()
        if not await reached(page, _to(page, x, y, what), what, end):
            raise not_drawn(what, int(INPUT_TIMEOUT_S * 1000))
    return max(1, round(end - time.monotonic()))


async def after_a_move(page, x: float, y: float) -> None:
    """So that a press which follows arrives. The move itself was made, whatever comes out here."""
    with contextlib.suppress(TimeoutError):
        if await _frame_at(page, x, y):
            await reached(page, _to(page, x, y, "mouse move"), "mouse move", time.monotonic() + _MOVE_S)


def _to(page, x, y, what):
    return lambda: bounded(page.mouse.move(x, y), what, INPUT_TIMEOUT_S)


async def _frame_at(page, x, y) -> bool:
    if len(page.frames) > 1:
        with contextlib.suppress(Exception):    # the page is busy or loading: the click itself says so
            return await bounded(page.evaluate(_FRAME_AT_JS, [x, y]), "listening", _ASK_S)
    return False

"""Verb handlers. Each takes (daemon, args:dict) and returns a JSON-serializable value.

Handlers are registered via Daemon.handler(name). The daemon must have an active
BrowserSession for most verbs; lifecycle verbs (start/attach/stop/status) are exempt.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import shlex
import sys
import time
from pathlib import Path

from .. import fspolicy
from . import caller as _caller
from . import caches as _caches
from . import elements
from . import freeze as _freeze
from . import history as _history
from . import lease as _lease
from . import reach as _reach
from ..gone import refusal
from ..proxy import mask_logins, mask_userinfo, site_of
from .action_errors import went_out
from .browser import PlaywrightTimeoutError, _live_tabs, is_crash_error
from .checkwait import MainPage
from .settle import INPUT_TIMEOUT_S, MayHaveActed, RequestWatch, bounded, left_s, picture, wait_settled
from .paths import (
    CACHE_DIR, DEFAULT_SESSION_NAME, PROFILES_DIR, get_active_session_name,
    list_session_names, secure_mkdir, secure_write, session_path,
    set_active_session_name, validate_name, validate_session_ref,
)
from .registry import (current_session_ctx, get_explore_queue_s,
                       get_explore_timeout_s, get_max_ephemeral,
                       mark_throwaway, refuse_throwaway, SessionLimitError,
                       session_explicit_ctx)


def _package_root() -> str:
    """Absolute path of the `vibatchium` package this daemon imported.

    Reported by `status` so a client can tell WHICH checkout/venv is actually
    serving it. On a box with several vb-bearing venvs the shared daemon is
    whichever one spawned first, and that choice silently fixes both the code
    version and the optional-extra availability for every later client.
    """
    return str(Path(__file__).resolve().parent.parent)

log = logging.getLogger("vibatchium.handlers")


def _is_session_ref(name: str) -> bool:
    """True iff ``name`` could be addressed later as ``--session name``."""
    try:
        validate_session_ref(name)
    except ValueError:
        return False
    return True


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes", "on")


def resolve_headless(args: dict) -> bool:
    """Decide headless vs headed for a `start`/prewarm, daemon-side.

    Precedence (0.6.4): an explicit ``headless`` arg wins; then
    ``VIBATCHIUM_DEFAULT_HEADLESS`` forces headless; then
    ``VIBATCHIUM_DEFAULT_HEADED`` forces headed; otherwise **headless** — a
    background daemon has no display to own, so popping visible windows for
    programmatic callers (plugins, research fan-out) is the wrong default.
    Interactive `vb start` from a human TTY asks for headed explicitly (see
    cli.py), so humans still get a window.
    """
    if "headless" in args:
        return bool(args["headless"])
    if _env_truthy("VIBATCHIUM_DEFAULT_HEADLESS"):
        return True
    if _env_truthy("VIBATCHIUM_DEFAULT_HEADED"):
        return False
    return True


def headed_no_display_msg(headless: bool, environ, name: str) -> str | None:
    """Guidance text when a *headed* launch cannot produce a window because this
    daemon has no DISPLAY, else None. Pure so it unit-tests without a browser.

    The recurring "I don't see a headed session" trap: a background daemon (e.g.
    one started by a service) has no DISPLAY, so a headed launch is doomed —
    Chromium exits with "Missing X server or $DISPLAY" (empirically confirmed) and
    never shows a window. The daemon knows its own env, so it refuses BEFORE the
    doomed launch and points at the command that spins a *windowed* daemon with a
    real display (`vb show`, alias `vb login`).
    """
    if headless or environ.get("DISPLAY"):
        return None
    return (
        f"cannot launch headed: this daemon has no DISPLAY, so Chrome would exit "
        f"with 'Missing X server or $DISPLAY' and no window would appear. To get "
        f"a REAL visible window (to solve a captcha or log in by hand) use: "
        f"vb show {name} --url <url>  (alias `vb login`; spins a separate "
        f"windowed daemon with a harvested display, other sessions untouched). For "
        f"background/automation work, use headless instead (drop --headed).")


class HeadedNoDisplayError(RuntimeError):
    """Raised by `start` when a headed launch is asked of a display-less daemon.

    Server formats this WITHOUT the type prefix (like SessionNotStarted) so the
    caller sees the bare actionable message — not a cryptic Playwright X-server
    stack trace after a doomed launch.
    """


import re as _re

_REF_TARGET_RE = _re.compile(r"^@?((?:f\d+)?e\d+)$|^\[ref=(?:f\d+)?e\d+\]$")


def _origin_of(url) -> tuple | None:
    """(scheme, host, port) of a web address, or None."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url or "")
        port = u.port or {"http": 80, "https": 443}.get(u.scheme)
    except ValueError:
        return None
    return (u.scheme, u.hostname, port) if u.hostname and port else None


class NothingRestored(RuntimeError):
    """Not one of the saved sites could be restored; `failed` lists them."""

    def __init__(self, text: str, failed: list[dict]) -> None:
        super().__init__(text)
        self.failed = failed


PROBE_WAIT_S = 2
RESTORE_SITE_MS = 15_000


@contextlib.asynccontextmanager
async def _awake(entry):
    """The session for a look at its live page, from a verb that holds `mutate_lock`.
    Everyone who opens, closes or lists a session waits for that verb, so it doesn't wait
    long for a busy one. No inversion: session verbs never take `mutate_lock` while they
    hold `entry.lock`. A parked page is woken: it would never answer."""
    try:
        async with asyncio.timeout(PROBE_WAIT_S):
            await entry.lock.acquire()
    except TimeoutError:
        raise RuntimeError("the session is busy; try again when its command is done") from None
    try:
        await _freeze.lift(entry)
        yield
    finally:
        entry.lock.release()


def _mask_url(url: str) -> str:
    """Return a credential-redacted version of a proxy URL safe for logging /
    returning to callers. `http://user:pass@host:port` → `http://***@host:port`."""
    if not url:
        return ""
    from urllib.parse import urlparse, urlunparse
    p = urlparse(url)
    if p.password or p.username:
        netloc = "***@" + (p.hostname or "")
        if p.port:
            netloc += f":{p.port}"
        return urlunparse((p.scheme, netloc, p.path, p.params, p.query, p.fragment))
    return url


class SessionNotStarted(Exception):
    """Sentinel raised by _need_session when no browser session exists.

    Server formats this without the `RuntimeError:` type prefix so the
    message matches the dispatcher-level "no session" rejection verbatim.
    """


def _need_session(daemon):
    if daemon.session is None:
        # Mirror the dispatcher's no-session message verbatim so the error
        # string is the same whether the verb is gated at dispatch time or
        # hits the handler-level check (UNLOCKED_VERBS path).
        from .paths import DEFAULT_SESSION_NAME
        from .registry import current_session_ctx
        try:
            name = current_session_ctx.get()
        except LookupError:
            name = DEFAULT_SESSION_NAME
        raise SessionNotStarted(daemon.registry.no_session(name))
    # Repair a stale session.page if the previously-active page has detached
    # (popup-then-close, navigation-cancelled, target-crashed). Pick the
    # newest live page from the context as the fallback. NOTE (0.7.0): a true
    # renderer CRASH (page.is_closed()==False but the render process is dead)
    # and last-page death are handled by the dispatch-level self-heal
    # (server._run_session_verb_with_recovery + browser.revive_page/relaunch),
    # not here — this sync helper only does the cheap live-sibling swap.
    s = daemon.session
    try:
        if s.page.is_closed():
            live = [p for p in s.context.pages if not p.is_closed()]
            if live:
                s.page = live[-1]
    except Exception:  # noqa: BLE001
        # is_closed() not always available depending on attach mode; ignore
        pass
    return s


def _invalidate_snapshot(daemon) -> None:
    """Clear the cached AX snapshot AND any held JS handles — refs and handles
    from before navigation no longer apply."""
    daemon._prev_snapshot = getattr(daemon, "_snapshot", None)
    daemon._snapshot = None
    # Best-effort dispose of held handles
    handles = getattr(daemon, "_handles", {})
    for h in list(handles.values()):
        try:
            # JSHandle.dispose() returns a coroutine but we can't await here
            # — schedule a fire-and-forget. The handle becomes invalid anyway
            # since navigation tears down the execution context.
            import asyncio as _aio
            coro = h.dispose()
            if _aio.iscoroutine(coro):
                _aio.create_task(coro)
        except Exception:  # noqa: BLE001
            pass
    handles.clear()


def _is_ref_target(target: str) -> bool:
    """True iff target looks like a structured @eN ref, not a CSS/XPath selector.

    Strict: matches `@e3`, `e3`, `[ref=e3]` — refuses things like `[data-test="@e1"]`
    that a loose `startswith("@e")` check would falsely match.
    """
    return bool(_REF_TARGET_RE.match(target.strip()))


# A refusal, not a missing page. Without this an agent reads an empty 200-style
# result and concludes the site has nothing.
BLOCK_STATUSES = frozenset({401, 403, 429, 503})
BLOCK_HINT = ("HTTP {status}: the site refused this request, so this is not the "
              "page content. Retrying the same URL from here will likely get the "
              "same answer. Try a different page on the site, or report it as "
              "blocked rather than as missing.")
# For a wall that is recognised, also if it comes with status 200.
WALL_HINT = ("This looks like a bot check or a block ({wall}), not the page content. `advice`, if there is "
             "one, says what can be done. If that doesn't help, report the page as blocked rather than as missing.")

# The profile that the advice suggests after an `explore` without a session of its own.
BY_HAND = "by-hand"


def _wall_advice(wall: str, *, url: str, name: str, prof: str, title: str = "",
                 running: bool = True, waited_ms: int | None = None,
                 wants_click: bool = False) -> str:
    """What to do about a wall. ``running``: the session is still there after this call. The title
    comes from the page: it may only decide what to say, and be quoted if it is a known one."""
    from .backends import CLOUDFLARE_BLOCK_TITLE, CLOUDFLARE_CHECK_TITLES
    if wall == "cloudflare" and not waited_ms and CLOUDFLARE_BLOCK_TITLE in title.lower():
        return ("This is Cloudflare's block page, not a check: there is nothing to wait for or to "
                "solve, and trying again from here likely won't help.")
    url_q, prof = shlex.quote(url), shlex.quote(prof)
    steps = []
    if wall == "cloudflare":
        if wants_click:
            steps.append("Cloudflare's check wants a click from a person.")
        elif waited_ms is not None:
            steps.append(f"Cloudflare's check was still there after {waited_ms / 1000:.0f} s.")
        elif running:
            vb = "vb" if name == DEFAULT_SESSION_NAME else f"vb --session {name}"
            step = "Cloudflare's check often goes away by itself within some seconds, so wait first"
            if title.lower().rstrip(".\u2026") in CLOUDFLARE_CHECK_TITLES:
                step += (f": `{vb} wait fn \"document.title !== '{title}'\" --timeout 20000`, "
                         f"then `{vb} text --settle`")
            steps.append(step + ".")
    close = f"vb session close {name} && " if running else ""
    if wall == "kasada":
        steps.append("vb doesn't get past this check, and it doesn't end by itself. Use another source for what is on "
                     "the page, or let a person open it:")
        return " ".join([*steps, f"`{close}vb show {prof} --url {url_q}`."])
    if prof == BY_HAND:     # the last command of this advice left it open the time before
        close = f"vb session close {BY_HAND}; "
    task = "has to tick the box" if wall == "reddit" else "can solve it"
    steps.append(f"A person {task} in a real window: `{close}vb show {prof} --url {url_q}`. After "
                 f"that, `vb show --close {prof}`, and try `vb --session {prof} go {url_q}`.")
    if wall == "reddit":
        steps.append("Or use a session that is signed in to Reddit.")
    return " ".join(steps)


async def _frameset_children(surface) -> list:
    """The child frames if this document is a frameset, else []. A frameset page
    has no <body>, so its text only exists in its frames."""
    frame = getattr(surface, "main_frame", surface)
    try:
        if not await bounded(frame.locator("frameset").count(), "frameset check", 5):
            return []
    except Exception as exc:  # noqa: BLE001
        # Unanswered, or the document navigated away under us. Framesets are
        # rare: read it as a normal page, which has a timeout and waits for the
        # new document. A closed page fails there with the same error.
        log.debug("frameset check failed: %s", exc)
        return []
    return [f for f in frame.child_frames if not f.is_detached()]


async def _read_text(surface) -> str:
    if frames := await _frameset_children(surface):
        return "\n".join(filter(None, [await _read_text(f) for f in frames]))
    return await surface.inner_text("body")


async def _read_html(surface) -> str:
    if frames := await _frameset_children(surface):
        return "\n".join([await _read_html(f) for f in frames])
    return await surface.content()


def _nav_result(s, settled: bool) -> dict:
    out = {"url": s.page.url}
    if not settled:
        out["still_rendering"] = True
    return out


def _resolve_target(daemon, target: str):
    """Resolve `target` to a Locator.

    Recognized forms (full list in elements.resolve_target):
    - `@eN` / `eN` / `[ref=eN]`           — last-map aria-ref
    - `@text:Foo` / `@label:Email` etc.   — Playwright getBy* shortcuts
    - `"Multi word text"`                  — auto-routes to get_by_text
    - anything else                        — raw Playwright selector

    Refs need the cached snapshot; other forms resolve directly against
    the live AX tree.
    """
    s = _need_session(daemon)
    if _is_ref_target(target):
        if daemon._snapshot is None:
            raise RuntimeError(
                f"ref {target!r} cannot be resolved — last `map` was invalidated by "
                f"a navigation. Run `map_compact` (`vb map`) for fresh refs."
            )
        return elements.resolve(s.page, daemon._snapshot, target)  # refs name their frame
    return elements.resolve_target(s.target, daemon._snapshot, target)


async def _custom_option(frame, wanted: str, until: _Until):
    """The option of an open custom dropdown that `wanted` names, and its text. The exact
    name wins. A part of a name counts only from the start of a word, and if one option has
    it: "Virginia" is not "West Virginia", and "Kansas" is not "Arkansas"."""
    wanted = " ".join(wanted.split())
    # As numbers: a / or a quote would end the pattern on its way to the browser.
    name = "".join(c if c.isalnum() or not c.isascii() else f"\\x{ord(c):02x}" for c in wanted)
    # \w knows only a to z in the browser: the range has the other European letters.
    start = r"(?<![\w\u00c0-\u052f])" if wanted[:1].isalnum() else ""
    part = frame.get_by_role("option", name=_re.compile(start + name, _re.IGNORECASE))
    try:
        await part.first.wait_for(timeout=until.at_least_ms())
    except PlaywrightTimeoutError as exc:
        raise TimeoutError(f"select timed out after {until.limit_ms}ms: no option {wanted!r} came up after the click. "
                           f"`map` lists what is open now") from exc
    found = frame.get_by_role("option", name=wanted, exact=True)
    if not await bounded(found.count(), "options"):
        found = frame.get_by_role("option", name=_re.compile(rf"^\s*{name}\s*$", _re.IGNORECASE))
        if await bounded(found.count(), "options") != 1:
            found = part
            if (n := await bounded(part.count(), "options")) > 1:
                names = [" ".join("".join(c if c.isprintable() else " " for c in t).split())
                         for t in await bounded(part.all_inner_texts(), "options")]
                raise ValueError(f"{wanted!r} matches {n} options, none of them exactly: "
                                 f"{', '.join(names[:8])}")
    text = await found.first.inner_text(timeout=until.at_least_ms())
    return found.first, " ".join(text.split()) or wanted


# ─── 0.25.0: inputs that happen once, on the element that was named ──────

_ASK_EVERY_S = 0.15
# The input itself gets at least this much of the time limit, for an error that says what is wrong.
_LAST_TRY_MS = 1_000
# What `type` and `press` give a field to stop being hidden, disabled or read-only, if the caller
# named no limit. On a small screen the search field is often hidden for good.
_NOT_READY_MS = 5_000

# The fields of a form for which the browser itself won't send it. `button`: the one that sends.
_REFUSED_JS = """const refusedBy = (form, button) => {
  if (!form || form.noValidate || button && (button.formNoValidate || button.matches(':disabled'))) return [];
  if (!(form.elements instanceof HTMLFormControlsCollection)) return [];    // a field has that name
  return [...form.elements].filter(e => e.willValidate && !e.validity.valid).slice(0, 10)
    .map(e => ({field: String(e.name || e.id || e.type).slice(0, 60), reason: String(e.validationMessage).slice(0, 200)}));
};
const sends = e => e && e.matches('button, input') && /^(submit|image)$/.test(e.type);"""

_CLICK_TARGET_JS = "els => {" + _REFUSED_JS + """
  const button = els.length === 1 ? els[0].closest('button, input') : null;
  // `plain`: surely visible and enabled. Else Playwright is asked, which knows all the rules.
  // This is the usual case, and saves it two questions.
  const plain = el => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && el.checkVisibility({visibilityProperty: true})
      && !el.closest(':disabled, [aria-disabled], label');
  };
  """ + _reach.ACROSS_JS + """
  return {n: els.length, plain: els.length === 1 && plain(els[0]), across: across(),
    refused: sends(button) ? refusedBy(button.form, button) : []};
}"""

# What has the keyboard, as deep as can be seen from here: closed web components show only themselves.
_HOLDER_JS = """const holder = el => {
  let has = el.getRootNode().activeElement || el.ownerDocument.activeElement;
  while (has && has.shadowRoot && has.shadowRoot.activeElement) has = has.shadowRoot.activeElement;
  return has;
};"""

# Remembers the fields that the browser refuses: it fires `invalid` at each. In our own world, where
# the page can't see it.
_HEAR_REFUSED_JS = "([el, byKey]) => {" + _HOLDER_JS + """
  const from = byKey ? holder(el) : el.closest('button, input'), form = from && from.form, heard = new Map();
  if (!form) return null;
  const hear = e => e.target.form === form && heard.size < 10 && heard.set(e.target,
    {field: String(e.target.name || e.target.id || e.target.type).slice(0, 60), reason: String(e.target.validationMessage).slice(0, 200)});
  const root = from.getRootNode();
  root.addEventListener('invalid', hear, true);
  return () => { root.removeEventListener('invalid', hear, true); return [...heard.values()]; };
}"""

# Puts the focus on the element, the way Playwright does right before it types, and looks where
# the keyboard is now. `why`: the reason if a key would go elsewhere. `later`: that can change by
# itself. `stay`: the keyboard is on a field inside, or on the field of the label, and Playwright
# would take it away from there. `replaced`: the page has put something else in its place.
_TAKE_FOCUS_JS = "([el, {types, atStart, sends: enter}]) => {" + _REFUSED_JS + _HOLDER_JS + r"""
  const doc = el.ownerDocument, page = n => n === doc.body || n === doc.documentElement;
  // The page chooses these names. They stay in the line that they are put into.
  const word = v => String(v).slice(0, 40).replace(/[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]+/gu, ' ');
  const says = (k, v) => v ? ' ' + k + '=' + word(v) : '';
  const name = n => n ? '<' + word(n.localName) + (says('id', n.id) || says('name', n.getAttribute('name'))) + '>' : 'nothing';
  const within = (outer, n) => { for (; n; n = n.assignedSlot || n.parentNode || n.host) if (n === outer) return true; return false; };
  let editor = null;
  for (let n = el; n && n.isContentEditable; n = n.parentElement) editor = n;
  if (editor === doc.documentElement) editor = doc.body;
  if (editor && editor !== el && !page(el) && el.localName !== 'input' && el.localName !== 'textarea')
    return {why: name(el) + ' is a part of the editor ' + name(editor) + ', which takes the keys. Target that one'};
  const before = holder(el), had = before === el, frame = /^i?frame$/.test(el.localName);
  // In a closed web component it can't be seen what has the keyboard, only that something has.
  let stay = had ? frame || types && el.localName.includes('-')
    : types && !page(el) && within(el, before) && (before.isContentEditable || before.matches('input, textarea, iframe, frame'));
  if (!stay) el.focus();
  const label = el.closest('label');
  let has = holder(el);
  if (label && !within(el, has) && !el.closest('a, input, textarea, button, select, [role=link], [role=button], [role=checkbox], [role=radio]')) {
    label.focus();      // goes on to its field
    has = holder(el);
  }
  // The focus can have made a field in it, as in an editable table. For `press`, Playwright's focus
  // moves it only from inside of something that can have it itself, and it waits for the new page.
  if (has !== el) stay ||= types ? !page(el) : within(el, has) && !page(el) && el.hasAttribute('tabindex');
  if (atStart && !had && has === el && el.localName === 'input') try { has.setSelectionRange(0, 0); } catch (e) {}
  // A field in a frame has the keyboard only if the frame has it.
  let outside = null;
  for (let w = doc.defaultView; !outside && w.frameElement; w = w.parent) {
    const there = w.frameElement.getRootNode().activeElement;
    if (there !== w.frameElement) outside = there || w.parent.document.body;
  }
  const target = ' Target the field itself (`map` lists it)', nobody = !has || page(has);
  if (!el.isConnected) return {replaced: true, why: name(el) + ' was replaced when it got the keyboard, and ' + name(has) + ' has it now'};
  const field = label && label.control || el;
  // `inert` counts up to an open modal dialog around the field, which can be used all the same.
  const inert = n => { for (; n; n = n.assignedSlot || n.parentNode || n.host) {
    if (n.nodeType === 1 && n.hasAttribute('inert')) return true;
    if (n.nodeType === 1 && n.matches('dialog:modal')) return false;
  } return false; };
  const off = field.matches(':disabled') ? ' is disabled' : !field.checkVisibility({visibilityProperty: true}) ? ' is hidden'
    : inert(field) ? ' is in a part of the page that ignores all input for now' : '';
  // A key goes to the page if nothing has the keyboard, and the page may listen for it. But one for
  // a field or a button that isn't ready is not meant for the page.
  // The same if it can be used and still didn't get the keyboard, as behind an open modal dialog.
  const forPage = !types && !field.matches('button, input, select, textarea') && !(off && field.isContentEditable);
  const ok = !outside && (page(el) ? !types || nobody : nobody ? forPage : within(el, has) || label && label.control === has);
  const first = '. Something else may have to be clicked first: `map` lists what can be';
  if (!ok && off) return {later: true, why: name(field) + off + ', and ' + name(outside || has) + ' has the keyboard' + first};
  if (!ok) return {why: (page(el) ? "the page itself doesn't have the keyboard" : name(el) + " can't take the keyboard")
    + ', and ' + name(outside || has) + ' has it.' + target};
  if (types && has.readOnly) return {later: true, why: name(has) + ' is read-only' + first};
  let refused = [];
  if (enter && has.form && has.form.elements instanceof HTMLFormControlsCollection) {
    if (sends(has)) refused = refusedBy(has.form, has);
    else if (has.matches('input') && !/^(button|reset|file|color)$/.test(has.type)) {
      // Enter presses the first button that sends. Without one it sends a form with one field.
      const all = [...has.form.elements], button = all.find(sends);
      const fields = all.filter(e => e.matches('input') && !/^(hidden|checkbox|radio|range|color|file|button|reset)$/.test(e.type));
      refused = button || fields.length === 1 ? refusedBy(has.form, button) : [];
    }
  }
  return {why: null, refused, frame, stay};
}"""

# In the frame that is the target: the field that has the keyboard, or null.
_FIELD_IN_FRAME_JS = """() => {
  let has = document.activeElement;
  while (has && has.shadowRoot && has.shadowRoot.activeElement) has = has.shadowRoot.activeElement;
  return has && (has.isContentEditable || has !== document.body && has !== document.documentElement) && !has.readOnly;
}"""


class _Until:
    """The time limit of one command, over all that it does."""

    def __init__(self, what: str, args: dict) -> None:
        self.what = what
        self.limit_ms = int(args.get("timeout_ms", 30_000)) or 24 * 3600 * 1000      # 0: no limit
        self._end = time.monotonic() + (self.limit_ms - args.get("_spent_ms", 0)) / 1000
        self.across = False         # the target is in an iframe of another site
        # How much is left when a field that isn't ready has had its time.
        self.not_ready_left_ms = 0 if "timeout_ms" in args else self.limit_ms - _NOT_READY_MS

    def left_ms(self) -> int:
        return int((self._end - time.monotonic()) * 1000)

    def at_least_ms(self) -> int:
        """For a call to the driver, which takes 0 for no limit."""
        return max(200, self.left_ms())

    def of_all(self, exc: Exception, part_ms: int) -> Exception:
        """The error of the last part, with the limit of the whole command."""
        return type(exc)(str(exc).replace(f"Timeout {part_ms}ms", f"Timeout {self.limit_ms}ms", 1))

    def may_have_acted(self) -> MayHaveActed:
        return MayHaveActed(f"{self.what} got no answer from the page in {self.limit_ms}ms. It may have gone out "
                            f"all the same: look at the page before you repeat it")


async def _look_at(loc, what: str, limit: float) -> dict:
    """How many elements match, and what one is like."""
    return await bounded(loc.evaluate_all(_CLICK_TARGET_JS), what, limit)


async def _focus_on(loc, ask: dict, what: str, limit: float) -> dict | None:
    """What `_TAKE_FOCUS_JS` says about the element. None: nothing matches."""
    seen = await bounded(loc.evaluate_all(
        "(els, ask) => els.length === 1 ? (" + _TAKE_FOCUS_JS + ")([els[0], ask]) : els.length", ask), what, limit)
    if isinstance(seen, int) and seen > 1:
        await bounded(loc.evaluate("() => {}"), what, limit)        # Playwright's error, which lists them
    return seen or None


async def _frame_of(page, handle):
    """The frame that an element is in. `owner_frame` runs in the page's world, where the page can
    see it."""
    for frame in page.frames:
        with contextlib.suppress(Exception):        # an element of another process
            if await bounded(frame.evaluate("el => el.ownerDocument === document", handle), "frame", 5):
                return frame
    return page


async def _until_ready(loc, until: _Until, *, editable: bool = False, checked: bool | None = None) -> tuple[int, bool]:
    """Wait until Playwright would act on it, only by asking: an action that waits in the driver
    can't be called off any more when nobody waits for it. Returns the time that is left for it,
    and whether the browser would refuse to send the form of this button. In doubt it is ready:
    Playwright then says what is wrong. ``checked``: it is done already if the box is in this state."""
    last = min(_LAST_TRY_MS, until.limit_ms // 2)
    refuses = False
    while True:
        limit = max(0.2, min(5.0, until.left_ms() / 1000))
        try:
            seen = await _look_at(loc, until.what, limit)
            refuses, n, until.across = bool(seen["refused"]), seen["n"], seen["across"]
            ready = n > 1 or n == 1 and (
                (seen["plain"] or await bounded(loc.is_visible(), until.what, limit)
                 and await bounded(loc.is_enabled(), until.what, limit))
                and (not editable or await bounded(loc.is_editable(), until.what, limit))
                or checked is not None and await bounded(loc.is_checked(), until.what, limit) == checked)
        except (TimeoutError, PlaywrightTimeoutError):
            ready = False       # the page is busy, or the element went away just now
        except Exception:  # noqa: BLE001
            ready = True
        _caller.stop_if_gone(until.what)
        left = until.left_ms()
        if ready or left <= last:
            return max(left, last), refuses
        await asyncio.sleep(_ASK_EVERY_S)


def _of_command(exc: Exception, until: _Until, ms: int) -> Exception:
    """The error of a step that comes before the action itself, as the error of the command."""
    said = _re.sub(r"^Locator\.\w+", f"Locator.{until.what}", str(exc))
    return until.of_all(type(exc)(said), ms) if isinstance(exc, PlaywrightTimeoutError) else type(exc)(said)


async def _reached(page, loc, left: int, until: _Until) -> int:
    """If the target is in an iframe of another site: wait until the mouse reaches it (reach.py).
    Returns the time that is left."""
    end = time.monotonic() + left / 1000
    try:
        await _reach.reach(page, loc, until.what, left, across=until.across, limit_ms=until.limit_ms)
    except PlaywrightTimeoutError as exc:
        raise _of_command(exc, until, left) from exc
    return max(200, int((end - time.monotonic()) * 1000))


async def _hear_refused(loc, *, by_key: bool):
    """From now on, remember what the browser refuses of the form that this input would send.
    Asked only if a field looks wrong. What it is and whether the form goes out can still change:
    the script of the button may fill it in, or send it in a way of its own."""
    try:
        return await bounded(loc.evaluate_handle(
            "(el, byKey) => (" + _HEAR_REFUSED_JS + ")([el, byKey])", by_key, timeout=2000), "form", 2)
    except Exception as exc:  # noqa: BLE001 — then nothing is said about the form
        log.debug("refused fields: %s", exc)
        return None


async def _heard_refused(heard) -> list:
    """The fields that it did refuse, and the end of listening. None if the page is another one."""
    if heard is None:
        return []
    try:
        refused = await bounded(heard.evaluate("stop => stop ? stop() : []"), "form", 2)
        await bounded(heard.dispose(), "form", 2)
        return refused
    except Exception as exc:  # noqa: BLE001
        log.debug("refused fields: %s", exc)
        return []


async def _act_once(act, left: int, until: _Until) -> dict:
    """`act(timeout)` is the one real click. Its answer, or what is known about it when the time
    is up: a link to a slow server was clicked, although Playwright still waits for the new page."""
    try:
        await act(left)
        return {}
    except PlaywrightTimeoutError as exc:
        out = went_out(exc)
        if out == "yes":
            return {"still_loading": True}
        if out == "maybe":
            raise until.may_have_acted() from exc
        raise until.of_all(exc, left) from exc


async def _take_focus(loc, target: str, until: _Until, *, types: bool, at_start: bool = True, sends: bool = False) -> dict:
    """Put the focus on the target and make sure that it is there: keys go to whatever has it.
    A field that isn't there gets the time limit to come, and so does a page that is too busy to
    answer. One that is hidden, disabled or read-only gets `_NOT_READY_MS` from the start of the
    command, or the limit that the caller named. Returns `refused`, the fields for which the browser
    won't send the form on Enter (``sends``), and `stay`: the keyboard is on a field inside the
    target, and Playwright would take it away."""
    ask = {"types": types, "atStart": at_start, "sends": sends}
    replaced = None
    while True:
        limit, seen = max(0.2, until.left_ms() / 1000), None
        try:
            seen = await _focus_on(loc, ask, until.what, limit)
            if types and seen and seen.get("frame"):
                seen["why"] = await _no_field_in_frame(loc, until.what, limit)
            failed = None
        except (TimeoutError, PlaywrightTimeoutError) as exc:
            failed = exc        # the page is busy, or the element went away just now
        _caller.stop_if_gone(until.what)
        if seen and not seen["why"]:
            return seen
        if seen and seen.get("replaced") and not replaced:
            replaced = seen     # the new one may have the same name, and the keyboard
            continue
        if replaced:
            seen = seen or replaced
            break
        if seen and not seen.get("later") or until.left_ms() <= (until.not_ready_left_ms if seen else 0):
            break
        await asyncio.sleep(_ASK_EVERY_S)
    if seen:
        raise RuntimeError(f"{'nothing was typed' if types else 'no key was pressed'}: {seen['why']}"
                           + ("" if types else ", or use `keys` for a key that is meant for the page"))
    why = (f"nothing on the page matched {target}. Read the page again (map_compact) for current refs and names."
           if failed is None else "the page didn't answer. Its main thread is busy or it is navigating")
    raise TimeoutError(f"{until.what} timed out after {until.limit_ms}ms: {why}")


async def _no_field_in_frame(loc, what: str, limit: float) -> str | None:
    """The target is a frame that has the keyboard. Has a field in it?"""
    el = await bounded(loc.element_handle(timeout=limit * 1000), what, limit)
    inside = await bounded(el.content_frame(), what, limit)
    await bounded(el.dispose(), what, limit)
    if inside is None or await bounded(inside.evaluate(_FIELD_IN_FRAME_JS), what, limit):
        return None
    return "no field in this frame has the keyboard. Target the field: `map` lists those in frames too"


def _more(s, page, was: str, refused: list) -> dict:
    """What an input did beside: the page has another address, or the browser refused fields."""
    return {**({"url": page.url} if s.page is page and page.url != was else {}),
            **({"refused_fields": refused} if refused else {})}


async def _resolve_action_target(daemon, args):
    """Resolve ``args['target']`` to a Locator, applying an optional ``index``
    (0.15.0 disambiguation): with ``index=N`` the action targets the Nth match
    (``loc.nth(N)``) — the way to act on one element from a `candidates` list when
    a locator is ambiguous. Without it, behaviour is unchanged (an ambiguous
    target still raises Playwright strict mode, which click surfaces with a hint).

    An out-of-range index is caught here with an actionable error rather than
    letting ``loc.nth(N)`` resolve to nothing and burn the full action timeout.
    """
    loc = _resolve_target(daemon, args["target"])
    idx = args.get("index")
    if idx is not None:
        idx = int(idx)
        n = await bounded(loc.count(), "element count", 30)
        if idx < 0 or idx >= n:
            raise RuntimeError(
                f"index {idx} out of range — {args['target']!r} matched {n} element(s) "
                f"(valid indices 0..{n - 1 if n else 0}). Run `candidates {args['target']!r}` to list them."
            )
        loc = loc.nth(idx)
    return loc


# ─── 0.14.0 agent-extract: structured extract + dump-mode shaping ─────────
_MAX_FIELDS = 64                 # extract_fields: cap the field-map size
_MAIN_MIN_RATIO = 0.10           # extract --mode main: densest block must be
                                 # >=10% of body text, else return the whole page


_NEARLY_EMPTY = 200


def _markdown_response(md: str, sig: dict, max_chars: int, seen: dict | None = None) -> dict:
    """Shape the shared markdown-verb response — truncation, structure-loss, and
    the forms hint. Used by both `extract` (default) and `extract --mode main`.
    ``seen``: what `_beside_the_visible_text` says."""
    truncated = False
    if max_chars and len(md) > max_chars:
        md = md[:max_chars]
        truncated = True
    out: dict = {"markdown": md, "chars": len(md)}
    if sig.get("structure_loss"):
        out["structure_loss"] = True
        out["structure_signals"] = {
            k: sig[k] for k in ("tables", "table_rows", "table_cells",
                                "svg", "canvas", "img")
        }
    dropped, kept = sig.get("forms", 0), sig.get("forms_kept", 0)
    if dropped or kept:
        # forms are dropped from markdown (interaction, not prose) — surface a
        # cue to the ref path instead of silently swallowing the page's forms.
        said = []
        if dropped:
            said.append(f"{dropped} form(s) left out of the markdown, with {sig.get('form_chars', 0)} characters of text")
        if kept:
            said.append(f"{kept} form(s) whose text is in the markdown, without their fields and buttons")
        if (seen or {}).get("plain_text"):
            said = [f"{dropped + kept} form(s) present"]        # the visible text has all of them
        out["forms"] = dropped + kept
        out["forms_hint"] = "; ".join(said) + ". Run `map` for @eN refs (or `extract_fields` for specific values)."
    if sig.get("parse_failed"):
        out["parse_failed"] = True
    out.update(seen or {})
    if truncated:
        out["truncated"] = True
    return out


async def _beside_the_visible_text(md: str, sig: dict, read) -> tuple[str, dict]:
    """The Markdown can miss what the page shows. Without any text, or if the parser failed, the
    visible text comes after it (`plain_text`). A short one stays as it is, because a confirmation
    is short, and `more_text` says how many characters more the page shows. ``read``: gets that text."""
    broken = sig.get("parse_failed") or not sig.get("words")
    if len(md) >= _NEARLY_EMPTY and not broken:
        return md, {}
    try:
        text = (await read()).strip()
    except Exception as exc:  # noqa: BLE001 — then the Markdown has to do
        if is_crash_error(exc):
            raise
        log.debug("no visible text: %s", exc)
        return md, {}
    if broken:
        return (f"{md}\n\n{text}".strip(), {"plain_text": True}) if text else (md, {})
    more = len(text) - len(md)
    return md, {"more_text": more} if more >= _NEARLY_EMPTY and len(text) >= 3 * len(md) else {}


async def _markdown(html: str, inside: bool, forms) -> tuple[str, dict]:
    """The Markdown and its signals. If there is more text in forms than outside of them, ``forms``
    asks the page what they are, and those that hold the content stay."""
    from ..extract import extract_with_signals, forms_to_keep
    md, sig = extract_with_signals(html, inside_content=inside)
    if sig["form_chars"] <= sig["words"]:
        return md, sig
    try:
        keep = forms_to_keep(sig, await forms())
    except Exception as exc:  # noqa: BLE001 — then they are left out
        if is_crash_error(exc):
            raise
        log.debug("forms: %s", exc)
        keep = []
    return extract_with_signals(html, inside_content=inside, keep_forms=keep) if keep else (md, sig)


async def _whole_page(surface, timeout_s: float) -> tuple[str, dict, dict]:
    from ..dom_js import KEEP_FORMS_PAGE
    html = await bounded(_read_html(surface), "the page's HTML", timeout_s)
    md, sig = await _markdown(html, False, lambda: bounded(surface.evaluate(KEEP_FORMS_PAGE), "the page's forms", timeout_s))
    md, seen = await _beside_the_visible_text(md, sig, lambda: bounded(_read_text(surface), "the page's text", timeout_s))
    return md, sig, seen


# ─── Wave 7.8: housekeeping helpers (used by the `clean` handler) ─────────

def _file_size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _truncate_log_tail(path: Path, keep_bytes: int, *, apply: bool = True) -> int:
    """Compute (and, when apply=True, perform) keeping only the last
    `keep_bytes` of the daemon log. Returns the resulting size.

    With apply=False this is a pure dry-run: it computes the exact post-
    truncation size (including the line-alignment drop) WITHOUT touching the
    file, so the clean report's reclaimed bytes match what apply actually frees.

    The daemon holds this file open via a logging FileHandler, so a plain
    truncate would leave the handler appending past a sparse hole. We locate
    that handler, swap in a freshly-opened stream over the truncated file, and
    keep the log line-aligned by dropping any partial leading line. Best-effort:
    returns the resulting size (or the original size if anything goes wrong).
    """
    try:
        data = path.read_bytes()
    except OSError:
        return _file_size(path)
    if len(data) <= keep_bytes:
        return len(data)
    tail = data[-keep_bytes:]
    nl = tail.find(b"\n")
    if 0 <= nl < len(tail) - 1:
        tail = tail[nl + 1:]
    if not apply:
        return len(tail)
    fh = None
    for h in list(logging.getLogger().handlers):
        if (isinstance(h, logging.FileHandler)
                and getattr(h, "baseFilename", None) == str(path)):
            fh = h
            break
    if fh is not None:
        fh.acquire()
    try:
        if fh is not None:
            try:
                fh.flush()
                if fh.stream:
                    fh.stream.close()
            except Exception:  # noqa: BLE001
                pass
            fh.stream = None
        with open(path, "wb") as f:
            f.write(tail)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        if fh is not None:
            fh.stream = fh._open()
    except Exception as exc:  # noqa: BLE001
        log.warning("log truncation failed: %s", exc)
        return _file_size(path)
    finally:
        if fh is not None:
            fh.release()
    return len(tail)


def register_all(daemon) -> None:
    @daemon.handler("ping")
    async def _ping(d, args):
        from .. import __version__
        return {"pong": True, "session": d.session is not None,
                "version": __version__}

    # ─── Wave 7.6: utilities (no session required) ───────────────────────

    @daemon.handler("verify_url")
    async def _verify_url(d, args):
        """Fast pre-check that a URL is reachable, before `go` commits to a
        30s navigation timeout. Resolves DNS first (most common failure mode
        in agent dogfood: bad URL guesses like `docs.antigravity.google/`);
        optionally does an HTTP HEAD if `check_http=true`.

        Args:
          url            (str)  full URL to check
          check_http     (bool) also do HTTP HEAD (default false — DNS only)
          timeout_ms     (int)  per-stage timeout, default 3000

        Returns:
          {ok, url, host, dns_resolved, status, latency_ms, error}
        """
        import asyncio as _asyncio
        import socket as _socket
        import time as _time
        from urllib.parse import urlparse as _urlparse

        url = args.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError("verify_url requires `url`")
        check_http = bool(args.get("check_http", False))
        timeout_ms = int(args.get("timeout_ms", 3000))
        timeout_s = timeout_ms / 1000.0
        parsed = _urlparse(url)
        if not parsed.hostname:
            return {"ok": False, "url": url, "host": None,
                    "dns_resolved": False, "status": None,
                    "latency_ms": 0, "error": "no hostname in URL"}
        t0 = _time.time()
        # DNS — getaddrinfo is sync; run in thread w/ timeout
        try:
            await _asyncio.wait_for(
                _asyncio.to_thread(_socket.getaddrinfo, parsed.hostname, None),
                timeout=timeout_s,
            )
            dns_ok = True
        except (TimeoutError, _socket.gaierror, OSError) as exc:
            return {
                "ok": False, "url": url, "host": parsed.hostname,
                "dns_resolved": False, "status": None,
                "latency_ms": int((_time.time() - t0) * 1000),
                "error": f"DNS: {type(exc).__name__}: {exc}",
            }
        # Optional HTTP HEAD
        status = None
        if check_http:
            import urllib.request as _ureq
            def _head():
                req = _ureq.Request(url, method="HEAD")
                req.add_header("User-Agent", "Mozilla/5.0")
                with _ureq.urlopen(req, timeout=timeout_s) as r:
                    return r.status
            try:
                status = await _asyncio.wait_for(
                    _asyncio.to_thread(_head), timeout=timeout_s,
                )
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False, "url": url, "host": parsed.hostname,
                    "dns_resolved": dns_ok, "status": None,
                    "latency_ms": int((_time.time() - t0) * 1000),
                    "error": f"HTTP: {type(exc).__name__}: {exc}",
                }
        return {
            "ok": True, "url": url, "host": parsed.hostname,
            "dns_resolved": dns_ok, "status": status,
            "latency_ms": int((_time.time() - t0) * 1000), "error": None,
        }

    @daemon.handler("set_log_verbs")
    async def _set_log_verbs(d, args):
        """Toggle per-verb DEBUG audit logging at runtime. No daemon restart
        needed — for any non-trivial run where you want a full call trail.

        Args:
          on    (bool|str)  truthy enables, falsy disables. Accepts "on"/"off".

        Returns the new state.
        """
        on = args.get("on")
        if isinstance(on, str):
            on = on.strip().lower() in ("on", "1", "true", "yes")
        else:
            on = bool(on)
        d.flags["log_verbs"] = on
        log.info("log_verbs toggled to %s", on)
        from .paths import LOG_PATH as _LOG_PATH
        return {"log_verbs": on,
                "note": (f"per-verb DEBUG log enabled — set "
                         f"VIBATCHIUM_LOG_LEVEL=DEBUG and tail {_LOG_PATH} "
                         f"to see verb traffic") if on else "off"}

    # ─── lifecycle ────────────────────────────────────────────────────────

    @daemon.handler("start")
    async def _start(d, args):
        """Launch Chrome for a session.

        Session resolution: dispatcher already set `current_session_ctx` from
        the request's `_session` field (or active-session file → 'default').

        Profile resolution:
          - `profile=<abs-path>`  → use that dir as user-data-dir (test/ephemeral)
          - `profile=<bare-name>` → PROFILES_DIR/<name>; also adopts that as session name
                                    if the caller didn't pass `_session` explicitly
          - neither               → session_dir(<session_name>)
        """
        name = current_session_ctx.get()
        raw = args.get("profile")
        if raw:
            p = Path(raw)
            # A caller-chosen user-data-dir is a write target (and, pointed at
            # ~/.config/google-chrome, a handover of the user's real logins).
            # Dirs under PROFILES_DIR are ours and pass; `../` escapes don't.
            fspolicy.check_profile_dir(
                p if p.is_absolute() else PROFILES_DIR / raw,
                managed_root=PROFILES_DIR)
            if p.is_absolute():
                profile_dir = p
            else:
                # bare name → also makes that the session name (so the user can do
                # `vb start --profile work` and address it later as `--session work`)
                if name == DEFAULT_SESSION_NAME and _is_session_ref(raw):
                    name = raw
                profile_dir = PROFILES_DIR / raw
        else:
            profile_dir = session_path(name)

        # 'default' is never deletable, so never mark/report it ephemeral
        # (close() guards it anyway — this keeps the response honest).
        want_ephemeral = bool(args.get("ephemeral")) and name != DEFAULT_SESSION_NAME
        # 0.6.4: headless by default (a background daemon owns no display).
        # Explicit headless=true|false wins; VIBATCHIUM_DEFAULT_HEADED=1 opts a
        # whole daemon back into headed. Interactive `vb start` sends headed
        # explicitly so humans at a terminal still get a window.
        headless = resolve_headless(args)
        backend = args.get("backend") or "patchright"

        # First everything that can refuse this start, then what it writes: a refused one leaves
        # nothing behind. `check_start` and `create` below are under one `mutate_lock`.
        binary = scale = None
        if "browser_binary" in args:
            # Naming the program the daemon spawns is code execution, so check_exec refuses it
            # outright on agent surfaces — the clear (`""`) included, so an agent can't flip an
            # operator's pinned browser back either.
            raw_bin = args["browser_binary"]
            binary = (fspolicy.check_exec(raw_bin, verb="start --browser-binary")
                      if fspolicy.in_agent_scope() or raw_bin else "")
        if "scale" in args:     # a bad one should fail loudly, not silently degrade the session
            from ..display import normalize_scale, save_session_display
            scale = normalize_scale(args["scale"])
        if (running := d.registry.get(name)) is not None:
            profile_dir = running.profile_dir       # whatever `profile` says: this is the browser meant
            if want_ephemeral and not running.ephemeral:
                refuse_throwaway(profile_dir)
        else:
            from .backends import check_backend
            check_backend(backend)
            # Honesty guard: a headed launch on a display-less daemon is doomed —
            # Chromium exits with "Missing X server or $DISPLAY" and shows no window
            # (the recurring "I don't see a headed session" trap). Refuse BEFORE the
            # doomed launch with an actionable message, instead of letting Playwright
            # throw a cryptic X-server stack trace with no pointer to `vb show`.
            _no_display = headed_no_display_msg(headless, os.environ, name)
            if _no_display:
                raise HeadedNoDisplayError(_no_display)
            d.registry.check_start(name, profile_dir, want_ephemeral)
            d.registry.check_launch(name, profile_dir, backend, binary)

        # `--browser-binary PATH` persists to browser.json, the same pattern as
        # --gpu/--scale below: before the already-running return, resolved from disk
        # on every launch and relaunch. `""` clears the pin.
        binary_persisted = None
        if binary is not None:
            from ..browser_binary import save_session_browser
            binary_persisted = binary
            save_session_browser(profile_dir, binary_persisted or None)

        # 0.13.0: an explicit `--gpu/--no-gpu` persists to gpu.json. Do it BEFORE the
        # already-running early return AND before create(), so the choice is durable +
        # self-heal-safe on BOTH paths (create/relaunch resolve GPU from disk+env, never
        # a transient param). On a running session it takes effect on the next start. A
        # bare `start` sends no `gpu` key and inherits env/persisted/off.
        gpu_persisted = None
        if "gpu" in args:
            from ..gpu import save_session_gpu
            gpu_persisted = bool(args["gpu"])
            save_session_gpu(profile_dir, {"on": gpu_persisted})

        # 0.19.3: `--scale N` persists to display.json for exactly the same reasons
        # `--gpu` persists — the launch posture must survive a self-heal relaunch,
        # and create()/relaunch() resolve it from disk, never from a transient param.
        # A scale of 1 REMOVES the file (back to the no_viewport default), so
        # `--scale 1` is a real opt-out and not a pinned-viewport 1x session.
        scale_persisted = None
        if scale is not None:
            scale_persisted = scale
            save_session_display(profile_dir, {"scale": scale_persisted})

        if d.registry.has(name):
            entry = d.registry.get(name)
            out = {"already_started": True, "mode": entry.session.mode,
                   "session": name, "profile": str(entry.profile_dir),
                   "ephemeral": entry.ephemeral,
                   "gpu": bool(getattr(entry.session, "gpu", False)),
                   "scale": float(getattr(entry.session, "device_scale_factor", 1.0))}
            if gpu_persisted is not None:
                out["gpu_pending"] = gpu_persisted
                out["note"] = ("gpu persisted; already running — close + start to "
                               "apply (a live renderer swap needs a relaunch)")
            # Same honesty as gpu_pending: deviceScaleFactor is a context-CREATION
            # option, so it can't be applied to a live browser. Say so instead of
            # letting `start --scale 2` on a running session read as success and
            # hand back 1x screenshots.
            if scale_persisted is not None and scale_persisted != out["scale"]:
                out["scale_pending"] = scale_persisted
                out.setdefault("note",
                    f"scale {scale_persisted}x persisted; already running at "
                    f"{out['scale']}x — deviceScaleFactor is a context-creation "
                    f"option, so close + start to apply")
            out["browser_binary"] = getattr(entry.session, "browser_binary", None)
            out["browser_version"] = getattr(entry.session, "browser_version", None)
            if (binary_persisted is not None
                    and (binary_persisted or None) != out["browser_binary"]):
                out["browser_binary_pending"] = binary_persisted or None
                out.setdefault("note",
                    "browser binary persisted; already running on "
                    f"{out['browser_binary'] or 'channel Chrome'} — close + "
                    f"start to apply")
            # Honesty: `--headed` can't upgrade an ALREADY-RUNNING browser. Say so
            # (mirrors gpu_pending) instead of silently dropping it — the guard
            # below only fires on a COLD launch, so without this the most common
            # shared-box call (`start --headed` on a live session) re-opens the
            # "I don't see a headed session" trap with no window and no pointer.
            # Only when a headed launch is requested AND the live session is
            # actually headless — an already-headed session ignored nothing. Point
            # at the session's REAL profile dir (a divergent --profile != name).
            if not headless and getattr(entry.session, "headless", True):
                prof = entry.profile_dir.name
                out["headed_ignored"] = True
                if headed_no_display_msg(False, os.environ, name):
                    out.setdefault("note",
                        f"already running headless; --headed can't upgrade a live "
                        f"browser and this daemon has no DISPLAY — close it and use "
                        f"`vb show {prof} --url <url>` for a real visible window.")
                else:
                    out.setdefault("note",
                        f"already running headless; --headed can't upgrade a live "
                        f"browser — `vb session close {name}` then `start --headed` "
                        f"to relaunch visible.")
            return out

        ephemeral = want_ephemeral
        entry = await d.registry.create(
            name, profile_dir=profile_dir, headless=headless,
            backend=backend, ephemeral=ephemeral,
        )
        if fspolicy.in_agent_scope():
            entry.flags["agent_started"] = True

        out = {"started": True, "mode": "launch",
               "session": name, "profile": str(entry.profile_dir),
               "profile_name": entry.profile_dir.name,
               "backend": backend, "ephemeral": ephemeral,
               "gpu": bool(getattr(entry.session, "gpu", False)),
               "scale": float(getattr(entry.session, "device_scale_factor", 1.0)),
               # None = channel Chrome. The version is what the browser itself
               # reported after launch, so it proves which binary actually ran.
               "browser_binary": getattr(entry.session, "browser_binary", None),
               "browser_version": getattr(entry.session, "browser_version", None)}
        # Honest residual (v1 is WebGL-only): a real renderer still reports
        # screen == viewport in headless — don't let `gpu:true` read as a fully-real
        # device. Mirrors gpu_info.
        if out["gpu"]:
            out["screen_coherent"] = False
            out["note"] = ("WebGL renderer is real; screen still == viewport in "
                           "headless (v1 is WebGL-only)")
        else:
            # GPU was configured-on but the effective launch is NOT GPU (nodriver
            # backend ignores it, headed no-op, or the host has no render node) —
            # surface it in the RESPONSE, not just the daemon log, so `--gpu` never
            # silently contradicts itself.
            from ..gpu import load_session_gpu
            if (load_session_gpu(profile_dir) or {}).get("on"):
                reason = ("nodriver backend (patchright-only in v1)" if backend == "nodriver"
                          else "headed (GPU is headless-only)" if not headless
                          else "no accessible /dev/dri/renderD* on this host")
                out["gpu_ignored"] = True
                out["note"] = f"GPU WebGL configured but not applied: {reason}"

        # 0.19.3: a scaled session traded the no_viewport default for a pinned
        # viewport — that's the whole mechanism, and a posture change the caller has
        # to know about. Reported on every scaled launch, whether the scale came
        # from this call or from a previously persisted display.json. Runs AFTER the
        # GPU block and APPENDS: both postures can be on at once, and a note that
        # silently replaced the other one would be worse than no note.
        def _note(msg):
            out["note"] = f"{out['note']} · {msg}" if out.get("note") else msg

        if out["scale"] > 1:
            vp = getattr(entry.session.page, "viewport_size", None) or {}
            out["screen_coherent"] = False
            out["viewport"] = vp or None
            _note(f"{out['scale']}x captures; viewport pinned to "
                  f"{vp.get('width')}x{vp.get('height')} (resize with "
                  f"`vb viewport W H` — the scale survives). This is a capture "
                  f"posture: device metrics are emulated, so screen == viewport. "
                  f"Use an unscaled session for walls.")
        else:
            # Configured-on but the effective launch is 1x — only the nodriver
            # backend can do that (connect_over_cdp can't set a context-creation
            # option). Surface it in the RESPONSE like gpu_ignored, never a silent
            # drop. Read from disk, not from this call's args, so a session that
            # persisted a scale earlier still reports the mismatch on a bare start.
            from ..display import load_session_display
            _want = (load_session_display(profile_dir) or {}).get("scale")
            if _want:
                out["scale_ignored"] = True
                _note(f"scale {_want}x configured but not applied: {backend} "
                      f"backend (deviceScaleFactor is a context-creation option; "
                      f"patchright-only)")
        # A configured binary the launch didn't use can only be the env default
        # on nodriver (a per-session pin there is refused before launch). Say so
        # rather than let `browser_binary: null` read as "not configured".
        if out["browser_binary"] is None:
            from ..browser_binary import ENV_BROWSER_BINARY
            _env_bin = (os.environ.get(ENV_BROWSER_BINARY) or "").strip()
            if _env_bin:
                out["browser_binary_ignored"] = True
                _note(f"{ENV_BROWSER_BINARY}={_env_bin} not applied: {backend} "
                      f"backend spawns its own Chrome (patchright-only)")
        # 0.20.0: persona — report what was applied, or why a configured one
        # wasn't (headed / scaled / nodriver), never a silent drop.
        _p = getattr(entry.session, "persona", None)
        if _p:
            out["persona"] = {"screen": "x".join(map(str, _p["screen"])),
                              "window": "x".join(map(str, _p["window"]))}
        else:
            from ..persona import load_session_persona
            if load_session_persona(profile_dir):
                reason = ("nodriver backend (patchright-only)" if backend == "nodriver"
                          else "headed (the real display owns screen/window)"
                          if not headless else "scaled capture posture "
                          "(viewport emulation owns the screen)")
                out["persona_ignored"] = True
                _note(f"persona configured but not applied: {reason}")
        return out

    # ─── session management ────────────────────────────────────────────

    @daemon.handler("session_new")
    async def _session_new(d, args):
        """Create a new on-disk session/profile dir without launching Chrome.

        Use `start --session NAME` (or `session_start`) to actually launch.
        Idempotent: re-creating an existing session is a no-op that reports
        `created=false, exists=true`.

        Wave 6.1b: if VIBATCHIUM_WARM ∈ {opportunistic, both} (default both),
        also schedules a background Chrome pre-spawn at this profile dir so
        a subsequent `start` call finds it warm. Pass `prewarm=false` to opt
        out per-call.
        """
        name = validate_name(args.get("name"), kind="session name")
        p = PROFILES_DIR / name
        existed = p.exists()
        p.mkdir(parents=True, exist_ok=True)
        if not existed:     # until a normal start, `start --ephemeral` may still have it
            mark_throwaway(p)
        prewarm_requested = args.get("prewarm", True)
        if prewarm_requested and not d.registry.has(name):
            # Prewarm matches what `start` will resolve to (0.6.4: headless
            # default), so the pre-spawned Chrome claims cleanly.
            d.registry.schedule_prewarm(name, p, headless=resolve_headless(args))
        return {
            "created": not existed, "exists": existed, "name": name,
            "path": str(p), "profile_dir": str(p),
            "running": d.registry.has(name),
            "prewarm_scheduled": prewarm_requested,
        }

    @daemon.handler("session_list")
    async def _session_list(d, args):
        """List every on-disk session + which are currently running."""
        return {
            "active": get_active_session_name(),
            "sessions": d.registry.list_all(),
            # 0.7.0: both budgets, so `vb session list` shows headroom.
            "budgets": d.registry.budgets(),
        }

    @daemon.handler("session_use")
    async def _session_use(d, args):
        name = validate_name(args.get("name"), kind="session name")
        if name not in list_session_names():
            raise ValueError(
                f"unknown session: {name!r} — create with `vb session new {name}`"
            )
        set_active_session_name(name)
        return {"active": name}

    @daemon.handler("session_switch")
    async def _session_switch(d, args):
        """Alias for session_use (familiar to users of other automation tools)."""
        return await d._handlers["session_use"](d, args)

    @daemon.handler("session_close")
    async def _session_close(d, args):
        """Stop Chrome for one session; profile dir is preserved on disk."""
        name = args.get("name") or current_session_ctx.get()
        # Close an ALREADY-REGISTERED session by its EXACT name without strict
        # validation. Internal underscore-prefixed sessions (_ex- explore, _iv-
        # interactive-view) are creatable via `start`/the `_session` field but
        # validate_name rejects a leading underscore — so without this they can't be
        # closed via session_close and LEAK (only the `stop` verb could close them).
        # A name that ISN'T a live session is still validated, so a genuinely
        # malformed/unknown name still gets a clean error.
        starts = d.registry.starting(name)
        if not d.registry.has(name) and starts is None:
            name = validate_name(name, kind="session name")
        closed = await d.registry.close(name)
        return {"closed": closed, "name": name,
                **({} if starts is None else {"note": "vb was still connecting to the browser, which goes on running"
                   if starts.attaches else "it was still starting: its browser ends in some seconds"})}

    @daemon.handler("session_close_all")
    async def _session_close_all(d, args):
        n = await d.registry.close_all()
        return {"closed": n}

    # ─── 0.7.0: session leases (advisory, TTL-bounded) ───────────────────
    @daemon.handler("session_lease")
    async def _session_lease(d, args):
        """Acquire (or renew) an exclusive advisory lease on a running session.

        While leased, session-scoped verbs and the disruptive registry verbs
        (stop / session_close / session_delete / proxy_* / geo_*) from a caller
        that doesn't present the token are refused with a `busy` error. Renewing
        as the current holder keeps the same token; `steal=true` overrides a
        lease held by someone else. The token is returned ONCE — store it and
        present it via `--lease-token` / VIBATCHIUM_LEASE.
        """
        name = validate_name(args.get("name") or current_session_ctx.get(),
                             kind="session name")
        entry = d.registry.get(name)
        if entry is None:
            raise RuntimeError(
                f"no running session {name!r} to lease — start it first")
        active = entry.lease_active()
        presented = _lease.holder_token_from_args(args)
        if (active is not None
                and not _lease._token_eq(presented, active["token"])
                and not args.get("steal")):
            raise RuntimeError(_lease.busy_message(active, name))
        granted = entry.lease_grant(args.get("owner") or "anonymous",
                                    args.get("ttl_s", _lease.LEASE_DEFAULT_TTL_S),
                                    presented=presented)
        log.info("lease-granted session=%s owner=%s", name, granted["owner"])
        return {"session": name, "token": granted["token"],
                "owner": granted["owner"], "expires_at": granted["expires_at"],
                "expires_in_s": max(0, int(granted["expires_at"] - time.time()))}

    @daemon.handler("session_release")
    async def _session_release(d, args):
        """Release a lease. The holder presents the token; `force=true` breaks
        any lease without it (operator override)."""
        name = validate_name(args.get("name") or current_session_ctx.get(),
                             kind="session name")
        entry = d.registry.get(name)
        if entry is None:
            return {"released": False, "session": name,
                    "reason": "no such running session"}
        active = entry.lease_active()
        if active is None:
            return {"released": False, "session": name, "reason": "not leased"}
        presented = _lease.holder_token_from_args(args)
        if (not _lease._token_eq(presented, active["token"])
                and not args.get("force")):
            raise RuntimeError(
                f"session {name!r} lease is held by {active['owner']!r}; present "
                f"the token or pass --force to break it")
        entry.lease_clear()
        log.info("lease-released session=%s owner=%s force=%s",
                 name, active["owner"], bool(args.get("force")))
        return {"released": True, "session": name, "owner": active["owner"]}

    @daemon.handler("session_lease_info")
    async def _session_lease_info(d, args):
        """Report the lease state for a session (never includes the token)."""
        name = validate_name(args.get("name") or current_session_ctx.get(),
                             kind="session name")
        entry = d.registry.get(name)
        if entry is None:
            return {"session": name, "running": False,
                    "leased": False, "lease": None}
        pub = _lease.lease_public(entry.lease_active())
        return {"session": name, "running": True,
                "leased": pub is not None, "lease": pub}

    # ─── Wave 6.2a: per-session proxy ──────────────────────────────────

    def _settings_dir(d, name: str, write: bool = False) -> Path:
        """Where the settings of this session are: in the profile it runs or is about to run on, which can
        have another name. Whoever writes there asks with ``write``: not while a start reads them."""
        entry = d.registry.peek(name) or d.registry.starting(name)
        folder = entry.profile_dir if entry else session_path(name)
        if write:
            d.registry.refuse_while_starting(folder)
            folder.mkdir(parents=True, exist_ok=True)
        return folder

    @daemon.handler("proxy_set")
    async def _proxy_set(d, args):
        """Persist a proxy URL for the current session. Takes effect on next start.

        URL forms:
          http://user:pass@host:port
          socks5://user:pass@host:port
          brightdata://customer-id:password@zone-name?country=us&session-id=X
          iproyal://user:pass@geo.iproyal.com:12321?country=us&sticky=7d
          decodo://user:pass@gate.decodo.com:7000?country=us
        """
        from ..proxy import save_session_proxy, parse as _parse, load_proxy_file
        from .registry import current_session_ctx as _ctx
        from ..proxy import ProxyParseError
        url = args.get("url")
        path = args.get("path")
        if path:
            url = load_proxy_file(fspolicy.check_read(path, verb="proxy_set"))
            # 0.19.4: never echo a FILE's contents back. ProxyParseError (and
            # urlparse's own errors) quote the offending URL, which made this
            # verb a read oracle for any 0600 file — exactly the secret ones.
            try:
                if not url:
                    raise ProxyParseError("empty")
                _parse(url)
            except Exception:  # noqa: BLE001
                raise ProxyParseError(
                    f"proxy file {path!r} did not contain a valid proxy URL "
                    f"(contents not shown)") from None
        if not url:
            raise ValueError("proxy_set requires url= or path=")
        # Validate before persisting (raises ProxyParseError on bad URL)
        _parse(url)
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        save_session_proxy(pdir, url)
        return {"set": True, "session": sname, "url_preview": _mask_url(url),
                "note": "takes effect on next `start` (close session first if running)"}

    @daemon.handler("proxy_clear")
    async def _proxy_clear(d, args):
        from ..proxy import save_session_proxy
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        save_session_proxy(pdir, None)
        return {"cleared": True, "session": sname}

    @daemon.handler("proxy_info")
    async def _proxy_info(d, args):
        """Report what proxy is configured + (if session running) the exit IP."""
        from ..proxy import load_session_proxy, parse as _parse
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        entry = d.registry.get(sname)
        pdir = _settings_dir(d, sname)
        url = load_session_proxy(pdir)
        out = {"session": sname, "configured": bool(url), "url_preview": None}
        if url:
            try:
                cfg = _parse(url)
                out["url_preview"] = _mask_url(url)
                out["server"] = cfg.get("server")
                out["has_auth"] = bool(cfg.get("username"))
            except Exception as exc:  # noqa: BLE001
                out["parse_error"] = str(exc)
        # If session is running, probe ipify.org through the browser
        if entry is not None:
            try:
                import time as _t
                t0 = _t.time()
                async with _awake(entry):
                    # Use a fresh page to avoid polluting the user's active page
                    page = await bounded(entry.session.context.new_page(), "new tab", 15)
                    try:
                        await page.goto("https://api.ipify.org?format=json",
                                         timeout=10_000, wait_until="domcontentloaded")
                        body = await bounded(page.evaluate("() => document.body.innerText"), "exit IP")
                        import json as _json
                        parsed = _json.loads(body)
                        out["exit_ip"] = parsed.get("ip")
                        out["latency_ms"] = int((_t.time() - t0) * 1000)
                    finally:
                        await bounded(page.close(), "closing the tab")
            except Exception as exc:  # noqa: BLE001
                out["exit_ip_error"] = str(exc)
        return out

    # ─── 0.6.11: per-session timezone/locale (geo) coherence ───────────

    @daemon.handler("geo_set")
    async def _geo_set(d, args):
        """Persist a timezone for the current session. Takes effect on next
        start. Set it to match a proxy's country so timezone / IP cohere (the
        host's clock behind a foreign proxy IP is a loud bot tell).

        Distinct from the runtime `geolocation` (lat/lng) override — this is a
        launch-time, persisted config like `proxy set`. (navigator.language is
        intentionally NOT overridden — it can't reach worker threads without a
        main-vs-worker mismatch; see geo.py.)

        Args: `country` (ISO-2, resolves to a representative timezone) and/or an
        explicit `timezone_id` (IANA), which overrides the country lookup.
        """
        from ..geo import resolve_geo, save_session_geo
        from .registry import current_session_ctx as _ctx
        geo = resolve_geo(
            country=args.get("country"),
            timezone_id=args.get("timezone_id"),
        )
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        save_session_geo(pdir, geo)
        return {"set": True, "session": sname,
                "timezone_id": geo.get("timezone_id"),
                "note": "takes effect on next `start` (close session first if running)"}

    @daemon.handler("geo_clear")
    async def _geo_clear(d, args):
        from ..geo import save_session_geo
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        save_session_geo(pdir, None)
        return {"cleared": True, "session": sname}

    @daemon.handler("geo_info")
    async def _geo_info(d, args):
        """Show the configured timezone + (if running) what the browser actually
        reports — proving the override took."""
        from ..geo import load_session_geo
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        entry = d.registry.get(sname)
        pdir = _settings_dir(d, sname)
        geo = load_session_geo(pdir)
        out = {"session": sname, "configured": bool(geo),
               "timezone_id": (geo or {}).get("timezone_id")}
        if entry is not None:
            try:
                async with _awake(entry):
                    live = await bounded(entry.session.page.evaluate(
                        "() => ({tz: Intl.DateTimeFormat().resolvedOptions().timeZone,"
                        " offset: new Date().getTimezoneOffset()})"), "timezone probe")
                out["browser_timezone"] = live.get("tz")
                out["browser_utc_offset_min"] = live.get("offset")
            except Exception as exc:  # noqa: BLE001
                out["browser_probe_error"] = str(exc)
        return out

    # ─── 0.13.0: headless GPU WebGL ────────────────────────────────────

    @daemon.handler("gpu_set")
    async def _gpu_set(d, args):
        """Persist GPU WebGL on/off for the current session (the only opt-in path,
        alongside `start --gpu`). Takes effect on next `start` (close the session first
        if running). Flipping a logged-in account's renderer is a deliberate one-time
        device-change signal — do it knowingly, and not on more than one same-box
        account until de-twinning lands (see CHANGELOG honest scope)."""
        from ..gpu import (save_session_gpu, load_session_gpu, gpu_available,
                           render_nodes, VALID_GPU_NODES, egl_vendor_for_node,
                           available_gpu_nodes)
        from .registry import current_session_ctx as _ctx
        on = bool(args.get("on", True))
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        # De-twin node: validate; merge — preserve the existing node when `--node`
        # isn't passed, so `gpu set --off`/`--on` toggles don't wipe the pin.
        node = args.get("node")
        if node is not None:
            node = str(node).strip().lower()
            if node not in VALID_GPU_NODES:
                raise ValueError(
                    f"unknown gpu node {node!r}; valid: {sorted(VALID_GPU_NODES)}")
            if node == "default":
                node = None
        else:
            node = (load_session_gpu(pdir) or {}).get("node")
        save_session_gpu(pdir, {"on": on, "node": node})
        out = {"set": True, "on": on, "node": node, "session": sname,
               "note": "takes effect on next `start` (close session first if running)"}
        if on and not gpu_available():
            out["warning"] = ("no accessible /dev/dri/renderD* on this host — will "
                              "degrade to SwiftShader at launch")
            out["render_nodes"] = render_nodes()
        if on and node and egl_vendor_for_node(node) is None:
            out["node_warning"] = (f"gpu node {node!r} has no matching EGL vendor on "
                                   f"this host — will use the default GPU")
            out["available_nodes"] = available_gpu_nodes()
        return out

    @daemon.handler("gpu_clear")
    async def _gpu_clear(d, args):
        from ..gpu import save_session_gpu
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        pdir = _settings_dir(d, sname, write=True)
        save_session_gpu(pdir, None)
        return {"cleared": True, "session": sname}

    @daemon.handler("gpu_info")
    async def _gpu_info(d, args):
        """Show configured (gpu.json) + effective (resolve_gpu) GPU mode, host
        capability, and — if running — the LIVE WebGL renderer the browser actually
        reports (proving the flag took, or catching a silent software fallback). Also
        surfaces the residual `screen==viewport` incoherence (WebGL-only v1)."""
        from ..gpu import (load_session_gpu, resolve_gpu, resolve_gpu_node,
                           gpu_available, render_nodes, renderer_is_real,
                           available_gpu_nodes, WEBGL_PROBE)
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        entry = d.registry.get(sname)
        pdir = _settings_dir(d, sname)
        cfg = load_session_gpu(pdir)
        out = {"session": sname,
               "configured": None if cfg is None else cfg["on"],
               "effective": resolve_gpu(pdir, name=sname),
               "configured_node": (cfg or {}).get("node"),
               "effective_node": resolve_gpu_node(pdir, name=sname),
               "available_nodes": available_gpu_nodes(),
               "host_gpu_available": gpu_available(),
               "render_nodes": render_nodes()}
        if entry is not None:
            out["launched_gpu"] = bool(getattr(entry.session, "gpu", False))
            out["launched_gpu_node"] = getattr(entry.session, "gpu_node", None)
            # Live renderer probe.
            try:
                async with _awake(entry):
                    r = await bounded(entry.session.page.evaluate(WEBGL_PROBE), "WebGL probe")
                out["renderer"] = r.get("renderer")
                out["renderer_vendor"] = r.get("vendor")
                out["renderer_is_real"] = renderer_is_real(r.get("renderer"))
                if r.get("err"):
                    out["renderer_error"] = r["err"]
                # Honest residual: v1 fixes WebGL only; screen still == viewport in
                # headless (see FP-DIVERSITY Phase 2 / VIBATCHIUM_FP_VIEWPORT).
                if out.get("launched_gpu"):
                    out["screen_coherent"] = False
                    out["note"] = ("WebGL renderer is real; screen still == viewport "
                                   "in headless (v1 is WebGL-only)")
            except Exception as exc:  # noqa: BLE001
                out["renderer_probe_error"] = str(exc)
        return out

    # ─── 0.20.0: persona (per-identity screen/window/GPU-node de-twin) ──

    def _persona_pdir(d, args):
        """The profile dir a persona verb configures: an explicit ``profile``
        (resolved exactly like `start --profile`), else the RUNNING session's
        actual profile dir (which a `start --profile <dir>` may have pointed
        anywhere), else the session's managed dir."""
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        entry = d.registry.get(sname)
        raw = args.get("profile")
        if raw:
            p = Path(raw)
            fspolicy.check_profile_dir(
                p if p.is_absolute() else PROFILES_DIR / raw,
                managed_root=PROFILES_DIR)
            pdir = p if p.is_absolute() else PROFILES_DIR / raw
            if entry is not None and os.path.realpath(entry.profile_dir) != \
                    os.path.realpath(pdir):
                entry = None      # a different profile: not this live browser
            return sname, entry, pdir
        return sname, entry, _settings_dir(d, sname)

    @daemon.handler("persona_set")
    async def _persona_set(d, args):
        """Turn the persona posture on (creating the profile's persona ONCE) or
        off. `reroll` draws a fresh persona — a device change for a logged-in
        account, so only on purpose. Takes effect on the next `start` (or the
        next self-heal relaunch of a running session). `profile` targets a
        `start --profile <dir>` profile when the session isn't running."""
        from ..persona import ensure_session_persona, save_session_persona
        sname, entry, pdir = _persona_pdir(d, args)
        on = bool(args.get("on", True))
        d.registry.refuse_while_starting(pdir)
        if not on:
            save_session_persona(pdir, None)
            return {"set": True, "on": False, "session": sname,
                    "profile": str(pdir),
                    "note": "takes effect on next `start` (close session first if running)"}
        p = ensure_session_persona(pdir, reroll=bool(args.get("reroll")))
        out = {"set": True, "on": True, "session": sname, "profile": str(pdir),
               "persona": {"screen": "x".join(map(str, p["screen"])),
                           "work_area": p["work_area"], "shell": p["shell"],
                           "window": "x".join(map(str, p["window"])),
                           "position": p["position"], "gpu_node": p["gpu_node"]},
               "note": "takes effect on next `start` (close session first if running)"}
        if p["gpu_node"]:
            out["gpu_note"] = ("gpu_node applies only when GPU is on (`vb gpu set "
                               "--on`) and gpu.json pins no node itself")
        return out

    @daemon.handler("persona_info")
    async def _persona_info(d, args):
        from ..persona import load_session_persona
        sname, entry, pdir = _persona_pdir(d, args)
        p = load_session_persona(pdir)
        out = {"session": sname, "profile": str(pdir),
               "configured": p is not None, "persona": p}
        if entry is not None:
            out["launched_persona"] = getattr(entry.session, "persona", None) is not None
        return out

    # ─── Wave 6.1c: session checkpoint / restore ───────────────────────

    @daemon.handler("checkpoint_save")
    async def _checkpoint_save(d, args):
        """Snapshot the current session: tabs (url + scroll_y + title) +
        storage_state (cookies + LS + SS) + viewport. Writes to
        <profile_dir>/checkpoints/<name>.json.

        For a session that's currently logged in, a checkpoint captures
        everything needed to recreate the same logged-in state later, even
        in a different session.
        """
        import json as _json
        import time as _time
        from .registry import current_session_ctx as _ctx
        name = validate_name(args.get("name") or "default", kind="checkpoint name")
        sname = _ctx.get()
        entry = d.registry.get(sname)
        if entry is None:
            raise RuntimeError(f"no running session {sname!r}")
        s = entry.session
        # Capture tabs
        tabs = []
        for p in s.context.pages:
            if p.is_closed():
                continue
            try:
                title = await bounded(p.title(), "tab title")
            except Exception:  # noqa: BLE001
                title = ""
            try:
                scroll_y = await bounded(p.evaluate("() => window.scrollY"), "scroll position")
            except Exception:  # noqa: BLE001
                scroll_y = 0
            tabs.append({"url": p.url, "title": title, "scroll_y": scroll_y})
        # Capture storage state (cookies + per-origin LS/SS)
        storage_state = await bounded(s.context.storage_state(), "saved logins", 60)
        # Viewport
        viewport = s.page.viewport_size or {}
        doc = {
            "version": 1,
            "ts": _time.time(),
            "session_source": sname,
            "viewport": viewport,
            "tabs": tabs,
            "storage_state": storage_state,
        }
        cp_dir = secure_mkdir(entry.profile_dir / "checkpoints")
        path = cp_dir / f"{name}.json"
        secure_write(path, _json.dumps(doc, indent=2))
        return {"saved": True, "name": name, "path": str(path),
                "tabs": len(tabs), "cookies": len(storage_state.get("cookies", [])),
                "bytes": path.stat().st_size}

    @daemon.handler("checkpoint_load")
    async def _checkpoint_load(d, args):
        """Restore a checkpoint into the current session.

        Apply storage_state, re-open tabs, restore viewport. The checkpoint's
        source session is recorded so cross-session loads can be detected
        (e.g. loading a 'work' checkpoint into 'work-2' for a clone).

        Cross-tab restoration strategy:
          - Close all currently-open tabs except the first
          - Navigate the first to the saved tab[0].url
          - For tabs[1:], open new pages and navigate them
          - Apply scroll position last (per tab)
        """
        import json as _json
        from .registry import current_session_ctx as _ctx
        name = validate_name(args.get("name") or "default", kind="checkpoint name")
        from_session = args.get("from_session")  # optional: load from another session's profile
        if from_session is not None:
            from_session = validate_name(from_session, kind="from_session")

        sname = _ctx.get()
        entry = d.registry.get(sname)
        if entry is None:
            raise RuntimeError(f"no running session {sname!r}")
        s = entry.session

        # Resolve checkpoint path: by default look in current session's profile;
        # `from_session` reads from a different session's profile dir.
        if from_session:
            src_entry = d.registry.get(from_session)
            if src_entry is None:
                from .paths import PROFILES_DIR
                src_dir = PROFILES_DIR / from_session
            else:
                src_dir = src_entry.profile_dir
        else:
            src_dir = entry.profile_dir
        cp_path = src_dir / "checkpoints" / f"{name}.json"
        if not cp_path.exists():
            raise FileNotFoundError(f"no checkpoint {name!r} at {cp_path}")
        doc = _json.loads(cp_path.read_text())

        # 1. Apply storage_state via the existing restore handler logic.
        try:
            restored = await d._handlers["storage_restore"](d, {"state": doc.get("storage_state", {})})
            failed = restored.get("failed")
        except NothingRestored as exc:      # the tabs are still to come
            failed = exc.failed

        # 2. Tabs
        tabs = doc.get("tabs", [])
        if tabs:
            # Close all tabs except the first one
            for p in list(s.context.pages)[1:]:
                try:
                    await p.close()
                except Exception:  # noqa: BLE001
                    pass
            # Navigate the first tab
            # A checkpoint file is data; its tab URLs get the same navigation
            # policy as `go` (refused up front, before any tab is touched).
            for tab in tabs:
                fspolicy.check_nav_url(tab.get("url"), verb="checkpoint_load")
            first = s.context.pages[0] if s.context.pages else await s.context.new_page()
            s.page = first
            try:
                await first.goto(tabs[0]["url"], wait_until="domcontentloaded",
                                  timeout=30_000)
                if tabs[0].get("scroll_y"):
                    await bounded(
                        first.evaluate(f"() => window.scrollTo(0, {int(tabs[0]['scroll_y'])})"),
                        "scroll restore")
            except Exception:  # noqa: BLE001
                pass
            # Open additional tabs
            for tab in tabs[1:]:
                np = await s.context.new_page()
                try:
                    await np.goto(tab["url"], wait_until="domcontentloaded",
                                   timeout=30_000)
                    if tab.get("scroll_y"):
                        await bounded(
                            np.evaluate(f"() => window.scrollTo(0, {int(tab['scroll_y'])})"),
                            "scroll restore")
                except Exception:  # noqa: BLE001
                    pass

        # 3. Viewport
        vp = doc.get("viewport") or {}
        if vp.get("width") and vp.get("height"):
            try:
                await bounded(s.page.set_viewport_size({"width": int(vp["width"]),
                                                  "height": int(vp["height"])}),
                              "viewport", 30)
            except Exception:  # noqa: BLE001
                pass

        _invalidate_snapshot(d)
        return {
            "loaded": True, "name": name,
            "tabs_restored": len(tabs),
            "from_session": doc.get("session_source", from_session or sname),
            "to_session": sname,
            **({"failed": failed} if failed else {}),
        }

    @daemon.handler("checkpoint_list")
    async def _checkpoint_list(d, args):
        """List checkpoints for the current (or named) session."""
        import json as _json
        from_session = args.get("from_session")
        if from_session is not None:
            from_session = validate_name(from_session, kind="from_session")
        from .registry import current_session_ctx as _ctx
        sname = from_session or _ctx.get()
        if from_session:
            from .paths import PROFILES_DIR
            cp_dir = PROFILES_DIR / from_session / "checkpoints"
        else:
            cp_dir = _settings_dir(d, sname) / "checkpoints"
        if not cp_dir.exists():
            return {"session": sname, "checkpoints": []}
        out = []
        for f in sorted(cp_dir.glob("*.json")):
            try:
                doc = _json.loads(f.read_text())
                out.append({
                    "name": f.stem, "ts": doc.get("ts"),
                    "tabs": len(doc.get("tabs", [])),
                    "cookies": len(doc.get("storage_state", {}).get("cookies", [])),
                    "bytes": f.stat().st_size,
                })
            except Exception:  # noqa: BLE001
                pass
        return {"session": sname, "checkpoints": out}

    @daemon.handler("checkpoint_delete")
    async def _checkpoint_delete(d, args):
        name = validate_name(args.get("name"), kind="checkpoint name")
        from .registry import current_session_ctx as _ctx
        sname = _ctx.get()
        folder = _settings_dir(d, sname)
        d.registry.refuse_while_starting(folder)
        cp = folder / "checkpoints" / f"{name}.json"
        if not cp.exists():
            return {"deleted": False, "name": name}
        cp.unlink()
        return {"deleted": True, "name": name}

    @daemon.handler("session_delete")
    async def _session_delete(d, args):
        """Delete a profile dir on disk. Refuses if the session is running,
        active, or is the special 'default'."""
        name = args.get("name")
        # Same rationale as session_close: allow deleting an EXISTING profile (or live
        # session) by exact name without strict validation, so an internal
        # underscore-prefixed profile (_ex-/_iv-) can be cleaned up. Validate only a
        # name that identifies neither a live session nor an on-disk profile.
        #
        # The membership test must come from `list_session_names`, NOT from
        # `session_dir`: that helper CREATES the directory it is asked about
        # (paths.py), so `session_dir(name).exists()` is unconditionally true and
        # silently disabled validation for every name — including `../../x`,
        # which `delete_profile_dir` would then rmtree outside PROFILES_DIR.
        # Listing real directory entries cannot match a traversal.
        if not (name and (d.registry.has(name) or name in list_session_names())):
            name = validate_name(args.get("name"), kind="session name")
        if name == get_active_session_name():
            raise ValueError(f"session {name!r} is active — switch first")
        deleted = await d.registry.delete_profile_dir(name)
        return {"deleted": deleted, "name": name}

    # ─── profile management (legacy aliases for session_* ─ 1:1 model) ──

    @daemon.handler("profile_list")
    async def _profile_list(d, args):
        return {
            "active": get_active_session_name(),
            "profiles": list_session_names(),
        }

    @daemon.handler("profile_new")
    async def _profile_new(d, args):
        return await d._handlers["session_new"](d, args)

    @daemon.handler("profile_use")
    async def _profile_use(d, args):
        res = await d._handlers["session_use"](d, args)
        return {**res, "note": "takes effect on next `start`"}

    @daemon.handler("profile_delete")
    async def _profile_delete(d, args):
        name = args.get("name")
        if name == get_active_session_name():
            raise ValueError(f"profile {name!r} is active — switch first")
        return await d._handlers["session_delete"](d, args)

    @daemon.handler("clean")
    async def _clean(d, args):
        """One-shot housekeeping — reclaim disk from six sources:

          profiles : stale per-run profile dirs (idle ≥ older_than seconds)
          cache_mirror : XDG cache twins nothing can reach any more — either
                     the profile is gone, or it has relaunched under the
                     --disk-cache-dir pin and left this one behind
          locks    : leftover Chrome SingletonLock/Socket/Cookie files in
                     non-running profiles (these cause 'profile already in
                     use' launch failures)
          cache    : regenerable caches (vision-cache, observe-cache,
                     screenshots/, explores/) — NOT the vision-spend ledger
          logs     : truncate daemon.log to its last log_keep_bytes
          profile_caches : in the other profiles that nobody has used for older_than
                     seconds, what Chrome builds again. The daemon does this by
                     itself once a day, after 14 days

        Dry-run by default — pass apply=true to actually delete. Never deletes
        the 'default' profile or that of the active session, and never touches
        one in use. HAR/network captures go to user-chosen paths, so they're out of
        scope. Returns a per-category {count, bytes} report.
        """
        import shutil as _shutil
        import time as _time
        from .paths import CACHE_DIR, LOG_PATH, cache_mirror_dir

        apply = bool(args.get("apply"))
        ot = args.get("older_than")
        older_than = float(ot) if ot is not None else 14 * 86400.0
        keep = set(args.get("keep") or [])
        log_keep_bytes = int(args.get("log_keep_bytes", 256 * 1024))
        now = _time.time()
        active = get_active_session_name()

        def in_use(name: str) -> bool:      # asked anew for each, right before it is touched
            return d.registry.in_use(PROFILES_DIR / name)
        protected = {DEFAULT_SESSION_NAME, active, *keep}
        cats: dict = {}

        # ── stale profile dirs (by idle age) ──
        if args.get("profiles", True):
            names, total = [], 0
            for row in d.registry.list_all():
                name = row["name"]
                if name in protected or in_use(name):
                    continue
                la = row.get("last_active")
                if la is None or (now - la) < older_than:
                    continue
                total += _caches.dir_size(PROFILES_DIR / name)
                names.append(name)
                if apply:
                    try:
                        await d.registry.delete_profile_dir(name)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("clean: profile %s: %s", name, exc)
            cats["profiles"] = {"count": len(names), "bytes": total,
                                "names": sorted(names)}

        # ── superseded XDG cache twins ──
        # 0.18.13: profiles created before --disk-cache-dir was pinned left a
        # cache at $XDG_CACHE_HOME/vibatchium/profiles/<name>, which `clean`
        # could not see because it looked exclusively at the config side. Two
        # populations qualify: twins whose profile is gone (orphans), and twins
        # whose profile has since relaunched under the pin, which makes the old
        # cache unreachable by Chrome and unreclaimable by anything else.
        if args.get("cache_mirror", True):
            mirror_root = cache_mirror_dir(PROFILES_DIR)
            names, total = [], 0
            for twin in (sorted(mirror_root.iterdir())
                         if mirror_root and mirror_root.is_dir() else ()):
                name = twin.name
                if not twin.is_dir() or twin.is_symlink():
                    continue
                if name in protected or in_use(name):
                    continue
                # A surviving profile does NOT make its twin live. Once a
                # session has launched under the pin its cache is inside the
                # profile and the twin is dead weight — which is the bulk of
                # the leak, because the biggest twins belong to the sessions
                # that run most. ChromeCache/ inside the profile is the proof
                # that a pinned launch happened; without it we cannot tell a
                # legacy cache from one Chrome is still writing, so we leave it. `in_use` above already spared anything running.
                pdir = PROFILES_DIR / name
                if pdir.exists() and not (pdir / "ChromeCache").exists():
                    continue
                # The twin's own mtime is a CREATION stamp — Chrome writes into
                # Cache_Data without touching the parent, so a directory in
                # active use can look years idle. Age off the block file.
                probe = twin / "Default" / "Cache" / "Cache_Data"
                try:
                    stamp = (probe if probe.exists() else twin).stat().st_mtime
                except OSError:
                    continue
                if (now - stamp) < older_than:
                    continue
                total += _caches.dir_size(twin)
                names.append(name)
                if apply:
                    try:
                        _shutil.rmtree(twin)
                    except OSError as exc:
                        log.warning("clean: cache mirror %s: %s", name, exc)
            cats["cache_mirror"] = {"count": len(names), "bytes": total,
                                    "names": sorted(names)}

        # ── stale Chrome lock files (non-running profiles only) ──
        if args.get("locks", True):
            lock_names = ("SingletonLock", "SingletonSocket", "SingletonCookie")
            count, total = 0, 0
            for name in list_session_names():
                if in_use(name):
                    continue  # a live/warming profile legitimately holds its lock
                pdir = PROFILES_DIR / name
                for lk in lock_names:
                    f = pdir / lk
                    try:
                        if not (f.is_symlink() or f.exists()):
                            continue
                        try:
                            total += f.lstat().st_size
                        except OSError:
                            pass
                        count += 1
                        if apply:
                            f.unlink(missing_ok=True)
                    except OSError:
                        continue
            cats["locks"] = {"count": count, "bytes": total}

        # ── regenerable caches (never the vision-spend ledger) ──
        if args.get("cache", True):
            targets = [CACHE_DIR / "vision-cache.json",
                       CACHE_DIR / "observe-cache.json",
                       CACHE_DIR / "explores",
                       CACHE_DIR / "screenshots"]
            items, total = [], 0
            for t in targets:
                if not t.exists():
                    continue
                total += _caches.dir_size(t) if t.is_dir() else _file_size(t)
                items.append(t.name)
                if apply:
                    try:
                        if t.is_dir():
                            _shutil.rmtree(t)
                        else:
                            t.unlink(missing_ok=True)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("clean: cache %s: %s", t, exc)
            cats["cache"] = {"count": len(items), "bytes": total, "items": items}

        # ── daemon log ──
        if args.get("logs", True):
            before = _file_size(LOG_PATH)
            # apply=False computes the exact post-truncation size without
            # writing, so the dry-run report matches what --apply reclaims.
            after = _truncate_log_tail(LOG_PATH, log_keep_bytes, apply=apply)
            cats["logs"] = {"bytes_before": before, "bytes_after": after,
                            "reclaimed": max(0, before - after)}

        # Last, because the registry's lock is free meanwhile: sessions start.
        if args.get("profile_caches", True):
            async with d.registry.mutate_lock.held(), d.registry.mutate_lock.given_back():
                cleared = await _caches.clear(d.registry, PROFILES_DIR, idle_s=older_than, apply=apply,
                                              keep=keep | set(cats.get("profiles", {}).get("names", ())))
            cats["profile_caches"] = {"count": len(cleared), "bytes": sum(cleared.values()), "names": sorted(cleared)}

        total_bytes = sum(cats.get(k, {}).get("bytes", 0)
                          for k in ("profiles", "cache_mirror", "locks", "cache", "profile_caches"))
        total_bytes += cats.get("logs", {}).get("reclaimed", 0)
        return {"dry_run": not apply, "categories": cats,
                "total_bytes": total_bytes}

    @daemon.handler("attach")
    async def _attach(d, args):
        """Attach to an existing Chrome via CDP and register it as a session."""
        name = current_session_ctx.get()
        if d.registry.has(name):
            raise RuntimeError(f"session {name!r} already active — stop first")
        cdp_url = args.get("cdp_url") or "http://localhost:9222"
        await d.registry.attach(name, cdp_url)
        return {"attached": True, "mode": "attach", "cdp_url": cdp_url, "session": name}

    @daemon.handler("stop")
    async def _stop(d, args):
        """Stop Chrome for the current session. Daemon stays up.

        Use `session_close NAME` to stop a non-active session, or
        `session_close_all` to stop everything.
        """
        name = current_session_ctx.get()
        closed = await d.registry.close(name)
        if not closed:
            return {"already_stopped": True, "session": name}
        return {"stopped": True, "session": name}

    @daemon.handler("status")
    async def _status(d, args):
        """Report on the active session + the registry's running set."""
        from .. import __version__
        name = current_session_ctx.get()
        entry = d.registry.get(name)
        return {
            "running": entry is not None,
            "session": name,
            "mode": entry.session.mode if entry else None,
            "pid": os.getpid(),
            "version": __version__,
            # 0.19.1: when this daemon booted (epoch seconds) and where its
            # code was imported FROM. Both exist for one reason: on an editable
            # / git-checkout install `git pull` changes the source without
            # changing __version__, so the version compare cannot see the skew.
            # `started_at` vs the package's newest source mtime can.
            # `source` also answers the other half of the venv maze — which
            # interpreter's site-packages actually decides whether the optional
            # extras (curl_cffi for fetch/search) are importable, since that is
            # a property of the DAEMON's venv, not the caller's.
            "started_at": d._started_at,
            "source": _package_root(),
            "python": sys.executable,
            "running_sessions": d.registry.list_running(),
            "starting": d.registry.starting(name) is not None,
            # 0.7.0 self-heal: how many times THIS session auto-recovered from a
            # Chrome renderer crash, and when (epoch seconds, None if never).
            "recovered": entry.recovered if entry else 0,
            "last_recovered_at": entry.last_recovered_at if entry else None,
            # 0.16.0 idle-freeze: whether this session's pages are currently
            # lifecycle-frozen for being parked (status is an UNLOCKED verb —
            # it reports truthfully and does not thaw; the next session verb
            # thaws before running).
            "idle_frozen": entry.frozen if entry else False,
            # Is a verb in flight on this session right now? Without this, a
            # session that is merely BUSY is indistinguishable from one that is
            # wedged: every later verb queues on entry.lock while `status`
            # (unlocked) keeps answering cheerfully, so the only way to tell was
            # to guess. A killed or timed-out client leaves its handler running,
            # which is exactly when you need to know.
            "busy": entry.lock.locked() if entry else False,
            # 0.7.0 cap relief: persistent + ephemeral budget usage.
            "budgets": d.registry.budgets(),
        }

    # ─── Wave 7.7.5: high-level "just works" verbs ───────────────────────

    @daemon.handler("expect")
    async def _expect(d, args):
        """0.8.0 (Vibium lesson): a one-call verification GATE.

        Composes the existing wait / state / text / url primitives — plus a
        native Cloudflare/DataDome challenge-wall check (by page title) — into a
        single {passed, failures[]} verdict, so an agent can assert "did my
        action land / did I get challenge-walled" without stitching 4-5 calls.
        Every leg is OPTIONAL; only the ones you pass are checked.

        Args:
          target/ref     (str)  element to assert — @eN / @text: / @label: / CSS
          state          (str)  expected element state (default 'visible' when a
                                target is given): visible|hidden|attached|detached
                                (the states Playwright's wait_for supports)
          text_contains  (str)  page text must contain this substring
          url_contains   (str)  current URL must contain this substring
          allow_walled   (bool) if false (default), a detected challenge wall is a failure
          timeout_ms     (int)  how long to wait for the element, and for the text and
                                the address together (default 10000)
          screenshot     (str)  auto (default: capture on failure) | always | never

        Returns:
          {passed, failures:[{check, expected, actual}], walled?, url,
           screenshot_b64?, screenshot_reason?}
        """
        s = _need_session(d)
        timeout = int(args.get("timeout_ms", 10_000))
        end = time.monotonic() + timeout / 1000
        failures: list[dict] = []

        target = args.get("target") or args.get("ref")
        if target:
            state = args.get("state", "visible")
            try:
                loc = _resolve_target(d, target)
                await loc.first.wait_for(state=state, timeout=timeout)    # like `wait selector`
            except Exception as exc:  # noqa: BLE001
                failures.append({"check": "element_state", "expected": f"{target} {state}",
                                 "actual": f"{type(exc).__name__}"})
                if s.pulse is not None and (why := await s.pulse.silence(s.page)):
                    failures[-1]["actual"] = why
                    return {"passed": False, "failures": failures, "url": s.page.url}

        failures += await _until_it_holds(d, s, args.get("url_contains"), args.get("text_contains"),
                                          0 if failures else end - time.monotonic())
        cur_url = s.page.url
        if failures and s.pulse is not None and (why := await s.pulse.silence(s.page)):
            failures[-1]["actual"] = why
            return {"passed": False, "failures": failures, "url": cur_url}

        # Native stealth signal: a Cloudflare/DataDome challenge wall (by title).
        # NOTE: this is title-based challenge detection, not generic login-wall
        # detection — a /login redirect won't match; use url_contains for that.
        from . import backends as _backends
        wall = title = None
        with contextlib.suppress(Exception):
            title = await bounded(s.page.title(), "page title", 5)
            wall = _backends.is_walled(title, None) or await _backends.check_page(s.page)
        if (wall or title is None) and not args.get("allow_walled", False):
            failures.append({"check": "not_walled", "expected": "no wall",
                             "actual": f"{wall}-walled" if wall else
                             "unknown: the page didn't answer the question for its title"})

        passed = not failures
        out = {"passed": passed, "failures": failures, "url": cur_url}
        if wall:
            out["walled"] = wall

        shot_mode = str(args.get("screenshot", "auto")).strip().lower()
        if isinstance(args.get("screenshot"), bool):
            shot_mode = "always" if args["screenshot"] else "never"
        take = shot_mode == "always" or (shot_mode == "auto" and not passed)
        if take:
            try:
                shot = await d._handlers["screenshot"](d, {"full_page": False})
                if isinstance(shot, dict) and shot.get("png_b64"):
                    out["screenshot_b64"] = shot["png_b64"]
                    out["screenshot_reason"] = "requested" if passed else "failure-evidence"
            except Exception as exc:  # noqa: BLE001
                out["screenshot_error"] = f"{type(exc).__name__}: {exc}"
        return out

    async def _until_it_holds(d, s, want_url, want_text, seconds: float) -> list[dict]:
        """Look until the address and the text are as wanted, both at once, or the time is over.
        Returns what is wrong then."""
        end = time.monotonic() + seconds
        while True:
            wrong = []
            if want_url and want_url not in s.page.url:
                wrong.append({"check": "url_contains", "expected": want_url, "actual": s.page.url})
            if want_text:
                actual = None
                try:
                    try:
                        text = await bounded(_read_text(s.target), "text", max(1.0, end - time.monotonic()))
                    except TimeoutError:
                        if s.pulse is None or await s.pulse.silence(s.page):
                            raise
                        text = await bounded(_read_text(s.target), "text", 30)      # only long or slow
                    if want_text not in text:
                        actual = "not present"
                except Exception as exc:  # noqa: BLE001
                    actual = f"read-failed: {type(exc).__name__}"
                if actual:
                    wrong.append({"check": "text_contains", "expected": want_text, "actual": actual})
            left = end - time.monotonic()
            if not wrong or left <= 0:
                return wrong
            if wrong[-1]["check"] == "text_contains":
                # Wait in the page, not by reading again and again.
                with contextlib.suppress(Exception):
                    await bounded(s.target.wait_for_function(
                        "t => document.body && document.body.innerText.includes(t)", arg=want_text,
                        polling=200, timeout=min(left, 2) * 1000), "expect", min(left, 2) + 0.5)
            await asyncio.sleep(0.1)

    async def _open_and_read(d, url, read):
        """`go`, and what `await read()` gives. If Cloudflare checks the browser by itself, wait for the
        page behind that, and make sure that the text and all else are of the same page."""
        await d.get_away(d.registry.peek(current_session_ctx.get()), url)
        s = _need_session(d)
        waited_ms = 0
        with MainPage(s) as main:
            def there():
                """The tab and the answer that a reading now would be about."""
                return s.page, main.newest if s.page is main.page else None

            async def report(settle=True):
                """What `go` would say about the page that is there now, and which it is."""
                if s.page is main.page:
                    await main.arrived()
                settled = None
                if settle:
                    loaded = True
                    try:
                        await s.page.wait_for_load_state("domcontentloaded", timeout=10_000)
                    except Exception:  # noqa: BLE001
                        loaded = False
                    settled = await wait_settled(s.page) and loaded
                about = there()
                if about[0] is main.page:
                    res = await _nav_report(d, s, main.shown.status if main.shown else None,
                                            settled, check=main.is_check)
                else:       # a window that the page opened: its status isn't known
                    res = await _nav_report(d, s, None, settled)
                return res, about

            go_res, about = await d._handlers["go"](d, {"url": url}), there()
            if s.page is main.page and (main.saw_check or go_res.get("walled") == "cloudflare"):
                waited_ms = await main.wait_out()
                if waited_ms or main.saw_check:
                    go_res, about = await report(settle=not main.gave_up)
            for n in range(6):
                text = error = None
                try:
                    text = await read()
                except Exception as exc:  # noqa: BLE001
                    error = exc
                if about[0] is main.page:
                    await main.still_there()
                now = there()
                if now[0] is about[0] and now[1] is about[1]:
                    if error is not None:
                        raise error
                    return go_res, text, waited_ms, main.wants_click
                # Another page came while this one was read. If that goes on, be quick.
                go_res, about = await report(settle=n == 0)
            raise RuntimeError("the page keeps loading itself, so it could not be read")

    daemon.open_and_read = lambda url, read: _open_and_read(daemon, url, read)

    @daemon.handler("explore")
    async def _explore(d, args):
        """One-call "go look at this URL and tell me what's there."

        Does: verify_url (DNS pre-check) → auto-start session if needed
        → go → extract text → optionally a fallback screenshot → optionally
        close session. Closes the most common "I just want to look at a page"
        workflow into a single MCP call instead of 4-6.

        TEXT-FIRST: the page text is the payload. A screenshot is captured only
        as a FALLBACK when the text path can't deliver — never by default — so
        the common case stays fast and doesn't flood the caller with base64.

        Args:
          url            (str)  target URL — required
          intent         (str)  optional natural-language description of
                                what to look for (not used in v0, future
                                hook for `act` integration)
          keep_open      (bool) leave session open for follow-up calls
                                (default: false — auto-close after extract)
          screenshot     (str)  "auto" (default) | "always"/true | "never"/false.
                                auto = capture ONLY when the page yields no
                                usable text (canvas/image/blank SPA/render fail).
          full_page      (bool) full-page screenshot vs viewport, when one is
                                captured (default: false — viewport is cheaper)
          min_text_chars (int)  the auto-fallback threshold (default: 64)
          skip_verify    (bool) skip the verify_url DNS pre-check
                                (default: false; turn on for trusted URLs)

        Returns:
          {url, title, status, text, walled?, blocked?, hint?, advice?,
           check_waited_ms? (it waited this long for Cloudflare's check to end),
           screenshot_b64?, screenshot_reason?, session, closed (bool), elapsed_ms}
        """
        import time as _time
        t0 = _time.time()
        url = args.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError("explore requires `url`")
        # Refuse before spending a session; the inner `go` re-checks.
        fspolicy.check_nav_url(url, verb="explore")
        keep_open = bool(args.get("keep_open", False))
        # 0.7.0: text-first. A screenshot is a FALLBACK, not the default — the
        # common "look at this page" call returns text only (fast + cheap, no
        # base64 flooding the agent's context).
        #   screenshot: "auto" (default) | "always"/true | "never"/false
        #     auto   → capture ONLY when the page yields no usable text
        #              (canvas / image / blank SPA / render failure). Reuses the
        #              same empty-render signal `go` already computes.
        #     always → always capture (the pre-0.7.0 behavior; opt-in now).
        #     never  → never capture, even as a fallback.
        _shot = args.get("screenshot", "auto")
        if isinstance(_shot, bool):
            shot_mode = "always" if _shot else "never"
        else:
            shot_mode = str(_shot).strip().lower()
            if shot_mode not in ("auto", "always", "never"):
                shot_mode = "auto"
        full_page = bool(args.get("full_page", False))   # viewport = cheaper
        min_text_chars = int(args.get("min_text_chars", 64))
        skip_verify = bool(args.get("skip_verify", False))
        # DNS pre-check unless skipped — saves 30s on dead-DNS guesses
        if not skip_verify:
            v = await d._handlers["verify_url"](d, {"url": url})
            if not v.get("ok"):
                return {
                    "url": url, "verified": False,
                    "error": v.get("error"),
                    "elapsed_ms": int((_time.time() - t0) * 1000),
                }
        page: dict = {}     # what _read_page has so far, once it has the text

        async def _run_body():
            """`_read_page` with the two guards every explore needs. The session
            must be running already: the deadline would otherwise cancel a
            Chrome launch halfway and orphan the process."""
            # The dispatcher marks the session it ROUTED to as in flight, which
            # is never the minted one and is nothing at all for a cold pinned
            # explore. Without this the idle-freezer SIGSTOPs the page mid-read.
            entry = d.registry.peek(current_session_ctx.get())
            limit = get_explore_timeout_s()
            if limit:
                # Queueing and a slow launch already used part of the client's
                # 240s. Answer before it hangs up, but leave time to load a page.
                limit = min(limit, max(30.0, 225.0 - (_time.time() - t0)))
            if entry is not None:
                entry.inflight += 1
            try:
                async with asyncio.timeout(limit or None) as clock:
                    return await _read_page()
            except TimeoutError:
                if not clock.expired():
                    raise       # an inner call's own timeout; its message is better
                log.warning("explore gave up after %.0fs session=%s url=%s",
                            limit, current_session_ctx.get(), mask_userinfo(url))
                if page:        # only the optional screenshot was still missing
                    page["screenshot_error"] = f"gave up after {limit:g}s"
                    return page
                raise TimeoutError(
                    f"explore gave up on {mask_userinfo(url)} after {limit:g}s: the page never "
                    f"finished loading or reading") from None
            finally:
                if entry is not None:
                    entry.inflight -= 1

        # 0.7.0: the inner go → text → screenshot sequence, run under whatever
        # session the contextvar currently names.
        async def _read_page():
            async def read():
                res = await d._handlers["text"](d, {})
                return res.get("text", "") if isinstance(res, dict) else str(res)

            go_res, text, waited_ms, wants_click = await _open_and_read(d, url, read)
            body = page
            body.update({
                "url": go_res.get("url", url),
                "title": go_res.get("title"),
                "status": go_res.get("status"),
                "text": text,
                "session": current_session_ctx.get(),
            })
            if waited_ms:
                body["check_waited_ms"] = waited_ms
            if go_res.get("walled"):
                body["walled"] = go_res["walled"]
                name = current_session_ctx.get()
                entry = d.registry.peek(name)
                # A one-shot session is deleted by the time someone reads this.
                prof = entry.profile_dir.name if explicit and entry else BY_HAND
                body["advice"] = _wall_advice(
                    go_res["walled"], url=body["url"], name=name, prof=prof,
                    running=explicit and keep_open, waited_ms=waited_ms or None,
                    title=go_res.get("title") or "", wants_click=wants_click)
            for key in ("blocked", "hint", "still_rendering", "title_error"):
                if key in go_res:
                    body[key] = go_res[key]
            # Skills surfaced during the inner `go` (opt-in via VIBATCHIUM_SKILLS).
            if go_res.get("skills"):
                body["skills"] = go_res["skills"]
            # Decide whether the text path "couldn't" deliver — fall back to a
            # screenshot only when there's no usable text to read, OR the page is
            # a challenge/login wall (where the pixels are the whole point and the
            # boilerplate copy can exceed the text threshold).
            text_len = len(text.strip())
            if shot_mode == "always":
                shot_reason = "requested"
            elif shot_mode == "auto" and text_len < min_text_chars:
                shot_reason = (f"text-fallback: page yielded {text_len} chars "
                               f"(< {min_text_chars})")
            elif shot_mode == "auto" and go_res.get("walled"):
                shot_reason = "walled-fallback: page is challenge/login-walled"
            else:
                shot_reason = None
            if shot_reason:
                try:
                    shot = await d._handlers["screenshot"](
                        d, {"full_page": full_page})
                    if isinstance(shot, dict) and shot.get("png_b64"):
                        body["screenshot_b64"] = shot["png_b64"]
                        body["screenshot_reason"] = shot_reason
                except Exception as exc:  # noqa: BLE001
                    body["screenshot_error"] = f"{type(exc).__name__}: {exc}"
            return body

        async def _pinned_body():
            await _autostart(d)
            out = await _run_body()
            if (entry := d.registry.peek(current_session_ctx.get())) is not None:
                out = d.with_events(entry, out)     # before `stop`: then they are gone
            out["closed"] = False
            # 0.18.13: say which lane ran. Pinning a session on explore is a
            # silent downgrade — the work moves onto the MAX_SESSIONS budget and
            # leaves a profile behind, where the default lane is off-budget and
            # self-deleting. It is a real back-compat path (identity continuity
            # across explores), so it stays; it just stops being invisible. Seen
            # with a caller that gave every URL its own session name, which
            # exhausted the cap and silently fell back to the caller's own
            # Chrome; a one-word hint in the response would have caught it.
            out["lane"] = "pinned"
            out["lane_hint"] = ("explore without --session for a one-shot page: "
                                "off-budget, auto-deleted, no cap pressure")
            if not keep_open:
                try:
                    await d._handlers["stop"](d, {})  # keys off the contextvar
                    out["closed"] = True
                except Exception:  # noqa: BLE001
                    pass
            out["elapsed_ms"] = int((_time.time() - t0) * 1000)
            return out

        # BACKWARD-COMPAT: an explicit `--session` pins the legacy path verbatim
        # — explore runs on, and (unless keep_open) closes, the NAMED session,
        # exactly what the existing explore tests assert. Only the no-pin case
        # gets the off-budget ephemeral lane.
        #
        # "Explicit" means THIS call named it. It used to be `name != default`,
        # so a persisted `session use X` silently pinned every caller's
        # explore to X: four agents' one-shot lookups shared one page, read
        # each other's results and closed the browser under each other.
        # `default` is never pinned, named or not: explore must not navigate
        # and close the session every bare CLI verb lands on.
        explicit = (session_explicit_ctx.get()
                    and current_session_ctx.get() != DEFAULT_SESSION_NAME)
        if explicit:
            # explore is UNLOCKED, so dispatch's lease gate never ran. Enforce it
            # here on the explicit-session path: a non-holder must not navigate or
            # tear down a leased session via explore. (The no-pin lane below mints
            # its own never-leased session, so it needs no gate.)
            _pin = current_session_ctx.get()
            log.info("explore on pinned session=%s (on-budget; omit the session "
                     "for the off-budget ephemeral lane)", _pin)
            def _lease_gate():
                _pe = d.registry.get(_pin)
                if _pe is not None:
                    _active = _pe.lease_active()
                    if _active is not None:
                        _ok, _reason = _lease.check_access(
                            _active, _lease.holder_token_from_args(args), _pin)
                        if not _ok:
                            raise RuntimeError(_reason)
            # Gate before queueing (a refused caller shouldn't wait its turn)
            # and again once it's our turn: a lease taken while we queued
            # must still stop us navigating and closing the session.
            _lease_gate()
            # Hold the per-name explore turn across go → text → stop so a
            # concurrent pinned explore can't navigate this page between our
            # goto and our read, or close it mid-read.
            async with d.registry.explore_turn(_pin):
                _lease_gate()
                return await _pinned_body()

        # OFF-BUDGET LANE (0.7.0): no pinned session → a one-shot one.
        async with _one_shot(d, get_explore_queue_s()) as queued_ms:
            out = await _run_body()
            out["lane"] = "ephemeral"
            if queued_ms:
                out["queued_ms"] = queued_ms
        # The minted session is unaddressable after this call (the `_ex-` name is
        # rejected by validate_name), so keep_open is meaningless here: it is
        # always closed, or a keep_open=True caller would leak the lane.
        out["closed"] = True
        if keep_open:
            out["keep_open_ignored"] = True
        out["elapsed_ms"] = int((_time.time() - t0) * 1000)
        return out

    @contextlib.asynccontextmanager
    async def _one_shot(d, wait_s: float, proxy: str | None = None):
        """A throwaway browser session, for `explore` and the browser step of `search`: what runs
        in here has it as its session, and it is gone afterwards, whatever happens. Yields the ms
        spent waiting for a place.

        A transient, uniquely-named ephemeral session never competes with
        persistent/production sessions for a slot and never leaves state on
        `default`."""
        minted = d.registry.mint_ephemeral_name()
        tok = current_session_ctx.set(minted)
        try:
            if proxy:
                from ..proxy import save_session_proxy
                secure_mkdir(session_path(minted))
                save_session_proxy(session_path(minted), proxy)
            yield await _start_one_shot(d, wait_s)
            await d.registry.close(minted)
        finally:
            # Free the slot + profile even if start/go/text raised mid-flight.
            if d.registry.has(minted):
                # entry was inserted — close() pops it + rmtree's the ephemeral
                # profile (idempotent: has()==False after the normal-path close).
                try:
                    await d.registry.close(minted)
                except Exception:  # noqa: BLE001
                    pass
            else:
                # start() may have mkdir'd the `_ex-` profile then failed to
                # launch (entry never inserted) — best-effort remove the orphaned
                # dir (it's unreclaimable via validate_name). delete_profile_dir
                # refuses 'default'/running names and no-ops if absent; `minted`
                # is unique-per-call so it can never hit a real user profile.
                try:
                    await d.registry.delete_profile_dir(minted)
                except Exception:  # noqa: BLE001
                    pass
            current_session_ctx.reset(tok)

    daemon.one_shot = lambda wait_s, proxy=None: _one_shot(daemon, wait_s, proxy)

    async def _start_one_shot(d, wait_s: float) -> int:
        """Start the minted session, waiting for a slot when the lane is full. A
        burst of parallel explores is normal agent behaviour, and a refusal drops
        that work, so it queues instead. Returns ms spent waiting.
        """
        deadline = time.monotonic() + wait_s
        cap = get_max_ephemeral()
        waited = 0.0
        while True:
            # Poll before trying: a refused start logs a WARNING, and a queued
            # explore isn't a refusal until it runs out of time.
            while (cap > 0 and d.registry.count_ephemeral() >= cap
                   and time.monotonic() < deadline):
                await asyncio.sleep(0.25)
                waited += 0.25
                _caller.stop_if_gone("waiting for a browser")
            try:
                # EXPLICIT ephemeral start — `go`'s auto-start passes NO ephemeral
                # flag, so it would create a PERSISTENT, on-budget, never-deleted
                # session. Wrap the cap-check→insert in mutate_lock: the callers are
                # UNLOCKED and call start() in-process (bypassing dispatch's
                # mutate_lock), so without this N concurrent ones would all pass the
                # cap check and overshoot VIBATCHIUM_MAX_EPHEMERAL.
                async with d.registry.mutate_lock:
                    await d._handlers["start"](d, {"ephemeral": True,
                                                   "headless": resolve_headless({})})
                return int(waited * 1000)
            except SessionLimitError:
                # Lost the race for a slot that just opened: go back in line.
                # Any other refusal (cap 0, the RAM floor) won't clear by waiting.
                if (cap > 0 and d.registry.count_ephemeral() >= cap
                        and time.monotonic() < deadline):
                    continue
                raise

    @daemon.handler("shutdown")
    async def _shutdown(d, args):
        # caller wants the whole daemon process to exit
        d._stopping.set()
        return {"shutting_down": True}

    # ─── navigation ───────────────────────────────────────────────────────

    async def _autostart(d, *, for_check: bool = False) -> None:
        """Start the current session if it isn't running (Wave 7.7.5), unless
        VIBATCHIUM_NO_AUTO_START is set."""
        name = current_session_ctx.get()
        while True:
            if (note := d.registry.starting(name)) is not None:
                closed = note.closed        # somebody wants it gone, and this came after that
                await note.over.wait()
                _caller.stop_if_gone("go")
                if note.error is not None and not closed:
                    raise RuntimeError(f"another command was starting session {name!r}, and that failed: {note.error}")
                continue
            if (d.registry.get(name) is not None
                    or os.environ.get("VIBATCHIUM_NO_AUTO_START", "0").lower() in ("1", "true", "yes")):
                break
            # 0.6.11: respect VIBATCHIUM_DEFAULT_HEADED instead of hardcoding
            # headless — `go` carries no posture, so resolve_headless({}) applies
            # the canonical precedence (defaults headless, honors the env opt-in).
            #
            # The lock, so that of several `go` on a new session one starts it. `create` puts up
            # its note before it gives the lock back, and the others wait for that above.
            async with d.registry.mutate_lock:
                if d.registry.starting(name) is not None:
                    continue
                if d.registry.get(name) is None:
                    log.info("auto-start session=%s (no existing session for `go`)", name)
                    await d._handlers["start"](d, {"headless": resolve_headless({})})
                    if for_check and (entry := d.registry.peek(name)) is not None:
                        entry.flags["started_by_check"] = True
            break
        if not for_check:
            d.registry.used_by_a_job(name)

    daemon.autostart = lambda: _autostart(daemon)

    @daemon.handler("login_check")
    async def _login_check(d, args):
        """Is this session still signed in? Looks once at the page that
        `vb login NAME --url URL --signed-in TARGET` remembered, in a tab of its own.
        Returns {session, status, reason}, and for needs_login and wrong_account the
        `message` for the person, with `notified`: now | earlier | failed."""
        from .. import signin
        from ..login import chrome_running
        name = current_session_ctx.get()
        entry = d.registry.peek(name)
        profile = entry.profile_dir if entry else PROFILES_DIR / name
        conf = signin.load(profile) if signin.is_ours(profile, PROFILES_DIR) else None
        if conf is None:
            raise ValueError(
                f"session {name!r} has no sign-in check yet. Set it once with "
                f"`vb login {shlex.quote(profile.name)} --url URL --signed-in TARGET`, where "
                f"TARGET is something on that page that only a signed-in user sees")
        fspolicy.check_nav_url(conf["url"], verb="login --check")
        if (entry is None and name not in d.registry.warming_names()
                and chrome_running(profile)):
            status, reason = "unknown", (
                f"the profile is open in another window; if you are done there, close it "
                f"with `vb login --close {shlex.quote(profile.name)}`")
        else:
            status, reason = await _look_at_login_page(d, name, conf)
        out = {"session": name, "status": status, "reason": reason}
        if status == "ok":
            signin.set_told(profile, False)
        elif status != "unknown":
            text = signin.message(profile.name, conf, status,
                                  running=name if d.registry.has(name) else None)
            out.update(message=text, notified="earlier")
            if not (signin.load(profile) or {}).get("told"):
                signin.set_told(profile, True)      # first, so that two checks send one
                failed = "interrupted"
                try:
                    failed = await signin.deliver(text)
                finally:
                    if failed:
                        signin.set_told(profile, False)
                out["notified"] = "failed" if failed else "now"
                if failed:
                    out["not_delivered"] = failed
        return out

    async def _look_at_login_page(d, name, conf):
        """In a session that runs, the dispatcher holds `entry.lock` for us. If we start the
        session, we take it ourselves, so that a job waits instead of sharing the browser."""
        from .. import signin
        if d.registry.has(name):
            entry = d.registry.peek(name)
            try:
                return await _look_in_own_tab(entry, conf, signin)
            finally:
                # Not here: `mutate_lock` must not be taken while `entry.lock` is held.
                _keep_task(asyncio.ensure_future(_close_if_only_checked(d, name, entry)))
        await _autostart(d, for_check=True)
        _need_session(d)
        entry = d.registry.peek(name)
        try:
            async with entry.lock:
                return await _look_in_own_tab(entry, conf, signin)
        finally:
            await _close_if_only_checked(d, name, entry)

    _tasks: set = set()

    def _keep_task(task):
        _tasks.add(task)        # asyncio itself holds only a weak reference
        task.add_done_callback(_tasks.discard)

    async def _look_in_own_tab(entry, conf, signin):
        s = entry.session
        s.checking_login += 1
        page = None
        before = set(s.context.pages)
        try:
            page = await bounded(s.context.new_page(), "new tab", 30)
            s.check_tabs.add(page)
            return await signin.look(page, conf)
        finally:
            for p in set(s.context.pages) - before:     # ours, and what the site opened from it
                with contextlib.suppress(Exception):
                    if p is page or await bounded(p.opener(), "popup", 3) is page:
                        await bounded(p.close(), "closing the tab", 5)
            s.check_tabs.discard(page)
            s.checking_login -= 1

    async def _close_if_only_checked(d, name, entry):
        """The last check closes a Chrome that a check started and no job has used since."""
        async with entry.lock:      # until this check is over, and those that waited for it
            pass
        async with d.registry.mutate_lock:
            if (d.registry.peek(name) is entry and entry.flags.get("started_by_check")
                    and not entry.lock.locked()):       # else that check closes it
                await d.registry.close(name)

    @daemon.handler("go")
    async def _go(d, args):
        """Navigate. Wave 5.4: detect Cloudflare/DataDome walls and surface
        an advisory in the response so callers can switch backends.

        Wave 7.7.5 ergonomic: if no session is running for the current
        session-name, auto-spawn one (headless by default for `go`-first
        callers — the assumption is they're using vibatchium for content
        extraction, not visual debugging). Set VIBATCHIUM_NO_AUTO_START=1
        to disable and require explicit `start` first.
        """
        # 0.19.4: a file: URL is a disk read (and a directory URL a listing) —
        # judge it like any caller path; refuse view-source:/chrome:/… outright.
        # Before the auto-start, so a refused URL never costs a Chrome.
        fspolicy.check_nav_url(args.get("url"), verb="go")
        # The dispatcher has started the session. This is for a caller inside the daemon.
        await _autostart(d)
        s = _need_session(d)
        url = args["url"]
        wait_until = args.get("wait_until", "domcontentloaded")
        timeout = int(args.get("timeout_ms", 60_000))
        # Bounded wait for client-side render, on by default: `domcontentloaded`
        # fires before an SPA has its content, so `text` read a shell. Costs
        # about a second on a static page; opt out per call with
        # `wait_for_render=False` for raw DCL behavior.
        settled = None
        render = args.get("wait_for_render", True)
        async with RequestWatch(s.page) if render else contextlib.nullcontext() as watch:
            try:
                # goto times out by itself. `bounded` only keeps its late error quiet when
                # explore gives up on it.
                resp = await bounded(s.page.goto(url, wait_until=wait_until, timeout=timeout),
                                     "navigation", None)
            except Exception as exc:
                if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(exc):
                    raise _history.empty_error(url) from exc
                raise
            if render:
                settled = await wait_settled(
                    s.page, watch=watch,
                    cap_ms=int(args.get("render_timeout_ms", 5000)),
                    min_chars=int(args.get("min_chars", 100)))
        return await _nav_report(d, s, resp.status if resp else None, settled)

    async def _nav_report(d, s, status, settled, check=False):
        """What `go` says about the page that is there now. ``check``: it is known to be
        Cloudflare's check, whatever its title."""
        from . import backends as _backends
        _invalidate_snapshot(d)
        s.frame_ref = None
        title = None
        for _ in range(2):      # a reload can lose the first call but not the second
            try:
                title = await bounded(s.page.title(), "page title", 5)
                break
            except TimeoutError:
                pass
        # The navigation itself worked, so a missing title doesn't fail it. But a
        # wall is recognised by its title, so say the page was not readable.
        out = {"url": s.page.url, "title": title or "", "status": status}
        if title is None:
            out["title_error"] = ("the page did not answer, so its title is unknown "
                                  "and a bot wall would not have been detected")
        title = title or ""
        if settled is False:
            out["still_rendering"] = True
        wall = "cloudflare" if check else _backends.is_walled(title, status) or await _backends.check_page(s.page)
        if wall or status in BLOCK_STATUSES:
            out["blocked"] = True
            out["hint"] = (WALL_HINT.format(wall=wall) if wall
                           else BLOCK_HINT.format(status=status))
        if wall:
            out["walled"] = wall
            # Wave 7.7.3 observability: walled-page detection now logs at
            # INFO level so post-run forensics (`vb logs --since 1h`)
            # can find "<site> blocked at <time>" without needing
            # VIBATCHIUM_LOG_VERBS=1 to have been on. Closes the gap the
            # second dogfood run surfaced (a page was blocked; detection
            # happened but left no trace in the daemon log).
            name = current_session_ctx.get()
            log.info("walled-page detected session=%s defender=%s url=%s "
                     "status=%s title=%r",
                     name, wall, s.page.url, status, title[:80])
            # Hint backend swap if we're still on patchright (nodriver beats
            # patchright on hardest Cloudflare gates per 2026 benchmark).
            entry = d.registry.get(name)
            current_backend = entry.flags.get("backend") if entry else None
            if wall in ("cloudflare", "reddit", "kasada"):
                out["advice"] = _wall_advice(
                    wall, url=s.page.url, name=name, title=title,
                    prof=entry.profile_dir.name if entry else name)
            elif current_backend in (None, "patchright"):
                # Two escalation levers, both keep cookies (same persistent
                # profile): (1) posture — headed drops the headless screen/
                # GPU/scrollbar tells the UA override can't reach, often enough
                # on its own and cheaper than a backend swap; (2) backend —
                # nodriver beats patchright on the hardest Cloudflare gates
                # (2026 benchmark). Suggest headed first, nodriver if it holds.
                # Copy-paste-safe URL (walled URLs carry bare `&`/`?`), and point
                # `vb show` at the session's REAL profile dir — a session started
                # with a divergent `--profile` has name != profile, so hardcoding
                # `name` would open (and land the human's cookies in) the wrong
                # profile this session never reads.
                url_q = shlex.quote(s.page.url)
                prof = entry.profile_dir.name if entry else name
                # Path (2) headed evasion needs a display; on a display-less daemon
                # the cold-launch guard would REFUSE `start --headed`, so only offer
                # it when a display (e.g. Xvfb) is actually present — else the advice
                # would recommend a command this same daemon rejects.
                if os.environ.get("DISPLAY"):
                    auto = (f"go headed `vb session close {name} && vb --session "
                            f"{name} start --headed` (renders off-screen — evasion, "
                            f"not viewing), or swap backend `vb --session {name} "
                            f"start --backend nodriver`")
                else:
                    auto = (f"swap backend `vb --session {name} start --backend "
                            f"nodriver` (headed evasion needs a display this daemon "
                            f"lacks)")
                out["advice"] = (
                    f"page looks {wall}-walled. TWO paths: "
                    f"(1) a HUMAN solves it (captcha/challenge) — open the "
                    f"profile in a REAL, visible window: `vb session close "
                    f"{name} && vb show {prof} --url {url_q}` (alias of "
                    f"`vb login`; a separate windowed daemon, other sessions "
                    f"untouched; close with `vb show --close {prof}`). "
                    f"(2) AUTOMATIC stealth retry, no human (after close): {auto}."
                )
        # Skills: surface per-host field-notes (opt-in via VIBATCHIUM_SKILLS).
        # Best-effort — a skills-store hiccup must never break navigation.
        try:
            from ..skills.handlers import surface_for_url
            sk = surface_for_url(out["url"])
            if sk:
                out["skills"] = sk
        except Exception:  # noqa: BLE001
            log.debug("skill surfacing failed", exc_info=True)
        return out

    async def _stop_its_script(s, limit: float) -> None:
        """For a command that leaves the page, but needs this tab: a new one doesn't have its pages."""
        if s.pulse is not None and not await s.pulse.leave(s.page, limit):
            raise _history.Stayed(s.pulse.why_stays)

    async def _step(d, args, delta: int) -> dict:
        """Answers like `go`."""
        s = _need_session(d)
        page = s.page
        limit = int(args.get("timeout_ms", 30_000)) / 1000 or 3600.0       # 0 is no limit, as for the driver
        end = time.monotonic() + limit
        await _history.refuse_if_nowhere(page, delta)
        await _stop_its_script(s, limit)
        async with RequestWatch(page) as watch:
            try:
                status = await _history.step(page, delta, limit)
            except _history.Stayed:
                raise
            except Exception:       # there may be an error page now
                _invalidate_snapshot(d)
                s.frame_ref = None
                raise
            # Asks the page, not the driver: an attached Chrome keeps pages in memory, and when it
            # shows such a page again, the driver never says "loaded".
            left, loaded = max(1.0, end - time.monotonic()), False
            with contextlib.suppress(Exception):    # the tab is there all the same, and the answer says so
                handle = await bounded(page.wait_for_function("document.readyState !== 'loading'", timeout=left * 1000),
                                       "page", left + 0.5)
                loaded = True
                await handle.dispose()
            settled = await wait_settled(page, watch=watch) and loaded
        # If the page that was left has opened a tab, the answer is about that one.
        return await _nav_report(d, s, status if s.page is page else None, settled)

    @daemon.handler("back")
    async def _back(d, args):
        return await _step(d, args, -1)

    @daemon.handler("forward")
    async def _forward(d, args):
        return await _step(d, args, 1)

    @daemon.handler("reload")
    async def _reload(d, args):
        s = _need_session(d)
        wait_until = args.get("wait_until", "domcontentloaded")
        await _stop_its_script(s, 30)
        async with RequestWatch(s.page) as watch:
            await _history.reload(s.page, wait_until, 30)
            settled = await wait_settled(s.page, watch=watch)
        _invalidate_snapshot(d)
        return _nav_result(s, settled)

    @daemon.handler("url")
    async def _url(d, args):
        s = _need_session(d)
        return {"url": s.page.url}

    @daemon.handler("title")
    async def _title(d, args):
        s = _need_session(d)
        return {"title": await bounded(s.page.title(), "page title", 30)}

    # ─── content extraction ───────────────────────────────────────────────

    @daemon.handler("text")
    async def _text(d, args):
        # Accept both `selector` (legacy MCP param) and `target` (modern,
        # matches click/fill/hover). Route through _resolve_target so @eN
        # and @text:/@label: prefixes work consistently.
        sel = args.get("target") or args.get("selector")
        s = _need_session(d)
        out = {}
        # Wait-then-read after an action. Agents were spelling this as `eval`
        # with a setTimeout: 52 of 197 calls in three checkout runs.
        if args.get("settle"):
            since_input = s.input_watch(s.page)
            async with contextlib.nullcontext(since_input) if since_input else RequestWatch(s.page) as watch:
                settled = await wait_settled(
                    s.target, watch=watch, min_chars=0,
                    cap_ms=int(args.get("settle_timeout_ms", 5000)))
            out["url"] = s.page.url
            if not settled:
                out["still_rendering"] = True
        if sel:
            out["text"] = await _resolve_target(d, sel).inner_text()
        else:
            out["text"] = await bounded(_read_text(s.target), "text", 30)
        return out

    @daemon.handler("html")
    async def _html(d, args):
        """Inner HTML of a target (or whole-page HTML when no target given).

        timeout_ms (int) caps the locator wait, default 30000 (patchright's own
        default — so unchanged for existing callers). Pass a small value so a
        wedged renderer fails the readback fast and RELEASES the session lock
        instead of blocking on inner_html() for the full 30s (a submit that went
        through but whose read-back hangs). Applies to the locator branch;
        whole-page content() has no timeout knob.
        """
        timeout = int(args.get("timeout_ms", 30_000))
        sel = args.get("target") or args.get("selector")
        if sel:
            loc = _resolve_target(d, sel)
            return {"html": await loc.inner_html(timeout=timeout)}
        s = _need_session(d)
        # content() has no native timeout; bound it so a wedged renderer on the
        # whole-page path also frees the session lock (same goal as the locator
        # branch).
        return {"html": await bounded(s.target.content(), "the page's HTML", timeout / 1000)}

    @daemon.handler("extract")
    async def _extract(d, args):
        """LLM-ready Markdown of the page (or a target subtree), or a dump mode.

        0.9.0: a drop-in for Crawl4AI/Firecrawl-style scraping on the
        AUTHENTICATED pages those stateless tools can't reach. Returns clean
        markdown text (boilerplate stripped) — never a base64 screenshot.

        0.14.0 `mode` (default "markdown"):
          * markdown — clean markdown (unchanged);
          * links    — deduped {url, text}; `url` is the browser-resolved ABSOLUTE
                       href over the live post-hydration DOM (beats a static parse);
          * assets   — sub-resources {url, type, rel?} (img/script/link/media/
                       iframe); `data:` URIs dropped (our no-base64 rule);
          * main     — main-content markdown via a text-density scorer, falling
                       back to the WHOLE page when no dense block is found
                       (document-level only — rejects a target/selector).
        `max_chars` caps markdown output (default 40000). structure_loss + a
        forms hint are surfaced on the markdown modes. `plain_text`: the page's
        visible text follows the markdown, which had no text or isn't complete.
        `more_text`: the markdown is short, and the page shows that many characters
        more. `parse_failed`: the HTML parser gave up on the way.
        """
        mode = str(args.get("mode") or "markdown").lower()
        timeout = int(args.get("timeout_ms", 30_000))
        sel = args.get("target") or args.get("selector")
        # Every evaluate/content read below is bounded by the timeout so a
        # wedged renderer raises TimeoutError, the handler returns, and the
        # session lock is RELEASED (patchright's page.evaluate has no timeout of
        # its own, and JS is single-threaded so an isolated-world eval still
        # can't run past a hung main thread). Matches the markdown-path guard.

        # ── dump modes: links / assets (run in the isolated context) ─────────
        if mode in ("links", "assets"):
            from ..dom_js import LINKS_PAGE, LINKS_EL, ASSETS_PAGE, ASSETS_EL
            jarg = {"maxLinks": int(args.get("max_links", 500)),
                    "maxAssets": int(args.get("max_assets", 500))}
            page_fn, el_fn = (LINKS_PAGE, LINKS_EL) if mode == "links" else (ASSETS_PAGE, ASSETS_EL)
            if sel:
                loc = _resolve_target(d, sel)
                res = await bounded(loc.evaluate(el_fn, jarg), f"the {mode} of the target", timeout / 1000)
            else:
                s = _need_session(d)
                res = await bounded(s.target.evaluate(page_fn, jarg), f"the {mode} of the page", timeout / 1000)
            res["mode"] = mode
            return res

        # ── main-content mode: whole-page density pick + safe full-page fallback
        if mode == "main":
            # main is a document-level density heuristic — it has no subtree
            # variant. Reject a target rather than silently ignore it (the CLI /
            # MCP `target` is advertised for the other modes).
            if sel:
                raise ValueError(
                    "extract mode=main is document-level (whole page) and does not accept a "
                    "target/selector — drop it, or use the default markdown mode to scope a subtree."
                )
            from ..dom_js import MAIN_PAGE
            s = _need_session(d)
            picked = await bounded(s.target.evaluate(MAIN_PAGE), "the main part of the page", timeout / 1000)
            raw_html = picked.get("html")
            ratio = picked.get("ratio") or 0
            fallback = (not raw_html) or ratio < _MAIN_MIN_RATIO
            seen: dict = {}
            if not fallback:
                async def forms():
                    return picked.get("forms") or []
                md, sig = await _markdown(raw_html, bool(picked.get("inside")), forms)
                fallback = not sig["words"]         # a short block is an answer, one without text isn't
            if fallback:
                md, sig, seen = await _whole_page(s.target, timeout / 1000)
            out = _markdown_response(md, sig, int(args.get("max_chars", 40_000)), seen)
            out["mode"] = "main"
            out["main_content"] = not fallback
            if fallback:
                out["main_fallback"] = True   # no dense block → returned full page
            out["url"] = s.target.url
            return out

        # ── default: whole-page / subtree markdown (unchanged behavior) ──────
        if sel:
            from ..dom_js import KEEP_FORMS_ALL
            loc = _resolve_target(d, sel)
            raw_html = await loc.inner_html(timeout=timeout)
            # `evaluate_all` runs in our own world, and has an answer if the element is gone by now.
            inside = await bounded(loc.evaluate_all(
                "els => els.length === 1 && !!els[0].closest('article, main, section')"), "the target", timeout / 1000)
            url = None
            md, sig = await _markdown(raw_html, inside, lambda: bounded(
                loc.evaluate_all(KEEP_FORMS_ALL), "the target's forms", timeout / 1000))
            md, seen = await _beside_the_visible_text(md, sig, lambda: loc.inner_text(timeout=timeout))
        else:
            s = _need_session(d)
            url = s.target.url
            md, sig, seen = await _whole_page(s.target, timeout / 1000)
        out = _markdown_response(md, sig, int(args.get("max_chars", 40_000)), seen)
        if url is not None:
            out["url"] = url
            s = _need_session(d)
            try:
                out["title"] = await bounded(s.target.title(), "page title")
            except Exception:  # noqa: BLE001
                pass
        return out

    @daemon.handler("extract_fields")
    async def _extract_fields(d, args):
        """Declarative structured extract: a {name: selector} map → ONE JSON
        object of values, in a single call, against our REAL authenticated
        Chrome DOM (a gated/SPA page a stateless HTTP scraper can't reach).

        0.14.0. Grammar (see extract.parse_field_specs): `name[]` → array,
        `sel@attr` → attribute, `sel@html` → innerHTML, bare → text. Optional
        `target` (@eN / @text: / CSS) scopes selectors to a subtree (obscura's
        equivalent is document-global only). Selectors are parsed in Python and
        passed as a serialized arg — NEVER interpolated into JS source.

        Returns {fields, matched, misses, errors}: `misses` (matched nothing) and
        `errors` (invalid selector → value null) let an agent fix a selector
        without re-reading the page. Reads text / attribute / innerHTML only —
        NEVER element.value — so it's retry-safe and can't leak typed credentials.
        """
        import asyncio as _asyncio
        from ..extract import parse_field_specs
        from ..dom_js import FIELDS_PAGE, FIELDS_EL
        fields = args.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise ValueError("extract_fields requires a non-empty `fields` map {name: selector}")
        if len(fields) > _MAX_FIELDS:
            raise ValueError(
                f"extract_fields: too many fields ({len(fields)} > {_MAX_FIELDS})"
            )
        timeout = int(args.get("timeout_ms", 30_000))
        specs = parse_field_specs(fields)
        jarg = {
            "specs": specs,
            "maxChars": int(args.get("max_chars", 2_000)),
            "nodeCap": int(args.get("node_cap", 1_000)),
        }
        target = args.get("target") or args.get("selector")
        # wait_for so a wedged renderer frees the session lock (see _extract note).
        if target:
            loc = _resolve_target(d, target)
            return await _asyncio.wait_for(loc.evaluate(FIELDS_EL, jarg), timeout / 1000)
        s = _need_session(d)
        return await _asyncio.wait_for(s.target.evaluate(FIELDS_PAGE, jarg), timeout / 1000)

    @daemon.handler("eval")
    async def _eval(d, args):
        s = _need_session(d)
        expr = args["expr"]
        # BOUNDED. page.evaluate() has no timeout of its own, and an
        # isolated-world evaluation still needs the page's main thread — an
        # ad-saturated page starves it indefinitely. Unbounded, the handler
        # never returns, so `entry.lock` is held for the life of the daemon and
        # every later verb on the session queues behind it; only a
        # registry-class verb (`session close` / `stop`) could recover, and
        # those are lease-gated. `bounded` lets the handler raise, return, and
        # RELEASE the lock. Same guard `detect_forms` / `candidates` already use.
        timeout_ms = int(args.get("timeout_ms") or 30_000)
        # Patchright's isolated-context default is what we want for stealth.
        return {"value": await bounded(s.page.evaluate(expr), "eval", timeout_ms / 1000, acts=True)}

    @daemon.handler("attr")
    async def _attr(d, args):
        target = args.get("target") or args.get("selector")
        if not target:
            raise ValueError("attr requires `target` (or legacy `selector`)")
        loc = _resolve_target(d, target)
        return {"value": await loc.get_attribute(args["name"])}

    @daemon.handler("value")
    async def _value(d, args):
        target = args.get("target") or args.get("selector")
        if not target:
            raise ValueError("value requires `target` (or legacy `selector`)")
        loc = _resolve_target(d, target)
        return {"value": await loc.input_value()}

    # ─── input ────────────────────────────────────────────────────────────

    @daemon.handler("keys")
    async def _keys(d, args):
        s = _need_session(d)
        await bounded(s.page.keyboard.press(args["keys"]), "key press",
                      left_s(args), acts=True)
        return {"pressed": args["keys"]}

    # ─── screenshot ───────────────────────────────────────────────────────

    @daemon.handler("screenshot")
    async def _screenshot(d, args):
        s = _need_session(d)
        tiles = bool(args.get("tiles", False))
        # Tiling only makes sense over a full-page capture; force it on.
        full_page = bool(args.get("full_page", False)) or tiles
        path = args.get("path")
        tile_height = int(args.get("tile_height", 1024))
        # Confine caller-chosen outputs BEFORE the (expensive) capture.
        # tile_dir wins over path for tiles, exactly as the write below does.
        real_path = real_tile_dir = None
        if tiles and args.get("tile_dir"):
            real_tile_dir = fspolicy.check_write(args["tile_dir"], verb="screenshot")
        elif path:
            real_path = fspolicy.check_write(path, verb="screenshot")

        # ── tile-count cap (0.10.0): explicit max_tiles is the caller's opt-in;
        # absent one, default VIBATCHIUM_MAX_TILES (60). ──────────────────────
        _mt = args.get("max_tiles")
        if _mt is not None:
            max_tiles = max(1, int(_mt))
        else:
            try:
                max_tiles = max(1, int(os.environ.get("VIBATCHIUM_MAX_TILES", "60")))
            except ValueError:
                max_tiles = 60

        # ── captured-HEIGHT cap (0.10.0): bound the full-page DECODE itself.
        # max_tiles only caps OUTPUT count — a tall/infinite-scroll page still
        # decodes its whole bitmap TWICE (Chrome render+encode, then Pillow
        # img.load), the real memory driver on the shared daemon. We measure the
        # real page size and, when it exceeds the budget, capture only the top
        # `budget` px via a CLIPPED full-page shot (full_page=True + clip reaches
        # below the fold; verified). The budget is in CAPTURED (device) px:
        #   tiles : min(max_tiles*tile_height, VIBATCHIUM_MAX_SCREENSHOT_PX)
        #   plain full-page : VIBATCHIUM_MAX_SCREENSHOT_PX
        # VIBATCHIUM_MAX_SCREENSHOT_PX=0 disables the ceiling (opt-out). A
        # viewport (non-full-page) capture is already bounded → never capped.
        # Totals come from the MEASURED page, never the clipped capture, so the
        # truncation signals can't silently under-report.
        _msp = args.get("max_screenshot_px")
        if _msp is None:
            try:
                ceiling = int(os.environ.get("VIBATCHIUM_MAX_SCREENSHOT_PX", "30000"))
            except ValueError:
                ceiling = 30000
        else:
            ceiling = int(_msp)
        ceiling = ceiling if ceiling > 0 else None    # None ⇒ no ceiling

        budget = None
        if tiles:
            budget = max_tiles * tile_height
            if ceiling is not None:
                budget = min(budget, ceiling)
        elif full_page:
            budget = ceiling

        # Measure REAL page dims (CSS w/h + dpr) when a budget applies. device
        # height = css height × dpr is what's actually decoded and tiled.
        device_h = None
        if budget is not None:
            try:
                dims = await bounded(s.page.evaluate(
                    "() => ({"
                    "w: Math.max(document.documentElement.scrollWidth,"
                    " (document.body && document.body.scrollWidth) || 0,"
                    " document.documentElement.clientWidth),"
                    "h: Math.max(document.documentElement.scrollHeight,"
                    " (document.body && document.body.scrollHeight) || 0,"
                    " document.documentElement.clientHeight),"
                    "dpr: window.devicePixelRatio || 1})"), "page size", 30)
                _dpr = float(dims.get("dpr") or 1) or 1.0
                _w_css = max(1, int(dims["w"]))
                _h_css = max(1, int(dims["h"]))
                device_h = max(1, int(round(_h_css * _dpr)))
            except Exception:  # noqa: BLE001 — measurement is best-effort
                device_h = None

        height_capped = budget is not None and device_h is not None and device_h > budget
        if height_capped:
            captured_h = budget
            # full_page=True + clip captures the TOP `captured_h` DEVICE px of the
            # full page (below the fold), bounding both decode peaks. clip is in
            # CSS coords, so divide by dpr; Playwright re-applies the scale.
            png = await picture(
                s.page, full_page=True,
                clip={"x": 0, "y": 0, "width": _w_css, "height": captured_h / _dpr})
        else:
            captured_h = device_h
            png = await picture(s.page, full_page=full_page)

        def _with_height_signal(out):
            # Never-silent rule: if we cut the page short, say so + report totals.
            if height_capped:
                out["height_truncated"] = True
                out["captured_height_px"] = captured_h
                out["total_height_px"] = device_h
            return out

        if tiles:
            # 0.10.0: slice the capture into fixed-height tiles for a
            # layout-preserving (PixelRAG-style) read. Tiles are written to DISK
            # 0600, NOT inlined as base64 — returning N images would flood the
            # caller's context, the very token-burn `extract` exists to avoid.
            import secrets as _secrets
            from ..tiles import count_tiles, tile_png
            # total tile count from the REAL (measured) device height — honest
            # even when the capture was clipped; fall back to the captured png.
            if device_h is not None:
                total = -(-device_h // tile_height)        # ceil(device_h / th)
            else:
                total = count_tiles(png, tile_height=tile_height)
            parts = tile_png(png, tile_height=tile_height, max_tiles=max_tiles)
            del png  # free the full-page bytes before the write loop
            if real_tile_dir:
                base = Path(real_tile_dir)
            elif real_path:
                base = Path(real_path).parent
            else:
                base = CACHE_DIR / "screenshots"
            secure_mkdir(base)
            # Default stem carries per-call entropy so two parallel sessions
            # writing to the shared screenshots dir in the same second can never
            # collide (silent overwrite / cross-session capture mix-up).
            stem = Path(path).stem if path else \
                f"tiles-{int(time.time())}-{_secrets.token_hex(4)}"
            written = []
            for i, part in enumerate(parts):
                fp = base / f"{stem}.tile{i:02d}.png"
                secure_write(fp, part)
                written.append(str(fp))
            out = {"tiles": written, "count": len(written),
                   "tile_height": tile_height, "full_page": True}
            if len(written) < total:
                out["truncated"] = True
                out["total_tiles"] = total
            return _with_height_signal(out)
        if path:
            # Always secure-write — page captures may include authenticated
            # sessions (banking, dashboards) and must not leak via umask.
            secure_write(Path(real_path), png)
            return _with_height_signal({"path": path})
        return _with_height_signal({"png_b64": base64.b64encode(png).decode()})

    # ─── element model: map + interactive verbs ───────────────────────────

    @daemon.handler("map")
    async def _map(d, args):
        s = _need_session(d)
        depth = args.get("depth")
        # Map operates against the active frame if one is set, else page.
        surface = s.target
        snap = await elements.take_snapshot(surface, depth=depth)
        d._prev_snapshot = d._snapshot
        d._snapshot = snap
        text = snap.text(indent=bool(args.get("indent", True)))
        return {
            "url": snap.url,
            "count": len(snap.refs),
            "text": text,
            **({"iframe_missing": True} if snap.incomplete else {}),
        }

    @daemon.handler("diff_map")
    async def _diff_map(d, args):
        s = _need_session(d)
        prev = d._snapshot
        surface = s.target
        new = await elements.take_snapshot(surface)
        d._prev_snapshot = prev
        d._snapshot = new
        return {"text": elements.diff(prev, new)}

    @daemon.handler("click")
    async def _click(d, args):
        """Click an @eN ref or selector.

        It happens once, and not at all if the caller has gone before it can (caller.py).
        `accept_dialog` answers yes to the first question that the page asks because of it.
        With auto_dismiss_banners=True (default off): on an "intercepted by another
        element" failure, try dismiss_banners once and retry. This is the
        productionization fix for the common case where a consent banner covers
        the target — Playwright's auto-wait reports the element as not actionable.
        """
        target = args["target"]
        until = _Until("click", args)
        entry = d.registry.get(current_session_ctx.get())
        humanize = bool(entry.flags.get("humanize")) if entry else False
        loc = await _resolve_action_target(d, args)
        s = _need_session(d)
        page, was = s.page, s.page.url

        async def _do_click(loc, until):
            left, refuses = await _until_ready(loc, until)
            # When humanize is on, add a Bezier approach + dwell, but the actual
            # click stays Playwright's verified click (hit-tested at dispatch),
            # so we can never click the wrong element.
            more = {}
            if humanize:
                from ..humanize import humanized_locator_approach, sample_dwell_ms
                from .ambient import get_cursor, set_cursor
                pos = await humanized_locator_approach(
                    entry.session.page, loc,
                    cursor=get_cursor(entry, entry.session.page))
                if pos is not None:
                    set_cursor(entry, pos, entry.session.page)
                more["delay"] = sample_dwell_ms()
            left = await _reached(page, loc, left, until)
            heard = await _hear_refused(loc, by_key=False) if refuses else None
            try:
                _caller.stop_if_gone("click")
                # Only now: the page may ask something of its own before, and a banner too.
                s.noticed.accept_from = page if args.get("accept_dialog") else None
                out = await _act_once(lambda ms: loc.click(timeout=ms, **more), left, until)
            finally:
                s.noticed.accept_from = None
                refused = await _heard_refused(heard)
            return {"clicked": target, **out, "humanized": humanize, **_more(s, page, was, refused)}

        try:
            return await _do_click(loc, until)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            # 0.15.0: an ambiguous target trips Playwright strict mode — point the
            # agent at the disambiguation path rather than a bare stack trace.
            if "strict mode violation" in msg and args.get("index") is None:
                raise RuntimeError(
                    f"{exc}\n\n`{target}` matched multiple elements — run "
                    f"`candidates {target!r}` to list them, then re-issue with `index=N`."
                ) from exc
            intercepted = "intercepts pointer events" in msg or "subtree intercepts" in msg \
                          or "element is not stable" in msg or "is not visible" in msg
            if not args.get("auto_dismiss_banners") or not intercepted or went_out(exc) != "no":
                raise
            # Try to dismiss banners and retry once
            log.info("click intercepted — attempting auto-dismiss + retry")
            # We need the dismiss_banners handler — call via the daemon's table
            try:
                await d._handlers["dismiss_banners"](d, {"prefer": "reject", "max_clicks": 1})
            except Exception:  # noqa: BLE001
                pass
            # Re-resolve (snapshot may have been invalidated by the banner click)
            loc = await _resolve_action_target(d, args)
            return {**await _do_click(loc, _Until("click", args)), "auto_dismissed": True}

    @daemon.handler("dblclick")
    async def _dblclick(d, args):
        loc = await _resolve_action_target(d, args)
        until = _Until("dblclick", args)
        left, _ = await _until_ready(loc, until)
        left = await _reached(_need_session(d).page, loc, left, until)
        return {"dblclicked": args["target"], **await _act_once(lambda ms: loc.dblclick(timeout=ms), left, until)}

    @daemon.handler("fill")
    async def _fill(d, args):
        """Clear an input and fill it with text."""
        if why := refusal("fill", args):    # never fill "" where a password was meant
            raise ValueError(why)
        if args.get("text") is None:
            raise ValueError('fill needs `text` (an empty one, "", clears the field)')
        loc = await _resolve_action_target(d, args)
        until = _Until("fill", args)
        left, _ = await _until_ready(loc, until, editable=True)
        await _act_once(lambda ms: loc.fill(args["text"], timeout=ms), left, until)
        return {"filled": args["target"]}

    @daemon.handler("type")
    async def _type(d, args):
        loc = await _resolve_action_target(d, args)
        until = _Until("type", args)
        entry = d.registry.get(current_session_ctx.get())
        # Humanize only when on AND the caller didn't pin an explicit delay.
        humanize = bool(entry and entry.flags.get("humanize") and not args.get("delay_ms"))
        seen = await _take_focus(loc, args["target"], until, types=True, at_start=not humanize)
        left = max(200, until.left_ms())
        try:
            delay = int(args.get("delay_ms", 0))
            if humanize:
                from ..humanize import humanized_type
                await humanized_type(entry.session.page, None if seen["stay"] else loc, args["text"], timeout_ms=left)
                return {"typed": args["target"], "humanized": True}
            if seen["stay"]:
                await bounded(entry.session.page.keyboard.type(args["text"], delay=delay), "type", left / 1000)
            else:
                await loc.press_sequentially(args["text"], delay=delay, timeout=left)
        except (TimeoutError, PlaywrightTimeoutError) as exc:
            raise MayHaveActed(f"type got no further in {until.limit_ms}ms. A part of the text may be in the "
                               f"field: look at the page before you repeat it") from exc
        return {"typed": args["target"]}

    @daemon.handler("hover")
    async def _hover(d, args):
        loc = await _resolve_action_target(d, args)
        until, page = _Until("hover", args), _need_session(d).page
        ms = until.at_least_ms()
        if len(page.frames) > 1:
            try:
                # A second more than the locator's own limit, whose error says what is wrong.
                until.across = await bounded(loc.evaluate("() => {" + _reach.ACROSS_JS + " return across(); }", timeout=ms),
                                             "hover", ms / 1000 + 1)
            except Exception as exc:
                raise _of_command(exc, until, ms) from exc
        if until.across:
            await _reached(page, loc, until.at_least_ms(), until)
        else:
            ms = until.at_least_ms()
            try:
                await loc.hover(timeout=ms)
            except PlaywrightTimeoutError as exc:
                raise until.of_all(exc, ms) from exc
        return {"hovered": args["target"]}

    @daemon.handler("focus")
    async def _focus(d, args):
        loc = _resolve_target(d, args["target"])
        limit = int(args.get("timeout_ms", 30_000))
        await loc.focus(timeout=limit and left_s(args, limit / 1000) * 1000)
        return {"focused": args["target"]}

    @daemon.handler("press")
    async def _press(d, args):
        loc = _resolve_target(d, args["target"])
        until = _Until("press", args)
        s = _need_session(d)
        page, was = s.page, s.page.url
        seen = await _take_focus(loc, args["target"], until, types=False,
                                 sends=args["keys"] in ("Enter", "NumpadEnter"))
        heard = await _hear_refused(loc, by_key=True) if seen["refused"] else None
        out = {"pressed": args["keys"], "on": args["target"]}
        left = max(200, until.left_ms())
        try:
            _caller.stop_if_gone("press")
            if seen["stay"]:
                await bounded(page.keyboard.press(args["keys"]), "press", left / 1000, acts=True)
            else:
                await loc.press(args["keys"], timeout=left)
        except PlaywrightTimeoutError as exc:
            # The log doesn't say whether the key went out. If a page was asked for since then, it did.
            watch = s.input_watch(page)
            if watch is None or not watch.open_for(until.limit_ms / 1000 + 1, "page"):
                raise until.may_have_acted() from exc
            out["still_loading"] = True
        finally:
            refused = await _heard_refused(heard)
        return {**out, **_more(s, page, was, refused)}

    @daemon.handler("check")
    async def _check(d, args):
        await _set_checked(d, args, "check", True)
        return {"checked": args["target"]}

    @daemon.handler("uncheck")
    async def _uncheck(d, args):
        await _set_checked(d, args, "uncheck", False)
        return {"unchecked": args["target"]}

    async def _set_checked(d, args, what, state):
        loc = _resolve_target(d, args["target"])
        until = _Until(what, args)
        left, _ = await _until_ready(loc, until, checked=state)
        if until.across and await bounded(loc.is_checked(), what, left / 1000) != state:
            left = await _reached(_need_session(d).page, loc, left, until)
        act = loc.check if state else loc.uncheck
        if await _act_once(lambda ms: act(timeout=ms), left, until):
            raise until.may_have_acted()    # clicked, but the page didn't say what the box is now

    @daemon.handler("select")
    async def _select(d, args):
        loc = _resolve_target(d, args["target"])
        value = args.get("value")
        label = args.get("label")
        index = args.get("index")
        kwargs = {}
        if value is not None: kwargs["value"] = value
        if label is not None: kwargs["label"] = label
        if index is not None: kwargs["index"] = index
        until = _Until("select", args)
        left = until.at_least_ms()
        try:
            result = await loc.select_option(**kwargs, timeout=left)
        except PlaywrightTimeoutError as exc:
            raise until.of_all(exc, left) from exc
        except Exception as exc:
            wanted = label if label is not None else value
            if "not a <select>" not in str(exc) or wanted is None:
                raise
            # A custom dropdown (Radix, MUI, ...): a button that opens a list.
            page = _need_session(d).page
            button = await loc.element_handle(timeout=until.at_least_ms())
            frame = await _frame_of(page, button)
            await _reach.reach(page, loc, "select", until.at_least_ms(), limit_ms=until.limit_ms)
            await loc.click(timeout=until.at_least_ms())
            try:
                option, text = await _custom_option(frame, str(wanted), until)
            except Exception:
                # The next try clicks the button again, which would close a list left open.
                with contextlib.suppress(Exception):
                    if await bounded(frame.get_by_role("option").count(), "options"):
                        await bounded(page.keyboard.press("Escape"), "Escape", INPUT_TIMEOUT_S)
                raise
            await _reach.reach(page, option, "select", until.at_least_ms(), limit_ms=until.limit_ms)
            await option.click(timeout=until.at_least_ms())
            return {"selected": [text], "custom_dropdown": True}
        return {"selected": result}

    @daemon.handler("scroll")
    async def _scroll(d, args):
        s = _need_session(d)
        if "target" in args and args["target"]:
            loc = _resolve_target(d, args["target"])
            await loc.scroll_into_view_if_needed()
            return {"scrolled_to": args["target"]}
        dx = int(args.get("dx", 0))
        dy = int(args.get("dy", 0))
        await bounded(s.page.mouse.wheel(dx, dy), "scroll", left_s(args), acts=True)
        return {"scrolled": [dx, dy]}

    @daemon.handler("is")
    async def _is(d, args):
        """Element state check: visible / enabled / checked / hidden."""
        loc = _resolve_target(d, args["target"])
        state = args.get("state", "visible")
        method = {
            "visible": loc.is_visible,
            "hidden": loc.is_hidden,
            "enabled": loc.is_enabled,
            "disabled": loc.is_disabled,
            "checked": loc.is_checked,
            "editable": loc.is_editable,
        }.get(state)
        if method is None:
            raise ValueError(f"unknown state: {state}")
        return {"state": state, "value": await bounded(method(), "element state", 30)}

    # ─── viewport ─────────────────────────────────────────────────────────

    @daemon.handler("viewport")
    async def _viewport(d, args):
        s = _need_session(d)
        if "width" in args and "height" in args:
            await bounded(s.page.set_viewport_size(
                {"width": int(args["width"]), "height": int(args["height"])}
            ), "viewport", 30)
        size = s.page.viewport_size or {}
        out = {"width": size.get("width"), "height": size.get("height")}
        # 0.19.3: on a scaled session the CSS viewport is no longer the size a
        # screenshot comes back at — report the scale AND the device-pixel dims so a
        # caller sizing a capture doesn't have to know the multiplication. Only when
        # scaled, so an ordinary session's response is byte-identical to before.
        # (A resize keeps the scale: Playwright re-applies its context
        # deviceScaleFactor on set_viewport_size — verified.)
        scale = float(getattr(s, "device_scale_factor", 1.0) or 1.0)
        if scale > 1:
            out["scale"] = scale
            if size.get("width") and size.get("height"):
                out["device_width"] = int(size["width"] * scale)
                out["device_height"] = int(size["height"] * scale)
        return out

    # ─── storage (cookies + localStorage + sessionStorage) ────────────────

    @daemon.handler("storage_export")
    async def _storage_export(d, args):
        s = _need_session(d)
        path = args.get("path")
        if path:
            real = fspolicy.check_write(path, verb="storage_export")
        state = await bounded(s.context.storage_state(), "saved logins", 60)
        if path:        # not by Playwright: it leaves the file readable for everyone
            import json as _json
            secure_write(Path(real), _json.dumps(state))
            return {"path": path}
        return {"state": state}

    @daemon.handler("storage_restore")
    async def _storage_restore(d, args):
        """Restore cookies + per-origin localStorage + sessionStorage from a
        Playwright storage-state JSON.

        Cookies apply context-wide via add_cookies. Per-origin localStorage and
        sessionStorage are replayed by navigating to each origin's URL once
        and writing via JS — this is how Playwright itself rehydrates state at
        context creation, but we do it in-session.

        We RESTORE the original page URL afterwards unless it was about:blank
        OR the current URL is already one of the origins (in which case we
        don't navigate at all — caller is on a real page and we leave them there).

        A site that can't be restored is listed in `failed` and doesn't stop the others.
        """
        import json as _json
        path = args.get("path")
        if path:
            real = fspolicy.check_read(path, verb="storage_restore")
            state = _json.loads(Path(real).read_text())
        else:
            state = args.get("state") or {}

        s = _need_session(d)
        origins = state.get("origins") or []
        # Origins come from caller-supplied state: each one is navigated to.
        for origin in origins:
            fspolicy.check_nav_url(origin.get("origin"), verb="storage_restore")
        await s.context.add_cookies(state.get("cookies", []))

        active, original_url = s.page, s.page.url
        here = _origin_of(original_url)
        todo = [o for o in origins if _origin_of(o.get("origin"))
                and (o.get("localStorage") or o.get("sessionStorage"))]
        todo.sort(key=lambda o: _origin_of(o["origin"]) != here)       # the open page's first
        in_place = here is not None and here in {_origin_of(o.get("origin")) for o in origins}
        wrote = {"localStorage": 0, "sessionStorage": 0}
        failed = []

        async def put(page, origin, *stores):
            """Write into `page`. The script itself checks that it runs at that very site: a
            similar address, or one the page has moved on to, must not get the login."""
            for store in stores:
                items = origin.get(store) or []
                if not items:
                    continue
                n = await bounded(page.evaluate(
                    f"""([site, items]) => {{
                        if (location.origin !== new URL(site).origin) return null;
                        let n = 0;
                        for (const {{name, value}} of items) {{
                            try {{ {store}.setItem(name, value); n++; }} catch(e) {{}}
                        }}
                        return n;
                    }}""", [origin["origin"], items]), f"{store} restore", 30)
                if n is None:
                    raise RuntimeError(f"the page went to {site_of(page.url)}")
                wrote[store] += n
                if n < len(items):
                    raise RuntimeError(f"the site took {n} of {len(items)} items for {store}")

        async def in_own_tab(origin):
            """The caller's page stays where it is. sessionStorage belongs to a tab, so that
            of another site can't be put back from here."""
            s.checking_login += 1       # keeps the new tab from becoming the active one
            try:
                tab = await bounded(s.context.new_page(), "new tab", 30)
                s.check_tabs.add(tab)
                try:
                    await tab.goto(origin["origin"], wait_until="domcontentloaded",
                                   timeout=RESTORE_SITE_MS)
                    await put(tab, origin, "localStorage")
                finally:
                    with contextlib.suppress(Exception):
                        await bounded(tab.close(), "closing the tab")
                    s.check_tabs.discard(tab)
            finally:
                s.checking_login -= 1

        for origin in todo:
            own_tab = in_place and _origin_of(origin["origin"]) != here
            try:
                if not in_place:
                    await active.goto(origin["origin"], wait_until="domcontentloaded",
                                      timeout=RESTORE_SITE_MS)
                if not own_tab:
                    await put(active, origin, "localStorage", "sessionStorage")
                elif origin.get("localStorage"):
                    await in_own_tab(origin)
            except Exception as exc:  # noqa: BLE001 — the other sites are still to come
                if not own_tab and is_crash_error(exc):
                    raise               # the session's own page is gone: the dispatcher heals it
                failed.append({"origin": mask_logins(origin["origin"]),
                               "error": mask_logins(str(exc).partition("\n")[0])})
        out = {
            "cookies": len(state.get("cookies", [])),
            "origins": len(origins),
            "localStorage_items": wrote["localStorage"],
            "sessionStorage_items": wrote["sessionStorage"],
            "in_place": in_place,
        }
        # Restore caller's original URL if it was meaningful
        if origins and not in_place and original_url and original_url not in ("about:blank", ""):
            _invalidate_snapshot(d)
            try:
                await active.goto(original_url, wait_until="domcontentloaded")
            except Exception as exc:  # noqa: BLE001 — what was restored stays restored
                if is_crash_error(exc):
                    raise
                out["page_error"] = "the page from before did not load again: " + mask_logins(
                    str(exc).partition("\n")[0])
        if failed:
            out["failed"] = failed
            if len(failed) == len(todo) and not any(wrote.values()):
                raise NothingRestored(
                    "none of the saved sites could be restored"
                    + (", only the cookies" if out["cookies"] else "") + ": "
                    + "; ".join(f"{f['origin']}: {f['error']}" for f in failed), failed)
        return out

    @daemon.handler("cookies")
    async def _cookies(d, args):
        s = _need_session(d)
        return {"cookies": await s.context.cookies()}

    # ─── waits ────────────────────────────────────────────────────────────

    @daemon.handler("wait_selector")
    async def _wait_selector(d, args):
        _need_session(d)
        sel = args["selector"]
        state = args.get("state", "visible")
        timeout = int(args.get("timeout_ms", 30_000))
        # One grammar with click/fill: @text:, @label:, @role: and refs work
        # here too. A locator must match one element, so take the first; the
        # old wait_for_selector did the same.
        await _resolve_target(d, sel).first.wait_for(state=state, timeout=timeout)
        return {"matched": sel, "state": state}

    @daemon.handler("wait_ref")
    async def _wait_ref(d, args):
        s = _need_session(d)
        ref = args["ref"]
        state = args.get("state", "visible")
        timeout = int(args.get("timeout_ms", 30_000))
        loc = elements.resolve(s.page, getattr(d, "_snapshot", None), ref)
        await loc.wait_for(state=state, timeout=timeout)
        return {"matched": ref, "state": state}

    @daemon.handler("wait_url")
    async def _wait_url(d, args):
        s = _need_session(d)
        pattern = args["pattern"]
        page = s.page
        limit = int(args.get("timeout_ms", 30_000)) / 1000 or 3600.0       # 0 is no limit
        end = time.monotonic() + limit
        since_input = s.input_watch(page)
        async with contextlib.nullcontext(since_input) if since_input else RequestWatch(page) as watch:
            await page.wait_for_url(pattern, timeout=limit * 1000, wait_until="commit")
            # Not until everything has loaded: one picture that never comes would cost the whole limit.
            left = max(0.5, end - time.monotonic())
            try:
                await bounded(page.wait_for_function("document.readyState !== 'loading'", timeout=left * 1000),
                              "page", left + 0.5)
            except (TimeoutError, PlaywrightTimeoutError) as exc:
                raise TimeoutError(f"wait_url: the address is right, but the page wasn't read in within {limit:g}s"
                                   ) from exc
            settled = await wait_settled(page, watch=watch, cap_ms=int(min(5.0, max(0.5, end - time.monotonic())) * 1000))
        return {"url": page.url, **({} if settled else {"still_rendering": True})}

    @daemon.handler("wait_load")
    async def _wait_load(d, args):
        s = _need_session(d)
        state = args.get("state", "load")
        timeout = int(args.get("timeout_ms", 30_000))
        await s.page.wait_for_load_state(state, timeout=timeout)
        return {"state": state}

    @daemon.handler("wait_fn")
    async def _wait_fn(d, args):
        s = _need_session(d)
        expr = args["expr"]
        timeout = int(args.get("timeout_ms", 30_000))
        # Playwright's own timeout normally fires first; it overruns on a stuck page.
        in_page = bool(args.get("in_page", False))
        try:
            await bounded(s.page.wait_for_function(expr, timeout=timeout, isolated_context=not in_page),
                          "wait_fn", timeout / 1000 + 2 if timeout > 0 else None)
        except Exception as exc:
            thrown = _re.match(r"Page\.wait_for_function: (?!SyntaxError)\w*Error: ", str(exc))
            if in_page or not (thrown or isinstance(exc, PlaywrightTimeoutError)):
                raise
            what, _, where = str(exc).partition("\n")
            raise type(exc)(
                f"{what}\nThe variables of the page's own scripts can't be seen like this. If the expression needs "
                f"them: `vb wait fn --in-page` (`in_page: true`)\n{where}".rstrip()) from exc
        return {"satisfied": True}

    @daemon.handler("sleep")
    async def _sleep(d, args):
        import asyncio as _asyncio
        ms = int(args.get("ms", 1000))
        await _asyncio.sleep(ms / 1000)
        return {"slept_ms": ms}

    # ─── pages ────────────────────────────────────────────────────────────

    @daemon.handler("pages")
    async def _pages(d, args):
        s = _need_session(d)
        out = []
        for i, p in enumerate(s.context.pages):
            try:
                title = await bounded(p.title(), "tab title", 3)
            except TimeoutError:
                title = ""      # one hung tab must not hide the others
            out.append({"index": i, "url": p.url, "title": title,
                        "active": p is s.page})
        return {"pages": out}

    @daemon.handler("page_new")
    async def _page_new(d, args):
        s = _need_session(d)
        page = await s.context.new_page()
        s.page = page
        s.frame_ref = None        # it belongs to the tab before
        return {"url": page.url, "index": len(s.context.pages) - 1}

    @daemon.handler("page_switch")
    async def _page_switch(d, args):
        s = _need_session(d)
        i = int(args["index"])
        s.page = s.context.pages[i]
        s.frame_ref = None        # it belongs to the tab before
        if s.page not in s.crashed:     # a dead tab never answers
            await bounded(s.page.bring_to_front(), "switching to the tab")
        return {"url": s.page.url, "index": i}

    @daemon.handler("page_close")
    async def _page_close(d, args):
        s = _need_session(d)
        await s.page.close()
        if live := _live_tabs(s):
            s.page = live[0]
        s.frame_ref = None        # it belongs to the tab before
        return {"remaining": len(s.context.pages)}

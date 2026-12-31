"""Second batch of handlers: semantic locators, iframes, mouse, file ops,
dialogs, downloads, PDF, tracing, overrides, network capture, annotated
screenshots, content replacement.

Registered via `register_extra(daemon)` from server.py after the base set.
"""
from __future__ import annotations

import asyncio
import base64
import json as _json
import logging
import re
import re as _re_local
import time
from io import BytesIO
from pathlib import Path

from . import elements, observe as _observe_mod
from .browser import is_crash_error
from .registry import current_session_ctx as _session_ctx
from .reach import after_a_move, reach, reach_point
from .settle import INPUT_TIMEOUT_S, MayHaveActed, bounded, picture
from .. import fspolicy


def _entry(d):
    """The SessionEntry of the current call (None outside a session)."""
    return d.registry.get(_session_ctx.get())

log = logging.getLogger("vibatchium.handlers_extra")

# How long the browser step of `search` waits for a place among the one-shot sessions.
SEARCH_QUEUE_S = 20.0


def _body_capture_fields(raw: bytes, max_body: int) -> dict:
    """Truncate a response body to max_body and decode it into capture fields.

    Returns {"text": str} for utf-8 bodies or {"b64": str} for binary, plus
    {"truncated": True} when the cap was hit. A size cut can land mid multi-byte
    UTF-8 char, so on a strict-decode failure of a TRUNCATED body we back off up
    to 3 bytes to the last valid boundary rather than mislabel otherwise-text as
    binary (mirrors fetch.truncate_body). Used by wait_response and the
    network_start body-capture listener so both behave identically.
    """
    out: dict = {}
    if len(raw) > max_body:
        raw = raw[:max_body]
        out["truncated"] = True
    try:
        out["text"] = raw.decode("utf-8")
        return out
    except UnicodeDecodeError:
        if out.get("truncated"):
            for back in range(1, 4):
                try:
                    out["text"] = raw[:-back].decode("utf-8")
                    return out
                except UnicodeDecodeError:
                    continue
        out["b64"] = base64.b64encode(raw).decode()
        return out


# Pillow is optional — only required for `screenshot --annotate`. We import
# lazily to keep the base install thin.
try:  # pragma: no cover - depends on whether pillow is installed
    from PIL import Image, ImageDraw, ImageFont
    _HAS_PILLOW = True
except Exception:  # noqa: BLE001
    _HAS_PILLOW = False

# map_compact bbox=True resolves+measures each ref (a CDP round-trip); cap the
# total fan-out (_MAX) and smooth the concurrent burst (_CONCURRENCY) so a huge
# page can't spawn hundreds of simultaneous bounding_box calls on the shared box.
_MAP_BBOX_MAX = 200
_MAP_BBOX_CONCURRENCY = 24

# candidates: cap how many matches we describe for an ambiguous target.
_CANDIDATES_MAX = 50
# one isolated-context describe of a single candidate element (no DOM mutation).
_CANDIDATE_DESCRIBE_JS = r"""(el) => {
  const t = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  return {
    tag: el.tagName ? el.tagName.toLowerCase() : null,
    role: el.getAttribute ? (el.getAttribute('role') || null) : null,
    name: (el.getAttribute && (el.getAttribute('aria-label') || el.getAttribute('name')
           || el.getAttribute('placeholder') || '') || '').slice(0, 120) || null,
    text: t,
  };
}"""


def _session(d):
    if d.session is None:
        raise RuntimeError("no browser session — run `vb start` or `attach` first")
    return d.session


DOWNLOAD_SAVE_S = 100       # the client stops waiting at 120
BANNER_CHECK_S = 10         # for all buttons of a page together


def _surface(d):
    """Active page-or-frame. All locator-class verbs use this so iframe
    switching is transparent."""
    return _session(d).target


# Is this button part of a banner? Looks at the boxes around it, from the inside out. A box
# with main, or with nav if nothing speaks of cookies, is the page itself. Cookie words count
# only outside of links, and in a box that isn't fixed also only without a page title, footer
# or text field. An iframe that speaks of cookies is a banner as a whole.
_IN_BANNER_JS = """(el) => {
  const words = /cookie|consent|gdpr|newsletter/i;
  const banner = /(cookie|consent)[\\w-]*(banner|bar|notice|popup|modal)/i;
  const form = 'h1, footer, select, textarea, ' +
    'input:not([type=checkbox], [type=radio], [type=hidden], [type=button], [type=submit])';
  const has = (n, what) => n.matches(what) || n.querySelector(what) !== null;
  const says = (n, most) => {
    let text = n.innerText || '';
    if (text.length >= most) return false;
    for (const a of n.querySelectorAll('a')) text = text.replace(a.innerText, '');
    return words.test(text);
  };
  const framed = window !== window.top;
  if (framed && says(document.body, Infinity)) return true;
  for (let n = el; n; n = n.parentElement || (n.getRootNode() || {}).host) {
    if (!framed && (n === document.body || n === document.documentElement)) return false;
    if (n.matches('dialog, [role=dialog], [role=alertdialog], [aria-modal=true]')) return true;
    if (has(n, 'main, [role=main]')) return false;
    const named = n.id + ' ' + n.getAttribute('class');
    if (n !== el && banner.test(named)) return true;
    const fixed = ['fixed', 'sticky'].includes(getComputedStyle(n).position);
    if (fixed && says(n, Infinity)) return true;
    if (has(n, 'nav')) return false;
    if (fixed) return true;
    if (n !== el && !has(n, form) && (words.test(named) || says(n, 800))) return true;
  }
  return false;
}"""

_REF_TARGET_RE = re.compile(r"^\s*(?:@?(?:f\d+)?e\d+|\[ref=(?:f\d+)?e\d+\])\s*$")


def _guarded_locator(d, surface, target):
    """resolve_target with the stale-@eN-ref guard the base action verbs enforce:
    a ref can't resolve once a navigation invalidated the last snapshot, so give the
    same actionable 'run `vb map`' error instead of a raw Playwright aria-ref failure."""
    if _REF_TARGET_RE.match(target) and getattr(d, "_snapshot", None) is None:
        raise RuntimeError(
            f"ref {target!r} cannot be resolved — last `map` was invalidated by a "
            f"navigation. Run `vb map` to refresh the snapshot first."
        )
    return elements.resolve_target(surface, getattr(d, "_snapshot", None), target)


#: The only curl_cffi `proxies` value that actually means "no proxy". Passing
#: None or {} leaves libcurl free to read HTTP(S)_PROXY / ALL_PROXY out of the
#: daemon's inherited environment (measured: an https target is proxied under
#: HTTPS_PROXY or ALL_PROXY even with proxies=None). Egress control is the whole
#: point of these lanes, so "direct" has to be stated explicitly, not implied.
_DIRECT_PROXIES = {"http": "", "https": ""}

#: One round-trip for the identity `fetch` presents: the UA plus the low-entropy
#: client hints the browser itself sends (`userAgentData` is secure-context
#: only, so it can be null on an http:// or about:blank page).
_FETCH_IDENTITY_JS = (
    "({ua: navigator.userAgent, uad: navigator.userAgentData ? "
    "{brands: navigator.userAgentData.brands.map(b => ({brand: b.brand, version: b.version})), "
    "mobile: navigator.userAgentData.mobile, platform: navigator.userAgentData.platform} "
    ": null})"
)


def register_extra(daemon) -> None:
    # ─── find (semantic locators) ─────────────────────────────────────────

    @daemon.handler("find")
    async def _find(d, args):
        """Locate elements by one of several semantic strategies.
        kind: text | label | placeholder | role | testid | xpath | alt | title | css
        """
        surf = _surface(d)
        kind = args.get("kind", "text")
        query = args["query"]
        exact = bool(args.get("exact", False))

        if kind == "text":
            loc = surf.get_by_text(query, exact=exact)
        elif kind == "label":
            loc = surf.get_by_label(query, exact=exact)
        elif kind == "placeholder":
            loc = surf.get_by_placeholder(query, exact=exact)
        elif kind == "role":
            name = args.get("name")
            loc = surf.get_by_role(query, name=name, exact=exact) if name else surf.get_by_role(query)
        elif kind == "testid":
            loc = surf.get_by_test_id(query)
        elif kind == "xpath":
            loc = surf.locator(f"xpath={query}")
        elif kind == "alt":
            loc = surf.get_by_alt_text(query, exact=exact)
        elif kind == "title":
            loc = surf.get_by_title(query, exact=exact)
        elif kind == "css":
            loc = surf.locator(query)
        else:
            raise ValueError(f"unknown locator kind: {kind}")

        count = await bounded(loc.count(), "element count", 30)
        first_text = ""
        if count > 0:
            try:
                first_text = (await loc.first.inner_text(timeout=1_000))[:200]
            except Exception:  # noqa: BLE001
                pass
        return {"count": count, "kind": kind, "query": query, "first_text": first_text}

    @daemon.handler("count")
    async def _count(d, args):
        """Count elements matching a CSS selector, @eN, or @prefix:value form."""
        surf = _surface(d)
        loc = elements.resolve_target(surf, getattr(d, "_snapshot", None),
                                      args["target"])
        return {"count": await bounded(loc.count(), "element count", 30)}

    @daemon.handler("content")
    async def _content(d, args):
        """Replace the page's HTML wholesale (Vibium parity)."""
        s = _session(d)
        html = args["html"]
        wait_until = args.get("wait_until", "domcontentloaded")
        await s.page.set_content(html, wait_until=wait_until)
        return {"set": True, "url": s.page.url}

    # ─── frames ───────────────────────────────────────────────────────────

    @daemon.handler("frames")
    async def _frames(d, args):
        """List live (non-detached) frames. Patchright keeps detached child
        frames in main_frame.child_frames until GC; filter them so stale
        iframe references from prior navigations don't show up."""
        s = _session(d)

        def is_live(frame):
            try:
                return not frame.is_detached()
            except Exception:  # noqa: BLE001
                return True

        def walk(frame, depth=0):
            if not is_live(frame):
                return
            yield (frame, depth)
            for child in frame.child_frames:
                yield from walk(child, depth + 1)

        seen = set()
        out = []
        for frame, depth in walk(s.page.main_frame):
            # de-dupe by url+name in case Patchright still reports duplicates
            key = (frame.name, frame.url)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "name": frame.name,
                "url": frame.url,
                "depth": depth,
                "is_main": frame is s.page.main_frame,
                "active": frame is (s.frame_ref or s.page.main_frame),
            })
        return {"frames": out}

    @daemon.handler("frame")
    async def _frame(d, args):
        """Switch the active iframe context for subsequent ops.
        Match by name (exact) or by URL substring; pass no name/url to clear."""
        s = _session(d)
        name = args.get("name")
        url = args.get("url")
        if not name and not url:
            s.frame_ref = None
            return {"active": "main", "cleared": True}

        def is_live(frame):
            try:
                return not frame.is_detached()
            except Exception:  # noqa: BLE001
                return True

        def walk(frame):
            if not is_live(frame):
                return
            yield frame
            for child in frame.child_frames:
                yield from walk(child)

        for f in walk(s.page.main_frame):
            if name and f.name == name:
                s.frame_ref = f
                return {"active": f.name or "(unnamed)", "url": f.url}
            if url and url in (f.url or ""):
                s.frame_ref = f
                return {"active": f.name or "(unnamed)", "url": f.url}
        raise RuntimeError(f"no frame matching name={name!r} url={url!r}")

    # ─── mouse (xy pixel control) ─────────────────────────────────────────

    @daemon.handler("mouse")
    async def _mouse(d, args):
        """Pixel-coord mouse control.

        Wave 6.2b: if the session has humanize enabled (via `humanize_on`),
        `click` and `wheel` actions route through the humanization layer —
        Bezier mouse trajectory, gaussian-sampled dwell, sinusoidal scroll
        inertia. `move`/`dblclick`/`down`/`up` stay direct (don't make sense
        to humanize a raw `mouse.down` event).
        """
        from .registry import current_session_ctx as _ctx
        s = _session(d)
        entry = d.registry.get(_ctx.get())
        humanize = bool(entry.flags.get("humanize")) if entry else False
        action = args["action"]
        x = float(args.get("x", 0))
        y = float(args.get("y", 0))
        button = args.get("button", "left")
        m = s.page.mouse
        # Humanized branches record where they left the pointer (per page — see
        # ambient.get_cursor). With ambient on, the plain branches record it too,
        # so the next burst starts from the real position instead of teleporting
        # (gated so default-off sessions behave exactly as before).
        from .ambient import get_cursor, set_cursor
        amb_on = d._ambient.is_on(_ctx.get())
        track = humanize or amb_on
        if action in ("click", "dblclick"):
            async def approach():
                from ..humanize import humanized_move
                await humanized_move(s.page, x, y, start=get_cursor(entry, s.page))
                set_cursor(entry, (x, y), s.page)
            left = await reach_point(s.page, x, y, f"mouse {action}", approach if humanize else None)
        if action == "click":
            if humanize:
                from ..humanize import humanized_click
                cursor = get_cursor(entry, s.page)
                new_cursor = await humanized_click(
                    s.page, x, y, button=button, cursor_pos=cursor,
                )
                set_cursor(entry, new_cursor, s.page)
            else:
                await bounded(m.click(x, y, button=button), f"mouse {action}", left, acts=True)
                if track:
                    set_cursor(entry, (x, y), s.page)
        elif action == "dblclick":
            await bounded(m.dblclick(x, y, button=button), f"mouse {action}", left, acts=True)
            if amb_on:
                set_cursor(entry, (x, y), s.page)
        elif action == "move":
            if humanize:
                from ..humanize import humanized_move
                cursor = get_cursor(entry, s.page) if entry else None
                await humanized_move(s.page, x, y, start=cursor)
            else:
                await bounded(m.move(x, y, steps=int(args.get("steps", 1))),
                              "mouse move", 60)
            if entry is None or not entry.flags.get("_buttons_down"):
                await after_a_move(s.page, x, y)
            if track:
                set_cursor(entry, (x, y), s.page)
        elif action == "down":
            # A held button turns any pointer move into a drag/selection —
            # ambient refuses to move while this is set. Set it first: a press
            # that times out may still land.
            if entry is not None:
                entry.flags["_buttons_down"] = True
            await bounded(m.down(button=button), "mouse down",
                              INPUT_TIMEOUT_S, acts=True)
        elif action == "up":
            await bounded(m.up(button=button), f"mouse {action}",
                              INPUT_TIMEOUT_S, acts=True)
            if entry is not None:
                entry.flags.pop("_buttons_down", None)
        elif action == "wheel":
            dx = float(args.get("dx", 0))
            dy = float(args.get("dy", 0))
            if humanize:
                from ..humanize import humanized_scroll
                sent = await humanized_scroll(
                    s.page, dx, dy,
                    device=entry.flags.get("scroll_device") if entry else None,
                    device_key=entry.name if entry else None)
                out = {"action": action, "x": x, "y": y, "humanized": humanize,
                       "scrolled_dy": round(sent, 2)}
                # A swipe replay is bounded per call: say so, or a "scroll to
                # the bottom" caller thinks it got there.
                if abs(sent) < abs(dy) - 0.5:
                    out["truncated"] = True
                    out["note"] = ("humanized wheel is bounded per call; call "
                                   "again for the remaining distance")
                return out
            else:
                await bounded(m.wheel(dx, dy), f"mouse {action}",
                              INPUT_TIMEOUT_S, acts=True)
        else:
            raise ValueError(f"unknown mouse action: {action}")
        return {"action": action, "x": x, "y": y, "humanized": humanize}

    # ─── Wave 6.2b: humanize per-session toggle ──────────────────────────

    def _scroll_device_status(entry) -> dict:
        """Which device this session's humanized wheel replays, if a swipe
        library is installed (None = sin curve)."""
        from ..humanize import load_gesture_library, scroll_device_for
        library = load_gesture_library()
        if not library:
            return {"scroll_device": None, "scroll_seeds": False}
        return {"scroll_device": scroll_device_for(
                    library, pinned=entry.flags.get("scroll_device"), key=entry.name),
                "scroll_seeds": True}

    @daemon.handler("humanize_on")
    async def _humanize_on(d, args):
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            raise RuntimeError(
                "humanize requires a running session — start one first"
            )
        device = args.get("scroll_device")
        if device not in (None, "", "wheel", "trackpad"):
            raise ValueError("scroll_device must be wheel, trackpad or \"\" (clear)")
        entry.flags["humanize"] = True
        if device:
            entry.flags["scroll_device"] = device
        elif device == "":
            entry.flags.pop("scroll_device", None)
        return {"humanize": True, "session": entry.name,
                **_scroll_device_status(entry)}

    @daemon.handler("humanize_off")
    async def _humanize_off(d, args):
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            return {"humanize": False, "note": "no running session"}
        entry.flags["humanize"] = False
        entry.flags.pop("scroll_device", None)
        from .ambient import clear_cursor
        clear_cursor(entry)
        return {"humanize": False, "session": entry.name}

    @daemon.handler("humanize_status")
    async def _humanize_status(d, args):
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            return {"humanize": False, "note": "no running session"}
        return {"humanize": bool(entry.flags.get("humanize")),
                "session": entry.name, **_scroll_device_status(entry)}

    @daemon.handler("humanize_ambient")
    async def _humanize_ambient(d, args):
        """Opt-in ambient pointer activity BETWEEN verbs (daemon/ambient.py).

        mode=on|off|status. `on` starts a per-session task that, while the
        session is idle, emits low-rate pointer drifts / micro-corrections /
        reading scrolls, steering clear of elements that look interactive
        (best-effort: script-attached hover handlers are invisible to the
        filter) — never clicks, types,
        selects or navigates, never runs during a verb, never on a frozen
        session, and goes quiet `horizon_s` after the last verb. Independent of
        `humanize on` (which shapes input DURING verbs); they share one cursor.
        """
        from .registry import current_session_ctx as _ctx
        name = _ctx.get()
        mode = str(args.get("mode") or "status").lower()
        mgr = d._ambient
        if mode in ("off", "disable", "false", "0"):
            return mgr.disable(name)
        if mode == "status":
            return mgr.status(name)
        if mode not in ("on", "enable", "true", "1"):
            raise ValueError(f"humanize_ambient mode must be on|off|status, got {mode!r}")
        entry = d.registry.get(name)
        if entry is None:
            raise RuntimeError("ambient requires a running session — start one first")
        from .ambient import ambient_horizon
        seed, horizon = args.get("seed"), args.get("horizon_s")
        clamped = False
        if fspolicy.in_agent_scope():
            # Agent surfaces (MCP, a --caps REST shim) get the behaviour, not
            # the knobs: a fixed seed re-twins sessions that the per-session
            # derived seed keeps apart (and could copy another bot's rhythm),
            # and a long horizon keeps synthetic input flowing on a session
            # long after its agent went away. The operator's configured
            # horizon (VIBATCHIUM_AMBIENT_HORIZON, else 180 s) is the ceiling.
            if seed is not None:
                raise PermissionError(
                    "humanize_ambient: `seed` is operator-only — agent surfaces "
                    "get the per-session derived seed (set it from the CLI: "
                    "`vb --session NAME humanize ambient on --seed N`)")
            cap = ambient_horizon(None)
            if horizon is not None and ambient_horizon(horizon) > cap:
                horizon, clamped = cap, True
        res = mgr.enable(name, entry, seed=seed, horizon_s=horizon,
                         scroll=args.get("scroll", True) is not False)
        if clamped:
            res["horizon_clamped"] = True
        res["note"] = ("ambient scroll moves the viewport between verbs: re-read "
                       "positions before a coordinate click (scroll is paused after "
                       "screenshot/candidates/mouse until the next verb that "
                       "navigates or acts — reads keep it paused), or pass "
                       "scroll=false")
        return res

    # ─── upload ───────────────────────────────────────────────────────────

    @daemon.handler("upload")
    async def _upload(d, args):
        """Set files on an input[type=file] element.

        Every path is confined by fspolicy BEFORE the page is touched: an
        upload is the one verb that moves local bytes to a remote site, so a
        prompt-injected `upload ~/.ssh/id_ed25519` must die here."""
        target = args["target"]
        files = args["files"]
        if isinstance(files, str):
            files = [files]
        resolved = fspolicy.check_upload(files)
        surf = _surface(d)
        loc = elements.resolve_target(surf, getattr(d, "_snapshot", None), target)
        await loc.set_input_files(resolved)
        return {"uploaded": files, "to": target}

    @daemon.handler("upload_next")
    async def _upload_next(d, args):
        """Arm the next native file chooser of the active page with files
        (one shot, expiring). Choosers are intercepted only while armed.

        For upload buttons with no <input type=file> in the DOM: arm, then
        click the button any way you like. Paths pass the same fspolicy check
        as `upload`, here at arm time."""
        from . import file_chooser
        files = args["files"]
        if isinstance(files, str):
            files = [files]
        if not files:
            raise ValueError("upload_next needs at least one file")
        resolved = fspolicy.check_upload(files, verb="upload_next")
        timeout_s = float(args.get("timeout_s", 30))
        if not 0 < timeout_s <= 600:
            raise ValueError("timeout_s must be in (0, 600]")
        s = _session(d)
        file_chooser.arm(s, files, resolved, timeout_s)
        await file_chooser.ready(s)       # intercepting before we say "armed"
        return file_chooser.status(s)

    @daemon.handler("upload_status")
    async def _upload_status(d, args):
        """Whether the armed chooser was filled. `wait_s` waits for an armed,
        not-yet-settled chooser (the click that opens it returns before the
        chooser event arrives)."""
        from . import file_chooser
        s = _session(d)
        await file_chooser.wait_settled(s, min(float(args.get("wait_s", 0)), 60.0))
        return file_chooser.status(s)

    # ─── dialogs ──────────────────────────────────────────────────────────

    @daemon.handler("dialog_policy")
    async def _dialog_policy(d, args):
        """Set how dialogs (alert, confirm, prompt, leaving a page) are answered from now on, in
        all tabs. The listener itself is there from the start (noticed.py)."""
        policy = {"action": args.get("action", "dismiss"),      # accept | dismiss
                  "text": args.get("text")}                     # for a prompt, when accepting
        _session(d).dialog_policy = policy
        return dict(policy)

    # ─── downloads ────────────────────────────────────────────────────────

    @daemon.handler("download_arm")
    async def _download_arm(d, args):
        """Record downloads from now on. Only an attached Chrome and the nodriver backend need it:
        other sessions do so from the start."""
        from .browser import arm_downloads
        s = _session(d)
        arm_downloads(s)
        return {"armed": True, "count": len(s.downloads)}

    @daemon.handler("download_list")
    async def _download_list(d, args):
        s = _session(d)
        return {
            "downloads": [
                {"index": e["index"], "url": e["url"], "suggested_filename": e["suggested_filename"]}
                for e in s.downloads
            ]
        }

    @daemon.handler("download_save")
    async def _download_save(d, args):
        path = args["path"]
        real = fspolicy.check_write(path, verb="download_save")
        s = _session(d)
        i = int(args["index"])
        entry = s.downloads[i]
        try:
            await bounded(entry["download"].save_as(real), "download", DOWNLOAD_SAVE_S)
        except TimeoutError:
            raise TimeoutError(f"the download is still running after {DOWNLOAD_SAVE_S} s. It "
                               f"goes on in the background and is written to {path} at its "
                               f"end, if the session stays open") from None
        return {"saved": path, "from_url": entry["url"]}

    # ─── pdf ──────────────────────────────────────────────────────────────

    @daemon.handler("pdf")
    async def _pdf(d, args):
        path = args["path"]
        real = fspolicy.check_write(path, verb="pdf")
        s = _session(d)
        await bounded(s.page.pdf(path=real, format=args.get("format", "Letter")), "pdf", 90)
        return {"path": path}

    # ─── tracing (record) ─────────────────────────────────────────────────

    @daemon.handler("record_start")
    async def _record_start(d, args):
        s = _session(d)
        await s.context.tracing.start(
            screenshots=bool(args.get("screenshots", True)),
            snapshots=bool(args.get("snapshots", True)),
            sources=bool(args.get("sources", False)),
        )
        return {"recording": True}

    @daemon.handler("record_stop")
    async def _record_stop(d, args):
        path = args["path"]
        real = fspolicy.check_write(path, verb="record_stop")
        s = _session(d)
        await s.context.tracing.stop(path=real)
        return {"path": path}

    # ─── highlight (visual debug) ─────────────────────────────────────────

    @daemon.handler("highlight")
    async def _highlight(d, args):
        """Draw a 3-second red outline on an @eN or selector via injected JS."""
        target = args["target"]
        ms = int(args.get("ms", 3000))
        surf = _surface(d)
        loc = elements.resolve_target(surf, getattr(d, "_snapshot", None), target)
        await bounded(loc.evaluate(
            "(el, ms) => {"
            "const prev = el.style.outline;"
            "el.style.outline = '3px solid #ff2222';"
            "el.style.outlineOffset = '2px';"
            "setTimeout(() => { el.style.outline = prev; }, ms);"
            "}",
            ms,
        ), "highlight", 35)
        return {"highlighted": target, "ms": ms}

    # ─── geolocation + media overrides ────────────────────────────────────

    @daemon.handler("geolocation")
    async def _geolocation(d, args):
        s = _session(d)
        if args.get("clear"):
            await s.context.clear_permissions()
            return {"cleared": True}
        lat = float(args["lat"])
        lng = float(args["lng"])
        accuracy = float(args.get("accuracy", 10))
        await s.context.set_geolocation({"latitude": lat, "longitude": lng, "accuracy": accuracy})
        await s.context.grant_permissions(["geolocation"])
        return {"lat": lat, "lng": lng, "accuracy": accuracy}

    @daemon.handler("media")
    async def _media(d, args):
        s = _session(d)
        kwargs = {}
        if "media" in args:        kwargs["media"] = args["media"]
        if "color_scheme" in args: kwargs["color_scheme"] = args["color_scheme"]
        if "reduced_motion" in args: kwargs["reduced_motion"] = args["reduced_motion"]
        if "forced_colors" in args: kwargs["forced_colors"] = args["forced_colors"]
        await bounded(s.page.emulate_media(**kwargs), "media", 30)
        return kwargs

    # ─── request interception (route) ─────────────────────────────────────

    @daemon.handler("route_add")
    async def _route_add(d, args):
        """Add a request-interception rule. Mode: abort | fulfill | passthrough.

        PATTERN is a Playwright URL glob. There is no resource-type filter —
        match by host or extension glob (`**/*.png`), not by "images".

        - abort:  request fails (`net::ERR_FAILED`). Use to block third-party
                  trackers during recon, or heavy paths to save bandwidth.
        - fulfill: return a synthetic response. Useful for API mocking and tests.
                   body / status / content_type / headers come from args.
        - passthrough (default): observe + log without altering. Use to record
                   that this pattern was matched (visible in `route_list`).

        COST: adding ANY rule installs a `context.route`, which disables Chrome's
        HTTP cache for the session — a measurable timing / no-304 difference. On
        an anti-bot target (Cloudflare / DataDome / Turnstile) prefer zero rules;
        if interception is genuinely needed, scope the glob to one third-party
        host and `route_clear` it before the challenged navigation.

        Multi-page aware: route is registered on the context, so popups inherit it.
        """
        s = _session(d)
        pattern = args["pattern"]
        mode = args.get("mode", "passthrough")
        body = args.get("body", "")
        status = int(args.get("status", 200))
        content_type = args.get("content_type", "text/plain")
        headers_in = args.get("headers") or {}

        if not hasattr(s, "_routes"):
            s._routes = []  # list of {pattern, mode, body, status, content_type, headers, hits}
        # Allow updating an existing rule with the same pattern
        existing = next((r for r in s._routes if r["pattern"] == pattern), None)
        if existing is not None:
            existing.update(mode=mode, body=body, status=status,
                            content_type=content_type, headers=headers_in)
            existing.setdefault("hits", 0)
            return {"updated": pattern, "mode": mode}

        async def handler(route, request):
            rule = next((r for r in s._routes if r["pattern"] == pattern), None)
            if rule is None:
                await route.continue_()
                return
            rule["hits"] = rule.get("hits", 0) + 1
            if rule["mode"] == "abort":
                await route.abort()
            elif rule["mode"] == "fulfill":
                await route.fulfill(
                    status=rule["status"],
                    body=rule["body"],
                    content_type=rule["content_type"],
                    headers=rule.get("headers") or {},
                )
            else:
                await route.continue_()

        await s.context.route(pattern, handler)
        s._routes.append({
            "pattern": pattern, "mode": mode, "body": body, "status": status,
            "content_type": content_type, "headers": headers_in, "hits": 0,
            "_handler": handler,
        })
        return {"added": pattern, "mode": mode}

    @daemon.handler("route_list")
    async def _route_list(d, args):
        s = _session(d)
        rules = getattr(s, "_routes", [])
        return {
            "routes": [
                {"pattern": r["pattern"], "mode": r["mode"], "hits": r.get("hits", 0)}
                for r in rules
            ]
        }

    @daemon.handler("route_clear")
    async def _route_clear(d, args):
        s = _session(d)
        rules = getattr(s, "_routes", [])
        pattern = args.get("pattern")
        out: dict
        if pattern:
            rule = next((r for r in rules if r["pattern"] == pattern), None)
            if rule is None:
                out = {"cleared": 0}
            else:
                try:
                    await s.context.unroute(pattern, rule.get("_handler"))
                except Exception:  # noqa: BLE001
                    pass
                rules.remove(rule)
                out = {"cleared": 1, "pattern": pattern}
        else:
            # clear all
            n = len(rules)
            for r in rules:
                try:
                    await s.context.unroute(r["pattern"], r.get("_handler"))
                except Exception:  # noqa: BLE001
                    pass
            s._routes = []
            out = {"cleared": n}
        return out

    @daemon.handler("wait_response")
    async def _wait_response(d, args):
        """Wait for a response matching URL pattern; optionally return its body."""
        s = _session(d)
        pattern = args["pattern"]
        timeout = int(args.get("timeout_ms", 30_000))
        capture_body = bool(args.get("body", False))
        max_body = int(args.get("max_body", 1_000_000))

        # Substring of the URL, or a regex. The response has to arrive after
        # this call starts, so start it before the click that triggers it: the
        # verb is unlocked so that click can run while this waits.
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = None

        def matches(r) -> bool:
            return pattern in r.url or (rx is not None and rx.search(r.url) is not None)

        async with s.page.expect_response(matches, timeout=timeout) as info:
            pass
        resp = await info.value
        out = {
            "url": resp.url,
            "status": resp.status,
            "ok": resp.ok,
            "headers": dict(resp.headers),
        }
        if capture_body:
            try:
                body_bytes = await resp.body()
                out.update(_body_capture_fields(body_bytes, max_body))
            except Exception as exc:  # noqa: BLE001
                out["body_error"] = f"{type(exc).__name__}: {exc}"
        return out

    # ─── network capture ─────────────────────────────────────────────────

    @daemon.handler("network_start")
    async def _network_start(d, args):
        """Start an in-memory ring buffer of network events.

        Args:
          max: ring buffer size (default 500)
          url_filter: optional substring; only capture events whose URL
            contains this substring. Cheap server-side filter to avoid
            burning ring-buffer slots on irrelevant asset requests.
          capture_response_headers: when True, response events include a
            `headers` dict. Use sparingly — headers can be 5-30 KB per
            request on modern sites. Required for downstream code that
            needs rate-limit-* or set-cookie inspection.
          capture_response_bodies: when True, response events get a `text`
            (utf-8) or `b64` (binary) field carrying the response body, capped
            at max_body. The body is fetched asynchronously AFTER the response
            event fires, so it lands in the event dict slightly later —
            network_dump drains in-flight body fetches before it returns. PAIR
            WITH url_filter (e.g. a GraphQL op name) so you buffer only the one
            body you want, not every asset. This is the race-free way to
            recover an id/token from the response of an action you trigger via
            a SEPARATE rpc (e.g. a submit click): arm capture, fire the click,
            dump. Unlike `wait_response` it does NOT hold the session lock while
            waiting, so it can be armed-then-triggered on the same session.
            Capture binds the page live at start and — like the rest of network
            capture — does NOT re-attach across a tab/page swap, so arm it on
            the page the action's XHR fires on (same-page).
          max_body: per-body cap in bytes (default 262144).
        """
        s = _session(d)
        if s.network.get("capturing"):
            return {"capturing": True, "already_on": True}
        s.network["events"].clear()
        s.network["_body_tasks"] = []
        s.network["max"] = int(args.get("max", 500))
        url_filter = args.get("url_filter")
        capture_headers = bool(args.get("capture_response_headers", False))
        capture_bodies = bool(args.get("capture_response_bodies", False))
        max_body = int(args.get("max_body", 262_144))

        async def _grab_body(resp, ev):
            # resp.body() is async but the response listener is sync, so we
            # schedule this and let network_dump/network_stop drain it.
            try:
                body = await resp.body()
                ev.update(_body_capture_fields(body, max_body))
            except asyncio.CancelledError:
                # network_stop / a dump-drain timeout can cancel us mid-fetch;
                # leave a marker so the event isn't mistaken for a non-body one.
                ev["body_error"] = "cancelled"
                raise
            except Exception as exc:  # noqa: BLE001
                ev["body_error"] = f"{type(exc).__name__}: {exc}"
            finally:
                ev.pop("body_pending", None)

        def on_request(req):
            if url_filter and url_filter not in req.url:
                return
            if len(s.network["events"]) >= s.network["max"]:
                s.network["events"].pop(0)
            s.network["events"].append({
                "phase": "request",
                "url": req.url,
                "method": req.method,
                "resource_type": req.resource_type,
                "ts": time.time(),
            })

        def on_response(resp):
            if url_filter and url_filter not in resp.url:
                return
            if len(s.network["events"]) >= s.network["max"]:
                s.network["events"].pop(0)
            ev = {
                "phase": "response",
                "url": resp.url,
                "status": resp.status,
                "ts": time.time(),
            }
            if capture_headers:
                try:
                    ev["headers"] = dict(resp.headers)
                except Exception:  # noqa: BLE001
                    # Some pseudo-responses (preflights, redirects) may not
                    # have a stable headers dict; record an empty marker so
                    # downstream code can distinguish "no headers" from
                    # "header capture off".
                    ev["headers"] = {}
            if capture_bodies:
                ev["body_pending"] = True
                s.network["_body_tasks"].append(
                    asyncio.ensure_future(_grab_body(resp, ev))
                )
            s.network["events"].append(ev)

        s.page.on("request", on_request)
        s.page.on("response", on_response)
        s.network["_handlers"] = (on_request, on_response)
        s.network["capturing"] = True
        return {
            "capturing": True,
            "max": s.network["max"],
            "url_filter": url_filter,
            "capture_response_headers": capture_headers,
            "capture_response_bodies": capture_bodies,
        }

    @daemon.handler("network_stop")
    async def _network_stop(d, args):
        s = _session(d)
        if not s.network.get("capturing"):
            return {"capturing": False}
        h = s.network.get("_handlers")
        if h:
            try:
                s.page.remove_listener("request", h[0])
                s.page.remove_listener("response", h[1])
            except Exception:  # noqa: BLE001
                pass
        s.network["capturing"] = False
        for t in s.network.get("_body_tasks", []):
            if not t.done():
                t.cancel()
        s.network["_body_tasks"] = []
        return {"capturing": False, "events": len(s.network["events"])}

    @daemon.handler("network_dump")
    async def _network_dump(d, args):
        s = _session(d)
        # Drain in-flight body-capture tasks (resp.body() is fetched async by
        # the response listener) so captured bodies are present in the dump.
        pending = [t for t in s.network.get("_body_tasks", []) if not t.done()]
        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True), timeout=10,
                )
            except TimeoutError:
                pass
        # Trim settled tasks so the list does not grow unbounded across a
        # long-lived capture (it is only otherwise cleared at start/stop).
        if "_body_tasks" in s.network:
            s.network["_body_tasks"] = [
                t for t in s.network["_body_tasks"] if not t.done()
            ]
        path = args.get("path")
        events = s.network.get("events", [])
        if path:
            # Wave 7.5d: network dumps contain request bodies + Authorization
            # headers + cookies. 0600 instead of inheriting umask (typically
            # 0644/0664).
            from .paths import secure_write as _sw
            real = fspolicy.check_write(path, verb="network_dump")
            _sw(Path(real), _json.dumps(events, indent=2))
            return {"path": path, "events": len(events)}
        return {"events": events}

    async def _proxy_arg(args, verb="fetch"):
        """Parse an explicit `proxy` arg into a curl_cffi proxies dict.

        Unlike the session-inherited path this does NOT swallow a bad value:
        a caller who asked for a specific egress and silently got the host's
        would be worse off than one who got an error, because the whole point
        of passing it is that the host IP must not be used.

        Shared by every curl_cffi lane (`fetch`, `search`); `verb` only names
        the caller in the error, so the message matches the command the user
        actually ran.
        """
        purl = args.get("proxy")
        if not purl:
            return None
        if not isinstance(purl, str):
            raise ValueError(f"{verb} `proxy` must be a proxy URL string")
        # SSRF guard on the PROXY host. The target URL has been guarded since
        # 0.9.0, but an unguarded proxy reopens the same door from the other
        # side: pointing it at a loopback/private address makes curl deliver the
        # request to that service and hand its RESPONSE BODY back — measured, so
        # this is not a theoretical "connection error only". `search` is the
        # sharper case because its whole cap rationale is a fixed target
        # allowlist. Same `allow_internal` opt-out as the target guard, so a
        # legitimate proxy on a private LAN stays reachable deliberately.
        from urllib.parse import urlsplit as _us
        if not args.get("allow_internal"):
            from .. import fetch as _fmod
            full = purl if "://" in purl else "http://" + purl
            try:
                named = _us(full).hostname
            except ValueError:
                named = full
            # Without a host, `parse` below refuses it or takes the provider's own.
            try:
                phost = _fmod.host_to_check(full) if named else None
            except ValueError as e:
                raise ValueError(f"{verb} can't use this `proxy`: {e}") from None
            if phost and await _fmod.looks_internal(phost):
                raise ValueError(
                    f"{verb} refuses an internal/loopback/link-local proxy "
                    f"({phost}) — SSRF guard; pass allow_internal=true to "
                    "override")
        # Imported here, not at module scope: `fetch` is an optional-extra lane
        # and the rest of this module must import without curl_cffi present.
        from .. import fetch as _fetch_mod
        from ..proxy import parse as _pparse
        try:
            return _fetch_mod.proxy_cfg_to_curl(_pparse(purl))
        except Exception as e:
            raise ValueError(f"{verb} could not parse `proxy`: {e}") from e

    # ─── authenticated out-of-browser fetch lane ─────────────────────────
    #
    # 0.9.0 (competitive-landscape lesson): a curl_cffi HTTP request that reuses
    # the LIVE session's identity (cookies + proxy + UA + a Chrome JA3/HTTP2
    # impersonation target) WITHOUT a renderer or JS. For JSON/API/static
    # endpoints behind a login you already established in the browser — fast and
    # fingerprint-correct at the TLS+HTTP2 layer. HARD LIMIT: no JavaScript, so
    # it does NOT defeat a DataDome/Kasada/Turnstile JS challenge — fall back to
    # the real browser for those. Optional dep (`vibatchium[fetch]`), import-
    # guarded like the nodriver backend. Lives in its own `fetch` cap bucket
    # (authenticated arbitrary-URL egress is higher blast-radius than browsing).
    @daemon.handler("fetch")
    async def _fetch(d, args):
        # 0.12.0: fetch can run SESSIONLESS. `s` may be None — when no session
        # exists the dispatcher routes fetch here anyway (SESSIONLESS_FALLBACK_VERBS)
        # and we resolve identity without a live context (see below).
        s = d.session
        url = args.get("url")
        if not isinstance(url, str) or not url:
            raise ValueError("fetch requires `url` (str)")
        if not _re_local.match(r"^https?://", url, _re_local.I):
            raise ValueError("fetch only supports http(s) URLs")
        from .. import fetch as _f

        # SSRF guard (fails fast, before requiring the optional dep): refuse
        # loopback/link-local/private/reserved targets (incl. the cloud metadata
        # endpoint) unless the caller explicitly opts in. The `fetch` cap already
        # gates WHO can call this, but a cap-holder shouldn't get the daemon
        # host's internal network for free. NOTE: validates the INITIAL target
        # only; a public URL that redirects to an internal host is not re-checked
        # (set allow_redirects=false to be strict).
        from ..proxy import load_session_proxy, parse as _proxy_parse
        # An unreadable proxy is an error: a direct request would show the real address.
        saved_proxy = (load_session_proxy(s.profile_dir) if not args.get("proxy")
                       and getattr(s, "profile_dir", None) is not None else None)
        if not args.get("allow_internal"):
            host = _f.host_to_check(url)
            if (_f.names_this_network(host) if args.get("proxy") or saved_proxy
                    else await _f.looks_internal(host)):
                raise ValueError(
                    f"fetch refuses an internal/loopback/link-local target ({host}) "
                    "— SSRF guard; pass allow_internal=true to override"
                )

        # 0.12.0 sessionless precondition — checked BEFORE requiring the optional
        # dep so the actionable guidance shows even in a venv without curl_cffi: a
        # cookie-reusing fetch needs a session to reuse cookies from. (A --no-cookies
        # call with no session proceeds to the anonymous sessionless lane below.)
        if s is None and args.get("cookies", True):
            from .handlers import SessionNotStarted
            raise SessionNotStarted(
                "fetch with cookies needs a session to reuse — run `vb start` "
                "first, or pass --no-cookies for an anonymous fetch (no session, "
                "no browser). To read a public page as text: `vb read URL`."
            )

        _cc = _f.load_curl_cffi("fetch")
        from .browser import coherent_headless_ua

        ua_override = args.get("user_agent")
        hint_headers: dict = {}
        hint_source = "preset"
        if s is None:
            # SESSIONLESS LANE (0.12.0): no live session to reuse identity from
            # (the cookie-wanting case already raised above). An anonymous,
            # stateless GET — curl_cffi's impersonate target supplies a coherent
            # Chrome UA + JA3/HTTP2 fingerprint, so this needs NO browser and NO
            # `vb start`. Reuses the exact same TLS-impersonation lane, just with
            # no cookies/proxy.
            ck: list = []
            # None → curl_cffi's `impersonate` sets a coherent Chrome UA itself;
            # an explicit --user-agent still wins.
            ua = ua_override
            # 0.19.0: an explicit --proxy is the ONLY way to give this lane an
            # egress other than the host's. There is no session to inherit one
            # from, and curl_cffi is called with an explicit `proxies` kwarg, so
            # HTTP(S)_PROXY in the environment is NOT consulted — verified: the
            # same request with and without HTTPS_PROXY set egressed from the
            # host IP both times. Callers that need a specific exit address for
            # one request (a given country, say) must pass it here.
            proxies = await _proxy_arg(args)
        else:
            # Identity reads happen here, under the per-session lock, so cookies/UA
            # are coherent with the live context.
            ck = await s.context.cookies()
            if ua_override:
                ua = ua_override
            else:
                try:
                    ident = await bounded(s.page.evaluate(_FETCH_IDENTITY_JS),
                                          "browser identity", 30)
                    ua = ident.get("ua") if isinstance(ident, dict) else None
                    if not ua:
                        raise ValueError("no navigator.userAgent")
                    # Only paired with the page's own UA: an explicit
                    # --user-agent describes some other browser, and the live
                    # page's hints would contradict it just as the preset's do.
                    # userAgentData is secure-context only, so a fresh session
                    # (about:blank) or an http:// page has none. Fall back to
                    # the last secure read for this UA, then to the values
                    # Chrome derives from its own major + platform — never to
                    # the preset's, which name another major and macOS.
                    uad = ident.get("uad")
                    if uad:
                        s._fetch_uad = (ua, uad)
                        hint_source = "session"
                    else:
                        cached = getattr(s, "_fetch_uad", None)
                        if cached and cached[0] == ua:
                            uad, hint_source = cached[1], "cached"
                        else:
                            uad = _f.derive_uad(ua)
                            hint_source = "derived" if uad else "preset"
                    hint_headers = _f.client_hint_headers(uad)
                    if not hint_headers:
                        hint_source = "preset"
                except TimeoutError:
                    raise       # the preset's hints would contradict this browser
                except Exception:  # noqa: BLE001
                    _bin = getattr(s, "browser_binary", None)
                    ua = (await coherent_headless_ua(s.pw, _bin) if _bin
                          else await coherent_headless_ua(s.pw))
            # An explicit --proxy overrides the session's own, so a caller can
            # route one request differently without touching the session config.
            proxies = await _proxy_arg(args)
            if proxies is None and saved_proxy:
                proxies = _f.proxy_cfg_to_curl(_proxy_parse(saved_proxy))

        impersonate = _f.pick_impersonate(ua, args.get("impersonate"))
        headers = {}
        if ua:
            headers["User-Agent"] = ua
        # The live page's Sec-CH-UA values replace the preset's (which name the
        # preset's own Chrome major and macOS); caller headers still win.
        # Chrome hints only ride a Chrome/Edge ClientHello: Safari and Firefox
        # never send Sec-CH-UA, so stamping them onto a `--impersonate safari…`
        # request would be its own tell.
        if not str(impersonate or "").startswith(("chrome", "edge")):
            hint_headers, hint_source = {}, "preset"
        caller_headers = args.get("headers") if isinstance(args.get("headers"), dict) else {}
        # Header names are case-insensitive; a caller's `Sec-CH-UA-Platform`
        # must replace ours, not ride alongside it as a second header.
        caller_keys = {str(k).lower() for k in caller_headers}
        headers.update({k: v for k, v in hint_headers.items()
                        if k.lower() not in caller_keys})
        headers.update(caller_headers)
        method = str(args.get("method", "GET")).upper()
        _f.refuse_line_breaks("fetch", method, headers)
        timeout_ms = int(args.get("timeout_ms", 30_000))
        max_body = int(args.get("max_body", 5_000_000))

        kw: dict = {
            "impersonate": impersonate,
            "timeout": timeout_ms / 1000.0,
            "allow_redirects": bool(args.get("allow_redirects", True)),
        }
        if headers:
            kw["headers"] = headers
        if args.get("cookies", True):
            cookies = _f.cookies_for_url(ck, url)
            if cookies:
                kw["cookies"] = cookies
        # ALWAYS pass an explicit mapping. Omitting it (or passing None/{}) lets
        # libcurl consult HTTP(S)_PROXY/ALL_PROXY from the DAEMON's environment,
        # which it inherits from whatever shell first spawned it — so a user with
        # HTTPS_PROXY exported would silently egress through it while every
        # help string here promised direct. `_DIRECT_PROXIES` is the only value
        # that actually suppresses that lookup.
        kw["proxies"] = proxies or _DIRECT_PROXIES
        if isinstance(args.get("params"), dict):
            kw["params"] = args["params"]
        if args.get("json") is not None:
            kw["json"] = args["json"]
        if args.get("data") is not None:
            kw["data"] = args["data"]

        t0 = time.monotonic()
        async with _cc.AsyncSession(trust_env=False) as sess:
            try:
                resp = await sess.request(method, url, **kw)
            except Exception as e:  # noqa: BLE001
                # If the AUTO-picked impersonate token isn't supported by this
                # curl_cffi build, degrade once to the latest-alias rather than
                # failing — the token list can drift from the floating dep.
                if (not args.get("impersonate")
                        and impersonate != _f._LATEST_ALIAS
                        and "impersonate" in str(e).lower()):
                    impersonate = _f._LATEST_ALIAS
                    kw["impersonate"] = impersonate
                    resp = await sess.request(method, url, **kw)
                else:
                    raise
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        body, truncated, is_text = _f.truncate_body(resp.content, max_body)
        out = {
            "url": str(resp.url),
            "status": resp.status_code,
            "ok": 200 <= resp.status_code < 400,
            "headers": dict(resp.headers),
            "impersonate": impersonate,
            "elapsed_ms": elapsed_ms,
            "via": "curl_cffi",
            # browser→fetch is one-way: Set-Cookie on THIS response is NOT
            # written back into the session. Re-navigate in the browser to persist.
            "cookie_sync": "one-way (browser→fetch); response Set-Cookie not written back",
        }
        out["body" if is_text else "body_b64"] = body
        if truncated:
            out["truncated"] = True
        # Non-breaking addition: present only when the ClientHello we can forge
        # is meaningfully older than the browser the session claims to be.
        try:
            from curl_cffi.requests.impersonate import DEFAULT_CHROME as _latest
        except Exception:  # noqa: BLE001 — older/newer layout → table default
            _latest = None
        coherence = _f.tls_coherence(ua, impersonate, _latest)
        if coherence:
            coherence["client_hints"] = hint_source
            out["tls_coherence"] = coherence
        return out

    # ─── SERP discovery lane ─────────────────────────────────────────────
    #
    # 0.19.0: the other half of a research loop. `fetch`/`explore` read a URL
    # you already have; `search` is how you get URLs in the first place without
    # renting a hosted search API — which matters because those come with a call
    # budget, and when the budget runs out mid-run discovery stops dead.
    #
    # Search engines fingerprint-block plain HTTP clients, so a naive requests/
    # httpx scrape of an engine's HTML endpoint is precisely what gets walled.
    # Running discovery over the same curl_cffi impersonation lane as `fetch` is
    # therefore the same moat applied one step earlier, not a new capability.
    #
    # UNLOCKED + always sessionless: this reads no session state and holds no
    # session lock, so parallel research fan-out doesn't serialise behind
    # browser work. Never reusing session cookies is a deliberate property —
    # attaching a logged-in identity to search traffic is a deanonymisation
    # vector, and a SERP needs no authentication to begin with.
    async def _in_a_browser(d, url, timeout_ms):
        """The last step of `search`: the page in a throwaway browser. (status, body, error)"""
        from . import caller
        from .browser import GO_DIRECT
        from .registry import current_session_ctx
        direct = GO_DIRECT.set(True)        # the answer says `proxied: false`
        try:
            caller.stop_if_gone("search")
            async with d.one_shot(SEARCH_QUEUE_S):
                caller.stop_if_gone("search")
                entry = d.registry.peek(current_session_ctx.get())
                entry.inflight += 1         # keeps the idle-freezer off
                try:
                    async with asyncio.timeout(timeout_ms / 1000):
                        page = await d._handlers["go"](d, {"url": url, "timeout_ms": timeout_ms,
                                                           "wait_for_render": False})
                        body = (await d._handlers["html"](d, {"timeout_ms": timeout_ms}))["html"]
                finally:
                    entry.inflight -= 1
                return page["status"], body[:5_000_000], None
        except TimeoutError:
            return None, "", f"browser: no page within {timeout_ms / 1000:g} s"
        except Exception as exc:  # noqa: BLE001 — no browser is an answer too, not a crash
            log.info("search: the browser step failed: %s", exc)
            return None, "", f"browser: {str(exc).partition(chr(10))[0][:300]}"
        finally:
            GO_DIRECT.reset(direct)

    @daemon.handler("search")
    async def _search(d, args):
        from .. import fetch as _f, search as _s

        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("search requires `query` (str)")

        engine_arg = args.get("engine") or "auto"
        _s.resolve_ladder(engine_arg)          # validate before paying for a request
        max_results = max(1, int(args.get("max_results", 10)))
        site = args.get("site")
        timeout_ms = int(args.get("timeout_ms", 20_000))

        _cc = _f.load_curl_cffi("search")

        ua = args.get("user_agent")
        impersonate = _f.pick_impersonate(ua, args.get("impersonate"))
        headers = {"User-Agent": ua} if ua else {}
        _f.refuse_line_breaks("search", "GET", headers)

        # Egress control matters more here than on any other lane: search
        # engines rate-limit PER IP, so a wide fan-out from one address is the
        # thing most likely to push the ladder onto its last rung or off the end
        # entirely. Routing queries through a proxy is the direct remedy — and
        # since this lane never carries session cookies, changing egress changes
        # nothing else about the request's identity.
        proxies = await _proxy_arg(args, "search")

        # Transport only — the ladder policy (order, what counts as an answer,
        # what gets recorded) lives in vibatchium/search.py so it is testable
        # without a network. A per-engine failure is data, not an exception:
        # returning it lets the ladder advance instead of aborting the request.
        t0 = time.monotonic()
        async with _cc.AsyncSession(trust_env=False) as sess:
            async def _get(url):
                try:
                    resp = await sess.get(
                        url, impersonate=impersonate, headers=headers or None,
                        proxies=proxies or _DIRECT_PROXIES,
                        timeout=timeout_ms / 1000.0, allow_redirects=True)
                except Exception as e:  # noqa: BLE001 — one engine failing is not the request failing
                    return None, "", f"transport: {e}"
                body, _truncated, is_text = _f.truncate_body(resp.content, 5_000_000)
                if not is_text:
                    return resp.status_code, "", "non-text response"
                return resp.status_code, body, None

            async def _browse(url):
                if proxies is not None:
                    return None, "", "not asked: the browser step can't use --proxy, it would go out directly"
                return await _in_a_browser(d, url, timeout_ms)

            out = await _s.run_ladder(_get, query, engine=engine_arg,
                                      max_results=max_results, site=site, browse=_browse)

        out["impersonate"] = impersonate
        out["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        out["via"] = "browser" if out["engine"] == "browser" else "curl_cffi"
        # Report THAT egress was proxied, never the proxy URL — it can carry
        # user:pass. A caller debugging a walled ladder needs to know which IP
        # the queries left from; it does not need the credentials back.
        out["proxied"] = proxies is not None
        return out

    from . import read_page
    read_page.register(daemon, _proxy_arg)

    # ─── console + browser-log capture ───────────────────────────────────
    #
    # 0.8.0 (Vibium lesson), with a STEALTH CAVEAT the static design missed:
    # Patchright deliberately keeps the CDP Runtime/Log domains OFF (enabling
    # them is a bot-detection vector), so plain page.on('console')/('pageerror')
    # capture NOTHING. We capture via an explicit, opt-in CDP session that
    # console_stop detaches (reverting the change):
    #   • Log.entryAdded (ALWAYS) — browser-level warnings: CSP/network/security
    #     /deprecation. This is the low-detectability, stealth-RELEVANT signal —
    #     anti-bot walls surface their complaints here, so it answers "why did
    #     this wall start failing?". Bound to ONE page (the active one at start);
    #     re-run start after a tab swap to follow a new page.
    #   • Runtime.consoleAPICalled / exceptionThrown (OPT-IN via
    #     include_page_console=true) — page console.* + uncaught errors. This
    #     enables Runtime.enable, the KNOWN "Runtime leak" detection vector, so
    #     it raises the detection surface while active. Use for diagnostics, not
    #     during stealth-critical scraping.

    _CONSOLE_LEVELS = {
        "all": None,                              # capture every level
        "warn": {"warning", "error"},             # _norm folds warn->warning
        "error": {"error"},
    }

    @daemon.handler("console_start")
    async def _console_start(d, args):
        """Capture browser log entries (+ optionally page console / errors).

        Args:
          max:    ring buffer size (default 500)
          levels: "all" (default) | "warn" (warning+error) | "error"
          include_page_console: also capture page console.* + uncaught errors
            (default False — enabling it turns on CDP Runtime, a detection
            vector; leave off for stealth-critical work).
        """
        s = _session(d)
        # Re-running while capturing RESTARTS on the CURRENT page — this is how
        # you re-bind after a tab swap / self-heal page change, or change args.
        # Detach the prior CDP session first so Log/Runtime domains don't stack.
        old = s.console.get("_cdp")
        if old is not None:
            try:
                await old.detach()
            except Exception:  # noqa: BLE001
                pass
            s.console["_cdp"] = None
        s.console["capturing"] = False
        s.console["events"] = []
        s.console["max"] = int(args.get("max", 500))
        levels = str(args.get("levels", "all")).strip().lower()
        if levels not in _CONSOLE_LEVELS:
            levels = "all"
        s.console["levels"] = levels
        include_page = bool(args.get("include_page_console", False))
        allow = _CONSOLE_LEVELS[levels]            # None = no level filter

        def _push(ev):
            if allow is not None and ev.get("level") not in allow:
                return
            evs = s.console["events"]
            if len(evs) >= s.console["max"]:
                evs.pop(0)
            evs.append(ev)

        def _norm(level):
            lv = (level or "").lower()
            return "warning" if lv in ("warn", "warning") else lv

        def on_log(params):
            e = params.get("entry", {}) or {}
            _push({"kind": "log", "level": _norm(e.get("level")),
                   "source": e.get("source"), "text": e.get("text", ""),
                   "url": e.get("url"), "line": e.get("lineNumber"),
                   "ts": time.time()})

        def on_console_api(params):
            args_ = params.get("args", []) or []
            parts = [str(a.get("value", a.get("description", "")))
                     for a in args_]
            _push({"kind": "console", "level": _norm(params.get("type")),
                   "text": " ".join(p for p in parts if p),
                   "ts": time.time()})

        def on_exception(params):
            det = params.get("exceptionDetails", {}) or {}
            exc = det.get("exception", {}) or {}
            text = exc.get("description") or det.get("text") or "uncaught error"
            _push({"kind": "pageerror", "level": "error",
                   "text": text, "ts": time.time()})

        cdp = await s.context.new_cdp_session(s.page)
        cdp.on("Log.entryAdded", on_log)
        await cdp.send("Log.enable")
        if include_page:
            cdp.on("Runtime.consoleAPICalled", on_console_api)
            cdp.on("Runtime.exceptionThrown", on_exception)
            await cdp.send("Runtime.enable")
        s.console["_cdp"] = cdp
        s.console["include_page_console"] = include_page
        s.console["capturing"] = True
        return {"capturing": True, "max": s.console["max"], "levels": levels,
                "include_page_console": include_page}

    @daemon.handler("console_stop")
    async def _console_stop(d, args):
        s = _session(d)
        if not s.console.get("capturing"):
            return {"capturing": False}
        cdp = s.console.get("_cdp")
        if cdp is not None:
            # detach() disables the Log/Runtime domains too — reverting the
            # stealth cost, not just unsubscribing our handlers.
            try:
                await cdp.detach()
            except Exception:  # noqa: BLE001
                pass
        s.console["_cdp"] = None
        s.console["capturing"] = False
        return {"capturing": False, "events": len(s.console.get("events", []))}

    @daemon.handler("console_dump")
    async def _console_dump(d, args):
        """Return captured console/pageerror events (newest-last), or write them
        0600 to `path`. `errors_only` narrows to error-severity entries."""
        s = _session(d)
        events = list(s.console.get("events", []))
        if args.get("errors_only"):
            events = [e for e in events if e.get("level") == "error"]
        path = args.get("path")
        if path:
            # Console text can echo URLs/tokens printed by the page — 0600 like
            # the network/HAR dumps, never inherit umask.
            from .paths import secure_write as _sw
            real = fspolicy.check_write(path, verb="console_dump")
            _sw(Path(real), _json.dumps(events, indent=2))
            return {"path": path, "events": len(events)}
        return {"events": events}

    # ─── HAR export (full network capture format) ────────────────────────

    @daemon.handler("har_start")
    async def _har_start(d, args):
        """Start recording a full HAR (HTTP Archive 1.2) to disk.

        Playwright's HAR mode captures request + response (with bodies),
        timings, redirects, content types — everything dev tools shows under
        the Network tab. Compatible with Wireshark, Chrome DevTools import,
        and HAR analysis tools (har-validator, har-tools-cli).

        Unlike `network_start` (in-memory ring buffer of summaries), HAR
        capture writes to disk and includes response bodies by default.

        Caveats: HAR recording is per-context — calling har_start re-creates
        the BrowserContext if one is already attached without HAR, which loses
        in-page state. We refuse to do that destructive thing automatically;
        require explicit har_start *before* any go/navigation if you want a
        full capture from session start.
        """
        s = _session(d)
        path = args["path"]
        # Fail at start, not after a whole capture; har_stop re-checks because
        # the target can change (a symlink planted) while recording.
        real_path = fspolicy.check_write(path, verb="har_start")
        content = args.get("content", "embed")  # embed | attach | omit
        url_filter = args.get("url_filter")     # glob

        # Tracing is the modern PW way; for true HAR we use context tracing's
        # HAR recording, but the simpler API is BrowserContext.set_har... oh wait
        # that doesn't exist. Use context.tracing or, more reliably,
        # the launch_persistent_context(record_har_path=...) at start time.
        # Since we're already started, the workable path is page-level via
        # `page.route` to log each event into a HAR-shaped JSON. Playwright
        # actually exposes context.record_har_path only at context-creation;
        # for in-session HAR capture, the simplest fallback is to do it
        # ourselves: subscribe to request/response and write a HAR-shaped
        # JSON manually on stop.

        if hasattr(s, "_har_state") and s._har_state.get("recording"):
            return {"recording": True, "already_on": True, "path": s._har_state["path"]}

        har_state = {
            "recording": True,
            "path": path,
            # resolved now (against this call's cwd); har_stop re-checks and
            # writes THIS, so a relative path can't land somewhere else later.
            "real_path": real_path,
            "url_filter": url_filter,
            "entries": [],
            "started_at": time.time(),
            "_handlers": [],
            "_pending": {},  # request -> partial entry
        }

        def on_request(req):
            if url_filter and url_filter not in req.url:
                return
            har_state["_pending"][req] = {
                "startedDateTime": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                "time": 0,
                "request": {
                    "method": req.method,
                    "url": req.url,
                    "httpVersion": "HTTP/2",  # best-effort; PW doesn't expose
                    "headers": [{"name": k, "value": v} for k, v in req.headers.items()],
                    "queryString": [],
                    "headersSize": -1,
                    "bodySize": -1,
                },
                "_t0": time.time(),
            }

        async def on_response(resp):
            req = resp.request
            entry = har_state["_pending"].pop(req, None)
            if entry is None:
                return
            elapsed_ms = int((time.time() - entry.pop("_t0")) * 1000)
            try:
                body_bytes = await resp.body()
            except Exception:  # noqa: BLE001
                body_bytes = b""
            body_text = None
            body_b64 = None
            if content == "embed":
                try:
                    body_text = body_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    body_b64 = base64.b64encode(body_bytes).decode()
            entry["time"] = elapsed_ms
            entry["response"] = {
                "status": resp.status,
                "statusText": resp.status_text or "",
                "httpVersion": "HTTP/2",
                "headers": [{"name": k, "value": v} for k, v in resp.headers.items()],
                "cookies": [],
                "content": {
                    "size": len(body_bytes),
                    "mimeType": resp.headers.get("content-type", "application/octet-stream"),
                    **({"text": body_text} if body_text is not None else {}),
                    **({"encoding": "base64", "text": body_b64} if body_b64 is not None else {}),
                },
                "redirectURL": "",
                "headersSize": -1,
                "bodySize": len(body_bytes),
            }
            entry["cache"] = {}
            entry["timings"] = {"send": 0, "wait": elapsed_ms, "receive": 0}
            har_state["entries"].append(entry)

        # Wire on the active page + future pages
        page = s.page
        page.on("request", on_request)
        page.on("response", on_response)
        har_state["_handlers"].append((page, on_request, on_response))

        # Also re-wire on context for new pages
        def on_new_page(new_page):
            new_page.on("request", on_request)
            new_page.on("response", on_response)
            har_state["_handlers"].append((new_page, on_request, on_response))
        s.context.on("page", on_new_page)
        har_state["_context_hook"] = on_new_page

        s._har_state = har_state
        return {"recording": True, "path": path, "url_filter": url_filter}

    @daemon.handler("har_stop")
    async def _har_stop(d, args):
        """Stop HAR recording and flush entries to disk."""
        s = _session(d)
        har_state = getattr(s, "_har_state", None)
        if not har_state or not har_state.get("recording"):
            return {"recording": False, "note": "not recording"}

        # Detach handlers
        for page, on_req, on_resp in har_state["_handlers"]:
            try:
                page.remove_listener("request", on_req)
                page.remove_listener("response", on_resp)
            except Exception:  # noqa: BLE001
                pass
        try:
            s.context.remove_listener("page", har_state["_context_hook"])
        except Exception:  # noqa: BLE001
            pass

        # Write HAR file
        from .. import __version__ as _pv
        har_doc = {
            "log": {
                "version": "1.2",
                "creator": {"name": "vibatchium", "version": _pv},
                "browser": {"name": "Chrome", "version": ""},
                "pages": [],  # we don't track page boundaries here — could add
                "entries": [{k: v for k, v in e.items() if not k.startswith("_")}
                            for e in har_state["entries"]],
            }
        }
        # Wave 7.5d: HAR contains every request body + Authorization header
        # + cookie. Same threat as a session cookie jar — 0600 always.
        from .paths import secure_write as _sw
        try:
            real = fspolicy.check_write(
                har_state.get("real_path") or har_state["path"], verb="har_stop")
        except fspolicy.FileAccessDenied:
            # listeners are already detached — don't leave a zombie "recording"
            s._har_state = {"recording": False, "path": har_state["path"]}
            raise
        _sw(Path(real), _json.dumps(har_doc, indent=2))
        s._har_state = {"recording": False, "path": har_state["path"]}
        return {
            "recording": False,
            "path": har_state["path"],
            "entries": len(har_state["entries"]),
            "elapsed_s": round(time.time() - har_state["started_at"], 2),
        }

    # ─── annotated screenshot ─────────────────────────────────────────────

    @daemon.handler("screenshot_annotate")
    async def _screenshot_annotate(d, args):
        """Take a screenshot and overlay @eN bounding boxes + ref labels.

        Uses `aria_snapshot(boxes=True)` to get bounding rects, parses them,
        renders via Pillow. Falls back to a plain screenshot if Pillow is missing.
        """
        s = _session(d)
        full_page = bool(args.get("full_page", False))
        path = args.get("path") or "screenshot.png"
        real = fspolicy.check_write(path, verb="screenshot_annotate")

        if not _HAS_PILLOW:
            # Fail loudly rather than silently fall back — caller asked for
            # annotation, doesn't get it without Pillow.
            raise RuntimeError(
                "screenshot --annotate requires Pillow. Install with "
                "`pip install pillow` (or omit --annotate)."
            )

        # boxes=True yields lines like:  [ref=e3] [box=L,T,W,H]
        snap_text = (await elements.take_snapshot(s.page, boxes=True)).raw_yaml
        box_re = re.compile(r"\[ref=((?:f\d+)?e\d+)\][^\n]*\[box=([\d.]+),([\d.]+),([\d.]+),([\d.]+)\]")
        boxes = []
        for m in box_re.finditer(snap_text):
            ref, L, T, W, H = m.group(1), *(float(v) for v in m.groups()[1:])
            boxes.append((ref, L, T, W, H))

        png_bytes = await picture(s.page, full_page=full_page)
        img = Image.open(BytesIO(png_bytes)).convert("RGBA")
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 12)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        for ref, x, y, w, h in boxes:
            x, y, w, h = int(x), int(y), int(w), int(h)
            draw.rectangle([x, y, x + w, y + h], outline=(255, 32, 32, 220), width=2)
            label = f"@{ref}"
            tw = max(20, len(label) * 7)
            draw.rectangle([x, max(0, y - 14), x + tw, y], fill=(255, 32, 32, 220))
            draw.text((x + 2, max(0, y - 14)), label, fill=(255, 255, 255, 255), font=font)
        out = Image.alpha_composite(img, overlay).convert("RGB")
        out.save(real)
        return {"path": path, "annotated": True, "boxes": len(boxes)}

    # ─── cookie banner / consent dismissal ────────────────────────────────

    @daemon.handler("dismiss_banners")
    async def _dismiss_banners(d, args):
        """Heuristic: scan the current snapshot for common consent / cookie /
        newsletter dismiss buttons and click the most likely one.

        Args:
          dry_run: bool — return the candidate without clicking
          max_clicks: int (default 1) — how many banners to dismiss in one call

        Looks for buttons/links whose accessible name matches well-known consent
        verbs (Accept / Allow / Agree / Got it / Continue / Reject all / OK). Pages use
        most of these for their own buttons, so those count only inside a banner: a
        dialog, something fixed or sticky, or with cookie, consent or newsletter words
        next to them.
        Prefers shorter, more direct labels (single-button banners) over long
        verbose ones. Returns the ones it clicked (or would have) for transparency.
        """
        s = _session(d)
        # Common consent / dismissal labels, ordered by directness (most-direct first)
        ACCEPT_LABELS = [
            r"\baccept all\b", r"\baccept\b", r"\bagree to all\b", r"\bi agree\b",
            r"\bagree\b", r"\ballow all\b", r"\ballow\b", r"\baccept cookies\b",
            r"\bgot it\b", r"\bok\b", r"\bcontinue\b", r"\bunderstood\b",
            r"\bdismiss\b", r"\bclose\b",
        ]
        # Buttons-without-accept (last resort, reject preserves privacy more)
        REJECT_LABELS = [
            r"\breject all\b", r"\breject\b", r"\bdecline\b", r"\bno thanks\b",
            r"\bno, thanks\b",
        ]

        prefer = (args.get("prefer") or "reject").lower()  # accept | reject
        dry_run = bool(args.get("dry_run", False))
        max_clicks = int(args.get("max_clicks", 1))

        labels = REJECT_LABELS + ACCEPT_LABELS if prefer == "reject" else ACCEPT_LABELS + REJECT_LABELS

        # Snapshot the current page, parse for buttons/links matching the labels
        snap = await elements.take_snapshot(s.page)
        d._prev_snapshot = d._snapshot
        d._snapshot = snap
        yaml_text = snap.text(indent=True)

        # extract (role, name, ref) tuples from the snapshot
        # pattern: `- {role} "{name}" ... @eN`
        entry_re = _re_local.compile(
            r'^\s*-\s+(?P<role>button|link)\s+"(?P<name>[^"]+)"[^\n@]*@(?P<ref>(?:f\d+)?e\d+)',
            _re_local.MULTILINE,
        )
        found = []
        for m in entry_re.finditer(yaml_text):
            name = m["name"].strip()
            for prio, pattern in enumerate(labels):
                if _re_local.search(pattern, name, _re_local.IGNORECASE):
                    found.append({
                        "ref": "@" + m["ref"],
                        "role": m["role"],
                        "name": name,
                        "priority": prio,
                    })
                    break

        candidates = []
        until = time.monotonic() + BANNER_CHECK_S
        for c in found:
            if time.monotonic() > until:
                break       # buttons that come and go, or a stuck page: the session waits for us
            own_words = _re_local.search(r"\b(accept|allow|reject|agree to) (all|cookies)\b",
                                         c["name"], _re_local.IGNORECASE)
            try:
                if own_words or await bounded(elements.resolve(s.page, snap, c["ref"]).evaluate(
                        _IN_BANNER_JS, timeout=3000), "banner check", 4):
                    candidates.append(c)
            except Exception as exc:  # noqa: BLE001 — gone or busy: not a banner
                if is_crash_error(exc):
                    raise

        # Sort: lowest priority number = highest preference
        candidates.sort(key=lambda c: c["priority"])

        if dry_run or not candidates:
            return {"dry_run": dry_run, "found": len(candidates),
                    "candidates": candidates[:5], "clicked": []}

        clicked = []
        for cand in candidates[:max_clicks]:
            try:
                loc = elements.resolve(s.page, snap, cand["ref"])
                await reach(s.page, loc, "click", 5_000)
                await loc.click(timeout=5_000)
                clicked.append(cand)
            except Exception as exc:  # noqa: BLE001
                cand["error"] = f"{type(exc).__name__}: {exc}"
                clicked.append(cand)

        # post-click snapshot probably changed; invalidate
        d._prev_snapshot = d._snapshot
        d._snapshot = None
        return {"found": len(candidates), "clicked": clicked,
                "preference": prefer}

    # ─── eval_handle / handle table (DOM handle API) ──────────────────────

    @daemon.handler("eval_handle")
    async def _eval_handle(d, args):
        """Evaluate JS in the page and store the result as a JSHandle.

        Returns {"handle": "h_N", "preview": "<short JSON if serializable>"}.
        Use the handle with `handle_eval` to chain operations, or
        `handle_dispose` to release.

        Use cases: traverse shadow DOM (closed-only paths excluded), inspect
        a NodeList, hold a reference to an element across mutations, pass DOM
        objects between calls without re-querying.
        """
        s = _session(d)
        expr = args["expr"]
        # Bounded for the same reason as `eval` — a wedged main thread would
        # otherwise hold entry.lock for the daemon's life.
        timeout_ms = int(args.get("timeout_ms") or 30_000)
        handle = await asyncio.wait_for(s.page.evaluate_handle(expr),
                                        timeout_ms / 1000)
        d._handle_counter += 1
        hid = f"h_{d._handle_counter}"
        d._handles[hid] = handle
        # Best-effort preview — JSON.stringify of the value when it's serializable
        try:
            preview = await asyncio.wait_for(
                handle.evaluate("(v) => { try { return JSON.stringify(v).slice(0, 500); } catch(e) { return String(v).slice(0, 500); } }"),
                timeout_ms / 1000)
        except Exception:  # noqa: BLE001 — incl. TimeoutError; preview is optional
            preview = None
        return {"handle": hid, "preview": preview}

    @daemon.handler("handle_eval")
    async def _handle_eval(d, args):
        """Run a JS expression with a stored handle as `arg`.

        Example: handle = eval_handle("document.querySelectorAll('button')")
                 handle_eval(handle, "(buttons) => Array.from(buttons).map(b => b.textContent)")
        """
        hid = args["handle"]
        if hid not in d._handles:
            raise KeyError(f"unknown handle: {hid} (use eval_handle first)")
        expr = args["expr"]
        timeout_ms = int(args.get("timeout_ms") or 30_000)
        return {"value": await asyncio.wait_for(d._handles[hid].evaluate(expr),
                                                timeout_ms / 1000)}

    @daemon.handler("handle_list")
    async def _handle_list(d, args):
        return {"handles": list(d._handles.keys()), "count": len(d._handles)}

    @daemon.handler("handle_dispose")
    async def _handle_dispose(d, args):
        hid = args["handle"]
        h = d._handles.pop(hid, None)
        if h is None:
            return {"disposed": False, "reason": "unknown handle"}
        try:
            await h.dispose()
        except Exception as exc:  # noqa: BLE001
            return {"disposed": True, "warning": f"{type(exc).__name__}: {exc}"}
        return {"disposed": True}

    @daemon.handler("handle_dispose_all")
    async def _handle_dispose_all(d, args):
        n = len(d._handles)
        for h in list(d._handles.values()):
            try:
                await h.dispose()
            except Exception:  # noqa: BLE001
                pass
        d._handles.clear()
        return {"disposed": n}

    # ─── observe → act ────────────────────────────────────────────────────

    @daemon.handler("observe")
    async def _observe(d, args):
        s = _session(d)
        intent = args["intent"]
        use_llm = bool(args.get("llm", False))
        force = bool(args.get("force", False))
        return await _observe_mod.observe(s.page, intent, use_llm=use_llm,
                                          force_refresh=force, daemon=d)

    @daemon.handler("act")
    async def _act(d, args):
        """Execute a previously-observed (or freshly-computed) plan.

        Wave 5.3 self-heal: on cache hit, prefer the step's `_durable` selector
        (role+name) over the snapshot-specific @eN. If the durable selector
        fails (page changed), invalidate the cache, re-observe, retry once
        with the fresh plan. Reduces LLM calls for repeated intents on stable
        pages; gracefully recovers when pages drift.

        Returns include `via: durable|ref|self_healed` per step so callers
        can see how each action resolved.
        """
        s = _session(d)
        intent = args["intent"]
        use_llm = bool(args.get("llm", False))

        result = await _observe_mod.observe(s.page, intent, use_llm=use_llm,
                                            force_refresh=False, daemon=d)
        plan = result.get("plan") or []
        if not plan:
            return {"executed": 0, "intent": intent, "reason": "empty plan"}

        async def _do_step(step: dict, prefer_durable: bool) -> tuple:
            """Run one step. Return (inner_result, via_label).

            On cache hit (`prefer_durable=True`):
              - Try the durable role+name selector with a TIGHT 3s timeout
                (cache is supposed to "just work"; slow = page changed).
              - On failure, raise — caller triggers self-heal (re-observe)
                rather than falling back to the snapshot-specific @eN, which
                is stale after navigation/mutation.

            On cache miss (`prefer_durable=False`):
              - Use the @eN ref directly with the verb's default timeout.
                The snapshot was just taken in observe(), so @eN is fresh.
            """
            verb = step["verb"]
            base_args = {"target": step["target"]}
            if verb == "fill":
                if "text" not in step:
                    raise ValueError("the intent names a field but no value: "
                                     "say `fill <field> with <value>`")
                base_args["text"] = step["text"]
            elif verb == "select":
                if "text" not in step:
                    raise ValueError("the intent names no option to select")
                base_args["label"] = step["text"]
            if prefer_durable:
                durable = step.get("_durable")
                if not durable:
                    # Cache hit but no durable info — happens for plans saved
                    # before Wave 5.3. Force self-heal.
                    raise RuntimeError("cached plan lacks durable selector")
                return (
                    await d._handlers[verb](d, {**base_args, "target": durable,
                                               "timeout_ms": 3_000}),
                    "durable",
                )
            return (await d._handlers[verb](d, base_args), "ref")

        executed = []
        self_healed = False
        cached = bool(result.get("cached"))
        i = 0
        while i < len(plan):
            step = plan[i]
            try:
                inner, via = await _do_step(step, prefer_durable=cached)
                executed.append({"step": step, "result": inner, "via": via})
                i += 1
            except MayHaveActed as exc:
                # A second try could be a second click, and nothing says that the plan is wrong.
                executed.append({"step": step, "error": str(exc)})
                break
            except Exception as exc:  # noqa: BLE001
                # First failure on a cached plan → invalidate + re-observe + retry once.
                if cached and not self_healed:
                    self_healed = True
                    _observe_mod.cache_invalidate(s.page.url, intent)
                    fresh = await _observe_mod.observe(
                        s.page, intent, use_llm=use_llm,
                        force_refresh=True, daemon=d,
                    )
                    fresh_plan = fresh.get("plan") or []
                    if not fresh_plan:
                        executed.append({"step": step, "error": str(exc),
                                         "self_heal": "no_fresh_plan"})
                        break
                    # Swap to fresh plan, retry from index i (re-aligning if length differs).
                    plan = fresh_plan
                    result = fresh
                    cached = False
                    if i >= len(plan):
                        i = 0  # short fresh plan — start over
                    continue
                # Already self-healed or never cached → terminal failure.
                executed.append({"step": step, "error": str(exc)})
                break

        # cache_status is a first-class field, not something to infer from
        # `source` or dig out of a step's `via`: it is the direct answer to
        # "why did that step cost an LLM call?", and a stale hit that we
        # self-healed is a materially different outcome from a clean hit.
        if not bool(result.get("cached")):
            cache_status = "miss"
        elif self_healed:
            cache_status = "stale"      # hit, but the plan no longer fit
        else:
            cache_status = "hit"
        failed = next((e["error"] for e in executed if "error" in e), None)
        out = {
            "executed": sum("error" not in e for e in executed),
            "intent": intent,
            "source": result.get("source"),
            "self_healed": self_healed,
            "cache_status": cache_status,
            "steps": executed,
        }
        if failed:
            out["error"] = failed
        # They are the page's words: the scan (safety.EVENT_FIELDS) looks for them at the top.
        if refused := [f for e in executed for f in (e.get("result") or {}).pop("refused_fields", ())]:
            out["refused_fields"] = refused
        return out

    # ─── Wave 6.1a: live-view server ─────────────────────────────────────

    @daemon.handler("liveview_start")
    async def _liveview_start(d, args):
        """Start the live-view HTTP+WS server. One server per daemon.

        Returns the viewer URL. Idempotent — calling twice returns the
        existing server's URL without restart.
        """
        if getattr(d, "_liveview_server", None) is not None:
            srv = d._liveview_server
            out = {"already_running": True,
                   "url": srv.url(),
                   "host": srv.host, "port": srv.port,
                   "takeover": srv.takeover, "fps": srv.fps}
            if srv.control_token:
                out["control_url"] = srv.url(control=True)
            return out
        from ..liveview import LiveViewServer
        host = args.get("host", "127.0.0.1")
        port = int(args.get("port", 9223))
        fps = int(args.get("fps", 5))
        jpeg_quality = int(args.get("jpeg_quality", 60))
        takeover = bool(args.get("takeover", False))
        # Security: refuse non-loopback bind unless explicitly opted in
        if host not in ("127.0.0.1", "::1", "localhost") and not args.get("insecure_public"):
            raise RuntimeError(
                f"refusing to bind live-view to {host!r} without insecure_public=true — "
                f"public bind exposes full browser control to anyone who connects"
            )
        srv = LiveViewServer(d.registry, host=host, port=port, fps=fps,
                             jpeg_quality=jpeg_quality, takeover=takeover)
        await srv.start()
        d._liveview_server = srv
        out = {"started": True, "url": srv.url(),
               "host": host, "port": port, "takeover": takeover, "fps": fps}
        if srv.control_token:
            # Two links: `url` streams frames read-only, `control_url` also
            # forwards input. Hand out the watch link unless input is wanted.
            out["control_url"] = srv.url(control=True)
        return out

    @daemon.handler("liveview_stop")
    async def _liveview_stop(d, args):
        srv = getattr(d, "_liveview_server", None)
        if srv is None:
            return {"already_stopped": True}
        await srv.stop()
        d._liveview_server = None
        return {"stopped": True}

    @daemon.handler("liveview_url")
    async def _liveview_url(d, args):
        """Return the viewer URL for the current (or named) session.
        If the server isn't running, return null in `url`."""
        srv = getattr(d, "_liveview_server", None)
        if srv is None:
            return {"running": False, "url": None}
        from .registry import current_session_ctx as _ctx
        name = args.get("session") or _ctx.get()
        if not d.registry.has(name):
            return {"running": True, "url": srv.url(), "session_url": None,
                    "note": f"no session {name!r} — pass a name or start one"}
        out = {"running": True, "url": srv.url(),
               "session_url": srv.url(name)}
        if srv.control_token:
            out["session_control_url"] = srv.url(name, control=True)
        return out

    # ─── Wave 6.3d: vision-first primitive ───────────────────────────────

    def _bump_vision_stats(entry, result):
        """Wave 7.2: shared per-session vision accounting. Called by every
        vision_* handler so `vision stats` reflects all vision usage, not
        only vision_click."""
        stats = entry.flags.setdefault("vision_stats", {
            "calls": 0, "cache_hits": 0, "input_tokens": 0,
            "output_tokens": 0, "cost_usd": 0.0,
        })
        stats["calls"] += 1
        if result.get("via") == "cache":
            stats["cache_hits"] += 1
        else:
            tok = result.get("tokens", {}) or {}
            stats["input_tokens"] += tok.get("input", 0)
            stats["output_tokens"] += tok.get("output", 0)
            stats["cost_usd"] += result.get("cost_usd", 0)

    async def _vision_locate(d, args):
        """Shared vision_find/_click/_type body — returns (entry, result)."""
        from .. import vision as _vision
        from collections import deque as _deque
        s = _session(d)
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        cache_log = entry.flags.setdefault("vision_rate", _deque())
        result = await _vision.find_element(
            s.page, args["intent"],
            min_confidence=float(args.get("min_confidence", 0.6)),
            cache_log=cache_log,
            max_per_minute=int(args.get("max_per_minute", 30)),
        )
        _bump_vision_stats(entry, result)
        return s, result

    @daemon.handler("vision_click")
    async def _vision_click(d, args):
        """Find a UI element matching the verbal description via Claude vision,
        then click it. Cache hit on identical (screenshot, intent) → no API call.
        """
        from .registry import current_session_ctx as _ctx
        s, result = await _vision_locate(d, args)
        # devicePixelRatio scaling: Claude sees screenshot at the device px;
        # our screenshots are NOT scaled (they're the raw device pixels), so
        # mouse coords need to be in CSS pixels = device_px / dpr.
        dpr = result.get("devicePixelRatio", 1) or 1
        cx = result["x"] / dpr
        cy = result["y"] / dpr
        button = args.get("button", "left")
        # Honour humanize like every other click path. A bare mouse.click() is
        # a teleport with zero dwell and no trajectory — the shape that
        # session-lifetime behavioural scoring is built to catch, and the most
        # likely tell on a hardened target. This used to be the one click verb
        # that bypassed the humanization layer entirely.
        entry = d.registry.get(_ctx.get())
        humanize = bool(entry.flags.get("humanize")) if entry else False
        from .ambient import get_cursor, set_cursor
        if humanize:
            from ..humanize import humanized_click
            set_cursor(entry, await humanized_click(
                s.page, cx, cy, button=button,
                cursor_pos=get_cursor(entry, s.page),
            ), s.page)
        else:
            await bounded(s.page.mouse.click(cx, cy, button=button), "click",
                          INPUT_TIMEOUT_S, acts=True)
            if d._ambient.is_on(_ctx.get()):
                set_cursor(entry, (cx, cy), s.page)
        return {
            "clicked": True, "x": cx, "y": cy, "humanized": humanize,
            "confidence": result["confidence"],
            "via": result["via"], "rationale": result.get("rationale", ""),
        }

    @daemon.handler("vision_find")
    async def _vision_find(d, args):
        """Like vision_click but just return coords without clicking — useful
        for inspecting what the vision model sees."""
        _s, result = await _vision_locate(d, args)
        return result

    @daemon.handler("vision_type")
    async def _vision_type(d, args):
        """vision_click + type the given text into whatever was clicked."""
        s, result = await _vision_locate(d, args)
        dpr = result.get("devicePixelRatio", 1) or 1
        cx = result["x"] / dpr
        cy = result["y"] / dpr
        await bounded(s.page.mouse.click(cx, cy), "click", INPUT_TIMEOUT_S, acts=True)
        await bounded(s.page.keyboard.type(args["text"]), "typing", 60, acts=True)
        return {"typed": True, "x": cx, "y": cy,
                "confidence": result["confidence"], "via": result["via"]}

    @daemon.handler("vision_stats")
    async def _vision_stats(d, args):
        """Return cumulative vision API usage stats for the current session."""
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            return {"calls": 0, "cache_hits": 0,
                    "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
        return entry.flags.get("vision_stats", {
            "calls": 0, "cache_hits": 0,
            "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
        })

    @daemon.handler("vision_clear_cache")
    async def _vision_clear_cache(d, args):
        from .. import vision as _vision
        cleared = _vision.cache_clear()
        return {"cleared": cleared}

    @daemon.handler("vision_budget")
    async def _vision_budget(d, args):
        """Report today's + lifetime vision spend, configured caps, remaining.
        Also supports `reset: 'today' | 'lifetime' | 'all'` for ops use."""
        from .. import vision as _vision
        if args.get("reset"):
            return _vision.reset_spend(scope=args["reset"])
        snapshot = _vision.check_budget(estimate_usd=0)  # query, no consumption
        out = {
            "today_usd": round(snapshot["today"], 6),
            "lifetime_usd": round(snapshot["lifetime"], 6),
            "daily_cap_usd": snapshot["daily_cap"],
            "lifetime_cap_usd": snapshot["lifetime_cap"],
        }
        if snapshot["daily_cap"] is not None:
            out["daily_remaining_usd"] = max(
                0.0, round(snapshot["daily_cap"] - snapshot["today"], 6)
            )
        if snapshot["lifetime_cap"] is not None:
            out["lifetime_remaining_usd"] = max(
                0.0, round(snapshot["lifetime_cap"] - snapshot["lifetime"], 6)
            )
        return out

    # ─── Wave 6.3c: prompt-injection safety ──────────────────────────────

    @daemon.handler("safety_set")
    async def _safety_set(d, args):
        """Set safety mode for the current session.

        mode: 'off' (default) | 'flag-only' | 'wrap' | 'redact'
          - flag-only: add prompt_injection_risk + signals to responses
          - wrap: wrap suspicious regions in <UNTRUSTED_CONTENT> tags
          - redact: replace suspicious regions with [REDACTED-PROMPT-INJECTION-N]
        """
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            raise RuntimeError("no running session")
        mode = args.get("mode", "off")
        if mode not in ("off", "flag-only", "wrap", "redact"):
            raise ValueError(
                f"unknown safety mode {mode!r}; "
                "valid: off | flag-only | wrap | redact"
            )
        entry.flags["safety_mode"] = mode
        return {"safety_mode": mode, "session": entry.name}

    @daemon.handler("safety_status")
    async def _safety_status(d, args):
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        if entry is None:
            from .. import safety as _safety_mod
            return {"safety_mode": _safety_mod.default_mode(),
                    "note": "no running session (reporting the default)"}
        from .. import safety as _safety_mod
        return {"safety_mode": entry.flags.get("safety_mode")
                or _safety_mod.default_mode(),
                "session": entry.name}

    @daemon.handler("safety_scan")
    async def _safety_scan(d, args):
        """Scan an arbitrary string and return the classifier result without
        mutating any content. Useful for testing patterns."""
        from .. import safety as _safety
        text = args.get("text", "")
        return await asyncio.get_running_loop().run_in_executor(d._scan_pool, _safety.classify, text)

    @daemon.handler("safety_scan_html")
    async def _safety_scan_html(d, args):
        """Wave 7.7: HTML-aware classifier. Catches §7 hidden-DOM smuggling
        (display:none / aria-hidden / alt-text / HTML comments / zero-width
        chars) that pure text classification misses.

        Two-pass: classifies visible text AND extracted hidden text
        separately, returns combined risk + per-vector hidden counts so
        the caller can see WHERE the smuggling came from.

        Args:
          html (str)  raw HTML to scan
          target (str) optional — if present, fetch the element's outerHTML
                      from the current session instead of using `html`.

        Returns:
          {risk, visible, hidden, vectors, any_hidden_payload}
        """
        from .. import safety as _safety
        html = args.get("html")
        if html is None and args.get("target"):
            # Fetch from current page so callers can do
            # `safety_scan_html target=@e3` without round-tripping html themselves
            _session(d)  # validate session exists (raises if not)
            target = args["target"]
            from .handlers import _resolve_target as _rt
            loc = _rt(d, target)
            html = await bounded(loc.evaluate("el => el.outerHTML"), "element HTML", 35)
        if not isinstance(html, str):
            raise ValueError("safety_scan_html requires `html` or `target`")
        return await asyncio.get_running_loop().run_in_executor(d._scan_pool, _safety.classify_html, html)

    # ─── Wave 5.4b: fingerprint scorer ───────────────────────────────────

    @daemon.handler("fingerprint")
    async def _fingerprint(d, args):
        """Open a bot-detection target and extract a numeric stealth score.

        Built-in targets:
          sannysoft  → bot.sannysoft.com (counts passed rows in the WebDriver table)
          creepjs    → abrahamjuliot.github.io/creepjs (trust score 0..100)
          brotector  → ttlns.github.io/brotector (0..100, HIGHER = better —
                       inverted from the page's own higher-is-worse average)

        Also accepts a raw URL via `--target https://...` plus an optional
        `--extract <js>` expression to override the score extraction.

        Returns:
          {target, url, backend, score, raw_signals}
        """
        s = _session(d)
        target = args.get("target", "sannysoft").lower()
        custom_url = args.get("url")
        custom_extract = args.get("extract")
        settle_ms = int(args.get("settle_ms", 5_000))

        BUILTINS = {
            "sannysoft": {
                "url": "https://bot.sannysoft.com/",
                "extract": """() => {
                    // Sannysoft has multiple test tables; count green vs red cells.
                    const cells = Array.from(document.querySelectorAll('td'));
                    const green = cells.filter(c => /rgb\\(0,\\s?255/.test(getComputedStyle(c).backgroundColor) || c.classList.contains('passed')).length;
                    const red = cells.filter(c => /rgb\\(255,\\s?0/.test(getComputedStyle(c).backgroundColor) || c.classList.contains('failed')).length;
                    const total = green + red;
                    return {
                        score: total ? Math.round(100 * green / total) : null,
                        passed: green, failed: red, total,
                    };
                }""",
            },
            "creepjs": {
                "url": "https://abrahamjuliot.github.io/creepjs/",
                "extract": """() => {
                    // CreepJS renders a trust score percent like "47.5%" near the top
                    const m = document.body.innerText.match(/(\\d{1,3}(?:\\.\\d+)?)\\s*%/);
                    const score = m ? parseFloat(m[1]) : null;
                    const lies_el = document.body.innerText.match(/(\\d+)\\s+lies/i);
                    return {score, lies: lies_el ? parseInt(lies_el[1]) : null};
                }""",
            },
            "brotector": {
                "url": "https://ttlns.github.io/brotector/",
                "extract": """() => {
                    // Brotector renders a PLAIN TABLE — no classes, no data-*
                    // attributes. An earlier version of this extractor queried
                    // `.detection-fired` / `[data-test]`, which match nothing on
                    // the real page, so every run silently returned score=null
                    // and the cell showed up as "?" rather than as a failure.
                    // Read the table.
                    //
                    // Columns: Detection | ms since load | Type | score | data
                    // Per-row `score` is 0..1 where HIGHER means MORE bot-like,
                    // and an "Average" row summarises them. We invert to this
                    // suite's convention (0..100, higher = better) so the cell
                    // is comparable with sannysoft/creepjs.
                    const rows = [...document.querySelectorAll('tr')];
                    const cells = r => [...r.querySelectorAll('td,th')]
                        .map(c => (c.innerText || '').trim());
                    const detections = [];
                    let average = null;
                    for (const r of rows) {
                        const c = cells(r);
                        if (c.length < 4) continue;
                        const name = c[0];
                        const val = parseFloat(c[3]);
                        if (!name || Number.isNaN(val)) continue;
                        if (/^average$/i.test(name)) { average = val; continue; }
                        detections.push({name, score: val, type: c[2] || null});
                    }
                    if (average === null && detections.length) {
                        average = detections.reduce((a, d) => a + d.score, 0)
                                  / detections.length;
                    }
                    const fired = detections.filter(d => d.score > 0);
                    return {
                        score: average === null
                            ? null : Math.round(100 * (1 - average)),
                        average_bot_score: average,
                        fired: fired.length,
                        total: detections.length,
                        // Name the signals — "which check fired" is the
                        // actionable half; a bare number isn't.
                        signals: fired.map(d => d.type ? d.name + ' (' + d.type + ')'
                                                      : d.name),
                    };
                }""",
            },
        }

        if custom_url:
            fspolicy.check_nav_url(custom_url, verb="fingerprint")
            url = custom_url
            extract_js = custom_extract or "() => ({raw: document.title})"
        else:
            spec = BUILTINS.get(target)
            if spec is None:
                raise ValueError(
                    f"unknown fingerprint target {target!r}; "
                    f"built-ins: {sorted(BUILTINS)}; or pass `url`"
                )
            url = spec["url"]
            extract_js = custom_extract or spec["extract"]

        await s.page.goto(url, wait_until="networkidle", timeout=60_000)
        # Let JS detection scripts settle
        await asyncio.sleep(settle_ms / 1000)
        signals = await bounded(s.page.evaluate(extract_js), "fingerprint", 60)

        # Backend tag from session entry (set by registry.create)
        from .registry import current_session_ctx as _ctx
        entry = d.registry.get(_ctx.get())
        backend = entry.flags.get("backend") if entry else None

        return {
            "target": target,
            "url": url,
            "backend": backend,
            "score": signals.get("score") if isinstance(signals, dict) else None,
            "signals": signals,
        }

    # ─── compact map render ──────────────────────────────────────────────

    @daemon.handler("map_compact")
    async def _map_compact(d, args):
        """Map rendered one-liner-per-element: ``@eN role "name" [state…]``.

        0.14.1: uses a structured renderer (elements.compact_lines) that PRESERVES
        the element state Playwright annotates — ``[checked]`` / ``[disabled]`` /
        ``[expanded]`` / ``[selected]`` / ``[level=N]`` — which the old regex-scrape
        silently dropped. `interactive`=only actionable roles; `bbox`=append real
        ``bounding_box()`` coords (``bbox=x,y,w,h``) — genuine layout an HTTP-only,
        layout-free scraper structurally cannot produce.

        Note: `interactive` is a deliberately narrow ARIA control/widget filter
        (button/link/textbox/checkbox/combobox/…). On tabular or calendar UIs
        where cells or sortable headers carry click semantics, omit `interactive`
        (or use plain `map`) — the role-only filter can't tell a clickable cell
        from a read-only one.
        """
        s = _session(d)
        snap = await elements.take_snapshot(s.page, depth=args.get("depth"))
        d._prev_snapshot = getattr(d, "_snapshot", None)
        d._snapshot = snap
        pairs = elements.compact_lines(snap, interactive_only=bool(args.get("interactive", False)))

        if bool(args.get("bbox", False)) and pairs:
            capped = pairs[:_MAP_BBOX_MAX]
            sem = asyncio.Semaphore(_MAP_BBOX_CONCURRENCY)

            async def _box(ref):
                async with sem:
                    try:
                        b = await elements.resolve(s.page, snap, ref).bounding_box(timeout=5000)
                    except Exception:  # noqa: BLE001 — off-screen/detached → no box
                        return None
                if not b or b.get("width", 0) <= 0 or b.get("height", 0) <= 0:
                    return None
                return (int(b["x"]), int(b["y"]), int(b["width"]), int(b["height"]))

            boxes = await asyncio.gather(*[_box(ref) for ref, _ in capped])
            merged = []
            for (ref, line), box in zip(capped, boxes, strict=True):
                if box:
                    line = f"{line} bbox={box[0]},{box[1]},{box[2]},{box[3]}"
                merged.append((ref, line))
            merged.extend(pairs[_MAP_BBOX_MAX:])   # any beyond the cap keep no bbox
            pairs = merged

        return {
            "url": snap.url,
            "count": len(pairs),
            "text": "\n".join(line for _ref, line in pairs),
            **({"iframe_missing": True} if snap.incomplete else {}),
        }

    # ─── form detection (0.15.0 agent-forms) ─────────────────────────────

    @daemon.handler("detect_forms")
    async def _detect_forms(d, args):
        """Structured form map: every ``<form>`` (plus a ``formless`` group for the
        many SPAs that skip ``<form>``) with per-field ``{tag,type,name,id,label,
        required,disabled,locator,options,checked,filled}`` and a ready-to-use
        ``locator`` string (``#id`` → ``tag[name=…]`` → ``@label:…``) an agent can
        pipe straight into ``fill``/``click``.

        0.15.0. Read-only, retry-safe, runs in the ISOLATED context — NO DOM is
        mutated (obscura stamps a ``data-*-ref``; we emit a resolver locator instead,
        so there is no fingerprint/diff tell on an authed page). Credential-safe:
        a free-text field's live typed value is withheld unless ``values=true`` (only
        a ``filled`` boolean otherwise), and even then it's redacted whenever a
        type/name/autocomplete heuristic flags the field as a password / credential /
        payment secret (``sensitive:true``); select ``options`` and checkbox/radio
        ``checked`` state (never typed secrets) are always kept. The heuristic is
        best-effort, not a guarantee — an unusual secret field name can slip past it,
        so don't pass ``values=true`` on a page whose free-text fields you don't
        trust. Optional ``target`` (@eN / @text: / CSS) scopes the walk to a subtree.
        Output is not run through the prompt-injection scanner (same as extract_fields
        / dump modes). Compounds the moat: it runs on the authenticated / CF-gated /
        JS-hydrated forms a stateless HTTP scraper can't load.
        """
        from ..dom_js import FORMS_PAGE, FORMS_EL
        s = _session(d)
        timeout = int(args.get("timeout_ms", 30_000))
        jarg = {
            "values": bool(args.get("values", False)),
            "maxForms": int(args.get("max_forms", 50)),
            "maxFields": int(args.get("max_fields", 100)),
            "maxOptions": int(args.get("max_options", 100)),
            "maxChars": int(args.get("max_chars", 200)),
        }
        target = args.get("target") or args.get("selector")
        # wait_for so a wedged renderer frees the session lock (mirrors extract_fields).
        if target:
            loc = _guarded_locator(d, s.target, target)
            return await asyncio.wait_for(loc.evaluate(FORMS_EL, jarg), timeout / 1000)
        return await asyncio.wait_for(s.target.evaluate(FORMS_PAGE, jarg), timeout / 1000)

    # ─── locator disambiguation (0.15.0 agent-forms) ─────────────────────

    @daemon.handler("candidates")
    async def _candidates(d, args):
        """List every element a target resolves to, so an ambiguous locator can be
        disambiguated instead of failing Playwright strict mode.

        Returns ``{target, count, candidates:[{index,tag,role,name,text,bbox?}],
        truncated}``. Each candidate's ``index`` is usable as ``click``/``fill``/
        ``type``/``hover`` with ``index=N`` to act on exactly that match. Read-only,
        retry-safe. 0.15.0.

        Resolves where click/fill/type/hover act (the frame chosen with ``frame``, else
        the page; a ref names its own frame), so the enumerated index maps 1:1 to what an
        ``index=N`` action hits.
        """
        s = _session(d)
        target = args["target"]
        loc = _guarded_locator(d, s.page if _REF_TARGET_RE.match(target) else s.target, target)
        timeout = int(args.get("timeout_ms", 15_000))
        limit = min(int(args.get("limit", _CANDIDATES_MAX)), _CANDIDATES_MAX)
        n = await asyncio.wait_for(loc.count(), timeout / 1000)
        cap = min(n, max(limit, 0))
        cands = []
        for i in range(cap):
            item = loc.nth(i)
            try:
                desc = await asyncio.wait_for(
                    item.evaluate(_CANDIDATE_DESCRIBE_JS), timeout / 1000)
            except Exception:  # noqa: BLE001 — detached/odd node → minimal descriptor
                desc = {"tag": None, "role": None, "name": None, "text": ""}
            desc["index"] = i
            try:
                b = await item.bounding_box(timeout=2000)
                if b and b.get("width", 0) > 0 and b.get("height", 0) > 0:
                    desc["bbox"] = [int(b["x"]), int(b["y"]), int(b["width"]), int(b["height"])]
            except Exception:  # noqa: BLE001 — off-screen/detached → no box
                pass
            cands.append(desc)
        return {"target": target, "count": n, "candidates": cands, "truncated": n > cap}

"""Patchwright browser lifecycle — launch persistent context OR attach over CDP."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from patchright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from . import driver_guard as _driver_guard
from . import file_chooser as _file_chooser
from . import file_guard as _file_guard
from . import starting as _starting
from .noticed import Noticed, short
from .paths import secure_write
from .settle import RequestWatch, bounded
from .stuck import Pulse

log = logging.getLogger("vibatchium.browser")

# How long the requests of a tab are watched after its last input.
WATCH_FOR_S = 60.0
# A Chrome that starts while this is set ignores the proxy of the daemon's environment or of the
# desktop. Not an argument of `start`, so that no client can set it.
GO_DIRECT: contextvars.ContextVar[bool] = contextvars.ContextVar("go_direct", default=False)
# For `read`: Chrome's own setting "No preloading". It opens no page before somebody goes there. Such a request
# goes past what `read` checks. A page sees the same from anybody who has that setting.
NOTHING_AHEAD: contextvars.ContextVar[bool] = contextvars.ContextVar("nothing_ahead", default=False)

_driver_guard.install()


# ─── headless User-Agent de-Headless'ing ─────────────────────────────────
#
# New-headless Chrome (132+, which Patchright launches via bare `--headless`)
# stamps the `HeadlessChrome/<v>` token into the User-Agent STRING — on every
# JS thread (main page AND Web/SharedWorkers) and in the `User-Agent` request
# header. It is a dead-giveaway automation tell, and since 0.6.4 every
# agent-facing path (MCP, `go`-first auto-spawn, non-TTY CLI) defaults
# headless, so this rode every fan-out. Patchright does NOT touch it (verified
# in its driver source: no Headless-stripping anywhere) and it filters
# `add_init_script`, so the JS-injection school can't fix it either.
#
# CORRECTION (0.19.0, measured). The BASELINE half of the old claim here holds:
# left alone, new-headless really does populate brands and the high-entropy
# values. What does not hold is the conclusion drawn from it — "this is a
# UA-STRING-only problem; we must NOT touch client hints" — because the flag
# below touches them anyway, by emptying them. Measured on Chrome 150, headless,
# same profile, with and without `--user-agent`:
#
#   without:  architecture='x86' bitness='64' uaFullVersion='150.0.7871.114'
#             fullVersionList=[...populated...]   UA says HeadlessChrome
#   with:     architecture=''    bitness=''    uaFullVersion=''
#             fullVersionList=[]                  UA says Chrome
#
# Passing an explicit `--user-agent` makes Chrome stop deriving high-entropy
# client hints, because it can no longer infer them from an arbitrary UA string.
# The LOW-entropy hints (brands, platform, mobile) survive; every high-entropy
# value goes empty. So this fix trades a UA-string tell for a UA-CH-emptiness
# tell — `brotector` detects exactly that as `UA_Override /
# HighEntropyValues.empty` and scores us 10/100 for it (see README evals).
#
# Not yet fixed, and deliberately not patched blind: restoring the metadata via
# `Emulation.setUserAgentOverride` (userAgentMetadata) is target-scoped and so
# reintroduces the very main-vs-worker mismatch described below, which is a
# STRONGER tell than either leak alone. A correct fix has to reach every target.
# (`platformVersion` is empty in BOTH arms — that one is a headless tell of its
# own, independent of this flag.)
#
# Brave (2026-11-03, measured on Brave 148): the same flag empties the LOW-entropy
# hints too — `sec-ch-ua: ` empty, `sec-ch-ua-platform: ""`, brands [] on the
# page and in workers. Brave ships Chromium's `UACHOverrideBlank` feature ON
# (Chrome has it off), which blanks all UA-CH whenever the UA is overridden.
# `--disable-features=UACHOverrideBlank` brings Brave back to Chrome's
# behaviour (brands + platform intact, high-entropy still empty), so every
# override launch disables it — a no-op on Chrome. See add_disabled_feature
# for why that can't simply be appended.
#
# Mechanism — a browser-wide `--user-agent=<clean>` launch flag, NOT a
# Playwright `user_agent` context option. Patchright applies the context
# option via per-context `Network.setUserAgentOverride`, which is target-
# scoped and so CANNOT reach a SharedWorker (a separate target) — measured:
# the context option leaves the SharedWorker UA saying `HeadlessChrome`, a
# main-vs-worker MISMATCH that is a STRONGER tell than the original uniform
# leak. The `--user-agent` flag sets the browser's actual UA, so it covers
# every target including SharedWorkers, and it lands at the launch layer —
# outside Patchright's CDP-message patching, so no interference. Patchright
# passes custom `args` through unfiltered (`chromeArguments.push(...args)`).
# We strip ONLY the Headless marker; OS/platform/version tokens are preserved
# verbatim (not OS spoofing).
#
# We probe the real Chrome's UA once per daemon lifetime (so the string
# reflects the ACTUAL installed version — no staleness tell) and cache it
# in-process. The lock keeps a cold-start fan-out from racing N probes.
#
# Keyed by executable (None = channel Chrome): a session launched with
# `--browser-binary` must be stamped with THAT binary's UA. Reusing the channel
# Chrome's string would hand, say, a Chromium 148 a `Chrome/153` UA — a version
# that contradicts its own client hints and JS feature surface.
_HEADLESS_UA_CACHE: dict[str | None, str | None] = {}
_HEADLESS_UA_LOCKS: dict[str | None, asyncio.Lock] = {}     # a binary that hangs doesn't hold up others
UA_PROBE_S = 60

#: Per-session disk cache ceiling, MB. 0 = let Chrome size it itself: on
#: Linux that is 1% of free disk up to 1.28 GB for the HTTP cache, plus up to
#: 320 MB of code cache (cache_util.cc).
#:
#: Chrome applies this ceiling to the HTTP cache and to the code cache
#: SEPARATELY (both read the same pref), so a profile carries about twice
#: this. At 256 every long-lived profile sat at ~512 MB. 128 halves that. Going
#: lower costs proxied sessions real traffic: replaying Chrome's eviction over the
#: caches of long-running sessions, 64 MB re-fetched ~4 MB per visit that 256 would
#: have served from disk, 128 about 2.5 MB. A session that re-watches video wants
#: 256 (VIBATCHIUM_DISK_CACHE_MB=256).
#:
#: A relaunch at a lower cap trims the HTTP cache within seconds and the code
#: cache on its next write. A running Chrome keeps the cap it launched with.
DISK_CACHE_MB_DEFAULT = 128


def disk_cache_mb() -> int:
    """VIBATCHIUM_DISK_CACHE_MB, or the default. Junk parses as the default."""
    raw = os.environ.get("VIBATCHIUM_DISK_CACHE_MB")
    if raw is None:
        return DISK_CACHE_MB_DEFAULT
    try:
        return max(0, int(raw))
    except ValueError:
        return DISK_CACHE_MB_DEFAULT


async def coherent_headless_ua(pw: Playwright,
                               executable_path: str | None = None) -> str | None:
    """Clean UA (HeadlessChrome→Chrome) for headless launches, or None if this
    Chrome doesn't stamp the Headless token (nothing to fix) or the probe fails
    (launch proceeds un-overridden rather than blocking).

    Returned as a string to pass via the browser-wide ``--user-agent`` flag —
    see the module comment for why a launch flag, not a context option.

    ``executable_path`` probes that binary instead of channel Chrome (and
    caches per binary) — see the cache comment above.
    """
    key = executable_path or None
    if key in _HEADLESS_UA_CACHE:
        return _HEADLESS_UA_CACHE[key]
    async with _HEADLESS_UA_LOCKS.setdefault(key, asyncio.Lock()):
        if key in _HEADLESS_UA_CACHE:  # filled while we waited on the lock
            return _HEADLESS_UA_CACHE[key]
        target = ({"executable_path": key} if key else {"channel": "chrome"})
        this = _starting.THIS.get()
        probe = this.probe if this else _starting.Marked("probe")

        async def ask():
            browser = await _starting.unless_it_ends(pw.chromium.launch(
                **target, headless=True, args=["--disable-dev-shm-usage", probe.asked()],
            ), probe)
            try:
                page = await browser.new_page()
                return await bounded(page.evaluate("navigator.userAgent"), "user-agent probe", UA_PROBE_S)
            finally:
                await browser.close()
        try:
            # Generous: a failed probe launches with "HeadlessChrome" showing.
            raw = await bounded(ask(), "user-agent probe", UA_PROBE_S)
        except Exception as e:  # noqa: BLE001 — never let a probe failure block a launch
            log.warning("headless UA probe failed (%s) — launching without UA "
                        "override; will retry on next headless launch", e)
            probe.end()
            return None  # leave it uncached so the next launch retries
        if "HeadlessChrome" in raw:
            clean = raw.replace("HeadlessChrome", "Chrome")
            log.info("headless UA override active (%s): %s",
                     key or "channel chrome", clean)
        else:
            clean = None  # this Chrome doesn't leak — leave UA untouched
        _HEADLESS_UA_CACHE[key] = clean
        return clean


# Playwright's own `--disable-features` list (chromiumSwitches.ts in the
# patchright driver), which it puts on the command line ahead of our args.
# Chrome honours only the LAST `--disable-features`: a later switch REPLACES
# the earlier list rather than adding to it (measured on Brave 148 — a second
# switch after `UACHOverrideBlank` re-blanked UA-CH). A test pins this copy to
# the installed driver so a patchright bump can't drift it silently.
PLAYWRIGHT_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "DestroyProfileOnBrowserClose",
    "HttpsUpgrades",
    "HttpsFirstBalancedModeAutoEnable",
    "LensOverlay",
    "PaintHolding",
    "SuppressFullscreenFromUnfocusedView",
    "AvoidCorsURLLoaderRestartOnRedirect",
    "TcpPortRandomizationWin",
    "OptimizationHints",
    "NetworkTimeServiceQuerying",
    "AimEnabled",
    "PreconnectToSearch",
    "msForceBrowserSignIn",
    "msEdgeUpdateLaunchServicesPreferredVersion",
)

# The same for its `--enable-features`: ours replaces it, so it repeats the list.
PLAYWRIGHT_ENABLED_FEATURES = ("CDPScreenshotNewSurface", "SkipListAccountsWithoutGaiaCookies")

# Chrome keeps the last pages of a tab in memory, to show them again at once on back and forward.
# The driver isn't made for that (playwright.dev/docs/navigations). Since 1.66 it finds the
# iframes of such a page again, but not all that the page adds while it comes back, as pages with ads
# do. The kept pages also cost memory: with eight sites in one tab 700 MB instead of 354.
#
# Room for no page, and not `--disable-back-forward-cache`: with that switch a site can tell that
# the cache is off (`pagehide` says persisted: false on every page that is left, and after back
# `notRestoredReasons` is null). Like this it sees what it sees in any Chrome that has thrown the
# page out to save memory.
KEEP_NO_PAGES = "BackForwardCacheSize:cache_size/0"


def add_disabled_feature(args: list[str], feature: str) -> list[str]:
    """Disable ``feature`` without changing which other features are disabled.

    Only the last ``--disable-features`` counts, so the feature joins whichever
    switch is in effect now:
      - ``args`` already carries one of ours (the proxy WebRTC guard's): append
        to the last of them. That switch has always replaced Playwright's list
        on proxied launches, and it still does — whether those sessions should
        get Playwright's list is a stealth decision, not this function's.
      - none: Playwright's own switch is in effect, so add one that repeats its
        list (PLAYWRIGHT_DISABLED_FEATURES) plus ``feature``.
    """
    out = list(args)
    idx = [i for i, a in enumerate(out) if a.startswith("--disable-features=")]
    if idx:
        feats = [f for f in out[idx[-1]].split("=", 1)[1].split(",") if f]
        if feature not in feats:
            out[idx[-1]] = "--disable-features=" + ",".join(feats + [feature])
        return out
    return out + ["--disable-features="
                  + ",".join([*PLAYWRIGHT_DISABLED_FEATURES, feature])]


# ─── 0.7.0 self-heal: renderer-crash detection ───────────────────────────
#
# A crashed Chrome renderer reports `page.is_closed() == False` (the page
# object is alive; only its render process died), so message-matching the
# raised exception is the only reliable tell. We match ANCHORED driver phrases,
# never bare tokens like 'crashed' / 'closed': the driver embeds the navigated
# URL verbatim in `goto` errors and the JS message verbatim in `eval` errors,
# so a URL like `?q=crashed` or a JS 'WebSocket connection closed' must NOT be
# misread as a renderer crash — for a non-retried verb that would silently swap
# the user's live page for a blank one (real data loss). Timeouts are never
# crashes (and carry the URL), so they're short-circuited.
_CRASH_SIGNATURES = frozenset({
    "page crashed",
    "target crashed",
    "target closed",
    "target page, context or browser has been closed",
    "browser has been closed",
    "page has been closed",
    "navigation failed because page crashed",
    "connection closed while reading from the driver",  # browser process died
})


def is_crash_error(exc: BaseException) -> bool:
    if isinstance(exc, PlaywrightTimeoutError):
        return False
    return any(s in str(exc).lower() for s in _CRASH_SIGNATURES)


@dataclass
class BrowserSession:
    """Holds the live Patchwright handles for the daemon's lifetime.

    `frame_ref` (when non-None) makes subsequent ops target that frame instead
    of the top-level page — used by the frame/frames verbs to switch iframe
    context.
    `downloads` records page.on('download') events keyed by index. `network`
    holds the network-capture ring buffer when capture is on.
    """

    pw: Playwright
    context: BrowserContext
    page: Page
    mode: str  # "launch" | "attach"
    profile_dir: Path | None = None
    cdp_url: str | None = None
    # The posture this session was actually launched with. Recorded so the
    # warm-claim guard in registry.create() can refuse to hand a headless
    # pre-warm to a --headed request (and vice-versa) — the config the comment
    # always promised to match but the boolean never checked.
    headless: bool = False
    # 0.6.11: the geo timezone override this session launched with (None =
    # unset). Recorded for observability (geo_info / status) and so tests/the
    # warm path can introspect posture, mirroring `headless`.
    timezone_id: str | None = None
    # 0.13.0: whether this session launched with headless GPU WebGL mode (real
    # renderer instead of SwiftShader). Recorded for observability (gpu_info /
    # status) and warm-claim/self-heal posture, mirroring `timezone_id`. Only ever
    # True on a headless launch (headed already reaches the GPU).
    gpu: bool = False
    # 0.13.0 de-twinning: the render-node pin this GPU session launched with (e.g.
    # "nvidia"), or None for the host-default GPU. Observability only.
    gpu_node: str | None = None
    # 0.19.3: the devicePixelRatio this session launched with (1.0 = the default
    # no_viewport posture). Recorded for observability (`status`) and the
    # warm-claim/self-heal posture check, mirroring `gpu`. Only ever > 1 on a
    # patchright launch — nodriver connects over CDP to a context it didn't create.
    device_scale_factor: float = 1.0
    # The executable this session launched (`start --browser-binary` /
    # VIBATCHIUM_BROWSER_BINARY), or None for channel Chrome. Recorded for the
    # `start` response and the warm-claim posture check, mirroring `gpu`.
    browser_binary: str | None = None
    # `browser.version` read after launch (e.g. "153.0.8010.36"), or None if the
    # driver didn't expose it. Observability only.
    browser_version: str | None = None
    # 0.20.0: the persona (screen/window de-twin) this session launched with, or
    # None. Observability + the warm-claim guard; see persona.py.
    persona: dict | None = None
    frame_ref: object = None         # patchright.Frame | None
    dialog_policy: dict = field(default_factory=dict)       # empty: see noticed.py
    noticed: Noticed | None = None
    pulse: Pulse | None = None      # asks a tab whether its page still answers
    # The requests since the last input, for the tabs that had one: [page, watch, timer].
    input_watches: list = field(default_factory=list)
    # The `upload --next` arm + its file-chooser interception, on only while
    # armed (daemon/file_chooser.py).
    file_chooser: dict = field(default_factory=_file_chooser.new_state)
    downloads: list = field(default_factory=list)
    downloads_armed: bool = False
    network: dict = field(default_factory=lambda: {"capturing": False, "events": [], "max": 500})
    # 0.8.0 (Vibium lesson): browser console + log capture via a CDP session.
    # Patchright suppresses page.on('console')/('pageerror') for stealth (the
    # Runtime/Log CDP domains are detection vectors), so capture goes through an
    # explicit, opt-in CDP session that console_stop detaches (reverting it).
    console: dict = field(default_factory=lambda: {
        "capturing": False, "events": [], "max": 500, "levels": "all",
        "include_page_console": False, "_cdp": None})
    # Wave 5: when False, this session does NOT own its Playwright driver
    # subprocess — the daemon does (shared). close_session won't `.stop()` it.
    owns_pw: bool = True
    # 0.7.0 self-heal: guards the fire-and-forget last-page-death reviver in
    # _wire_page_tracking so concurrent close events don't spawn N new pages.
    # _revive_task holds the in-flight reviver so the dispatch-level recovery
    # can await it and reuse its fresh page instead of opening a second one.
    _reviving: bool = False
    _revive_task: object = None
    # `login_check`: how many are opening or using a tab of their own, and those tabs.
    checking_login: int = 0
    check_tabs: set = field(default_factory=set)
    crashed: CrashedTabs = field(default_factory=lambda: CrashedTabs())
    # Set by close_session: the pages it closes must not be revived.
    _closing: bool = False
    # 0.19.4: the browser-level CDP session of the file: load guard
    # (daemon/file_guard.py), or None if it couldn't be armed.
    file_guard: object = None

    @property
    def target(self):
        """Return the active page-or-frame for verbs that should respect a
        currently-switched frame."""
        frame = self.frame_ref
        if frame is None or getattr(frame, "page", self.page) is not self.page:
            return self.page        # none chosen, or it is in another tab
        return frame

    def input_watch(self, page) -> RequestWatch | None:
        """The requests since the last input on this tab, or None."""
        return next((w[1] for w in self.input_watches if w[0] is page), None)

    async def input_begins(self, page) -> None:
        """Watch the requests that this input causes: one watch per tab, used again."""
        entry = next((w for w in self.input_watches if w[0] is page), None)
        if entry is None:
            entry = [page, await RequestWatch(page, for_action=True).start(), None]
            self.input_watches.append(entry)
        else:
            entry[2].cancel()
        entry[1].begin()
        entry[2] = asyncio.get_running_loop().call_later(
            WATCH_FOR_S, lambda: asyncio.ensure_future(self.forget_input(page)))

    async def forget_input(self, page) -> None:
        for entry in [w for w in self.input_watches if w[0] is page]:
            self.input_watches.remove(entry)
            entry[2].cancel()
            await entry[1].stop()


async def page_is_dead(page) -> bool:
    """Ask the page. On a crashed or closed one the call fails at once; without an answer in
    time it is busy, and lives."""
    try:
        await bounded(page.evaluate("1"), "crash check", 2)
    except TimeoutError:
        return False
    except Exception:  # noqa: BLE001
        return True
    return False


class CrashedTabs:
    """Tabs whose page has crashed. Chrome leaves them open, and Playwright still answers for
    them from what it knew before: the address, the frames, "loaded"."""

    def __init__(self) -> None:
        self._tabs: list = []
        self._watched: list[tuple] = []

    def add(self, page) -> None:
        self._tabs.append(page)
        for tab, crashed in self._watched:
            if tab is page and not crashed.done():
                crashed.set_result(None)

    def __contains__(self, page) -> bool:
        return any(tab is page for tab in self._tabs)

    @contextlib.contextmanager
    def watch(self, page):
        """A future that is done when `page` crashes."""
        entry = (page, asyncio.get_running_loop().create_future())
        self._watched.append(entry)
        try:
            yield entry[1]
        finally:
            self._watched.remove(entry)


def _live_tabs(session: BrowserSession) -> list:
    """The open tabs that work, without those of a sign-in check."""
    return [p for p in session.context.pages
            if not p.is_closed() and p not in session.check_tabs and p not in session.crashed]


def _other_tab_active(session: BrowserSession, closed) -> bool:
    return session.page is not closed and not session.page.is_closed()


def arm_downloads(session: BrowserSession) -> None:
    """Record the downloads of all tabs, open ones and new ones. Idempotent."""
    if session.downloads_armed:
        return
    session.downloads_armed = True

    def on_download(dl):
        session.downloads.append({"index": len(session.downloads), "url": dl.url,
                                  "suggested_filename": dl.suggested_filename, "download": dl})
        if session.noticed is not None:
            session.noticed.add({"download": short(dl.suggested_filename), "index": len(session.downloads) - 1})

    def watch(page):
        page.on("download", on_download)

    session.context.on("page", watch)
    for p in session.context.pages:
        watch(p)


def _wire_page_tracking(session: BrowserSession) -> None:
    """Auto-track new pages (popups, target=_blank) and recover from page close.

    Without this, `s.page` becomes stale when:
    - JS opens a popup via `window.open` (new tab appears, session.page still old)
    - The active page closes (session.page points at a dead Page object)
    - target=_blank link navigates (new tab is now where the action is)

    We listen on the BrowserContext for new pages and bring them to the front
    of `s.page` if the caller hasn't explicitly switched tabs recently. Page
    close events trigger fallback to the newest remaining live page.
    """
    def note_crash(page):
        page.on("crash", lambda *_: session.crashed.add(page))

    def on_new_page(page):
        note_crash(page)
        if session.checking_login:      # its own tab must not take over a job's
            return
        # Make the new page the active one. Callers that want the old page
        # back can use `pages` + `page switch <index>`.
        session.page = page
        log.info("new page opened — switched session.page to %s", page.url or "(blank)")

        def on_close(_):
            if _other_tab_active(session, page):
                return
            try:
                live = _live_tabs(session)
                if live:
                    session.page = live[-1]
                    log.info("active page closed — fell back to %s", session.page.url)
                else:
                    # Last page died with no siblings — open a fresh one so the
                    # session stays usable instead of pointing at a dead Page.
                    _schedule_revive(session)
            except Exception:  # noqa: BLE001
                pass
        page.on("close", on_close)

    session.context.on("page", on_new_page)
    # Hook close on existing pages too
    for p in session.context.pages:
        note_crash(p)

        def make_handler(p=p):
            def on_close(_):
                if _other_tab_active(session, p):
                    return
                try:
                    live = _live_tabs(session)
                    if live:
                        session.page = live[-1]
                    else:
                        _schedule_revive(session)
                except Exception:  # noqa: BLE001
                    pass
            return on_close
        p.on("close", make_handler())


async def revive_page(session: BrowserSession, *, force_new: bool = False):
    """Return a usable page for the session.

    ``force_new=True`` (the renderer-crash path) ALWAYS opens a fresh page,
    because a crashed renderer's page reports ``is_closed() == False`` and
    re-selecting it would retry straight back into the crash. Otherwise (the
    graceful last-page-close path) it prefers a surviving live page and only
    opens a new one if none remain.

    Probing ``session.context.pages`` / calling ``new_page()`` raises if the
    context or browser itself is dead — the dispatch recovery path catches that
    and escalates to a full ``registry.relaunch``.
    """
    if not force_new:
        live = _live_tabs(session)
        if live:
            session.page = live[-1]
            session.frame_ref = None
            return session.page
    page = await session.context.new_page()  # raises if context/browser dead
    session.page = page
    session.frame_ref = None
    return page


def _schedule_revive(session: BrowserSession) -> None:
    """Fire-and-forget last-page-death recovery from a sync close handler.

    Guarded by ``session._reviving`` so a burst of close events opens exactly
    one replacement page. Best-effort: any failure (e.g. context already dead)
    is logged, not raised — the next session verb will trigger the dispatch-
    level recovery if the session is genuinely gone. A session that is being
    closed is left alone.
    """
    if session._reviving or session._closing:
        return
    session._reviving = True

    async def _do():
        try:
            await revive_page(session, force_new=True)
            log.info("active page died with no live siblings — opened a fresh page")
        except Exception as exc:  # noqa: BLE001
            if not session._closing:
                log.warning("last-page revive failed: %s", exc)
        finally:
            session._reviving = False
            session._revive_task = None

    try:
        # Stash the task so the dispatch-level recovery can await it and reuse
        # the fresh page rather than racing it to a second new_page().
        session._revive_task = asyncio.ensure_future(_do())
    except RuntimeError:
        # No running loop (shouldn't happen inside the daemon) — drop the guard.
        session._reviving = False


def _browser_version(context) -> str | None:
    """`context.browser.version` (Patchright exposes the Browser on a persistent
    context), or None — never let an observability read fail a launch."""
    try:
        b = context.browser
        v = b.version if b is not None else None
        return v if isinstance(v, str) and v else None
    except Exception:  # noqa: BLE001
        return None


async def launch_session(profile_dir: Path, headless: bool = False,
                         *, pw: Playwright | None = None,
                         proxy: dict | None = None,
                         timezone_id: str | None = None,
                         gpu: bool = False,
                         gpu_node: str | None = None,
                         device_scale_factor: float | None = None,
                         viewport: dict | None = None,
                         executable_path: str | None = None,
                         persona: dict | None = None) -> BrowserSession:
    """Cold-launch real Chrome with persistent context (canonical Patchright config).

    The Playwright driver (Node.js subprocess) can be shared across multiple
    sessions when `pw` is supplied — Wave 5 multi-session passes one driver
    instance to N sessions to avoid spawning a Node.js subprocess per Chrome
    (which can exhaust file descriptors on long-running daemons with frequent
    session churn).

    `proxy`: optional Playwright proxy config dict
    `{server, username, password}`. When set, also injects WebRTC leak-guard
    Chrome flags so STUN can't bypass the proxy to expose the real IP.

    `timezone_id` (0.6.11): coherence override, typically set to match a proxy's
    country (see geo.py). Rides protocol-level CDP Emulation
    (`Emulation.setTimezoneOverride`) — NOT add_init_script — so it survives
    Patchright's script filter AND propagates to worker threads. Defeats the
    host-tz-vs-proxy-IP mismatch tell. (Locale/navigator.language is deliberately
    NOT overridden — see geo.py: it can't reach workers without a mismatch.)

    `gpu` (0.13.0): headless GPU WebGL. When True AND headless, injects the ANGLE
    launch flags (see gpu.py) so WebGL's UNMASKED_RENDERER reports the box's real GPU
    instead of SwiftShader — no Xvfb, no headed window. No-op when headed/attach (they
    already reach the GPU). A real launch-flag change, not an add_init_script spoof.
    Opt-in, off by default; the registry resolves it per-session from gpu.json.

    `gpu_node` (0.13.0 de-twinning): pin the GPU session to a specific render node
    (e.g. "nvidia") by setting the glvnd EGL vendor env, so different same-box accounts
    report DIFFERENT real GPUs. None = the host's default GPU. Requires `gpu` +
    headless; a node with no matching EGL vendor is a no-op (default GPU).

    `device_scale_factor` (0.19.3): pin `window.devicePixelRatio` so captures come
    back at N image pixels per CSS pixel — a real 2x/retina shot of a page you drove
    to an interactive state. Chromium only accepts deviceScaleFactor as a CONTEXT
    option and Playwright rejects it alongside `no_viewport`, so a scaled launch
    REPLACES the no_viewport default with an explicit `viewport` pin (defaulting to
    display.DEFAULT_SCALED_VIEWPORT). That is the documented trade-off: a scaled
    session emulates device metrics (screen == viewport), so it's a capture posture,
    not a walled-browsing one. None/1.0 = unchanged default. See display.py for why
    the runtime CDP override was rejected.

    `viewport` (0.19.3): the {width, height} pin that a scaled launch requires.
    Ignored unless `device_scale_factor` > 1 — on its own it would trade the
    no_viewport stealth default for nothing. `vb viewport` resizes afterwards and
    Playwright re-applies the scale, so this is only the starting size.

    `executable_path`: launch this Chromium binary instead of `channel="chrome"`
    (see browser_binary.py — the registry resolves it per session and validates
    it). None = channel Chrome, unchanged. The headless UA probe runs against the
    same binary so the de-Headless'd UA names the version actually running.

    `persona` (0.20.0): a validated persona.json dict (see persona.py). Headless
    only, and only on the default no_viewport posture: adds `--screen-info` /
    `--window-size` / `--window-position` so the engine's own screen and window
    differ per identity instead of every session reporting headless 800x600. A
    scaled (capture) launch ignores it — its pinned viewport emulates the screen
    anyway. None = byte-identical default launch.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    scale = float(device_scale_factor or 1.0)
    log.info("launch persistent context profile=%s headless=%s proxy=%s gpu=%s "
             "node=%s scale=%s binary=%s",
             profile_dir, headless, bool(proxy), bool(gpu and headless), gpu_node,
             scale if scale > 1 else None, executable_path or "channel:chrome")

    owns_pw = pw is None
    if pw is None:
        pw = await async_playwright().start()
    # Chrome args for multi-session reliability:
    #   --disable-dev-shm-usage: write shared-memory files to /tmp instead of
    #     /dev/shm. /dev/shm defaults to 64MB in many containers/distros and
    #     is exhausted quickly when running ≥2 headless Chromes concurrently,
    #     manifesting as `Page.goto` timeouts on later-spawned sessions even
    #     though `launch_persistent_context` returned cleanly.
    extra_args = ["--disable-dev-shm-usage"] if headless else []
    # 0.18.13: pin the disk cache INSIDE the profile, and bound it.
    #
    # Chromium places its cache by re-rooting the user-data-dir's path from
    # $XDG_CONFIG_HOME to $XDG_CACHE_HOME. Profiles live under ~/.config, so
    # every session grew a twin at ~/.cache/vibatchium/profiles/<name> that NO
    # code path ever deleted — not `close`, not `clean`, not the ephemeral
    # reaper, which all operate on the config side. Measured on a daemon of
    # ordinary age: 1.6 GB of cache behind a 264 MB profile, plus orphaned
    # twins whose profiles were long gone.
    #
    # --disk-cache-dir suppresses the remap entirely (verified: the mirror is
    # left with zero files), so the cache now lives where rmtree already
    # reaches it. --disk-cache-size then bounds it, which matters most for
    # long-lived sessions: Chrome sizes its default cache off free disk, so a
    # persistent bot on a large volume grows without limit. Set
    # VIBATCHIUM_DISK_CACHE_MB=0 to restore Chrome's own sizing.
    #
    # Neither flag is JS-visible and neither raises an infobar, so unlike
    # --no-sandbox this is stealth-neutral.
    extra_args = list(extra_args) + [f"--disk-cache-dir={profile_dir / 'ChromeCache'}"]
    _cache_mb = disk_cache_mb()
    if _cache_mb > 0:
        extra_args.append(f"--disk-cache-size={_cache_mb * 1024 * 1024}")
    extra_args.append("--enable-features=" + ",".join([*PLAYWRIGHT_ENABLED_FEATURES, KEEP_NO_PAGES]))
    # Headless Chrome leaks `HeadlessChrome` in the UA string (main page +
    # SharedWorkers + the User-Agent header). De-Headless it browser-wide via
    # the `--user-agent` flag so it reaches every target — a context-level
    # `user_agent` would miss SharedWorkers (see coherent_headless_ua). Headed
    # already reports `Chrome`, so this is headless-only.
    clean_ua = None
    if headless:
        clean_ua = (await coherent_headless_ua(pw, executable_path)
                    if executable_path else await coherent_headless_ua(pw))
        if clean_ua:
            extra_args = list(extra_args) + [f"--user-agent={clean_ua}"]
    if GO_DIRECT.get():
        extra_args = [*extra_args, "--no-proxy-server"]
    if NOTHING_AHEAD.get():
        secure_write(profile_dir / "Default" / "Preferences", json.dumps({"net": {"network_prediction_options": 2}}))
    # Wave 6.2a: WebRTC leak guard when a proxy is configured.
    if proxy:
        from ..proxy import webrtc_leak_guard_args
        extra_args = list(extra_args) + webrtc_leak_guard_args(proxy["server"])
    # 0.13.0: headless GPU WebGL — steer ANGLE to the real DRM render node so
    # UNMASKED_RENDERER reports the actual GPU instead of SwiftShader. Headless-only
    # (headed already reaches the GPU). This is a launch-flag change (JS-invisible,
    # coherent), NOT an add_init_script lie the way string-spoofing a renderer is —
    # that's the whole point vs. a CreepJS-detectable spoof.
    effective_node = None
    launch_env = None
    if gpu and headless:
        from ..gpu import GPU_ANGLE_ARGS, gpu_env_for_node
        extra_args = list(extra_args) + GPU_ANGLE_ARGS
        # De-twinning: route ANGLE to a specific GPU (render node) via the glvnd EGL
        # vendor env, keeping the same gl-egl backend. Empty for the default/unpinned node.
        node_env = gpu_env_for_node(gpu_node)
        if node_env:
            effective_node = gpu_node
        # From a Wayland desktop Chrome would ask the desktop for the card, and get none.
        launch_env = {**os.environ, **node_env}
        launch_env.pop("WAYLAND_DISPLAY", None)
    # 0.20.0 persona: the engine-level headless screen + window geometry. Launch
    # switches, not a JS patch — screen.*, availTop, CSS device-width and the
    # window clamp all agree. Skipped for a scaled launch (viewport emulation
    # owns the screen there) and headed (the real display owns it).
    applied_persona = None
    if persona and headless and scale <= 1:
        from ..persona import persona_launch_args
        extra_args = list(extra_args) + persona_launch_args(persona)
        applied_persona = persona
    # UACHOverrideBlank: under the UA override Brave would blank every client
    # hint (see the module comment); already off on Chrome. Added last, once all
    # other args are in, so it lands in the switch Chrome honours.
    if clean_ua:
        extra_args = add_disabled_feature(extra_args, "UACHOverrideBlank")
    # Wave 7.5c stealth fix: Playwright defaults inject `--no-sandbox`, which
    # (a) triggers Chrome's visible yellow "unsupported command-line flag"
    # infobar — readable in every screenshot and obviously bot-shaped —
    # and (b) is a strong fingerprint signal that real users rarely show.
    # On any working Linux user-namespace setup the sandbox runs fine; only
    # disable as an explicit opt-out via VIBATCHIUM_DISABLE_SANDBOX=1 (Docker
    # images / restricted environments).
    #
    # Patchright 1.66 also adds `--enable-unsafe-swiftshader`, which gives every Chrome without
    # a graphics card WebGL drawn by the processor. Chrome itself has it off.
    ignore_default_args = ["--enable-unsafe-swiftshader"]
    if os.environ.get("VIBATCHIUM_DISABLE_SANDBOX", "0") not in ("1", "true", "yes"):
        ignore_default_args.append("--no-sandbox")
    # 0.13.0: drop the software-WebGL defaults so the GPU args above take. Extend
    # (never clobber) the --no-sandbox drop. ignore_default_args silently ignores any
    # entry that isn't an actual Playwright default, so this is safe unconditionally.
    if gpu and headless:
        from ..gpu import GPU_IGNORE_DEFAULTS
        ignore_default_args += GPU_IGNORE_DEFAULTS
    launch_kwargs = {
        "user_data_dir": str(profile_dir),
        "channel": "chrome",
        "headless": headless,
        "no_viewport": True,
        "args": extra_args if extra_args else None,
        "ignore_default_args": ignore_default_args,
    }
    # A caller-chosen binary REPLACES the channel rather than riding next to it,
    # so there's no question which one Playwright honours.
    if executable_path:
        launch_kwargs.pop("channel")
        launch_kwargs["executable_path"] = executable_path
    # 0.19.3: a device-scale pin and `no_viewport` are mutually exclusive —
    # Playwright hard-errors with `"deviceScaleFactor" option is not supported
    # with null "viewport"`, and passing both viewport and no_viewport is also
    # refused. So a scaled launch SWAPS the default posture for an explicit
    # viewport rather than adding to it. Only when a scale is actually
    # requested: an unscaled launch stays byte-identical to the stealth default.
    if scale > 1:
        from ..display import DEFAULT_SCALED_VIEWPORT
        vp = viewport or DEFAULT_SCALED_VIEWPORT
        launch_kwargs.pop("no_viewport")
        launch_kwargs["viewport"] = {"width": int(vp["width"]),
                                     "height": int(vp["height"])}
        launch_kwargs["device_scale_factor"] = scale
    if proxy:
        launch_kwargs["proxy"] = proxy
    # 0.6.11: timezone coherence. Protocol-level CDP Emulation override
    # (survives Patchright's add_init_script filter AND reaches workers). Set to
    # match a proxy's country so the browser clock doesn't betray the host.
    if timezone_id:
        launch_kwargs["timezone_id"] = timezone_id
    # Only for a headless GPU launch. The others get the daemon's (Playwright's default).
    if launch_env is not None:
        launch_kwargs["env"] = launch_env
    try:
        if this := _starting.THIS.get():
            this.stop_if_unwanted()
            launch_kwargs["args"] = [*launch_kwargs.get("args", ()), this.browser.asked()]
        context = await pw.chromium.launch_persistent_context(**launch_kwargs)
    except Exception as exc:
        # The #1 way a caller-chosen binary fails on a modern Ubuntu: AppArmor
        # restricts unprivileged user namespaces, so a Chromium that ships no
        # AppArmor profile (Chrome for Testing, a tarball build) can't sandbox
        # and aborts. /opt/google/chrome works because its package installs a
        # profile. Playwright buries that under a page of stack trace — lift it.
        if executable_path and "No usable sandbox" in str(exc):
            raise RuntimeError(
                f"{executable_path} can't start its sandbox on this host (Linux "
                f"restricts unprivileged user namespaces — Ubuntu 23.10+ AppArmor; "
                f"the system Chrome package ships a profile for its own binary, "
                f"this one has none). Give it an AppArmor profile, use a "
                f"packaged browser, or set VIBATCHIUM_DISABLE_SANDBOX=1 on the "
                f"daemon (adds --no-sandbox: a visible infobar and a fingerprint "
                f"signal).") from None
        raise
    # Wave 7.5d stealth note: bare Patchright leaves `window.chrome.runtime`
    # undefined, which IS a known fingerprint signal — but Patchright
    # deliberately filters `Page.addScriptToEvaluateOnNewDocument` (the CDP
    # method `add_init_script` calls into) because the presence of an
    # init-script-on-new-document IS itself a stronger fingerprint signal
    # than the missing runtime object. Verified empirically: calling
    # `context.add_init_script(...)` against a Patchright context is a
    # silent no-op. We accept the trade-off: chrome.runtime stays
    # undefined, but no CDP automation-shape leaks. Sites that hard-require
    # chrome.runtime can use `--backend nodriver` (which doesn't filter)
    # or attach mode (real user Chrome).
    page = context.pages[0] if context.pages else await context.new_page()
    sess = BrowserSession(pw=pw, context=context, page=page, mode="launch",
                          profile_dir=profile_dir, owns_pw=owns_pw,
                          headless=headless, timezone_id=timezone_id,
                          gpu=bool(gpu and headless), gpu_node=effective_node,
                          device_scale_factor=scale,
                          browser_binary=executable_path or None,
                          browser_version=_browser_version(context),
                          persona=applied_persona)
    _wire_page_tracking(sess)
    await _file_guard.install(sess)
    sess.noticed = Noticed(sess)
    await sess.noticed.install()
    sess.pulse = Pulse(sess)
    sess.pulse.keep_all()
    arm_downloads(sess)
    return sess


async def attach_session(cdp_url: str, *, pw: Playwright | None = None) -> BrowserSession:
    """Attach to an already-running Chrome via `--remote-debugging-port=<port>`.

    The user's normal Chrome carries its real fingerprint (TLS, profile, cookies),
    which is the cleanest way past Cloudflare-class walls once a manual login has
    happened. Patchright's runtime-context isolation still applies on the client
    side regardless of how the browser was launched.
    """
    from ..proxy import site_of
    log.info("attach over CDP to %s", site_of(cdp_url))
    owns_pw = pw is None
    if pw is None:
        pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
    except Exception as exc:  # noqa: BLE001 — its text repeats the address, key included
        reason = str(exc).partition("\n")[0].replace(cdp_url, site_of(cdp_url))
        reason = re.sub(r"\w+://\S+", lambda m: site_of(m[0]), reason)
        raise RuntimeError(f"can't attach to {site_of(cdp_url)}: {reason}") from None
    if not browser.contexts:
        raise RuntimeError("attached browser has no contexts — open a tab in Chrome first")
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else await context.new_page()
    sess = BrowserSession(pw=pw, context=context, page=page, mode="attach",
                          cdp_url=cdp_url, owns_pw=owns_pw)
    _wire_page_tracking(sess)
    sess.noticed = Noticed(sess)
    await sess.noticed.install()
    sess.pulse = Pulse(sess)
    # No browser-wide file: guard here. Attach drives the USER'S own Chrome,
    # with their own tabs, so a browser-target interceptor would pause and
    # police file: pages they open themselves for as long as we're attached
    # (and outlive us if the daemon died mid-session). Agent surfaces still
    # refuse file: navigation outright and the CLI checks the URL it is given
    # (fspolicy.check_nav_url); only file:->file: hops inside a page the
    # operator opened are left to Chrome.
    return sess


async def close_session(session: BrowserSession) -> None:
    log.info("closing session mode=%s owns_pw=%s", session.mode, session.owns_pw)
    session._closing = True
    # 0.8.0: explicitly detach a live console-capture CDP session so its
    # Log/Runtime domains are reverted. Matters most in ATTACH mode, where we
    # neither context.close() nor pw.stop() the user's foreign Chrome — without
    # this, an include_page_console capture would leave Runtime enabled on it.
    cdp = (session.console or {}).get("_cdp")
    if cdp is not None:
        with contextlib.suppress(Exception):
            await cdp.detach()
        session.console["_cdp"] = None
        session.console["capturing"] = False
    # 0.19.4: release the file: guard — in attach mode the user's Chrome
    # outlives the session and must not keep pausing its file: loads.
    await _file_guard.uninstall(session)
    # A pending `upload --next` arm: settle it (wakes waiters, stops its timer).
    _file_chooser.abandon(session, "the session closed before a chooser opened")
    for page, _, _ in list(session.input_watches):
        await session.forget_input(page)
    if session.pulse is not None and session.mode == "attach":      # the user's tabs stay
        await session.pulse.let_go()
    try:
        if session.mode == "launch":
            await session.context.close()
        elif session.context.browser is not None:
            # Over CDP this only ends our connection; the user's Chrome and tabs stay. Without
            # it the shared driver stays connected and dismisses the user's own dialogs.
            await session.context.browser.close()
    finally:
        # Only stop the Playwright driver if THIS session owns it.
        # In multi-session mode, the daemon owns a shared driver and stops it
        # on full daemon shutdown.
        if session.owns_pw:
            await session.pw.stop()

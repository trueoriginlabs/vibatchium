"""Multi-session registry — the heart of Wave 5.

Each entry corresponds to one running BrowserSession (one persistent-context
Chrome instance, one profile dir). The daemon holds a `SessionRegistry`
mapping `name → SessionEntry`. The current-call's session is selected via a
`ContextVar` (set in the dispatcher) so individual handlers can read/write
state via convenience properties on the daemon without taking explicit
session arguments — the existing `(d, args)` handler signature still works.

### Design choice: arch B (multi persistent-context, one daemon process)

Patchright's stealth is documented only for `launch_persistent_context()`
(per its README + Issue #46). Each persistent context is a separate Chrome
process → independent TLS/GPU/audio fingerprint, independent ephemeral
ports, real OS-level isolation. Multiple persistent contexts in one daemon
process is the sweet spot:

- Single daemon = simple IPC + simple MCP routing
- N Chrome processes = real fingerprint isolation per session
- Profile↔session 1:1 enforced by OS user-data-dir lock
- ~200-400 MB RAM per Chrome; default cap 8 sessions (VIBATCHIUM_MAX_SESSIONS)

The interface is shaped so a future "remote session" (process-per-session,
arch C) could be added behind the same `SessionEntry` surface without
breaking handlers — `entry.session` would just point at a proxy object.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from patchright.async_api import Playwright, async_playwright

from . import driver_guard as _driver_guard
from . import lease as _lease
from . import starting as _starting
from ..proxy import site_of
from .browser import BrowserSession, arm_downloads, attach_session
from .paths import (
    DEFAULT_SESSION_NAME,
    PROFILES_DIR,
    drop_cache_mirror,
    list_session_names,
    secure_write,
    session_dir,
    session_path,
)
from .settle import bounded

log = logging.getLogger("vibatchium.registry")

# Sentinel so _launch_for can tell "caller passed proxy/geo (even None)" from
# "caller wants a fresh disk read" (the relaunch path) — None is a valid value.
_UNSET = object()
DRIVER_S = 60.0         # for the driver itself, which every start waits for
CLOSE_S = 10.0          # for a browser, to close in order

# 0.8.0 (Vibium lesson): one-time, opt-out Chrome auto-install on the first
# cold launch that fails because the browser binary is missing. Module-level so
# it fires AT MOST ONCE per daemon lifetime — a genuinely un-installable Chrome
# must not re-trigger a multi-minute `patchright install chrome` on every retry
# and every self-heal relaunch.
_chrome_install_attempted = False
_MISSING_CHROME_SIGNATURES = (
    "executable doesn't exist",
    "playwright install",
    "patchright install",
    "install chrome",
    "download new browsers",
)


async def _maybe_autoinstall_chrome(exc: BaseException) -> bool:
    """Return True (caller should retry the launch) iff a one-time Chrome
    auto-install just ran in response to a missing-executable launch error.
    Opt out with VIBATCHIUM_AUTO_INSTALL=0 (for sandboxed / offline CI)."""
    global _chrome_install_attempted
    if _chrome_install_attempted:
        return False
    if os.environ.get("VIBATCHIUM_AUTO_INSTALL", "1").lower() in ("0", "false", "no", "off"):
        return False
    msg = str(exc).lower()
    if not any(sig in msg for sig in _MISSING_CHROME_SIGNATURES):
        return False
    # Claim the one-shot BEFORE awaiting so concurrent cold starts don't each
    # spawn an install.
    _chrome_install_attempted = True
    log.warning("Chrome not installed — running one-time `patchright install "
                "chrome` (may take ~30-60s; set VIBATCHIUM_AUTO_INSTALL=0 to "
                "disable). One-shot per daemon.")
    import subprocess
    import sys
    try:
        # Bind to THIS interpreter's patchright (guaranteed importable) rather
        # than a bare `patchright` on PATH — robust under systemd's minimal PATH.
        await asyncio.to_thread(
            subprocess.run, [sys.executable, "-m", "patchright", "install", "chrome"],
            check=True, capture_output=True, timeout=600)
        log.info("Chrome installed; retrying launch.")
        return True
    except Exception as iexc:  # noqa: BLE001
        log.warning("auto-install of Chrome failed (%s) — run `vb install` "
                    "manually.", type(iexc).__name__)
        return False


# The contextvar that carries the current-call's session name through the
# async task. Set by the dispatcher before invoking a handler; read by the
# daemon's session-resolving properties.
current_session_ctx: ContextVar[str] = ContextVar(
    "vibatchium_current_session", default=DEFAULT_SESSION_NAME
)
# True only when THIS call named its session (`_session` / --session /
# VIBATCHIUM_SESSION / the MCP `session` arg). False when the dispatcher fell
# back to the persisted active-session file. The two used to be told apart by
# `name != "default"`, which reads a `vb session use X` from weeks ago as a pin.
session_explicit_ctx: ContextVar[bool] = ContextVar(
    "vibatchium_session_explicit", default=False
)


def get_max_sessions() -> int:
    """Concurrent-session cap — read at every call so it's testable."""
    try:
        return max(1, int(os.environ.get("VIBATCHIUM_MAX_SESSIONS", "8")))
    except ValueError:
        return 8


def get_max_ephemeral() -> int:
    """Off-budget one-shot lane cap (0.7.0), separate from the persistent
    VIBATCHIUM_MAX_SESSIONS budget. Read on every call so it's testable.

    Unlike get_max_sessions (min 1), this floors at 0 — setting
    VIBATCHIUM_MAX_EPHEMERAL=0 HARD-DISABLES the lane, so `vb explore` without a
    pinned session and `vb start --ephemeral` then raise SessionLimitError.
    Default 4 bounds worst-case total Chromes to MAX_SESSIONS+MAX_EPHEMERAL.
    """
    try:
        return max(0, int(os.environ.get("VIBATCHIUM_MAX_EPHEMERAL", "4")))
    except ValueError:
        return 4


def get_explore_queue_s() -> float:
    """How long an explore waits for a free one-shot slot before it is refused
    (VIBATCHIUM_EXPLORE_QUEUE_S, default 60; 0 refuses at once)."""
    try:
        return max(0.0, float(os.environ.get("VIBATCHIUM_EXPLORE_QUEUE_S", "60")))
    except ValueError:
        return 60.0


def get_explore_timeout_s() -> float:
    """How long an explore may spend on its page, once it has a session, before
    it gives up (VIBATCHIUM_EXPLORE_TIMEOUT_S, default 150; 0 = no limit).
    Shorter after a long queue or launch, to answer within the clients' 240s."""
    try:
        return max(0.0, float(os.environ.get("VIBATCHIUM_EXPLORE_TIMEOUT_S", "150")))
    except ValueError:
        return 150.0


def get_agent_session_idle_s() -> float:
    """Idle seconds before a session an agent surface started is closed
    (VIBATCHIUM_AGENT_SESSION_IDLE_S, default 1800; 0 disables). Agents often
    don't close what they open, and leaked sessions fill MAX_SESSIONS."""
    try:
        return max(0.0, float(os.environ.get("VIBATCHIUM_AGENT_SESSION_IDLE_S", "1800")))
    except ValueError:
        return 1800.0


def get_session_ram_floor_mb() -> int:
    """0.12.0: opt-in memory admission floor (MB). When > 0, create() refuses a
    NEW cold Chrome launch if /proc/meminfo MemAvailable is below it — a portable
    belt to keep a fan-out of sessions from tipping a shared box into the OOM
    killer (the real multi-tenant blast-radius hazard: one tenant's heavy Chrome
    takes down co-tenants' sessions). Default 0 = OFF (count-based admission only,
    today's behavior). Non-Linux / unreadable /proc → never blocks.

    This is the in-process, portable half. The heavier, non-racy OS ceiling — a
    cgroup around the daemon (e.g. ``systemd-run --scope -p MemoryMax=…``) — caps
    the daemon AND all its Chromes in AGGREGATE (not per-renderer; a breach
    OOM-kills inside the scope, possibly the daemon). It's the operator-level
    complement (see the README "Resource governance" note), the right tool when
    you can use it."""
    try:
        return max(0, int(os.environ.get("VIBATCHIUM_SESSION_RAM_FLOOR_MB", "0")))
    except ValueError:
        return 0


def _mem_available_mb() -> int | None:
    """Available memory (MB) from /proc/meminfo, or None if unreadable (non-Linux
    / sandboxed /proc). None means 'can't tell' → never blocks."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _ram_floor_blocked() -> int | None:
    """If the opt-in admission floor is set AND MemAvailable is below it, return
    the available MB (the caller should REFUSE the launch); else None. Used by
    BOTH create()'s cold path and schedule_prewarm() so the default
    session_new→prewarm→start workflow can't sneak a ~300MB Chrome past the floor
    (a warm-claim legitimately skips it — the RAM was already spent at prewarm)."""
    floor = get_session_ram_floor_mb()
    if floor <= 0:
        return None
    avail = _mem_available_mb()
    if avail is not None and avail < floor:
        return avail
    return None


def _profile_last_active(path: Path) -> float | None:
    """Best-effort 'last touched' epoch for a profile dir — the newest mtime
    among the dir itself and its immediate children.

    Used by `vb session prune --older-than` to skip recently-used profiles.
    A single-level scan (not a deep walk) keeps it cheap: Chrome rewrites
    lock files (SingletonLock/SingletonSocket) and top-level state on every
    launch/exit, so the newest top-level mtime tracks real use closely.
    Returns None if the path is gone or unreadable.
    """
    try:
        newest = path.stat().st_mtime
    except OSError:
        return None
    try:
        for child in path.iterdir():
            try:
                m = child.stat().st_mtime
                if m > newest:
                    newest = m
            except OSError:
                continue
    except OSError:
        pass
    return newest


def _within_profiles_dir(path: Path) -> bool:
    """True iff `path` is strictly contained in PROFILES_DIR.

    The deletion guard for ephemeral sessions: an absolute `--profile` path
    (which `session_dir` accepts as-is) must NEVER be rmtree'd just because the
    session is flagged ephemeral — otherwise `start --session x --profile
    /home/me/Documents --ephemeral` would delete an arbitrary directory on
    close. Only profile dirs that actually live under PROFILES_DIR are eligible.
    """
    try:
        rp = path.resolve()
        base = PROFILES_DIR.resolve()
    except OSError:
        return False
    return rp != base and base in rp.parents


# In the profile of a throwaway session, and of a new one that has not been started yet.
_THROWAWAY = ".vb-throwaway"


def mark_throwaway(profile_dir: Path) -> None:
    (profile_dir / _THROWAWAY).touch(mode=0o600)


def _remove_profile(profile_dir: Path) -> None:
    """rmtree. A throwaway that is left half deleted stays one, or its name would be refused."""
    marked = (profile_dir / _THROWAWAY).exists()
    try:
        shutil.rmtree(profile_dir)
    except OSError:
        if marked and profile_dir.is_dir():
            mark_throwaway(profile_dir)
        raise


def refuse_throwaway(profile_dir: Path) -> None:
    with contextlib.suppress(ValueError):       # a folder inside a profile: name the profile
        profile_dir = PROFILES_DIR / profile_dir.resolve().relative_to(PROFILES_DIR.resolve()).parts[0]
    name = shlex.quote(profile_dir.name)
    raise RuntimeError(
        f"{profile_dir.name!r} is a saved profile, and `--ephemeral` would delete it or a part "
        f"of it, logins included, when the session closes. Use another name, or start it "
        f"without --ephemeral. To delete it, run `vb session delete {name}`")


def _check_throwaway(profile_dir: Path) -> None:
    """Refuse a folder that may not be deleted when the session closes."""
    if not _within_profiles_dir(profile_dir):       # that is never deleted
        return
    folder = profile_dir.resolve()
    if (folder.parent != PROFILES_DIR.resolve()     # part of a profile
            or folder.name == DEFAULT_SESSION_NAME
            or (folder / "Default").exists() and not (folder / _THROWAWAY).exists()):       # Chrome has used it
        refuse_throwaway(profile_dir)


def _claim_profile(profile_dir: Path, *, ephemeral: bool) -> None:
    """Only a profile that began as a throwaway may be deleted when its session closes.
    One that a crash left behind has the mark and can be used again. Starting it without
    `ephemeral` makes it a saved one."""
    mark = profile_dir / _THROWAWAY
    if not ephemeral:
        mark.unlink(missing_ok=True)
    elif _within_profiles_dir(profile_dir):
        _check_throwaway(profile_dir)
        if not mark.exists():
            mark_throwaway(profile_dir)


def _no_core_dumps() -> None:
    """For this process and those it starts, Chrome included. While the system saves a dump of a
    crashed page, Chrome doesn't tell anyone about the crash: with systemd-coredump that took
    over a minute. And the dump holds what the page held, logins included. The limit is 1
    because Linux ignores 0 if it hands dumps to a program."""
    if sys.platform == "linux":
        import resource
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_CORE, (1, resource.getrlimit(resource.RLIMIT_CORE)[1]))


def _keep_logins(profile_dir: Path) -> None:
    """Have Chrome keep the cookies without an expiry date: many logins are one.

    Chrome writes them to its cookie file, but deletes them at the next start unless its
    own setting "Continue where you left off" is on. That setting also reopens the old
    tabs, so the list of those goes first. Has to run before each launch.
    """
    if not _within_profiles_dir(profile_dir):   # the user's own folder: their tabs
        return
    prefs = profile_dir / "Default" / "Preferences"
    if not prefs.exists():      # nothing to keep yet
        return
    from ..login import chrome_running
    if chrome_running(profile_dir):
        return
    try:
        doc = json.loads(prefs.read_text())
        startup, last = doc.setdefault("session", {}), doc.get("profile", {})
        crashed = last.get("exit_type") == "Crashed"
        if startup.get("restore_on_startup") != 1 or crashed:
            startup["restore_on_startup"] = 1
            if crashed:         # else a window offers to restore the tabs that are gone
                last["exit_type"] = "Normal"
            secure_write(prefs, json.dumps(doc))
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("Chrome's settings in %s can't be read, so logins without an expiry "
                    "date end with the session: %s", profile_dir, type(exc).__name__)
        return
    shutil.rmtree(prefs.parent / "Sessions", ignore_errors=True)


def _default_safety_mode() -> str:
    """Wave 7.7.1: default safety mode for new sessions (off | flag-only | wrap |
    redact), default `flag-only`. 0.19.4: delegates to `safety.default_mode()`
    so new sessions and mode-less sessions read the SAME env var
    (VIBATCHIUM_DEFAULT_SAFETY, alias VIBATCHIUM_SAFETY_MODE)."""
    from .. import safety as _safety
    return _safety.default_mode()


def get_warm_mode() -> str:
    """Wave 6.1b: warmup strategy. Returns 'eager' | 'opportunistic' | 'both' | 'off'.

    - eager: pre-start the Playwright driver at daemon init (saves ~100-150ms
      on first session_create). Negligible RAM cost.
    - opportunistic: on session_new <name>, spawn Chrome at that profile dir
      in the background so a subsequent start finds it warm. ~250 MB per
      pre-warmed session.
    - both (default): apply both. Best end-to-end latency.
    - off: do neither; pure on-demand (the pre-Wave-6 behavior).
    """
    val = os.environ.get("VIBATCHIUM_WARM", "both").lower()
    if val not in {"eager", "opportunistic", "both", "off"}:
        return "both"
    return val


@dataclass
class SessionEntry:
    """All per-session state lives here.

    What used to live on `Daemon` (session, _snapshot, _handles, _lock) moves
    onto the entry; the daemon resolves which entry to operate on via the
    `current_session_ctx` ContextVar. Handlers can keep using `d.session`,
    `d._snapshot`, etc. — those are now properties on Daemon that route to
    the active entry transparently.
    """
    name: str
    profile_dir: Path
    session: BrowserSession
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # AX snapshot cache (was Daemon._snapshot / _prev_snapshot)
    snapshot: object = None
    prev_snapshot: object = None
    # JSHandle table (was Daemon._handles / _handle_counter)
    handles: dict = field(default_factory=dict)
    handle_counter: int = 0
    # Misc per-session flags (extensible).
    # Wave 7.7.1: default safety_mode is `flag-only` — every scraped
    # content field gets `prompt_injection_risk` + `signals` metadata
    # without any content mutation. ~1ms per scraped paragraph; no
    # behavioral change for agents that don't read the metadata. To
    # disable: `vb safety set off` per session, or set the
    # VIBATCHIUM_DEFAULT_SAFETY env var.
    flags: dict = field(default_factory=lambda: {
        "safety_mode": _default_safety_mode(),
    })
    # Bookkeeping
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    # Wave 7.8: ephemeral session — when True, close() removes the profile
    # dir after Chrome teardown so one-shot work leaves no cookies/login
    # state on disk. Prevents profile-dir bloat from callers that mint a
    # fresh session name per run. The 'default' session is NEVER deleted,
    # regardless of this flag (guarded in close()).
    ephemeral: bool = False
    # 0.7.0 self-heal: how many times this session auto-recovered from a Chrome
    # renderer crash / context death (page-revive OR full relaunch), and when.
    # Surfaced via `vb status` + `vb --json session list` for operator debugging.
    recovered: int = 0
    last_recovered_at: float | None = None
    # The blank tab that took the place of a lost page, and the error to give until it has
    # a page again (see Daemon.PAGE_VERBS).
    lost: tuple | None = None
    # The input that went out unheard, and when (see Daemon._refuse_a_repeat).
    unheard: tuple | None = None
    # What this session was told will be removed (see Daemon._with_what_goes).
    told: set = field(default_factory=set)
    # 0.7.0 lease: opt-in exclusive coordination. None = unleased (fully open,
    # today's behavior). Otherwise {'owner','token','expires_at','acquired_at'}.
    # Reaped lazily — see lease_active().
    lease: dict | None = None
    # 0.16.0 idle-freeze (see daemon/freeze.py): whether this session's
    # renderer processes are currently SIGSTOPped for being parked, and the
    # (pid, starttime) pairs recorded while they are — starttime-checked so a
    # recycled pid is never signalled. The dispatcher thaws (SIGCONT + clear)
    # before running any verb; close() thaws before Chrome teardown.
    frozen: bool = False
    freeze_pids: list = field(default_factory=list)
    # 0.18.6 idle-freeze fix: count of in-flight UNLOCKED page-driving verbs
    # (wait_selector/…/explore) that need this session's renderer running but
    # don't hold entry.lock. The idle-freezer skips a session with inflight>0
    # so it can't SIGSTOP the renderer out from under an active wait. Plain int
    # — safe under single-threaded asyncio (inc/dec never straddle an await).
    inflight: int = 0
    # Ambient behaviour (daemon/ambient.py): True only while an ambient burst is
    # dispatching pointer input. The idle-freezer skips that one poll rather
    # than SIGSTOP a renderer mid-burst; ambient never stamps last_used_at, so
    # it can delay a freeze by at most one poll, never prevent it.
    ambient_busy: bool = False

    def touch(self) -> None:
        self.last_used_at = time.time()

    def page_is_lost(self) -> dict | None:
        """The error to give while the active tab is the blank one that a crash left."""
        if self.lost is None or self.session.page is not self.lost[0]:
            return None
        blank = self.session.page.url in ("", "about:blank") or self.session.page.url.startswith("chrome-error:")
        return self.lost[1] if blank else None

    # ─── 0.7.0 lease helpers (advisory, TTL-bounded) ─────────────────────
    def lease_active(self, now: float | None = None) -> dict | None:
        """Return the live lease, lazily reaping an expired one. The ONLY place
        a stale lease is cleared — called by the dispatch gates AND every
        observability read (status / session_list / lease_info) so expiry
        semantics never diverge. Idempotent; takes no lock."""
        if self.lease is None:
            return None
        if _lease.is_expired(self.lease, now):
            log.info("lease expired session=%s owner=%s", self.name,
                     self.lease.get("owner"))
            self.lease = None
            return None
        return self.lease

    def lease_grant(self, owner: str, ttl_s, *, presented=None) -> dict:
        """Grant, renew, or steal the lease.

        A genuine same-holder RENEWAL (the caller presents the active token)
        keeps the existing token + original acquired_at; only expires_at slides
        forward. A STEAL (active lease, non-matching token) ROTATES the token —
        so the prior holder is revoked and never learns the new secret. A fresh
        grant on an unleased session mints a new token."""
        now = time.time()
        ttl = _lease.clamp_ttl(ttl_s)
        active = self.lease_active(now)
        renewal = active is not None and _lease._token_eq(presented, active["token"])
        token = active["token"] if renewal else _lease.mint_token()
        acquired = active["acquired_at"] if renewal else now
        self.lease = {"owner": owner or "anonymous", "token": token,
                      "acquired_at": acquired, "expires_at": now + ttl}
        return dict(self.lease)

    def lease_clear(self) -> None:
        self.lease = None


class SessionLimitError(RuntimeError):
    """Raised when VIBATCHIUM_MAX_SESSIONS would be exceeded."""


def _end_with_its_pipe(pw: Playwright) -> None:
    """Patchright closes its connection only when the driver's process has ended, not when its pipe
    is closed. A driver that hangs in between would block every command, and keep the profiles."""
    transport = pw.stop.__self__._client._transport

    def end(_):
        with contextlib.suppress(ProcessLookupError):
            transport._proc.kill()
    transport.on_error_future.add_done_callback(end)


def _driver_lost(pw: Playwright) -> bool:
    """True once the driver subprocess is gone. Its connection never comes back,
    so every launch on this handle would fail until the daemon restarted.
    Patchright has no public check for this."""
    return pw._impl_obj._connection._closed_error is not None


class SessionRegistry:
    """Holds all live sessions; serializes registry mutations with `mutate_lock`.

    Per-session locks live ON the entry (`entry.lock`) so concurrent operations
    on DIFFERENT sessions don't block each other — `vb --session A click @e1`
    and `vb --session B fill @e2 hello` run truly in parallel.

    The `mutate_lock` only serializes session create/close/delete events. While a Chrome starts it
    is free (starting.py).
    """

    def __init__(self) -> None:
        self._entries: dict[str, SessionEntry] = {}
        self.mutate_lock = _starting.OwnedLock()
        # The sessions whose Chrome isn't there yet, in the order in which they came. The lock is
        # free meanwhile. Each has its name, its profile and its place in the limits.
        self._starting: dict[str, _starting.Starting] = {}
        # Those whose Chrome is being started again after a crash. The session has its name and its
        # profile until somebody closes it: then its note goes to the others.
        self._relaunches: dict[str, _starting.Starting] = {}
        self._ending = False
        # Launches that nobody waits for, until they are cleared away.
        self._leftovers: dict[asyncio.Task, _starting.Starting] = {}
        # Wave 5: one Playwright driver subprocess shared across all sessions.
        # Spawned lazily on the first create/attach OR eagerly at daemon init
        # if VIBATCHIUM_WARM in {eager,both}. Per-session driver subprocess would
        # saturate fds on long-running daemons with frequent session churn.
        self._pw: Playwright | None = None
        self._pw_lock = asyncio.Lock()
        # Wave 6.1b: opportunistic per-session pre-warm.
        # Map name → (BrowserSession, task) of Chromes spawned via session_new
        # in the background. start() pops from here if the warm session matches.
        self._warm_sessions: dict[str, BrowserSession] = {}
        self._warm_tasks: dict[str, asyncio.Task] = {}
        self._warm_notes: dict[str, _starting.Starting] = {}
        # 0.7.0 ephemeral lane: monotonic counter for minting unique transient
        # session names (`_ex-<pid>-<seq>`). Single-process daemon → a plain
        # increment is race-free.
        self._ephemeral_seq = 0
        # Pinned explores on one session name run one at a time (see
        # explore_turn). name → [lock, holders+waiters]; an entry is dropped
        # when its count reaches 0, so per-URL session names don't pile up.
        self._explore_locks: dict[str, list] = {}

    async def _ensure_pw(self) -> Playwright:
        # The lock: the daemon listens before warmup finishes, so the first
        # request used to race it and leave a second driver running.
        async with self._pw_lock:
            if self._pw is not None and _driver_lost(self._pw):
                log.warning("shared Playwright driver lost, starting a new one")
                self._pw = None
            if self._pw is None:
                _no_core_dumps()
                try:
                    self._pw = await asyncio.wait_for(async_playwright().start(), DRIVER_S)
                except TimeoutError:
                    raise TimeoutError(f"the browser driver didn't start within {DRIVER_S:g}s. Try again; if it goes on, "
                                       f"the computer may be overloaded") from None
                _end_with_its_pipe(self._pw)
                _driver_guard.check()
                log.info("started shared Playwright driver")
            return self._pw

    async def _maybe_stop_pw(self) -> None:
        """Stop the shared Playwright driver when no sessions are running.

        BOUNDED: `pw.stop()` talks to the driver subprocess over a pipe and has
        no timeout of its own, so a wedged driver would park this coroutine
        forever — and `Daemon.shutdown()` awaits it, which means the whole
        daemon could never exit. Ten seconds then give up and drop the handle;
        an orphaned driver process is a far smaller problem than a daemon that
        cannot be shut down.
        """
        if (self._pw is not None and not self._entries and not self._warm_sessions and not self._starting
                and not self._leftovers):
            try:
                await asyncio.wait_for(self._pw.stop(), timeout=10)
            except TimeoutError:
                log.warning("shared Playwright driver did not stop within 10s "
                            "— dropping the handle and continuing")
            except Exception:  # noqa: BLE001
                pass
            self._pw = None
            log.info("stopped shared Playwright driver (no sessions)")

    def is_idle(self) -> bool:
        """0.9.1: True when the daemon holds NO live sessions, NO warm-pooled
        sessions, and NO in-flight warm tasks — i.e. it's a candidate for the
        idle reaper. A daemon with any session (incl. attach-mode sessions)
        is never idle, so the reaper can't touch a working daemon."""
        # An in-flight create()/close()/delete() holds mutate_lock and may not
        # have written _entries yet (Chrome still launching) — a cold start would
        # otherwise look idle and get reaped mid-launch. Never report idle then.
        if self.mutate_lock.locked():
            return False
        if self._entries or self._warm_sessions or self._starting:
            return False
        return not any(not t.done() for t in self._warm_tasks.values())

    # ─── Wave 6.1b: warmup ──────────────────────────────────────────────

    async def warmup(self) -> None:
        """Eager Playwright driver pre-start. Called from daemon.run() at
        startup if VIBATCHIUM_WARM ∈ {eager, both}. Fast — ~150ms — and
        non-blocking by virtue of being awaited once before serving traffic."""
        mode = get_warm_mode()
        if mode in {"eager", "both"}:
            await self._ensure_pw()
            log.info("pre-warmed Playwright driver (VIBATCHIUM_WARM=%s)", mode)

    def schedule_prewarm(self, name: str, profile_dir: Path,
                          headless: bool = False) -> None:
        """Wave 6.1b opportunistic: spawn a Chrome at `profile_dir` in the
        background so a subsequent create(name=...) finds it warm.

        Cheap to call — returns immediately, work happens in a background task.
        Idempotent: re-scheduling for the same name is a no-op while a prior
        warm is in-flight or already done.
        """
        if get_warm_mode() not in {"opportunistic", "both"}:
            return
        if name in self._warm_sessions:
            return  # already warm
        if name in self._warm_tasks and not self._warm_tasks[name].done():
            return  # already in-flight
        if name in self._entries or self.in_use(profile_dir):
            return  # already running for real, maybe under another name
        # Wave 7 fix: warm pre-spawns must count toward VIBATCHIUM_MAX_SESSIONS
        # (each one is a real Chrome holding ~200-400 MB). The cap is enforced
        # in create() but opportunistic prewarms previously slipped past it.
        cap = get_max_sessions()
        in_flight = sum(1 for t in self._warm_tasks.values() if not t.done())
        # Prewarms are persistent named sessions — count only the persistent
        # budget (ephemeral one-shot sessions are never pre-warmed).
        if self.count_persistent() + len(self._warm_sessions) + in_flight >= cap:
            log.debug("skipping prewarm of %s — at VIBATCHIUM_MAX_SESSIONS=%d",
                      name, cap)
            return
        # 0.12.0: honor the opt-in memory admission floor here too — a prewarm is
        # a real ~300MB Chrome, and the default workflow (session_new prewarm →
        # warm-claim start) would otherwise launch it with no floor check.
        if _ram_floor_blocked() is not None:
            log.debug("skipping prewarm of %s — below VIBATCHIUM_SESSION_RAM_FLOOR_MB",
                      name)
            return

        note = self._warm_notes[name] = _starting.Starting(name, False, profile_dir)

        async def _do_prewarm():
            try:
                pw = await self._ensure_pw()
                from . import backends as _backends
                # Prewarm the binary a claim would want (browser.json / the
                # env default), or create()'s guard throws the warm Chrome away.
                from ..browser_binary import resolve_browser_binary
                binary, _src = resolve_browser_binary(profile_dir, name=name)
                bin_kw = {"executable_path": binary} if binary else {}
                _keep_logins(profile_dir)
                sess = await _starting.launch(
                    _backends.launch("patchright", profile_dir, headless=headless, pw=pw, **bin_kw),
                    note, _backends.close)
                # Only stash if still unclaimed (might race with real create)
                if name not in self._entries and name not in self._warm_sessions and not note.closed:
                    self._warm_sessions[name] = sess
                    log.info("pre-warmed session name=%s profile=%s", name, profile_dir)
                else:
                    # Lost the race; discard
                    await self._end_browser(name, profile_dir, sess)
            except Exception as exc:  # noqa: BLE001
                log.debug("prewarm %s failed: %s", name, exc)
                if note.leftover is not None:       # until then the profile isn't free
                    await asyncio.wait({note.leftover})
            finally:
                self._warm_notes.pop(name, None)

        self._warm_tasks[name] = asyncio.create_task(_do_prewarm())

    async def cancel_prewarm(self, name: str) -> bool:
        """Cancel an in-flight prewarm AND/OR discard an already-warm Chrome
        for this name. Called by session_delete so we don't leak a warm Chrome
        whose profile dir was just removed."""
        cancelled = False
        task = self._warm_tasks.get(name)
        if task is not None and not task.done():
            # It stays in the list until then: a start waits for it. Let the launch finish and close that Chrome, or end it if it takes long. Cancelling it
            # halfway leaves a Chrome that nobody knows, with the profile open.
            self._warm_notes[name].close(grace_s=5)
            await asyncio.wait({task}, timeout=20)
            cancelled = True
        if task is not None and task.done() and self._warm_tasks.get(name) is task:
            del self._warm_tasks[name]
        sess = self._warm_sessions.pop(name, None)
        if sess is not None:
            await self._end_browser(name, sess.profile_dir, sess)
            cancelled = True
        return cancelled

    # ─── lookups ─────────────────────────────────────────────────────────

    def get(self, name: str) -> SessionEntry | None:
        entry = self._entries.get(name)
        if entry is not None:
            entry.touch()
        return entry

    def peek(self, name: str) -> SessionEntry | None:
        """Lookup WITHOUT stamping activity — for maintenance loops (the
        0.16.0 idle-freezer) whose periodic reads must not reset the very
        idleness they're measuring. Verb dispatch uses get()."""
        return self._entries.get(name)

    def used_by_a_job(self, name: str) -> None:
        """From now on a sign-in check leaves this session's Chrome open."""
        entry = self._entries.get(name)
        if entry is not None:
            entry.flags.pop("started_by_check", None)

    def has(self, name: str) -> bool:
        return name in self._entries

    def starting(self, name: str) -> _starting.Starting | None:
        return self._starting.get(name)

    def refuse_if_starting(self, name: str) -> None:
        note = self._starting.get(name)
        if note is not None and (note.closed or note.error is not None):
            what = "the connection" if note.attaches else "the browser"
            raise RuntimeError(f"{what} of session {name!r}, which didn't get to start, is still ending. Try again in "
                               f"some seconds")
        if note is not None:
            raise RuntimeError(f"session {name!r} is just starting, for another command. Wait for that, or close it: "
                               f"`vb session close {shlex.quote(name)}`")

    def no_session(self, name: str) -> str:
        """The error for a command that needs one."""
        if name in self._starting:
            return f"session {name!r} is just starting, for another command. Try again when that has its answer"
        suffix = f" --session {name}" if name != DEFAULT_SESSION_NAME else ""
        return f"no session {name!r} — start one with `go` and a URL, or `vb start{suffix}`"

    def list_running(self) -> list[str]:
        return sorted(self._entries.keys())

    # ─── 0.7.0 cap relief: two-budget accounting ─────────────────────────
    def count_persistent(self) -> int:
        """Sessions that count against VIBATCHIUM_MAX_SESSIONS: running, or just starting."""
        return sum(1 for e in self._counted() if not e.ephemeral)

    def count_ephemeral(self) -> int:
        """Off-budget one-shot sessions, running or just starting (count against MAX_EPHEMERAL)."""
        return sum(1 for e in self._counted() if e.ephemeral)

    def _counted(self) -> list:
        return [*self._entries.values(), *(n for n in self._starting.values() if n.leftover is None)]

    def budgets(self) -> dict:
        """Both budgets + current usage — surfaced in status / session_list."""
        return {
            "persistent": {"used": self.count_persistent(), "cap": get_max_sessions()},
            "ephemeral": {"used": self.count_ephemeral(), "cap": get_max_ephemeral()},
        }

    def mint_ephemeral_name(self) -> str:
        """A unique transient session name (`_ex-<pid>-<seq>`). The leading
        underscore is DELIBERATE: validate_name rejects it, so a minted name can
        never collide with a user-created session — yet session_dir/start/close
        don't validate, so it works end-to-end internally. The pid keeps it
        distinct across daemon restarts sharing PROFILES_DIR; the seq within one
        daemon. Single-process → the increment is race-free."""
        self._ephemeral_seq += 1
        return f"_ex-{os.getpid()}-{self._ephemeral_seq}"

    @contextlib.asynccontextmanager
    async def explore_turn(self, name: str):
        """Serializes pinned explores on `name`. A pinned explore is
        go → text → stop on a SHARED page and explore is an unlocked verb, so
        two at once interleave: B's goto lands between A's goto and A's text
        (A gets B's page) and A's stop closes the browser under B. Only
        explore-vs-explore — other verbs on the session don't take this."""
        slot = self._explore_locks.setdefault(name, [asyncio.Lock(), 0])
        slot[1] += 1
        try:
            async with slot[0]:
                yield
        finally:
            slot[1] -= 1
            if slot[1] == 0:
                self._explore_locks.pop(name, None)

    def warming_names(self) -> set[str]:
        """Names with a parked or in-flight pre-warm Chrome, or one that is just starting. These are
        NOT in `_entries` yet hold a live OS lock on their profile dir, so housekeeping
        (lock removal / profile pruning) must treat them as 'in use' alongside
        `list_running()`."""
        names = set(self._warm_sessions) | set(self._starting)
        names |= {n for n, t in self._warm_tasks.items() if not t.done()}
        return names

    def in_use(self, profile_dir: Path) -> bool:
        """May nobody delete anything in this folder now? Ask right before you do, while you hold
        `mutate_lock`: every start puts up its note under it. True also for a session that has only its
        name from the folder, and for a Chrome that isn't this daemon's, such as a `vb show` window."""
        from ..login import chrome_running
        name = profile_dir.name
        return (name in self._entries or name in self.warming_names() or self.user_of(profile_dir) is not None
                or chrome_running(profile_dir))

    def user_of(self, folder: Path, among=None) -> str | None:
        """The session of this daemon that has the profile in this folder open or is about to, whatever
        the session is called and however its start wrote the folder. The one place that knows. ``among``:
        `_folders()`, for whoever asks for many folders at once."""
        here = f"{folder.resolve()}/"

        def same(other: Path) -> bool:      # or one is in the other
            there = f"{other}/"
            return here.startswith(there) or there.startswith(here)
        return next((name for name, other in (self._folders() if among is None else among) if same(other)), None)

    def _folders(self, ahead: bool = True):
        """Each session with its folder. After `attach` the browser has a folder of its own, somewhere else.
        ``ahead``: also the browsers that were started ahead, for sessions that nobody has opened yet."""
        for name, entry in self._entries.items():
            if entry.session.mode != "attach":
                yield name, entry.profile_dir.resolve()
        for note in (*self._starting.values(), *self._leftovers.values()):
            if not note.attaches:
                yield note.name, note.folder
        if not ahead:
            return
        for note in self._warm_notes.values():
            yield note.name, note.folder
        for name, warm in self._warm_sessions.items():
            if folder := getattr(warm, "profile_dir", None):
                yield name, Path(folder).resolve()

    def _refuse_if_used(self, folder: Path, but: str | None = None) -> None:
        """By a session. A browser started ahead is none: `_send_away_warm` makes room."""
        user = self.user_of(folder, self._folders(ahead=False))
        if user is None or user == but:
            return
        note = self._starting.get(user)
        if user not in self._entries and (note is None or note.closed or note.leftover is not None):
            raise RuntimeError(f"the profile {folder.name!r} is in use: the browser of session {user!r} is still ending. "
                               f"Try again in some seconds")
        raise RuntimeError(f"the profile {folder.name!r} is in use by session {user!r}{', which is just starting' if note else ''}. "
                           f"Close that first: `vb session close {shlex.quote(user)}`")

    def refuse_while_starting(self, folder: Path) -> None:
        """Before a setting is written there: the start may have read a part of them."""
        user = self.user_of(folder)
        if user in self._starting:
            self.refuse_if_starting(user)

    async def _send_away_warm(self, profile: Path) -> None:
        """Browsers that nobody has asked for yet, under whatever name."""
        here = profile.resolve()
        for name in {*self._warm_sessions, *self._warm_tasks}:
            has = self._warm_sessions.get(name) or self._warm_notes.get(name)
            if (folder := getattr(has, "profile_dir", None)) and Path(folder).resolve() == here:
                await self.cancel_prewarm(name)

    def list_all(self) -> list[dict]:
        """List every on-disk session plus its running state.

        Returns rows of `{"name", "running", "profile_dir", "url", "title", "mode"}`.
        Profiles that have never been started appear with `running: false`.
        """
        running = set(self._entries.keys())
        on_disk = set(list_session_names())
        names = sorted(running | on_disk | set(self._starting))
        folders, ahead = list(self._folders(ahead=False)), self._warm_notes or self._warm_sessions
        out = []
        for name in names:
            entry = self._entries.get(name)
            row = {
                "name": name,
                "running": entry is not None,
                "profile_dir": str(session_dir(name)) if name in on_disk else None,
            }
            if name in self._starting:
                row["starting"] = True
            if name in on_disk:
                # Epoch of last on-disk activity — lets `session prune
                # --older-than` skip recently-used profiles. None if unreadable.
                row["last_active"] = _profile_last_active(PROFILES_DIR / name)
                # Under another name. `session prune` leaves it out.
                user = self.user_of(PROFILES_DIR / name, folders) if folders else None
                if user not in (None, name):
                    row["in_use_by"] = user
                elif user is None and ahead and self.user_of(PROFILES_DIR / name) is not None:
                    row["prewarmed"] = True
            if entry is not None:
                row["mode"] = entry.session.mode
                try:
                    row["url"] = entry.session.page.url
                except Exception:  # noqa: BLE001
                    row["url"] = None
                try:
                    row["pages"] = len(entry.session.context.pages)
                except Exception:  # noqa: BLE001
                    row["pages"] = None
                # 0.7.0: additive observability keys (self-heal + cap relief +
                # lease). All optional — pre-existing consumers ignore extras.
                row["ephemeral"] = entry.ephemeral
                row["recovered"] = entry.recovered
                row["last_recovered_at"] = entry.last_recovered_at
                row["lease"] = _lease.lease_public(entry.lease_active())
            out.append(row)
        return out

    # ─── lifecycle ───────────────────────────────────────────────────────

    async def create(
        self,
        name: str,
        *,
        profile_dir: Path | None = None,
        headless: bool = False,
        backend: str = "patchright",
        ephemeral: bool = False,
    ) -> SessionEntry:
        """Launch Chrome for a new session. `mutate_lock` is taken for it, if the caller doesn't hold
        it, and is free while Chrome starts.

        Args:
          name: session identifier (also used as profile dir basename when
                profile_dir is None).
          profile_dir: explicit user-data-dir; defaults to PROFILES_DIR/<name>.
          headless: run without a visible window — the default for daemon/agent
                paths (a background daemon owns no display). The UA *string* is
                de-Headless'd automatically (browser.coherent_headless_ua, via a
                browser-wide --user-agent flag that also covers SharedWorkers),
                so the `HeadlessChrome` leak is closed on every context. The
                Sec-CH-UA client hints don't leak in new-headless mode (already
                report `Google Chrome`). Residual headless tells (SwiftShader
                WebGL, 800x600 screen, 0px scrollbar) remain — headed clears those.
          backend: 'patchright' (default), 'nodriver', or 'auto'.
                   nodriver requires `pip install vibatchium[nodriver]` and
                   uses its hardened launch flags + Patchright connect_over_cdp.
          ephemeral: delete the profile dir when this session closes (one-shot
                   work that should leave no state on disk). Never deletes the
                   'default' profile.

        Raises:
          SessionLimitError if VIBATCHIUM_MAX_SESSIONS would be exceeded.
          RuntimeError if a session with this name is already running or starting, or if it was
          closed while it started.
        """
        async with self.mutate_lock.held():
            pdir = profile_dir if profile_dir is not None else session_path(name)
            self.check_start(name, pdir, ephemeral)
            note = _starting.Starting(name, ephemeral, pdir)

            async def bring() -> SessionEntry:
                await note.wait_for_a_place(self._starting)
                return await self._start(note, headless=headless, backend=backend)
            entry = await self._bring_up(note, bring)
        log.info("session created name=%s profile=%s mode=%s backend=%s",
                 name, pdir, entry.session.mode, backend)
        return entry

    async def _bring_up(self, note: _starting.Starting, bring) -> SessionEntry:
        """`await bring()` gives the session, and may take long: `mutate_lock`, which this task holds,
        is free meanwhile. Then register it, if nobody has closed it by then."""
        self._starting[note.name] = note
        entry = None
        try:
            async with self.mutate_lock.given_back():
                entry = await bring()
            note.stop_if_closed()
            self._entries[note.name] = entry
        except BaseException as exc:
            note.error = str(exc) or type(exc).__name__
            if entry is not None:
                note.leftover = asyncio.ensure_future(self._shut(note.name, entry))
            raise
        finally:
            self._over_when_gone(note)
        return entry

    def _over_when_gone(self, note: _starting.Starting) -> None:
        if note.leftover is not None:
            self._keep_leftover(note)
        if note.leftover is None or note.attaches:      # a late connection holds no profile
            self._over(note)
        else:
            note.leftover.add_done_callback(lambda _: self._over(note))

    def _keep_leftover(self, note: _starting.Starting) -> None:
        self._leftovers[note.leftover] = note
        note.leftover.add_done_callback(lambda task: self._leftovers.pop(task, None))

    def _over(self, note: _starting.Starting) -> None:
        """The session is there, or nothing is left of it."""
        for notes in (self._starting, self._relaunches):
            if notes.get(note.name) is note:
                del notes[note.name]
        if note.leftover is not None and note.leftover.done():
            self._leftovers.pop(note.leftover, None)
        note.over.set()
        if note.error is not None and note.ephemeral and note.name not in self._entries and (
                note.profile_dir / _THROWAWAY).exists() and not (note.profile_dir / "proxy.json").exists():
            # Not with a proxy: the next try would go out without it, and show the real address.
            self._remove_throwaway(note.name, note.profile_dir)

    def _remove_throwaway(self, name: str, folder: Path) -> None:
        """The profile of an ephemeral session that has ended. Without an `await` between the questions
        and the deed."""
        if not _within_profiles_dir(folder):
            # Ephemeral means "throw away the managed profile", never "rmtree an arbitrary directory":
            # `--profile` can be any folder.
            log.warning("ephemeral session %s: profile %s is outside PROFILES_DIR — not deleting", name, folder)
            return
        if (user := self.user_of(folder)) is not None:
            log.warning("ephemeral session %s: its profile stays, session %s has it now", name, user)
            return
        from ..login import chrome_inside
        if (inner := chrome_inside(folder)) is not None:
            log.warning("ephemeral session %s: its profile stays, a Chrome has %s in it open", name, inner)
            return
        try:
            if folder.exists():
                _remove_profile(folder)
                log.info("ephemeral profile deleted name=%s profile=%s", name, folder)
        except Exception as exc:  # noqa: BLE001
            log.warning("ephemeral cleanup failed for %s: %s", name, exc)
        # 0.18.13: and its cache twin, also if the profile itself is still there.
        drop_cache_mirror(folder)

    async def end_starts(self) -> None:
        """The daemon ends: no Chrome that is just starting may stay behind, and none starts any more."""
        self._ending = True
        notes = [*self._starting.values(), *self._relaunches.values()]
        for note in notes:
            note.close(grace_s=3)
        waits = [asyncio.ensure_future(note.over.wait()) for note in notes]
        waits += [task for task, note in self._leftovers.items() if not note.attaches]
        if waits:
            await asyncio.wait(waits, timeout=20)

    def check_start(self, name: str, pdir: Path, ephemeral: bool) -> None:
        """Raise if there can't be another session of this name, on this profile, or at all. Writes nothing,
        and whoever starts one asks this before writing anything."""
        self._check_free(name, ephemeral)
        self._refuse_if_used(pdir, but=name)
        if ephemeral:
            _check_throwaway(pdir)
        if name not in self._warm_sessions and name not in self._warm_tasks:       # see _start
            self._check_memory(name)

    def check_launch(self, name: str, pdir: Path, backend: str, binary: str | None) -> None:
        """Raise if it is certain that the launch would: the launch asks the same again. Writes nothing.
        ``binary``: what the start saves first, "" if it takes the saved one away, None if that stays."""
        there = next(p for p in (pdir, *pdir.parents) if os.path.lexists(p))
        if not there.is_dir() or not os.access(there, os.W_OK | os.X_OK):
            raise RuntimeError(f"{pdir} can't be a profile: {there} is no folder, or vb can't write there")
        self._saved_proxy(name, pdir)
        from . import backends as _backends
        from ..browser_binary import resolve_browser_binary
        path, source = resolve_browser_binary(pdir, name=name, **({} if binary is None else {"pinned": binary or None}))
        _backends.check_binary(backend, path, source)
        if backend == "nodriver":
            _backends.nodriver_library()

    def _check_memory(self, name: str) -> None:
        """0.12.0: the memory admission floor. Opt-in; default 0 = no-op. Raised as SessionLimitError so
        callers that degrade on a full cap (e.g. `vb research`) treat it the same way."""
        blocked = _ram_floor_blocked()
        if blocked is not None:
            log.warning("session refused name=%s reason=ram-floor "
                        "available_mb=%s floor_mb=%s", name, blocked,
                        get_session_ram_floor_mb())
            raise SessionLimitError(
                f"memory admission floor: only {blocked}MB available, a new "
                f"session needs >= {get_session_ram_floor_mb()}MB "
                f"(VIBATCHIUM_SESSION_RAM_FLOOR_MB). Close a session or "
                f"wait for memory to free up."
            )

    def _check_free(self, name: str, ephemeral: bool) -> None:
        if self._ending:
            raise RuntimeError("vb's daemon is shutting down")
        self.refuse_if_starting(name)
        if name in self._entries:
            raise RuntimeError(
                f"session {name!r} already running — "
                f"use `vb --session {name} stop` first"
            )
        # 0.7.0: two independent budgets. Ephemeral one-shot sessions never
        # compete with persistent/production sessions for slots.
        # 0.18.13: LOG the refusal, don't only raise it. A cap hit is a resource
        # event the operator needs in the daemon log — but the exception only
        # ever reached the calling process, and callers routinely swallow it and
        # fall back to their own raw Chrome, which no vb metric can see. That
        # failure mode went unnoticed in practice precisely because the
        # advice below (use the off-budget lane) was written to a stderr nobody
        # read. WARNING, because a refusal always means work was dropped.
        if ephemeral:
            ecap = get_max_ephemeral()
            used = self.count_ephemeral()
            if ecap <= 0 or used >= ecap:
                log.warning("session refused name=%s reason=ephemeral-cap "
                            "cap=%d running=%d", name, ecap, used)
                raise SessionLimitError(
                    f"VIBATCHIUM_MAX_EPHEMERAL={ecap} reached "
                    f"({used} one-shot sessions running). These auto-close on "
                    f"completion; wait for one to finish or raise the cap."
                )
        else:
            cap = get_max_sessions()
            used = self.count_persistent()
            if used >= cap:
                log.warning("session refused name=%s reason=session-cap "
                            "cap=%d running=%d", name, cap, used)
                raise SessionLimitError(
                    f"VIBATCHIUM_MAX_SESSIONS={cap} reached "
                    f"({used} persistent sessions running). Close one with "
                    f"`session_close` (`vb session close <name>`), raise the cap, or run one-shot "
                    f"work via `vb explore` (off-budget ephemeral lane)."
                )

    async def _start(self, note: _starting.Starting, *, headless: bool, backend: str) -> SessionEntry:
        """The part of `create` that takes long. Without `mutate_lock`: the note keeps others away."""
        name, pdir, ephemeral = note.name, note.profile_dir, note.ephemeral
        pdir.mkdir(parents=True, exist_ok=True)
        _claim_profile(pdir, ephemeral=ephemeral)
        # Per-session proxy (proxy.json) + geo (geo.json). Loaded here so the
        # warm-claim guard can refuse a pre-warm that was launched WITHOUT these
        # overrides; passed through to _launch_for on the cold path to avoid a
        # second disk read. _launch_for re-loads from disk when called WITHOUT
        # them (the relaunch/self-heal path), so a mid-life `vb proxy set` is
        # honored on recovery.
        proxy_cfg, geo_cfg, gpu_on, gpu_node = self._load_session_overrides(name, pdir)
        # 0.19.3: the device-scale posture (display.json) resolves the same way —
        # read here for the warm-claim guard, then handed to _launch_for so the
        # cold path doesn't re-read it. Kept out of _load_session_overrides's tuple
        # because it needs none of that helper's cross-config coherence logic (it's
        # a plain disk read with no proxy→geo-style inference).
        from ..display import resolve_display
        display_cfg = resolve_display(pdir, name=name)
        # The browser executable, for the same warm-claim guard: a prewarm is
        # only claimable if it launched the binary this request would.
        from ..browser_binary import resolve_browser_binary
        want_binary, _ = resolve_browser_binary(pdir, name=name)
        # 0.20.0: a persona launch adds screen/window switches the prewarm never
        # had, so it must never claim one (same rule as scale/gpu).
        from ..persona import load_session_persona
        persona_cfg = load_session_persona(pdir)
        # Wave 6.1b: prefer a pre-warmed session if one is available for this
        # name AND the requested config matches (backend, headless, no proxy,
        # no geo, no gpu, no scale). Proxy-/geo-/gpu-/scale-configured sessions
        # always launch fresh because the warm session was launched without those
        # overrides.
        #
        # If a prewarm is in-flight (task started but not done), await it
        # first — both that task and a fresh launch would race for the
        # OS-level user-data-dir lock.
        task = self._warm_tasks.pop(name, None)
        while task is not None and not task.done():     # it has a limit of its own
            if note.closed:
                self._warm_notes[name].close()
            await asyncio.wait({task}, timeout=0.25)
        note.stop_if_closed()
        warm = self._warm_sessions.pop(name, None)
        await self._send_away_warm(pdir)        # that of another name
        fits = (warm is not None and backend == "patchright"
                and warm.profile_dir == pdir and warm.headless == headless
                and proxy_cfg is None and geo_cfg is None
                and not gpu_on  # prewarm never launches with GPU, so gpu_on=True → cold
                and display_cfg is None  # ...nor with a device-scale pin
                and getattr(warm, "browser_binary", None) == want_binary
                and persona_cfg is None)  # ...nor with a persona
        try:
            silent = fits and not await self._answers(warm)
        except asyncio.CancelledError:
            self._warm_sessions[name] = warm        # nobody else knows it now
            raise
        if fits and not silent:
            sess = warm
            log.info("session %s claimed pre-warmed Chrome", name)
        else:
            if warm is not None:
                # Pre-warm doesn't match request, or stands still — close it to free RAM
                await self._end_browser(name, warm.profile_dir, warm, patience_s=1 if silent else None)
            # Gate a genuinely ADDITIVE cold launch only (warm is None), and again: it may
            # have waited for its place. A mismatched warm closed just above is
            # swapped for a fresh Chrome ⇒ net RAM-neutral, so don't refuse it on
            # a floor re-read that hasn't seen the just-freed RSS yet.
            if warm is None:
                self._check_memory(name)
            # display_cfg is deliberately NOT passed through: _launch_for resolves
            # it from disk on every path, so there is no caller that can hand it a
            # stale posture, and the cost is one stat+read of a ~20-byte file next
            # to spawning a Chrome. (Keeping it out of the signature also means the
            # relaunch/self-heal path and this one are literally the same code.)
            sess = await self._launch_for(name, profile_dir=pdir,
                                          headless=headless, backend=backend,
                                          proxy_cfg=proxy_cfg, geo_cfg=geo_cfg,
                                          gpu_on=gpu_on, gpu_node=gpu_node)
        sess.flags = getattr(sess, "flags", {}) if hasattr(sess, "flags") else {}
        entry = SessionEntry(name=name, profile_dir=pdir, session=sess,
                             ephemeral=ephemeral)
        # Stash backend choice on the entry so observability tools and the
        # status handler can report which stealth stack is in use per session.
        entry.flags["backend"] = backend
        return entry

    @staticmethod
    def _saved_proxy(name: str, profile_dir: Path) -> tuple[str | None, dict | None]:
        """Its address, and what the browser gets."""
        from ..proxy import load_session_proxy, parse
        try:
            url = load_session_proxy(profile_dir)
            return url, parse(url) if url else None
        except ValueError as exc:    # going on would show the real address
            raise RuntimeError(
                f"session {name!r} has a saved proxy that can't be used ({exc}). Set it "
                f"again with `vb proxy set`, or remove it with `vb proxy clear`") from None

    def _load_session_overrides(self, name: str, profile_dir: Path):
        """Resolve the persisted per-session proxy (proxy.json) + geo (geo.json) +
        gpu (gpu.json/env, host-gated) for a profile dir. Returns
        ``(proxy_cfg, geo_cfg, gpu_on)`` — proxy_cfg/geo_cfg may be None; gpu_on is a
        bool.

        Returns ``(proxy_cfg, geo_cfg, gpu_on, gpu_node)``. Shared by create() (warm-
        claim guard + cold launch) and _launch_for's relaunch path so resolution + the
        proxy-without-geo coherence warning live in ONE place — and so the self-heal
        relaunch RE-READS gpu.json (incl the de-twin node), carrying the GPU posture
        forward on crash recovery (persist-never-re-derive).
        """
        proxy_url, proxy_cfg = self._saved_proxy(name, profile_dir)
        from ..geo import country_from_proxy_url, load_session_geo, resolve_geo
        geo_cfg = load_session_geo(profile_dir)
        if proxy_cfg is not None and geo_cfg is None:
            # Host-TZ vs exit-IP mismatch is a loud tell, and it used to fire
            # BY DEFAULT for anyone who set a proxy and forgot `vb geo set` —
            # we had every piece (COUNTRY_TZ, the adapters' country= param,
            # Emulation.setTimezoneOverride) and joined them with a warning.
            # Infer the timezone from the proxy's exit country instead. An
            # explicit geo.json still wins: this only runs when there is none.
            cc = country_from_proxy_url(proxy_url) if proxy_url else None
            if cc:
                try:
                    geo_cfg = resolve_geo(country=cc)
                    log.info(
                        "session %s: inferred timezone %s from the proxy's "
                        "country=%s (no explicit geo override set)",
                        name, geo_cfg.get("timezone_id"), cc)
                except Exception as exc:  # noqa: BLE001
                    log.warning("session %s: could not infer geo from proxy "
                                "country=%s: %s", name, cc, type(exc).__name__)
            if geo_cfg is None:
                # No country in the URL — inferring would need a network
                # geolocation lookup at launch, so keep telling the operator.
                log.warning(
                    "session %s has a proxy but no geo override — the host "
                    "timezone may not match the proxy's IP (a bot tell). "
                    "Set `vb geo set --country <cc>` to cohere.", name)
        from ..gpu import load_session_gpu, resolve_gpu, resolve_gpu_node
        gpu_on = resolve_gpu(profile_dir, name=name)
        gpu_node = resolve_gpu_node(profile_dir, name=name) if gpu_on else None
        # 0.20.0: a persona supplies a balanced render node to a GPU-on session
        # that pins none itself. An explicit gpu.json node always wins (including
        # one that degraded to the default because it's unavailable here).
        if gpu_on and gpu_node is None and not (load_session_gpu(profile_dir)
                                                or {}).get("node"):
            from ..persona import resolve_persona_gpu_node
            gpu_node = resolve_persona_gpu_node(profile_dir, name=name)
        return proxy_cfg, geo_cfg, gpu_on, gpu_node

    async def _launch_for(self, name: str, *, profile_dir: Path,
                          headless: bool, backend: str,
                          proxy_cfg=_UNSET, geo_cfg=_UNSET, gpu_on=_UNSET,
                          gpu_node=_UNSET,
                          allow_install: bool = True) -> BrowserSession:
        """Cold-launch a Chrome for a session with NO warm-claim — the single
        launch seam shared by create()'s cold path and relaunch().

        When proxy_cfg/geo_cfg/gpu_on are omitted (the relaunch/self-heal path) they
        are RE-READ from disk so a mid-life `vb proxy set` / `vb geo set` / `vb gpu
        set` is honored on recovery — this is what carries the GPU posture forward
        through a renderer-crash relaunch (otherwise it would silently revert to
        SwiftShader). create() passes its already-loaded cfgs through to avoid a
        redundant read.

        The 0.19.3 device-scale posture is ALWAYS read here rather than passed in:
        it needs the same self-heal guarantee (a crashed 2x capture session that
        came back at 1x would silently halve every subsequent screenshot) and has
        no caller that could usefully override it, so making it unconditional is
        strictly safer than one more optional cfg to forget.
        """
        pw = await self._ensure_pw()
        from . import backends as _backends
        if (proxy_cfg is _UNSET or geo_cfg is _UNSET or gpu_on is _UNSET
                or gpu_node is _UNSET):
            (proxy_cfg, geo_cfg, gpu_on,
             gpu_node) = self._load_session_overrides(name, profile_dir)
        from ..display import resolve_display
        display_cfg = resolve_display(profile_dir, name=name)
        # The browser executable (browser.json → VIBATCHIUM_BROWSER_BINARY →
        # channel Chrome) is re-read here on every path for the same reason as
        # the scale: a self-heal relaunch must come back on the SAME binary, not
        # quietly on channel Chrome. Raises on an unusable pin — see
        # browser_binary.py for why that fails instead of degrading.
        from ..browser_binary import resolve_browser_binary
        binary, binary_source = resolve_browser_binary(profile_dir, name=name)
        bin_kw = ({"executable_path": binary, "executable_source": binary_source}
                  if binary else {})
        # 0.20.0: the persona is read here unconditionally, exactly like the
        # display posture, so a self-heal relaunch keeps the same screen. Passed
        # only when set: a default launch keeps the pre-0.20 keyword set.
        from ..persona import resolve_persona
        persona_cfg = resolve_persona(profile_dir, name=name)
        extra = {"persona": persona_cfg} if persona_cfg else {}
        bin_kw.update(extra)

        note = self._starting.get(name) or self._relaunches.get(name) or _starting.Starting(name, False, profile_dir)

        async def _do_launch():
            # A relaunch that took too long is still being cleared away, and that would end this one too.
            if before := [t for t, n in self._leftovers.items() if n.profile_dir == profile_dir]:
                await asyncio.wait(before, timeout=25)
            note.stop_if_closed()
            _keep_logins(profile_dir)
            try:
                return await _starting.launch(_backends.launch(
                    backend, profile_dir, headless=headless, pw=pw, proxy=proxy_cfg,
                    timezone_id=(geo_cfg or {}).get("timezone_id"), gpu=bool(gpu_on),
                    gpu_node=gpu_node,
                    device_scale_factor=(display_cfg or {}).get("scale"), **bin_kw), note, _backends.close)
            finally:
                if note.leftover is not None:
                    self._keep_leftover(note)

        try:
            return await _do_launch()
        except Exception as exc:  # noqa: BLE001
            # Chrome's own words are a page long, and don't say who has it.
            from .. import login
            if "ProcessSingleton" in str(exc) and (taken := login.who_has_open(profile_dir)):
                raise RuntimeError(taken) from exc
            # 0.8.0: a missing Chrome binary is the #1 onboarding failure. Try a
            # one-time auto-install, then retry the launch exactly once. Any
            # other launch error (or a second failure) propagates unchanged.
            # NOT on the self-heal relaunch path (allow_install=False): that runs
            # under a wait_for(30) that would always cancel the ~minutes install
            # and burn the one-shot flag — and a missing binary mid-life is not a
            # cold-start onboarding case anyway. Nor with a caller-chosen binary:
            # installing channel Chrome can't fix a launch that doesn't use it.
            if (not allow_install or binary
                    or not await _maybe_autoinstall_chrome(exc)):
                if "patchright install chrome" in str(exc):    # not on the user's PATH
                    raise RuntimeError("Google Chrome is not installed. Run `vb install` "
                                       "in a terminal.") from exc
                raise
            note.began = time.monotonic()       # the installation can take minutes
            return await _do_launch()

    async def relaunch(self, name: str) -> SessionEntry:
        """Tear down a dead/crashed Chrome and cold-launch a fresh one for the
        SAME session, preserving the SessionEntry identity (so a held entry.lock,
        entry.flags, lease, and recovered counter survive — only entry.session
        is swapped).

        Lock-ordering contract: the CALLER must hold entry.lock; relaunch must
        NOT take registry.mutate_lock (create()/close() take mutate_lock and
        never entry.lock — keeping the two orderings disjoint avoids deadlock).
        """
        entry = self._entries.get(name)
        if entry is None:
            raise RuntimeError(f"cannot relaunch unknown session {name!r}")
        if self._ending:
            raise RuntimeError("vb's daemon is shutting down")
        old = entry.session
        if old.mode == "attach":
            # We don't own a foreign Chrome — tearing it down would kill the
            # user's real browser. Degrade to a clear, actionable error.
            raise RuntimeError(
                f"attach session {name!r} lost its browser — re-attach with "
                f"`vb attach` (auto-relaunch only applies to launched sessions)")
        note = self._relaunches[name] = _starting.Starting(name, entry.ephemeral, entry.profile_dir)
        note.placed = True
        try:
            return await self._relaunch(name, entry, note)
        except BaseException as exc:
            note.error = str(exc) or type(exc).__name__
            raise
        finally:
            self._over_when_gone(note)

    async def _relaunch(self, name: str, entry: SessionEntry, note: _starting.Starting) -> SessionEntry:
        old = entry.session
        from . import file_chooser as _file_chooser
        # A pending `upload --next` arm can't survive the browser it was bound
        # to: settle it with the reason now (before teardown reports a plain
        # "page closed"), and hand the state to the new session below so
        # `upload_status` there says why.
        _file_chooser.abandon(old, "the browser was relaunched (self-heal) "
                                   "before a chooser opened; re-arm")
        # Best-effort teardown; bound it so a hung close on a zombie-locked
        # profile dir can't wedge the session worse than the original crash.
        await self._end_browser(name, entry.profile_dir, old)
        sess = await asyncio.wait_for(
            self._launch_for(name, profile_dir=entry.profile_dir,
                             headless=old.headless,
                             backend=entry.flags.get("backend", "patchright"),
                             allow_install=False),  # see _launch_for: no install under wait_for(30)
            timeout=30)
        # A concurrent session_close/session_delete (mutate_lock — disjoint from
        # the entry.lock we hold) may have popped this entry during the
        # multi-second launch above. Adopting sess into an orphaned entry would
        # leak an untracked Chrome that keeps the profile SingletonLock for the
        # daemon's lifetime (close_all/shutdown only iterate _entries). `close`
        # tells our note, which ends a launch that takes long. Re-check
        # ownership; if lost, tear the fresh Chrome down and surface a clean
        # error rather than orphan it. (No cross-lock acquisition — invariant
        # preserved.)
        if self._entries.get(name) is not entry or note.closed:
            await self._end_browser(name, entry.profile_dir, sess)
            raise RuntimeError(
                f"session {name!r} was closed during self-heal relaunch; "
                f"re-start it")
        sess.flags = getattr(sess, "flags", {}) if hasattr(sess, "flags") else {}
        sess.file_chooser = old.file_chooser
        if getattr(old, "downloads_armed", False):
            arm_downloads(sess)
        if sess.noticed is not None and old.noticed is not None:
            sess.noticed.take_over(old.noticed)
        entry.session = sess
        # A `mouse down` held on the dead browser is not held on the new one:
        # drop the flag, or ambient would refuse to move for the session's life.
        entry.flags.pop("_buttons_down", None)
        # 0.16.0: drop idle-freeze state — the recorded renderers died with the
        # old context (lift() would starttime-skip them anyway, but a relaunched
        # session must never START in a half-frozen bookkeeping state).
        entry.freeze_pids.clear()
        entry.frozen = False
        # Drop stale handles/snapshot — their execution contexts died with the
        # old renderer.
        await self._drop_handles(entry)
        entry.handle_counter = 0
        entry.snapshot = None
        entry.prev_snapshot = None
        entry.recovered += 1
        entry.last_recovered_at = time.time()
        entry.touch()
        log.warning("self-heal: RELAUNCHED session %s (recovered=%d) "
                    "headless=%s backend=%s", name, entry.recovered,
                    old.headless, entry.flags.get("backend", "patchright"))
        return entry

    async def attach(self, name: str, cdp_url: str) -> SessionEntry:
        """Register a session by attaching to an existing Chrome over CDP.

        The profile_dir is recorded as the session-name path even though
        Chrome's actual profile lives wherever the foreign process pointed
        `--user-data-dir`. We don't try to sync — `attach` is for manual-login
        flows where the user already controls the profile location.
        """
        async with self.mutate_lock.held():
            self._check_free(name, False)
            note = _starting.Starting(name, False, session_dir(name), attaches=True)

            async def bring() -> SessionEntry:
                from . import backends as _backends
                pw = await self._ensure_pw()
                sess = await _starting.launch(attach_session(cdp_url, pw=pw), note, _backends.close)
                return SessionEntry(name=name, profile_dir=session_dir(name), session=sess)
            entry = await self._bring_up(note, bring)
        # 0.6.11: geo is a cold-launch (`start`) override applied at
        # launch_persistent_context time. Attach connects to an already-running
        # Chrome whose timezone is its own real one (coherent with its real IP);
        # forcing an override here could BREAK that coherence. So we don't apply
        # it — but we don't silently ignore a configured geo either: warn.
        from ..geo import load_session_geo
        if load_session_geo(session_dir(name)):
            log.warning("session %s has a geo timezone override but is ATTACHing "
                        "to an existing Chrome — geo applies only to cold-launch "
                        "(`start`); the attached browser keeps its own timezone.",
                        name)
        # 0.13.0: same as geo — GPU WebGL is a cold-launch flag injection; an
        # attached Chrome keeps its own renderer. Don't silently ignore a configured
        # gpu.json — warn.
        from ..gpu import load_session_gpu
        _gpu = load_session_gpu(session_dir(name))
        if _gpu and _gpu.get("on"):
            log.warning("session %s has GPU WebGL configured but is ATTACHing to an "
                        "existing Chrome — GPU applies only to cold-launch (`start`); "
                        "the attached browser keeps its own WebGL renderer.", name)
        # 0.19.3: and the same for a device-scale pin — deviceScaleFactor is a
        # context-CREATION option, and attach connects to a context we didn't
        # create. The attached browser keeps its own devicePixelRatio (which, on a
        # real headful Chrome, is the honest one anyway). Warn rather than let a
        # configured session hand back captures at an unexpected scale.
        from ..display import load_session_display
        _disp = load_session_display(session_dir(name))
        if _disp:
            log.warning("session %s has scale %sx configured but is ATTACHing to an "
                        "existing Chrome — scale applies only to cold-launch "
                        "(`start`); the attached browser keeps its own "
                        "devicePixelRatio.", name, _disp["scale"])
        # 0.20.0: a persona is launch switches too; the attached browser has its
        # own real screen and window (which is the coherent answer there).
        from ..persona import load_session_persona
        if load_session_persona(session_dir(name)):
            log.warning("session %s has a persona configured but is ATTACHing to "
                        "an existing Chrome — persona applies only to cold-launch "
                        "(`start`); the attached browser keeps its real screen.",
                        name)
        log.info("session attached name=%s to=%s", name, site_of(cdp_url))
        return entry

    async def close(self, name: str) -> bool:
        """Stop Chrome for a session; profile dir is preserved on disk
        (unless the session was started `ephemeral`, in which case the dir is
        removed after teardown — see Wave 7.8 below; 'default' is never removed).

        Returns True if the session was running, or its browser started ahead, and is now closed.
        Idempotent — closing an absent session returns False without error.

        Wave 7.7.3: when VIBATCHIUM_WARM_RECYCLE=1, also re-prewarm this
        session's profile in the background after teardown so a
        subsequent `start` with the same name finds it warm. Helps the
        "sequential sessions under the same name" workflow (competitor
        scan / batch processing) where the same profile gets repeatedly
        opened-and-closed. Default OFF (costs RAM for sessions you may
        not reopen).
        """
        entry = self._entries.pop(name, None)
        if entry is None:
            if (note := self._starting.get(name)) is None:
                async with self._others_go_on():
                    return await self.cancel_prewarm(name)      # one that was started ahead, if there is one
            log.info("session %s closed while its browser is starting", name)
            note.close()        # whoever starts it sees to the rest
            return True
        if (note := self._relaunches.get(name)) is not None:
            note.close()
            self._starting[name] = note
        async with self._others_go_on():
            await self._shut(name, entry)
        return True

    def _others_go_on(self):
        """A browser that stands still takes some seconds to end. Nobody else needs to wait for that."""
        return self.mutate_lock.given_back() if self.mutate_lock.mine() else contextlib.nullcontext()

    @staticmethod
    async def _answers(sess: BrowserSession) -> bool:
        """It may have stood still since it was started ahead."""
        try:
            await bounded(sess.page.evaluate("1"), "the browser started ahead", 3)
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("the browser that was started ahead doesn't answer (%s), so another one is started", exc)
            return False

    async def _end_browser(self, name: str, folder: Path, sess: BrowserSession,
                           patience_s: float | None = None) -> None:
        """Close a browser that no session has any more. One that stands still never answers that, so after
        `patience_s`, or `CLOSE_S`, it is ended. Until it is gone its folder is in use."""
        note = _starting.Starting(name, False, folder, attaches=sess.mode == "attach")
        note.leftover = asyncio.ensure_future(self._close_or_kill(name, folder, sess, patience_s or CLOSE_S))
        self._keep_leftover(note)
        await asyncio.wait({note.leftover})

    @staticmethod
    async def _close_or_kill(name: str, folder: Path, sess: BrowserSession, patience_s: float) -> None:
        from .. import login
        from . import backends as _backends
        try:
            await bounded(_backends.close(sess), "closing the browser", patience_s)
        except Exception as exc:  # noqa: BLE001
            log.warning("close_session(%s) failed: %s", name, exc)
            # A timed-out close leaves Chrome ALIVE holding the profile's
            # ProcessSingleton lock, and the next launch on that profile is
            # then refused outright — the failure looks like a launch bug in a
            # later, unrelated run. Log-and-move-on was how orphans accumulated.
            # `_kill_singleton_owner` never signals a pid it cannot confirm is
            # Chrome from /proc, so a recycled pid is never at risk. If this session's
            # browser is gone, another daemon can have the profile open: that one stays.
            # After `attach` the browser is the user's, and whoever holds the profile of
            # this name is another one, such as an open `vb login` window.
            if sess.mode == "launch":
                with contextlib.suppress(Exception):    # best-effort backstop only
                    # In a thread: it waits up to 3 s for the browser to go by itself.
                    if await asyncio.to_thread(login._kill_singleton_owner, folder,
                                               only_if=login.from_this_daemon):
                        log.warning("close_session(%s): killed the Chrome still holding %s", name, folder)

    @staticmethod
    async def _drop_handles(entry: SessionEntry) -> None:
        """Best-effort, and a browser that stands still answers none of them."""
        handles = [asyncio.ensure_future(h.dispose()) for h in entry.handles.values()]
        entry.handles.clear()
        for h in handles:
            h.add_done_callback(lambda t: t.cancelled() or t.exception())
        if handles:
            await asyncio.wait(handles, timeout=2)

    async def _shut(self, name: str, entry: SessionEntry) -> None:
        """End the browser of a session that isn't registered any more."""
        profile_dir = entry.profile_dir
        # 0.16.0: thaw a frozen session before teardown — SIGKILL works on a
        # stopped process, but Chrome's graceful shutdown IPC would stall
        # waiting on a SIGSTOPped renderer until the force-kill timeout.
        from . import freeze as _freeze
        await _freeze.lift(entry)
        await self._drop_handles(entry)
        await self._end_browser(name, profile_dir, entry.session)
        log.info("session closed name=%s", name)
        # Wave 7.8: ephemeral session — remove the profile dir now that Chrome
        # is down so one-shot work leaves nothing on disk. The 'default'
        # profile is never deleted. We return early so an ephemeral session is
        # never warm-recycled (there'd be no dir left to reopen).
        if entry.ephemeral and name != DEFAULT_SESSION_NAME:
            # Cancel any in-flight/parked prewarm BEFORE deleting so it can't
            # race us and re-create the dir (delete_profile_dir awaits the same
            # cancel for the same reason).
            if name in self._warm_tasks or name in self._warm_sessions:
                await self.cancel_prewarm(name)
            self._remove_throwaway(name, profile_dir)
            return
        # Wave 7.7.3 warm recycle
        recycle = os.environ.get("VIBATCHIUM_WARM_RECYCLE", "0").lower() in (
            "1", "true", "yes", "on"
        )
        if recycle and get_warm_mode() in {"opportunistic", "both"}:
            try:
                # 0.6.11: recycle at the daemon default posture (honors
                # VIBATCHIUM_DEFAULT_HEADED) instead of hardcoding headless, so
                # a headed-default daemon's recycled warms are claimable. Lazy
                # import: handlers imports registry, so module-level would cycle.
                from .handlers import resolve_headless
                self.schedule_prewarm(name, profile_dir,
                                      headless=resolve_headless({}))
                log.info("warm-recycle scheduled for name=%s", name)
            except Exception as exc:  # noqa: BLE001
                log.warning("warm-recycle schedule failed for %s: %s",
                             name, exc)

    async def close_all(self) -> int:
        """Stop every running session. Returns the count closed.

        Also discards any pre-warmed sessions and tears down the shared
        Playwright driver when nothing is left.
        """
        names = [*self._entries, *(n.name for n in self._starting.values() if not n.closed)]
        n = 0
        for name in names:
            if await self.close(name):
                n += 1
        # Wave 6.1b: drain pre-warms too. Union the two dicts — a completed
        # prewarm lives in BOTH _warm_sessions and _warm_tasks, so concatenating
        # lists would cancel it twice (harmless but wasteful/confusing).
        for name in set(self._warm_sessions) | set(self._warm_tasks):
            await self.cancel_prewarm(name)
        await self._maybe_stop_pw()
        return n

    async def delete_profile_dir(self, name: str) -> bool:
        """Remove the on-disk profile dir. Refuses to delete a running session
        or the special 'default' name. Cancels any in-flight pre-warm so we
        don't leak a Chrome whose profile dir was just removed."""
        if name == DEFAULT_SESSION_NAME:
            raise ValueError("cannot delete the 'default' profile")
        async with self.mutate_lock.held():
            self.refuse_if_starting(name)
            if name in self._entries:
                raise RuntimeError(
                    f"session {name!r} is running — close it first"
                )
            pdir = PROFILES_DIR / name
            # 0.6.11: AWAIT the cancel before rmtree. The old fire-and-forget
            # `create_task` raced the rmtree below — if a prewarm was mid-launch
            # (Chrome writing into the profile dir), rmtree could delete files out
            # from under it, leaving a corrupt/failed Chrome or an orphaned process.
            # Awaiting drains/cancels the in-flight launch first. Others needn't wait for that: one that
            # stands still takes some seconds. `_delete_profile` asks who has the folder afterwards.
            async with self.mutate_lock.given_back():
                await self._send_away_warm(pdir)
            return self._delete_profile(name, pdir)

    def _delete_profile(self, name: str, pdir: Path) -> bool:
        """Without an `await` between the questions and the deed."""
        from ..login import chrome_inside, chrome_running
        self._refuse_if_used(pdir)
        if self.user_of(pdir) is not None:
            raise RuntimeError(f"the browser that was started ahead on the profile {name!r} is still ending. Try again in "
                               f"some seconds")
        if chrome_running(pdir):    # a `vb show` window, or another daemon
            raise RuntimeError(
                f"the profile {name!r} is open in a Chrome that this daemon didn't start, "
                f"for example a `vb show` window. Close that first")
        if (inner := chrome_inside(pdir)) is not None:
            raise RuntimeError(f"the folder {inner!r} in the profile {name!r} is open in a Chrome that this daemon didn't "
                               f"start. Close that first")
        # Defence in depth for the rmtree below. Callers are supposed to hand us
        # a validated bare name, but a single gap upstream turns this into
        # arbitrary directory deletion — `PROFILES_DIR / "../../x"` resolves
        # clean out of the profile store. `close()` has always guarded its own
        # ephemeral rmtree this way; this one was relying on its callers.
        if not _within_profiles_dir(pdir):
            raise ValueError(
                f"refusing to delete {name!r}: resolves outside PROFILES_DIR")
        if not pdir.exists():
            # The profile is gone but its cache twin may not be — that is the
            # exact shape legacy residue takes, so returning early here would
            # make the twin permanently unreachable. Report on the profile as
            # before; sweep the cache regardless.
            return drop_cache_mirror(pdir)
        _remove_profile(pdir)
        # 0.18.13: take the XDG cache twin with it. Sessions launched before
        # --disk-cache-dir was pinned left their cache at
        # $XDG_CACHE_HOME/vibatchium/profiles/<name>, which this function used
        # to walk straight past. Chrome also creates the mirror root even when
        # the cache is pinned elsewhere, so post-fix profiles leave an empty
        # skeleton there — cheap, but it accumulates one entry per session.
        drop_cache_mirror(pdir)
        log.info("profile dir deleted name=%s", name)
        return True

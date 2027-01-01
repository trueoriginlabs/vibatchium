"""0.16.0 idle-freeze: a parked session must not burn the box.

A page of ours is never "hidden", not even in a tab behind another one, so Chrome
never slows it down, and a session parked on a page with
WebGL / CSS animations / rAF loops renders at full speed forever. Under
software GL (SwiftShader) that pegs multiple CPU cores per parked session —
seen twice on a shared machine, both times with a THREE.js background costing
4+ cores while nobody was driving the session.

The fix lives daemon-side so no caller has to remember a flag: a session that
hasn't served a verb for VIBATCHIUM_IDLE_FREEZE_AFTER seconds gets its
RENDERER processes SIGSTOPped; the next verb SIGCONTs them — under the same
per-session lock — before running, so an actively-driven session is never
frozen. Kernel-level stop is the ONLY mechanism that measurably works
(2026-07-15 probes on chromium-1217):

  rAF/JS burn   156 t/4s → CDP setScriptExecutionDisabled 1, SIGSTOP 0
  CSS-anim burn 198 t/4s → setScriptExecutionDisabled 190,
                            Page.setWebLifecycleState frozen 206, SIGSTOP 0
  Emulation.setCPUThrottlingRate(10) made it WORSE (27% → 105% of a core:
  the suspend/resume machinery burns more than the page).

Only renderers are stopped — the browser process, GPU process, and CDP stay
live, so registry ops, `vb status`, and self-heal keep working; a stopped
renderer submits no frames, so GPU-process burn stops with it. Renderers are
found by /proc cmdline (`--type=renderer` + `--user-data-dir=<profile>`, both
matched as WHOLE ARGUMENTS — see `_cmdline_args`, which has to cope with
Chrome rewriting its children's process titles) among the descendants of this
daemon, and recorded as (pid, starttime) pairs so a recycled pid is never
signalled.
SIGKILL (teardown) works on stopped processes, but close() still thaws first
so Chrome's graceful shutdown IPC isn't left waiting on a stopped child.

Eligibility (`eligible`): launched sessions only (attach-mode can be a human's
real browser — and its renderers may not carry our profile dir anyway),
headless only (a headed window may be human-driven with zero daemon traffic —
e.g. a manual login), patchright backend only (posture parity with the other
maintenance paths).

Knobs:
  VIBATCHIUM_IDLE_FREEZE        default on; 0/false/no/off disables
  VIBATCHIUM_IDLE_FREEZE_AFTER  idle seconds before freezing (default 90;
                                clamped to >=5)
"""
from __future__ import annotations

import logging
import os
import signal

log = logging.getLogger("vibatchium.daemon")

DEFAULT_AFTER = 90.0


def freeze_enabled() -> bool:
    return os.environ.get("VIBATCHIUM_IDLE_FREEZE", "1").lower() not in (
        "0", "false", "no", "off")


def freeze_after() -> float:
    """Idle seconds before a session's renderers are frozen."""
    raw = os.environ.get("VIBATCHIUM_IDLE_FREEZE_AFTER", "")
    if raw.strip() == "":
        return DEFAULT_AFTER
    try:
        after = float(raw)
    except ValueError:
        log.warning("idle-freeze: bad VIBATCHIUM_IDLE_FREEZE_AFTER=%r — "
                    "using default %s", raw, DEFAULT_AFTER)
        return DEFAULT_AFTER
    return max(after, 5.0)


def eligible(entry) -> bool:
    """Whether this session may ever be idle-frozen. See module docstring."""
    sess = entry.session
    if sess is None or getattr(sess, "mode", None) != "launch":
        return False
    if not getattr(sess, "headless", False):
        return False
    if entry.flags.get("backend", "patchright") != "patchright":
        return False
    return True


def _starttime(pid: int) -> int | None:
    """Kernel starttime of `pid` (clock ticks since boot) — the pid-reuse
    guard: a recycled pid has a different starttime. None if gone."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _cmdline_args(raw: str) -> list[str]:
    """The arguments in a raw /proc/<pid>/cmdline, whichever shape it is in.

    The kernel exposes NUL-separated argv — but Chrome REWRITES its child
    process titles, and the rewritten title is a single space-joined string.
    Both shapes therefore occur inside one Chrome process tree: the browser
    process keeps real NUL-separated argv, while its renderer / gpu-process /
    utility / zygote children each present one blob. Splitting only on NUL
    yields a one-element list for exactly the processes we care about, so
    every whole-argument test against it fails.

    Returning the arguments of either shape lets callers match a WHOLE
    argument instead of a substring. A profile path containing a space is not
    matchable this way and yields no result — deliberately fail-safe (see
    `_find_renderers`: freezing nothing beats freezing the wrong renderer).
    """
    args = [a for a in raw.split("\0") if a]
    if len(args) == 1:
        args = args[0].split(" ")
    return args


def _ours(pid: int) -> bool:
    """Whether `pid` descends from this daemon: it starts the driver, that the
    browser, and that its zygotes, which start the renderers. If a process on
    the way up has ended, the answer is no."""
    me = os.getpid()
    for _ in range(64):     # a pid that is given anew meanwhile could make a ring
        if pid == me:
            return True
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            return False
        if pid <= 1:
            return False
    return False


def _find_renderers(profile_dir: str) -> list[int]:
    """Renderer pids of the Chrome serving `profile_dir`. Chrome propagates
    --user-data-dir onto its renderer processes, so the pair
    (`--type=renderer`, `--user-data-dir=<profile>`) identifies them — but only
    when both are matched as WHOLE arguments (see `_cmdline_args`).

    A substring match against the joined cmdline is not session-exact: a
    profile whose path is a prefix of another's (`…/profiles/work` vs
    `…/profiles/work-2`) matches it. Empty result = fail-safe (nothing gets
    frozen).

    Only those that descend from this daemon (see `_ours`). The profile alone
    doesn't say whose they are: if the browser of a session has ended, the
    session is still there, and another daemon can open the same profile. Its
    pages may be at work."""
    pids = []
    want = f"--user-data-dir={profile_dir}"
    for ent in os.listdir("/proc"):
        if not ent.isdigit():
            continue
        try:
            with open(f"/proc/{ent}/cmdline") as f:
                args = _cmdline_args(f.read())
        except OSError:
            continue
        if "--type=renderer" in args and want in args and _ours(int(ent)):
            pids.append(int(ent))
    return pids


def _signal_checked(pid: int, starttime: int, sig: int) -> bool:
    """Send `sig` to `pid` iff its starttime still matches (not recycled)."""
    if _starttime(pid) != starttime:
        return False
    try:
        os.kill(pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


async def apply(entry) -> int:
    """SIGSTOP every not-yet-frozen renderer of the session. Returns the
    number newly stopped (0 = already fully covered / none found). Re-invoked
    each poll while the session stays idle. One that it stopped and that isn't
    the session's any more goes on. Caller holds ``entry.lock``."""
    found = _find_renderers(str(entry.profile_dir))
    for pid, st in entry.freeze_pids:
        if pid not in found:
            _signal_checked(pid, st, signal.SIGCONT)
    entry.freeze_pids[:] = [(pid, st) for pid, st in entry.freeze_pids if pid in found]
    have = {pid for pid, _ in entry.freeze_pids}
    fresh = 0
    for pid in found:
        if pid in have:
            continue
        st = _starttime(pid)
        if st is None:
            continue
        if not _signal_checked(pid, st, signal.SIGSTOP):
            continue
        entry.freeze_pids.append((pid, st))
        fresh += 1
    entry.frozen = bool(entry.freeze_pids)
    return fresh


async def lift(entry) -> None:
    """Thaw: SIGCONT every recorded renderer (starttime-checked, so a recycled
    pid is never signalled), then clear state. Never raises. Caller holds
    ``entry.lock``."""
    if not entry.freeze_pids and not entry.frozen:
        return
    for pid, st in entry.freeze_pids:
        _signal_checked(pid, st, signal.SIGCONT)
    entry.freeze_pids.clear()
    entry.frozen = False
    log.info("idle-freeze: thawed session=%s", entry.name)

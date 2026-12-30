"""A Chrome that hangs while it starts blocks only itself.

The registry's lock is free while a Chrome starts. Meanwhile a note stands for the session
(SessionRegistry.starting), so that nobody else takes its name, its profile or its place. A launch
is never cancelled: the driver would go on with it, and leave a Chrome that nobody knows."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys
import time
from pathlib import Path

from . import caller as _caller
from .settle import bounded

log = logging.getLogger("vibatchium.starting")

AT_A_TIME = 2
LAUNCH_S = 90.0         # the driver's own limit is 180 s, but clients leave after 120
PLACE_S = 70.0          # for the wait for a place; what is left of 100 s is for the launch
GRACE_S = 10.0          # for a Chrome that isn't wanted any more, to come up and be closed in order
PROBE_FOR = "--vb-probe-for="       # marks the throwaway browser that is only asked for its user agent


class OwnedLock(asyncio.Lock):
    """An asyncio.Lock that knows the task that holds it."""

    _owner: asyncio.Task | None = None

    async def acquire(self) -> bool:
        await super().acquire()
        self._owner = asyncio.current_task()
        return True

    def release(self) -> None:
        self._owner = None
        super().release()

    def mine(self) -> bool:
        return self.locked() and self._owner is asyncio.current_task()

    @contextlib.asynccontextmanager
    async def held(self):
        """Hold it in here, also if this task holds it already."""
        if self.mine():
            yield
        else:
            async with self:
                yield

    @contextlib.asynccontextmanager
    async def given_back(self):
        """Free in here. Whatever happens, this task holds it again afterwards: its caller releases
        it, and would otherwise release that of somebody else."""
        self.release()
        try:
            yield
        finally:
            cancelled = None
            while not self.mine():
                try:
                    await self.acquire()
                except asyncio.CancelledError as exc:
                    cancelled = exc
            if cancelled is not None:
                raise cancelled


class Starting:
    """The note for a session whose Chrome isn't there yet. ``attaches``: that is somebody else's, and
    vb starts and ends none."""

    def __init__(self, name: str, ephemeral: bool, profile_dir, *, attaches: bool = False) -> None:
        self.name, self.ephemeral, self.profile_dir, self.attaches = name, ephemeral, profile_dir, attaches
        self.folder = Path(profile_dir).resolve()       # what SessionRegistry.user_of compares
        self.began = time.monotonic()
        self.placed = False                     # one of the AT_A_TIME
        self.give_up_at: float | None = None    # somebody has closed the session meanwhile
        self.error: str | None = None           # why there is no session
        self.over = asyncio.Event()
        self.leftover: asyncio.Task | None = None

    def close(self, grace_s: float = GRACE_S) -> None:
        at = time.monotonic() + (0 if self.attaches else grace_s)       # nothing of vb's has to end there
        self.give_up_at = min(at, self.give_up_at or at)

    @property
    def closed(self) -> bool:
        return self.give_up_at is not None

    def stop_if_closed(self) -> None:
        if self.closed:
            raise RuntimeError(f"session {self.name!r} was closed while " + (
                "vb was connecting to the browser" if self.attaches else "its browser was starting"))

    async def wait_for_a_place(self, notes: dict) -> None:
        """At most AT_A_TIME of these start at once, in the order in which they came."""
        while True:
            waiting = [n for n in notes.values() if not n.placed and not n.attaches]
            if sum(n.placed for n in notes.values()) < AT_A_TIME and waiting[0] is self:
                self.placed = True
                return
            self.stop_if_closed()
            _caller.stop_if_gone("waiting for other browsers to start")
            if time.monotonic() - self.began > PLACE_S:
                raise TimeoutError(f"{AT_A_TIME} other browsers have been starting for {PLACE_S:g}s, and more don't "
                                   f"start at once. Try again")
            await asyncio.sleep(0.1)

    @property
    def limit_s(self) -> float:
        """For the launch: less if it had to wait before, so that the answer comes while its caller
        is still there."""
        return max(15.0, min(LAUNCH_S, self.began + PLACE_S + 30 - time.monotonic()))


async def launch(call, note: Starting, pw, close):
    """Await `call`, which starts a Chrome. After the limit, or a moment after somebody closed the
    session, this gives up, and `note.leftover` sees to it that no Chrome stays. ``close(session)``."""
    task = asyncio.ensure_future(call)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    limit_s = note.limit_s
    end = time.monotonic() + limit_s
    try:
        while not task.done():
            left = min(end, note.give_up_at or end) - time.monotonic()
            if left <= 0:
                break
            await asyncio.wait({task}, timeout=min(0.25, left))
    except asyncio.CancelledError:
        note.leftover = asyncio.ensure_future(_clear_away(task, note, pw, close))
        raise
    if task.done():
        return task.result()
    note.leftover = asyncio.ensure_future(_clear_away(task, note, pw, close))
    note.stop_if_closed()
    if note.attaches:
        raise TimeoutError(f"the browser that {note.name!r} should attach to hasn't answered within {limit_s:g}s")
    raise TimeoutError(f"the browser for session {note.name!r} didn't start within {limit_s:g}s, so vb ended it. Other "
                       f"sessions aren't affected. Try again; if it goes on, the computer may be overloaded, or the "
                       f"browser is broken")


async def _clear_away(task: asyncio.Task, note: Starting, pw, close) -> None:
    """End the Chrome of a launch that nobody waits for, or close it if it came after all."""
    while not task.done():
        if not note.attaches:
            end_launched(pw, f"--user-data-dir={note.profile_dir}", f"{PROBE_FOR}{note.profile_dir}")
        await asyncio.wait({task}, timeout=0.5)
    if not task.cancelled() and task.exception() is None:
        with contextlib.suppress(Exception):
            await bounded(close(task.result()), "closing the browser", 15)


def end_launched(pw, *marks: str) -> None:
    """End the browsers that this driver has started with one of these arguments. The driver does it
    itself too, but only 30 s after a launch has failed, and not at all if it is killed before. Without
    /proc that has to do."""
    for pid in _launched(pw, marks):
        log.warning("ending a browser that didn't start (pid %s)", pid)
        with contextlib.suppress(OSError):
            # Each has a process group of its own, with its helpers.
            (os.killpg if os.getpgid(pid) == pid else os.kill)(pid, signal.SIGKILL)


def _launched(pw, marks: tuple[str, ...]) -> list[int]:
    try:
        driver = pw.stop.__self__._client._transport._proc.pid
    except AttributeError:
        return []
    if not sys.platform.startswith("linux"):
        return []
    from .freeze import _cmdline_args
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError, IndexError, ValueError):
            with open(f"/proc/{pid}/stat") as f:
                parent = int(f.read().rpartition(")")[2].split()[1])
            if parent == driver:
                with open(f"/proc/{pid}/cmdline") as f:
                    if set(marks) & set(_cmdline_args(f.read())):
                        found.append(int(pid))
    return found

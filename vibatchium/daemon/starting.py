"""A Chrome that hangs while it starts blocks only itself.

The registry's lock is free while a Chrome starts. Meanwhile a note stands for the session
(SessionRegistry.starting), so that nobody else takes its name, its profile or its place. A launch
is never cancelled: the driver would go on with it, and leave a Chrome that nobody knows."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import secrets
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
ENDED_S = 2.0           # the driver mostly says at once that a browser has ended, and why
UNSEEN_S = 20.0         # a browser that hasn't shown up by then came and went between two looks, or never began


class Marked:
    """One browser that vb starts, with a number of its own on its command line. By that its process is
    told from every other, also from the next Chrome on the same profile. Without /proc none is seen.

    The number begins with the process of this daemon and when that began: `login.owner_of` reads them."""

    def __init__(self, kind: str) -> None:
        from .freeze import _starttime
        me = os.getpid()
        self.arg = f"--vb-{kind}={me}-{_starttime(me) or 0}-{secrets.token_hex(8)}"
        self.seen = False
        self._pids: set[int] = set()        # each leads a process group of its own, with its helpers
        self._gone_since: float | None = None
        self._asked: float | None = None

    def asked(self) -> str:
        """The driver is about to start it. Gives the argument."""
        self._asked = time.monotonic()
        return self.arg

    def gone_for(self) -> float:
        """The seconds since it was seen to be gone. 0 while it runs, and while it may still come."""
        if self._asked is None:     # so there is nothing to look for in all of /proc
            return 0.0
        if any(self.arg in _args(pid) for pid in self._pids):
            self._gone_since = None
            return 0.0
        self._look()
        if not self.seen and sys.platform.startswith("linux"):
            return max(0.0, time.monotonic() - self._asked - UNSEEN_S)
        if self._gone_since is None:
            return 0.0
        return time.monotonic() - self._gone_since

    def _look(self) -> list[tuple[int, int]]:
        """Its processes and their groups, helpers that have outlived it included."""
        if not sys.platform.startswith("linux"):
            return []
        found, pids = [], set()
        for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
            with contextlib.suppress(OSError, IndexError, ValueError):
                with open(f"/proc/{pid}/stat") as f:
                    state, _parent, group = f.read().rpartition(")")[2].split()[:3]
                if state == "Z":
                    continue
                if self.arg in _args(pid):
                    pids.add(pid)
                    found.append((pid, int(group)))
                elif int(group) in self._pids:
                    found.append((pid, int(group)))
        # Without its helpers a number is free again, and the system may give it to another program.
        self._pids = pids | {group for _, group in found}
        if pids:
            self.seen, self._gone_since = True, None
        elif self.seen and self._gone_since is None:
            self._gone_since = time.monotonic()
        return found

    def end(self) -> None:
        for pid, group in self._look():
            log.warning("ending a browser that didn't start (pid %s)", pid)
            with contextlib.suppress(OSError):
                (os.killpg if group == pid else os.kill)(pid, signal.SIGKILL)


def _args(pid: int) -> list[str]:
    from .freeze import _cmdline_args
    try:
        with open(f"/proc/{pid}/cmdline") as f:
            return _cmdline_args(f.read())
    except OSError:
        return []


class Launch:
    """What one launch starts: perhaps a throwaway browser that is only asked for its user agent, and
    then the browser. ``unwanted``: nobody waits any more, so no other one may begin."""

    def __init__(self) -> None:
        self.probe, self.browser = Marked("probe"), Marked("launch")
        self.unwanted = False

    def end(self) -> None:
        self.probe.end()
        self.browser.end()

    def stop_if_unwanted(self) -> None:
        if self.unwanted:
            raise RuntimeError("nobody waits for this browser any more")


# For the code that calls the driver (browser.py).
THIS: contextvars.ContextVar[Launch | None] = contextvars.ContextVar("vibatchium_launch", default=None)


async def unless_it_ends(call, marked: Marked):
    """Await a launch of the driver. An error soon after its browser is gone: if a browser ends at the
    wrong moment, or one of its helpers outlives it, the driver waits on for up to 180 s."""
    task = asyncio.ensure_future(call)
    try:
        while not task.done():
            if marked.gone_for() > ENDED_S:
                raise RuntimeError("the browser ended while it was starting" if marked.seen
                                   else f"the browser hasn't appeared within {UNSEEN_S:g}s")
            await asyncio.wait({task}, timeout=0.25)
        return task.result()
    finally:
        if not task.done():
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            task.cancel()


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
            starting = [n for n in notes.values() if n.leftover is None and not n.attaches]
            if sum(n.placed for n in starting) < AT_A_TIME and next(n for n in starting if not n.placed) is self:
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


async def launch(call, note: Starting, close):
    """Await `call`, which starts a Chrome. After the limit, a moment after somebody closed the session, or
    if the Chrome has ended without a word from the driver, this gives up, and `note.leftover` sees to it
    that no Chrome stays. ``close(session)``."""
    this = Launch()
    context = contextvars.copy_context()
    context.run(THIS.set, this)
    task = asyncio.get_running_loop().create_task(call, context=context)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    limit_s = note.limit_s
    end = time.monotonic() + limit_s
    ended = False
    try:
        while not task.done():
            left = min(end, note.give_up_at or end) - time.monotonic()
            ended = this.browser.gone_for() > ENDED_S
            if left <= 0 or ended:
                break
            await asyncio.wait({task}, timeout=min(0.25, left))
    except asyncio.CancelledError:
        note.leftover = asyncio.ensure_future(_clear_away(task, note, this, close))
        raise
    if task.done():
        return task.result()
    note.leftover = asyncio.ensure_future(_clear_away(task, note, this, close))
    note.stop_if_closed()
    if note.attaches:
        raise TimeoutError(f"the browser that {note.name!r} should attach to hasn't answered within {limit_s:g}s")
    if ended and not this.browser.seen:
        raise RuntimeError(f"the browser for session {note.name!r} hasn't appeared within {UNSEEN_S:g}s. Either it ended at "
                           f"once, or the browser driver stands still. Try again; if it goes on, `vb shutdown` ends the "
                           f"daemon with its driver and all sessions")
    if ended:
        raise RuntimeError(f"the browser for session {note.name!r} ended while it was starting. Other sessions aren't "
                           f"affected. Try again; if it goes on, the browser is broken, or something ends it, for example "
                           f"the system because memory is short")
    raise TimeoutError(f"the browser for session {note.name!r} didn't start within {limit_s:g}s, so vb ended it. Other "
                       f"sessions aren't affected. Try again; if it goes on, the computer may be overloaded, or the "
                       f"browser is broken")


async def _clear_away(task: asyncio.Task, note: Starting, this: Launch, close) -> None:
    """End the Chrome of a launch that nobody waits for, or close it if it came after all. Over as soon
    as it is gone: then name and profile are free. The driver's call can go on for minutes."""
    this.unwanted = True
    while not task.done():
        if not note.attaches:
            this.end()
            if this.browser.gone_for() > 1:
                rest = asyncio.ensure_future(_see_out(task, this, close))
                _REST.add(rest)
                rest.add_done_callback(_REST.discard)
                return
        await asyncio.wait({task}, timeout=0.5)
    await _close_after_all(task, this, close)


_REST: set[asyncio.Task] = set()        # asyncio itself holds only weak references


async def _see_out(task: asyncio.Task, this: Launch, close) -> None:
    """Whatever still comes of that call goes too. It can't be the next Chrome on that profile: that has
    another number."""
    while not task.done():
        this.end()
        await asyncio.wait({task}, timeout=2)
    await _close_after_all(task, this, close)


async def _close_after_all(task: asyncio.Task, this: Launch, close) -> None:
    if not task.cancelled() and task.exception() is None:
        with contextlib.suppress(Exception):
            await bounded(close(task.result()), "closing the browser", 15)
        this.end()      # one that stands still

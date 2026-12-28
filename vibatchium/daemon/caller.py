"""Is somebody still waiting for the answer to this command?

A client that is killed, cancelled or out of time hangs up. Its command used to run on all the
same: a click that waited for its button went out seconds later, and the retry made two.
"""
from __future__ import annotations

import contextlib
import contextvars
import select

_line: contextvars.ContextVar = contextvars.ContextVar("caller_line", default=None)


class NotDone(RuntimeError):
    """vb decided not to do it, and nothing has happened."""


@contextlib.contextmanager
def on(sock):
    """What runs in here answers to the client at the other end of `sock`."""
    token = _line.set(sock)
    try:
        yield
    finally:
        _line.reset(token)


def gone() -> bool:
    """Has it hung up? A client that only closed its sending half still waits for the answer:
    `poll` reports a hang-up only if both directions are closed (tried on Linux)."""
    sock = _line.get()
    if sock is None:
        return False
    if sock.fileno() < 0:
        return True
    poll = select.poll()
    poll.register(sock.fileno(), 0)     # 0: only errors and hang-ups
    return bool(poll.poll(0))


def stop_if_gone(what: str) -> None:
    if gone():
        raise NotDone(f"{what}: not done, its caller had gone")

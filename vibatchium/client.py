"""Sync RPC client used by the CLI. Connects to the daemon over Unix socket,
sends one JSON-line request, reads one JSON-line response."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from typing import Any

from .daemon import paths as _paths
from .daemon.paths import CACHE_DIR, LOCK_PATH, SOCK_PATH

# A daemon of 0.27 that loads this file late, after an update, has the old `paths` in memory. So no name that
# is newer than that may be imported from there, nor from any other module that a daemon has from its start.
OLD_SOCK_PATH = getattr(_paths, "OLD_SOCK_PATH", None)


class DaemonNotRunning(RuntimeError):
    pass


class DaemonError(RuntimeError):
    pass


class NoAnswer(DaemonError, TimeoutError):
    """The time was up, or the connection was lost: nobody knows whether the daemon lives. Until
    0.25.0 the first was a plain `TimeoutError`, which scripts catch. That makes it an `OSError`
    too: catch this one first."""


class Line:
    """Lets another thread hang up on a call. That tells the daemon that nobody waits any more."""

    def __init__(self) -> None:
        self._sock: socket.socket | None = None
        self._down = False

    def use(self, sock: socket.socket) -> None:
        self._sock = sock
        if self._down:
            self.hang_up()

    def hang_up(self) -> None:
        self._down = True
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass        # the call is over


def _patience(args: dict[str, Any], timeout: float | None) -> float:
    """How long to wait for an answer: longer than the command itself may take."""
    if timeout is not None:
        return timeout
    try:
        return max(120.0, float(args.get("timeout_ms") or 0) / 1000 + 30)
    except (TypeError, ValueError):
        return 120.0        # the daemon will say what is wrong with it


def socket_path() -> Any:
    """Where this caller's daemon is. One from before 0.28 in the old place is used until it ends, so
    that none is started beside it: its sessions are there, with their profiles."""
    if OLD_SOCK_PATH is None or not OLD_SOCK_PATH.exists() or _accepts(SOCK_PATH) or not _accepts(OLD_SOCK_PATH):
        return SOCK_PATH
    return OLD_SOCK_PATH


def _accepts(sock_path: Any) -> bool:
    try:
        _connect_path(sock_path).close()
        return True
    except (DaemonNotRunning, OSError):
        return False


def _connect(timeout: float = 2.0) -> socket.socket:
    return _connect_path(socket_path(), timeout=timeout)


def _connect_path(sock_path: Any, timeout: float = 2.0) -> socket.socket:
    """Connect to a daemon at an EXPLICIT socket path (not the import-time
    SOCK_PATH). Used by `call_on` to address an isolated daemon whose socket
    lives under its own XDG_RUNTIME_DIR — paths.SOCK_PATH is frozen at import,
    so the only way to reach a second daemon in-process is by path."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        s.close()
        raise DaemonNotRunning(f"daemon not running ({exc})") from exc
    return s


def _exchange(s: socket.socket, cmd: str, payload_args: dict[str, Any]) -> Any:
    """Send one JSON-line request on an open socket, read one JSON-line
    response, return its `result` (or raise DaemonError). Shared by `call`
    and `call_on` so the wire format stays in one place."""
    req = json.dumps({"id": uuid.uuid4().hex, "cmd": cmd, "args": payload_args}) + "\n"
    buf = b""
    try:
        s.sendall(req.encode())
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    except TimeoutError:
        raise NoAnswer(f"no answer from vb in {s.gettimeout():g} s: {cmd!r} may be done or may still happen. Look at "
                       f"the page before you repeat it") from None
    except OSError:
        pass            # said below
    if not buf.endswith(b"\n"):
        raise NoAnswer(f"the daemon closed the connection before it answered {cmd!r}, so it may be done or "
                       f"not. Look at the page before you repeat it (`vb logs --tail 20` says more)")
    resp = json.loads(buf.decode())
    if not resp.get("ok"):
        raise DaemonError(resp.get("error", "unknown error"))
    return resp.get("result")


def daemon_is_running(timeout: float = 1.5, attempts: int = 2) -> bool:
    # 0.9.1: a momentarily-busy daemon (memory pressure, GC pause) must not be
    # misread as "not running" — that used to trigger a duplicate spawn. Retry
    # with a tolerant timeout before concluding it's down.
    if not socket_path().exists():
        return False
    for i in range(attempts):
        try:
            s = _connect(timeout=timeout)
            s.close()
            return True
        except DaemonNotRunning:
            if i + 1 < attempts:
                time.sleep(0.2)
    return False


# -P: without it Python looks for modules in the current folder first, so a call from
# inside another checkout, or a folder with a stray uuid.py, ran that code as the daemon.
DAEMON_CMD = [sys.executable, "-P", "-m", "vibatchium.daemon.server"]


def spawn_daemon(wait: float = 5.0) -> None:
    """Spawn the daemon process detached from this process. Returns once the
    socket is accepting.

    Uses subprocess.Popen with start_new_session=True instead of double-fork
    so we don't leak fds, signal handlers, or asyncio loop state from the
    calling process into the daemon. Safer when vibatchium is invoked from
    long-lived hosts (Claude Code, an MCP shell, a notebook).
    """
    if missing := _paths.missing_runtime_dir():
        from .login import about_missing_folder
        raise DaemonError(about_missing_folder(missing))
    env = dict(os.environ)
    if OLD_SOCK_PATH is not None:       # the daemon is for everybody, so its browsers find what is in that folder
        env["XDG_RUNTIME_DIR"] = str(CACHE_DIR.parent)
    proc = subprocess.Popen(
        DAEMON_CMD,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    deadline = time.time() + wait
    while time.time() < deadline:
        if daemon_is_running():
            return
        rc = proc.poll()
        if rc is not None and rc != 2:
            from .updates import why_no_daemon
            raise DaemonError(why_no_daemon() or f"daemon exited immediately (rc={rc})")
        # rc == 2 (0.9.1 singleton): our spawn lost the race / found an incumbent
        # daemon already holding the lock — that's success, not failure. Keep
        # polling until the incumbent's socket answers (or the deadline).
        time.sleep(0.1)
    if proc.poll() == 2:
        # Our spawn lost the flock, so a daemon holds it — but never answered.
        pid = _lock_holder_pid()
        if pid is not None:
            if not SOCK_PATH.exists():
                state = (f"but {SOCK_PATH} is gone, so it is running and "
                         f"unreachable")
            else:
                state = f"but does not answer on {SOCK_PATH} (busy or wedged)"
            raise DaemonError(
                f"daemon pid {pid} holds {LOCK_PATH} {state}. Recover with "
                f"`kill {pid}` (it closes its sessions and exits); the next "
                f"call starts a fresh daemon. If other clients share this "
                f"daemon, tell them first.")
    raise DaemonError(f"daemon did not come up within {wait}s")


def _lock_holder_pid() -> int | None:
    """The pid a daemon wrote into LOCK_PATH, if that process is still a
    running vibatchium daemon."""
    try:
        pid = int(LOCK_PATH.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmdline = fh.read()
    except FileNotFoundError:
        # No /proc (macOS), or the pid is gone: ask ps.
        try:
            cmdline = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                                     capture_output=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    except OSError:
        return None
    return pid if b"vibatchium.daemon.server" in cmdline else None


def call(cmd: str, args: dict[str, Any] | None = None, *,
         session: str | None = None, lease: str | None = None,
         auto_spawn: bool = True, timeout: float | None = None,
         line: Line | None = None) -> Any:
    """RPC call. If daemon isn't running and auto_spawn=True, spawn it first.

    Args:
      cmd: daemon verb name.
      args: verb args dict.
      session: target session name. None = active session (server-side default).
               Sent as the special `_session` field — the daemon's dispatcher
               consumes it before invoking the handler.
      lease: lease token to present (0.7.0). None = read VIBATCHIUM_LEASE from
             this client's OWN env. Sent as the special `_lease` field. The
             token is resolved CLIENT-side and never read daemon-side (the
             daemon's env must not be a master token for every client).
      auto_spawn: spawn the daemon if it isn't running.
      timeout: how long to wait for the answer, in seconds. None = 120, or 30 more than
               the command's own `timeout_ms` if that is longer.
      line: lets another thread hang up.
    """
    if not daemon_is_running():
        if not auto_spawn:
            raise DaemonNotRunning("daemon not running (auto_spawn=False)")
        spawn_daemon()

    payload_args = dict(args or {})
    # Resolution: explicit kwarg → VIBATCHIUM_SESSION env → (omitted; daemon uses
    # active-session file → 'default'). This mirrors `kubectl --context` /
    # KUBECONFIG semantics.
    if session is None:
        session = os.environ.get("VIBATCHIUM_SESSION") or None
    if session:
        payload_args["_session"] = session
    # 0.7.0 lease token — client-side resolution only. The guard keeps default
    # (no-lease) callers byte-identical to pre-0.7.0.
    if lease is None:
        lease = os.environ.get("VIBATCHIUM_LEASE") or None
    if lease and "_lease" not in payload_args:
        payload_args["_lease"] = lease

    s = _connect(timeout=_patience(payload_args, timeout))
    try:
        if line is not None:
            line.use(s)
        return _exchange(s, cmd, payload_args)
    finally:
        s.close()


def call_on(sock_path: Any, cmd: str, args: dict[str, Any] | None = None, *,
            session: str | None = None, lease: str | None = None,
            timeout: float | None = None) -> Any:
    """RPC call against a daemon at an EXPLICIT socket path — no auto-spawn.

    The caller owns the daemon's lifecycle (this is how the SDK's isolated
    `vb.daemon(...)` talks to the private daemon it spawned on its own
    XDG_RUNTIME_DIR). Unlike `call`, nothing is read from this process's env:
    `session`/`lease` are passed explicitly or omitted, and the socket is the
    one given — not the import-time SOCK_PATH. Raises DaemonNotRunning if the
    socket isn't accepting (the owner is responsible for having started it).
    """
    payload_args = dict(args or {})
    if session:
        payload_args["_session"] = session
    if lease:
        payload_args["_lease"] = lease
    s = _connect_path(sock_path, timeout=_patience(payload_args, timeout))
    try:
        return _exchange(s, cmd, payload_args)
    finally:
        s.close()

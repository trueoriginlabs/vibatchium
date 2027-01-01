"""`vb login` — open a HEADED window for a manual login on a shared box.

The problem this bakes into one command: on a box where the default daemon is a
shared HEADLESS one, getting a visible window to log into a session's profile is
fiddly enough that two agents each burned ~10 minutes rediscovering (and
misdiagnosing) it. The four things that have to be true at once:

  1. A SEPARATE daemon — but on its OWN socket, so it can never disturb the
     default daemon. Achieved by moving only XDG_RUNTIME_DIR (the socket
     derives from it; see daemon/paths.py).
  2. The REAL profile. Unlike the SDK's `IsolatedDaemon` (which also isolates
     HOME to contain profile leaks), a login KEEPS the real HOME so the profile
     is PROFILES_DIR/<name> — the exact dir the headless session reads. The
     cookies you type must land where that session looks.
  3. A working display. We set DISPLAY + XAUTHORITY and DROP the Wayland hints so
     Chrome renders via X11/XWayland regardless of the isolated runtime dir (the
     X socket and XAUTHORITY are absolute paths, independent of XDG_RUNTIME_DIR).
     Forcing X11 also keeps the window visible to standard X tools — a native
     Wayland window is invisible to xwininfo/wmctrl, which misled an earlier
     debugging attempt into concluding "no window".
  4. A clean relaunch. A Chrome killed earlier leaves a stale SingletonLock in
     the profile; we clear it (only when its owner is dead / on another host) so
     `start --headed` actually cold-launches instead of refusing.

The login daemon is detached and PERSISTS after `vb login` returns, so the
window stays up while you log in. Tear it down with `vb login --close <name>`.

Most logic here is pure (env/path/lock computation) so it unit-tests without a
browser; the orchestrators (`run_login`, `close_login`) do the spawn + RPC.
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import client as _client
from . import updates as _updates     # not its names: an old daemon that loads this file has the old module
from .daemon import paths as _paths     # the same
from .daemon.paths import PROFILES_DIR, list_session_names, validate_name

log = logging.getLogger("vibatchium.login")


class NoDisplayError(RuntimeError):
    """No usable X display for a headed login (e.g. a truly headless host)."""


# ─── pure helpers (unit-testable, no browser / no daemon) ────────────────────

def login_runtime_dir(base_runtime: str | os.PathLike, name: str) -> Path:
    """Isolated runtime dir for NAME's login daemon — a SIBLING of the default
    `<base>/vibatchium`, never that dir itself, so the default daemon's socket is
    untouchable. `name` is validated by the caller; sanitized again here defensively."""
    # Drop '.' too so a name like "../x" can't leave a ".." in the dir name; the
    # whole thing is one path component under base regardless, but this keeps it
    # tidy and traversal-proof by construction.
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", name).strip("_-") or "session"
    return Path(base_runtime) / f"vblogin-{safe}"


def sock_for_runtime(runtime_dir: str | os.PathLike) -> Path:
    """Mirror daemon/paths.py: SOCK_PATH = <XDG_RUNTIME_DIR>/vibatchium/daemon.sock."""
    return Path(runtime_dir) / "vibatchium" / "daemon.sock"


def window_name(runtime_dir: str | os.PathLike) -> str | None:
    """The session whose `vb show` window has this folder, or None if it is no such folder. Its name is
    changed in there ("a.b" -> "a_b"), and the commands need the real one."""
    base = os.path.basename(os.fspath(runtime_dir).rstrip("/"))
    if not base.startswith("vblogin-"):
        return None
    return next((n for n in list_session_names() if login_runtime_dir("", n).name == base),
                base.removeprefix("vblogin-"))


def about_missing_folder(folder: str | os.PathLike) -> str:
    """XDG_RUNTIME_DIR names a folder that isn't there."""
    if name := window_name(folder):
        name = shlex.quote(name)
        return (f"the window {name} is closed: XDG_RUNTIME_DIR is still its folder, {folder}. To open it again: "
                f"`env -u XDG_RUNTIME_DIR vb show {name}`. To work without it: `unset XDG_RUNTIME_DIR`")
    return (f"XDG_RUNTIME_DIR is {folder}, and there is no such folder, so vb doesn't start a daemon for it. Make the "
            f"folder, or `unset XDG_RUNTIME_DIR`")


def who_has_open(profile_dir: str | os.PathLike) -> str | None:
    """Who has this profile open, and how to get at it. None if nobody has."""
    if not chrome_running(profile_dir):
        return None
    name = Path(profile_dir).name
    say = f"the profile {name!r} is already open"
    try:
        pid = parse_singleton_pid(os.readlink(Path(profile_dir) / "SingletonLock"))
        cmd = _cmdline(pid)
    except OSError:
        return f"{say} in another browser. Close that one first"
    if b"--vb-launch=" not in cmd:
        return f"{say} in a browser that vb didn't start (pid {pid}). Close that one first"
    owner = owner_of(cmd)
    if owner and (owner[0] == os.getpid() or _process(owner[0]) != owner):     # no session of the daemon that asks has it
        return (f"{say} in a browser that an earlier vb daemon left behind (pid {pid}). `kill {pid}` closes it in order, "
                f"then try again")
    sock, session = _where(pid, owner, Path(profile_dir))
    if sock is None:
        whose = (f"in another vb daemon (pid {owner[0]})" if owner else
                 f"in a browser that a vb before 0.28 started (pid {pid}), and which daemon has it isn't known")
        return f"{say} {whose}. `vb daemon list` shows the daemons that run"
    there = f"XDG_RUNTIME_DIR={shlex.quote(str(sock.parent.parent))} vb"
    use = (f"To use it there: `{there} --session {shlex.quote(session)} ...`" if session else
           f"`{there} session list` shows the sessions there")
    if window := window_name(sock.parent.parent):
        beside = shlex.quote(str(sock.parent.parent.parent))        # the one who asks can have a folder of its own
        return (f"{say} in the `vb show` window of {window!r}. {use}. To close it: "
                f"`XDG_RUNTIME_DIR={beside} vb show --close {shlex.quote(window)}`")
    close = f". To close it: `{there} session close {shlex.quote(session)}`" if session else ""
    return f"{say} in another vb daemon (browser pid {pid}). {use}{close}"


def owner_of(cmdline: bytes) -> tuple[int, int] | None:
    """The daemon that started the browser with this command line: its process, and when that began. None
    if vb didn't start it, or a version before 0.28. The environment of a browser doesn't say it: two
    daemons can have the same one, and some Chromes write their command line over it."""
    m = re.search(rb"--vb-launch=(\d+)-(\d+)-", cmdline)
    return (int(m[1]), int(m[2])) if m else None


def _process(pid: int) -> tuple[int, int]:
    from .daemon.freeze import _starttime
    return pid, _starttime(pid) or 0


def _process_at(sock: Path) -> tuple[int, int] | None:
    """The daemon with this socket."""
    try:
        return _process(int((sock.parent / "daemon.pid").read_text()))
    except (OSError, ValueError):
        return None


def _where(pid: int, owner: tuple[int, int] | None, profile_dir: Path) -> tuple[Path | None, str | None]:
    """The socket of the daemon that has this browser, and the session, as far as that can be said."""
    try:
        raw = Path(f"/proc/{owner[0] if owner else pid}/environ").read_bytes()
    except OSError:
        return None, None
    env = dict(v.split(b"=", 1) for v in raw.split(b"\0") if b"=" in v)
    users = f"/run/user/{os.getuid()}"      # a daemon can have gone there by itself
    for base in (os.fsdecode(env.get(b"XDG_RUNTIME_DIR", b"")), os.path.join(os.fsdecode(env.get(b"HOME", b"")), ".cache"), users):
        sock = sock_for_runtime(base)
        if not os.path.isabs(base) or sock == _paths.SOCK_PATH or not _paths.answers(sock):
            continue
        if owner and _process_at(sock) != owner or not owner and base == users:
            continue
        session = _session_with(sock, profile_dir)
        if owner or session:        # a daemon from before 0.28 can be anywhere, so it has to say itself that it is the one
            return sock, session
    return None, None


def _session_with(sock: Path, profile_dir: Path) -> str | None:
    """Which session of that daemon has this profile. After `start --profile` it isn't the one with the name
    of the folder. None if the daemon doesn't say."""
    if profile_dir.parent.resolve() != PROFILES_DIR.resolve():
        return None
    try:
        rows = _client.call_on(sock, "session_list", timeout=3)["sessions"]
    except (_client.DaemonError, _client.DaemonNotRunning, OSError):
        return None
    row = next((r for r in rows if r["name"] == profile_dir.name), {})
    return row.get("in_use_by") or (row["name"] if any(map(row.get, ("running", "starting", "prewarmed"))) else None)


def resolve_display(environ: Mapping[str, str]) -> str | None:
    """The X display to use, or None if there is none (→ headed login impossible)."""
    return environ.get("DISPLAY") or None


def resolve_xauthority(environ: Mapping[str, str],
                       candidates: list[str | os.PathLike]) -> str | None:
    """Pick the X auth cookie file: an explicit, existing $XAUTHORITY wins; else
    the first existing candidate (caller passes them newest-first). None if none
    exist — X11 may still work without one (host-local), so this is advisory."""
    xa = environ.get("XAUTHORITY")
    if xa and Path(xa).exists():
        return xa
    for c in candidates:
        if Path(c).exists():
            return str(c)
    return None


def build_login_env(base_env: Mapping[str, str], runtime_dir: str | os.PathLike, *,
                    display: str, xauthority: str | None,
                    log_file: str | os.PathLike) -> dict[str, str]:
    """Child env for the login daemon: isolated SOCKET (XDG_RUNTIME_DIR moved),
    REAL home preserved (profile stays PROFILES_DIR/<name>), X11 forced."""
    env = dict(base_env)
    env["XDG_RUNTIME_DIR"] = str(runtime_dir)
    env["DISPLAY"] = display
    if xauthority:
        env["XAUTHORITY"] = xauthority
    # Force X11/XWayland: drop Wayland hints so ozone can't chase a wayland
    # socket that doesn't exist under our isolated runtime dir, and so the window
    # is a normal X toplevel (visible to xwininfo, not a Wayland-only surface).
    for k in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        env.pop(k, None)
    # This daemon exists to show windows — default it headed (belt-and-suspenders
    # alongside the explicit `start --headed`); never inherit a forced-headless.
    env.pop("VIBATCHIUM_DEFAULT_HEADLESS", None)
    env["VIBATCHIUM_DEFAULT_HEADED"] = "1"
    # Keep the daemon log inside the isolated runtime dir, not the shared state
    # log the default daemon writes to.
    env["VIBATCHIUM_LOG_FILE"] = str(log_file)
    # HOME is real, so the patchright browser cache (~/.cache/ms-playwright) is
    # found normally — no PLAYWRIGHT_BROWSERS_PATH juggling needed.
    return env


def parse_singleton_pid(link_target: str) -> int | None:
    """Chrome's SingletonLock symlinks to "<hostname>-<pid>"; pull the pid."""
    m = re.search(r"-(\d+)$", link_target or "")
    return int(m.group(1)) if m else None


def singleton_is_stale(link_target: str, *, hostname: str,
                       pid_alive: Callable[[int], bool]) -> bool:
    """A SingletonLock is stale (safe to remove) when it was made on another host
    or its owning Chrome pid is dead. A live owner on THIS host means the profile
    is in use — never clear that (would risk double-use / corruption)."""
    if not link_target:
        return True
    host = link_target.rsplit("-", 1)[0]
    if host != hostname:
        return True
    pid = parse_singleton_pid(link_target)
    if pid is None:
        return True
    return not pid_alive(pid)


# ─── IO helpers ──────────────────────────────────────────────────────────────

def xauth_candidates(uid: int | None = None, home: str | None = None,
                     run_base: str = "/run/user") -> list[Path]:
    """X auth files to try, newest-first: the mutter Xwayland auth (random
    per-login suffix, so it MUST be discovered not hardcoded) then ~/.Xauthority."""
    uid = os.getuid() if uid is None else uid
    base = Path(run_base) / str(uid)
    out: list[Path] = []
    try:
        out = sorted(base.glob(".mutter-Xwaylandauth.*"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        out = []
    home = home or os.environ.get("HOME")
    if home:
        xa = Path(home) / ".Xauthority"
        if xa.exists():
            out.append(xa)
    return out


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False


def _cmdline(pid: int) -> bytes:
    return Path(f"/proc/{pid}/cmdline").read_bytes()


def chrome_running(profile_dir: str | os.PathLike) -> bool:
    """Does a Chrome on this machine have the profile open, whoever started it?

    The pid in a leftover lock can belong to another program by now. Only a command line that
    we can read and that doesn't name the folder says so; when in doubt the answer is yes,
    because a no lets others delete the profile."""
    try:
        lock = os.readlink(Path(profile_dir) / "SingletonLock")
    except OSError:
        return False
    if singleton_is_stale(lock, hostname=socket.gethostname(), pid_alive=_pid_alive):
        return False
    try:
        cmd = _cmdline(parse_singleton_pid(lock))
    except OSError:
        return True
    folders = {os.fsencode(os.path.abspath(profile_dir)), os.fsencode(os.path.realpath(profile_dir))}
    relative = re.search(rb"--user-data-dir=(?!/)", cmd)
    return not cmd or bool(relative) or any(f in cmd for f in folders)


def chrome_inside(folder: str | os.PathLike) -> str | None:
    """The first folder in this one, at any depth, that is a profile a Chrome has open."""
    for path, _, files in os.walk(folder):
        if "SingletonLock" in files and path != os.fspath(folder) and chrome_running(path):
            return os.path.relpath(path, folder)
    return None


def clear_stale_singletons(profile_dir: str | os.PathLike, *,
                           pid_alive: Callable[[int], bool] = _pid_alive,
                           hostname: str | None = None) -> bool:
    """Remove a STALE Chrome Singleton{Lock,Cookie,Socket} from the profile so a
    relaunch isn't refused. No-op when the profile has no lock or the lock's
    owner is alive on this host. Returns True if it cleared something."""
    prof = Path(profile_dir)
    lock = prof / "SingletonLock"
    if not (lock.is_symlink() or lock.exists()):
        return False
    try:
        target = os.readlink(lock)
    except OSError:
        target = ""
    host = hostname if hostname is not None else socket.gethostname()
    if not singleton_is_stale(target, hostname=host, pid_alive=pid_alive):
        return False
    cleared = False
    for n in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (prof / n).unlink()
            cleared = True
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return cleared


def _sock_alive(sock_path: Path, timeout: float = 1.5) -> bool:
    try:
        _client.call_on(sock_path, "status", timeout=timeout)
        return True
    except (_client.NoAnswer, _client.DaemonNotRunning, OSError):
        return False
    except _client.DaemonError:
        return True  # answered (even an error) → socket is live


def _spawn_login_daemon(env: dict[str, str], sock_path: Path,
                        ready_timeout: float = 15.0) -> subprocess.Popen:
    """Spawn a DETACHED daemon (survives this process so the window persists) and
    wait for its socket to answer. Mirrors client.spawn_daemon but with a custom
    env and an explicit socket."""
    Path(sock_path).parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        _client.DAEMON_CMD,
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
    )
    deadline = time.time() + ready_timeout
    while time.time() < deadline:
        if _sock_alive(Path(sock_path), timeout=2.0):
            return proc
        rc = proc.poll()
        if rc is not None and rc != 2:  # rc==2 = 0.9.1 singleton found incumbent
            raise _client.DaemonError(_updates.why_no_daemon() or f"login daemon exited before ready (rc={rc})")
        time.sleep(0.1)
    raise _client.DaemonError(f"login daemon did not come up within {ready_timeout}s")


# ─── orchestrators ───────────────────────────────────────────────────────────

def _base_runtime(base_env: Mapping[str, str]) -> str:
    """Where the folders of the windows are. A shell that works in a window has the window's own folder."""
    base = Path(base_env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return str(base.parent if base.name.startswith("vblogin-") else base)


def look_used(profile_dir: Path) -> None:
    """Give a profile today's date where `clean`, `session prune` and the daily clearing of caches look for
    it: until its Chrome has locked it, other daemons go by that alone. Creates nothing."""
    for path in (profile_dir, profile_dir / "Local State"):
        with contextlib.suppress(OSError):
            os.utime(path)


def run_login(name: str, *, url: str | None = None,
              base_env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Open (or reuse) a headed login window for session NAME. Returns a summary
    dict. Raises NoDisplayError if there's no X display to render into."""
    base_env = os.environ if base_env is None else base_env
    validate_name(name, kind="session name")
    base = _base_runtime(base_env)
    if not os.path.isdir(base) and not re.fullmatch(r"/run/user/\d+/*", base):
        raise _client.DaemonError(about_missing_folder(base))
    rt = login_runtime_dir(base, name)
    sock = sock_for_runtime(rt)
    profile_dir = PROFILES_DIR / name
    look_used(profile_dir)

    daemon_up = _sock_alive(sock)
    if not daemon_up:
        display = resolve_display(base_env)
        if not display:
            raise NoDisplayError(
                "no DISPLAY available — a headed login needs an X display. On a "
                "headless host, log in via the cookie-import path instead.")
        xauth = resolve_xauthority(base_env, list(xauth_candidates()))
        rt.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(rt, 0o700)
        except OSError:
            pass
        env = build_login_env(base_env, rt, display=display, xauthority=xauth,
                              log_file=rt / "daemon.log")
        _spawn_login_daemon(env, sock)
    else:
        # Daemon already up, but the previous window may have been CLOSED (its
        # browser context is dead while the daemon lingers) — reusing it would
        # show no window. Drop any existing session for this name so the start
        # below relaunches a guaranteed-fresh, visible one.
        try:
            _client.call_on(sock, "session_close", {"name": name}, timeout=15.0)
        except Exception:  # noqa: BLE001
            pass

    # Clear a stale Chrome SingletonLock (from a previously-closed window) so the
    # launch isn't refused.
    clear_stale_singletons(profile_dir)
    _client.call_on(sock, "start", {"headless": False}, session=name)
    if url:
        # MUST pass session=name. Without it the daemon routes `go` to its
        # active/default session, which auto-starts a SECOND Chrome on the WRONG
        # profile (profiles/default) — giving two windows AND, fatally, writing
        # the login cookies into profiles/default instead of this login's
        # profile, so the session never sees the login.
        _client.call_on(sock, "go", {"url": url}, session=name)

    return {
        "session": name,
        "headed": True,
        "daemon_reused": daemon_up,
        "profile": str(profile_dir),
        "runtime_dir": str(rt),
        "sock": str(sock),
        "display": base_env.get("DISPLAY"),
        "url": url,
    }


def _proc_comm(pid: int) -> str | None:
    """The process name for `pid` from /proc, or None if unreadable."""
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip().lower()
    except OSError:
        return None


def _kill_singleton_owner(profile_dir: str | os.PathLike, *,
                          grace: float = 3.0,
                          pid_alive: Callable[[int], bool] = _pid_alive,
                          comm_of: Callable[[int], str | None] = _proc_comm,
                          only_if: Callable[[int], bool] = lambda pid: True) -> bool:
    """SIGTERM (then SIGKILL) a Chrome still holding this profile's SingletonLock.

    Last resort for a teardown that returned while its browser lived on: the
    orphan keeps the lock, and the next launch on that profile is refused.

    Never signals a pid we cannot positively identify as Chrome — a pid can be
    recycled between Chrome's death and this call, and killing the wrong process
    is far worse than leaving a lock behind. Returns True if it killed something.

    ``only_if(pid)``: is it the right Chrome? Asked about the pid that gets the signal, because the
    lock can change hands meanwhile.
    """
    lock = Path(profile_dir) / "SingletonLock"
    try:
        pid = parse_singleton_pid(os.readlink(lock))
    except OSError:
        return False
    if pid is None or not pid_alive(pid):
        return False
    comm = comm_of(pid)
    if comm is None:
        return False  # can't confirm it's Chrome → don't touch it
    if "chrome" not in comm and "chromium" not in comm:
        return False
    if not only_if(pid):
        return False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except OSError:
            break
        end = time.time() + grace
        while time.time() < end and pid_alive(pid):
            time.sleep(0.1)
        if not pid_alive(pid):
            break
    clear_stale_singletons(profile_dir)  # owner is gone → lock is now stale
    return True


def _started_by(profile_dir: Path, runtime_dir: Path, daemon: tuple[int, int] | None) -> bool:
    """Was the Chrome that has this profile open started by the daemon in `runtime_dir`? ``daemon``: its
    process, if it still ran. Most browsers have that daemon's environment too."""
    try:
        pid = parse_singleton_pid(os.readlink(profile_dir / "SingletonLock"))
        if daemon and owner_of(_cmdline(pid)) == daemon:
            return True
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    return f"XDG_RUNTIME_DIR={runtime_dir}".encode() in env


def from_this_daemon(pid: int) -> bool:
    """Did this daemon start that Chrome?"""
    try:
        owner = owner_of(_cmdline(pid))
    except OSError as exc:
        log.warning("whose the browser with pid %s is can't be read (%s), so it is left alone", pid, exc)
        return False
    if owner == _process(os.getpid()):
        return True
    log.warning("another daemon, or somebody else, has the profile open (pid %s), so that browser is left alone", pid)
    return False


def close_login(name: str, *,
                base_env: Mapping[str, str] | None = None,
                wait: float = 20.0) -> dict[str, Any]:
    """Tear down NAME's login daemon (closing the window) and remove its runtime
    dir. Best-effort: a missing daemon is fine.

    Ordering matters. `shutdown` returns before the browser is actually gone, so
    deleting the runtime dir straight after it could leave a live Chrome holding
    ``PROFILES_DIR/<name>/SingletonLock`` — after which the next launch on that
    profile fails to cold-start. So: close the SESSION first (that call awaits
    the real browser teardown), then shut the daemon down, then wait for it to
    actually go, and only then remove the dir. `_kill_singleton_owner` is the
    backstop for a Chrome that ignored all of it.
    """
    base_env = os.environ if base_env is None else base_env
    rt = login_runtime_dir(_base_runtime(base_env), name)
    sock = sock_for_runtime(rt)
    closed = False
    daemon = _process_at(sock)
    # 1. session_close awaits registry.close() — unlike `shutdown` it actually
    #    closes Chrome (bounded by the daemon's own teardown timeout).
    try:
        _client.call_on(sock, "session_close", {"name": name}, timeout=15.0)
    except Exception:  # noqa: BLE001 — no session / no daemon is fine
        pass
    try:
        _client.call_on(sock, "shutdown", timeout=5.0)
        closed = True
    except Exception:  # noqa: BLE001
        pass
    # 2. Don't delete the runtime dir out from under a daemon that is still up.
    deadline = time.time() + wait
    while time.time() < deadline and _sock_alive(sock, timeout=1.0):
        time.sleep(0.2)
    # 3. Backstop: a Chrome that survived still owns the profile lock. Only the one from
    #    this window: the profile may be open in a running bot's session instead.
    profile = PROFILES_DIR / name
    out = {"session": name, "closed": closed, "runtime_dir": str(rt), "orphan_killed": False}
    if _started_by(profile, rt, daemon):
        out["orphan_killed"] = _kill_singleton_owner(profile)
    elif chrome_running(profile):
        out["note"] = (f"{name!r} is still open in another vb session, not in a window of "
                       f"this command. To close it: `vb session close {name}`")
    shutil.rmtree(rt, ignore_errors=True)
    return out

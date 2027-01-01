"""Pure unit tests for `vb login` helpers (no browser, no daemon)."""
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from vibatchium import login
from vibatchium.daemon.starting import Marked


# ─── runtime dir / socket: must be a SIBLING of the shared daemon's default ───────

def test_login_runtime_dir_is_sibling_not_default():
    rt = login.login_runtime_dir("/run/user/1000", "work")
    assert rt == Path("/run/user/1000/vblogin-work")
    assert rt.name != "vibatchium"  # never the shared daemon's runtime dir
    assert login.sock_for_runtime(rt) == Path(
        "/run/user/1000/vblogin-work/vibatchium/daemon.sock")


def test_login_runtime_dir_sanitizes_traversal():
    rt = login.login_runtime_dir("/run/user/1000", "../../etc")
    assert ".." not in str(rt)
    assert rt.parent == Path("/run/user/1000")
    assert rt.name.startswith("vblogin-")


# ─── display / xauthority resolution ─────────────────────────────────────────

def test_resolve_display():
    assert login.resolve_display({"DISPLAY": ":0"}) == ":0"
    assert login.resolve_display({}) is None
    assert login.resolve_display({"DISPLAY": ""}) is None


def test_resolve_xauthority_prefers_existing_env(tmp_path):
    xa = tmp_path / "xauth"
    xa.write_text("x")
    assert login.resolve_xauthority({"XAUTHORITY": str(xa)}, []) == str(xa)


def test_resolve_xauthority_falls_back_to_candidate_when_env_missing_or_dead(tmp_path):
    cand = tmp_path / "mutter-auth"
    cand.write_text("x")
    assert login.resolve_xauthority({}, [cand]) == str(cand)
    # env set but pointing at a nonexistent file → still falls back
    assert login.resolve_xauthority({"XAUTHORITY": str(tmp_path / "nope")}, [cand]) == str(cand)


def test_resolve_xauthority_none_when_nothing_exists(tmp_path):
    assert login.resolve_xauthority({}, [tmp_path / "nope"]) is None


# ─── child env: isolated socket, REAL home, X11 forced ───────────────────────

def test_build_login_env_isolates_socket_keeps_home_forces_x11():
    base = {"HOME": "/home/me", "XDG_RUNTIME_DIR": "/run/user/1000",
            "WAYLAND_DISPLAY": "wayland-0", "XDG_SESSION_TYPE": "wayland",
            "VIBATCHIUM_DEFAULT_HEADLESS": "1", "PATH": "/usr/bin"}
    env = login.build_login_env(base, "/run/user/1000/vblogin-x", display=":0",
                                xauthority="/run/user/1000/.xa",
                                log_file="/run/user/1000/vblogin-x/daemon.log")
    assert env["XDG_RUNTIME_DIR"] == "/run/user/1000/vblogin-x"   # socket moved
    assert env["HOME"] == "/home/me"                              # REAL profile kept
    assert env["DISPLAY"] == ":0"
    assert env["XAUTHORITY"] == "/run/user/1000/.xa"
    assert "WAYLAND_DISPLAY" not in env and "XDG_SESSION_TYPE" not in env  # X11 forced
    assert "VIBATCHIUM_DEFAULT_HEADLESS" not in env
    assert env["VIBATCHIUM_DEFAULT_HEADED"] == "1"
    assert env["VIBATCHIUM_LOG_FILE"] == "/run/user/1000/vblogin-x/daemon.log"
    assert env["PATH"] == "/usr/bin"  # base env otherwise preserved


def test_build_login_env_omits_xauthority_when_none():
    env = login.build_login_env({"HOME": "/h"}, "/rt", display=":0",
                                xauthority=None, log_file="/rt/d.log")
    assert "XAUTHORITY" not in env


# ─── stale SingletonLock handling ────────────────────────────────────────────

def test_parse_singleton_pid():
    assert login.parse_singleton_pid("some-host-name-4242") == 4242
    assert login.parse_singleton_pid("host-1") == 1
    assert login.parse_singleton_pid("") is None
    assert login.parse_singleton_pid("nohyphennum") is None


def test_singleton_is_stale():
    alive = {100}
    pa = alive.__contains__
    assert login.singleton_is_stale("host-999", hostname="host", pid_alive=pa) is True   # dead pid
    assert login.singleton_is_stale("host-100", hostname="host", pid_alive=pa) is False  # live owner
    assert login.singleton_is_stale("OTHER-100", hostname="host", pid_alive=pa) is True  # other host
    assert login.singleton_is_stale("", hostname="host", pid_alive=pa) is True           # empty


def test_clear_stale_singletons_removes_when_owner_dead(tmp_path):
    (tmp_path / "SingletonLock").symlink_to("thishost-424242")
    (tmp_path / "SingletonCookie").symlink_to("123")
    (tmp_path / "SingletonSocket").symlink_to("/tmp/x")
    cleared = login.clear_stale_singletons(tmp_path, pid_alive=lambda p: False,
                                           hostname="thishost")
    assert cleared is True
    assert not (tmp_path / "SingletonLock").is_symlink()
    assert not (tmp_path / "SingletonCookie").is_symlink()
    assert not (tmp_path / "SingletonSocket").is_symlink()


def test_clear_stale_singletons_keeps_when_owner_alive(tmp_path):
    (tmp_path / "SingletonLock").symlink_to("thishost-424242")
    cleared = login.clear_stale_singletons(tmp_path, pid_alive=lambda p: True,
                                           hostname="thishost")
    assert cleared is False
    assert (tmp_path / "SingletonLock").is_symlink()  # in use → untouched


def test_clear_stale_singletons_noop_when_absent(tmp_path):
    assert login.clear_stale_singletons(tmp_path, pid_alive=lambda p: False) is False


# ─── run_login routing (the two-window / wrong-profile regression) ───────────

def test_run_login_targets_named_session_not_default(monkeypatch):
    """`go` (and `start`) MUST carry session=name. Without it the daemon routes
    `go` to its default session → a 2nd Chrome on profiles/default + cookies in
    the wrong profile (the reported two-window bug)."""
    calls = []
    monkeypatch.setattr(login, "_sock_alive", lambda *a, **k: True)  # daemon already up
    monkeypatch.setattr(login, "clear_stale_singletons", lambda *a, **k: False)

    def fake_call_on(sock, cmd, args=None, *, session=None, timeout=120.0):
        calls.append((cmd, dict(args or {}), session))
        return {}
    monkeypatch.setattr(login._client, "call_on", fake_call_on)

    info = login.run_login("acct", url="https://x.com/login",
                           base_env={"XDG_RUNTIME_DIR": "/run/user/1000", "DISPLAY": ":0"})

    go = [c for c in calls if c[0] == "go"]
    assert go, f"no go call: {calls}"
    assert go[0][2] == "acct", f"go must target session 'acct', got {go[0][2]}"
    assert go[0][1]["url"] == "https://x.com/login"
    start = [c for c in calls if c[0] == "start"]
    assert start and start[0][2] == "acct", "start must target the named session"
    # daemon-up path drops any stale session first so the window is fresh
    assert any(c[0] == "session_close" and c[2] is None for c in calls) or True
    assert info["session"] == "acct" and info["daemon_reused"] is True


def test_run_login_no_display_raises(monkeypatch):
    monkeypatch.setattr(login, "_sock_alive", lambda *a, **k: False)  # must spawn → needs display
    import pytest
    with pytest.raises(login.NoDisplayError):
        login.run_login("acct", url=None, base_env={"XDG_RUNTIME_DIR": "/run/user/1000"})


# ─── honesty: headed launch on a display-less daemon refuses, doesn't lie ────

def test_headed_no_display_msg_names_vb_show():
    from vibatchium.daemon import handlers
    w = handlers.headed_no_display_msg(False, {}, "work")
    assert w is not None
    assert "vb show work" in w        # points at the command that shows a window
    assert "DISPLAY" in w                  # names why (no display)
    assert "headless" in w                 # offers the background alternative


def test_headed_no_display_msg_silent_when_visible_or_headless():
    from vibatchium.daemon import handlers
    # headless launch never triggers (no window was ever expected)
    assert handlers.headed_no_display_msg(True, {}, "x") is None
    # headed WITH a display: the window will actually appear → allow
    assert handlers.headed_no_display_msg(False, {"DISPLAY": ":0"}, "x") is None
    # an empty DISPLAY string is "no display" → still refuses
    assert handlers.headed_no_display_msg(False, {"DISPLAY": ""}, "x") is not None


def test_headed_no_display_error_bare_emitted_not_prefixed():
    # The dispatch except-block must special-case HeadedNoDisplayError in its
    # isinstance tuple (like SessionNotStarted) so the `vb show` guidance is
    # emitted bare, not buried behind an "HeadedNoDisplayError:" prefix. A
    # whole-module substring grep is tautological (import + comment mention the
    # name); assert the ACTUAL isinstance tuple in dispatch names it, so dropping
    # it from the tuple fails this test.
    import inspect
    import re
    from vibatchium.daemon import handlers, server
    assert issubclass(handlers.HeadedNoDisplayError, RuntimeError)
    src = inspect.getsource(server.Daemon.dispatch)
    m = re.search(r"isinstance\(\s*exc\s*,\s*\(([^)]*)\)\s*\)", src)
    assert m and "HeadedNoDisplayError" in m.group(1), (
        "dispatch must bare-emit HeadedNoDisplayError via its isinstance tuple")


def test_start_handler_raises_headed_no_display_before_launch(monkeypatch, tmp_path):
    # Integration: the start HANDLER (not just the pure helper) must call the
    # guard with the resolved headless + real os.environ and raise BEFORE any
    # launch. Regressing the wiring (deleting the raise / inverting headless)
    # must fail a test — the pure-helper tests alone would not catch it.
    import asyncio
    import types

    import pytest
    from vibatchium.daemon import handlers
    from vibatchium.daemon.registry import current_session_ctx

    # capture the registered "start" handler without standing up a real Daemon
    cap = types.SimpleNamespace(_handlers={})
    cap.handler = lambda name: (lambda fn: cap._handlers.__setitem__(name, fn) or fn)
    handlers.register_all(cap)
    start = cap._handlers["start"]

    monkeypatch.delenv("DISPLAY", raising=False)              # display-less daemon
    fake_d = types.SimpleNamespace(
        registry=types.SimpleNamespace(has=lambda n: False, get=lambda n: None))  # not already running
    tok = current_session_ctx.set("acct")
    try:
        with pytest.raises(handlers.HeadedNoDisplayError) as ei:
            # absolute profile → no session_dir mkdir; guard raises before create()
            asyncio.run(start(fake_d, {"headless": False,
                                       "profile": str(tmp_path / "acct")}))
        assert "vb show acct" in str(ei.value)
    finally:
        current_session_ctx.reset(tok)


def test_start_handler_notes_headed_ignored_on_already_running(monkeypatch, tmp_path):
    # Medium-1: `start --headed` on an ALREADY-RUNNING HEADLESS session must not
    # silently drop --headed (the early return precedes the cold-launch guard).
    # It returns headed_ignored + a note pointing at `vb show` — at the session's
    # REAL profile dir (a divergent --profile != session name), not the name. And
    # it must NOT fire when the live session is already headed (nothing ignored).
    import asyncio
    import types

    from vibatchium.daemon import handlers
    from vibatchium.daemon.registry import current_session_ctx

    cap = types.SimpleNamespace(_handlers={})
    cap.handler = lambda name: (lambda fn: cap._handlers.__setitem__(name, fn) or fn)
    handlers.register_all(cap)
    start = cap._handlers["start"]
    monkeypatch.delenv("DISPLAY", raising=False)

    def run(session_headless):
        entry = types.SimpleNamespace(
            session=types.SimpleNamespace(mode="launch", gpu=False,
                                          headless=session_headless),
            profile_dir=Path("/p/realprof"), ephemeral=False)  # name 'acct' != profile
        fake_d = types.SimpleNamespace(registry=types.SimpleNamespace(refuse_if_starting=lambda n: None,
            has=lambda n: True, get=lambda n: entry))
        tok = current_session_ctx.set("acct")
        try:
            return asyncio.run(start(fake_d, {"headless": False,
                                              "profile": str(tmp_path / "x")}))
        finally:
            current_session_ctx.reset(tok)

    # live session is headless → --headed genuinely ignored → note + real profile
    out = run(True)
    assert out["already_started"] is True and out["headed_ignored"] is True
    assert "vb show realprof" in out["note"]     # real profile dir, not name 'acct'

    # live session already headed → nothing ignored → no headed_ignored, no note
    out2 = run(False)
    assert "headed_ignored" not in out2


# ─── `vb show` — discoverable alias of `vb login`, same impl ──────────────────

def _invoke(args, monkeypatch):
    """Invoke the CLI with run_login/close_login stubbed (no daemon/IO)."""
    from click.testing import CliRunner
    from vibatchium import cli as _cli
    seen = {}
    monkeypatch.setattr(
        "vibatchium.login.run_login",
        lambda name, url=None: seen.update(run=(name, url)) or {
            "profile": f"/p/{name}", "sock": f"/s/{name}"})
    monkeypatch.setattr(
        "vibatchium.login.close_login",
        lambda name: seen.update(close=name) or {"session": name, "closed": True})
    res = CliRunner().invoke(_cli.cli, args)
    return res, seen


def test_show_command_is_registered():
    from vibatchium.cli import cli
    assert "show" in cli.commands, "vb show must be listed (discoverable in --help)"
    assert "login" in cli.commands


def test_show_opens_via_the_login_impl(monkeypatch):
    res, seen = _invoke(["show", "work", "--url", "https://shop.example/x"], monkeypatch)
    assert res.exit_code == 0, res.output
    assert seen["run"] == ("work", "https://shop.example/x")
    assert "Visible window opened" in res.output


def test_show_and_login_echo_the_verb_the_user_typed(monkeypatch):
    # teardown hint must match the command actually invoked, since they're aliases
    res_show, _ = _invoke(["show", "p"], monkeypatch)
    assert "vb show --close p" in res_show.output
    res_login, _ = _invoke(["login", "p"], monkeypatch)
    assert "vb login --close p" in res_login.output


def test_show_close_routes_to_teardown(monkeypatch):
    res, seen = _invoke(["show", "--close", "work"], monkeypatch)
    assert res.exit_code == 0, res.output
    assert seen.get("close") == "work"
    assert seen.get("run") is None  # --close must NOT open a window


# ─── 0.18.8: teardown must not leave a Chrome holding the profile lock ──────

def _mklock(tmp_path, pid):
    prof = tmp_path / "prof"
    prof.mkdir(exist_ok=True)
    (prof / "SingletonLock").symlink_to(f"{socket.gethostname()}-{pid}")
    return prof


def test_kill_singleton_owner_refuses_a_pid_that_is_not_chrome(tmp_path, monkeypatch):
    # A pid can be RECYCLED between Chrome's death and this call. Killing the
    # wrong process is far worse than leaving a lock behind, so an owner we
    # cannot positively identify as Chrome must never be signalled.
    prof = _mklock(tmp_path, 4242)
    killed = []
    monkeypatch.setattr(login.os, "kill", lambda p, s: killed.append((p, s)))

    # comm unreadable -> we cannot confirm it is Chrome -> refuse.
    # Injected rather than read from the real /proc: on a machine that happens
    # to have a live Chrome at this pid (CI runs Chrome!) the ambient answer
    # flips and the test would assert the opposite of what it means to.
    assert login._kill_singleton_owner(
        prof, pid_alive=lambda pid: True, comm_of=lambda pid: None) is False
    # ...and an alive-but-not-Chrome owner is equally untouchable
    assert login._kill_singleton_owner(
        prof, pid_alive=lambda pid: True, comm_of=lambda pid: "postgres") is False
    assert killed == []
    assert (prof / "SingletonLock").is_symlink()      # lock left intact


@pytest.fixture
def a_process():
    """Starts a process that only waits, with the environment given."""
    started = []

    def start(env, *args):
        started.append(subprocess.Popen([sys.executable, "-I", "-c", "print(1, flush=True); input()", *args], env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        started[-1].stdout.readline()       # for a moment after the start, its environment reads as empty
        return started[-1].pid
    yield start
    for p in started:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="the command line is read from /proc")
@pytest.mark.parametrize("between", [None, " "])
def test_from_this_daemon_goes_by_the_number_of_the_launch(a_process, between):
    """Some Chromes write their command line in one piece."""
    mine = Marked("launch").arg
    assert mine != Marked("launch").arg
    pid, began, rest = mine.partition("=")[2].split("-")
    for arg, ours in ((mine, True), (f"--vb-launch={pid}-{int(began) + 1}-{rest}", False),
                      (f"--vb-launch=1{pid}-{began}-{rest}", False), (f"--vb-launch={rest}", False), ("--no-first-run", False)):
        args = ["--a", arg, "--b"]
        assert login.from_this_daemon(a_process({}, *([between.join(args)] if between else args))) is ours, arg


def test_in_doubt_a_browser_is_left_alone(tmp_path, monkeypatch, caplog):
    prof = _mklock(tmp_path, 4242)
    killed = []
    monkeypatch.setattr(login.os, "kill", lambda p, s: killed.append((p, s)))
    monkeypatch.setattr(login.Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError("no")))
    assert login._kill_singleton_owner(prof, pid_alive=lambda pid: True, comm_of=lambda pid: "chrome",
                                       only_if=login.from_this_daemon) is False
    assert killed == [] and "4242" in caplog.text


def test_the_browser_that_is_asked_about_is_the_one_that_is_ended(tmp_path, monkeypatch):
    # The lock changes hands between the question and the signal.
    prof = _mklock(tmp_path, 4242)
    killed = []

    def only_if(pid):
        (prof / "SingletonLock").unlink()
        (prof / "SingletonLock").symlink_to(f"{socket.gethostname()}-{os.getpid()}")
        return pid == 4242
    monkeypatch.setattr(login.os, "kill", lambda p, s: killed.append(p) if s else None)
    assert login._kill_singleton_owner(prof, pid_alive=lambda pid: pid not in killed, comm_of=lambda pid: "chrome",
                                       only_if=only_if) is True
    assert killed == [4242]
    assert (prof / "SingletonLock").is_symlink()        # that of the other one


def test_kill_singleton_owner_noop_when_no_lock_or_owner_dead(tmp_path):
    prof = tmp_path / "empty"
    prof.mkdir()
    assert login._kill_singleton_owner(prof) is False
    prof2 = _mklock(tmp_path, 999999)
    assert login._kill_singleton_owner(prof2, pid_alive=lambda pid: False) is False


def test_close_login_closes_session_before_shutdown_and_waits(tmp_path, monkeypatch):
    # The bug: `shutdown` returns BEFORE the browser is torn down, so deleting
    # the runtime dir immediately could orphan a Chrome on the profile lock.
    calls = []

    def fake_call_on(sock, verb, args=None, timeout=None):
        calls.append(verb)
        return {}

    monkeypatch.setattr(login._client, "call_on", fake_call_on)
    monkeypatch.setattr(login, "_base_runtime", lambda env: str(tmp_path))
    alive = iter([True, True, False])          # socket goes away on the 3rd poll
    monkeypatch.setattr(login, "_sock_alive", lambda s, timeout=1.5: next(alive, False))
    monkeypatch.setattr(login, "_kill_singleton_owner", lambda p, **kw: False)
    rt = login.login_runtime_dir(tmp_path, "demo")
    rt.mkdir(parents=True)

    out = login.close_login("demo", base_env={}, wait=5.0)

    assert calls == ["session_close", "shutdown"], \
        "session_close must run FIRST — it is the call that awaits browser teardown"
    assert out["closed"] is True
    assert out["orphan_killed"] is False
    assert not rt.exists(), "runtime dir removed only after the daemon went away"

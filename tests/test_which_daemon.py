"""Which daemon a command uses, and what it says if a folder is gone or a profile is open elsewhere."""
from __future__ import annotations

import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.local_site import Site
from tests.test_update_under_a_daemon import older, update
from vibatchium import client, login
from vibatchium.client import DaemonError
from vibatchium.daemon import paths
from vibatchium.daemon.freeze import _starttime
from vibatchium.sdk import IsolatedDaemon

USERS = Path(f"/run/user/{os.getuid()}")
REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir


def vb(*args, **env):
    """A command line with a HOME of its own. A value of None takes a variable away."""
    env = {k: v for k, v in {**os.environ, **env}.items() if v is not None}
    return subprocess.run([sys.executable, "-P", "-m", "vibatchium.cli", *args], env=env, capture_output=True, text=True,
                          timeout=60)


# ─── the folder ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("named", [None, ""])
def test_without_the_setting_it_is_the_folder_of_the_user(monkeypatch, tmp_path, named):
    monkeypatch.setattr(paths, "_users_runtime_dir", lambda: tmp_path)
    assert paths._cache_dir(named) == tmp_path / "vibatchium"
    monkeypatch.setattr(paths, "_users_runtime_dir", lambda: None)      # Docker, a Mac
    assert paths._cache_dir(named) == paths.HOME_CACHE_DIR


@pytest.fixture
def stays(monkeypatch, tmp_path):
    """The user lingers."""
    (tmp_path / pwd.getpwuid(os.getuid()).pw_name).touch()
    monkeypatch.setattr(paths, "_LINGERING", tmp_path)
    return tmp_path


@pytest.mark.skipif(not USERS.is_dir(), reason="no folder of the user here")
@pytest.mark.parametrize("lingers, writable, runs, there", [
    (True, True, False, True), (False, True, False, False), (True, False, False, False),
    (False, True, True, True), (False, False, True, True)])
def test_the_folder_of_the_user_only_if_a_daemon_runs_or_can_stay_there(monkeypatch, stays, lingers, writable, runs, there):
    monkeypatch.setenv("HOME", REAL_HOME)
    monkeypatch.setattr(paths, "_LINGERING", stays if lingers else stays / "nobody")
    monkeypatch.setattr(paths.os, "access", lambda *a: writable)
    monkeypatch.setattr(paths, "answers", lambda sock: runs and sock == USERS / "vibatchium/daemon.sock")
    assert paths._users_runtime_dir() == (USERS if there else None)


def test_who_answers(tmp_path):
    sock = tmp_path / "s"
    assert not paths.answers(sock) and not paths.answers(tmp_path / "no/such/s")
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(sock))
        assert not paths.answers(sock)
        s.listen(0)
        assert all(paths.answers(sock) for _ in range(3))       # nobody takes the calls: it is busy
    assert not paths.answers(sock)


@pytest.mark.skipif(not USERS.is_dir(), reason="no folder of the user here")
def test_the_folder_of_the_user_only_with_the_users_own_home(monkeypatch, tmp_path, stays):
    monkeypatch.setenv("HOME", REAL_HOME)
    assert paths._users_runtime_dir() == USERS
    monkeypatch.setenv("HOME", str(tmp_path))       # another vb, with profiles of its own
    assert paths._users_runtime_dir() is None


def test_the_folder_of_the_user_has_to_be_the_users(monkeypatch, stays):
    monkeypatch.setenv("HOME", REAL_HOME)
    monkeypatch.setattr(paths.Path, "is_dir", lambda self: True)
    monkeypatch.setattr(paths.Path, "stat", lambda self, **_: os.stat_result((0o40700, 1, 1, 1, os.getuid() + 1, 0, 0, 0, 0, 0)))
    assert paths._users_runtime_dir() is None


def test_a_folder_that_is_named(tmp_path):
    assert paths._cache_dir(str(tmp_path)) == tmp_path / "vibatchium"
    assert paths._cache_dir(str(tmp_path / "gone")) == tmp_path / "gone" / "vibatchium"
    for after_su in ("/run/user/999999", "/run/user/999999/"):
        assert paths._cache_dir(after_su) == paths.HOME_CACHE_DIR


# ─── a folder that is gone ──────────────────────────────────────────────


@pytest.mark.parametrize("folder, says", [
    ("vblogin-my_shop", ["the window my.shop is closed", "`env -u XDG_RUNTIME_DIR vb show my.shop`"]),
    ("vblogin-other", ["the window other is closed"]),
    ("elsewhere", ["there is no such folder", "unset XDG_RUNTIME_DIR"])])
def test_no_daemon_for_a_folder_that_is_gone(tmp_path, folder, says):
    (tmp_path / ".config/vibatchium/profiles/my.shop").mkdir(parents=True)
    gone = tmp_path / folder
    out = vb("url", HOME=str(tmp_path), XDG_RUNTIME_DIR=str(gone), XDG_STATE_HOME=None)
    assert out.returncode == 1 and all(s in out.stderr for s in [*says, str(gone)]), out.stderr
    assert "Traceback" not in out.stderr
    daemon = subprocess.run(client.DAEMON_CMD, capture_output=True, text=True, timeout=30,
                            env={**os.environ, "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(gone)})
    assert daemon.returncode == 1 and says[0] in daemon.stderr
    assert not gone.exists() and not (tmp_path / ".cache/vibatchium/daemon.sock").exists()


def test_a_shell_in_a_window_opens_others_beside_it(tmp_path):
    """Its folder came back with the next window, and then other commands there started a second daemon."""
    for shell in (tmp_path, tmp_path / "vblogin-x", tmp_path / "vblogin-x/"):
        assert login._base_runtime({"XDG_RUNTIME_DIR": str(shell)}) == str(tmp_path)
    gone = tmp_path / "gone"
    with pytest.raises(DaemonError, match="there is no such folder"):
        login.run_login("x", base_env={"XDG_RUNTIME_DIR": str(gone), "DISPLAY": ":0"})
    assert not gone.exists()


# ─── a daemon in ~/.cache ───────────────────────────────────────────────


@pytest.fixture
def places(monkeypatch, tmp_path):
    """Opens and closes the two places. The caller has no XDG_RUNTIME_DIR, and /run/user/UID is there."""
    at = {name: tmp_path / name / "vibatchium/daemon.sock" for name in ("new", "old")}
    monkeypatch.setattr(client, "NAMED", None)
    monkeypatch.setattr(client, "SOCK_PATH", at["new"])
    monkeypatch.setattr(paths, "HOME_CACHE_DIR", at["old"].parent)
    monkeypatch.setattr(paths, "_users_runtime_dir", lambda: tmp_path / "new")
    lines = {}

    def opened(name):
        at[name].parent.mkdir(parents=True)
        lines[name] = socket.socket(socket.AF_UNIX)
        lines[name].bind(str(at[name]))
        lines[name].listen(20)

    def closed(name):
        lines.pop(name).close()
    yield at, opened, closed
    for line in lines.values():
        line.close()


def test_a_daemon_in_the_home_folder_is_used_until_it_ends(places, monkeypatch):
    at, opened, closed = places
    assert client.socket_path() == at["new"] and not client.daemon_is_running()
    opened("old")
    monkeypatch.setattr(client, "spawn_daemon", lambda: pytest.fail("started a second one"))
    assert client.socket_path() == at["old"] and client.daemon_is_running()
    opened("new")       # the job has its sessions in the other one
    assert client.socket_path() == at["old"]
    closed("old")       # its file is still there
    assert client.socket_path() == at["new"] and client.daemon_is_running()


def test_whoever_says_the_folder_isnt_sent_to_another_one(places, monkeypatch):
    at, opened, _ = places
    opened("old")
    monkeypatch.setattr(client, "NAMED", str(at["new"].parents[1]))
    assert client.socket_path() == at["new"]


def test_the_folder_of_the_user_goes_also_if_it_is_named(places, monkeypatch):
    """A shell in tmux outlives the logout. New commands in it use ~/.cache then."""
    at, opened, _ = places
    monkeypatch.setattr(client, "NAMED", "/run/user/999999")
    assert client.socket_path() == at["old"]
    opened("new")
    assert client.socket_path() == at["new"]


@pytest.mark.parametrize("named", [True, False])
def test_the_daemon_for_everybody_knows_its_folder(places, monkeypatch, tmp_path, named):
    seen = {}

    class Popen:
        def __init__(self, cmd, env, **_):
            seen.update(env)

        def poll(self):
            return 0
    (tmp_path / "new").mkdir()
    monkeypatch.setattr(client.subprocess, "Popen", Popen)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/as/it/was")
    if named:
        monkeypatch.setattr(client, "NAMED", str(tmp_path / "new"))
    with pytest.raises(DaemonError):
        client.spawn_daemon()
    assert seen["XDG_RUNTIME_DIR"] == ("/as/it/was" if named else str(tmp_path / "new"))


# ─── a profile that is open elsewhere ───────────────────────────────────


@pytest.fixture
def site():
    s = Site({"/": "<title>t</title><p>hello page</p>"})
    yield s
    s.close()


@pytest.mark.parametrize("headless", [True, False])
@pytest.mark.parametrize("folder, says", [("vblogin-s", "in the `vb show` window of 's'"), ("run", "in another vb daemon")])
def test_who_has_the_profile(site, tmp_path_factory, folder, says, headless):
    if not headless and not os.environ.get("DISPLAY"):
        pytest.skip("no display")
    short = tmp_path_factory.mktemp("d")
    with IsolatedDaemon(runtime_dir=short / folder) as first, IsolatedDaemon(home=first.home) as second:
        first.call("go", {"url": site.url + "/", "_session": "s"})
        with pytest.raises(DaemonError) as refused:
            second.call("start", {"headless": headless, "_session": "s"})
        text = str(refused.value)
        assert "the profile 's' is already open" in text and says in text and "Call log" not in text, text
        use, close = (shlex.split(text.split(f"To {what} it")[1].split("`")[1]) for what in ("use", "close"))
        window = folder.startswith("vblogin-")
        assert use[0] == f"XDG_RUNTIME_DIR={first.runtime_dir}"
        assert close[0] == (f"XDG_RUNTIME_DIR={short}" if window else use[0])
        out = vb(*use[2:-1], "text", HOME=str(first.home), XDG_RUNTIME_DIR=use[0].partition("=")[2])
        assert out.stdout.strip() == "hello page", out.stderr
        # From a shell with a folder of its own. Both commands close it there.
        out = vb(*close[2:], HOME=str(first.home), XDG_RUNTIME_DIR=close[0].partition("=")[2])
        assert out.returncode == 0 and not (window and (short / folder).exists()), out.stderr
        second.call("go", {"url": site.url + "/", "_session": "s"})


@pytest.mark.parametrize("binary", [None, "/usr/bin/google-chrome"])        # that one writes over its environment
def test_two_daemons_with_the_same_settings(site, tmp_path_factory, monkeypatch, binary):
    """Such as one from before a logout, in ~/.cache, and one from after the next login."""
    if binary and not os.path.exists(binary):
        pytest.skip(f"no {binary}")
    home = tmp_path_factory.mktemp("h")
    first = second = None
    folder, more = home / "run", {"browser_binary": binary} if binary else {}
    env = {**os.environ, "HOME": str(home), "XDG_RUNTIME_DIR": "/run/user/999999", "VIBATCHIUM_WARM": "off"}
    try:
        first = subprocess.Popen(client.DAEMON_CMD, env=env, start_new_session=True)
        sock = home / ".cache/vibatchium/daemon.sock"
        _until(lambda: paths.answers(sock))
        client.call_on(sock, "start", {"profile": str(home / ".config/vibatchium/profiles/work"), **more}, session="other")
        with IsolatedDaemon(home=home, runtime_dir=folder) as second:
            with pytest.raises(DaemonError) as refused:
                second.call("start", {"_session": "work", **more})
            there = f"XDG_RUNTIME_DIR={home}/.cache vb"
            assert f"`{there} --session other ...`" in str(refused.value) and "kill" not in str(refused.value)
            assert f"`{there} session close other`" in str(refused.value)
            out = vb("--session", "other", "url", HOME=str(home), XDG_RUNTIME_DIR=f"{home}/.cache")
            assert out.returncode == 0, out.stderr
            client.call_on(sock, "session_close", {"name": "other"})
            second.call("start", {"_session": "work", **more})
    finally:
        if first:
            first.kill()
            first.wait()


def _until(true, limit=20):
    end = time.monotonic() + limit
    while not true():
        assert time.monotonic() < end
        time.sleep(0.1)


@pytest.mark.skipif(not os.path.exists("/usr/bin/google-chrome"), reason="no /usr/bin/google-chrome")
def test_a_browser_that_hangs_is_ended_also_without_an_environment(tmp_path):
    """This Chrome can write its command line over its environment, so that can't say whose it is."""
    with IsolatedDaemon() as d:
        d.call("start", {"_session": "s", "browser_binary": "/usr/bin/google-chrome"})
        pid = login.parse_singleton_pid(os.readlink(d.home / ".config/vibatchium/profiles/s/SingletonLock"))
        os.kill(pid, 19)
        client.call_on(d._sock_path, "session_close", {"name": "s"}, timeout=90)
        _until(lambda: not os.path.exists(f"/proc/{pid}"))


ME = f"{os.getpid()}-{_starttime(os.getpid())}"


def _open(monkeypatch, tmp_path, cmd=b"chrome\0--vb-launch=1234abcd\0", env=None):
    prof = tmp_path / "work"
    prof.mkdir()
    (prof / "SingletonLock").symlink_to(f"{socket.gethostname()}-{os.getpid()}")
    monkeypatch.setattr(login, "_cmdline", lambda pid: cmd + b"--user-data-dir=" + os.fsencode(prof))
    if env is not None:
        monkeypatch.setattr(login.Path, "read_bytes", lambda self: b"\0".join(f"{k}={v}".encode() for k, v in env.items()))
    return login.who_has_open(prof)


def test_who_has_the_profile_else(monkeypatch, tmp_path):
    def who(**more):
        with monkeypatch.context() as m:
            (tmp_path / str(len(list(tmp_path.iterdir())))).mkdir()
            return _open(m, max(tmp_path.iterdir()), **more)
    assert f"vb didn't start (pid {os.getpid()})" in who(cmd=b"chrome\0")
    for between in ("\0", " "):
        assert "left behind" in who(cmd=f"chrome{between}--vb-launch={ME}-ab{between}".encode())
        assert "left behind" in who(cmd=f"chrome{between}--vb-launch={os.getppid()}-1-ab{between}".encode())      # that one is over
        text = who(cmd=f"chrome{between}--vb-launch={os.getppid()}-{_starttime(os.getppid())}-ab{between}".encode())
        assert f"in another vb daemon (pid {os.getppid()})" in text and "kill" not in text
    # One from before 0.28, whatever its environment is.
    for env in ({}, {"HOME": "/h"}, {k: os.environ[k] for k in ("HOME", "XDG_RUNTIME_DIR")}):
        text = who(env=env)
        assert "isn't known" in text and "kill" not in text and "`vb daemon list`" in text
    assert login.who_has_open(tmp_path) is None


# ─── a program that runs long, while daemons come and go ────────────────


# Python loads this first: /run/user/UID and the list of who lingers are folders of the test, and HOME is the user's own.
FAKE_BOX = """
import importlib.machinery as m, os
plain = m.SourceFileLoader.get_data
def get_data(self, path):
    data = plain(self, path)
    if "/vibatchium/" in path and path.endswith(".py"):
        for real, here in ((b"/run/user/{os.getuid()}", "user"), (b"/run/user/{uid}", "user"), (b"/var/lib/systemd/linger", "linger")):
            data = data.replace(real, os.fsencode(os.path.join(os.environ["BOX"], here)))
        data = data.replace(b"user.pw_dir", b"Path.home()")
    return data
m.SourceFileLoader.get_data = get_data
"""
PROGRAM = """
import json, sys
from vibatchium import client, fspolicy
print("ready", flush=True)
for line in sys.stdin:
    try:
        said = client.call(line.strip()) if line.strip() != "roots" else fspolicy.agent_scope()["roots"]
    except Exception as exc:
        said = {"error": str(exc)}
    print(json.dumps(said), flush=True)
"""


class Box:
    """A computer with a user who can log in and out, and no daemon but its own."""

    def __init__(self, folder):
        self.home, self.user = folder, folder / "user"
        (folder / "site").mkdir()
        (folder / "site/sitecustomize.py").write_text(FAKE_BOX)
        self.env = {**os.environ, "HOME": str(folder), "BOX": str(folder), "VIBATCHIUM_WARM": "off",
                    "PYTHONPYCACHEPREFIX": str(folder / "pyc"),
                    "PYTHONPATH": os.pathsep.join([str(folder / "site"), str(Path(client.__file__).parents[1])])}
        for name in ("XDG_RUNTIME_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
            self.env.pop(name, None)
        self.old, self.new = folder / ".cache/vibatchium/daemon.sock", self.user / "vibatchium/daemon.sock"
        self.programs, self.daemons = [], []

    def login(self):
        """The user logs in and uses vb."""
        self.user.mkdir(mode=0o700)
        return self.daemon(XDG_RUNTIME_DIR=str(self.user))

    def daemon(self, **env):
        self.daemons.append(d := subprocess.Popen(client.DAEMON_CMD, env={**self.env, **env}, start_new_session=True))
        sock = self.new if "XDG_RUNTIME_DIR" in env else self.old
        _until(lambda: paths.answers(sock))
        return d.pid

    def lingers(self):
        self.user.mkdir(mode=0o700, exist_ok=True)
        (self.home / "linger").mkdir()
        (self.home / "linger" / pwd.getpwuid(os.getuid()).pw_name).touch()

    def logout(self):
        self.end(self.new)
        shutil.rmtree(self.user)

    def end(self, sock):
        pid = int((sock.parent / "daemon.pid").read_text())
        client.call_on(sock, "shutdown")
        for d in self.daemons:
            if d.pid == pid:
                d.wait(20)
        _until(lambda: not login._pid_alive(pid))

    def program(self, **env):
        """An MCP server, a bot. It gives back what asks it for a command."""
        p = subprocess.Popen([sys.executable, "-P", "-c", PROGRAM], env={**self.env, **env}, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.programs.append(p)
        assert p.stdout.readline() == "ready\n"

        def ask(cmd):
            p.stdin.write(cmd + "\n")
            p.stdin.flush()
            return json.loads(p.stdout.readline())
        return ask

    def vb(self, *args, **env):
        return subprocess.run([sys.executable, "-P", "-m", "vibatchium.cli", *args], env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)


@pytest.fixture
def box(tmp_path_factory):
    b = Box(tmp_path_factory.mktemp("b"))
    yield b
    for p in b.programs:
        p.communicate()
    for sock in (b.old, b.new):
        if paths.answers(sock):
            b.end(sock)


def test_a_daemon_that_comes_later_is_found(box):
    """A program starts while no daemon runs, then the user logs in and starts one."""
    ask, mcp = box.program(), box.program()
    pid = box.login()
    assert ask("status").get("pid") == pid
    assert str(box.user / "vibatchium/screenshots") in mcp("roots")       # where that daemon saves pictures
    box.logout()
    assert ask("status")["pid"] != pid and paths.answers(box.old)         # one of its own again


def test_the_folder_goes_at_the_logout(box):
    box.login()
    ask = box.program()
    box.logout()
    said = ask("status")
    assert "error" not in said, said
    assert said["pid"] == int((box.old.parent / "daemon.pid").read_text())
    assert not box.user.exists()


def test_a_folder_that_is_named_and_goes_is_still_missed(box):
    (gone := box.home / "vblogin-w").mkdir()
    ask = box.program(XDG_RUNTIME_DIR=str(gone))
    shutil.rmtree(gone)
    assert "the window w is closed" in ask("status")["error"]
    assert not gone.exists() and not paths.answers(box.old)


def test_who_lingers_gets_the_daemon_for_everybody(box):
    ask = box.program()
    box.lingers()
    pid = ask("status").get("pid")
    assert pid and box.vb("--json", "status", XDG_RUNTIME_DIR=str(box.user)).stdout.count(f'"pid": {pid}') == 1
    assert b"XDG_RUNTIME_DIR=" + os.fsencode(box.user) in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")


def test_a_job_stays_with_its_session(box):
    """Each step of a job is a command of its own, and between two of them the user logs in and starts a daemon."""
    assert box.vb("--session", "job", "start").returncode == 0
    ask = box.program()
    box.login()
    out = box.vb("--session", "job", "url")
    assert out.returncode == 0 and out.stdout.strip() == "about:blank", out.stderr
    shot = box.vb("--session", "job", "screenshot")
    assert shot.returncode == 0 and Path(shot.stdout.strip()).is_file(), (shot.stdout, shot.stderr)
    assert ask("status")["pid"] == int((box.old.parent / "daemon.pid").read_text())
    box.end(box.old)
    assert ask("status")["pid"] == int((box.new.parent / "daemon.pid").read_text())


@pytest.mark.parametrize("users", ["login", "lingers"])
def test_a_daemon_that_is_started_directly_is_in_the_home_folder(box, users):
    """It doesn't choose: whoever starts it waits for it, and a program from before 0.28 does that in ~/.cache."""
    getattr(box, users)()
    pid = box.daemon()
    assert int((box.old.parent / "daemon.pid").read_text()) == pid
    assert paths.answers(box.new) == (users == "login")


@pytest.mark.parametrize("users", ["login", "lingers"])
def test_a_program_from_before_the_update_gets_its_daemon(box, users):
    """It has the client of 0.27.0 in its memory, and starts the daemon from the new files."""
    (box.home / "lib").mkdir()
    older(box.home / "lib")
    ask = box.program(PYTHONPATH=os.pathsep.join([str(box.home / "site"), str(box.home / "lib")]))
    update(box.home / "lib")
    getattr(box, users)()
    said = ask("status")
    assert "error" not in said, said
    assert said["pid"] == int((box.old.parent / "daemon.pid").read_text())
    assert f'"pid": {said["pid"]}' in box.vb("--json", "status").stdout       # new commands go to that one


def test_a_profile_that_a_service_has_open(box):
    """Its daemon was started without the setting, and it has the browser from before the first command."""
    box.lingers()
    box.daemon(VIBATCHIUM_WARM="opportunistic")
    client.call_on(box.old, "session_new", {"name": "shop"})
    _until(lambda: login.chrome_running(box.home / ".config/vibatchium/profiles/shop"))
    (box.home / "mine").mkdir()
    private = {"XDG_RUNTIME_DIR": str(box.home / "mine")}
    try:
        text = box.vb("--session", "shop", "start", **private).stderr
        there = f"XDG_RUNTIME_DIR={box.home}/.cache vb"
        assert f"`{there} --session shop ...`" in text and f"`{there} session close shop`" in text, text
        assert box.vb("session", "close", "shop", XDG_RUNTIME_DIR=f"{box.home}/.cache").returncode == 0
        out = box.vb("--session", "shop", "start", **private)
        assert out.returncode == 0, out.stderr
    finally:
        box.vb("shutdown", **private)

"""Which daemon a command uses, and what it says if a folder is gone or a profile is open elsewhere."""
from __future__ import annotations

import os
import pwd
import shlex
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.local_site import Site
from vibatchium import client, login
from vibatchium.client import DaemonError
from vibatchium.daemon import paths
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


@pytest.mark.skipif(not USERS.is_dir(), reason="no folder of the user here")
def test_the_folder_of_the_user_only_with_the_users_own_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", REAL_HOME)
    assert paths._users_runtime_dir() == USERS
    monkeypatch.setenv("HOME", str(tmp_path))       # another vb, with profiles of its own
    assert paths._users_runtime_dir() is None


def test_the_folder_of_the_user_has_to_be_the_users(monkeypatch):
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


def test_a_folder_that_goes_while_a_client_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "SOCK_PATH", tmp_path / "vblogin-x/vibatchium/daemon.sock")
    monkeypatch.setattr(paths, "CACHE_DIR", tmp_path / "vblogin-x/vibatchium")
    monkeypatch.setattr(client.subprocess, "Popen", lambda *a, **k: pytest.fail("started a daemon"))
    with pytest.raises(DaemonError, match="the window x is closed"):
        client.call("url")


# ─── a daemon from before, in the old place ─────────────────────────────


@pytest.fixture
def places(monkeypatch, tmp_path):
    """Opens and closes the two places."""
    at = {"new": tmp_path / "new.sock", "old": tmp_path / "old.sock"}
    monkeypatch.setattr(client, "SOCK_PATH", at["new"])
    monkeypatch.setattr(client, "OLD_SOCK_PATH", at["old"])
    lines = {}

    def opened(name):
        lines[name] = socket.socket(socket.AF_UNIX)
        lines[name].bind(str(at[name]))
        lines[name].listen(20)

    def closed(name):
        lines.pop(name).close()
    yield at, opened, closed
    for line in lines.values():
        line.close()


def test_an_older_daemon_is_used_until_it_ends(places, monkeypatch):
    at, opened, closed = places
    assert client.socket_path() == at["new"] and not client.daemon_is_running()
    opened("old")
    monkeypatch.setattr(client, "spawn_daemon", lambda: pytest.fail("started a second one"))
    assert client.socket_path() == at["old"] and client.daemon_is_running()
    closed("old")       # its file is still there
    assert client.socket_path() == at["new"] and not client.daemon_is_running()


def test_the_daemon_in_the_right_place_comes_first(places):
    at, opened, _ = places
    opened("old")
    opened("new")
    assert client.socket_path() == at["new"]


def test_whoever_says_the_folder_isnt_sent_to_the_old_place(places, monkeypatch):
    at, opened, _ = places
    opened("old")
    monkeypatch.setattr(client, "OLD_SOCK_PATH", None)
    assert client.socket_path() == at["new"]


@pytest.mark.parametrize("unset", [True, False])
def test_the_daemon_for_everybody_knows_its_folder(places, monkeypatch, tmp_path, unset):
    seen = {}

    class Popen:
        def __init__(self, cmd, env, **_):
            seen.update(env)

        def poll(self):
            return 0
    monkeypatch.setattr(client.subprocess, "Popen", Popen)
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path / "vibatchium")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/as/it/was")
    if not unset:
        monkeypatch.setattr(client, "OLD_SOCK_PATH", None)
    with pytest.raises(DaemonError):
        client.spawn_daemon()
    assert seen["XDG_RUNTIME_DIR"] == (str(tmp_path) if unset else "/as/it/was")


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
        assert use[0] == close[0] == f"XDG_RUNTIME_DIR={first.runtime_dir}" or close[:3] == ["vb", "show", "--close"]
        out = vb(*use[2:-1], "text", HOME=str(first.home), XDG_RUNTIME_DIR=use[0].partition("=")[2])
        assert out.stdout.strip() == "hello page", out.stderr
        if close[0] != "vb":
            assert vb(*close[2:], HOME=str(first.home), XDG_RUNTIME_DIR=close[0].partition("=")[2]).returncode == 0
            second.call("go", {"url": site.url + "/", "_session": "s"})


def _open(monkeypatch, tmp_path, cmd=b"chrome\0--vb-launch=1\0", env=None):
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
    assert "without XDG_RUNTIME_DIR" in who(env={"HOME": "/h"})
    assert "left behind" in who(env={k: os.environ[k] for k in ("HOME", "XDG_RUNTIME_DIR")})
    assert login.who_has_open(tmp_path) is None

"""A Chrome that hangs while it starts blocks only itself. With a browser that only sleeps, and one
that is slow. Real Chrome beside them, and a private daemon."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from vibatchium.client import DaemonError
from vibatchium.daemon.freeze import _cmdline_args
from vibatchium.sdk import IsolatedDaemon

from .local_site import WORDS, Site

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="looks into /proc")
CHROME = "google-chrome"


class Rig:
    """`rig(cmd, session, **args)`. The browsers `hangs` and `slow` note each of their starts."""

    def __init__(self, tmp_path, site, **env) -> None:
        self.site, self.log = site, tmp_path / "starts"
        self.log.touch()
        self.hangs = self._browser(tmp_path / "hangs", "sleep 7777 & wait")
        self.slow = self._browser(tmp_path / "slow", f'sleep 4; echo "up $(date +%s.%N) $*" >> {self.log}; exec {CHROME} "$@"')
        # Its helper holds the lines to the driver open, so the driver doesn't notice the end.
        self.dies = self._browser(tmp_path / "dies", "sleep 7777 & sleep 1.5; exit 1")
        self.ends = self._browser(tmp_path / "ends", "exit 1")
        self.daemon = IsolatedDaemon(extra_env={"VIBATCHIUM_PLUGINS": "0", **env}, warm="VIBATCHIUM_WARM" in env).start()
        self.pool = ThreadPoolExecutor(8)

    def _browser(self, path, does):
        path.write_text(f'#!/bin/bash\necho "start $(date +%s.%N) $*" >> {self.log}\n{does}\n')
        path.chmod(0o755)
        return str(path)

    def __call__(self, cmd, session="default", **args):
        return self.daemon.call(cmd, args, session=session, timeout=150)

    def later(self, cmd, session="default", **args):
        """The answer, or the text of the error, and how long it took."""
        def run():
            began = time.monotonic()
            try:
                out = self(cmd, session, **args)
            except DaemonError as exc:
                out = str(exc)
            return out, time.monotonic() - began
        return self.pool.submit(run)

    def pin(self, session, binary):
        folder = self.daemon.home / ".config/vibatchium/profiles" / session
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "browser.json").write_text(json.dumps({"path": binary}))

    def starts(self, kind="start"):
        return [line for line in self.log.read_text().splitlines() if line.startswith(kind)]

    def launches(self, name, kind="start"):
        """Those of this session, without the one that is only asked for its user agent."""
        return [line for line in self.starts(kind) if f"--user-data-dir={self.daemon.home}/.config/vibatchium/profiles/{name}" in line]

    def wait_for_a_start(self, n=1):
        end = time.monotonic() + 20
        while len(self.starts()) < n:
            assert time.monotonic() < end
            time.sleep(0.05)

    def sleepers(self):
        """What is left of browsers that hang."""
        out = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            with contextlib.suppress(OSError):
                args = open(f"/proc/{pid}/cmdline").read()
                if self.hangs in args or "7777" in args and self._ours(pid):
                    out.append(int(pid))
        return out

    def _ours(self, pid):
        with contextlib.suppress(OSError):
            return f"HOME={self.daemon.home}" in open(f"/proc/{pid}/environ").read()

    def none_left(self, within_s):
        end = time.monotonic() + within_s
        while (left := self.sleepers()) and time.monotonic() < end:
            time.sleep(0.2)
        return not left

    def free(self, name, within_s):
        """Closing is answered at once, and soon the name can be used again."""
        end = time.monotonic() + within_s
        while "starting" in self.session(name) and time.monotonic() < end:
            time.sleep(0.2)
        return "starting" not in self.session(name)

    def session(self, name):
        return next((s for s in self("session_list")["sessions"] if s["name"] == name), {})

    def close(self):
        self.daemon.stop()
        self.pool.shutdown(wait=False)
        for pid in self.sleepers():
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


@pytest.fixture(scope="module")
def site():
    site = Site({"/one": f"<title>one</title>{WORDS}"})
    yield site
    site.close()


@pytest.fixture
def rig(tmp_path, site, request):
    rig = Rig(tmp_path, site, **getattr(request, "param", {}))
    yield rig
    rig.close()


def _quick(rig, limit, cmd, session="default", **args):
    began = time.monotonic()
    out = rig(cmd, session, **args)
    assert time.monotonic() - began < limit, (cmd, time.monotonic() - began)
    return out


def test_the_other_sessions_go_on(rig):
    rig("start", "works", headless=True)
    hanging = rig.later("start", "stuck", headless=True, browser_binary=rig.hangs)
    rig.wait_for_a_start()
    assert rig.session("stuck")["starting"] is True and "starting" not in rig.session("works")
    for cmd, args in (("text", {}), ("click", {"target": "#a"}), ("wait_selector", {"selector": "#a"})):
        assert "'stuck' is just starting" in rig.later(cmd, "stuck", **args).result(5)[0]
    _quick(rig, 1, "session_list")
    assert _quick(rig, 20, "go", "other", url=rig.site.url + "/one")["title"] == "one"
    assert "words" in _quick(rig, 20, "explore", url=rig.site.url + "/one")["text"]
    _quick(rig, 5, "session_close", "works", name="works")
    assert not hanging.done()
    # Closing it is answered at once, and nothing is left of it.
    out = _quick(rig, 1, "session_close", name="stuck")
    assert out["closed"] is True
    error, _ = hanging.result(30)
    assert "'stuck' was closed while its browser was starting" in error
    assert rig.none_left(5) and rig.free("stuck", 5)
    time.sleep(1)
    assert len(rig.starts()) == 1       # it was asked for its user agent, and then nobody wanted it any more


def test_the_command_line_says_that_it_starts(rig):
    def vb(*args):
        out = subprocess.run([sys.executable, "-m", "vibatchium.cli", *args], capture_output=True, text=True, timeout=30,
                             env={**os.environ, "HOME": str(rig.daemon.home), "XDG_RUNTIME_DIR": str(rig.daemon.runtime_dir)})
        assert out.returncode == 0, out
        return out.stdout + out.stderr
    hanging = rig.later("start", "stuck", headless=True, browser_binary=rig.hangs)
    rig.wait_for_a_start()
    line = next(x for x in vb("session", "list").splitlines() if " stuck " in x)
    assert "[starting]" in line
    assert "stuck" not in vb("session", "prune", "--pattern", "stuck", "--dry-run")
    rig("session_close", name="stuck")
    assert "is still ending" in rig.later("start", "stuck", headless=True).result(10)[0]
    hanging.result(30)
    time.sleep(2)
    assert "[stopped]" in next(x for x in vb("session", "list").splitlines() if " stuck " in x)


@pytest.fixture
def silent():
    """An address that takes the connection and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"


def test_an_attach_without_an_answer_blocks_only_itself(rig, silent):
    # The profile of the same name is in use, by a session of another name: that one stays.
    rig("start", "user", headless=True, profile="mine")
    attach = rig.later("attach", "mine", cdp_url=silent)
    time.sleep(0.5)
    assert rig.session("mine")["starting"] is True
    # It takes no place from those that start a Chrome.
    starts = [rig.later("start", f"s{n}", headless=True) for n in range(3)]
    assert all(s.result(20)[0]["started"] for s in starts)
    out = _quick(rig, 1, "session_close", name="mine")
    assert out["closed"] is True and "goes on running" in out["note"]       # it isn't vb's
    error, took = attach.result(20)
    assert "'mine' was closed while vb was connecting" in error and took < 5, (error, took)
    assert rig("go", "user", url=rig.site.url + "/one")["title"] == "one"
    assert "starting" not in rig.session("mine")
    assert rig("status")["running_sessions"] == ["s0", "s1", "s2", "user"]
    # Nor does it hold up the end of the daemon.
    attach = rig.later("attach", "mine", cdp_url=silent)
    time.sleep(0.5)
    rig("shutdown")
    assert "was closed while" in attach.result(20)[0]
    rig.daemon._proc.wait(15)


def test_a_browser_that_ends_while_it_starts(rig):
    first = rig.later("start", "one", headless=True, browser_binary=rig.dies)
    second = rig.later("start", "two", headless=True, browser_binary=rig.dies)
    rig.wait_for_a_start()
    # It isn't held up by those two, which start as many at once as vb allows.
    third = rig.later("start", "three", headless=True)
    for start in (first, second):
        error, took = start.result(60)
        assert "ended while it was starting" in error and took < 20, (error, took)
    out, took = third.result(30)
    assert out["started"] and took < 20, took
    assert rig.none_left(3) and rig.free("one", 3) and rig("session_list")["budgets"]["persistent"]["used"] == 1
    # The driver goes on with the old start for minutes, and vb ends whatever still comes of it. The next
    # browser on that profile is none of that.
    assert rig("start", "one", headless=True, browser_binary="")["started"]
    time.sleep(5)
    assert rig("go", "one", url=rig.site.url + "/one")["title"] == "one"


@pytest.mark.parametrize("binary", ["dies", "ends"])
def test_a_throwaway_start_that_fails_leaves_no_folder(rig, binary):
    folder = rig.daemon.home / ".config/vibatchium/profiles/tmp"
    error, _ = rig.later("start", "tmp", headless=True, ephemeral=True, browser_binary=getattr(rig, binary)).result(60)
    assert isinstance(error, str) and rig.free("tmp", 5)
    end = time.monotonic() + 3
    while folder.exists() and time.monotonic() < end:
        time.sleep(0.1)
    assert not folder.exists()


def test_a_throwaway_start_that_fails_keeps_its_proxy(rig):
    """Or the next try would show the real address."""
    rig("proxy_set", "tmp", url="http://127.0.0.1:9")
    error, _ = rig.later("start", "tmp", headless=True, ephemeral=True, browser_binary=rig.ends).result(60)
    assert isinstance(error, str) and rig.free("tmp", 5)
    assert (rig.daemon.home / ".config/vibatchium/profiles/tmp/proxy.json").exists()


@pytest.mark.timeout(180)        # the limit itself is about 90 s
def test_the_limit(rig):
    hanging = rig.later("start", "stuck", headless=True, browser_binary=rig.hangs)
    error, took = hanging.result(130)
    assert "didn't start within" in error and 80 < took < 100, (error, took)
    assert rig.none_left(5)
    # And its name and profile are free again.
    time.sleep(1.5)
    rig.pin("stuck", rig.slow)
    assert rig("start", "stuck", headless=True)["started"] is True


def test_the_next_ones_wait_for_the_first_and_use_its_browser(rig):
    rig.pin("shared", rig.slow)
    goes = [rig.later("go", "shared", url=rig.site.url + "/one") for _ in range(4)]
    for go in goes:
        out, _ = go.result(60)
        assert out["title"] == "one", out
    assert len(rig.launches("shared")) == 1


def test_when_the_first_fails_the_next_say_so(rig):
    rig.pin("stuck", rig.hangs)
    goes = [rig.later("go", "stuck", url=rig.site.url + "/one") for _ in range(2)]
    rig.wait_for_a_start()
    time.sleep(0.5)
    rig("session_close", name="stuck")
    for go in goes:
        error, _ = go.result(40)
        assert "was closed while its browser was starting" in error


def test_a_start_and_a_delete_of_one_that_is_starting_are_errors(rig):
    first = rig.later("start", "slow", headless=True, browser_binary=rig.slow)
    rig.wait_for_a_start()
    for cmd, args in (("start", {"headless": True}), ("session_delete", {"name": "slow"}),
                      ("attach", {"cdp_url": "http://127.0.0.1:9"})):
        error, took = rig.later(cmd, "slow", **args).result(10)
        assert "is just starting" in error and took < 2, (cmd, error)
    # Nor may another session have its profile.
    error, took = rig.later("start", "other", headless=True, profile="slow").result(10)
    assert "is just starting" in error and took < 2, error
    assert first.result(60)[0]["started"] is True


def test_a_session_closed_while_a_slow_browser_starts(rig):
    slow = rig.later("start", "slow", headless=True, browser_binary=rig.slow)
    rig.wait_for_a_start()
    rig("session_close", name="slow")
    # A `go` that comes after that wants a new one.
    out, _ = rig.later("go", "slow", url=rig.site.url + "/one").result(60)
    assert out["title"] == "one"
    assert "was closed while" in slow.result(5)[0]
    assert rig("status", "slow")["running_sessions"] == ["slow"]


def test_close_all(rig):
    rig("start", "works", headless=True)
    hanging = [rig.later("start", f"stuck{n}", headless=True, browser_binary=rig.hangs) for n in range(2)]
    rig.wait_for_a_start()
    time.sleep(0.5)
    assert _quick(rig, 5, "session_close_all")["closed"] == 3
    for h in hanging:
        assert "was closed while" in h.result(30)[0]
    assert rig.none_left(5)
    assert _quick(rig, 20, "go", "new", url=rig.site.url + "/one")["title"] == "one"


def test_the_daemon_ends_meanwhile(rig):
    hanging = rig.later("start", "stuck", headless=True, browser_binary=rig.hangs)
    slow = rig.later("start", "slow", headless=True, browser_binary=rig.slow)
    rig.wait_for_a_start(2)
    rig("shutdown")
    for start in (hanging, slow):
        error, took = start.result(40)
        assert "was closed while" in error, error
    rig.daemon._proc.wait(30)
    assert rig.none_left(3)
    left = subprocess.run(["pgrep", "-f", f"user-data-dir={rig.daemon.home}"], capture_output=True, text=True).stdout
    assert not left


def test_the_caller_goes_away(rig):
    from .local_site import Vb
    line = Vb.request(rig, "start", headless=True, browser_binary=rig.slow, _session="slow")
    rig.wait_for_a_start()
    line.close()
    # The session comes all the same, as it always did, and the retry uses it.
    out, _ = rig.later("go", "slow", url=rig.site.url + "/one").result(60)
    assert out["title"] == "one" and len(rig.launches("slow")) == 1


def test_two_at_a_time(rig):
    for n in range(4):
        rig.later("start", f"s{n}", headless=True, browser_binary=rig.slow)
    end = time.monotonic() + 90
    while len(rig("status")["running_sessions"]) < 4:
        assert time.monotonic() < end
        time.sleep(0.2)
    begun = [float(line.split()[1]) for line in rig.launches("s")]
    up = [float(line.split()[1]) for line in rig.launches("s", "up")]
    assert len(begun) == 4
    assert all(sum(b <= t for b in begun) - sum(u <= t for u in up) <= 2 for t in begun), (begun, up)


@pytest.mark.parametrize("rig", [{"VIBATCHIUM_MAX_SESSIONS": "1", "VIBATCHIUM_MAX_EPHEMERAL": "1"}], indirect=True)
def test_those_that_start_count(rig):
    slow = rig.later("start", "slow", headless=True, browser_binary=rig.slow)
    rig.wait_for_a_start()
    error, took = rig.later("start", "more", headless=True).result(10)
    assert "VIBATCHIUM_MAX_SESSIONS=1" in error and took < 2, error
    assert rig("session_list")["budgets"]["persistent"]["used"] == 1
    assert slow.result(60)[0]["started"] is True


@pytest.mark.parametrize("rig", [{"VIBATCHIUM_WARM": "both"}], indirect=True)
def test_a_browser_that_is_started_in_advance_and_hangs(rig):
    rig.pin("stuck", rig.hangs)
    rig("session_new", name="stuck")
    rig.wait_for_a_start()
    _quick(rig, 1, "session_list")
    _quick(rig, 20, "session_delete", name="stuck")
    assert rig.none_left(3)


# ─── a browser that stands still ────────────────────────────────────────


def _browsers(rig, profile):
    """The main processes on this profile, a script that has yet to start its Chrome included."""
    folder, found = f"--user-data-dir={rig.daemon.home}/.config/vibatchium/profiles/{profile}", []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError):
            args = _cmdline_args(open(f"/proc/{pid}/cmdline").read())
            if folder in args and not any(a.startswith("--type=") for a in args):
                found.append(int(pid))
    return found


@pytest.fixture
def wedged(tmp_path, site):
    """A daemon with a browser that was started ahead for `acct` and doesn't move any more."""
    rig = Rig(tmp_path, site, VIBATCHIUM_WARM="both")
    rig("session_new", name="acct")
    end = time.monotonic() + 30
    while not rig.session("acct").get("prewarmed") or not _browsers(rig, "acct"):
        assert time.monotonic() < end
        time.sleep(0.1)
    time.sleep(2)       # until the driver has it too
    pids = _browsers(rig, "acct")
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    yield rig
    for pid in pids:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
    rig.close()


def test_a_wedged_browser_does_not_keep_a_profile_from_being_deleted(wedged):
    delete = wedged.later("session_delete", name="acct")
    time.sleep(0.3)
    others = wedged.later("session_list"), wedged.later("start", "new", headless=True)
    assert delete.result(40)[0]["deleted"] is True
    for other in others:
        assert not isinstance(other.result(40)[0], str), other.result()
    assert not _browsers(wedged, "acct")


def test_a_wedged_browser_makes_room_for_a_session(wedged):
    start = wedged.later("start", "job", headless=True, profile="acct")
    time.sleep(0.3)
    # It costs nobody else anything, not even while it is being ended.
    assert wedged.later("start", "new", headless=True).result(5)[0]["started"]
    longest = max(wedged.later("status").result(5)[1] for _ in range(100) if time.sleep(0.1) is None)
    assert start.result(40)[0]["started"], start.result()
    assert longest < 1, longest
    assert wedged("go", "job", url=wedged.site.url + "/one")["title"] == "one"


def test_a_wedged_browser_is_not_taken_by_its_own_session(wedged):
    """`start` used to hand it over, and every command after that ran into its limit."""
    began = time.monotonic()
    assert wedged("start", "acct", headless=True)["started"]
    assert time.monotonic() - began < 12
    assert wedged("go", "acct", url=wedged.site.url + "/one")["title"] == "one"


def test_the_lock_is_free_while_a_wedged_browser_is_ended(wedged):
    delete = wedged.later("session_delete", name="acct")
    time.sleep(0.3)
    out, took = wedged.later("start", "new", headless=True).result(40)
    assert out["started"] and took < 5 and not delete.done(), (out, took)
    assert delete.result(40)[0]["deleted"] is True


@pytest.mark.parametrize("wait", [0, 3], ids=["while it starts", "when it is there"])
def test_close_ends_a_browser_that_was_started_ahead(tmp_path, site, wait):
    rig = Rig(tmp_path, site, VIBATCHIUM_WARM="both")
    try:
        rig("session_new", name="acct")
        time.sleep(wait)
        assert rig("session_close", name="acct")["closed"] is True
        assert not _browsers(rig, "acct") and not rig.session("acct").get("prewarmed")
        assert rig("session_close", name="acct")["closed"] is False
        assert (rig.daemon.home / ".config/vibatchium/profiles/acct").is_dir()
    finally:
        rig.close()


def test_the_lock_is_free_while_close_ends_a_wedged_browser(wedged):
    close = wedged.later("session_close", name="acct")
    time.sleep(0.3)
    [_, listed], [out, took] = (wedged.later("session_list").result(40), wedged.later("start", "new", headless=True).result(40))
    assert listed < 1 and out["started"] and took < 5 and not close.done(), (listed, out, took)
    # Its own session waits until the profile is free, or says that it isn't yet.
    again, _ = wedged.later("start", "acct", headless=True).result(60)
    assert close.result(40)[0]["closed"] is True
    assert "started" in again or "ending" in again or "in use" in again, again
    assert len(_browsers(wedged, "acct")) == ("started" in again)


def test_the_lock_is_free_while_close_ends_the_wedged_browser_of_a_session(rig):
    rig("start", "acct", headless=True)
    pids = _browsers(rig, "acct")
    for pid in pids:
        os.kill(pid, signal.SIGSTOP)
    close = rig.later("session_close", name="acct")
    time.sleep(0.3)
    _, listed = rig.later("session_list").result(40)
    out, took = rig.later("start", "new", headless=True).result(40)
    assert listed < 1 and out["started"] and took < 5 and not close.done(), (listed, out, took)
    # The same session waits for the end of its own browser: two of them never have the profile.
    again = rig.later("start", "acct", headless=True)
    assert close.result(40)[0]["closed"] is True and not set(pids) & set(_browsers(rig, "acct"))
    assert again.result(40)[0]["started"] and len(_browsers(rig, "acct")) == 1


def test_a_start_beside_a_close_still_waits_for_it(rig):
    """They used to come one after the other."""
    rig("start", "acct", headless=True)
    close = rig.later("session_close", name="acct")
    time.sleep(0.01)
    again, _ = rig.later("start", "acct", headless=True).result(60)
    assert close.result(40)[0]["closed"] is True and "started" in again, again


def test_the_daemon_ends_beside_a_wedged_browser(wedged):
    wedged("shutdown")
    wedged.daemon._proc.wait(40)
    assert not _browsers(wedged, "acct")


# ─── a browser that is started again after a crash ──────────────────────


def _relaunching(rig, **start):
    """The Chrome of `acct` has died, a `go` starts it again, slowly, and somebody closes the session."""
    rig("start", "acct", headless=True, **start)
    rig("go", "acct", url=rig.site.url + "/one")
    rig("eval", "acct", expr="(document.cookie = 'login=yes; max-age=9999999', localStorage.k = 'v')")
    if not start.get("ephemeral"):      # closed once, so that Chrome has written it down
        rig("session_close", name="acct")
        rig("go", "acct", url=rig.site.url + "/one")
    if "browser_binary" not in start:
        rig.pin("acct", rig.slow)
    before = len(rig.launches("acct"))
    for pid in _browsers(rig, "acct"):
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    go = rig.later("go", "acct", url=rig.site.url + "/one")
    end = time.monotonic() + 20
    while len(rig.launches("acct")) == before:
        assert time.monotonic() < end and not go.done()
        time.sleep(0.05)
    rig("session_close", name="acct")
    return go


def test_a_profile_is_in_use_until_its_relaunch_has_ended(rig):
    go = _relaunching(rig)
    assert rig.session("acct").get("starting") is True
    for cmd, args in (("session_delete", {"name": "acct"}), ("start", {"headless": True, "profile": "acct"})):
        error, took = rig.later(cmd, "other", **args).result(5)
        assert "still ending" in error and took < 2, (cmd, error)
    assert len(_browsers(rig, "acct")) == 1
    assert "closed" in go.result(30)[0]
    assert rig.free("acct", 10) and not _browsers(rig, "acct")
    # Nobody has it now, and the login is there.
    assert rig("start", "other", headless=True, profile="acct", browser_binary="")["started"]
    rig("go", "other", url=rig.site.url + "/one")
    assert rig("eval", "other", expr="document.cookie + '|' + localStorage.k")["value"] == "login=yes|v"


def test_a_go_after_that_close_waits_and_starts_anew(rig):
    _relaunching(rig)
    out, _ = rig.later("go", "acct", url=rig.site.url + "/one").result(60)
    assert out["title"] == "one", out
    assert len(_browsers(rig, "acct")) == 1


def test_a_throwaway_profile_does_not_come_back_with_a_relaunch(rig):
    go = _relaunching(rig, ephemeral=True, browser_binary=rig.slow)
    go.result(30)
    assert rig.free("acct", 10) and not _browsers(rig, "acct")
    assert not (rig.daemon.home / ".config/vibatchium/profiles/acct").exists()


def test_a_relaunch_that_works_leaves_nothing_behind(rig):
    rig("go", "acct", url=rig.site.url + "/one")
    for pid in _browsers(rig, "acct"):
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    assert rig("go", "acct", url=rig.site.url + "/one")["title"] == "one"
    rig("session_close", name="acct")
    assert rig.free("acct", 0) and rig("session_delete", name="acct")["deleted"] is True


def test_the_daemon_ends_while_a_relaunch_hangs(rig):
    rig("go", "acct", url=rig.site.url + "/one")
    rig.pin("acct", rig.hangs)
    for pid in _browsers(rig, "acct"):
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    rig.later("go", "acct", url=rig.site.url + "/one")
    rig.wait_for_a_start()
    time.sleep(0.5)
    rig("shutdown")
    rig.daemon._proc.wait(40)
    assert rig.none_left(3) and not _browsers(rig, "acct")


# ─── without a browser ──────────────────────────────────────────────────


def test_the_lock_is_taken_again_whatever_happens():
    from vibatchium.daemon import starting

    async def run():
        lock, order = starting.OwnedLock(), []

        async def starts():
            async with lock:
                async with lock.given_back():
                    assert not lock.mine()
                    await asyncio.sleep(0.05)
                order.append("never")

        async def other():
            await asyncio.sleep(0.01)
            async with lock:
                await asyncio.sleep(0.1)
                assert lock.mine()      # nobody released it under us
                order.append("other")
        first, second = asyncio.ensure_future(starts()), asyncio.ensure_future(other())
        await asyncio.sleep(0.07)       # it waits for the lock now
        first.cancel()
        await asyncio.sleep(0.01)
        first.cancel()
        await asyncio.wait({first, second})
        assert first.cancelled() and second.exception() is None and order == ["other"]
        assert not lock.locked()
        async with lock.held(), lock.held():
            assert lock.mine()
        assert not lock.locked()
    asyncio.run(run())


def test_nobody_looks_for_a_browser_that_has_not_been_asked_for(monkeypatch):
    """Each look goes through all of /proc, and the browser before it, asked for its user agent, can take long."""
    from vibatchium.daemon import starting
    looks = []
    monkeypatch.setattr(starting.Marked, "_look", lambda self: looks.append(self))
    marked = starting.Marked("launch")
    assert marked.gone_for() == 0 and not looks
    marked.asked()
    assert marked.gone_for() == 0 and looks


@pytest.mark.parametrize("why", ["it ends at once", "the driver stands still"])
def test_a_browser_that_nobody_has_seen(tmp_path, monkeypatch, why):
    """vb can't tell the two apart, and says so. Whatever still comes goes."""
    from vibatchium.daemon import registry, starting
    monkeypatch.setattr(starting, "UNSEEN_S", 1.5)
    log, folder, helper = tmp_path / "starts", tmp_path / "s", f"7777.{os.getpid()}"
    browser = tmp_path / "browser"
    # Its helper holds the lines to the driver open, so the driver doesn't notice the end.
    browser.write_text(f'#!/bin/bash\necho "$*" >> {log}\n' + (
        f"sleep {helper} & exit 1\n" if why == "it ends at once" else f'exec {CHROME} "$@"\n'))
    browser.chmod(0o755)
    folder.mkdir()
    (folder / "browser.json").write_text(json.dumps({"path": str(browser)}))
    monkeypatch.setattr("vibatchium.browser_binary.load_session_browser", lambda *_a, **_k: str(browser))

    def having(arg):
        return [int(p) for p in filter(str.isdigit, os.listdir("/proc")) if arg in starting._args(int(p))]

    async def run():
        reg = registry.SessionRegistry()
        driver = (await reg._ensure_pw()).stop.__self__._client._transport._proc.pid
        try:
            if why == "the driver stands still":
                os.kill(driver, signal.SIGSTOP)
            with pytest.raises(RuntimeError, match=r"hasn't appeared within 1.5s\. Either it ended at once, or the browser driver"):
                await asyncio.wait_for(reg.create("s", profile_dir=folder, headless=True), 30)
            os.kill(driver, signal.SIGCONT)
            end = time.monotonic() + 4
            while starting._REST and time.monotonic() < end:
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)
            assert not having(f"--user-data-dir={folder}") and reg.user_of(folder) is None
        finally:
            os.kill(driver, signal.SIGCONT)
            for pid in having(helper):
                os.kill(pid, signal.SIGKILL)
            await reg.close_all()
    asyncio.run(run())


def test_whatever_comes_of_a_launch_after_its_end_goes(monkeypatch):
    """The driver can go on with a launch that vb has given up."""
    from vibatchium.daemon import starting
    monkeypatch.setattr(starting, "ENDED_S", 0.2)

    async def run():
        over, begun = asyncio.Event(), []

        def begin(marked):
            begun.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marked.arg], start_new_session=True))

        async def call():
            this = starting.THIS.get()
            this.browser.asked()
            begun.append(this.browser)
            begin(this.browser)
            await over.wait()
            raise RuntimeError("the driver has given up too")
        note = starting.Starting("s", False, "/nowhere")
        task = asyncio.ensure_future(starting.launch(call(), note, None))
        await asyncio.sleep(1)
        begun[1].kill()
        begun[1].wait()
        with pytest.raises(RuntimeError, match="ended while it was starting"):
            await task
        await note.leftover         # name and profile are free
        begin(begun[0])
        try:
            assert await asyncio.to_thread(begun[2].wait, 5) == -signal.SIGKILL
        finally:
            begun[2].kill()
            over.set()
            await asyncio.wait(set(starting._REST))
    asyncio.run(run())


def test_a_browser_that_comes_too_late_and_stands_still_goes(monkeypatch):
    from vibatchium.daemon import settle, starting
    monkeypatch.setattr(starting, "bounded", lambda call, what, _limit: settle.bounded(call, what, 0.2))

    async def run():
        async def call():
            marked = starting.THIS.get().browser
            await asyncio.sleep(0.3)
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marked.asked()], start_new_session=True)

        async def close(browser):
            closing.append(browser)
            await asyncio.Event().wait()
        note, closing = starting.Starting("s", False, "/nowhere"), []
        note.close(grace_s=0.1)
        with pytest.raises(RuntimeError, match="was closed while"):
            await starting.launch(call(), note, close)
        await asyncio.wait_for(note.leftover, 5)
        try:
            assert await asyncio.to_thread(closing[0].wait, 3) == -signal.SIGKILL
        finally:
            closing[0].kill()
    asyncio.run(run())


@pytest.mark.parametrize("comes", [True, False])
def test_a_launch_whose_caller_is_cancelled_leaves_no_browser(comes):
    from vibatchium.daemon import starting

    async def run():
        closed, over = [], asyncio.Event()

        async def call():
            await over.wait()
            if not comes:
                raise RuntimeError("no browser")
            return "a session"

        async def close(session):
            closed.append(session)
        note = starting.Starting("s", False, "/nowhere")
        task = asyncio.ensure_future(starting.launch(call(), note, close))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.wait({task})
        assert task.cancelled() and note.leftover is not None
        over.set()
        await note.leftover
        assert closed == (["a session"] if comes else [])
    asyncio.run(run())


def test_a_relaunch_waits_until_the_one_before_is_cleared_away(tmp_path, monkeypatch):
    """There can't be two browsers on that profile."""
    from vibatchium.daemon import backends, registry, starting

    async def run():
        reg, order, first_ends = registry.SessionRegistry(), [], asyncio.Event()

        async def no_driver():
            return None

        async def launch(*_a, **_k):
            order.append("launch")
            if len(order) == 1:
                await first_ends.wait()
                order.append("cleared away")
                raise RuntimeError("ended")
            return "a session"
        monkeypatch.setattr(reg, "_ensure_pw", no_driver)
        monkeypatch.setattr(backends, "launch", launch)
        monkeypatch.setattr(starting.Marked, "end", lambda _: asyncio.get_running_loop().call_later(0.3, first_ends.set))

        def relaunch(limit):
            return asyncio.wait_for(reg._launch_for("s", profile_dir=tmp_path, headless=True,
                                                    allow_install=False), limit)
        with pytest.raises(TimeoutError):
            await relaunch(0.1)
        assert await relaunch(10) == "a session"
        assert order == ["launch", "cleared away", "launch"] and not reg._leftovers
    asyncio.run(run())

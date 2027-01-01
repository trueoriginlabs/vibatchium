"""A daemon pauses and ends only browsers of its own, also if another one has the same profile open.
With real browsers."""
from __future__ import annotations

import os
import signal
import time

import pytest

from tests.local_site import Site
from vibatchium.daemon import freeze
from vibatchium.sdk import IsolatedDaemon

QUICK = {"VIBATCHIUM_PLUGINS": "0", "VIBATCHIUM_IDLE_FREEZE": "1", "VIBATCHIUM_IDLE_FREEZE_AFTER": "5"}
BY_THEN_S = 30      # it looks every 5 s

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="the processes are read from /proc")


@pytest.fixture
def site():
    s = Site({"/": "<title>t</title><p>hello page</p>"})
    yield s
    s.close()


def profile(daemon, name: str) -> str:
    return str(daemon.home / ".config/vibatchium/profiles" / name)


def browser(daemon, name: str) -> int:
    return int(os.readlink(profile(daemon, name) + "/SingletonLock").rpartition("-")[2])


def parent(pid: int) -> int:
    with open(f"/proc/{pid}/stat") as f:
        return int(f.read().rpartition(")")[2].split()[1])


def states(daemon, name: str) -> str:
    """One letter per renderer of the profile, whoever started it. T: paused."""
    want, found = f"--user-data-dir={profile(daemon, name)}", ""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline") as f:
                args = freeze._cmdline_args(f.read())
            if "--type=renderer" in args and want in args:
                with open(f"/proc/{pid}/stat") as f:
                    found += f.read().rpartition(")")[2].split()[0]
        except OSError:
            continue
    return found


def until(true, what: str) -> None:
    end = time.monotonic() + BY_THEN_S
    while not true():
        assert time.monotonic() < end, what
        time.sleep(0.2)


def paused(daemon, name: str) -> bool:
    return set(states(daemon, name)) == {"T"}


def end_browser(daemon, name: str) -> None:
    pid = browser(daemon, name)
    os.kill(pid, signal.SIGKILL)
    until(lambda: not states(daemon, name), "the browser is still there")


def test_the_pages_of_another_daemon_go_on(site):
    with IsolatedDaemon(extra_env=QUICK) as first:
        first.call("go", {"url": site.url + "/", "_session": "shared"})
        first.call("go", {"url": site.url + "/", "_session": "other"})
        end_browser(first, "shared")
        with IsolatedDaemon(home=first.home, extra_env={**QUICK, "VIBATCHIUM_IDLE_FREEZE": "0"}) as second:
            second.call("go", {"url": site.url + "/", "_session": "shared"})
            until(lambda: paused(first, "other"), "the first daemon pauses nothing at all")
            time.sleep(6)       # its next look too
            assert states(first, "shared") and "T" not in states(first, "shared")
            assert second.call("text", {"_session": "shared"})["text"].strip() == "hello page"


@pytest.mark.parametrize("kind", ["plain", "relaunched", "started ahead"])
def test_its_own_are_paused_and_go_on(site, kind):
    with IsolatedDaemon(extra_env=QUICK, warm=kind == "started ahead") as daemon:
        if kind == "started ahead":
            daemon.call("session_new", {"name": "s"})
            until(lambda: states(daemon, "s"), "no browser was started ahead")
        else:
            daemon.call("go", {"url": site.url + "/", "_session": "s"})
        before = browser(daemon, "s")
        if kind == "relaunched":
            end_browser(daemon, "s")
        if kind != "plain":
            daemon.call("go", {"url": site.url + "/", "_session": "s"})
        assert (browser(daemon, "s") == before) == (kind != "relaunched")
        until(lambda: paused(daemon, "s"), "not paused")
        assert daemon.call("text", {"_session": "s"})["text"].strip() == "hello page"
        assert "T" not in states(daemon, "s")


def test_a_failed_close_spares_the_browser_of_another_daemon(site):
    with IsolatedDaemon(extra_env=QUICK) as first:
        first.call("go", {"url": site.url + "/", "_session": "s"})
        os.kill(parent(browser(first, "s")), signal.SIGKILL)        # the driver, so that no close works
        until(lambda: not states(first, "s"), "the browser didn't follow its driver")
        with IsolatedDaemon(home=first.home, extra_env=QUICK) as second:
            second.call("go", {"url": site.url + "/", "_session": "s"})
            theirs = browser(second, "s")
            first.call("session_close", {"name": "s"})
            assert browser(second, "s") == theirs
            assert second.call("text", {"_session": "s"})["text"].strip() == "hello page"
            assert f"has the profile open (pid {theirs})" in (first.runtime_dir / "daemon.log").read_text()


@pytest.mark.parametrize("driver", ["alive", "dead"])
def test_a_failed_close_ends_its_own_browser(site, driver):
    with IsolatedDaemon(extra_env=QUICK) as daemon:
        daemon.call("go", {"url": site.url + "/", "_session": "s"})
        pid = browser(daemon, "s")
        os.kill(pid, signal.SIGSTOP)        # it hangs
        if driver == "dead":
            above = parent(pid)
            os.kill(above, signal.SIGKILL)
            until(lambda: parent(pid) != above, "nobody has adopted the browser")
        daemon.call("session_close", {"name": "s"})
        until(lambda: not os.path.exists(f"/proc/{pid}"), "the browser is still there")
        if driver == "alive":
            daemon.call("go", {"url": site.url + "/", "_session": "s"})

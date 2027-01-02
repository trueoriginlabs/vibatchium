"""Pytest fixtures for vibatchium tests.

We start a fresh daemon per session, serve local HTML fixtures via http.server
on a random port, and reset to a known page between tests so each test starts
from a clean state.
"""
from __future__ import annotations

import atexit
import http.server
import os
import shutil
import socketserver
import tempfile
import threading
import time
from pathlib import Path

# ── Socket isolation: the whole pytest session runs against its own runtime
# dir. Without this, _daemon_lifecycle's "ensure no prior daemon" shutdown
# below goes to the USER'S default socket and kills a live shared daemon —
# on a shared machine that would close every running session.
# paths.SOCK_PATH is frozen at import, so this MUST run before any
# vibatchium import. XDG_STATE_HOME is isolated too so test-daemon churn
# doesn't pollute the real persistent daemon.log. Kept short: AF_UNIX paths
# cap at ~107 bytes.
#
# The isolated runtime dir SYMLINKS the real one's entries (minus vibatchium/):
# a bare dir changes EGL/Wayland device discovery — on a dual-GPU host the
# un-pinned headless GPU session flips Intel→NVIDIA and the de-twin test
# breaks. Linking wayland/dbus/etc. back preserves graphics behavior while the
# vibatchium socket namespace stays private.
def _run_dir(name: str) -> str:
    """A temp dir for this run, removed when pytest exits. rmtree unlinks the
    symlinks into the real runtime dir below; it does not follow them."""
    d = tempfile.mkdtemp(prefix=f"vbtest-{name}-")
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    return d


# ── A HOME of its own, also before any vibatchium import: without it the tests open the user's
# profiles in ~/.config/vibatchium, with their logins, and change which session is active.
# Only the browsers that Playwright has downloaded and the key of the X server are the user's.
_real_home = os.path.expanduser("~")
os.environ["HOME"] = _run_dir("home")
for _xdg in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
    os.environ.pop(_xdg, None)
for _dir in (".cache/ms-playwright", "Library/Caches/ms-playwright"):
    if os.path.isdir(os.path.join(_real_home, _dir)):
        os.makedirs(os.path.dirname(os.path.join(os.environ["HOME"], _dir)))
        os.symlink(os.path.join(_real_home, _dir), os.path.join(os.environ["HOME"], _dir))
if os.path.exists(os.path.join(_real_home, ".Xauthority")):
    os.environ.setdefault("XAUTHORITY", os.path.join(_real_home, ".Xauthority"))

_iso_rt = _run_dir("rt")
_real_rt = os.environ.get("XDG_RUNTIME_DIR")
if _real_rt and os.path.isdir(_real_rt):
    for _ent in os.listdir(_real_rt):
        if _ent != "vibatchium":
            try:
                os.symlink(os.path.join(_real_rt, _ent),
                           os.path.join(_iso_rt, _ent))
            except OSError:
                pass
os.environ["XDG_RUNTIME_DIR"] = _iso_rt
os.environ["XDG_STATE_HOME"] = _run_dir("st")
# No test may ask pypi.org; tests/test_updates.py takes this away where it needs to.
os.environ["VIBATCHIUM_NO_UPDATE_CHECK"] = "1"

# The default session's Chrome profile. Per-RUN, not a fixed /tmp path: Chrome
# takes a ProcessSingleton lock on the profile dir, so two suites running at
# once (a 3.13 run and a 3.14 run, say) collided on it and the second died with
# "Failed to create a ProcessSingleton for your profile directory" — even though
# HOME, XDG_RUNTIME_DIR and XDG_STATE_HOME were all isolated. Isolating those
# three is NOT sufficient; the profile path has to move too.
os.environ.setdefault("VIBATCHIUM_TEST_PROFILE",
                      _run_dir("prof"))

# An operator's recorded swipe library (~/.config/vibatchium/gestures.json) would
# turn every humanized and ambient wheel in the suite into a replay of it. Point
# the in-process code and the test daemon at a file that doesn't exist, so the
# suite pins the no-library behaviour; tests that want a library set their own.
os.environ["VIBATCHIUM_GESTURES"] = os.path.join(
    _run_dir("gest"), "gestures.json")

# No test may look at the user's old vault (read by `vb secret show`).
os.environ["VIBATCHIUM_VAULT_PATH"] = os.path.join(_run_dir("vault"), "secrets.enc")

import pytest

from vibatchium.client import _lock_holder_pid, call, daemon_is_running, spawn_daemon


FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def _daemon_lifecycle():
    """Spawn a fresh daemon for the whole test session; kill it at the end."""
    # Wave 6.1b: force VIBATCHIUM_WARM=off in tests so pre-warm doesn't spawn
    # extra Chromes and confuse process-counting assertions. Tests that need
    # warm behavior set the env explicitly inside the test.
    os.environ["VIBATCHIUM_WARM"] = "off"
    # ensure no prior daemon is around
    if daemon_is_running():
        try:
            call("shutdown")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    spawn_daemon(wait=10)
    call("start", {"profile": os.environ["VIBATCHIUM_TEST_PROFILE"],
                   "headless": True})
    yield
    try:
        call("stop")
    except Exception:  # noqa: BLE001
        pass
    try:
        call("shutdown")
    except Exception:  # noqa: BLE001
        pass
    # It still writes its log while it exits; the run dirs go after that.
    deadline = time.time() + 15
    while _lock_holder_pid() is not None and time.time() < deadline:
        time.sleep(0.1)


@pytest.fixture(scope="session")
def local_server():
    """Serve tests/fixtures/ over http on a random port for the duration of the session."""
    FIXTURES_DIR.mkdir(exist_ok=True)
    # bind to 127.0.0.1 with port=0 to grab a free port
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(
        *a, directory=str(FIXTURES_DIR), **kw
    )
    # ThreadingTCPServer so multiple Chromes (multi-session tests) can fetch
    # fixtures concurrently — the single-threaded base class queues requests,
    # which manifests as Page.goto timeouts when wave5_sessions creates several
    # sessions and they all hit the local server at once.
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    yield base
    server.shutdown()


@pytest.fixture(autouse=True)
def _reset_between_tests():
    """Soft reset between tests. We deliberately don't navigate to about:blank
    because that is one more page in the tab's history; each test re-navigates
    to its own fixture and the only cross-test state is page url, which the
    next `go` overrides."""
    kept = {k: os.environ.get(k) for k in ("VIBATCHIUM_SESSION", "VIBATCHIUM_LEASE")}
    yield
    # `vb --session s ...` sets these for its own process. With CliRunner that is this one, and every
    # test after it would work in session `s`.
    for k, v in kept.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v

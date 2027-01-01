"""A saved profile holds logins. Only an explicit delete may remove one."""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import threading
import types

import pytest

import vibatchium as vb
from vibatchium import caps, login
from vibatchium.daemon import registry as R

from .local_site import PAGE


@pytest.fixture
def reg(tmp_path, monkeypatch):
    """A registry whose Chromes are stand-ins, with profiles under tmp_path."""
    monkeypatch.setattr(R, "PROFILES_DIR", tmp_path / "profiles")
    for name in ("session_dir", "session_path"):
        monkeypatch.setattr(R, name, lambda name: tmp_path / "profiles" / name)

    async def launch(self, name, *, profile_dir, **kw):
        (profile_dir / "Default").mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(mode="launch", headless=True)

    async def close(sess):
        pass

    monkeypatch.setattr(R.SessionRegistry, "_launch_for", launch)
    monkeypatch.setattr("vibatchium.daemon.backends.close", close)
    return R.SessionRegistry()


def _chrome_has_it_open(profile):
    """What Chrome leaves in a profile that it has open, with a stand-in for Chrome."""
    profile.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                          f"--user-data-dir={profile}"])
    _RUNNING.append(p)
    os.symlink(f"{socket.gethostname()}-{p.pid}", profile / "SingletonLock")


_RUNNING: list = []
_LAUNCH_FOR = R.SessionRegistry._launch_for


@pytest.fixture(autouse=True)
def _stop_stand_ins():
    yield
    while _RUNNING:
        p = _RUNNING.pop()
        p.kill()
        p.wait()


def test_a_lock_whose_number_belongs_to_another_program_is_a_leftover(tmp_path):
    # After a power cut, and in Docker, where the numbers start low again.
    p = tmp_path / "work"
    p.mkdir()
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", p / "SingletonLock")
    assert login.chrome_running(p) is False


def test_a_chrome_is_recognized_through_a_link(tmp_path):
    real = tmp_path / "real"
    _chrome_has_it_open(real / "work")
    (tmp_path / "link").symlink_to(real)
    assert login.chrome_running(real / "work") is True
    assert login.chrome_running(tmp_path / "link" / "work") is True


@pytest.mark.parametrize("cmdline", [None, b"", b"chrome\0--user-data-dir=profiles/work\0"])
def test_when_in_doubt_the_profile_is_in_use(tmp_path, monkeypatch, cmdline):
    p = tmp_path / "work"
    p.mkdir()
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", p / "SingletonLock")

    def read(pid):
        if cmdline is None:
            raise PermissionError
        return cmdline
    monkeypatch.setattr(login, "_cmdline", read)
    assert login.chrome_running(p) is True


# ─── start --ephemeral ──────────────────────────────────────────────────


async def test_ephemeral_refuses_a_saved_profile(reg, tmp_path):
    await reg.create("work")
    await reg.close("work")
    with pytest.raises(RuntimeError, match="'work' is a saved profile.*delete"):
        await reg.create("work", ephemeral=True)
    assert not reg.has("work") and (tmp_path / "profiles" / "work").exists()


async def test_ephemeral_still_deletes_what_it_made(reg, tmp_path):
    p = tmp_path / "profiles" / "tmp"
    p.mkdir(parents=True)
    (p / "persona.json").write_text("{}")       # set up before the first start
    await reg.create("tmp", ephemeral=True)
    await reg.close("tmp")
    assert not p.exists()


async def test_a_throwaway_left_by_a_crash_can_be_started_again(reg, tmp_path):
    await reg.create("tmp", ephemeral=True)
    reg._entries.clear()                        # the daemon died: nothing was deleted
    await reg.create("tmp", ephemeral=True)
    reg._entries.clear()
    # Started without --ephemeral it becomes a saved profile.
    await reg.create("tmp")
    await reg.close("tmp")
    with pytest.raises(RuntimeError, match="saved profile"):
        await reg.create("tmp", ephemeral=True)


async def test_a_running_session_cannot_be_turned_into_a_throwaway(reg, monkeypatch):
    # Also the leased one of another client: `start` isn't held back by a lease.
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    d.registry = reg
    entry = await reg.create("work")
    out = await d.dispatch({"cmd": "start", "id": "1",
                            "args": {"_session": "work", "ephemeral": True}})
    assert out["ok"] is False and "saved profile" in out["error"]
    assert entry.ephemeral is False


async def _session_new(reg, monkeypatch, name):
    from vibatchium.daemon import handlers
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    monkeypatch.setattr(handlers, "PROFILES_DIR", R.PROFILES_DIR)
    d = Daemon()
    d.registry = reg
    await d._handlers["session_new"](d, {"name": name, "prewarm": False})
    warm = R.PROFILES_DIR / name            # what the Chrome started ahead of time does
    (warm / "Default").mkdir(parents=True, exist_ok=True)
    reg._warm_sessions[name] = types.SimpleNamespace(
        profile_dir=warm, headless=True, mode="launch", browser_binary=None, page=PAGE)
    return warm


async def test_a_new_session_can_still_be_started_as_a_throwaway(reg, monkeypatch):
    p = await _session_new(reg, monkeypatch, "fresh")
    await reg.create("fresh", headless=True, ephemeral=True)
    await reg.close("fresh")
    assert not p.exists()


async def test_a_new_session_that_was_started_normally_is_a_saved_one(reg, monkeypatch):
    # It takes over the Chrome that was started ahead of time; a login may follow.
    p = await _session_new(reg, monkeypatch, "fresh")
    warm = reg._warm_sessions["fresh"]
    entry = await reg.create("fresh", headless=True)
    assert entry.session is warm
    await reg.close("fresh")
    with pytest.raises(RuntimeError, match="saved profile"):
        await reg.create("fresh", headless=True, ephemeral=True)
    assert p.exists()


async def test_session_new_on_a_saved_profile_does_not_make_it_a_throwaway(reg, monkeypatch):
    await reg.create("work")
    await reg.close("work")
    await _session_new(reg, monkeypatch, "work")
    with pytest.raises(RuntimeError, match="saved profile"):
        await reg.create("work", headless=True, ephemeral=True)


async def test_a_throwaway_that_was_half_deleted_can_be_started_again(reg, monkeypatch, tmp_path):
    real = R.shutil.rmtree

    def halfway(p, *a, **k):
        (p / R._THROWAWAY).unlink()
        raise OSError("busy")
    await reg.create("tmp", ephemeral=True)
    monkeypatch.setattr(R.shutil, "rmtree", halfway)
    await reg.close("tmp")
    monkeypatch.setattr(R.shutil, "rmtree", real)
    await reg.create("tmp", ephemeral=True)
    await reg.close("tmp")
    assert not (tmp_path / "profiles" / "tmp").exists()


# ─── the SDK ────────────────────────────────────────────────────────────


def _recorder(start=None):
    calls = []

    def call(verb, args=None, session=None):
        calls.append(verb)
        if verb == "start":
            calls.append(bool((args or {}).get("ephemeral")))
            if isinstance(start, Exception):
                raise start
            return start or {}
        return {}
    return calls, call


def test_sdk_keeps_a_session_that_has_a_name():
    calls, call = _recorder()
    with vb.session(name="work", call=call):
        pass
    assert calls == ["session_new", "start", False, "session_close"]


def test_sdk_deletes_nothing_when_the_start_was_refused():
    calls, call = _recorder(start=RuntimeError("saved profile"))
    with pytest.raises(RuntimeError, match="saved profile"):
        with vb.session(ephemeral=True, name="work", call=call):
            pass
    assert calls == ["start", True]


@pytest.mark.parametrize("error", [TimeoutError("start"), KeyboardInterrupt()])
def test_sdk_cleans_up_its_own_session_when_the_start_was_cut_off(error):
    calls, _ = _recorder()

    def call(verb, args=None, session=None):
        calls.append(verb)
        if verb == "start":
            raise error
    with pytest.raises(type(error)):
        with vb.session(call=call):
            pass
    assert calls == ["start", "session_close", "session_delete"]


@pytest.mark.parametrize("ephemeral", [None, True])
def test_sdk_leaves_a_session_alone_that_was_already_running(ephemeral):
    calls, call = _recorder(start={"already_started": True})
    with vb.session(ephemeral, name="work", call=call):
        pass
    assert "session_close" not in calls and "session_delete" not in calls


# ─── delete, prune and clean while another daemon has the profile open ───


async def test_a_profile_open_in_a_show_window_is_not_deleted(reg, tmp_path):
    p = tmp_path / "profiles" / "work"
    _chrome_has_it_open(p)
    with pytest.raises(RuntimeError, match="open in a Chrome"):
        await reg.delete_profile_dir("work")
    assert p.exists()


def test_prune_skips_a_profile_open_in_a_show_window(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from vibatchium import cli
    monkeypatch.setattr(cli, "PROFILES_DIR", tmp_path)
    _chrome_has_it_open(tmp_path / "shown")
    (tmp_path / "idle").mkdir()
    deleted = []

    def call(verb, args=None, **kw):
        if verb == "session_list":
            return {"active": "default", "sessions": [{"name": "shown"}, {"name": "idle"}]}
        deleted.append(args["name"])
    monkeypatch.setattr(cli, "call", call)
    assert CliRunner().invoke(cli.cli, ["session", "prune", "--yes"], obj={}).exit_code == 0
    assert deleted == ["idle"]


async def test_clean_leaves_a_profile_open_in_a_show_window(tmp_path, monkeypatch):
    from tests.test_wave8_bloat import _inprocess_daemon
    d, profiles, _cache = _inprocess_daemon(tmp_path, monkeypatch)
    p = profiles / "shown"
    _chrome_has_it_open(p)
    out = await d._handlers["clean"](d, {"apply": True, "older_than": 0, "cache": False,
                                         "logs": False})
    # Without its lock a second Chrome could open the same profile and damage it.
    assert (p / "SingletonLock").is_symlink()
    assert "shown" not in out["categories"]["profiles"]["names"]


# ─── show --close ───────────────────────────────────────────────────────


@pytest.mark.parametrize("ours", [True, False])
def test_show_close_stops_only_the_chrome_of_its_own_window(tmp_path, monkeypatch, ours):
    monkeypatch.setattr(login, "PROFILES_DIR", tmp_path / "profiles")
    base = {"XDG_RUNTIME_DIR": str(tmp_path)}
    rt = login.login_runtime_dir(str(tmp_path), "bot") if ours else tmp_path
    os.symlink(os.path.realpath(sys.executable), tmp_path / "chrome")      # for its process name
    p = subprocess.Popen([tmp_path / "chrome", "-ISc", "import time; time.sleep(60)",
                          f"--user-data-dir={tmp_path / 'profiles' / 'bot'}"],
                         env={"XDG_RUNTIME_DIR": str(rt)})
    try:
        profile = tmp_path / "profiles" / "bot"
        profile.mkdir(parents=True)
        os.symlink(f"{socket.gethostname()}-{p.pid}", profile / "SingletonLock")
        threading.Thread(target=p.wait, daemon=True).start()
        out = login.close_login("bot", base_env=base, wait=0)
        assert out["orphan_killed"] is ours
        assert (p.poll() is not None) is ours
        assert ("another" in out.get("note", "")) is not ours
    finally:
        p.kill()


# ─── the default tools of an agent ──────────────────────────────────────


@pytest.mark.parametrize("verb", ["clean", "session_close_all", "session_delete",
                                  "profile_delete"])
def test_an_agent_gets_no_tool_that_hits_other_sessions_by_default(verb):
    for spec in ("lean", "min", "session"):
        assert not caps.verb_in_caps(verb, caps.resolve_caps(spec))
    assert caps.verb_in_caps(verb, caps.resolve_caps("lean,cleanup"))
    assert caps.verb_in_caps(verb, caps.resolve_caps("full"))


async def test_a_chrome_that_is_still_starting_is_closed_and_not_forgotten(reg, monkeypatch):
    # `session_new` starts one ahead of time. Cancelling that halfway left a Chrome that
    # nobody knew, with the profile open.
    events = []

    async def launch(*a, **kw):
        events.append("starts")
        await asyncio.sleep(0.2)
        events.append("started")
        return types.SimpleNamespace(profile_dir=a[1], headless=True, mode="launch")

    async def close(sess):
        events.append("closed")

    async def driver(self):
        return None
    monkeypatch.setenv("VIBATCHIUM_WARM", "both")
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    monkeypatch.setattr("vibatchium.daemon.backends.close", close)
    monkeypatch.setattr(R.SessionRegistry, "_ensure_pw", driver)
    reg.schedule_prewarm("brief", R.PROFILES_DIR / "brief", headless=True)
    await asyncio.sleep(0.05)
    assert await reg.cancel_prewarm("brief") is True
    assert events == ["starts", "started", "closed"] and not reg._warm_sessions


@pytest.fixture
def stands_still(monkeypatch):
    """No browser answers any more. Gives the profiles whose browser was ended by force."""
    ended = []

    async def driver(self):
        return None

    async def launch(*a, **kw):
        await asyncio.sleep(0.2)
        return types.SimpleNamespace(profile_dir=a[1], headless=True, mode="launch")

    async def close(sess):
        await asyncio.Event().wait()
    monkeypatch.setenv("VIBATCHIUM_WARM", "both")
    monkeypatch.setattr(R.SessionRegistry, "_ensure_pw", driver)
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    monkeypatch.setattr("vibatchium.daemon.backends.close", close)
    monkeypatch.setattr("vibatchium.login._kill_singleton_owner", lambda folder, **_: ended.append(folder.name))
    monkeypatch.setattr(R, "CLOSE_S", 0.2, raising=False)
    return ended


@pytest.mark.parametrize("ready", [False, True])
async def test_a_wedged_browser_that_was_started_ahead_is_ended(reg, stands_still, ready):
    reg.schedule_prewarm("brief", R.PROFILES_DIR / "brief", headless=True)
    task = reg._warm_tasks["brief"]
    await asyncio.sleep(0.4 if ready else 0.05)
    assert task.done() is ready
    canceling = asyncio.ensure_future(reg.cancel_prewarm("brief"))
    await asyncio.sleep(0.05)
    assert reg.user_of(R.PROFILES_DIR / "brief") == "brief"        # until it has gone
    await asyncio.wait_for(canceling, 3)
    assert stands_still == ["brief"] and reg.user_of(R.PROFILES_DIR / "brief") is None


async def test_a_wedged_browser_with_handles_is_ended(reg, stands_still):
    entry = R.SessionEntry(name="s", profile_dir=R.PROFILES_DIR / "s", session=types.SimpleNamespace(mode="launch"))
    entry.handles["@h1"] = types.SimpleNamespace(dispose=asyncio.Event().wait)
    reg._entries["s"] = entry
    await asyncio.wait_for(reg.close("s"), 5)
    assert stands_still == ["s"]


async def test_the_profile_of_a_browser_ahead_that_took_too_long_is_in_use_until_it_has_gone(reg, stands_still, monkeypatch):
    from vibatchium.daemon import starting
    gone, folder = asyncio.Event(), R.PROFILES_DIR / "brief"

    async def launch(*a, **kw):
        await gone.wait()
        raise RuntimeError("the browser has gone")
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    monkeypatch.setattr(starting.Starting, "limit_s", 0.1)
    reg.schedule_prewarm("brief", folder, headless=True)
    note, task = reg._warm_notes["brief"], reg._warm_tasks["brief"]
    await asyncio.sleep(0.4)
    assert note.leftover is not None and reg.user_of(folder) == "brief"
    gone.set()
    await asyncio.wait_for(task, 3)
    assert reg.user_of(folder) is None


@pytest.mark.parametrize("ephemeral", [False, True])
@pytest.mark.parametrize("ends", ["works", "fails", "is cancelled", "is closed", "is closed and fails", "is closed late"])
async def test_a_relaunch_leaves_no_note_behind(reg, monkeypatch, ends, ephemeral):
    """Only the open session has the profile afterwards, or nobody."""
    from vibatchium.daemon import starting
    folder = R.PROFILES_DIR / "s"
    folder.mkdir(parents=True)
    R.mark_throwaway(folder)

    async def driver(self):
        return None

    async def launch(*a, **kw):
        await asyncio.sleep(0.6 if ends == "is closed late" else 0.2)
        if ends.endswith("fails"):
            raise RuntimeError("no such browser")
        return types.SimpleNamespace(profile_dir=a[1], headless=True, mode="launch", noticed=None)

    async def close(sess):
        closed.append(sess)
    closed, old = [], types.SimpleNamespace(mode="launch", headless=True, file_chooser=None, noticed=None)
    monkeypatch.setattr(R.SessionRegistry, "_ensure_pw", driver)
    monkeypatch.setattr("vibatchium.daemon.backends.launch", launch)
    monkeypatch.setattr("vibatchium.daemon.backends.close", close)
    monkeypatch.setattr("vibatchium.daemon.file_chooser.abandon", lambda *_: None)
    monkeypatch.setattr(R.SessionRegistry, "_launch_for", _LAUNCH_FOR)
    monkeypatch.setattr(starting.Starting.close, "__defaults__", (0.1 if ends == "is closed late" else 5,))
    entry = reg._entries["s"] = R.SessionEntry(name="s", profile_dir=folder, session=old, ephemeral=ephemeral)
    task = asyncio.ensure_future(reg.relaunch("s"))
    await asyncio.sleep(0.05)
    assert reg.user_of(folder) == "s"
    if ends == "is cancelled":
        task.cancel()
    if gone := ends.startswith("is closed"):
        await reg.close("s")
        assert reg.user_of(folder) == "s" and folder.exists()       # until that browser has gone
        with pytest.raises(RuntimeError, match="still ending"):
            reg.refuse_if_starting("s")
    [out] = await asyncio.gather(task, return_exceptions=True)
    assert (out is entry) is (ends == "works"), out
    await asyncio.sleep(1.2)
    assert not (reg._relaunches or reg._starting or reg._leftovers)
    assert reg.user_of(folder) == (None if gone else "s")
    assert folder.exists() is not (gone and ephemeral)
    assert len(closed) == 1 + (gone and "fails" not in ends) + gone + (ends == "is cancelled")


async def test_a_driver_that_does_not_start_is_given_up(reg, monkeypatch):
    monkeypatch.setattr(R, "DRIVER_S", 0.2, raising=False)
    monkeypatch.setattr(R, "async_playwright", lambda: types.SimpleNamespace(start=asyncio.Event().wait))
    with pytest.raises(TimeoutError, match="driver didn't start within"):
        await asyncio.wait_for(reg._ensure_pw(), 3)


async def test_a_browser_ahead_that_is_ending_can_still_be_seen(reg, stands_still):
    """`session new w`, `session close w`, and then `start w`: that waits until the profile is free."""
    reg.schedule_prewarm("brief", R.PROFILES_DIR / "brief", headless=True)
    task = reg._warm_tasks["brief"]
    await asyncio.sleep(0.05)
    canceling = asyncio.ensure_future(reg.cancel_prewarm("brief"))
    await asyncio.sleep(0.05)
    assert not task.done() and reg._warm_tasks.get("brief") is task
    await asyncio.wait_for(canceling, 3)
    assert not reg._warm_tasks

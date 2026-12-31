"""0.26.0: a profile that nobody has used for 14 days loses the caches that Chrome builds again."""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from vibatchium.cli import cli

from .local_site import WORDS, Site, Vb
from .test_wave8_bloat import _inprocess_daemon

DAY = 86400
KEPT = ("Local State", "Default/Preferences", "Default/Cookies", "Default/History", "Default/IndexedDB/a/1",
        "Default/Local Storage/x", "Default/Service Worker/CacheStorage/y", "Default/Extensions/z", "proxy.json")
CACHES = ("ChromeCache/Default/Cache/f", "GrShaderCache/f", "hyphen-data/f", "component_crx_cache/f", "Default/Cache/f",
          "Default/Code Cache/js/f", "Default/GPUCache/f")
ONLY_CACHES = {"profiles": False, "cache_mirror": False, "locks": False, "cache": False, "logs": False}


def _profile(where, name, days=30):
    """A made-up one that somebody used so many days ago."""
    p = where / name
    for rel in (*KEPT, *CACHES):
        (p / rel).parent.mkdir(parents=True, exist_ok=True)
        (p / rel).write_text("x" * 1000)
    then = time.time() - days * DAY
    for root, dirs, files in os.walk(p):
        for n in (*dirs, *files):
            os.utime(os.path.join(root, n), (then, then))
    os.utime(p, (then, then))
    return p


def _files(p):
    # `rglob` fails if the daemon deletes a folder meanwhile.
    return sorted(os.path.relpath(os.path.join(root, n), p) for root, _, files in os.walk(p) for n in files)


ALL, BARE = sorted((*KEPT, *CACHES)), sorted(KEPT)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    d, profiles, _ = _inprocess_daemon(tmp_path, monkeypatch, active="active-one")

    async def clean(**args):
        r = await d.dispatch({"id": "1", "cmd": "clean", "args": {**ONLY_CACHES, "older_than": 14 * DAY, **args}})
        assert r["ok"], r.get("error")
        return r["result"]["categories"].get("profile_caches"), r["result"]["total_bytes"]
    d.clean, d.profiles = clean, profiles
    return d


async def test_the_caches_go_and_everything_else_stays(daemon):
    old, new = _profile(daemon.profiles, "old"), _profile(daemon.profiles, "new", days=13)
    default, active = _profile(daemon.profiles, "default"), _profile(daemon.profiles, "active-one")
    want = {"count": 3, "bytes": 3 * 7000, "names": ["active-one", "default", "old"]}
    assert await daemon.clean() == (want, 21000)
    assert _files(old) == ALL                                       # only said so far
    assert await daemon.clean(apply=True) == (want, 21000)
    assert _files(old) == _files(default) == _files(active) == BARE and _files(new) == ALL
    assert sorted(x.name for x in old.iterdir()) == ["ChromeCache", "Default", "Local State", "proxy.json"]
    assert (await daemon.clean(apply=True))[0]["count"] == 0


async def test_who_doesnt_want_it_leaves_it_out(daemon):
    old = _profile(daemon.profiles, "old")
    assert await daemon.clean(apply=True, profile_caches=False) == (None, 0)
    assert (await daemon.clean(apply=True, keep=["old"]))[0]["count"] == 0
    assert _files(old) == ALL


async def test_a_profile_that_is_deleted_as_a_whole_counts_once(daemon):
    _profile(daemon.profiles, "old")
    caches, total = await daemon.clean(profiles=True)
    assert caches["count"] == 0 and total == 1000 * len(ALL)


async def test_the_profile_looks_as_old_as_before(daemon):
    """`clean` and `session prune` go by the dates in it."""
    from vibatchium.daemon.registry import _profile_last_active
    old = _profile(daemon.profiles, "old")
    before = _profile_last_active(old)
    await daemon.clean(apply=True)
    assert _files(old) == BARE and abs(_profile_last_active(old) - before) < 1


async def test_when_it_was_used_is_not_the_date_of_the_folder(daemon):
    a, b, c = (_profile(daemon.profiles, n) for n in "abc")
    os.utime(a)                                 # somebody wrote a file there
    os.utime(b / "Default/Cookies")             # somebody was here
    for f in ("Local State", "Default/Preferences", "Default/Cookies", "Default/History"):
        (c / f).unlink()                        # nothing says when
    assert (await daemon.clean(apply=True))[0]["names"] == ["a"]
    assert _files(b) == ALL


@pytest.mark.parametrize("who", ["running", "starting", "warm", "other-name", "other-daemon"])
async def test_a_profile_in_use_keeps_them(daemon, who):
    from types import SimpleNamespace

    from vibatchium.daemon.starting import Starting
    old, reg = _profile(daemon.profiles, "old"), daemon.registry
    chrome = None
    if who == "running":
        reg._entries["old"] = SimpleNamespace(profile_dir=old, ephemeral=False, session=SimpleNamespace(mode="launch"))
    elif who == "starting":
        reg._starting["old"] = Starting("old", False, old)
    elif who == "warm":
        reg._warm_sessions["old"] = object()
    elif who == "other-name":                   # `start --profile` with the folder of another session
        reg._entries["mine"] = SimpleNamespace(profile_dir=old, ephemeral=False, session=SimpleNamespace(mode="launch"))
    else:                                       # a `vb login` window
        chrome = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={old}"])
        (old / "SingletonLock").symlink_to(f"{socket.gethostname()}-{chrome.pid}")
    try:
        assert (await daemon.clean(apply=True))[0]["count"] == 0
        assert [f for f in _files(old) if "Singleton" not in f] == ALL
    finally:
        reg._entries.clear()
        reg._starting.clear()
        reg._warm_sessions.clear()
        if chrome:
            chrome.kill()
            chrome.wait()
    if chrome:                                  # the lock of one that is gone holds nobody up
        assert (await daemon.clean(apply=True))[0]["count"] == 1


async def test_never_through_a_link_and_never_elsewhere(daemon, tmp_path):
    away = _profile(tmp_path, "away")
    (daemon.profiles / "link").symlink_to(away)
    half = _profile(daemon.profiles, "half")
    away_default = _profile(tmp_path, "away2") / "Default"
    os.rename(half / "Default", tmp_path / "gone")
    (half / "Default").symlink_to(away_default)
    one = _profile(daemon.profiles, "one")
    os.rename(one / "GrShaderCache", tmp_path / "gone2")
    (one / "GrShaderCache").symlink_to(away / "GrShaderCache")
    (one / "ChromeCache/inner").symlink_to(away)
    names = (await daemon.clean(apply=True))[0]["names"]
    assert names == ["half", "one"]
    assert _files(away) == _files(tmp_path / "away2") == ALL
    assert (one / "GrShaderCache").is_symlink()


async def test_what_an_ended_daemon_has_left_goes_too(daemon):
    old = _profile(daemon.profiles, "old")
    os.rename(old / "GrShaderCache", old / ".vb-caches-0a0b0c0d-3")
    assert (await daemon.clean(apply=True))[0]["bytes"] == 7000
    assert _files(old) == BARE


async def test_nobody_waits_meanwhile(daemon, monkeypatch):
    from vibatchium.daemon import caches
    _profile(daemon.profiles, "old")
    go_on, real = threading.Event(), caches.shutil.rmtree
    monkeypatch.setattr(caches.shutil, "rmtree", lambda *a, **k: (go_on.wait(20), real(*a, **k)))
    cleaning = asyncio.create_task(daemon.clean(apply=True))
    try:
        await asyncio.sleep(0.5)
        began = time.monotonic()
        rows = await asyncio.wait_for(daemon.dispatch({"id": "2", "cmd": "session_list", "args": {}}), 5)
        assert rows["ok"] and time.monotonic() - began < 1 and not cleaning.done()
    finally:
        go_on.set()
    assert (await cleaning)[0]["count"] == 1


async def test_the_daemon_does_it_once_a_day(daemon, monkeypatch, tmp_path):
    from vibatchium.daemon import server
    monkeypatch.setattr(server, "PROFILES_DIR", daemon.profiles)
    monkeypatch.setattr(server, "STATE_DIR", tmp_path)
    monkeypatch.setattr(server, "_LOG_SUFFIX", "")
    monkeypatch.setattr(server, "_CACHES_POLL", 0.02)

    async def until(done):
        for _ in range(250):
            if done():
                return True
            await asyncio.sleep(0.02)
        return False
    first = _profile(daemon.profiles, "first")
    task = asyncio.create_task(daemon._cache_cleaner())
    try:
        assert await until(lambda: _files(first) == BARE)
        second = _profile(daemon.profiles, "second")
        assert not await asyncio.wait_for(until(lambda: _files(second) != ALL), 20)
        yesterday = time.time() - DAY - 60
        os.utime(tmp_path / "caches-cleared", (yesterday, yesterday))
        assert await until(lambda: _files(second) == BARE)
    finally:
        task.cancel()


async def test_an_isolated_daemon_leaves_it_to_the_others(daemon, monkeypatch):
    from vibatchium.daemon import server
    monkeypatch.setattr(server, "_LOG_SUFFIX", "-mine")
    monkeypatch.setattr(server, "_CACHES_POLL", 0)
    await asyncio.wait_for(daemon._cache_cleaner(), 2)


def test_the_command_line_has_a_line_and_a_switch(monkeypatch):
    sent = []

    def call(_cmd, args):
        sent.append(args)
        return {"categories": {"profile_caches": {"count": 2, "bytes": 3_000_000, "names": ["a", "b"]}},
                "total_bytes": 3_000_000}
    monkeypatch.setattr("vibatchium.cli.call", call)
    out = CliRunner().invoke(cli, ["clean", "--apply", "-y"])
    assert "unused   :    2 profiles 2.9 MB" in out.stderr and [a["apply"] for a in sent] == [False, True]
    CliRunner().invoke(cli, ["clean", "--no-profile-caches"])
    assert [a["profile_caches"] for a in sent] == [True, True, False]


# ─── with a real Chrome ─────────────────────────────────────────────────

KEEP = """(async () => {
  document.cookie = 'login=yes; max-age=9999999'; localStorage.cart = '3';
  const db = await new Promise(r => { const q = indexedDB.open('d'); q.onupgradeneeded = () => q.result.createObjectStore('s');
                                      q.onsuccess = () => r(q.result) });
  await new Promise(r => { const t = db.transaction('s', 'readwrite'); t.objectStore('s').put('v', 'k'); t.oncomplete = r });
  await (await caches.open('c')).put('/offline', new Response('saved'));
  const reg = await navigator.serviceWorker.register('/sw.js');
  while (!reg.active) await new Promise(r => setTimeout(r, 50));
  return 'kept' })()"""
LOOK = """(async () => {
  const db = await new Promise(r => { const q = indexedDB.open('d'); q.onsuccess = () => r(q.result) });
  const v = await new Promise(r => { const q = db.transaction('s').objectStore('s').get('k'); q.onsuccess = () => r(q.result) });
  const hit = await (await caches.open('c')).match('/offline');
  return [document.cookie, localStorage.cart, v, hit && await hit.text(),
          (await navigator.serviceWorker.getRegistrations()).length].join() })()"""


def test_a_real_profile_keeps_its_login_and_its_data():
    def worker(handler):
        handler.answer("self.x = 1", kind="text/javascript")
    site = Site({"/": f"<title>shop</title><h1>Shop</h1>{WORDS}", "/sw.js": worker})
    vb = Vb(site)
    try:
        vb.go("/")
        assert vb("eval", expr=KEEP)["value"] == "kept"
        profile = Path(next(r["profile_dir"] for r in vb("session_list")["sessions"] if r["running"]))
        assert vb("clean", apply=True, older_than=0, **ONLY_CACHES)["categories"]["profile_caches"]["count"] == 0
        vb("stop")
        assert (profile / "ChromeCache").is_dir()
        done = vb("clean", apply=True, older_than=0, **ONLY_CACHES)["categories"]["profile_caches"]
        assert done["names"] == [profile.name] and done["bytes"] > 0
        assert not (profile / "Default/Code Cache").exists() and not any((profile / "ChromeCache").iterdir())
        vb("go", url=site.url + "/")
        assert vb("eval", expr=LOOK)["value"] == "login=yes,3,v,saved,1"
    finally:
        vb.close()
        site.close()


@pytest.mark.skipif(not os.environ.get("DISPLAY") or not sys.platform.startswith("linux"), reason="opens a window")
def test_a_profile_that_vb_show_is_about_to_open_is_not_unused(tmp_path):
    """Its Chrome hasn't locked it yet, and the other daemon knows nothing of it."""
    from .test_slow_start import Rig
    rig = Rig(tmp_path, None)
    env = {**os.environ, "HOME": str(rig.daemon.home), "XDG_RUNTIME_DIR": str(rig.daemon.runtime_dir)}
    vb = [sys.executable, "-m", "vibatchium.cli"]
    old = _profile(rig.daemon.home / ".config/vibatchium/profiles", "old")
    (old / "proxy.json").unlink()
    (old / "Default/Preferences").write_text('{"session": {"restore_on_startup": 1}}')
    rig.pin("old", rig.hangs)
    then = time.time() - 30 * DAY
    for p in (old / "Default/Preferences", old / "browser.json", old / "Default", old):
        os.utime(p, (then, then))
    opening = subprocess.Popen([*vb, "show", "old"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        rig.wait_for_a_start()
        files = _files(old)
        found = rig("clean", apply=True)["categories"]
        assert found["profiles"]["count"] == found["profile_caches"]["count"] == 0, found
        assert _files(old) == files and set(files) >= {*CACHES}
        # And one that doesn't exist isn't made by that.
        from vibatchium import login
        login.look_used(tmp_path / "none")
        assert not (tmp_path / "none").exists()
    finally:
        subprocess.run([*vb, "show", "--close", "old"], env=env, capture_output=True, timeout=60)
        opening.wait(60)
        rig.close()

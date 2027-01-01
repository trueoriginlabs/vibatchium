"""Who has a profile's folder is known by the folder, not by the session's name: `start --session job --profile
account`. Nothing deletes or writes in it meanwhile, and a start that is refused writes nothing."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vibatchium.browser_binary import load_session_browser
from vibatchium.daemon import caches

from .test_slow_start import Rig, site  # noqa: F401 — a fixture
from .test_unused_caches import ALL as THERE
from .test_unused_caches import _files
from .test_unused_caches import _profile as _made_up
from .test_wave8_bloat import _inprocess_daemon

FORMS = ["name", "path", "link"]
ALL = [f for f in THERE if f != "proxy.json"]


def _profile(where, name):
    p = _made_up(where, name)
    date = p.stat().st_mtime
    (p / "proxy.json").unlink()     # not a real one: no session would start with it
    os.utime(p, (date, date))
    return p


def _as(form, profiles: Path, name, elsewhere: Path):
    """The folder of this profile, as a caller of `start` may give it."""
    if form == "name":
        return name
    if form == "path":
        return str(profiles / name)
    link = elsewhere / f"link-to-{name}"
    link.symlink_to(profiles / name)
    return str(link)


@pytest.fixture
def held(tmp_path, monkeypatch):
    """A daemon in this process. `await held.start("job", profile=…)` is a start whose Chrome doesn't come until
    `held.go_on.set()`, and then it fails."""
    d, profiles, _ = _inprocess_daemon(tmp_path, monkeypatch, active="default")
    d.go_on, d.profiles, d.tasks = asyncio.Event(), profiles, []

    async def launch(*_a, **_k):
        await d.go_on.wait()
        raise RuntimeError("no browser in this test")
    monkeypatch.setattr(d.registry, "_launch_for", launch)

    async def call(cmd, session="default", **args):
        asked = d.dispatch({"id": "1", "cmd": cmd, "args": {**args, "_session": session}})
        return await asyncio.wait_for(asked, None if cmd == "start" and not d.tasks else 10)

    async def start(session, **args):
        task = asyncio.create_task(call("start", session, headless=True, **args))
        d.tasks.append(task)
        for _ in range(100):
            if d.registry.starting(session):
                return task
            assert not task.done(), task.result()["error"]
            await asyncio.sleep(0.01)
        raise AssertionError("the start isn't under way")

    async def end():
        d.go_on.set()
        await asyncio.wait(d.tasks, timeout=5)
    d.call, d.start, d.end = call, start, end
    return d


# ─── what deletes ───────────────────────────────────────────────────────


@pytest.mark.parametrize("form", FORMS)
async def test_nothing_deletes_the_folder_of_a_start(held, tmp_path, form):
    account = _profile(held.profiles, "account")
    twin = tmp_path / "twins"
    await held.start("job", profile=_as(form, held.profiles, "account", tmp_path))
    (account / "SingletonLock").symlink_to("another-host-1")        # what an older crash has left
    out = await held.call("clean", apply=True, older_than=0)
    assert out["ok"], out
    counts = {k: v["count"] for k, v in out["result"]["categories"].items() if "count" in v}
    assert counts["profiles"] == counts["locks"] == counts["profile_caches"] == 0, counts
    assert (account / "SingletonLock").is_symlink()
    for cmd in ("session_delete", "profile_delete"):
        out = await held.call(cmd, name="account")
        assert not out["ok"] and "'job'" in out["error"], out
    # What the daemon does once a day.
    assert await caches.clear(held.registry, held.profiles, idle_s=0) == {}
    assert [f for f in _files(account) if "Singleton" not in f] == ALL and not twin.exists()
    # `session prune` goes by this.
    [row] = [r for r in (await held.call("session_list"))["result"]["sessions"] if r["name"] == "account"]
    assert row["in_use_by"] == "job" and not row["running"] and "starting" not in row
    await held.end()
    assert (await held.call("session_delete", name="account"))["result"]["deleted"] is True


async def test_the_older_cache_of_the_folder_stays_too(held, tmp_path, monkeypatch):
    monkeypatch.setattr("vibatchium.daemon.paths.cache_mirror_dir",
                        lambda p: tmp_path / "twins" / (p.name if p != held.profiles else ""))
    _profile(held.profiles, "account")
    cache = tmp_path / "twins/account/Default/Cache/Cache_Data"
    cache.mkdir(parents=True)
    only = {"apply": True, "older_than": 0, "profiles": False, "profile_caches": False}
    await held.start("job", profile="account")
    assert (await held.call("clean", **only))["result"]["categories"]["cache_mirror"]["count"] == 0 and cache.exists()
    await held.end()
    assert (await held.call("clean", **only))["result"]["categories"]["cache_mirror"]["count"] == 1


async def test_a_folder_in_the_profile_keeps_the_whole(held):
    account = _profile(held.profiles, "account")
    await held.start("job", profile=str(account / "part"))
    assert not (await held.call("session_delete", name="account"))["ok"] and account.exists()
    await held.end()


def _entry(folder, **more):
    return SimpleNamespace(profile_dir=folder, ephemeral=False, session=SimpleNamespace(mode="launch"), flags={}, **more)


@pytest.mark.parametrize("who", ["running", "warm", "warming", "leftover"])
async def test_whoever_has_the_folder_is_asked(held, who):
    """Under another name each."""
    from vibatchium.daemon.starting import Starting
    account, reg = _profile(held.profiles, "account"), held.registry
    note = Starting("job", False, account)
    ends = asyncio.get_running_loop().create_future()
    if who == "running":
        reg._entries["job"] = _entry(account)
    elif who == "warm":
        reg._warm_sessions["job"] = SimpleNamespace(profile_dir=account)
    elif who == "warming":
        reg._warm_notes["job"] = note
    else:       # nobody waits for this browser any more, and it isn't gone yet
        note.leftover = asyncio.ensure_future(asyncio.wait({ends}))
        reg._keep_leftover(note)
    assert reg.in_use(account) and reg.user_of(account) == "job" and not reg.in_use(held.profiles / "other")
    assert await caches.clear(reg, held.profiles, idle_s=0) == {} and _files(account) == ALL
    if who == "leftover":
        ends.set_result(None)
        await asyncio.sleep(0.05)
        assert not reg.in_use(account)
    for notes in (reg._entries, reg._warm_sessions, reg._warm_notes):
        notes.clear()


async def test_used_again_between_the_look_and_the_clearing(held, monkeypatch):
    account, find = _profile(held.profiles, "account"), caches.find

    def and_then(*args):
        found = find(*args)
        os.utime(account / "Default/Cookies")       # a window was open here, and is closed again
        return found
    monkeypatch.setattr(caches, "find", and_then)
    assert await caches.clear(held.registry, held.profiles) == {} and _files(account) == ALL


async def test_a_throwaway_folder_that_another_start_has_taken_stays(held, monkeypatch):
    """The old session is out of the list while its browser ends."""
    from vibatchium.daemon import backends
    from vibatchium.daemon.starting import Starting
    closing = asyncio.Event()

    async def close(_session):
        await closing.wait()
    monkeypatch.setattr(backends, "close", close)
    folder = held.profiles / "scratch"
    folder.mkdir()
    entry = SimpleNamespace(profile_dir=folder, ephemeral=True, handles={}, frozen=[], flags={},
                            session=SimpleNamespace(mode="launch"))
    held.registry._entries["old"] = entry
    monkeypatch.setattr("vibatchium.daemon.freeze.lift", lambda _e: asyncio.sleep(0))
    ending = asyncio.create_task(held.registry.close("old"))
    await asyncio.sleep(0.05)
    with pytest.raises(AssertionError, match="session 'old' is still ending"):
        await held.start("new", profile="scratch")
    held.registry._starting["new"] = Starting("new", False, folder)
    closing.set()
    await ending
    assert folder.exists()


@pytest.mark.parametrize("where", ["elsewhere", "link", "all-profiles"])
async def test_only_a_profile_of_vb_is_ever_deleted_as_a_throwaway(held, tmp_path, where):
    """Whatever stands in the folder: it may be the user's own, and `.vb-throwaway` a copy."""
    folder = held.profiles if where == "all-profiles" else tmp_path / "elsewhere"
    folder.mkdir(exist_ok=True)
    for name in (".vb-throwaway", "precious.txt"):
        (folder / name).write_text("")
    if where == "link":
        (held.profiles / "link").symlink_to(folder)
    held.registry._remove_throwaway("tmp", held.profiles / "link" if where == "link" else folder)
    assert (folder / "precious.txt").exists()


async def test_no_browser_is_warmed_up_in_a_folder_in_use(held, monkeypatch):
    """It would delete the list of the open tabs, and its Chrome couldn't start anyway."""
    monkeypatch.setenv("VIBATCHIUM_WARM", "both")
    _profile(held.profiles, "account")
    held.registry._entries["job"] = _entry(held.profiles / "account")
    held.registry.schedule_prewarm("account", held.profiles / "account", headless=True)
    assert not held.registry._warm_tasks
    held.registry._entries.clear()


def _warm(held, session, folder, monkeypatch):
    """A browser started ahead, for this session, on this profile. Gives the list of those that were closed."""
    from vibatchium.daemon import backends
    closed = []

    async def close(browser):
        closed.append(browser)
    monkeypatch.setattr(backends, "close", close)
    held.registry._warm_sessions[session] = SimpleNamespace(profile_dir=folder, headless=True, mode="launch")
    return closed


async def test_a_browser_started_ahead_makes_room(held, monkeypatch):
    """`session new account` starts one, and nobody has a session open there."""
    account = _profile(held.profiles, "account")
    closed = _warm(held, "account", account, monkeypatch)
    [row] = [r for r in (await held.call("session_list"))["result"]["sessions"] if r["name"] == "account"]
    assert row["prewarmed"] is True and "in_use_by" not in row
    # Its settings can be changed: it is not taken then.
    assert (await held.call("gpu_set", "account", on=False))["ok"]
    assert (await held.call("persona_set", "job", profile="account"))["ok"]
    await held.start("job", profile="account")
    await asyncio.sleep(0.05)
    assert len(closed) == 1 and not held.registry._warm_sessions and _files(account)
    # From now on the profile is that of `job`, for everybody.
    assert held.registry.user_of(account) == "job" and not (await held.call("gpu_set", "account", on=True))["ok"]
    await held.end()


async def test_the_profile_of_a_browser_started_ahead_can_be_deleted(held, monkeypatch):
    account = _profile(held.profiles, "account")
    closed = _warm(held, "job", account, monkeypatch)
    assert (await held.call("session_delete", name="account"))["result"]["deleted"] is True
    assert len(closed) == 1 and not account.exists()


async def test_a_browser_started_ahead_that_does_not_go_keeps_the_profile(held, monkeypatch):
    account = _profile(held.profiles, "account")
    _warm(held, "job", account, monkeypatch)

    async def stays(_name):
        return False
    monkeypatch.setattr(held.registry, "cancel_prewarm", stays)
    out = await held.call("session_delete", name="account")
    assert not out["ok"] and "started ahead" in out["error"] and account.exists(), out
    assert (await held.call("clean", apply=True, older_than=0))["result"]["categories"]["profiles"]["count"] == 0


@pytest.fixture
def foreign(held):
    """A profile with another one in it, which a Chrome that isn't this daemon's has open."""
    account = _profile(held.profiles, "account")
    inner = account / "work" / "inner"
    inner.mkdir(parents=True)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={inner}"])
    (inner / "SingletonLock").symlink_to(f"{socket.gethostname()}-{other.pid}")
    yield SimpleNamespace(account=account, end=lambda: (other.kill(), other.wait()))
    other.kill()
    other.wait()


async def test_a_foreign_browser_in_a_folder_in_the_profile_keeps_it(held, foreign):
    out = await held.call("session_delete", name="account")
    assert not out["ok"] and "'work/inner'" in out["error"] and foreign.account.exists(), out
    foreign.end()
    assert (await held.call("session_delete", name="account"))["result"]["deleted"] is True


async def test_and_a_throwaway_one_too(held, foreign):
    held.registry._remove_throwaway("account", foreign.account)
    assert foreign.account.exists()
    foreign.end()
    held.registry._remove_throwaway("account", foreign.account)
    assert not foreign.account.exists()


# ─── what writes ────────────────────────────────────────────────────────

SETTINGS = [("gpu_set", {"on": True}), ("gpu_clear", {}), ("proxy_set", {"url": "http://host.test:1"}), ("proxy_clear", {}),
            ("geo_set", {"country": "DE"}), ("geo_clear", {}), ("persona_set", {"on": True}), ("persona_set", {"on": False}),
            ("checkpoint_delete", {"name": "one"})]


def _tree(where):
    """Every folder and file, with its date and what is in it."""
    return {str(p.relative_to(where)): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in sorted(where.rglob("*"))}


@pytest.mark.parametrize("session", ["job", "account"])
@pytest.mark.parametrize("cmd, args", SETTINGS, ids=[f"{c}-{a.get('on', '')}" for c, a in SETTINGS])
async def test_no_setting_is_written_while_a_start_reads_them(held, cmd, args, session):
    account = _profile(held.profiles, "account")
    (account / "geo.json").write_text('{"timezone_id": "Europe/Berlin"}')
    (account / "gpu.json").write_text('{"on": true}')
    (account / "checkpoints").mkdir()
    (account / "checkpoints/one.json").write_text("{}")
    await held.start("job", profile="account")
    before = _tree(held.profiles)
    out = await held.call(cmd, session, **args)
    assert not out["ok"] and "starting" in out["error"], out
    assert _tree(held.profiles) == before
    await held.end()


async def test_what_is_set_is_said_of_the_right_folder(held):
    account = _profile(held.profiles, "account")
    (account / "geo.json").write_text('{"timezone_id": "Europe/Berlin"}')
    await held.start("job", profile="account")
    assert (await held.call("geo_info", "job"))["result"]["timezone_id"] == "Europe/Berlin"
    assert not (held.profiles / "job").exists()
    await held.end()


POSTURE = {"gpu": True, "scale": 2, "browser_binary": sys.executable}
REFUSED = {
    "own-name": ("job", {}, "just starting"),
    "folder": ("other", {"profile": "account"}, "just starting"),
    "folder-by-path": ("other", {"profile": "PATH"}, "just starting"),
    "running": ("other", {"profile": "open"}, "'reader'"),
    "scale": ("other", {"scale": "wide"}, "scale"),
    "binary": ("other", {"browser_binary": "/nowhere/at/all"}, "/nowhere"),
    "headed": ("other", {"headless": False}, "DISPLAY"),
    "ephemeral": ("other", {"profile": "saved", "ephemeral": True}, "saved profile"),
    "backend": ("other", {"backend": "netscape"}, "netscape"),
    "cap": ("other", {}, "VIBATCHIUM_MAX_SESSIONS"),
    "memory": ("other", {}, "memory admission floor"),
    "nodriver": ("other", {"backend": "nodriver"}, "removed in 0.28.0"),
    "nodriver-while-it-runs": ("reader", {"backend": "nodriver"}, "removed in 0.28.0"),
    "proxy": ("other", {"profile": "proxied"}, "saved proxy that can't be used"),
    "saved-binary-gone": ("other", {"profile": "gone", "browser_binary": None}, "'/nowhere/at/all' does not exist"),
    "default-binary-gone": ("other", {"browser_binary": ""}, "VIBATCHIUM_BROWSER_BINARY is unusable"),
    "no-folder": ("other", {"profile": "ELSEWHERE/a-file"}, "a-file"),
    "in-no-folder": ("other", {"profile": "ELSEWHERE/a-file/account"}, "a-file"),
}


def _pin(profile, binary):
    (profile / "browser.json").write_text(json.dumps({"path": binary}))


@pytest.mark.parametrize("why", REFUSED)
async def test_a_refused_start_writes_nothing(held, monkeypatch, tmp_path, why):
    session, args, words = REFUSED[why]
    for name in ("account", "open", "saved", "pinned", "proxied", "gone"):
        _profile(held.profiles, name)
    _pin(held.profiles / "pinned", sys.executable)
    _pin(held.profiles / "gone", "/nowhere/at/all")
    (held.profiles / "proxied/proxy.json").write_text("{")
    (tmp_path / "a-file").write_text("")
    monkeypatch.setattr("vibatchium.daemon.paths.PINS_DIR", tmp_path / "pins")
    await held.start("job", profile="account")
    held.registry._entries["reader"] = _entry(held.profiles / "open")
    if why == "headed":
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    if why == "cap":
        monkeypatch.setenv("VIBATCHIUM_MAX_SESSIONS", "2")
    if why == "memory":
        monkeypatch.setattr("vibatchium.daemon.registry._ram_floor_blocked", lambda: 5)
    if why == "default-binary-gone":
        monkeypatch.setenv("VIBATCHIUM_BROWSER_BINARY", "/nowhere/at/all")
    if args.get("profile") == "PATH":
        args = {**args, "profile": str(held.profiles / "account")}
    if "ELSEWHERE" in args.get("profile", ""):
        args = {**args, "profile": args["profile"].replace("ELSEWHERE", str(tmp_path))}
    args = {k: v for k, v in {"headless": True, **POSTURE, **args}.items() if v is not None}
    before = _tree(tmp_path)
    out = await held.call("start", session, **args)
    assert not out["ok"] and words in out["error"], out
    assert _tree(tmp_path) == before
    held.registry._entries.clear()
    await held.end()


@pytest.mark.parametrize("saved, args", [
    ("/nowhere/at/all", {"browser_binary": ""}),
    ("/nowhere/at/all", {"browser_binary": sys.executable})], ids=["clear", "another"])
async def test_what_the_error_about_a_saved_binary_names_repairs_it(held, monkeypatch, saved, args):
    """What counts is the browser as it will be, not the one that is still saved."""
    account = _profile(held.profiles, "account")
    _pin(account, saved)
    held.go_on.set()
    out = await held.call("start", "account", headless=True, **args)
    assert "no browser in this test" in out["error"], out       # so far it came
    assert load_session_browser(account, managed_root=held.profiles) == (args["browser_binary"] or None)


async def test_the_settings_of_a_running_session_go_to_its_own_folder(held):
    """Whatever `profile` this second `start` names: it starts nothing."""
    for name in ("account", "other"):
        _profile(held.profiles, name)
    entry = _entry(held.profiles / "account", touch=lambda: None)
    entry.session.headless = True
    held.registry._entries["job"] = entry
    out = await held.call("start", "job", headless=True, profile="other", gpu=True)
    assert out["result"]["gpu_pending"] is True, out
    assert (held.profiles / "account/gpu.json").exists() and not (held.profiles / "other/gpu.json").exists()
    held.registry._entries.clear()


@pytest.mark.parametrize("backend", ["patchright", "auto"])
async def test_both_names_of_the_backend_are_the_same(held, monkeypatch, backend):
    async def launch(*_a, **_k):
        return _entry(held.profiles / "job").session
    monkeypatch.setattr(held.registry, "_launch_for", launch)
    out = await held.call("start", "job", headless=True, backend=backend)
    assert out["result"]["backend"] == held.registry._entries["job"].flags["backend"] == "patchright"
    held.registry._entries.clear()


# ─── with real browsers and the command line ────────────────────────────


@pytest.fixture
def rig(tmp_path, site):  # noqa: F811
    rig = Rig(tmp_path, site)
    yield rig
    rig.close()


def test_a_folder_elsewhere_survives_a_close_during_the_start(rig, tmp_path):
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    for name in (".vb-throwaway", "precious.txt"):
        (folder / name).write_text("")
    start = rig.later("start", "tmp", headless=True, ephemeral=True, profile=str(folder), browser_binary=rig.hangs)
    rig.wait_for_a_start()
    rig("session_close", name="tmp")
    assert "was closed while" in start.result(40)[0] and rig.free("tmp", 15)
    assert (folder / "precious.txt").exists()


def test_prune_and_start_with_a_browser_started_ahead(tmp_path, site):  # noqa: F811
    rig = Rig(tmp_path, site, VIBATCHIUM_WARM="both")
    try:
        for name in ("account", "second"):
            rig("session_new", name=name)
        env = {**os.environ, "HOME": str(rig.daemon.home), "XDG_RUNTIME_DIR": str(rig.daemon.runtime_dir)}
        time.sleep(3)
        assert rig("start", "job", headless=True, profile="account")["started"]
        assert rig("go", "job", url=site.url + "/one")["title"] == "one"
        out = subprocess.run([sys.executable, "-m", "vibatchium.cli", "session", "prune", "-y"], env=env, capture_output=True,
                             text=True, timeout=60)
        assert "deleted: second" in out.stderr and "skip account: in use by session 'job'" in out.stderr, out
    finally:
        rig.close()


@pytest.mark.parametrize("form", FORMS)
def test_the_login_survives(rig, tmp_path, form):
    profiles = rig.daemon.home / ".config/vibatchium/profiles"

    def vb(*args):
        out = subprocess.run([sys.executable, "-m", "vibatchium.cli", *args], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "HOME": str(rig.daemon.home), "XDG_RUNTIME_DIR": str(rig.daemon.runtime_dir)})
        return out.stdout + out.stderr
    rig("go", "account", url=rig.site.url + "/one")
    rig("eval", "account", expr="(document.cookie = 'login=yes; max-age=9999999', localStorage.k = 'v')")
    rig("session_close", name="account")
    then = time.time() - 30 * 86400
    for path in (profiles / "account", *(profiles / "account").rglob("*")):
        os.utime(path, (then, then), follow_symlinks=False)
    # Two others are starting, so `job` waits for its turn, and no Chrome shows yet that the folder is in use.
    others = [rig.later("start", f"other-{i}", headless=True, browser_binary=rig.slow) for i in range(2)]
    rig.wait_for_a_start()
    job = rig.later("start", "job", headless=True, profile=_as(form, profiles, "account", tmp_path))
    time.sleep(0.5)
    vb("clean", "--apply", "-y")
    said = vb("session", "prune", "--older-than", "14d", "-y")
    assert "skip account: in use by session 'job'" in said, said
    assert "'job'" in rig.later("session_delete", name="account").result(20)[0]
    assert not job.done()
    assert job.result(60)[0]["started"], job.result()
    rig("go", "job", url=rig.site.url + "/one")
    assert rig("eval", "job", expr="document.cookie + '|' + localStorage.k")["value"] == "login=yes|v"
    [other.result(60) for other in others]

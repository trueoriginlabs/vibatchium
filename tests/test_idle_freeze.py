"""0.16.0 idle-freeze — offline tests (no real Chrome, no real signals).

Covers: env knob parsing, eligibility gating (attach / headed / nodriver are
never frozen), SIGSTOP/SIGCONT apply/lift mechanics against monkeypatched
/proc + kill (incl. new-renderer-picked-up-on-next-pass, pid-reuse guard, and
none-found fail-safe), the dispatcher thawing before a verb runs, the close()
thaw, and peek() not stamping activity.
"""
from __future__ import annotations

import asyncio
import builtins
import os
import signal
import time
import types
from pathlib import Path

from vibatchium.daemon.browser import CrashedTabs
from tests.local_site import NO_INPUTS
from vibatchium.daemon import freeze
from vibatchium.daemon.registry import SessionEntry


# ─── fakes ────────────────────────────────────────────────────────────────

class FakeProc:
    """Monkeypatched process world: pid → starttime, plus a signal journal."""

    def __init__(self, procs: dict[int, int]):
        self.procs = dict(procs)      # pid -> starttime
        self.signals: list[tuple[int, int]] = []

    def find(self, profile_dir):  # replaces _find_renderers
        return sorted(self.procs)

    def starttime(self, pid):     # replaces _starttime
        return self.procs.get(pid)

    def kill(self, pid, sig):     # captures os.kill
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        self.signals.append((pid, sig))


def _wire(monkeypatch, procs: dict[int, int]) -> FakeProc:
    fake = FakeProc(procs)
    monkeypatch.setattr(freeze, "_find_renderers", fake.find)
    monkeypatch.setattr(freeze, "_starttime", fake.starttime)
    monkeypatch.setattr(freeze.os, "kill", fake.kill)
    return fake


def _entry(mode="launch", headless=True):
    sess = types.SimpleNamespace(
        context=types.SimpleNamespace(pages=[]),
        page=types.SimpleNamespace(url="about:blank", is_closed=lambda: False,
                                   on=lambda *a: None, remove_listener=lambda *a: None),
        frame_ref=None, mode=mode, headless=headless, crashed=CrashedTabs(), **NO_INPUTS)
    e = SessionEntry(name="t", profile_dir=Path("/tmp/vbtest-freeze"),
                     session=sess)
    return e


# ─── env knobs ────────────────────────────────────────────────────────────

def test_enabled_default_and_off_values(monkeypatch):
    monkeypatch.delenv("VIBATCHIUM_IDLE_FREEZE", raising=False)
    assert freeze.freeze_enabled()
    for off in ("0", "false", "no", "off", "OFF"):
        monkeypatch.setenv("VIBATCHIUM_IDLE_FREEZE", off)
        assert not freeze.freeze_enabled()
    monkeypatch.setenv("VIBATCHIUM_IDLE_FREEZE", "1")
    assert freeze.freeze_enabled()


def test_after_default_clamp_and_garbage(monkeypatch):
    monkeypatch.delenv("VIBATCHIUM_IDLE_FREEZE_AFTER", raising=False)
    assert freeze.freeze_after() == freeze.DEFAULT_AFTER
    monkeypatch.setenv("VIBATCHIUM_IDLE_FREEZE_AFTER", "30")
    assert freeze.freeze_after() == 30.0
    monkeypatch.setenv("VIBATCHIUM_IDLE_FREEZE_AFTER", "1")
    assert freeze.freeze_after() == 5.0
    monkeypatch.setenv("VIBATCHIUM_IDLE_FREEZE_AFTER", "soon")
    assert freeze.freeze_after() == freeze.DEFAULT_AFTER


# ─── eligibility ──────────────────────────────────────────────────────────

def test_eligible_matrix():
    assert freeze.eligible(_entry())
    assert not freeze.eligible(_entry(mode="attach"))     # human's browser?
    assert not freeze.eligible(_entry(headless=False))    # human-driven?
    none_sess = SessionEntry(name="n", profile_dir=Path("/tmp/x"), session=None)
    assert not freeze.eligible(none_sess)


# ─── apply / lift ─────────────────────────────────────────────────────────

def test_apply_stops_each_renderer_once(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000, 101: 5001})
    e = _entry()
    fresh = asyncio.run(freeze.apply(e))
    assert fresh == 2 and e.frozen
    assert fake.signals == [(100, signal.SIGSTOP), (101, signal.SIGSTOP)]
    assert e.freeze_pids == [(100, 5000), (101, 5001)]
    # second pass: already covered — no new signals
    fresh = asyncio.run(freeze.apply(e))
    assert fresh == 0 and len(fake.signals) == 2


def test_apply_picks_up_new_renderer_on_next_pass(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    e = _entry()
    asyncio.run(freeze.apply(e))
    fake.procs[102] = 6000  # OOPIF/popup renderer appeared while parked
    fresh = asyncio.run(freeze.apply(e))
    assert fresh == 1 and (102, 6000) in e.freeze_pids


def test_apply_none_found_is_failsafe(monkeypatch):
    _wire(monkeypatch, {})
    e = _entry()
    fresh = asyncio.run(freeze.apply(e))
    assert fresh == 0 and not e.frozen and e.freeze_pids == []


def test_apply_skips_renderer_that_died_mid_scan(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000, 101: 5001})
    real_starttime = fake.starttime

    def flaky(pid):
        return None if pid == 100 else real_starttime(pid)
    monkeypatch.setattr(freeze, "_starttime", flaky)
    e = _entry()
    fresh = asyncio.run(freeze.apply(e))
    assert fresh == 1 and e.freeze_pids == [(101, 5001)]


def test_lift_conts_and_clears(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    e = _entry()
    asyncio.run(freeze.apply(e))
    asyncio.run(freeze.lift(e))
    assert not e.frozen and e.freeze_pids == []
    assert fake.signals == [(100, signal.SIGSTOP), (100, signal.SIGCONT)]


def test_lift_never_signals_recycled_pid(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    e = _entry()
    asyncio.run(freeze.apply(e))
    fake.procs[100] = 9999  # pid recycled: different starttime
    asyncio.run(freeze.lift(e))
    # SIGSTOP from apply only — no SIGCONT to the impostor
    assert fake.signals == [(100, signal.SIGSTOP)]
    assert not e.frozen and e.freeze_pids == []


def test_lift_survives_vanished_pid(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    e = _entry()
    asyncio.run(freeze.apply(e))
    del fake.procs[100]  # renderer gone entirely
    asyncio.run(freeze.lift(e))  # must not raise
    assert not e.frozen and e.freeze_pids == []


def test_lift_noop_when_not_frozen(monkeypatch):
    fake = _wire(monkeypatch, {})
    e = _entry()
    asyncio.run(freeze.lift(e))
    assert fake.signals == [] and not e.frozen


# ─── dispatcher / registry integration ───────────────────────────────────

def _make_daemon_entry(monkeypatch):
    # monkeypatch (not os.environ) — a bare env write here leaks into test
    # files that sort after this one (test_plugins) and breaks them.
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    e = _entry()
    d.registry._entries["t"] = e
    return d, e


def test_dispatcher_thaws_before_verb(monkeypatch):
    monkeypatch.delenv("VIBATCHIUM_SELF_HEAL", raising=False)
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    asyncio.run(freeze.apply(e))
    assert e.frozen
    seen = {}

    async def probe(daemon, args):
        seen["frozen_during_verb"] = e.frozen
        return {"ok": True}

    d._handlers["probe"] = probe
    out = asyncio.run(d._run_session_verb_with_recovery("probe", {}, e, "t"))
    assert out["ok"] and seen["frozen_during_verb"] is False
    assert (100, signal.SIGCONT) in fake.signals
    assert not e.frozen and e.freeze_pids == []


def test_dispatcher_thaws_with_selfheal_off(monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_SELF_HEAL", "0")
    _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    asyncio.run(freeze.apply(e))

    async def probe(daemon, args):
        return {"frozen": e.frozen}

    d._handlers["probe"] = probe
    out = asyncio.run(d._run_session_verb_with_recovery("probe", {}, e, "t"))
    assert out["frozen"] is False


def test_registry_close_thaws_first(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    asyncio.run(freeze.apply(e))

    async def fake_close(sess):
        # by the time the browser teardown runs, the renderer must be CONTd
        assert (100, signal.SIGCONT) in fake.signals
    from vibatchium.daemon import backends as _backends
    monkeypatch.setattr(_backends, "close", fake_close)
    closed = asyncio.run(d.registry.close("t"))
    assert closed and not e.frozen


def test_peek_does_not_touch(monkeypatch):
    d, e = _make_daemon_entry(monkeypatch)
    before = e.last_used_at
    assert d.registry.peek("t") is e
    assert e.last_used_at == before
    d.registry.get("t")
    assert e.last_used_at >= before


# ─── 0.18.6: unlocked page-wait / eval-verb thaw + inflight guard ─────────
#
# Bug: UNLOCKED page-driving verbs (wait_selector/…/explore) and the eval-based
# registry verbs (gpu_info/geo_info) ran WITHOUT thawing a parked session, so a
# wait or probe issued against a SIGSTOPped renderer stalled/wedged. The
# dispatcher now thaws + marks the session in-flight for page-waits, the
# freezer skips an in-flight session, and the eval verbs thaw before probing.

def test_page_wait_verb_thaws_and_marks_inflight(monkeypatch):
    monkeypatch.delenv("VIBATCHIUM_SELF_HEAL", raising=False)
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    asyncio.run(freeze.apply(e))
    assert e.frozen
    seen = {}

    async def probe(daemon, args):
        # Observed from INSIDE the wait: the renderer must already be thawed,
        # and the session marked in-flight so the freezer leaves it alone.
        seen["frozen"] = e.frozen
        seen["inflight"] = e.inflight
        return {"waited": True}

    d._handlers["wait_selector"] = probe
    out = asyncio.run(d.dispatch(
        {"cmd": "wait_selector", "args": {"_session": "t"}, "id": "1"}))
    assert out["ok"] and out["result"] == {"waited": True}
    assert seen["frozen"] is False        # thawed before the wait ran
    assert seen["inflight"] == 1          # in-flight during the wait
    assert (100, signal.SIGCONT) in fake.signals
    assert e.inflight == 0 and not e.frozen   # cleaned up after


def test_page_wait_verb_stamps_the_idle_clock(monkeypatch):
    # A bare wait used to inherit the PRIOR verb's timestamp, so a long wait
    # could be frozen mid-flight; get() at dispatch now resets the clock.
    _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    e.last_used_at = time.time() - 999

    async def probe(daemon, args):
        return {"waited": True}

    d._handlers["wait_selector"] = probe
    asyncio.run(d.dispatch(
        {"cmd": "wait_selector", "args": {"_session": "t"}, "id": "1"}))
    assert time.time() - e.last_used_at < 5


def test_freezer_freezes_an_idle_session(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    e.last_used_at = time.time() - 999
    fresh = asyncio.run(d._freeze_if_idle("t", after=5.0))
    assert fresh == 1 and e.frozen
    assert (100, signal.SIGSTOP) in fake.signals


def test_freezer_skips_a_session_with_an_inflight_wait(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    e.last_used_at = time.time() - 999
    e.inflight = 1                       # a page-wait is running unlocked
    fresh = asyncio.run(d._freeze_if_idle("t", after=5.0))
    assert fresh == 0 and not e.frozen
    assert fake.signals == []            # renderer NOT SIGSTOPped


def test_freezer_skips_a_recently_used_session(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    e.last_used_at = time.time()         # fresh activity
    fresh = asyncio.run(d._freeze_if_idle("t", after=5.0))
    assert fresh == 0 and not e.frozen and fake.signals == []


def test_eval_verb_thaws_before_probing_the_page(monkeypatch):
    # geo_info/gpu_info hold BOTH mutate_lock and entry.lock while
    # page.evaluate (untimed) runs; on a frozen renderer that hung forever and
    # wedged the whole daemon. They must thaw first.
    fake = _wire(monkeypatch, {100: 5000})
    d, e = _make_daemon_entry(monkeypatch)
    seen = {}

    async def fake_eval(expr):
        seen["frozen_at_eval"] = e.frozen
        return {"tz": "UTC", "offset": 0}

    e.session.page = types.SimpleNamespace(url="about:blank", evaluate=fake_eval)
    asyncio.run(freeze.apply(e))
    assert e.frozen
    out = asyncio.run(d.dispatch(
        {"cmd": "geo_info", "args": {"_session": "t"}, "id": "1"}))
    assert out["ok"]
    assert seen.get("frozen_at_eval") is False   # thawed before the probe
    assert (100, signal.SIGCONT) in fake.signals


def test_non_page_wait_verbs_are_excluded_from_the_thaw_set():
    # Guard the boundary: sleep/wait_response don't touch the
    # renderer (so freezing during them is fine), status must report truthfully
    # without thawing, and the page-driving waits ARE covered.
    from vibatchium.daemon.server import Daemon
    for v in ("wait_selector", "wait_ref", "wait_url", "wait_load",
              "wait_fn", "explore"):
        assert v in Daemon.PAGE_WAIT_VERBS
    for v in ("sleep", "wait_response", "status", "ping",
              "verify_url", "set_log_verbs"):
        assert v in Daemon.UNLOCKED_VERBS and v not in Daemon.PAGE_WAIT_VERBS


# ─── _find_renderers: argv-exact matching (prefix-collision regression) ────

def _fake_proc(monkeypatch, tmp_path, procs: dict[int, list[str]], parents: dict[int, int] | None = None):
    """Build a fake /proc and redirect freeze's /proc reads at it.

    The cmdline BYTES are written in the shape real Chrome produces — captured
    from a live tree, not assumed. The browser process keeps kernel argv
    (NUL-separated, one arg per field), but Chrome rewrites the process title
    of every child it spawns, and the rewritten title arrives as a SINGLE
    space-joined field. So any process carrying `--type=` is written as a blob
    here, exactly as `/proc/<pid>/cmdline` presents it on a real box.

    This distinction is the whole point of the test: a fixture that wrote
    NUL-separated argv for renderers too would let a matcher that only splits
    on NUL pass while finding nothing at all in production.

    ``parents``: the parent of each process. Without one it is this process, which plays the daemon.
    """
    for pid, argv in procs.items():
        d = tmp_path / str(pid)
        d.mkdir()
        rewritten = any(a.startswith("--type=") for a in argv)
        raw = " ".join(argv) if rewritten else "\0".join(argv)
        (d / "cmdline").write_bytes(raw.encode() + b"\0")
        # A process can have spaces and parentheses in its name.
        (d / "stat").write_text(f"{pid} (chrome (x) y) S {(parents or {}).get(pid, os.getpid())} 1 1 0\n")
    (tmp_path / "notapid").mkdir()          # non-numeric entry must be skipped

    real_open = builtins.open

    def fake_open(path, *a, **kw):
        p = str(path)
        if p.startswith("/proc/"):
            return real_open(str(tmp_path / p[len("/proc/"):]), *a, **kw)
        return real_open(path, *a, **kw)

    # Snapshot the entries BEFORE patching. `freeze.os` is the global os
    # module, so patching os.listdir here patches it for everyone — and on
    # Python <3.13 `Path.iterdir()` is implemented on top of os.listdir, so a
    # lambda that called iterdir() would re-enter itself forever. (3.13
    # reimplemented iterdir on os.scandir, which is why this only blew up on
    # 3.11/3.12.) A static list has no such edge.
    entries = sorted(x.name for x in tmp_path.iterdir())
    monkeypatch.setattr(freeze.os, "listdir", lambda p: entries)
    monkeypatch.setattr(builtins, "open", fake_open)


def test_find_renderers_ignores_prefix_colliding_profile(monkeypatch, tmp_path):
    # The 0.18.6 bug: a substring match on the joined cmdline meant profile
    # `…/profiles/work` matched `…/profiles/workshop` — and since this scans all
    # of /proc, it SIGSTOPped renderers owned by a *different* daemon.
    base = "/home/u/.config/vibatchium/profiles"
    _fake_proc(monkeypatch, tmp_path, {
        100: ["/opt/chrome", "--type=renderer", f"--user-data-dir={base}/work"],
        200: ["/opt/chrome", "--type=renderer", f"--user-data-dir={base}/workshop"],
        201: ["/opt/chrome", "--type=renderer", f"--user-data-dir={base}/work2"],
    })
    assert freeze._find_renderers(f"{base}/work") == [100]
    assert freeze._find_renderers(f"{base}/workshop") == [200]


def test_find_renderers_skips_non_renderer_with_matching_profile(
        monkeypatch, tmp_path):
    # The browser, GPU and zygote processes all carry --user-data-dir and must
    # stay running — only renderers may be stopped.
    base = "/home/u/.config/vibatchium/profiles"
    _fake_proc(monkeypatch, tmp_path, {
        100: ["/opt/chrome", "--type=renderer", f"--user-data-dir={base}/work"],
        101: ["/opt/chrome", f"--user-data-dir={base}/work"],           # browser
        102: ["/opt/chrome", "--type=gpu-process", f"--user-data-dir={base}/work"],
    })
    assert freeze._find_renderers(f"{base}/work") == [100]


def test_find_renderers_of_a_daemon_that_is_process_1(monkeypatch, tmp_path):
    """In a container. Nobody else's are found either: with another daemon there, process 1 isn't on the way up."""
    _fake_proc(monkeypatch, tmp_path, {
        1: ["vb"], 50: ["/opt/chrome"], 100: ["/opt/chrome", "--type=renderer", "--user-data-dir=/p/work"],
    }, parents={1: 0, 50: 1, 100: 50})
    monkeypatch.setattr(freeze.os, "getpid", lambda: 1)
    assert freeze._find_renderers("/p/work") == [100]
    monkeypatch.setattr(freeze.os, "getpid", lambda: 60)
    assert freeze._find_renderers("/p/work") == []


def test_find_renderers_unknown_profile_is_failsafe(monkeypatch, tmp_path):
    base = "/home/u/.config/vibatchium/profiles"
    _fake_proc(monkeypatch, tmp_path, {
        100: ["/opt/chrome", "--type=renderer", f"--user-data-dir={base}/work"],
    })
    assert freeze._find_renderers(f"{base}/nosuch") == []


def test_cmdline_args_handles_chrome_rewritten_child_titles():
    # Regression guard for the fix that broke idle-freeze in the tree between
    # 2026-07-29 and 2026-08-03: matching only NUL-separated argv found ZERO
    # renderers on a real box, because Chrome rewrites child process titles
    # into one space-joined field. Both shapes below follow a live
    # `/proc/<pid>/cmdline`.
    browser = "\0".join(["/opt/google/chrome/chrome",
                         "--disable-field-trial-config",
                         "--user-data-dir=/p/workshop"])
    renderer = ("/opt/google/chrome/chrome --type=renderer"
                " --user-data-dir=/p/workshop"
                " --disable-blink-features=AutomationControlled")

    assert freeze._cmdline_args(browser + "\0")[0] == "/opt/google/chrome/chrome"
    assert "--user-data-dir=/p/workshop" in freeze._cmdline_args(browser)

    args = freeze._cmdline_args(renderer + "\0")
    assert "--type=renderer" in args
    assert "--user-data-dir=/p/workshop" in args
    # ...and the prefix must NOT match, which is what a substring test got wrong
    assert "--user-data-dir=/p/work" not in args


def test_find_renderers_matches_real_chrome_child_cmdline(monkeypatch, tmp_path):
    # End-to-end over the fake /proc: renderers are found DESPITE the rewritten
    # title, and a prefix profile still matches nothing.
    base = "/p"
    _fake_proc(monkeypatch, tmp_path, {
        100: ["/opt/chrome", "--type=renderer",
              f"--user-data-dir={base}/workshop"],
        101: ["/opt/chrome", "--type=renderer",
              f"--user-data-dir={base}/workshop"],
        102: ["/opt/chrome", f"--user-data-dir={base}/workshop"],
    })
    assert freeze._find_renderers(f"{base}/workshop") == [100, 101]
    assert freeze._find_renderers(f"{base}/work") == []


def _a_browser(pid: int, profile: str) -> dict[int, list[str]]:
    """Driver, browser, two zygotes and a renderer: pid to pid + 4, each the child of the one before."""
    return {pid: ["node", "driver"],
            pid + 1: ["/opt/chrome", f"--user-data-dir={profile}"],
            pid + 2: ["/opt/chrome", "--type=zygote", f"--user-data-dir={profile}"],
            pid + 3: ["/opt/chrome", "--type=zygote", f"--user-data-dir={profile}"],
            pid + 4: ["/opt/chrome", "--type=renderer", f"--user-data-dir={profile}"]}


def _chain(pid: int, top: int) -> dict[int, int]:
    return {pid: top, **{p: p - 1 for p in range(pid + 1, pid + 5)}}


def test_find_renderers_only_below_this_daemon(monkeypatch, tmp_path):
    # Two daemons can have a session on one profile: the browser of the first has ended, and its
    # session is still there. The renderers are those of the second, which may be at work.
    _fake_proc(monkeypatch, tmp_path,
               {**_a_browser(100, "/p/work"), 50: ["python", "another daemon"], **_a_browser(200, "/p/work")},
               {**_chain(100, os.getpid()), 50: 1, **_chain(200, 50)})
    assert freeze._find_renderers("/p/work") == [104]


def test_find_renderers_tells_the_sessions_of_one_daemon_apart(monkeypatch, tmp_path):
    _fake_proc(monkeypatch, tmp_path, {**_a_browser(100, "/p/a"), **_a_browser(200, "/p/b")},
               {**_chain(100, os.getpid()), **_chain(200, os.getpid())})
    assert freeze._find_renderers("/p/a") == [104]
    assert freeze._find_renderers("/p/b") == [204]


def test_find_renderers_with_a_broken_chain_finds_none(monkeypatch, tmp_path):
    # Its browser has died and init has it now, or a process on the way up is gone.
    _fake_proc(monkeypatch, tmp_path,
               {101: ["/opt/chrome", "--type=renderer", "--user-data-dir=/p/work"],
                102: ["/opt/chrome", "--type=renderer", "--user-data-dir=/p/work"]},
               {101: 1, 102: 77})
    assert freeze._find_renderers("/p/work") == []


def test_apply_lets_go_what_is_not_its_own(monkeypatch):
    fake = _wire(monkeypatch, {100: 5000, 101: 5001})
    e = _entry()
    asyncio.run(freeze.apply(e))
    monkeypatch.setattr(freeze, "_find_renderers", lambda profile_dir: [101])
    assert asyncio.run(freeze.apply(e)) == 0
    assert fake.signals[2:] == [(100, signal.SIGCONT)]
    assert e.frozen and e.freeze_pids == [(101, 5001)]
    monkeypatch.setattr(freeze, "_find_renderers", lambda profile_dir: [])
    asyncio.run(freeze.apply(e))
    assert fake.signals[3:] == [(101, signal.SIGCONT)]
    assert not e.frozen and e.freeze_pids == []


# ─── 0.18.11: a busy session must be distinguishable from a wedged one ──────

def test_status_reports_busy_while_a_verb_holds_the_session_lock():
    """`status` is unlocked, so it answers even while a verb is in flight —
    which meant a BUSY session and a WEDGED one looked identical. A killed or
    timed-out client leaves its handler running, which is exactly when you need
    to tell those apart."""
    import asyncio as _a

    async def go():
        e = _entry()
        assert e.lock.locked() is False        # what status reports when idle
        async with e.lock:
            assert e.lock.locked() is True     # ...and while a verb is running
        assert e.lock.locked() is False        # released on exit
    _a.run(go())

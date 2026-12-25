"""Explores that never ended (2026-12-23, docs/explore-session-leak.md).

Four one-shot explores hung in an untimed page call and held every ephemeral
slot, so no other explore on the box could run. Offline: no real Chrome.
"""
from __future__ import annotations

import ast
import asyncio
import gc
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import vibatchium
from vibatchium.daemon import elements as _el
from vibatchium.daemon import handlers as _h
from vibatchium.daemon import secret_guard as _g
from vibatchium.daemon.registry import current_session_ctx
from vibatchium.daemon.settle import bounded, wait_settled

from tests.test_idle_freeze import _entry, _wire


async def _hang(*_a, **_k):
    await asyncio.Event().wait()


def _explore_daemon(monkeypatch, *, text, start=None):
    """A Daemon whose explore building blocks are fakes. Returns (daemon, closed)."""
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    _wire(monkeypatch, {100: 5000})
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    closed: list[str] = []

    async def verify(daemon, args):
        return {"ok": True}

    async def fake_start(daemon, args):
        name = current_session_ctx.get()
        if start is not None:
            await start()
        e = _entry()
        e.name = name
        e.ephemeral = bool(args.get("ephemeral"))
        daemon.registry._entries[name] = e
        return {"started": True}

    async def go(daemon, args):
        return {"url": args["url"], "title": "t", "status": 200}

    async def close(name):
        if d.registry._entries.pop(name, None) is None:
            return False
        closed.append(name)
        return True

    d._handlers.update(verify_url=verify, start=fake_start, go=go, text=text)
    monkeypatch.setattr(d.registry, "close", close)
    return d, closed


def _explore(d, **args):
    return asyncio.run(asyncio.wait_for(d.dispatch(
        {"cmd": "explore", "id": "1",
         "args": {"url": "https://example.com", **args}}), 20))


# ─── the freezer leaves a running explore alone ───────────────────────────

@pytest.mark.parametrize("pin", [{}, {"_session": "cold"}])
def test_freezer_skips_the_session_an_explore_is_reading(monkeypatch, pin):
    # The dispatcher's in-flight mark goes on the session it ROUTED to: not the
    # minted `_ex-` one, and nothing when a pinned session isn't running yet.
    seen = {}

    async def slow_text(daemon, args):
        e = daemon.registry.peek(current_session_ctx.get())
        e.last_used_at = time.time() - 999
        seen["froze"] = await daemon._freeze_if_idle(e.name, after=5.0)
        seen["entry"] = e
        return {"text": "x" * 200}

    d, _ = _explore_daemon(monkeypatch, text=slow_text)
    out = _explore(d, keep_open=True, **pin)
    assert out["ok"], out
    assert seen["froze"] == 0, "the page was SIGSTOPped mid-explore"
    assert seen["entry"].inflight == 0      # released afterwards


# ─── the deadline ─────────────────────────────────────────────────────────

def test_a_hung_explore_gives_up_and_frees_its_slot(monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_EXPLORE_TIMEOUT_S", "0.3")
    d, closed = _explore_daemon(monkeypatch, text=_hang)
    out = _explore(d)
    assert out["ok"] is False
    assert "gave up on https://example.com after 0.3s" in out["error"]
    assert d.registry.count_ephemeral() == 0
    assert len(closed) == 1 and closed[0].startswith("_ex-")


def test_the_deadline_keeps_text_it_already_has(monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_EXPLORE_TIMEOUT_S", "0.3")

    async def text(daemon, args):
        return {"text": "the article"}

    d, closed = _explore_daemon(monkeypatch, text=text)
    d._handlers["screenshot"] = _hang
    out = _explore(d, screenshot="always")
    assert out["ok"] and out["result"]["text"] == "the article"
    assert "gave up" in out["result"]["screenshot_error"]
    assert out["result"]["closed"] is True and len(closed) == 1


def test_the_deadline_shrinks_after_a_slow_launch(monkeypatch):
    # The clients hang up at 240s; launches took 57-96s on the day of the leak.
    limits = []
    real = asyncio.timeout
    monkeypatch.setattr(asyncio, "timeout", lambda s: limits.append(s) or real(s))

    async def text(daemon, args):
        return {"text": "x" * 200}

    now = time.time

    async def late():       # a launch that takes 120s
        monkeypatch.setattr(time, "time", lambda: now() + 120)

    d, _ = _explore_daemon(monkeypatch, text=text, start=late)
    assert _explore(d)["ok"]
    assert limits[-1] == pytest.approx(105, abs=2)      # 225 - 120


def test_the_shrunk_deadline_still_leaves_time_to_load(monkeypatch):
    limits = []
    real = asyncio.timeout
    monkeypatch.setattr(asyncio, "timeout", lambda s: limits.append(s) or real(s))

    async def text(daemon, args):
        return {"text": "x" * 200}

    now = time.time

    async def very_late():
        monkeypatch.setattr(time, "time", lambda: now() + 220)

    d, _ = _explore_daemon(monkeypatch, text=text, start=very_late)
    assert _explore(d)["ok"] and limits[-1] == 30


def test_giving_up_logs_no_credentials(monkeypatch, caplog):
    monkeypatch.setenv("VIBATCHIUM_EXPLORE_TIMEOUT_S", "0.2")
    d, _ = _explore_daemon(monkeypatch, text=_hang)
    out = _explore(d, url="https://bob:hunter2@example.com/a")
    assert "gave up on https://***@example.com/a" in out["error"]
    assert "gave up after" in caplog.text and "hunter2" not in caplog.text


def test_explore_passes_on_an_unknown_title(monkeypatch):
    async def text(daemon, args):
        return {"text": "x" * 200}

    d, _ = _explore_daemon(monkeypatch, text=text)
    go = d._handlers["go"]

    async def no_title(daemon, args):
        return {**await go(daemon, args), "title_error": "unknown"}

    d._handlers["go"] = no_title
    assert _explore(d)["result"]["title_error"] == "unknown"


def test_an_inner_timeout_keeps_its_own_message(monkeypatch):
    async def text(daemon, args):
        raise TimeoutError("inner detail")

    d, _ = _explore_daemon(monkeypatch, text=text)
    assert "inner detail" in _explore(d)["error"]


def test_the_deadline_never_cancels_a_chrome_launch(monkeypatch):
    # Cancelling a launch orphans the Chrome it was starting.
    monkeypatch.setenv("VIBATCHIUM_EXPLORE_TIMEOUT_S", "0.2")

    async def text(daemon, args):
        return {"text": "x" * 200}

    d, _ = _explore_daemon(monkeypatch, text=text, start=lambda: asyncio.sleep(0.6))
    assert _explore(d, _session="cold")["ok"]
    assert _explore(d)["ok"]


# ─── the backstop, for an explore that can't be cancelled ─────────────────

def test_backstop_closes_only_an_overdue_explore(monkeypatch):
    d, closed = _explore_daemon(monkeypatch, text=_hang)
    for name, age, ephemeral in (("_ex-1-1", 999, True), ("_ex-1-2", 5, True),
                                 ("sdk-run", 999, True), ("bot", 999, False)):
        e = _entry()
        e.name, e.ephemeral, e.created_at = name, ephemeral, time.time() - age
        d.registry._entries[name] = e

    async def sweep():
        for name in d.registry.list_running():
            await d._close_if_stuck_explore(name, after=300)

    asyncio.run(sweep())
    assert closed == ["_ex-1-1"]


def test_backstop_runs_with_the_agent_reaper_switched_off(monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_AGENT_SESSION_IDLE_S", "0")
    monkeypatch.setenv("VIBATCHIUM_EXPLORE_TIMEOUT_S", "0.5")
    d, closed = _explore_daemon(monkeypatch, text=_hang)
    e = _entry()
    e.name, e.ephemeral, e.created_at = "_ex-1-1", True, time.time() - 999
    d.registry._entries["_ex-1-1"] = e

    async def run():
        task = asyncio.create_task(d._agent_session_reaper())
        await asyncio.sleep(1.3)        # its poll floor is 1s
        task.cancel()

    asyncio.run(run())
    assert closed == ["_ex-1-1"]


# ─── untimed page calls ───────────────────────────────────────────────────

def _surface(count):
    async def inner_text(sel):
        return "body"

    frame = types.SimpleNamespace(
        locator=lambda sel: types.SimpleNamespace(count=count), child_frames=[])
    return types.SimpleNamespace(main_frame=frame, inner_text=inner_text)


async def _context_destroyed():
    raise RuntimeError("Execution context was destroyed")


@pytest.mark.parametrize("count", [_hang, _context_destroyed])
def test_read_text_survives_a_failed_frameset_check(count):
    async def run():
        return await asyncio.wait_for(_h._read_text(_surface(count)), 10)

    assert asyncio.run(run()) == "body"


def test_bounded_names_what_did_not_answer():
    with pytest.raises(TimeoutError, match="page title: no answer from the page in 0.05s"):
        asyncio.run(bounded(_hang(), "page title", 0.05))


def test_a_timed_out_call_ends_quietly_when_the_browser_closes():
    # Cancelling it made asyncio log an error per call once the browser closed.
    noise = []

    async def run():
        asyncio.get_running_loop().set_exception_handler(lambda _l, c: noise.append(c))
        closed = asyncio.get_running_loop().create_future()
        with pytest.raises(TimeoutError):
            await bounded(closed, "x", 0.01)
        assert not closed.cancelled()
        closed.set_exception(RuntimeError("browser closed"))
        await asyncio.sleep(0)

    asyncio.run(run())
    gc.collect()
    assert not noise


def test_settle_ends_when_playwright_overruns_its_own_timeout():
    # Measured: wait_for_function(timeout=3000) was still pending at 9s on a page
    # that jammed after the call began.
    async def run():
        page = types.SimpleNamespace(wait_for_function=_hang)
        return await asyncio.wait_for(wait_settled(page, cap_ms=200), 5)

    assert asyncio.run(run()) is False


class _Frame:
    """A frame, or a page when it has `frames`. `values` are its filled secrets."""

    def __init__(self, *values, shows="", fail=None, frames=None, children=()):
        self.values, self.shows, self.fail = values, shows, fail
        self.page, self.child_frames, self.url = self, list(children), "https://x.test/"
        if frames is not None:
            self.frames = frames

    async def evaluate(self, js):
        if self.fail:
            raise RuntimeError(self.fail)
        return list(self.values)

    async def aria_snapshot(self, **kw):
        return self.shows


def _snap(page, **kw):
    return asyncio.run(_el.take_snapshot(page, **kw)).raw_yaml


def test_a_secret_is_redacted_with_no_record_of_the_fill():
    # Close a session on an attached Chrome and attach again: the record is gone,
    # the filled page is not.
    assert _snap(_Frame("hunter2", shows="pass: hunter2")) == "pass: «secret»"


def test_secrets_in_nested_frames_are_redacted_longest_first():
    shows, inner = "hunter2-long hunter2", _Frame("hunter2-long")
    for page in (_Frame(shows=shows, frames=[_Frame("hunter2"), inner]),
                 _Frame("hunter2", shows=shows, children=[_Frame(children=[inner])])):
        assert _snap(page) == "«secret» «secret»"


@pytest.mark.parametrize("value, shown", [
    ('pQ"zz\\Kx: #9!', r'pQ\"zz\\Kx: #9!'), ("two  spaces77", "two spaces77"),
    ("trail77 ", "trail77"), ('a"  b', r'a\" b'), ("a\u200bb77", "ab77"),
    ("x\x01y\x7f", r"x\x01y\x7f"), ("nb\u00a0sp", "nb sp")])
def test_secrets_are_found_the_way_a_snapshot_prints_them(value, shown):
    assert _snap(_Frame(value, shows=f'textbox "P": "{shown}"')) == 'textbox "P": "«secret»"'


def test_a_page_too_busy_for_the_first_look_is_asked_again():
    # Busy for a moment: the lookup gave up, the snapshot waited and got the text.
    for marked in (False, True):
        page = _Frame("hunter2", shows="pass: hunter2", fail="busy")
        if marked:
            _g.mark_frame(page, page)

        async def recovers(page=page, **kw):
            page.fail = None
            return page.shows

        page.aria_snapshot = recovers
        assert _snap(page, strict=marked) == "pass: «secret»"


def test_a_page_that_answers_is_asked_once():
    page, asked = _Frame("hunter2", shows="pass: hunter2"), []
    real = page.evaluate
    page.evaluate = lambda js: asked.append(1) or real(js)
    assert _snap(page) == "pass: «secret»" and asked == [1]


def test_a_reload_after_the_snapshot_does_not_lose_the_secret():
    page = _Frame("hunter2")

    async def then_reloads(**kw):
        page.values = ()
        return "pass: hunter2"

    page.aria_snapshot = then_reloads
    assert _snap(page) == "pass: «secret»"


def test_an_iframe_already_gone_does_not_stop_the_model():
    ad = _Frame(fail="Frame was detached")
    ad.is_detached = lambda: True
    assert _snap(_Frame(shows="news", frames=[_Frame(), ad]), strict=True) == "news"


def test_a_short_secret_does_not_break_the_refs():
    assert _snap(_Frame("1", shows='textbox "P" [ref=f1e1]: "1"')) \
        == 'textbox "P" [ref=f1e1]: "«secret»"'


def test_only_a_frame_that_held_a_secret_can_withhold_the_text():
    # A hung ad iframe, long after the login, must not cost `map` its answer.
    login, ad = _Frame(), _Frame(fail="no answer")
    page = _Frame(shows="news", frames=[login, ad])
    _g.mark_frame(page, login)
    assert _snap(page) == "news"
    with pytest.raises(_el.SecretsUnchecked):       # but it does for a model
        _snap(page, strict=True)
    _g.mark_frame(page, ad)
    with pytest.raises(RuntimeError, match="withheld") as err:
        _snap(page)
    assert "news" not in str(err.value)


@pytest.mark.parametrize("fail, sent", [(None, ["pass: «secret»"]), ("no answer", [])])
def test_observe_never_sends_a_secret_to_the_model(monkeypatch, fail, sent):
    from vibatchium.daemon import observe
    got, cached = [], []

    async def llm(intent, url, text, **kw):
        got.append(text)

    monkeypatch.setattr(observe, "llm_plan", llm)
    monkeypatch.setattr(observe, "cache_put", lambda *a: cached.append(a))
    page = _Frame("hunter2", shows="pass: hunter2", fail=fail)      # never marked
    out = asyncio.run(observe.observe(page, "log in", use_llm=True, force_refresh=True))
    assert got == sent
    # A plan made without the model must not be served to the next --llm call.
    assert bool(cached) is not bool(out.get("llm_skipped")) and bool(cached) is bool(sent)


def test_an_unanswered_mask_is_not_reported_as_masked(monkeypatch):
    async def timed_out(call, what, timeout_s=0, **kw):
        call.close()
        raise TimeoutError(what)

    monkeypatch.setattr(_h, "bounded", timed_out)
    handle = types.SimpleNamespace(evaluate=lambda js: _hang())
    # _fill_secret refuses to write unless this is "masked" or "password".
    assert asyncio.run(_h._mask_secret_render(handle)) == "error"


def _quick(monkeypatch, module):
    """Make every `bounded` in `module` give up at once."""
    monkeypatch.setattr(module, "bounded",
                        lambda call, what, timeout_s=0, **kw: bounded(call, what, 0.05, **kw))


def _page_daemon(monkeypatch, page, **context):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    _wire(monkeypatch, {})
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    e = _entry()
    e.session.page = page
    e.session.context = types.SimpleNamespace(pages=[page], **context)
    d.registry._entries["t"] = e
    return d


def _run(d, cmd, **args):
    return asyncio.run(asyncio.wait_for(
        d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": "t", **args}}), 10))


def test_go_says_so_when_the_title_is_unknown(monkeypatch):
    # Walls are recognised by title, so an empty one must not read as "no wall".
    async def goto(url, **kw):
        return types.SimpleNamespace(status=403)

    page = types.SimpleNamespace(url="https://x.test/", goto=goto, title=_hang)
    d = _page_daemon(monkeypatch, page)
    _quick(monkeypatch, _h)
    out = _run(d, "go", url="https://x.test/", wait_for_render=False)
    assert out["ok"], out
    assert out["result"]["title"] == "" and "bot wall" in out["result"]["title_error"]


def test_go_retries_a_title_lost_to_a_reload(monkeypatch):
    calls = []

    async def goto(url, **kw):
        return types.SimpleNamespace(status=403)

    async def title():
        calls.append(1)
        if len(calls) == 1:
            await _hang()
        return "Just a moment..."

    page = types.SimpleNamespace(url="https://x.test/", goto=goto, title=title)
    d = _page_daemon(monkeypatch, page)
    _quick(monkeypatch, _h)
    out = _run(d, "go", url="https://x.test/", wait_for_render=False)
    assert out["result"]["walled"] == "cloudflare" and "title_error" not in out["result"]


def test_one_hung_tab_does_not_hide_the_others(monkeypatch):
    async def title():
        return "fine"

    stuck = types.SimpleNamespace(url="https://stuck.test/", title=_hang)
    d = _page_daemon(monkeypatch, stuck)
    d.registry._entries["t"].session.context.pages.append(
        types.SimpleNamespace(url="https://ok.test/", title=title))
    _quick(monkeypatch, _h)
    out = _run(d, "pages")
    assert [p["title"] for p in out["result"]["pages"]] == ["", "fine"]


def test_fetch_refuses_rather_than_guess_the_browser_identity(monkeypatch):
    # The fallback would send the preset's client hints, which contradict it.
    from vibatchium.daemon import handlers_extra as _x

    async def cookies(*a):
        return []

    page = types.SimpleNamespace(url="https://x.test/", evaluate=_hang)
    d = _page_daemon(monkeypatch, page, cookies=cookies)
    _quick(monkeypatch, _x)
    out = _run(d, "fetch", url="https://127.0.0.1:9/", allow_internal=True)
    assert out["ok"] is False and "browser identity" in out["error"]


def test_a_press_that_times_out_is_released(monkeypatch):
    from vibatchium import humanize as _hz
    sent = []

    async def ok(*a, **k):
        sent.append("up")

    async def nothing(*a, **k):
        pass

    _quick(monkeypatch, _hz)
    page = types.SimpleNamespace(mouse=types.SimpleNamespace(move=nothing, down=_hang, up=ok))
    with pytest.raises(TimeoutError):
        asyncio.run(_hz.humanized_click(page, 5, 5, cursor_pos=(4, 4)))
    assert sent == ["up"]


def test_input_that_times_out_says_it_may_still_land(monkeypatch):
    kb = types.SimpleNamespace(press=lambda k: _hang())
    d = _page_daemon(monkeypatch, types.SimpleNamespace(url="https://x.test/", keyboard=kb))
    _quick(monkeypatch, _h)
    assert "may still take effect" in _run(d, "keys", keys="Enter")["error"]


def test_a_press_that_times_out_still_counts_as_held(monkeypatch):
    from vibatchium.daemon import handlers_extra as _x
    mouse = types.SimpleNamespace(down=lambda **k: _hang())
    d = _page_daemon(monkeypatch, types.SimpleNamespace(url="https://x.test/", mouse=mouse))
    _quick(monkeypatch, _x)
    out = _run(d, "mouse", action="down", x=1, y=1)
    assert "may still take effect" in out["error"]
    assert d.registry._entries["t"].flags["_buttons_down"]      # ambient must not drag


def test_no_page_call_is_awaited_without_a_time_limit():
    """These wait forever on a stuck page, some despite taking a `timeout`.
    Wrap them in `settle.bounded`."""
    untimed = {"evaluate", "evaluate_handle", "title", "count", "content",
               "screenshot", "wait_for_function", "pdf",
               "set_viewport_size", "emulate_media"}
    # Its callers put the time limit around the whole read.
    allowed = {("handlers.py", "surface.content()")}
    bad = []
    for path in Path(vibatchium.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)):
                continue
            on = ast.unparse(node.value.func.value)
            raw_input = on == "m" or on.endswith((".mouse", ".keyboard"))
            call = ast.unparse(node.value)
            if ((node.value.func.attr in untimed or raw_input)
                    and (path.name, call) not in allowed):
                bad.append(f"{path.name}:{node.lineno} {call[:60]}")
    assert not bad, "untimed page calls:\n" + "\n".join(bad)


# ─── plumbing ─────────────────────────────────────────────────────────────

def test_a_client_that_left_is_not_an_unhandled_exception(monkeypatch):
    d, _ = _explore_daemon(monkeypatch, text=_hang)

    class Writer:
        def write(self, data): pass
        async def drain(self): raise ConnectionResetError("Connection lost")
        def close(self): pass
        async def wait_closed(self): pass

    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"cmd": "ping", "id": "1"}\n')
        await d.handle_conn(reader, Writer())

    asyncio.run(run())


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads daemons' env from /proc")
def test_daemon_list_names_a_vb_show_window(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from vibatchium import cli as cli_mod
    from vibatchium.daemon import paths
    (tmp_path / "profiles" / "my.shop").mkdir(parents=True)
    monkeypatch.setattr(paths, "PROFILES_DIR", tmp_path / "profiles")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "vibatchium.daemon.server"],
        env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "vblogin-my_shop")})
    try:
        time.sleep(0.5)
        res = CliRunner().invoke(cli_mod.cli, ["--json", "daemon", "list"])
        row = next(r for r in json.loads(res.output)["daemons"] if r["pid"] == proc.pid)
    finally:
        proc.kill()
        proc.wait()
    assert row["show_window"] == "my.shop" and row["status"] == "vb show my.shop"
    assert 0 <= row["uptime_h"] < 1

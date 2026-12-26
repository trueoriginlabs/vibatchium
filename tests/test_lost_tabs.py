"""0.23.2: no command takes another tab, or what vb kept of a dead one, for the page it was about.
Real crashes and real closes in Chrome; the moment of the close is fixed by the test."""
from __future__ import annotations

import asyncio

import pytest

from vibatchium.daemon.server import Daemon

from tests.test_right_page_right_element import HITS, PAGES, _crash, _in_a_daemon, _is_lost, site  # noqa: F401

PAGES["/form"] = """<title>form</title><h1>Form</h1><button id=b>b</button><input id=i><input id=c type=checkbox>
<input id=f type=file><select id=s><option value=1>1</select><iframe name=q src=/inner></iframe>"""
PAGES["/behind"] = PAGES["/form"].replace("orm<", "orm behind<")
PAGES["/closer"] = "<title>closer</title><button id=x onclick='window.close()'>Close</button>"

ARGS = {
    "act": {"intent": "press b"}, "attr": {"target": "h1", "name": "id"}, "candidates": {"target": "h1"},
    "check": {"target": "#c"}, "checkpoint_save": {"name": "c"}, "click": {"target": "#b"}, "count": {"target": "h1"},
    "dblclick": {"target": "#b"}, "eval": {"expr": "1"}, "eval_handle": {"expr": "1"},
    "expect": {"url_contains": "http", "text_contains": "Form"}, "extract_fields": {"fields": {"a": "h1"}},
    "fill": {"target": "#i", "text": "a"}, "find": {"kind": "text", "query": "Form"}, "focus": {"target": "#i"},
    "frame": {"name": "q"}, "handle_eval": {"handle": "h_1", "expr": "x => 1"}, "highlight": {"target": "h1"},
    "hover": {"target": "h1"}, "is": {"target": "h1"}, "keys": {"keys": "a"}, "mouse": {"action": "move", "x": 5, "y": 5},
    "observe": {"intent": "press b"}, "press": {"target": "#i", "keys": "a"}, "scroll": {"dy": 5},
    "select": {"target": "#s", "value": "1"}, "type": {"target": "#i", "text": "a"}, "uncheck": {"target": "#c"},
    "upload": {"target": "#f", "files": [__file__]}, "upload_next": {"files": [__file__]}, "value": {"target": "#i"},
    "wait_fn": {"expr": "1"}, "wait_ref": {"ref": "@e1"}, "wait_selector": {"selector": "h1"},
    "wait_url": {"pattern": "**"}, "vision_find": {"query": "b"}, "vision_click": {"query": "b"},
    "vision_type": {"query": "b", "text": "a"},
}
VERBS = sorted(Daemon.PAGE_VERBS)
READS = sorted(Daemon.READ_VERBS)
ACTS = sorted(Daemon.PAGE_VERBS - set(READS) - {"vision_click", "vision_type", "handle_eval"})


def _args(cmd, tmp_path):
    more = {"pdf": {"path": str(tmp_path / "p.pdf")}, "text": {"settle": True}}.get(cmd, {})
    return {"timeout_ms": 3000, **ARGS.get(cmd, {}), **more}


def _parts(verbs, n):
    return [pytest.param(verbs[i::n], id=f"part{i + 1}") for i in range(n)]


def _run(site, monkeypatch, steps):  # noqa: F811
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    _in_a_daemon(site, steps)


@pytest.mark.parametrize("verbs", _parts(VERBS, 4))
def test_each_command_says_so_if_it_is_the_first_after_a_crash(site, monkeypatch, tmp_path, verbs):  # noqa: F811
    wrong = {}

    async def steps(do, entry):
        for cmd in verbs:
            await do("go", path="/form")
            await _crash(entry)
            loads = len(HITS)
            out = await do(cmd, **_args(cmd, tmp_path))
            if not (out["ok"] is False and _is_lost(out, f"{site}/form crashed")) or len(HITS) != loads:
                wrong[cmd] = out
            elif not _is_lost(await do("text")):
                wrong[cmd] = "the next command read the blank tab"
    _run(site, monkeypatch, steps)
    assert not wrong


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("verbs", _parts(READS, 5))
def test_no_answer_about_another_tab_if_its_own_closes(site, monkeypatch, tmp_path, verbs, when):  # noqa: F811
    """`before`: the tab closes when the command has begun and nothing is read yet, so all it
    could read is the page behind. `after`: when it has read all, but not yet answered."""
    wrong = {}

    async def steps(do, entry):
        d = entry.daemon
        for cmd in verbs:
            await do("go", path="/behind")
            behind = entry.session.page
            await do("page_new")
            await do("go", path="/form")
            tab, real = entry.session.page, d._handlers[cmd]

            async def closing(daemon, args, real=real, tab=tab):
                if when == "before":
                    await tab.close()
                try:
                    return await real(daemon, args)
                finally:
                    if when == "after":
                        await tab.close()
            d._handlers[cmd] = closing
            out = await do(cmd, **_args(cmd, tmp_path))
            d._handlers[cmd] = real
            if out["ok"] or not out.get("recovered") or f"{site}/form closed during '{cmd}'" not in out["error"]:
                wrong[cmd] = out
            elif entry.session.context.pages != [behind] or entry.session.page is not behind:
                wrong[cmd] = f"{len(entry.session.context.pages)} tabs, {entry.session.page.url}"
    _run(site, monkeypatch, steps)
    assert not wrong


def test_a_command_that_acts_stays_a_success_if_its_tab_closes(site, monkeypatch, tmp_path):  # noqa: F811
    wrong = {}

    async def steps(do, entry):
        d = entry.daemon
        for cmd in ACTS:
            await do("go", path="/behind")
            await do("page_new")
            await do("go", path="/form")
            tab, real = entry.session.page, d._handlers[cmd]

            async def closing(daemon, args, real=real, tab=tab):
                out = await real(daemon, args)
                await tab.close()
                return out
            d._handlers[cmd] = closing
            out = await do(cmd, **_args(cmd, tmp_path))
            d._handlers[cmd] = real
            if not out["ok"]:
                wrong[cmd] = out
        # And for real: a button that closes its own tab.
        await do("page_new")
        await do("go", path="/behind")
        await do("eval", expr="void window.open('/closer')")
        assert (await do("wait_url", pattern="**/closer"))["ok"]
        if not (out := await do("click", target="#x"))["ok"]:
            wrong["a Close button"] = out
        assert (await do("page_close"))["ok"]
    _run(site, monkeypatch, steps)
    assert not wrong


@pytest.mark.parametrize("end", ["crash", "close"])
def test_waits_that_run_while_their_tab_is_lost(site, monkeypatch, end):  # noqa: F811
    """Two at once: both say so, and only one new tab is opened."""
    async def steps(do, entry):
        await do("go", path="/form")
        tabs, before = len(entry.session.context.pages), entry.recovered
        waits = [asyncio.ensure_future(do(cmd, timeout_ms=8000, **args)) for cmd, args in (
            ("wait_selector", {"selector": "#never"}), ("wait_fn", {"expr": "window.never"}),
            ("wait_url", {"pattern": "**/never"}))]
        await asyncio.sleep(0.3)
        await (_crash(entry) if end == "crash" else entry.session.page.close())
        for out in await asyncio.gather(*waits):
            assert out["ok"] is False and out.get("recovered") is True, out
            assert f"{site}/form {'crashed' if end == 'crash' else 'closed'} during 'wait_" in out["error"]
        assert not (await do("text"))["ok"]                     # the blank tab
        assert len(entry.session.context.pages) == tabs + (end == "crash")
        assert entry.recovered <= before + 1
        assert (await do("go", path="/form"))["ok"] and (await do("wait_load"))["ok"]
    _run(site, monkeypatch, steps)


@pytest.mark.parametrize("cmd", ["click", "fill", "expect", "select", "attr", "press", "eval", "text", "wait_selector"])
def test_a_command_ends_when_its_page_crashes(site, monkeypatch, cmd):  # noqa: F811
    """Playwright's own call sometimes runs on. So the handler here is one that never ends."""
    async def steps(do, entry):
        await do("go", path="/form")
        stopped = []

        async def never(daemon, args):
            try:
                await asyncio.sleep(3600)
            finally:
                stopped.append(cmd)
        entry.daemon._handlers[cmd] = never
        run = asyncio.ensure_future(do(cmd, **ARGS.get(cmd, {})))
        await asyncio.sleep(0.1)
        await _crash(entry)
        assert _is_lost(await asyncio.wait_for(run, 5), f"/form crashed during '{cmd}'")
        assert stopped == [cmd] and not entry.lock.locked()
        assert (await do("go", path="/form"))["ok"] and (await do("title"))["ok"]
    _run(site, monkeypatch, steps)


def test_a_wait_does_not_take_over_the_tab_that_was_chosen_meanwhile(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/behind")
        await do("page_new")
        await do("go", path="/form")
        tab = entry.session.page
        wait = asyncio.ensure_future(do("wait_selector", selector="#never", timeout_ms=8000))
        await asyncio.sleep(0.2)
        await do("page_switch", index=0)
        chosen = entry.session.page
        cdp = await entry.session.context.new_cdp_session(tab)
        asyncio.ensure_future(cdp.send("Page.crash")).add_done_callback(lambda t: t.cancelled() or t.exception())
        out = await wait
        assert out.get("recovered") is True and "/form crashed" in out["error"], out
        assert entry.session.page is chosen and "behind" in str(await do("title"))
        assert (await do("page_switch", index=1))["ok"]         # the dead tab, chosen by hand
        assert _is_lost(await do("title"), "/form crashed")
        await do("page_switch", index=1)
        assert (await do("page_close"))["ok"] and "behind" in str(await do("title"))
    _run(site, monkeypatch, steps)


def test_each_page_command_is_a_read_or_acts():
    assert Daemon.READ_VERBS < Daemon.PAGE_VERBS
    assert not Daemon.READ_VERBS & {"click", "press", "keys", "mouse", "fill", "type", "select", "check", "eval",
                                    "eval_handle", "act", "upload", "dismiss_banners", "checkpoint_save"}

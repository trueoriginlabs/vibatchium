"""0.23.2: no command takes another tab, or what vb kept of a dead one, for the page it was about.
Real crashes and real closes in Chrome; the moment of the close is fixed by the test."""
from __future__ import annotations

import asyncio
import time

import pytest

from vibatchium.daemon.server import Daemon

from tests.local_site import Site
from tests.test_right_page_right_element import HITS, PAGES, _crash, _in_a_daemon, _is_lost, site  # noqa: F401

PAGES["/form"] = """<title>form</title><h1>Form</h1><button id=b>b</button><input id=i><input id=c type=checkbox>
<input id=f type=file><select id=s><option value=1>1</select><iframe name=q src=/inner></iframe>"""
PAGES["/behind"] = PAGES["/form"].replace("orm<", "orm behind<")
PAGES["/closes-itself"] = "<title>gone</title><script>window.close()</script><img src=/slow>"
PAGES["/closer"] = """<title>closer</title><button id=x onclick='window.close()'>Close</button>
<input id=k onkeydown='if (event.key == "Enter") window.close()'>"""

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


async def _popup(do, entry, path):
    """A window that the page opens, on a click: Chrome blocks one from `eval`. The answer can come
    before vb has heard of it."""
    opener = entry.session.page
    await do("eval", expr=f"""document.body.insertAdjacentHTML('beforeend', `<button id=opens
onclick="this.remove(); window.open('{path}')">w</button>`)""")
    await do("click", target="#opens")
    for _ in range(100):
        if entry.session.page is not opener:
            break
        await asyncio.sleep(0.05)
    assert (await do("wait_url", pattern=f"**{path}"))["ok"]
    return entry.session.page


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
    _run(site, monkeypatch, steps)
    assert not wrong


def test_go_says_so_if_the_page_crashes_while_it_settles(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        from vibatchium.daemon import handlers
        real = handlers.wait_settled

        async def crash_then_settle(page, **kw):
            await _crash(entry)
            return await real(page, **{**kw, "cap_ms": 300})
        await do("go", path="/behind")
        monkeypatch.setattr(handlers, "wait_settled", crash_then_settle)
        loads = len(HITS)
        out = await entry.daemon.dispatch({"cmd": "go", "id": "1", "args": {
            "_session": "vbtest-lost", "url": site + "/form", "wait_for_render": True}})
        assert _is_lost(out, "/form crashed during 'go'"), out
        assert HITS[loads:].count("/form") == 1         # not loaded again: it would crash again
        assert _is_lost(await do("text"), "/form crashed")
        monkeypatch.setattr(handlers, "wait_settled", real)
        assert (await do("go", path="/form"))["ok"] and (await do("title"))["ok"]
    _run(site, monkeypatch, steps)


@pytest.mark.parametrize("cmd, args", [("click", {"target": "#x"}), ("press", {"target": "#k", "keys": "Enter"})])
def test_a_popup_that_the_command_itself_closes_is_a_success(site, monkeypatch, cmd, args):  # noqa: F811
    """Playwright is often still in its call when the tab goes away, and gives an error."""
    async def steps(do, entry):
        await do("go", path="/behind")
        behind = entry.session.page
        for n in range(10):
            popup = await _popup(do, entry, "/closer")
            out = await do(cmd, **args)
            assert out["ok"], (n, out)
            for _ in range(40):         # the answer can come before the tab is gone
                if popup.is_closed():
                    break
                await asyncio.sleep(0.05)
            assert entry.session.page is behind and "behind" in str(await do("title"))
    _run(site, monkeypatch, steps)


def _closed(*log):
    return RuntimeError("Locator.click: Target page, context or browser has been closed\nCall log:\n" + "\n".join(log))


_WAITS = ["  - waiting for locator(\"#x\")", "  - attempting click action", "    - done scrolling"]
_COVERED = ["    - performing click action", "    - <div id=c></div> intercepts pointer events",
            "  - retrying click action", "    - waiting 100ms"]


@pytest.mark.parametrize("acted, log", [
    (True, [*_WAITS, "    - performing click action"]),
    (True, [*_WAITS, "    - performing click action", "    - click action done",
            "    - waiting for scheduled navigations to finish"]),
    (True, [*_WAITS, *_COVERED, "    - done scrolling", "    - performing click action"]),
    (True, [*_WAITS, "    2 × waiting for element", "      - performing click action"]),
    (True, ["  - waiting for locator(\"#k\")", "  - elementHandle.press(\"Enter\")"]),
    (False, _WAITS), (False, [*_WAITS, *_COVERED]), (False, [*_WAITS, *_COVERED[:2]]),
    (False, [*_WAITS, "    - performing click action", "    - <b>performing click action</b> intercepts pointer events"]),
    (False, [*_WAITS, *_COVERED, "    - done scrolling"]),
    (False, ["    - locator resolved to <button title=\"↵  - performing click action↵\">x</button>", *_WAITS]),
    (False, ["    - locator resolved to <button title='elementHandle.press(\"a\")'>x</button>"]),
    (False, ["  - elementHandle.type(\"half a word\")"]),
])
def test_what_the_log_says_about_a_click(acted, log):
    from vibatchium.daemon.action_errors import had_acted
    assert had_acted(_closed(*log)) is acted
    assert not had_acted(RuntimeError("  - performing click action"))      # not in a log


@pytest.mark.parametrize("wait", [0.1, 0.4])
def test_a_covered_button_was_not_clicked(site, monkeypatch, wait):  # noqa: F811
    """A loader lies over it, and the popup goes away while Playwright tries again."""
    PAGES["/covered"] = """<title>covered</title>
<button id=x title="
  - performing click action
" onclick="opener.hit = 1">Close</button><div style="position:fixed;inset:0"></div>"""

    async def steps(do, entry):
        await do("go", path="/behind")
        behind = entry.session.page
        popup = await _popup(do, entry, "/covered")
        click = asyncio.ensure_future(do("click", target="#x"))
        await asyncio.sleep(wait)
        await popup.close()
        out = await click
        assert out["ok"] is False and "/covered closed during 'click'" in out["error"], out
        assert await behind.evaluate("window.hit") is None
    _run(site, monkeypatch, steps)


@pytest.mark.parametrize("cmd, args", [("keys", {"keys": "Enter"}), ("press", {"target": "#i", "keys": "Enter"})])
def test_a_key_is_no_success_if_the_browser_was_gone_before(site, monkeypatch, cmd, args):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/form")
        real = entry.daemon._handlers[cmd]

        async def too_late(daemon, args):
            await entry.session.context.close()
            return await real(daemon, args)
        entry.daemon._handlers[cmd] = too_late
        out = await do(cmd, **args)
        assert out["ok"] is False and out.get("recovered") is True and "/form" in out["error"], out
    _run(site, monkeypatch, steps)


def test_a_click_that_had_not_begun_when_its_tab_closed_is_no_success(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/behind")
        await do("page_new")
        await do("go", path="/form")
        tab = entry.session.page
        click = asyncio.ensure_future(do("click", target="#never"))
        await asyncio.sleep(0.4)
        await tab.close()
        out = await click
        assert out["ok"] is False and "/form closed during 'click'" in out["error"], out
    _run(site, monkeypatch, steps)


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
        stopped, begun = [], asyncio.Event()

        async def never(daemon, args):
            begun.set()         # not before: some commands look for a captcha first
            try:
                await asyncio.sleep(3600)
            finally:
                stopped.append(cmd)
        entry.daemon._handlers[cmd] = never
        run = asyncio.ensure_future(do(cmd, **ARGS.get(cmd, {})))
        await asyncio.wait_for(begun.wait(), 20)
        await _crash(entry)
        assert _is_lost(await asyncio.wait_for(run, 5), f"/form crashed during '{cmd}'")
        assert stopped == [cmd] and not entry.lock.locked()
        assert (await do("go", path="/form"))["ok"] and (await do("title"))["ok"]
    _run(site, monkeypatch, steps)


def test_a_step_back_ends_when_its_tab_closes(monkeypatch):
    """While the server of the page before takes its time."""
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    slow = []

    def late(request):
        time.sleep(12 * len(slow))
        request.answer("<title>late</title>", Cache_Control="no-store")
    own = Site({"/late": late, "/form": PAGES["/form"]})

    async def steps(do, entry):
        await do("go", path="/form")
        await do("page_new")
        await do("go", path="/late")
        await do("go", path="/form")
        slow.append(1)
        back = asyncio.ensure_future(do("back"))
        assert await asyncio.to_thread(own.wait_for, "/late", 2)
        began = time.monotonic()
        await entry.session.page.close()
        out = await back
        assert out["ok"] is False and out.get("recovered") is True, out
        assert "/form closed during 'back'" in out["error"] and time.monotonic() - began < 6, out
        assert (await do("title"))["result"]["title"] == "form"         # the tab behind
    _in_a_daemon(own.url, steps)
    own.close()


def _quiet(task):
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


async def _with_ad(do, entry, site):  # noqa: F811
    """A page with an iframe of another site, which gets a process of its own; its frame, and a
    function that crashes it."""
    PAGES["/with-ad"] = f"""<title>with ad</title><h1>Shop</h1><input id=i><button id=b>b</button>
<iframe name=ad src={site.replace("127.0.0.1", "localhost")}/inner></iframe>"""
    await do("go", path="/with-ad")
    page = entry.session.page
    [ad] = [f for f in page.frames if f.name == "ad"]

    async def crash_it():
        heard = asyncio.Event()
        page.on("crash", lambda *_: heard.set())
        cdp = await entry.session.context.new_cdp_session(ad)
        _quiet(asyncio.ensure_future(cdp.send("Page.crash")))
        await asyncio.wait_for(heard.wait(), 10)        # the page's event, for its iframe
    return page, crash_it


def test_a_crashed_iframe_is_not_a_crashed_page(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        page, crash_it = await _with_ad(do, entry, site)
        assert (await do("fill", target="#i", text="half a form"))["ok"]
        wait = asyncio.ensure_future(do("wait_selector", selector="#later", timeout_ms=8000))
        await asyncio.sleep(0.2)
        await crash_it()
        out = await wait                                # Playwright ends what is under way
        assert not out["ok"] and "recovered" not in out and "a frame of the page" in out["error"], out
        for cmd in ("text", "title", "url", "map", "count", "expect", "screenshot"):
            out = await do(cmd, **{**ARGS.get(cmd, {}), **({"text_contains": "Shop"} if cmd == "expect" else {})})
            assert out["ok"], (cmd, out)
        assert (await do("value", target="#i"))["result"]["value"] == "half a form"
        assert (await do("click", target="#b"))["ok"]
        assert entry.session.page is page and entry.recovered == 0 and len(entry.session.context.pages) == 1
        # A limit of Playwright, which AGENTS.md and the error name: from now on this tab can't wait
        # for an element. `wait fn` still does, and the inputs that wait by asking.
        later = """setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<button id=later>x</button>'), 500)"""
        await do("eval", expr=later)
        for _ in range(2):
            out = await do("hover", target="#later", timeout_ms=8000)
            assert not out["ok"] and "recovered" not in out and "can't wait for an element" in out["error"], out
        assert (await do("expect", target="#later", timeout_ms=8000))["result"]["passed"] is False
        assert (await do("wait_fn", expr="document.querySelector('#later')", timeout_ms=8000))["ok"]
        assert (await do("hover", target="#later"))["ok"]
        await do("eval", expr="document.querySelector('#later').remove()")
        await do("eval", expr=later)
        assert (await do("click", target="#later", timeout_ms=8000))["ok"]
        # Playwright doesn't wait for a load any more. That is an error about the frame, and the
        # page stays; it still knows where the page is.
        out = await do("reload")
        assert not out["ok"] and "recovered" not in out and "a frame of the page" in out["error"], out
        assert "Shop" in str(await do("text")) and entry.session.page is page
        await do("eval", expr="location.href = '/other'")
        for _ in range(50):
            if "Other tab" in str(await do("text")):
                break
            await asyncio.sleep(0.1)
        assert (await do("url"))["result"]["url"] == f"{site}/other"
        await _crash(entry)                             # and now the page itself
        assert _is_lost(await do("text"), "/other crashed")
        assert (await do("go", path="/form"))["ok"]
        await do("eval", expr=later)
        assert (await do("click", target="#later", timeout_ms=8000))["ok"]      # a new tab waits
    _run(site, monkeypatch, steps)


def test_a_command_in_an_iframe_that_crashes_leaves_the_page_alone(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        page, crash_it = await _with_ad(do, entry, site)
        assert (await do("frame", name="ad"))["ok"] and "Inner" in str(await do("text"))
        await crash_it()
        out = await do("text")
        assert not out["ok"] and "recovered" not in out, out
        assert entry.session.page is page and entry.recovered == 0
        assert (await do("frame", clear=True))["ok"] and "Shop" in str(await do("text"))
        assert (await do("go", path="/form"))["ok"] and "Form" in str(await do("text"))
    _run(site, monkeypatch, steps)


def test_a_busy_page_whose_iframe_crashes_is_not_dead(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        page, crash_it = await _with_ad(do, entry, site)
        cdp = await entry.session.context.new_cdp_session(page)
        busy = "const end = Date.now() + 3500; while (Date.now() < end);"
        _quiet(asyncio.ensure_future(cdp.send("Runtime.evaluate", {"expression": busy})))
        await crash_it()
        assert "Shop" in str(await do("text")) and entry.session.page is page
    _run(site, monkeypatch, steps)


def test_a_busy_page_is_kept_if_its_iframe_ends_a_command(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        page, crash_it = await _with_ad(do, entry, site)
        await do("fill", target="#i", text="half a form")
        click = asyncio.ensure_future(do("click", target="#never"))
        await asyncio.sleep(0.3)
        cdp = await entry.session.context.new_cdp_session(page)
        busy = "const end = Date.now() + 6000; while (Date.now() < end);"
        _quiet(asyncio.ensure_future(cdp.send("Runtime.evaluate", {"expression": busy})))
        await crash_it()
        out = await click
        assert "recovered" not in out and "a frame of the page" in out["error"], out
        assert entry.session.page is page and entry.recovered == 0
        assert (await do("value", target="#i"))["result"]["value"] == "half a form"
    _run(site, monkeypatch, steps)


def test_go_in_a_popup_that_closes_itself_leaves_the_page_behind_alone(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/form")
        behind = entry.session.page
        await do("fill", target="#i", text="half a form")
        popup = await _popup(do, entry, "/closer")
        assert popup is not behind
        out = await do("go", path="/closes-itself")
        assert popup.is_closed()
        assert behind.url == f"{site}/form" and await behind.input_value("#i") == "half a form"
        if out["ok"]:               # repeated, then in a tab of its own
            assert entry.session.page not in (behind, popup) and "/closes-itself" in out["result"]["url"]
        else:
            assert "/closes-itself closed during 'go'" in out["error"], out
    _run(site, monkeypatch, steps)


def test_a_wait_whose_tab_closes_does_not_queue_behind_another_command(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/behind")
        await do("page_new")
        await do("go", path="/form")
        tab = entry.session.page
        wait = asyncio.ensure_future(do("wait_selector", selector="#never", timeout_ms=20_000))
        await asyncio.sleep(0.2)
        await do("page_switch", index=0)
        begun, go_on = asyncio.Event(), asyncio.Event()

        async def long_command(daemon, args):
            begun.set()
            await go_on.wait()
            return {}
        entry.daemon._handlers["cookies"] = long_command
        other = asyncio.ensure_future(do("cookies"))
        await begun.wait()
        await tab.close()
        out = await asyncio.wait_for(wait, 5)
        assert out.get("recovered") is True and "/form closed" in out["error"] and entry.lock.locked()
        go_on.set()
        assert (await other)["ok"]
    _run(site, monkeypatch, steps)


def test_a_session_closed_under_a_wait_is_not_started_again(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        registry = entry.daemon.registry

        async def relaunch(name):
            pytest.fail(f"relaunched {name}")
        monkeypatch.setattr(registry, "relaunch", relaunch)
        await do("go", path="/form")
        wait = asyncio.ensure_future(do("wait_selector", selector="#never", timeout_ms=20_000))
        await asyncio.sleep(0.2)
        await registry.close(entry.name)
        out = await asyncio.wait_for(wait, 10)
        assert out["ok"] is False and "recovered" not in out and "relaunch" not in out["error"], out
        assert registry.peek(entry.name) is None
    _run(site, monkeypatch, steps)


def test_a_closed_tab_is_not_followed_by_a_dead_one(site, monkeypatch):  # noqa: F811
    async def steps(do, entry):
        await do("go", path="/form")
        await _crash(entry)                             # tab 0 stays open, dead
        assert _is_lost(await do("text"))
        await do("go", path="/behind")                  # tab 1
        healthy = entry.session.page
        for close in ("command", "itself"):
            await do("page_new")
            if close == "command":
                assert (await do("page_close"))["ok"]
            else:
                await entry.session.page.close()
                await asyncio.sleep(0.1)
            assert entry.session.page is healthy, close
        assert "behind" in str(await do("title"))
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

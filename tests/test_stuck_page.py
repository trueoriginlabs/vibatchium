"""A page whose script never ends: `go` gets away from it, the other commands say so in time.
Real Chrome, a private daemon and a local site."""
from __future__ import annotations

import shutil
import asyncio
import time
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

from vibatchium.client import DaemonError

from .local_site import WORDS, Site, Vb, own_chrome

PARTS = f"<button id=b onclick=\"document.title = 'pressed'\">Press</button><input id=i>{WORDS}"
LOOP = "while (true);"


def _page(name, script):
    return f"""<title>{name}</title>{PARTS}<script>const seen = sessionStorage[location]; sessionStorage[location] = 1;
if (!seen || !location.search) {{{script}}}</script>"""


# How a page hangs, and whether it does so again when its script is ended.
ONCE = {
    "once": f"setTimeout(() => {{{LOOP}}}, 300)",
    "catches": f"setTimeout(() => {{for (;;) try {{{LOOP}}} catch {{}}}}, 300)",
    "promises": "const again = () => Promise.resolve().then(again); setTimeout(again, 300)",
}
AGAIN = {
    "timer": f"setTimeout(() => setInterval(() => {{{LOOP}}}, 10), 300)",
    "pauses": f"setTimeout(() => setInterval(() => {{{LOOP}}}, 200), 300)",
    "frames": f"const f = () => {{requestAnimationFrame(f); {LOOP}}}; setTimeout(f, 300)",
    "request": "setTimeout(() => {const x = new XMLHttpRequest(); x.open('GET', '/slow?ms=60000', false); x.send()}, 300)",
}
PAGES = {
    "/one": _page("one", ""),
    "/two": _page("two", ""),
    **{f"/{name}": _page(name, script) for name, script in {**ONCE, **AGAIN}.items()},
    "/inline": _page("inline", LOOP),
    # Like a site's own check: it takes long, and it ends.
    "/check": _page("check", "setTimeout(() => {const end = Date.now() + 7000; while (Date.now() < end); document.title = 'checked'}, 300)"),
    "/opens": f"<title>opens</title><a id=a href=/inline target=_blank>open</a>{WORDS}",
    "/link": f"<title>link</title><a id=a href='/doc?ms=9000'>slow</a>{WORDS}",
    "/order": lambda ask: ask.answer(f"<title>ordered</title>{PARTS}<script>setTimeout(() => {{{LOOP}}}, 300)</script>" if ask.command == "POST"
                                     else f"<title>shop</title><form method=post><button id=buy>Buy</button></form>{WORDS}"),
    "/nothing": lambda ask: (ask.send_response(204), ask.end_headers()),
    "/asks-first": _page("asks first", f"addEventListener('click', () => {{setTimeout(() => {{{LOOP}}})}})"),
}


@pytest.fixture(scope="module")
def vb():
    site = Site(PAGES)
    vb = Vb(site)
    yield vb
    vb.close()
    site.close()


@pytest.fixture(autouse=True)
def _new_tab(vb):
    vb("page_new")
    while len(vb("pages")["pages"]) > 1:
        vb("page_switch", index=0)
        vb("page_close")


def _timed(call, *args, **kw):
    began = time.monotonic()
    return call(*args, **kw), time.monotonic() - began


def _hangs(vb, path):
    vb("go", url=vb.site.url + "/one", wait_for_render=False)
    vb("go", url=vb.site.url + path, wait_for_render=False)
    time.sleep(0.8)


@pytest.mark.parametrize("name", ONCE)
def test_go_ends_the_script_and_the_tab_stays(vb, name):
    _hangs(vb, f"/{name}?once")
    out, took = _timed(vb, "go", url=vb.site.url + "/two")
    assert out["title"] == "two" and took < 9, (out, took)
    [event] = out["page_events"]
    assert "ended a script" in event["script_ended"]
    # Its pages are there, and so is its sessionStorage: this page hangs only at the first visit.
    out, took = _timed(vb, "back")
    assert out["title"] == name and took < 3 and vb("back")["title"] == "one", (out, took)


@pytest.mark.parametrize("name", AGAIN)
def test_go_takes_a_new_tab_if_the_page_hangs_again(vb, name):
    _hangs(vb, "/" + name)
    out, took = _timed(vb, "go", url=vb.site.url + "/two")
    assert out["title"] == "two" and took < 13, (out, took)
    # Nothing is left of the old one, and the answer says that its history is gone.
    assert len(vb("pages")["pages"]) == 1
    assert "never ended" in out["page_events"][0]["tab_replaced"]
    assert vb("click", target="#b")["clicked"] and vb("title")["title"] == "pressed"


def test_go_gets_away_from_a_page_that_hangs_while_it_loads(vb):
    vb.error("go", url=vb.site.url + "/inline", timeout_ms=1500)
    out, took = _timed(vb, "go", url=vb.site.url + "/two")
    assert out["title"] == "two" and took < 9, (out, took)


def test_go_to_the_same_page(vb):
    """It hangs again, but only after it is there."""
    _hangs(vb, "/once")
    out, took = _timed(vb, "go", url=vb.site.url + "/once", wait_for_render=False)
    assert out["title"] == "once" and took < 9, (out, took)


def test_go_gets_away_from_a_tab_that_a_click_has_opened(vb):
    vb.go("/opens")
    vb("click", target="#a")
    out, took = _timed(vb, "go", url=vb.site.url + "/two")
    assert out["title"] == "two" and took < 13, (out, took)


def test_a_tab_that_waits_for_a_server_is_not_replaced(vb):
    """It doesn't answer either, but no script hangs."""
    vb.go("/one")
    vb.go("/link")
    assert vb("click", target="#a", timeout_ms=1500)["still_loading"]
    out, took = _timed(vb, "go", url=vb.site.url + "/two")
    assert out["title"] == "two" and took < 9, (out, took)
    [event] = out["page_events"]
    assert "stopped" in event["load_stopped"]
    assert vb("back")["title"] == "link" and vb("back")["title"] == "one"


def test_a_refused_address_ends_nothing(vb):
    vb.go("/check")
    time.sleep(0.8)
    assert "refused" in vb.error("go", url="chrome://version")
    assert vb("wait_fn", expr="document.title === 'checked'", timeout_ms=12000)


def _still_at_work(vb):
    """The page's own script: nobody ended it."""
    return vb("wait_fn", expr="document.title === 'checked'", timeout_ms=12000)


@pytest.mark.parametrize("address", ["/check#part", "/check#", "javascript:void 0"])
def test_go_within_a_page_that_is_silent_ends_nothing(vb, address):
    vb.go("/check")
    time.sleep(0.8)
    url = vb.site.url + address if address[0] == "/" else address
    error, took = _timed(vb.error, "go", url=url)
    assert "ended nothing" in error and "another address" in error and took < 5, (error, took)
    assert _still_at_work(vb)
    assert "error" not in vb("go", url=url if address[0] == "/" else vb.site.url + "/check#x")


@pytest.mark.parametrize("way", ["back", "forward"])
def test_a_step_that_cannot_be_ends_nothing(vb, way):
    vb.go("/check")
    time.sleep(0.8)
    error, took = _timed(vb.error, way)
    assert f"no page to go {way} to" in error and "script" not in error and took < 1, (error, took)
    assert _still_at_work(vb)


@pytest.mark.parametrize("path", ["/file.txt", "/nothing"])
def test_the_tab_stays_and_the_script_is_gone(vb, path):
    """Nobody can know that before. So it is said, in the error and in the next answer."""
    _hangs(vb, "/once")
    assert "ended a script of the page" in vb.error("go", url=vb.site.url + path)
    out = vb("title")
    assert out["title"] == "once" and "ended a script" in str(out["page_events"]), out
    assert "page_events" not in vb("title")


def test_reload_of_the_answer_to_a_form_says_what_it_did(vb):
    vb.go("/order")
    vb("click", target="#buy")
    time.sleep(0.8)
    posts = vb.site.posts
    error = vb.error("reload")
    assert "the answer to a form" in error and "ended a script of the page" in error and "as it was" not in error, error
    assert vb.site.posts == posts and vb("title")["title"] == "ordered"


def test_the_command_line_says_it_too(monkeypatch):
    from click.testing import CliRunner

    from vibatchium import cli
    monkeypatch.setattr(cli, "call", lambda *a, **k: {"url": "u", "page_events": [{"script_ended": "vb ended it"},
                                                                                 {"load_stopped": "vb stopped it"}]})
    assert CliRunner().invoke(cli.cli, ["go", "https://a.test/"]).stderr == "vb: vb ended it\nvb: vb stopped it\n"


@pytest.mark.parametrize("name", ONCE)
def test_back_and_reload_end_the_script_too(vb, name):
    _hangs(vb, f"/{name}?once")
    out, took = _timed(vb, "reload")
    assert out["url"].endswith(f"/{name}?once") and took < 9 and "still_rendering" not in out, (out, took)
    assert "ended a script" in str(out["page_events"])
    _hangs(vb, "/" + name)
    out, took = _timed(vb, "back")
    assert out["title"] == "one" and took < 9, (out, took)


@pytest.mark.parametrize("way", ["back", "reload"])
def test_back_and_reload_stay_if_the_page_hangs_again(vb, way):
    """A new tab doesn't have the pages of this one."""
    _hangs(vb, "/timer")
    error, took = _timed(vb.error, way)
    assert "never ends" in error and "`go`" in error and took < 9, (error, took)
    assert vb("url")["url"].endswith("/timer") and len(vb("pages")["pages"]) == 1
    assert vb("go", url=vb.site.url + "/two")["title"] == "two"


@pytest.mark.parametrize("args, what", [
    ({"cmd": "html"}, "the page's HTML"), ({}, "the page's HTML"), ({"mode": "links"}, "the links of the page"),
    ({"mode": "main"}, "the main part of the page"), ({"mode": "assets", "target": "#b"}, "the assets of the target")])
def test_html_and_extract_say_what_took_too_long(vb, args, what):
    _hangs(vb, "/once")
    error, took = _timed(vb.error, **{"cmd": "extract", "timeout_ms": 1500, **args})
    assert what in error and "in 1.5s" in error and took < 6, (error, took)


LIMIT = {"timeout_ms": 3000}
COMMANDS = [("click", {"target": "#b"}), ("dblclick", {"target": "#b"}), ("fill", {"target": "#i", "text": "x"}),
            ("type", {"target": "#i", "text": "x"}), ("press", {"target": "#i", "keys": "a"}), ("check", {"target": "#b"}),
            ("hover", {"target": "#b"}), ("focus", {"target": "#b"}), ("wait_selector", {"selector": "#zz"}),
            ("wait_fn", {"expr": "false"}), ("html", {}), ("extract", {}), ("wait_url", {"pattern": "**/once"})]
# Their limit is always 30 s.
SLOW = [("text", {}), ("map", {}), ("title", {}), ("candidates", {"target": "#b"}), ("eval", {"expr": "1"}),
        ("scroll", {"dy": 9}), ("keys", {"keys": "a"}), ("mouse", {"action": "click", "x": 5, "y": 5}), ("screenshot", {})]


def _says_so(error, took, limit):
    assert "a script keeps it busy" in error and "`go`" in error and took < limit + 2.4, (error, took)
    assert "matched" not in error


@pytest.mark.parametrize("cmd, args", COMMANDS, ids=[c[0] for c in COMMANDS])
def test_the_others_say_so_within_their_limit(vb, cmd, args):
    _hangs(vb, "/once")
    _says_so(*_timed(vb.error, cmd, **args, **LIMIT), 3)


@pytest.mark.timeout(240)        # several of about 30 s, four at a time
def test_those_without_a_limit_of_their_own_too(vb):
    def one(n):
        def at(cmd, **args):
            return vb.daemon.call(cmd, args, session=f"slow-{n}")
        cmd, args = SLOW[n]
        at("start", headless=True)
        at("go", url=vb.site.url + "/once", wait_for_render=False)
        time.sleep(0.8)
        began = time.monotonic()
        with pytest.raises(DaemonError) as error:
            at(cmd, **args)
        took = time.monotonic() - began
        at("session_close", name=f"slow-{n}")
        return str(error.value), took
    # Four at once, beside the session of the other tests: the daemon has room for eight.
    with ThreadPoolExecutor(4) as pool:
        for (cmd, _), (error, took) in zip(SLOW, pool.map(one, range(len(SLOW))), strict=True):
            _says_so(error, took, 30)
            if cmd in ("eval", "scroll", "keys", "mouse"):
                assert "may" in error           # it is still on its way


def test_without_self_heal_it_is_the_same():
    site = Site(PAGES)
    vb = Vb(site, VIBATCHIUM_SELF_HEAL="0")
    try:
        _hangs(vb, "/once?once")
        _says_so(*_timed(vb.error, "click", target="#b", **LIMIT), 3)
        _says_so(*_timed(vb.error, "wait_selector", selector="#zz", **LIMIT), 3)
        assert vb("go", url=site.url + "/two")["title"] == "two" and vb("back")["title"] == "once"
        _hangs(vb, "/timer")
        assert "tab_replaced" in vb("go", url=site.url + "/two")["page_events"][0]
        assert vb("title")["title"] == "two"
    finally:
        vb.close()
        site.close()


def test_a_caller_does_not_say_what_was_spent(vb):
    """The number is vb's own."""
    vb.go("/one")
    for sent in ("a text", 10 ** 9, -10 ** 9):
        assert vb("click", target="#b", _spent_ms=sent)["clicked"]
        error, took = _timed(vb.error, "click", target="#zz", _spent_ms=sent, timeout_ms=2000)
        assert "nothing on the page matched" in error and 1 < took < 4, (error, took)


def test_expect_says_so_too(vb):
    _hangs(vb, "/once")
    for asked in ({"target": "#zz"}, {"text_contains": "zz"}):
        out, took = _timed(vb, "expect", **asked, **LIMIT)
        assert not out["passed"] and "keeps it busy" in out["failures"][-1]["actual"] and took < 5.3, (out, took)


def test_the_others_end_no_script(vb):
    """It may be the site's own check."""
    vb.go("/check")
    time.sleep(0.8)
    assert "keeps it busy" in vb.error("click", target="#b", timeout_ms=2000)
    assert "keeps it busy" in vb.error("html", timeout_ms=1000)
    assert vb("wait_fn", expr="document.title === 'checked'", timeout_ms=12000)


def test_a_page_that_answers_again_gets_the_ordinary_error(vb):
    vb.go("/one")
    assert "nothing on the page matched" in vb.error("click", target="#zz", timeout_ms=1500)


def test_a_click_that_makes_the_page_hang(vb):
    vb.go("/asks-first")
    try:
        vb("click", target="#b", timeout_ms=3000)
    except DaemonError as exc:      # it is a race: the page can hang before it has confirmed the click
        assert "may have gone out" in str(exc) and "a script keeps it busy" in str(exc)
    time.sleep(0.3)
    assert vb("go", url=vb.site.url + "/two")["title"] == "two"


def test_a_pinned_explore_gets_away_too(vb):
    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="pinned", timeout=200)
    at("start", headless=True)
    for name, limit in (("once", 12), ("timer", 16)):
        at("go", url=f"{vb.site.url}/{name}", wait_for_render=False)
        time.sleep(0.8)
        out, took = _timed(at, "explore", url=vb.site.url + "/two", keep_open=True)
        assert out["title"] == "two" and "Enough words" in out["text"] and took < limit, (out, took)
        assert next(iter(out)) == "page_events" and [k for e in out["page_events"] for k in e] == [
            "script_ended" if name == "once" else "tab_replaced"], out
        assert "page_events" not in at("title")
    at("session_close", name="pinned")


@pytest.mark.skipif(not shutil.which("google-chrome"), reason="starts Chrome by its Linux name")
def test_in_an_attached_chrome(vb):
    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="mine")
    with own_chrome("about:blank") as (chrome, address):
        at("attach", cdp_url=address)
        for name in ("once", "timer"):
            at("go", url=f"{vb.site.url}/{name}", wait_for_render=False)
            time.sleep(0.8)
            out, took = _timed(at, "go", url=vb.site.url + "/two")
            assert out["title"] == "two" and took < 13, (out, took)
        at("session_close", name="mine")
        assert chrome.poll() is None


@pytest.mark.parametrize("needs, works", [(1, True), (2, True), (3, False)])
async def test_a_script_that_the_first_stop_does_not_end_gets_a_second_one(monkeypatch, needs, works):
    """Seen once with a real Chrome, and never again: so here with a made-up one."""
    from vibatchium.daemon import stuck
    monkeypatch.setattr(stuck, "AGAIN_S", 0.05)
    monkeypatch.setattr(stuck, "BUSY_S", 0.05)
    stops = []

    class Line:
        async def send(self, method, _args=None):
            if method == "Runtime.terminateExecution":
                stops.append(method)
            elif method == "Runtime.evaluate" and len(stops) < needs:
                await asyncio.Event().wait()
    class Page:
        is_closed = staticmethod(lambda: False)
    page = Page()
    pulse = stuck.Pulse(types.SimpleNamespace(crashed=()))
    pulse._lines[page] = line = asyncio.get_running_loop().create_future()
    line.set_result(Line())
    assert await pulse.wake(page) is works and len(stops) == min(needs, 2)
    if not works:
        assert "couldn't be stopped" in pulse.why_stays and "anew" not in pulse.why_replaced

"""0.25.0: a read after an input sees its result, or says that it isn't finished."""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from vibatchium.daemon import settle

from .local_site import LONG, WORDS, Site, Vb

SHOW = ".then(r=>r.text()).then(t=>{%s})"


def _loads(ms, then="o.textContent=t", more="", url="/slow"):
    return (f"<title>loads</title>{more}<button id=b onclick=\"fetch('{url}?ms={ms}'){SHOW % then}\">Load</button>"
            f"<input id=i><p id=o>OLD</p>{WORDS}")


PAGES = {
    **{f"/short-{ms}": _loads(ms) for ms in (0, 1000, 2000, 3000, 7000)},
    **{f"/long-{ms}": _loads(ms, more=LONG) for ms in (1000, 2000, 3000, 7000)},
    # Big, small and no change; a second question after the first; an answer that is drawn late.
    "/big": _loads(2000, "o.textContent=t+' and more words'.repeat(40)"),
    "/quiet": _loads(1000, "0"),
    "/chain": _loads(1000, "fetch('/slow?ms=1200&body=SECOND').then(r=>r.text()).then(t=>o.textContent=t)"),
    "/drawn-late": _loads(1500, "setTimeout(()=>o.textContent=t,600)", more=LONG),
    "/busy-draw": _loads(1000, "setTimeout(()=>{const e=Date.now()+1300;while(Date.now()<e);o.textContent=t},30)", more=LONG),
    "/clock": _loads(2000, more="<p id=c>0</p><script>setInterval(()=>c.textContent=Date.now()%1000,50)</script>" + LONG),
    # An answer that takes long, and then a way to another page.
    "/then-on": f"""<title>then on</title><button id=b onclick="fetch('/slow?ms=6000')">b</button>
<button id=c onclick="fetch('/slow?ms=2500').then(r=>r.text()).then(t=>document.title=t)">c</button><a id=same href=/plain>s</a><a id=site>o</a>
<a id=ads href=/ads>a</a><a id=file href=/file.txt>f</a><a id=no href='/none?status=204'>n</a><a id=broken href=/broken>b</a>
<form action=/plain><input id=i name=q></form>{WORDS}<script>site.href = location.origin.replace('127.0.0.1', 'localhost') + '/ads'</script>""",
    "/plain": f"<title>plain</title><h1>The other page</h1>{WORDS}",
    # Statistics and an ad that stay open for long.
    "/ads": f"""<title>ads</title><h1>The other page</h1>{LONG}<script>fetch('/slow?ms=9000');const i=document.createElement('iframe');
i.src='/doc?ms=8000';setTimeout(()=>document.body.append(i),50)</script>""",
    "/none": "",
    "/late-text": "<title>lt</title><p id=o>shell</p><script>fetch('/slow?ms=1200&body=ARRIVED').then(r=>r.text()).then(t=>o.textContent=t+' word'.repeat(50))</script>",
    "/poll": "<title>poll</title><script>fetch('/slow?ms=30000')</script><button id=b>b</button><p id=o>x</p>" + WORDS,
    "/away": f"<title>away</title><a id=b href='/doc?ms=1500'>go</a>{WORDS}",
    "/form": "<title>f</title><form action=/later-page><input id=i name=q></form>" + WORDS,
    "/later-page": "<title>later</title><p id=o>shell</p><script>fetch('/slow?ms=1200&body=" + "word " * 30
                   + "').then(r=>r.text()).then(t=>o.textContent=t)</script>",
    "/heavy": "<title>h</title><script>for(let i=0;i<400;i++)fetch('/x?'+i).catch(()=>0)</script>" + WORDS,
    "/text-later": f"<title>tl</title><button id=b onclick=\"setTimeout(()=>o.textContent='ARRIVED',1500)\">b</button><p id=o>-</p>{WORDS}",
    "/url-later": f"<title>ul</title><button id=b onclick=\"setTimeout(()=>history.pushState(0,'','/arrived'),1200)\">b</button>{WORDS}",
    "/two": f"<title>two</title><p class=x>one</p><p class=x>two</p>{WORDS}",
    # An iframe of another site, which gets a process of its own.
    "/iframe": f"""<title>if</title><button id=b onclick="const i=document.createElement('iframe');
i.src=location.origin.replace('127.0.0.1','localhost')+'/doc?ms=700';document.body.append(i)">b</button>{WORDS}""",
    # Pages with little text.
    "/tiny": "<title>404</title><h1>Not found</h1>",
    "/tiny-form": "<title>in</title><h1>Sign in</h1><input name=u><script>1</script>",
    "/tiny-hidden-form": "<title>in</title><h1>Sign in</h1><input name=u style='display:none'><input type=hidden><script>1</script>",
    "/tiny-shell": "<title>s</title><h1>Shop</h1><script>1</script>",
    "/tiny-loads": "<title>s</title><h1>Shop</h1><input><script>fetch('/slow?ms=2500&body=Results').then(r=>r.text()).then(t=>document.querySelector('h1').textContent=t)</script>",
    "/empty": "<title>e</title>",
    # Works for 900 ms, breathes for 5, nine times, and only then shows its text.
    "/starved": "<title>s</title>" + LONG + """<p id=o>OLD</p><script>let n=0;const w=()=>{const e=Date.now()+900;while(Date.now()<e);
++n<9?setTimeout(w,5):o.textContent='NEW '.repeat(400)};setTimeout(w,20)</script>""",
}


@pytest.fixture(scope="module")
def vb():
    site = Site(PAGES)
    vb = Vb(site)
    yield vb
    vb.close()
    site.close()


def test_without_self_healing_it_is_the_same():
    site = Site(PAGES)
    vb = Vb(site, VIBATCHIUM_SELF_HEAL="0")
    try:
        vb.go("/short-2000")
        vb("click", target="#b")
        assert vb("text")["still_rendering"] is True
        text, flag, _ = _settle(vb)
        assert "NEW RESULT" in text and flag is None
        vb("click", target="#b")
        vb("go", url=site.url + "/tiny")
        assert "still_rendering" not in vb("text")
    finally:
        vb.close()
        site.close()


def _settle(vb):
    t0 = time.monotonic()
    out = vb("text", settle=True)
    return out["text"], out.get("still_rendering"), time.monotonic() - t0


@pytest.mark.parametrize("length", ["short", "long"])
@pytest.mark.parametrize("ms", [1000, 2000, 3000])
def test_an_answer_within_the_time_is_read(vb, length, ms):
    vb.go(f"/{length}-{ms}")
    vb("click", target="#b")
    text, flag, took = _settle(vb)
    assert "NEW RESULT" in text and flag is None
    assert took < ms / 1000 + 2


@pytest.mark.parametrize("length", ["short", "long"])
def test_an_answer_that_takes_too_long_is_said(vb, length):
    vb.go(f"/{length}-7000")
    vb("click", target="#b")
    text, flag, took = _settle(vb)
    assert "OLD" in text and flag is True and 4.5 < took < 6


@pytest.mark.parametrize("page, shows, limit", [
    ("/big", "and more words", 4.6), ("/chain", "SECOND", 4.4), ("/drawn-late", "NEW RESULT", 4), ("/busy-draw", "NEW RESULT", 5),
    ("/clock", "NEW RESULT", 4), ("/quiet", "OLD", 3.2), ("/away", "The new page", 4.6)])
def test_the_page_gets_a_moment_to_show_the_answer(vb, page, shows, limit):
    vb.go(page)
    vb("click", target="#b")
    text, flag, took = _settle(vb)
    assert shows in text and flag is None and took < limit


@pytest.mark.parametrize("cmd, args", [
    ("click", {"target": "#same"}), ("click", {"target": "#site"}), ("click", {"target": "#ads"}), ("press", {"target": "#i", "keys": "Enter"})])
def test_after_a_move_to_another_page_it_reads_as_go_does(vb, cmd, args):
    """What the old page has asked for doesn't count any more, nor do ads and statistics of the new one."""
    vb.go("/then-on")
    vb("click", target="#b")
    vb(cmd, **args)
    text, flag, took = _settle(vb)
    assert "The other page" in text and flag is None and took < 3.6
    assert "still_rendering" not in vb("text")


def test_the_other_page_gets_the_time_that_go_gives_it(vb):
    vb.go("/then-on")
    vb.js("document.querySelector('#same').href='/late-text'")
    vb("click", target="#same")
    assert vb("text")["still_rendering"] is True
    text, flag, _ = _settle(vb)
    assert "ARRIVED" in text and flag is None


@pytest.mark.parametrize("target", ["#file", "#no"])
def test_a_download_or_an_empty_answer_leaves_the_page_and_what_it_asked_for(vb, target):
    vb.go("/then-on")
    vb("click", target="#c")
    vb("click", target=target)
    time.sleep(0.3)
    assert vb("text")["still_rendering"] is True
    _, flag, took = _settle(vb)
    assert flag is None and took > 1.2 and vb("title")["title"] == "NEW RESULT"


def test_an_input_on_the_new_page_is_waited_for_again(vb):
    vb.go("/then-on")
    vb.js("document.querySelector('#same').href='/short-2000'")
    vb("click", target="#same")
    _settle(vb)
    vb("click", target="#b")
    text, flag, _ = _settle(vb)
    assert "NEW RESULT" in text and flag is None


def test_what_a_page_asked_for_by_itself_is_no_answer_to_the_next_input(vb):
    vb.go("/then-on")
    vb("click", target="#ads")
    time.sleep(2)
    vb("hover", target="h1")
    _, flag, took = _settle(vb)
    assert flag is None and took < 3


def test_only_a_document_of_the_main_frame_is_another_page():
    def event(n, kind, frame):
        return {"requestId": n, "type": kind, "frameId": frame}
    watch = settle.RequestWatch(None, for_action=True)
    watch._main_frame = "main"
    watch.begin()
    watch._started(event("1", "Fetch", "main"))
    watch._started(event("2", "Document", "ad"))
    watch._answered(event("2", "Document", "ad"))
    watch._finished(event("2", None, None))
    assert watch.busy() and not watch.pages
    watch._started(event("3", "Document", "main"))
    watch._answered(event("3", "Document", "main"))
    assert watch.busy() and not watch.pages             # it counts until it is there completely
    watch._finished(event("3", None, None))
    assert not watch.busy() and watch.pages == 1


def test_an_iframe_of_another_site_is_not_waited_for_forever(vb):
    vb.go("/iframe")
    vb("click", target="#b")
    assert "still_rendering" in vb("text")
    text, flag, took = _settle(vb)
    assert flag is None and 0.7 < took < 3 and "still_rendering" not in vb("text")


def test_the_page_after_a_form_is_waited_for(vb):
    vb.go("/form")
    vb("press", target="#i", keys="Enter")
    text, flag, _ = _settle(vb)
    assert "word word" in text and flag is None


def test_without_a_request_the_wait_is_as_before(vb):
    vb.go("/short-0")
    vb("hover", target="#b")
    assert _settle(vb)[2] < 2.4
    vb.go("/poll")                      # an open request from before the input is not its answer
    vb("click", target="#b")
    text, flag, took = _settle(vb)
    assert flag is None and took < 2.4


def test_a_plain_read_says_that_an_answer_is_open_and_does_not_wait(vb):
    vb.go("/short-2000")
    vb("click", target="#b")
    t0 = time.monotonic()
    for cmd, args in (("text", {}), ("extract", {}), ("map", {}), ("count", {"target": "p"}), ("title", {}), ("url", {})):
        assert vb(cmd, **args).get("still_rendering") is True, cmd
    assert time.monotonic() - t0 < 1.5
    time.sleep(2.3)
    for cmd, args in (("text", {}), ("count", {"target": "p"})):
        assert "still_rendering" not in vb(cmd, **args)
    vb.go("/short-2000")
    assert "still_rendering" not in vb("text")          # `go` ends it


async def test_a_plain_read_ignores_a_request_that_is_open_for_long(monkeypatch):
    watch = settle.RequestWatch(None, for_action=True)
    watch.begin()
    watch._started({"requestId": "1", "type": "Fetch"})
    assert watch.open_for(10)
    now = time.monotonic()
    monkeypatch.setattr(settle.time, "monotonic", lambda: now + 11)
    assert not watch.open_for(10) and watch.busy()      # `--settle` still waits for it
    watch.begin()                                       # but not the one after the next input
    assert not watch.busy()


def test_each_tab_has_its_own_watch(vb):
    vb.go("/short-3000")
    vb("click", target="#b")
    vb("page_new")
    vb("go", url=vb.site.url + "/short-0", wait_for_render=False)
    vb("click", target="#b")
    vb("page_switch", index=0)
    text, flag, _ = _settle(vb)
    assert "NEW RESULT" in text and flag is None


async def test_the_watch_ends_by_itself(monkeypatch):
    """60 s after the last input, with `go` and with the session: nothing goes on listening."""
    from vibatchium.daemon import browser

    class Cdp:
        gone = False

        def on(self, *_):
            pass

        async def send(self, *_):
            pass

        async def detach(self):
            self.gone = True

    class Page:
        def __init__(self):
            self.cdp = Cdp()
            self.context = self

        async def new_cdp_session(self, _page):
            return self.cdp
    monkeypatch.setattr(browser, "WATCH_FOR_S", 0.3)
    a, b = Page(), Page()
    s = browser.BrowserSession(pw=None, context=None, page=a, mode="launch")
    await s.input_begins(a)
    await asyncio.sleep(0.2)
    await s.input_begins(a)
    await asyncio.sleep(0.2)
    assert not a.cdp.gone and s.input_watch(a)
    await asyncio.sleep(0.3)
    assert a.cdp.gone and s.input_watch(a) is None
    await s.input_begins(b)
    await s.forget_input(b)
    assert b.cdp.gone and s.input_watch(b) is None


def test_requests_leave_nothing_in_the_daemon(vb):
    def mb():
        with open(f"/proc/{vb.daemon._proc.pid}/status") as f:
            return int(re.search(r"VmRSS:\s+(\d+)", f.read())[1]) / 1024
    for _ in range(3):
        vb("go", url=vb.site.url + "/heavy")
    before = mb()
    for _ in range(8):
        vb("go", url=vb.site.url + "/heavy")
    assert mb() - before < 15           # 3,200 requests; Playwright's events kept about 45 MB


# ─── expect ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("page, want", [("/text-later", {"text_contains": "ARRIVED"}), ("/url-later", {"url_contains": "/arrived"})])
def test_expect_waits_for_text_and_address(vb, page, want):
    vb.go(page)
    vb("click", target="#b")
    t0 = time.monotonic()
    out = vb("expect", screenshot="never", timeout_ms=6000, **want)
    assert out["passed"] is True, out
    assert time.monotonic() - t0 < 3
    t0 = time.monotonic()
    out = vb("expect", screenshot="never", timeout_ms=1200, text_contains="NEVER", url_contains="nowhere")
    assert [f["check"] for f in out["failures"]] == ["url_contains", "text_contains"]
    assert 1 < time.monotonic() - t0 < 2.6


def test_expect_takes_the_first_match(vb):
    vb.go("/two")
    out = vb("expect", target="p.x", timeout_ms=2000, screenshot="never")
    assert out["passed"] is True, out


def test_expect_does_not_pass_a_page_that_gives_no_title(vb):
    vb.go("/two")
    vb.js("void setTimeout(()=>{const e=Date.now()+7500;while(Date.now()<e);},50)")
    time.sleep(0.2)
    out = vb("expect", timeout_ms=1000, screenshot="never")
    assert out["passed"] is False
    assert out["failures"][0]["check"] == "not_walled" and "didn't answer" in out["failures"][0]["actual"]
    assert vb("expect", allow_walled=True, screenshot="never")["passed"] is True


# ─── short pages, busy pages ────────────────────────────────────────────


@pytest.mark.parametrize("page, done", [
    ("/tiny", True), ("/tiny-form", True), ("/tiny-hidden-form", False), ("/tiny-shell", False), ("/empty", False)])
def test_a_short_page_can_be_finished(vb, page, done):
    t0 = time.monotonic()
    out = vb("go", url=vb.site.url + page)
    assert out.get("still_rendering") is (None if done else True)
    assert (time.monotonic() - t0 < 3) is done
    if page == "/tiny":
        t0 = time.monotonic()
        assert "still_rendering" not in vb("reload")
        assert time.monotonic() - t0 < 3


def test_a_short_page_waits_for_an_open_request_however_old(vb):
    out = vb("go", url=vb.site.url + "/tiny-loads")
    assert "still_rendering" not in out and "Results" in vb("text")["text"]


def test_time_in_which_the_page_was_stuck_is_no_quiet_time(vb):
    out = vb("go", url=vb.site.url + "/starved")
    assert out.get("still_rendering") is True or "NEW" in vb("text")["text"]

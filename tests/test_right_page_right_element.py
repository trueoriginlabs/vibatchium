"""The verbs act on what the caller meant, or say that they couldn't: options, banners,
tabs, frames, a page lost to a crash, downloads."""
from __future__ import annotations

import asyncio
import html
import http.server
import os
import re
import threading
import time
import types

import pytest

from vibatchium.daemon.browser import CrashedTabs
from tests.local_site import NO_INPUTS
from vibatchium.client import DaemonError, call

DROPDOWN = """<button id=b onclick="l.hidden=false">Pick</button><span id=got></span>
<div id=l role=listbox hidden>%s</div>
<script>for (const o of document.querySelectorAll('[role=option]'))
o.onclick=()=>{got.textContent=o.textContent;l.hidden=true}</script>"""


def _options(*names):
    return DROPDOWN % "".join(f"<div role=option>{html.escape(n)}</div>" for n in names)


def _app(inside, attrs=""):
    return f"""<div id=app {attrs}>{inside}<button onclick="n.textContent='pressed'">Continue</button></div>
<p id=n>untouched</p>"""


# Pages whose own button stands near words, or in a box, that a banner has too.
NO_BANNER = {
    "/terms": _app("<h1>Sign in</h1><input name=e><p>By continuing you agree to our <a href=/t>Terms</a> "
                   "and <a href=/p>Privacy Policy</a>.</p>"),
    "/footer": _app("<h1>Sign in</h1><input name=e><footer><a href=/c>Cookie policy</a></footer>"),
    "/foot": _app("<h1>Sign in</h1><input name=e><div class=foot><a href=/c>Cookies</a></div>"),
    "/foot-link-only": _app("<h2>Sign in</h2><div class=foot><a href=/c>Cookies</a></div>"),
    "/plan": _app("<h1>Choose a plan</h1><p>Subscribe monthly</p>"),
    "/checkout": _app("<h1>Checkout</h1><label><input type=checkbox>Send me the newsletter</label>"),
    "/shell-cookie": _app("<main><h1>Inbox</h1></main>We use cookies.",
                          'class="app cookie-banner-open" style="position:fixed;inset:0 0 50% 0"'),
    "/shell": _app("<main><h1>Inbox</h1></main>", 'style="position:fixed;inset:0 0 50% 0"'),
}

HITS = []           # what the site was asked for
SIGNS = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"

_BUTTON = """<button onclick="n.textContent='gone'">OK</button>"""
# Real banners with something in them that also marks a page.
BANNERS = {
    "/b-footer": f"<h1>News</h1><div id=cookie-banner><p>Choose</p><footer>{_BUTTON}</footer></div><p id=n></p>",
    "/b-title": f"<h1>News</h1><div class='x cookieConsent-modal'><h1>Hi</h1><input name=q>{_BUTTON}</div><p id=n></p>",
    "/b-nav": f"""<h1>News</h1><div style="position:fixed;bottom:0">We use cookies.<nav><a href=/p>Policy</a></nav>
{_BUTTON}</div><p id=n></p>""",
    "/b-frame": "<h1>News</h1><iframe name=c src=/b-inner></iframe>",
}

PAGES = {
    **NO_BANNER, **BANNERS,
    "/b-inner": f"<h1>Before you go on</h1><p>We and our partners store cookies.</p>{_BUTTON}<p id=n></p>",
    "/part": _options("Arkansas", "Female", "Томск", "Région Sud"),
    "/toggle": """<button id=b onclick="l.hidden=!l.hidden">Pick</button><span id=got></span>
<div id=l role=listbox hidden><div role=option>Port North</div><div role=option>Port South</div></div>
<script>addEventListener('keydown',e=>{if(e.key=='Escape')l.hidden=true})
for (const o of document.querySelectorAll('[role=option]'))
o.onclick=()=>{got.textContent=o.textContent;l.hidden=true}</script>""",
    "/signs": _options("N/A", "Male/Female", "America/New_York", "10/2026", *[f"a{c}z" for c in SIGNS],
                       *[f"{c}start" for c in SIGNS]),
    "/late": _options("Arkansas") + """<script>b.addEventListener('click',()=>setTimeout(()=>{
const o=document.createElement('div');o.role='option';o.textContent='Kansas';l.append(o);
o.onclick=()=>{got.textContent='Kansas'}},400))</script>""",
    "/framed-select": "<h1>Top</h1><iframe name=inner src=/states></iframe><iframe name=two src=/inner></iframe>",
    "/banner-bar": """<h1>News</h1><button>OK</button><div class=bar id=w><p>We use cookies to count
visits. <a href=/c>Cookies</a></p><button onclick="w.remove()">OK</button></div>""",
    "/banner-privacy": """<h1>News</h1><div id=w><p>We value your privacy. We and our partners store
cookies.</p><button onclick="w.remove()">Accept</button></div>""",
    "/states": _options("West Virginia", "Virginia", "Arkansas", "Kansas", "New York City"),
    "/two": _options("Port Lincoln North", "Port Lincoln South"),
    "/shop": """<h1>Checkout</h1><p>Your order</p>
<button onclick="n.textContent='continued'">Continue</button>
<button onclick="n.textContent='accepted'">Accept offer</button><button>OK</button><p id=n>untouched</p>""",
    "/banner-words": """<h1>News</h1><button>Continue reading</button>
<div><p>This site uses cookies.</p><div><button onclick="this.parentNode.parentNode.remove()">Got it</button>
</div></div>""",
    "/banner-fixed": """<h1>News</h1><button>OK</button>
<div id=w style="position:fixed;bottom:0">Before you go in<button onclick="w.remove()">Continue</button></div>""",
    "/banner-dialog": """<h1>News</h1><button>OK</button>
<div role=dialog id=w>Hello<button onclick="w.remove()">Close</button></div>""",
    "/opener": """<button onclick="window.open('/popup')">Open</button><button id=pay
onclick="document.title='PAID'">Pay</button>""",
    "/popup": "<title>popup</title><button>First</button><button>Second</button>",
    "/framed-opener": "<h1>Top</h1><iframe name=inner src=/inner-opener></iframe>",
    "/inner-opener": """<h1>Inner</h1><button onclick="window.open('/other')">Open</button>""",
    "/framed": "<h1>Top</h1><button class=x>Top one</button><iframe name=inner src=/inner></iframe>",
    "/inner": "<h1>Inner</h1><button class=x>In one</button><button class=x>In two</button>",
    "/other": "<h1>Other tab</h1>",
    "/dl": "<a id=d href=/file.bin download>get</a>",
    "/slow-dl": "<a id=d href=/slow.bin download>get</a>",
}


@pytest.fixture(scope="module")
def site():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/favicon.ico":
                HITS.append(self.path)
            self.send_response(200)
            if self.path.endswith(".bin"):
                self.send_header("Content-Disposition", "attachment; filename=f.bin")
                self.send_header("Content-Type", "application/octet-stream")
                first = b"ab" if "slow" not in self.path else b"a" * 1_000_000
                self.send_header("Content-Length", str(len(first) + 2))
                self.end_headers()
                self.wfile.write(first)     # Chrome reports a download after some data
                self.wfile.flush()
                if "slow" in self.path:
                    time.sleep(6)
                self.wfile.write(b"cd")
                return
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGES.get(self.path.partition("?")[0], "").encode())

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def tab(site):
    """`tab(verb, **args)` in a session of its own; `tab.go(path)` opens a page in one tab."""
    name = "vbtest-right"
    call("start", {"ephemeral": True, "headless": True}, session=name)

    def do(verb, **args):
        return call(verb, args, session=name)

    def go(path):
        do("go", url=site + path, wait_until="load", wait_for_render=False)
    do.go, do.site = go, site
    yield do
    call("session_close", {"name": name})


# ─── select on a custom dropdown ────────────────────────────────────────


@pytest.mark.parametrize("asked, got", [
    ("Virginia", "Virginia"), ("Kansas", "Kansas"), ("kansas", "Kansas"),
    ("New York", "New York City")])
def test_select_takes_the_exact_option_and_says_which(tab, asked, got):
    tab.go("/states")
    out = tab("select", target="#b", label=asked)
    assert tab("text", selector="#got")["text"] == got
    assert out == {"selected": [got], "custom_dropdown": True}


def test_select_does_not_guess_between_two_options(tab):
    tab.go("/two")
    with pytest.raises(DaemonError, match="matches 2 options.*Port Lincoln South"):
        tab("select", target="#b", label="Port Lincoln")
    assert tab("text", selector="#got")["text"] == ""


def test_select_can_be_repeated_after_an_ambiguous_name(tab):
    tab.go("/toggle")
    with pytest.raises(DaemonError, match="matches 2 options"):
        tab("select", target="#b", label="Port")
    assert tab("select", target="#b", label="Port South")["selected"] == ["Port South"]


@pytest.mark.parametrize("asked", ["Kansas", "Male", "Омск", "gion"])
async def test_select_takes_no_part_from_the_middle_of_a_word(asked):
    from vibatchium.daemon import handlers
    names = []

    class Frame:
        def get_by_role(self, role, name=None, exact=False):
            names.append(name)
            raise LookupError
    with pytest.raises(LookupError):
        await handlers._custom_option(Frame(), asked, handlers._Until("select", {}))
    assert not any(names[0].search(o) for o in ("Arkansas", "Female", "Томск", "Région"))
    assert names[0].search(f"New {asked} (x)")


@pytest.mark.parametrize("signs", [SIGNS[:16], SIGNS[16:]])
def test_select_takes_names_with_any_sign_in_them(tab, signs):
    tab.go("/signs")
    for asked, got in [("N/A",) * 2, ("n/a", "N/A"), ("Male/Fem", "Male/Female"), ("New_York", "America/New_York"),
                       ("10/2026",) * 2, *[(f"a{c}z",) * 2 for c in signs], *[(f"A{c}Z", f"a{c}z") for c in signs],
                       *[(f"{c}star", f"{c}start") for c in signs]]:
        assert tab("select", target="#b", label=asked, timeout_ms=3000)["selected"] == [got], asked


def test_select_waits_for_an_option_that_is_drawn_late(tab):
    tab.go("/late")
    assert tab("select", target="#b", label="Kansas")["selected"] == ["Kansas"]


def test_select_looks_in_the_frame_of_the_button(tab):
    tab("go", url=tab.site + "/framed-select", wait_until="load", wait_for_render=False)
    ref = next(line.rsplit("@", 1)[1].split()[0].strip("]") for line in tab("map")["text"].splitlines() if '"Pick"' in line)
    for frame in (None, "two"):
        if frame:
            tab("frame", name=frame)
        assert tab("select", target="@" + ref, label="Virginia")["selected"] == ["Virginia"]


# ─── dismiss_banners ────────────────────────────────────────────────────


@pytest.mark.parametrize("page", BANNERS)
def test_a_banner_with_a_title_footer_or_nav_is_still_one(tab, page):
    tab("go", url=tab.site + page, wait_until="load", wait_for_render=False)
    out = tab("dismiss_banners")
    assert [c["name"] for c in out["clicked"]] == ["OK"] and "error" not in out["clicked"][0]


def test_no_banner_means_no_click(tab):
    tab.go("/shop")
    out = tab("dismiss_banners", max_clicks=5)
    assert out["found"] == 0 and out["clicked"] == []
    assert tab("text", selector="#n")["text"] == "untouched"


@pytest.mark.parametrize("page", NO_BANNER)
def test_the_pages_own_button_is_not_a_banner(tab, page):
    tab.go(page)
    assert tab("dismiss_banners")["found"] == 0
    assert tab("text", selector="#n")["text"] == "untouched"


@pytest.mark.parametrize("page, name", [
    ("/banner-bar", "OK"), ("/banner-privacy", "Accept"), ("/banner-words", "Got it"), ("/banner-fixed", "Continue"), ("/banner-dialog", "Close")])
def test_a_general_label_counts_inside_a_banner(tab, page, name):
    tab.go(page)
    out = tab("dismiss_banners", max_clicks=5)
    assert [c["name"] for c in out["clicked"]] == [name] and out["found"] == 1
    assert "error" not in out["clicked"][0]


@pytest.mark.parametrize("error, found", [("Page crashed", None), ("Timeout", 0)])
async def test_the_banner_check_has_a_limit_and_lets_a_crash_through(monkeypatch, error, found):
    from vibatchium.daemon import handlers_extra
    from vibatchium.daemon.registry import SessionEntry
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    monkeypatch.setattr(handlers_extra, "BANNER_CHECK_S", 0.1)
    asked = []

    async def evaluate(*a, **k):
        asked.append(1)
        await asyncio.sleep(0.06)
        raise RuntimeError(error)

    async def snapshot(**k):
        return "\n".join(f'- button "OK" [ref=e{n}]' for n in range(1, 41))
    page = types.SimpleNamespace(url="http://x.test/", aria_snapshot=snapshot, is_closed=lambda: False,
                                 locator=lambda sel: types.SimpleNamespace(evaluate=evaluate))
    d = Daemon()
    s = types.SimpleNamespace(page=page, target=page, frame_ref=None, mode="launch", headless=True,
                              context=types.SimpleNamespace(pages=[page]), check_tabs=set(), crashed=CrashedTabs(), **NO_INPUTS)
    d.registry._entries["t"] = SessionEntry(name="t", profile_dir=None, session=s)
    if found is None:
        from vibatchium.daemon.registry import current_session_ctx
        current_session_ctx.set("t")
        with pytest.raises(RuntimeError, match="crashed"):
            await d._handlers["dismiss_banners"](d, {})
        return
    out = await d.dispatch({"cmd": "dismiss_banners", "id": "1", "args": {"_session": "t"}})
    assert out["ok"] and out["result"]["found"] == found, out
    assert 1 <= len(asked) <= 3


# ─── the right tab and frame ────────────────────────────────────────────


def _one_tab(tab):
    while len(tab("pages")["pages"]) > 1:
        tab("page_close")


def test_a_ref_of_a_closed_popup_does_not_click_the_page_behind_it(tab):
    _one_tab(tab)
    tab.go("/opener")
    tab("map")          # this page has an e2 and an e3 of its own
    tab("click", target="@text:Open")
    tab("wait_url", pattern="**/popup")
    text = tab("map")["text"]
    ref = next(line for line in text.splitlines() if "Second" in line).rsplit("@", 1)[1].split()[0]
    tab("eval", expr="setTimeout(() => window.close(), 50)")
    time.sleep(0.5)
    with pytest.raises(DaemonError, match="another tab.*map"):
        tab("click", target="@" + ref.rstrip(":"))
    assert tab("title")["title"] != "PAID"


def test_no_verb_takes_a_ref_of_the_tab_before(tab, site, tmp_path):
    _one_tab(tab)
    tab.go("/opener")
    tab("map")
    tab("page_new")
    tab("go", url=site + "/popup", wait_until="load", wait_for_render=False)
    tab("map")
    tab("page_switch", index=0)
    file = tmp_path / "a.txt"
    file.write_text("a")
    for verb, args in [("wait_ref", {"ref": "@e2", "timeout_ms": 2000}), ("highlight", {"target": "@e2"}),
                       ("count", {"target": "@e2"}), ("upload", {"target": "@e2", "files": [str(file)]})]:
        with pytest.raises(DaemonError, match="another tab.*map"):
            tab(verb, **args)
    pay = re.search(r'"Pay".*?(@\w+)', tab("diff_map")["text"])[1]
    assert tab("count", target=pay)["count"] == 1
    _one_tab(tab)


def test_the_chosen_frame_belongs_to_its_tab(tab, site):
    _one_tab(tab)
    tab.go("/framed")
    tab("frame", name="inner")
    assert "Inner" in tab("text")["text"]
    tab("page_new")
    tab("go", url=site + "/framed", wait_until="load", wait_for_render=False)
    tab("frame", name="inner")
    tab("page_switch", index=0)
    assert "Top" in tab("text")["text"]
    tab("frame", name="inner")
    tab("page_switch", index=1)
    tab("frame", name="inner")
    tab("page_close")
    assert "Top" in tab("text")["text"]
    tab("frame", name="inner")
    tab("page_new")
    assert "Inner" not in tab("text")["text"]
    _one_tab(tab)


def test_a_popup_is_read_and_not_the_frame_that_opened_it(tab):
    _one_tab(tab)
    tab.go("/framed-opener")
    tab("frame", name="inner")
    tab("click", target="button")
    tab("wait_url", pattern="**/other")
    assert "Other tab" in tab("text")["text"]
    assert "Other tab" in tab("map")["text"]
    tab("eval", expr="setTimeout(() => window.close(), 50)")
    time.sleep(0.5)
    assert "Inner" in tab("text")["text"]       # back in the tab, its frame is still chosen
    tab("frame")


def test_closing_a_background_tab_changes_nothing():
    from vibatchium.daemon.browser import BrowserSession, _wire_page_tracking

    class P:
        def __init__(self, url):
            self.url, self.gone, self.on_close = url, False, []

        def on(self, what, fn):
            if what == "close":
                self.on_close.append(fn)

        def is_closed(self):
            return self.gone

        def close(self):
            self.gone = True
            for fn in self.on_close:
                fn(self)
    a, b, c = P("a"), P("b"), P("c")
    opened = []
    ctx = types.SimpleNamespace(pages=[a, b, c], on=lambda what, fn: opened.append(fn))
    s = BrowserSession(pw=None, context=ctx, page=a, mode="launch")
    _wire_page_tracking(s)
    c.close()
    assert s.page is a
    popup = P("popup")
    ctx.pages.append(popup)
    opened[0](popup)
    s.page = a
    popup.close()
    assert s.page is a
    a.close()
    assert s.page is b


def test_candidates_look_where_click_acts(tab):
    _one_tab(tab)
    tab.go("/framed")
    tab("frame", name="inner")
    out = tab("candidates", target="button.x")
    assert [c["text"] for c in out["candidates"]] == ["In one", "In two"]
    ref = tab("map")["text"].split('"In two"', 1)[1].split("@", 1)[1].split()[0].rstrip(":")
    assert [c["text"] for c in tab("candidates", target="@" + ref)["candidates"]] == ["In two"]
    tab("frame")
    assert tab("candidates", target="button.x")["count"] == 1


# ─── after a crash ──────────────────────────────────────────────────────


def _in_a_daemon(site, steps):
    """Run `steps(do, session)` with a daemon and a Chrome of its own."""
    async def go():
        from vibatchium.daemon.server import Daemon
        d = Daemon()
        name = "vbtest-lost"
        entry = await d.registry.create(name, headless=True, ephemeral=True)
        entry.daemon = d

        async def do(cmd, **args):
            if cmd == "go":
                args = {"url": site + args["path"], "wait_until": "load", "wait_for_render": False}
            return await asyncio.wait_for(
                d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": name, **args}}), 30)
        try:
            await steps(do, entry)
        finally:
            await d.registry.close_all()
    asyncio.run(go())


async def _crash(entry):
    page = entry.session.page
    crashed = asyncio.Event()
    page.on("crash", lambda *_: crashed.set())
    cdp = await entry.session.context.new_cdp_session(page)
    asyncio.ensure_future(cdp.send("Page.crash")).add_done_callback(lambda t: t.cancelled() or t.exception())
    await asyncio.wait_for(crashed.wait(), 10)


@pytest.mark.skipif(not os.path.exists("/proc/self/limits"), reason="needs /proc")
def test_a_crashed_page_leaves_no_dump(site, monkeypatch):
    """Until the system has saved one, Chrome keeps the crash to itself, and vb seems to hang."""
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")

    async def steps(do, entry):
        chrome = os.readlink(entry.profile_dir / "SingletonLock").rpartition("-")[2]
        with open(f"/proc/{chrome}/limits") as f:
            [line] = [x for x in f if x.startswith("Max core file size")]
        assert line.split()[4] == "1", line
    _in_a_daemon(site, steps)


def _is_lost(out, *words):
    return (out["ok"] is False and out.get("recovered") is True and "Open it again with" in out["error"]
            and all(w in out["error"] for w in words))


@pytest.mark.parametrize("first", ["text", "click", "reload"])
def test_after_a_crash_no_command_takes_the_blank_tab_for_the_page(site, monkeypatch, first):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")

    async def steps(do, entry):
        await do("go", path="/other")
        await _crash(entry)
        loads = len(HITS)
        args = {"target": "h1"} if first == "click" else {}
        out = await do(first, **args)
        assert _is_lost(out, f"during '{first}'", f"vb --session vbtest-lost go {site}/other"), out
        for cmd, args in (("text", {}), ("extract", {}), ("map", {}), ("count", {"target": "h1"}), ("reload", {}),
                          ("click", {"target": "h1"}), ("eval", {"expr": "1"}), ("screenshot", {}), ("url", {}),
                          ("expect", {"condition": "hidden", "target": "h1"}), ("wait_load", {})):
            assert _is_lost(await do(cmd, **args)), cmd
        assert len(HITS) == loads           # vb loaded nothing by itself
        for cmd in ("cookies", "status", "pages", "download_list"):
            assert (await do(cmd))["ok"], cmd
        assert (await do("content", html="<p>mine</p>"))["ok"]
        assert "mine" in (await do("text"))["result"]["text"]
        await _crash(entry)
        assert _is_lost(await do("text"))
        assert not (await do("go", path=":1/bad"))["ok"]        # did not load: still no page
        assert _is_lost(await do("text"))
        assert (await do("go", path="/other"))["ok"]
        assert "Other tab" in (await do("text"))["result"]["text"]
    _in_a_daemon(site, steps)


def test_another_tab_can_be_used_after_a_crash_and_a_key_is_not_repeated(site, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")

    async def steps(do, entry):
        await do("go", path="/other")
        await do("page_new")
        await do("go", path="/framed?token=s3cret")
        assert (await do("frame", name="inner"))["ok"]
        await _crash(entry)
        out = await do("text")
        assert _is_lost(out, "http://127.0.0.1", "go URL") and "s3cret" not in out["error"], out
        assert (await do("page_switch", index=0))["ok"]
        assert "Other tab" in (await do("text"))["result"]["text"]
        await _crash(entry)
        loads = len(HITS)
        assert (await do("go", path="/other"))["ok"]        # `go` is repeated by vb
        assert len(HITS) == loads + 1
        assert "Other tab" in (await do("text"))["result"]["text"]
    _in_a_daemon(site, steps)


def test_a_tab_that_closes_during_a_command_is_named_and_the_next_one_is_not_read_for_it(site, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    closing = "new Promise(() => setTimeout(() => window.close(), 200))"

    async def steps(do, entry):
        await do("go", path="/opener")
        await do("click", target="@text:Open")
        assert (await do("wait_url", pattern="**/popup"))["ok"]
        loads, tabs = len(HITS), len(entry.session.context.pages)
        out = await do("eval", expr=closing)
        assert out["ok"] is False and out["recovered"] is True, out
        assert f"the tab at {site}/popup closed during 'eval'" in out["error"]
        assert "Pay" in (await do("html"))["result"]["html"]        # the opener, asked for on its own
        assert len(HITS) == loads and len(entry.session.context.pages) == tabs - 1
        # The last tab: vb opens a blank one, and says so instead of reading it.
        page = entry.session.page
        asyncio.get_running_loop().call_later(0.2, lambda: asyncio.ensure_future(page.close()))
        out = await do("eval", expr="new Promise(() => 0)")
        assert out["recovered"] is True and "/opener closed during 'eval'" in out["error"], out
        assert "/opener closed" in (await do("text"))["error"]
        assert (await do("go", path="/other"))["ok"] and (await do("text"))["ok"]
    _in_a_daemon(site, steps)


# ─── downloads ──────────────────────────────────────────────────────────


def _until(fn):
    for _ in range(40):
        if out := fn():
            return out
        time.sleep(0.1)
    return fn()


def test_downloads_are_caught_in_each_session_and_tab(site, tmp_path):
    for name in ("vbtest-dl1", "vbtest-dl2"):
        call("start", {"ephemeral": True, "headless": True}, session=name)
        try:
            call("page_new", {}, session=name)
            call("download_arm", {}, session=name)
            call("download_arm", {}, session=name)

            def fetch_one(index, name=name):
                call("go", {"url": site + "/dl", "wait_for_render": False}, session=name)
                call("click", {"target": "#d"}, session=name)
                got = _until(lambda: [e for e in call("download_list", {}, session=name)["downloads"]
                                      if e["index"] == index])
                assert got, f"download {index} of {name} was not caught"
            fetch_one(0)
            call("page_switch", {"index": 0}, session=name)     # was open before
            fetch_one(1)
            call("page_new", {}, session=name)                  # opened after
            fetch_one(2)
            assert len(call("download_list", {}, session=name)["downloads"]) == 3
            out = tmp_path / f"{name}.bin"
            call("download_save", {"index": 2, "path": str(out)}, session=name)
            assert out.read_bytes() == b"abcd"
        finally:
            call("session_close", {"name": name})


def test_downloads_stay_armed_after_a_relaunch_and_saving_has_a_limit(site, monkeypatch, tmp_path):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon import handlers_extra
    from vibatchium.daemon.server import Daemon
    monkeypatch.setattr(handlers_extra, "DOWNLOAD_SAVE_S", 1, raising=False)

    async def go():
        d = Daemon()
        name = "vbtest-dl3"
        await d.registry.create(name, headless=True, ephemeral=True)

        async def do(cmd, **args):
            return await d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": name, **args}})
        try:
            await do("download_arm")
            await d.registry.relaunch(name)
            await do("go", url=site + "/slow-dl", wait_until="load", wait_for_render=False)
            assert (clicked := await do("click", target="#d"))["ok"], clicked
            for _ in range(30):
                if listed := (await do("download_list"))["result"]["downloads"]:
                    break
                await asyncio.sleep(0.1)
            t0 = time.monotonic()
            saved = await do("download_save", index=0, path=str(tmp_path / "x.bin"))
            return listed, saved, time.monotonic() - t0
        finally:
            await d.registry.close_all()

    listed, saved, took = asyncio.run(go())
    assert len(listed) == 1
    assert saved["ok"] is False and "still running" in saved["error"] and took < 4

"""The verbs act on what the caller meant, or say that they couldn't: options, banners,
tabs, frames, a page lost to a crash, downloads."""
from __future__ import annotations

import asyncio
import http.server
import threading
import time
import types

import pytest

from vibatchium.client import DaemonError, call

DROPDOWN = """<button id=b onclick="l.hidden=false">Pick</button><span id=got></span>
<div id=l role=listbox hidden>%s</div>
<script>for (const o of document.querySelectorAll('[role=option]'))
o.onclick=()=>{got.textContent=o.textContent;l.hidden=true}</script>"""


def _options(*names):
    return DROPDOWN % "".join(f"<div role=option>{n}</div>" for n in names)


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
    "/shell": _app("<main><h1>Inbox</h1></main>", 'style="position:fixed;inset:0 0 50% 0"'),
}

PAGES = {
    **NO_BANNER,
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
            self.wfile.write(PAGES.get(self.path, "").encode())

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
    do.go = go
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


# ─── dismiss_banners ────────────────────────────────────────────────────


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


async def test_the_banner_check_has_a_limit_for_all_buttons_together(monkeypatch):
    from vibatchium.daemon import handlers_extra
    from vibatchium.daemon.registry import SessionEntry
    from vibatchium.daemon.server import Daemon
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    monkeypatch.setattr(handlers_extra, "BANNER_CHECK_S", 0.1)
    asked = []

    async def evaluate(*a, **k):
        asked.append(1)
        await asyncio.sleep(0.06)
        raise TimeoutError

    async def snapshot(**k):
        return "\n".join(f'- button "OK" [ref=e{n}]' for n in range(1, 41))
    page = types.SimpleNamespace(url="http://x.test/", aria_snapshot=snapshot,
                                 locator=lambda sel: types.SimpleNamespace(evaluate=evaluate))
    d = Daemon()
    s = types.SimpleNamespace(page=page, target=page, frame_ref=None, mode="launch", headless=True,
                              context=types.SimpleNamespace(pages=[page]), check_tabs=set())
    d.registry._entries["t"] = SessionEntry(name="t", profile_dir=None, session=s)
    out = await d.dispatch({"cmd": "dismiss_banners", "id": "1", "args": {"_session": "t"}})
    assert out["ok"] and out["result"]["found"] == 0, out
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
    assert "Pay" in tab("diff_map")["text"]
    assert tab("count", target="@e2")["count"] == 1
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
    tab.go("/framed")
    tab("frame", name="inner")
    tab("eval", expr="void window.open('/other')")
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


def test_a_read_after_a_crash_reads_the_page_again(site, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon.server import Daemon

    async def go():
        d = Daemon()
        name = "vbtest-crashread"
        await d.registry.create(name, headless=True, ephemeral=True)

        async def do(cmd, **args):
            return await d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": name, **args}})

        def crash_once(cmd):
            real, crashes = d._handlers[cmd], [RuntimeError("Page crashed")]

            async def handler(*a):
                if crashes:
                    raise crashes.pop()
                return await real(*a)
            d._handlers[cmd] = handler
        try:
            await do("go", url=site + "/other", wait_until="load", wait_for_render=False)
            crash_once("text")
            text = await do("text")
            crash_once("extract")
            extract = await do("extract")
            url = await do("url")
            # What the crash took and a reload can't bring back is an error, not a guess.
            await do("go", url=site + "/framed", wait_until="load", wait_for_render=False)
            await do("frame", name="inner")
            crash_once("text")
            framed = await do("text")
            assert "Top" in (await do("text"))["result"]["text"]    # the page itself is back
            crash_once("back")
            back = await do("back")
            await do("go", url="data:text/html,<p>x", wait_until="load", wait_for_render=False)

            async def gone(*a, **k):
                raise RuntimeError("net::ERR_CONNECTION_REFUSED")
            monkeypatch.setattr(type(d.registry.peek(name).session.page), "goto", gone)
            crash_once("text")
            lost = await do("text")
            return text, extract, url, framed, back, lost
        finally:
            await d.registry.close_all()

    text, extract, url, framed, back, lost = asyncio.run(go())
    assert "Other tab" in text["result"]["text"]
    assert "Other tab" in extract["result"]["markdown"] and url["result"]["url"].endswith("/other")
    assert [o.get("recovered") for o in (framed, back, lost)] == [True] * 3, (framed, back, lost)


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

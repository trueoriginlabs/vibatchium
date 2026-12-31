"""0.25.1: `back` and `forward` show a whole page within seconds, or say why there is none.
Real Chrome, a private daemon and a local site. Every test has a tab with no pages before its own."""
from __future__ import annotations

import re
import shutil
import time

import pytest

from vibatchium.client import DaemonError

from .local_site import WORDS, Site, Vb, own_chrome
from .test_right_page_right_element import _in_a_daemon

QUICK_S = 8.0           # it used to be 16 s
NOW: dict = {}          # what the server does at the next visit, by path


def _changes(path, first=None):
    """A page that Chrome has to ask the server for each time, and that may answer otherwise."""
    def answer(request):
        if what := NOW.get(path):
            return what(request)
        request.answer(first or f"<title>{path[1:]}</title><h1>{path[1:]}</h1>{WORDS}", Cache_Control="no-store")
    return answer


def _hang_up(request):
    request.close_connection = True


def _empty(request):
    request.send_response(204)
    request.end_headers()


def _slow(seconds):
    def answer(request):
        time.sleep(seconds)
        request.answer(f"<title>came late</title><h1>late</h1>{WORDS}", Cache_Control="no-store")
    return answer


def _begins_only(request):
    request.send_response(200)
    request.send_header("Content-Type", "text/html")
    request.end_headers()
    request.wfile.write(f"<title>begun</title><h1>Begun</h1>{WORDS * 20}".encode())
    request.wfile.flush()
    time.sleep(12)


def _form(request, **headers):
    if request.command == "POST":
        return request.answer(f"<title>ordered</title><h1>Thank you</h1><a id=on href=/two>on</a>{WORDS}", **headers)
    request.answer(f"<title>shop</title><form method=post><button id=buy>Buy</button></form>{WORDS}", **headers)


def _order(request):
    """One address for a form and the answer to it, like many shops have."""
    if request.command == "POST":
        return request.answer(f"<title>ordered</title><h1>Thank you</h1>{WORDS}", Cache_Control="no-store")
    if what := NOW.get("/order"):
        return what(request)
    request.answer(f"<title>shop</title><form method=post><input name=n><button id=buy>Buy</button></form>{WORDS}",
                   Cache_Control="no-store")


REFUSED = f"<title>Sorry</title><h1>No</h1>{WORDS}"
CHILD = "<title>child</title><button>Inside</button>"
PAGES = {
    "/one": f"<title>one</title><h1>One</h1><button id=b onclick=\"document.title='pressed'\">Press</button>{WORDS}",
    "/two": f"<title>two</title><h1>Two</h1>{WORDS}",
    "/child": lambda r: NOW["/child"](r) if "/child" in NOW else r.answer(CHILD, Cache_Control="no-store"),
    "/outer": lambda r: r.answer(f"""<title>outer</title><button onclick="this.textContent += ' pressed'"
>{r.path.partition('?')[2]}</button><iframe src=/child></iframe>"""),
    "/child2": "<title>child 2</title><button>Inside the second</button>",
    "/parts": f"<title>parts</title><a id=a href='#b'>down</a><h1 id=b>Part b</h1>{WORDS}",
    # Vue Router 4.0 to 4.5 does this on each page.
    "/saves": f"""<title>saves</title><button id=b onclick="document.title='pressed'">Press</button>{WORDS}
<script>addEventListener('beforeunload', () => history.replaceState({{y: 1}}, ''))</script>""",
    "/keeps-saving": f"""<title>saving</title>{WORDS}
<script>setInterval(() => history.replaceState({{at: Date.now()}}, ''), 150)</script>""",
    "/keeps-moving": f"""<title>moving</title>{WORDS}
<script>setInterval(() => {{location.hash = Date.now()}}, 150)</script>""",
    "/opens": f"<title>opens</title><a id=a href=/two target=_blank>two</a>{WORDS}",
    # What it can tell about how it was left, and how it came back.
    "/looks": f"""<title>looks</title>{WORDS}<script>
addEventListener('pagehide', e => sessionStorage.kept = e.persisted)</script>""",
    "/asks": f"""<title>asks</title><input id=i><button id=b onclick="document.title='pressed'">Press</button>{WORDS}
<script>addEventListener('beforeunload', e => {{e.preventDefault(); e.returnValue = 'x'}})</script>""",
    "/order": _order,
    "/kept-order": _form,
    "/no-store-order": lambda r: _form(r, Cache_Control="no-store"),
    "/sends-itself": f"""<title>sends</title><form method=post action=/order></form>{WORDS}
<script>setTimeout(() => document.forms[0].submit(), 200)</script>""",
    "/many": f"""<title>many</title><div id=all></div>{WORDS}<script>
let n = 0, there = 0; const timer = setInterval(() => {{ if (++n > 60) return clearInterval(timer)
const f = document.createElement('iframe'); f.onload = () => document.title = `${{++there}} there`; f.src = '/child?' + n; all.append(f) }}, 30)
</script>""",
    # Leaving it takes some seconds.
    "/clings": f"""<title>clings</title>{WORDS}<script>
addEventListener('pagehide', () => {{const end = Date.now() + 1000 * location.search.slice(3); while (Date.now() < end);}})</script>""",
    # Its iframe begins to load after some seconds.
    "/late-shop": f"""<title>late shop</title>{WORDS}<script src='/wait'></script><iframe name=same src=/no-store-order></iframe>""",
    "/wait": lambda r: (time.sleep(3), r.answer("1", kind="text/javascript", Cache_Control="no-store")),
    # A service worker answers for these.
    "/sw/worker.js": lambda r: r.answer("""oninstall = () => skipWaiting(); onactivate = e => e.waitUntil(clients.claim())
onfetch = e => e.respondWith(fetch(e.request))""", kind="text/javascript"),
    "/sw/order": lambda r: _form(r, Cache_Control="no-store"),
    "/sw/begin": f"""<title>begin</title>{WORDS}<script>navigator.serviceWorker.register('/sw/worker.js')
.then(() => navigator.serviceWorker.ready).then(() => document.title = 'ready')</script>""",
    "/sw/acts": lambda r: r.answer(f"""<title>acts</title>{WORDS}<script>fetch(location.href, {{method: 'POST'}})
.then(() => document.title = 'done')</script>""", Cache_Control="no-store"),
    "/leads-back": f"<title>leads back</title><a id=a href='javascript:history.back()'>back</a>{WORDS}",
    **{p: _changes(p) for p in ("/gone", "/none", "/broken", "/refused", "/late")},
}


@pytest.fixture(scope="module", params=["1", "0"], ids=["", "no-self-heal"])
def vb(request):
    site = Site(PAGES)
    PAGES["/frames"] = f"""<title>frames</title><h1>Frames</h1><iframe name=same src=/child></iframe>
<iframe name=cross src='{_other(site)}/child'></iframe>{WORDS}"""
    # With a counter in its script, and a field that Chrome doesn't fill in again when it loads the page.
    PAGES["/works"] = f"""<title>works</title><button onclick="this.textContent = 'Main pressed'">Main</button>
<input id=t autocomplete=off><iframe name=same src='/outer?Same'></iframe>
<iframe name=cross src='{_other(site)}/outer?Cross'></iframe>{WORDS}
<script>let n = 0; setInterval(() => document.body.dataset.n = ++n, 50)</script>"""
    PAGES["/shops"] = f"""<title>shops</title><iframe name=same src=/no-store-order></iframe>
<iframe name=cross src='{_other(site)}/no-store-order'></iframe>{WORDS}"""
    a, b = (site.url.replace("127.0.0.1", name) for name in ("a.localhost", "b.localhost"))
    PAGES["/holds"] = f"<title>holds</title><iframe name=inner src='{b}/no-store-order'></iframe>"
    PAGES["/nested"] = f"<title>nested</title><iframe name=outer src='{a}/holds'></iframe>{WORDS}"
    vb = Vb(site, VIBATCHIUM_SELF_HEAL=request.param)
    yield vb
    vb.close()
    site.close()


@pytest.fixture(autouse=True)
def _new_tab(vb):
    NOW.clear()
    vb("page_new")
    while len(vb("pages")["pages"]) > 1:
        vb("page_switch", index=0)
        vb("page_close")


def _other(site):
    """The same server as another site."""
    return site.url.replace("127.0.0.1", "localhost")


def _timed(call, *args, **kw):
    began = time.monotonic()
    return call(*args, **kw), time.monotonic() - began


# ─── a whole page, in seconds ───────────────────────────────────────────


@pytest.mark.parametrize("way", ["back", "forward"])
def test_the_page_is_whole_and_the_waits_answer(vb, way):
    if way == "forward":
        vb.go("/one")
    vb.go("/frames")
    vb("go", url=_other(vb.site) + "/two")
    if way == "forward":
        vb("back")
        assert vb("back")["url"].endswith("/one")
    out, took = _timed(vb, way)
    assert out["url"] == vb.site.url + "/frames" and took < QUICK_S, (out, took)
    assert {"same", "cross"} <= {f["name"] for f in vb("frames")["frames"]}
    assert vb("map_compact")["text"].count("Inside") == 2
    for wait in ({"cmd": "wait_load"}, {"cmd": "wait_url", "pattern": "**/frames"}):
        assert _timed(vb, **wait, timeout_ms=4000)[1] < 2
    assert (out["title"], out["status"]) == ("frames", 200) and "still_rendering" not in out


def test_a_site_sees_a_page_that_was_thrown_out_and_not_a_chrome_that_keeps_none(vb):
    """With `--disable-back-forward-cache` it would be false and null, as in hardly any real Chrome."""
    vb.go("/looks")
    vb("go", url=_other(vb.site) + "/two")
    vb("back")
    assert vb.js("sessionStorage.kept") == "true"
    why = vb.js("performance.getEntriesByType('navigation')[0].notRestoredReasons")
    assert why and [r["reason"] for r in why["reasons"]] == ["masked"]


def test_a_step_within_a_page(vb):
    vb.go("/parts")
    vb("click", target="#a")
    assert vb("url")["url"].endswith("/parts#b")
    out, took = _timed(vb, "back")
    assert (out["url"], out["title"], out["status"]) == (vb.site.url + "/parts", "parts", None) and took < QUICK_S
    assert vb("forward")["url"].endswith("/parts#b")


def _move_iframe(vb, name):
    """The iframe `name` of /frames goes from /child to /child2."""
    vb.go("/frames")
    at = vb.site.url if name == "same" else _other(vb.site)
    vb("eval", expr=f"void(document.querySelector('iframe[name={name}]').contentWindow.location.href='{at}/child2')")
    vb("frame", name=name)
    assert vb("wait_selector", selector="text=Inside the second")
    vb("frame")


IFRAMES = pytest.mark.parametrize("name", ["same", "cross"])


@IFRAMES
def test_a_step_of_an_iframe_moves_only_that(vb, name):
    vb.go("/one")
    _move_iframe(vb, name)
    out, took = _timed(vb, "back")
    assert out["url"] == vb.site.url + "/frames" and took < 3, (out, took)
    assert vb("map_compact")["text"].count("Inside") == 2 and "the second" not in vb("map_compact")["text"]
    out, took = _timed(vb, "back")
    assert out["title"] == "one" and took < QUICK_S, (out, took)


@IFRAMES
def test_a_slow_iframe_is_waited_for(vb, name):
    _move_iframe(vb, name)
    NOW["/child"] = lambda r: (time.sleep(4), r.answer(CHILD))
    out, took = _timed(vb, "back")
    assert took >= 4 and out["url"].endswith("/frames") and "still_rendering" not in out, (out, took)
    assert vb("map_compact")["text"].count("Inside") == 2 and "the second" not in vb("map_compact")["text"]


@IFRAMES
def test_another_iframe_that_loads_meanwhile_does_not_end_the_step(vb, name):
    """Such as an ad."""
    _move_iframe(vb, name)
    NOW["/child"] = lambda r: (time.sleep(4), r.answer(CHILD))
    ad = "cross" if name == "same" else "same"
    vb.js(f"void setTimeout(()=>document.querySelector('iframe[name={ad}]').contentWindow.location.replace('/two'), 400)")
    out, took = _timed(vb, "back")
    assert took >= 4 and "the second" not in vb("map_compact")["text"], (out, took)


@IFRAMES
def test_an_iframe_that_does_not_load_is_an_error(vb, name):
    _move_iframe(vb, name)
    NOW["/child"] = _hang_up
    error, took = _timed(vb.error, "back")
    assert "iframe" in error and "didn't load" in error and took < 3, (error, took)
    assert vb("url")["url"].endswith("/frames")


# ─── what the page is now ───────────────────────────────────────────────


def test_a_page_that_is_refused_now(vb):
    vb.go("/refused")
    vb.go("/two")
    NOW["/refused"] = lambda r: r.answer(REFUSED, 403, Cache_Control="no-store")
    out = vb("back")
    assert out.get("status") == 403 and out["blocked"] is True and "403" in out["hint"], out


@pytest.mark.parametrize("path, now, says", [
    ("/gone", _hang_up, "ERR_EMPTY_RESPONSE"),
    ("/none", _empty, "answered 204"),
    ("/broken", lambda r: r.answer("", 500), "HTTP error and an empty body"),
])
def test_a_page_that_does_not_load_is_an_error(vb, path, now, says):
    vb.go(path)
    vb.go("/two")
    NOW[path] = now
    error, took = _timed(vb.error, "back")
    assert says in error and took < QUICK_S, error


@pytest.mark.parametrize("now, says", [
    (None, None),
    (lambda r: r.answer(REFUSED, 403, Cache_Control="no-store"), None),
    (_hang_up, "ERR_EMPTY_RESPONSE"),
    (lambda r: r.answer("", 500), "HTTP error and an empty body"),
    (_empty, "answered 204"),
    (_slow(6), "no answer within 2s"),
], ids=["loads", "403", "hangs-up", "empty-500", "204", "slow"])
def test_a_page_that_writes_its_state_while_it_is_left(vb, now, says):
    vb.go("/late")
    vb.go("/saves")
    NOW["/late"] = now
    if says:
        assert says in vb.error("back", timeout_ms=2000)
    else:
        out = vb("back", timeout_ms=2000)
        assert (out["title"], out["status"], out.get("blocked")) == (("Sorry", 403, True) if now else ("late", 200, None))


def test_a_form_before_a_page_that_writes_its_state(vb):
    vb.go("/order")
    vb("click", target="#buy")
    vb.go("/saves")
    sent = vb.site.posts
    assert "answer to a form" in vb.error("back") and vb.site.posts == sent


def test_a_page_that_writes_its_state_all_the_time(vb):
    vb.go("/late")
    vb.go("/keeps-saving")
    NOW["/late"] = _slow(2)
    out = vb("back")
    assert (out["title"], out["status"]) == ("came late", 200), out


def test_refs_of_the_page_before_are_not_used_on_an_error_page(vb):
    vb.go("/gone")
    vb.go("/one")
    vb("map_compact")
    NOW["/gone"] = _hang_up
    vb.error("back")
    assert "fresh refs" in vb.error("click", target="@e1", timeout_ms=1000)


# ─── no such page ───────────────────────────────────────────────────────


@pytest.mark.parametrize("way", ["back", "forward"])
def test_no_page_there_leaves_everything_as_it_was(vb, way):
    vb.go("/one")
    ref = re.search(r"@\w+", vb("map_compact")["text"])[0]
    error, took = _timed(vb.error, way)
    assert f"no page to go {way} to" in error and took < 2
    assert "pages" not in error         # there is no other tab
    assert vb("url")["url"].endswith("/one")
    assert vb("click", target=ref)["clicked"] == ref


def test_the_page_may_be_in_another_tab(vb):
    vb.go("/opens")
    vb("click", target="#a")
    assert vb("url")["url"].endswith("/two")
    error = vb.error("back")
    assert "no page to go back to" in error and "Another tab" in error and "`pages`" in error


# ─── the answer to a form ───────────────────────────────────────────────


def test_back_does_not_send_a_form_again(vb):
    vb.go("/order")
    vb("click", target="#buy")
    assert vb("title")["title"] == "ordered"
    vb("go", url=vb.site.url + "/two")
    sent = vb.site.posts
    error = vb.error("back")
    assert "answer to a form" in error and "once more" in error
    assert vb.site.posts == sent
    # What the error proposes leads on, and sends nothing either.
    assert vb("forward")["title"] == "two"
    vb.error("back")
    assert vb("back")["title"] == "shop" and vb.site.posts == sent


def _with_a_rule(vb):
    """Any rule switches Chrome's cache off."""
    vb("route_add", pattern="**/*.png", mode="abort")


@pytest.fixture
def rule(vb):
    _with_a_rule(vb)
    yield
    vb("route_clear")


@pytest.mark.parametrize("path", ["/no-store-order", "/kept-order"])
@pytest.mark.parametrize("site", ["same", "other"])
def test_a_form_is_not_sent_again_while_a_rule_is_on(vb, rule, path, site):
    vb.go(path)
    vb("click", target="#buy")
    assert vb("title")["title"] == "ordered"
    sent = vb.site.posts
    vb("go", url=(vb.site.url if site == "same" else _other(vb.site)) + "/two")
    assert "answer to a form" in vb.error("back")
    assert vb("forward")["title"] == "two" and vb.site.posts == sent
    vb("route_clear")
    if path == "/kept-order":       # the cache is on again, and has it
        vb("click", target="body")
        vb.go(path)
        vb("click", target="#buy")
        vb("go", url=vb.site.url + "/two")
        sent = vb.site.posts
        assert vb("back")["title"] == "ordered"
    else:
        assert "answer to a form" in vb.error("back")
    assert vb.site.posts == sent


@IFRAMES
def test_a_form_in_an_iframe_is_not_sent_again_while_a_rule_is_on(vb, rule, name):
    vb.go("/shops")
    vb("frame", name=name)
    vb("click", target="#buy")
    vb("click", target="#on")
    assert vb("wait_selector", selector="text=Two")
    vb("frame")
    sent = vb.site.posts
    error = vb.error("back")
    assert "iframe" in error and "answer to a form" in error and vb.site.posts == sent


def _buy_in(vb, path, name):
    """Send the form in the iframe `name` of a page. Gives how many were sent up to then."""
    vb.go(path)
    vb("frame", name=name)
    sent = vb.site.posts
    for _ in range(3):      # until the server has the form
        vb("click", target="#buy")
        end = time.monotonic() + 5
        while vb.site.posts == sent and time.monotonic() < end:
            time.sleep(0.05)
        if vb.site.posts > sent:
            break
    assert vb("wait_selector", selector="text=Thank you")
    vb("frame")
    return vb.site.posts


@pytest.mark.parametrize("path, name", [("/shops", "same"), ("/shops", "cross"), ("/nested", "inner")])
def test_nor_when_its_page_is_loaded_again(vb, rule, path, name):
    sent = _buy_in(vb, path, name)
    vb("go", url=vb.site.url + "/two")
    assert vb("back")["title"] == path[1:]
    time.sleep(1)
    assert vb.site.posts == sent


def test_nor_when_the_iframe_loads_after_the_time_limit(vb, rule):
    sent = _buy_in(vb, "/late-shop", "same")
    vb("go", url=vb.site.url + "/two")
    vb.site.hits.clear()
    assert vb("back", timeout_ms=1000)["still_rendering"] is True
    assert vb("wait_fn", expr="document.readyState === 'complete'", timeout_ms=10000)
    assert vb.site.count("/wait") == 1 and vb.site.posts == sent


@IFRAMES
def test_nor_when_the_page_and_its_iframe_move_in_one_step(vb, rule, name):
    sent = _buy_in(vb, "/shops", name)
    two = (vb.site.url if name == "same" else _other(vb.site)) + "/two"
    vb("eval", expr=f"""history.pushState(null, '', '/shops?step=2'),
        void document.querySelector('iframe[name={name}]').contentWindow.location.replace('{two}')""")
    vb("frame", name=name)
    assert vb("wait_selector", selector="text=Two")
    vb("frame")
    assert vb("back")["url"].endswith("/shops")
    time.sleep(1)
    assert vb.site.posts == sent


@pytest.mark.parametrize("rule_on", [True, False])
def test_the_pages_own_link_back_does_not_send_a_form_again(vb, rule_on):
    if rule_on:
        _with_a_rule(vb)
    try:
        vb.go("/kept-order")
        vb("click", target="#buy")
        vb("go", url=vb.site.url + "/leads-back")
        sent = vb.site.posts
        vb("click", target="#a")
        time.sleep(1.5)
        assert vb.site.posts == sent
        assert vb("url")["url"].startswith("chrome-error:") is rule_on
        if not rule_on:
            assert vb("title")["title"] == "ordered"        # Chrome has kept it
    finally:
        vb("route_clear")


@pytest.fixture
def worker(vb):
    vb.go("/sw/begin")
    assert vb("wait_fn", expr="document.title === 'ready'")


def _controlled(vb):
    return vb.js("!!navigator.serviceWorker.controller")


@pytest.mark.parametrize("by", ["back", "link"])
def test_nor_when_a_service_worker_answers_for_the_page(vb, rule, worker, by):
    vb.go("/sw/order")
    assert _controlled(vb)
    vb("click", target="#buy")
    vb("go", url=vb.site.url + "/leads-back")
    sent = vb.site.posts
    if by == "back":
        assert "answer to a form" in vb.error("back")
    else:
        vb("click", target="#a")
        time.sleep(1.5)
        assert vb("url")["url"].startswith("chrome-error:")
    assert vb.site.posts == sent
    vb.go("/sw/order")          # and one that is really sent goes out
    vb("click", target="#buy")
    assert vb("title")["title"] == "ordered" and vb.site.posts == sent + 1


def test_a_page_behind_a_worker_that_sends_something_by_itself_still_does(vb, rule, worker):
    vb.go("/sw/acts")
    assert _controlled(vb) and vb("wait_fn", expr="document.title === 'done'")
    vb.go("/two")
    sent = vb.site.posts
    assert vb("back")["title"] == "done" and vb.site.posts == sent + 1


def test_a_form_is_not_sent_again_while_a_plugin_has_a_route(monkeypatch):
    """vb doesn't know of it."""
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    own = Site(PAGES)

    async def steps(do, entry):
        await entry.session.context.route("**/*.png", lambda route: route.abort())
        await do("go", path="/kept-order")
        assert (await do("click", target="#buy"))["ok"]
        await do("go", path="/two")
        assert own.posts == 1
        out = await do("back")
        assert out["ok"] is False and "answer to a form" in out["error"] and own.posts == 1, out
    _in_a_daemon(own.url, steps)
    own.close()


@pytest.mark.parametrize("rule_on", [False, True])
def test_a_page_that_sends_a_form_by_itself_sends_it_again(vb, rule_on):
    if rule_on:
        _with_a_rule(vb)
    try:
        vb.go("/sends-itself")
        assert vb("wait_url", pattern="**/order")
        vb.go("/two")
        vb("go", url=vb.site.url + "/sends-itself", wait_for_render=False)
        vb("go", url=vb.site.url + "/two", wait_for_render=False)
        sent = vb.site.posts
        assert vb("back")["title"] == "ordered"
        assert vb.site.posts == sent + 1
    finally:
        vb("route_clear")


def test_no_iframe_is_lost_while_a_rule_is_on(vb, rule):
    vb.go("/many")
    vb.go("/two")
    vb("back")
    assert vb("wait_fn", expr="document.title === '60 there'", timeout_ms=15000)


# ─── slow, or not left ──────────────────────────────────────────────────


def test_a_slow_server_is_waited_for(vb):
    """It used to be 15 s, and 5 more for the page to settle."""
    vb.go("/late")
    vb.go("/two")
    NOW["/late"] = _slow(23)
    out, took = _timed(vb, "back")
    assert vb("title")["title"] == "came late" and 23 <= took < 23 + QUICK_S, (out, took)
    assert out["title"] == "came late"


def test_after_the_time_limit_the_tab_stays_and_works(vb):
    vb.go("/two")
    vb.go("/late")
    vb.go("/one")
    vb("map_compact")
    NOW["/late"] = _slow(5)
    error, took = _timed(vb.error, "back", timeout_ms=2500)
    assert error.startswith("no answer within 2.5s") and "still on that page" in error and 2 < took < 4, (error, took)     # no "Stayed:"
    _, took = _timed(vb, "click", target="#b")
    assert took < 2 and vb("title")["title"] == "pressed"
    time.sleep(4)           # the server has answered by now
    assert vb("url")["url"].endswith("/one")
    NOW.clear()
    assert vb("back")["title"] == "late"            # one page, not two


def test_the_time_limit_on_a_page_that_changes_its_address_all_the_time(vb):
    """So Chrome's list grows meanwhile."""
    vb.go("/late")
    vb.go("/keeps-moving")
    NOW["/late"] = _slow(6)
    assert "still on that page" in vb.error("back", timeout_ms=2000)
    assert vb("title")["title"] == "moving"


def test_no_time_limit(vb):
    vb.go("/late")
    vb.go("/two")
    NOW["/late"] = _slow(2)
    assert vb("back", timeout_ms=0)["title"] == "came late"


def test_the_page_that_is_left_opens_a_tab(vb):
    """The answer is about the tab that the session is on, and the status isn't its own."""
    vb.go("/late")
    vb.go("/one")
    NOW["/late"] = _slow(3)
    vb("eval", expr="""document.body.insertAdjacentHTML('afterbegin',
        `<button id=opens onclick="setTimeout(() => window.open('/two'), 1000)">x</button>`)""")
    vb("click", target="#opens")
    out = vb("back")
    assert (out["title"], out["status"]) == ("two", None), out


def test_a_page_that_has_begun_is_no_error_but_unfinished(vb):
    vb.go("/late")
    vb.go("/two")
    NOW["/late"] = _begins_only
    out, took = _timed(vb, "back", timeout_ms=2500)
    assert (out.get("title"), out.get("still_rendering")) == ("begun", True) and took < QUICK_S, (out, took)


def test_a_slow_page_with_the_address_of_the_one_before_is_waited_for(vb):
    """Chrome's list already says that the tab is there, and both addresses are the same, as when
    only an iframe moves."""
    vb.go("/order")
    vb("click", target="#buy")
    NOW["/order"] = _slow(4)
    out = vb("back")
    assert (out.get("title"), out.get("status")) == ("came late", 200), out


def test_a_page_that_is_not_left(vb):
    vb.go("/one")
    vb.go("/asks")
    ref = re.search(r"@\w+", vb("map_compact")["text"])[0]
    vb("fill", target="#i", text="a long letter")
    vb("dialog_policy", action="dismiss")
    try:
        error, took = _timed(vb.error, "back")
    finally:
        vb("dialog_policy", action="accept")
    assert error.startswith("the tab stayed") and took < 1, (error, took)
    assert vb("url")["url"].endswith("/asks") and vb("value", target="#i")["value"] == "a long letter"
    assert vb("click", target=ref)["clicked"] == ref
    assert vb("back")["title"] == "one"


def _hangs(vb, ms):
    """The page on the tab, from now on."""
    vb("eval", expr=f"void setTimeout(() => {{const end = Date.now() + {ms}; while (Date.now() < end);}}, 100)")
    time.sleep(0.3)


@pytest.mark.parametrize("site", ["same", "other"])
def test_a_page_that_hangs_for_a_while_is_left_when_it_answers(vb, site):
    vb("go", url=(vb.site.url if site == "same" else _other(vb.site)) + "/late")
    vb.go("/one")
    _hangs(vb, 3000)
    out, took = _timed(vb, "back", timeout_ms=10000)
    assert (out["title"], out["status"]) == ("late", 200) and took < QUICK_S, (out, took)


def test_a_page_that_hangs_again_and_again_is_not_left(vb):
    """A script that hangs once is ended: test_stuck_page.py."""
    vb.go("/late")
    vb.go("/one")
    vb("eval", expr="void setInterval(() => {while (true);}, 50)")
    time.sleep(0.3)
    vb.site.hits.clear()
    error, took = _timed(vb.error, "back", timeout_ms=2000)
    assert "never ends" in error and took < 6, (error, took)
    assert vb("url")["url"].endswith("/one")
    assert vb("go", url=_other(vb.site) + "/two")["title"] == "two"
    assert vb.site.count("/late") == 0          # nothing was left behind in Chrome


def test_a_page_that_hangs_while_it_is_left(vb):
    """The server has answered by then, so vb waits longer."""
    vb.go("/late")
    vb.go("/clings?s=3")
    out, took = _timed(vb, "back", timeout_ms=1000)
    assert (out["title"], out["status"]) == ("late", 200) and took < QUICK_S, (out, took)
    vb.go("/late")
    vb.go("/clings?s=9")
    error, took = _timed(vb.error, "back", timeout_ms=1000)
    assert "may still move" in error and 6 <= took < 9, (error, took)
    assert vb("wait_url", pattern="**/late", timeout_ms=10000)


def test_a_page_that_comes_just_when_the_time_is_up_is_whole(vb):
    whole = f"<title>late</title><h1>Late</h1>{WORDS * 400}<script src='/slow?ms=200&body=1'></script><p id=end>End</p>"
    for ms in range(950, 992, 6):
        NOW.clear()
        vb.go("/late")
        vb.go("/two")
        NOW["/late"] = lambda r, ms=ms: (time.sleep(ms / 1000), r.answer(whole, Cache_Control="no-store"))
        try:
            assert vb("back", timeout_ms=1000)["title"] == "late"
        except DaemonError as exc:
            assert "still on that page" in str(exc) or "may be incomplete" in str(exc)
        else:
            assert vb("wait_selector", selector="#end", timeout_ms=3000), ms


# ─── a Chrome that vb didn't start ──────────────────────────────────────


@pytest.mark.skipif(not shutil.which("google-chrome"), reason="starts Chrome by its Linux name")
def test_an_attached_chrome_that_keeps_its_pages(vb):
    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="mine")
    with own_chrome("about:blank") as (chrome, address):
        at("attach", cdp_url=address)
        at("go", url=vb.site.url + "/one")
        at("go", url=_other(vb.site) + "/two")
        vb.site.hits.clear()
        for way, title in (("back", "one"), ("forward", "two")):
            out, took = _timed(at, way)
            assert took < QUICK_S and out["title"] == title, (out, took)
            assert "still_rendering" not in out
        assert vb.site.hits == []           # it did keep them
        at("session_close", name="mine")
        assert chrome.poll() is None


@pytest.mark.skipif(not shutil.which("google-chrome"), reason="starts Chrome by its Linux name")
def test_vb_can_use_a_page_that_chrome_has_kept(vb):
    """All of it is as it was, and the refs of the `map` before don't spoil those of the next one."""
    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="mine")

    def refs():
        text = at("map")["text"]
        assert text.count("Inside") == 2, text      # an iframe in each iframe
        return [re.search(rf'button "{name}.*?(@\w+)', text)[1] for name in ("Main", "Same", "Cross")]
    with own_chrome("about:blank") as (_, address):
        at("attach", cdp_url=address)
        kept = 0
        for _ in range(8):      # some seconds after its start Chrome throws out once what it has kept
            at("go", url=vb.site.url + "/works")
            refs()
            at("fill", target="#t", text="a long letter")
            before = int(at("eval", expr="document.body.dataset.n")["value"])
            at("go", url=_other(vb.site) + "/two")
            out = at("back")
            assert out["title"] == "works" and "blocked" not in out, out
            if out["status"]:
                continue        # loaded again
            kept += 1
            assert int(at("eval", expr="document.body.dataset.n")["value"]) > before
            assert at("value", target="#t")["value"] == "a long letter"
            assert {"same", "cross"} <= {f["name"] for f in at("frames")["frames"]}
            for wait in ({"cmd": "wait_load"}, {"cmd": "wait_url", "pattern": "**/works"}):
                assert _timed(at, **wait, timeout_ms=4000)[1] < 2
            for ref in refs():
                assert at("click", target=ref, timeout_ms=3000)["clicked"] == ref
            assert at("map")["text"].count("pressed") >= 3
            if kept == 3:
                break
        assert kept == 3
        at("session_close", name="mine")

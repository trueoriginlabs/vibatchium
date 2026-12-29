"""`reload` doesn't send a form again. Real Chrome, a private daemon and a local site."""
from __future__ import annotations

import http.client
import http.server
import shutil
import threading
import time

import pytest

from .local_site import WORDS, Site, Vb, own_chrome
from .test_proxy_login_guard import PASSWORD, USER, _Proxy

WORKER = """
oninstall = () => skipWaiting();
onactivate = e => e.waitUntil(clients.claim());
onfetch = e => e.respondWith(fetch(e.request));
"""
REGISTERS = "<script>navigator.serviceWorker.register('/worker.js')</script>"
LATER = "<script>navigator.serviceWorker.register('/later/worker.js')</script>"
SLOW = {"s": 0}
CHILD = "<title>child</title><button>Inside</button>"


def _order(request, more=""):
    """One address for a form and the answer to it, like many shops have."""
    if request.command == "POST":
        return request.answer(f"<title>ordered</title><h1>Thank you</h1><input id=note autocomplete=off>{WORDS}")
    request.answer(f"<title>shop</title><form method=post><input name=n><button id=buy>Buy</button></form>{more}{WORDS}",
                   Cache_Control="no-store")


PAGES = {
    "/order": _order,
    "/worked/order": lambda r: _order(r, REGISTERS),
    "/worker.js": lambda r: r.answer(WORKER, kind="text/javascript", Service_Worker_Allowed="/"),
    # Its worker has just been registered, and doesn't control it.
    "/later/order": lambda r: _order(r) if r.command != "POST" else r.answer(
        f"<title>ordered</title><input id=note autocomplete=off>{LATER}{WORDS}"),
    "/later/worker.js": lambda r: r.answer("onfetch = e => e.respondWith(fetch(e.request))", kind="text/javascript"),
    "/worked/asks": f"""<title>worked asks</title><button id=b>Press</button>{WORDS}<script>
addEventListener('beforeunload', e => {{fetch('/asked', {{keepalive: true}}); e.preventDefault(); e.returnValue = 'x'}})</script>""",
    "/worked/slow": lambda r: (time.sleep(SLOW["s"]), r.answer(f"<title>slow</title>{WORDS}", Cache_Control="no-store")),
    "/worked/plain": f"<title>worked</title>{REGISTERS}{WORDS}",
    "/two": f"<title>two</title><h1>Two</h1>{WORDS}",
    "/child": CHILD,
    "/asks": f"""<title>asks</title><button id=b>Press</button>{WORDS}
<script>addEventListener('beforeunload', e => {{e.preventDefault(); e.returnValue = 'x'}})</script>""",
    "/sends-itself": f"""<title>sends</title><form method=post action=/order></form>{WORDS}
<script>if (!sessionStorage.sent) {{sessionStorage.sent = 1; setTimeout(() => document.forms[0].submit(), 200)}}</script>""",
    "/polls": f"""<title>polls</title><iframe name=status src=/status></iframe>{WORDS}""",
    "/status": lambda r: r.answer("<title>paid?</title>" + ("<script>setTimeout(() => location.reload(), 30)</script>"
        if r.command == "POST" else "<form method=post></form><script>document.forms[0].submit()</script>")),
    "/slow-polls": lambda r: (time.sleep(1), r.answer(PAGES["/polls"])),
    "/many": f"""<title>many</title><div id=all></div>{WORDS}<script>
let there = 0; for (let n = 0; n < 60; n++) {{const f = document.createElement('iframe')
f.onload = () => document.title = `${{++there}} there`; f.src = '/child?' + n; all.append(f)}}</script>""",
}


@pytest.fixture(scope="module", params=["1", "0"], ids=["", "no-self-heal"])
def vb(request):
    site = Site(PAGES)
    PAGES["/shops"] = f"""<title>shops</title><iframe name=same src=/order></iframe>
<iframe name=cross src='{_other(site)}/order'></iframe>{WORDS}"""
    vb = Vb(site, VIBATCHIUM_SELF_HEAL=request.param)
    yield vb
    vb.close()
    site.close()


def _other(site):
    """The same server as another site."""
    return site.url.replace("127.0.0.1", "localhost")


def _refused(call, site):
    """`reload` says no at once, sends nothing, and leaves the tab as it was."""
    call("fill", target="#note", text="a long letter")
    sent, began = site.posts, time.monotonic()
    with pytest.raises(Exception, match="answer to a form") as error:
        call("reload")
    assert time.monotonic() - began < 5 and "`go`" in str(error.value)
    time.sleep(0.5)
    assert site.posts == sent
    assert call("title")["title"] == "ordered" and call("value", target="#note")["value"] == "a long letter"


def test_a_form_is_not_sent_again(vb):
    vb.go("/order")
    vb("click", target="#buy")
    _refused(vb, vb.site)
    sent = vb.site.posts
    # What the error proposes opens the page, and sends nothing either.
    assert vb("go", url=vb.site.url + "/order")["title"] == "shop" and vb.site.posts == sent
    vb("reload")
    assert vb("title")["title"] == "shop" and vb.site.posts == sent


@pytest.mark.parametrize("rule", [{"pattern": "**/*", "mode": "passthrough"}, {"pattern": "**/*.png", "mode": "abort"}])
def test_nor_with_a_route_rule(vb, rule):
    vb("route_add", **rule)
    try:
        vb.go("/order")
        vb("click", target="#buy")
        _refused(vb, vb.site)
        vb.go("/two")
        vb("reload")
        assert vb("title")["title"] == "two"
    finally:
        vb("route_clear")


def _with_a_worker(vb, path):
    vb.go("/worked/plain")
    assert vb("wait_fn", expr="!!navigator.serviceWorker.controller")
    vb.go(path)


@pytest.mark.parametrize("rule", [False, True])
def test_nor_by_the_sites_service_worker(vb, rule):
    _with_a_worker(vb, "/worked/order")
    if rule:
        vb("route_add", pattern="**/*.png", mode="abort")
    try:
        vb("click", target="#buy")
        assert vb("title")["title"] == "ordered"
        _refused(vb, vb.site)
        # The page's own reload is its own business, and the worker sends it.
        sent = vb.site.posts
        vb.js("void setTimeout(() => location.reload(), 50)")
        end = time.monotonic() + 5
        while vb.site.posts == sent and time.monotonic() < end:
            time.sleep(0.05)
        assert vb.site.posts == sent + 1
    finally:
        vb("route_clear")


def test_nor_by_a_worker_that_does_not_control_the_page(vb):
    def at(cmd, **args):        # without the worker of the other tests
        return vb.daemon.call(cmd, args, session="fresh")
    at("start", headless=True)
    try:
        at("go", url=vb.site.url + "/later/order")
        at("click", target="#buy")
        assert at("wait_fn", expr="navigator.serviceWorker.getRegistration().then(r => !!(r && r.active))")
        assert at("eval", expr="!!navigator.serviceWorker.controller")["value"] is False
        _refused(at, vb.site)
    finally:
        at("session_close", name="fresh")


def test_a_question_before_a_page_with_a_worker_is_left(vb):
    """The page's script hears of it twice then. The answer mentions no question that vb has said yes to."""
    _with_a_worker(vb, "/worked/asks")
    vb("click", target="#b")
    out = vb("reload")
    assert "page_events" not in out and vb.site.count("/worked/asks") == 1
    assert vb.site.wait_for("/asked", 2) and vb.site.count("/asked") == 2
    # With a no the tab stays, after one question.
    vb.site.hits.clear()
    vb("dialog_policy", action="dismiss")
    try:
        vb("click", target="#b")
        began = time.monotonic()
        with pytest.raises(Exception) as error:
            vb("reload")
        print(time.monotonic() - began, error.value)
        assert vb.site.count("/worked/asks") == 0 and vb.site.count("/asked") == 1
    finally:
        vb("dialog_policy", action="accept")


def test_a_slow_page_with_a_worker_has_its_whole_limit(vb):
    _with_a_worker(vb, "/worked/slow")
    SLOW["s"] = 27
    try:
        began = time.monotonic()
        assert vb("reload")["url"].endswith("/worked/slow") and time.monotonic() - began > 27
    finally:
        SLOW["s"] = 0


def test_a_page_with_a_service_worker_is_loaded_by_that(vb):
    _with_a_worker(vb, "/worked/plain")
    vb("reload")
    assert vb.site.count("/worked/plain") == 1
    assert vb("eval", expr="!!navigator.serviceWorker.controller")["value"] is True


def test_nor_from_the_error_page_after_back(vb):
    def order(request):
        if request.command == "POST":
            return request.answer(f"<title>ordered</title>{WORDS}", Cache_Control="no-store")
        _order(request)
    PAGES["/order"] = order
    try:
        vb.go("/order")
        vb("click", target="#buy")
        vb("go", url=vb.site.url + "/two")
        sent = vb.site.posts
        assert "`reload`" not in vb.error("back")
        assert "answer to a form" in vb.error("reload")
        assert vb.site.posts == sent
    finally:
        PAGES["/order"] = _order


def test_iframes_with_the_answer_to_a_form_are_loaded_anew(vb):
    """Chrome opens them with the address in the page, and sends nothing."""
    vb.go("/shops")
    for name in ("same", "cross"):
        vb("frame", name=name)
        vb("click", target="#buy")
        assert vb("wait_selector", selector="text=Thank you")
        vb("frame")
    sent = vb.site.posts
    vb("reload")
    for name in ("same", "cross"):
        vb("frame", name=name)
        assert vb("wait_selector", selector="#buy")
        vb("frame")
    assert vb.site.posts == sent


def test_what_a_page_sends_by_itself_goes_out(vb):
    """And nothing stays held afterwards."""
    vb.go("/sends-itself")
    assert vb("wait_url", pattern="**/order")
    assert "answer to a form" in vb.error("reload")
    sent = vb.site.posts
    vb.js("void setTimeout(() => location.reload(), 50)")
    assert vb.site.wait_for("/order", 2, limit=5) and vb.site.posts == sent + 1


def test_an_iframe_that_loads_itself_again_is_left_alone(vb):
    """It asks for the state of a payment, for example."""
    vb.go("/slow-polls")
    vb.site.hits.clear()
    line = vb.request("reload")
    time.sleep(0.9)
    asked = vb.site.count("/status")
    line.recv(1 << 16)
    assert asked > 5
    vb.go("/two")


def test_no_iframe_is_lost(vb):
    vb.go("/many")
    vb("reload")
    assert vb("wait_fn", expr="document.title === '60 there'", timeout_ms=15000)


def test_a_page_that_asks_before_it_is_left(vb):
    vb.go("/asks")
    vb("click", target="#b")
    vb("reload")
    assert vb.site.count("/asks") == 1


def test_a_form_behind_a_proxy_with_a_login(vb):
    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PostProxy)
    proxy.site_port, proxy.asked = int(vb.site.url.rpartition(":")[2]), 0
    threading.Thread(target=proxy.serve_forever, daemon=True).start()

    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="behind")
    try:
        at("proxy_set", url=f"http://{USER}:{PASSWORD}@127.0.0.1:{proxy.server_port}")
        at("start", headless=True)
        at("go", url="http://shop.test/order")
        at("click", target="#buy")
        assert at("title")["title"] == "ordered"
        _refused(at, vb.site)
        at("go", url="http://shop.test/two")
        at("reload")
        assert at("title")["title"] == "two" and proxy.asked
    finally:
        at("session_close", name="behind")
        proxy.shutdown()
        proxy.server_close()


class _PostProxy(_Proxy):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Proxy-Authorization") is None:
            return self.do_GET()        # asks for the login
        up = http.client.HTTPConnection("127.0.0.1", self.server.site_port, timeout=10)
        up.request("POST", "/" + self.path.split("/", 3)[3], body=b"")
        r = up.getresponse()
        self.answer(r.status, r.read(), Content_Type="text/html")


def test_files_stay_guarded(vb, tmp_path):
    (tmp_path / "id_rsa").write_text("a key")
    (tmp_path / "page.html").write_text(f"<title>file</title><iframe name=key src=id_rsa></iframe>{WORDS}")
    vb("go", url=(tmp_path / "page.html").as_uri())
    vb("reload")
    assert vb("title")["title"] == "file"
    assert "a key" not in vb("map")["text"]
    vb("frame", name="key")
    assert "a key" not in vb("text")["text"]
    vb("frame")


@pytest.mark.skipif(not shutil.which("google-chrome"), reason="starts Chrome by its Linux name")
def test_nor_in_an_attached_chrome(vb):
    def at(cmd, **args):
        return vb.daemon.call(cmd, args, session="mine")
    with own_chrome("about:blank") as (_, address):
        at("attach", cdp_url=address)
        at("go", url=vb.site.url + "/order")
        at("click", target="#buy")
        _refused(at, vb.site)
        at("session_close", name="mine")

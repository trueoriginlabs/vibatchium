"""Until an iframe of another site has been drawn, Chrome gives the mouse to the page around it."""
import asyncio
import time

import pytest

from vibatchium.daemon import reach
from tests.local_site import Site, Vb

# Much work for the first picture, so that the button can be found long before it can be reached.
_SLOW = "<div style='position:absolute;top:400px;left:0;width:700px;height:300px;overflow:hidden'>" + "".join(
    f"<div style='position:absolute;left:{i % 60 * 10}px;top:{i % 30 * 8}px;width:190px;height:140px;"
    f"filter:blur({20 + i % 9}px);background:conic-gradient(red,blue,lime {i % 90}deg,#fff)'></div>" for i in range(1000)) + "</div>"
_DID = "fetch('/did', {method: 'POST'})"
_KEEPS_IT = """<script>for (const k of ['pointermove', 'mousemove'])
  addEventListener(k, e => e.stopImmediatePropagation(), true)</script>"""
_EVENTS = {"dblclick": "dblclick", "check": "change", "uncheck": "change", "hover": "mouseenter"}


def _box(did):
    return (f"<input type=checkbox id=buy style='margin:0;width:90px;height:60px' {'checked' if did == 'uncheck' else ''}>"
            f"<script>document.getElementById('buy').addEventListener('{_EVENTS.get(did, 'click')}', () => {_DID})</script>")


# As soon as the mouse is on "Buy", "Pay" is over it.
_PAY = f"""<button id=buy style='position:fixed;inset:0;width:100%' onclick="{_DID}">Buy</button>
  <button id=pay hidden style='position:fixed;inset:0;width:100%' onclick="fetch('/pay')">Pay</button>
  <script>buy.addEventListener('mouseenter', () => requestAnimationFrame(() => {{ pay.hidden = false }}))</script>"""
_INSIDE = {
    "pay": _PAY, "paybox": _PAY.replace("<button id=buy", "<input type=checkbox id=buy").replace(">Buy</button>", ">"),
    "keeps": _KEEPS_IT + _box("click"), "two": "<button>a</button><button>b</button>",
    "banner": f"<div role=dialog style='position:fixed;top:0'>We use cookies <button onclick=\"{_DID}\">Reject all</button></div>",
    "select": f"""<button id=buy role=combobox onclick="list.hidden = false">State</button>
      <div id=list role=listbox hidden><div role=option onclick="{_DID}">Texas</div></div>"""}


def _page(handler):
    """/p?SPEED/IFRAMES/WHAT. Each iframe is `other` or `same`: its site, seen from the page around it."""
    speed, frames, what = handler.path.partition("?")[2].split("/")
    first, _, rest = frames.partition(",")
    here = f"http://{handler.headers['Host']}"
    there = here if first == "same" else here.replace("127.0.0.1", "?").replace("localhost", "127.0.0.1").replace("?", "localhost")
    html = (f"<iframe name={'between' if rest else 'deep'} src='{there}/p?drawn/{rest}/{what}' "
            f"style='border:5px solid;width:300px;height:200px'></iframe>" if first else _INSIDE.get(what) or _box(what))
    handler.answer(f"<body style='margin:0'>{html}{_SLOW if speed == 'slow' else ''}")


@pytest.fixture(scope="module")
def vb():
    global _site
    _site = Site({"/p": _page, "/did": "ok", "/pay": "ok"})
    vb = Vb(_site)
    yield vb
    vb.close()


def _until(true, limit_s=5):
    end = time.monotonic() + limit_s
    while not true() and time.monotonic() < end:
        time.sleep(0.01)


def _open(vb, page, target="#buy"):
    """Until the button can be found, and on a page that isn't slow, until it is drawn."""
    vb("frame")
    vb("go", url=f"{_site.url}/p?{page}", wait_for_render=False)

    def there():
        try:
            return vb("frame", name="deep") and vb("count", target=target)["count"]
        except Exception:
            return False
    _until(there)
    if page.startswith("drawn"):
        time.sleep(0.7)
    _site.posts = 0


def _once():
    _until(lambda: _site.posts)
    time.sleep(0.1)
    return _site.posts == 1


def _timed(call, *args, **kw):
    began = time.monotonic()
    call(*args, **kw)
    return time.monotonic() - began


# ─── not drawn yet ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("did", ["click", "dblclick", "check", "uncheck", "hover"])
def test_it_is_done_once(vb, did):
    _open(vb, f"slow/other/{did}")
    vb(did, target="#buy")
    assert _once()


@pytest.mark.parametrize("frames", ["other,other", "other,same", "same,other"])
def test_in_an_iframe_in_an_iframe(vb, frames):
    _open(vb, f"slow/{frames}/click")
    vb("click", target="#buy")
    assert _once()


@pytest.mark.parametrize("frames, humanize", [("other", "humanize_off"), ("other", "humanize_on"), ("other,other", "humanize_off"),
                                              ("same,other", "humanize_off")])
def test_a_click_at_a_point(vb, frames, humanize):
    _open(vb, f"slow/{frames}/click")
    vb(humanize)
    vb("mouse", action="click", x=40, y=30)
    vb("humanize_off")
    assert _once()


def test_a_press_after_a_move(vb):
    _open(vb, "slow/other/click")
    for action in ("move", "down", "up"):
        vb("mouse", action=action, x=40, y=30)
    assert _once()


def test_a_banner(vb):
    _open(vb, "slow/other/banner", "button")
    vb("frame")
    assert vb("dismiss_banners")["clicked"]
    assert _once()


def test_a_dropdown_that_the_page_made(vb):
    _open(vb, "slow/other/select")
    assert vb("select", target="#buy", label="Texas")["selected"] == ["Texas"]
    assert _once()


# ─── drawn: nothing is in the way, and nothing waits ───────────────────────
@pytest.mark.parametrize("frames", ["other", "same", "other,other", "other,same", "same,other"])
def test_drawn_ones_are_clicked_at_once(vb, frames):
    _open(vb, f"drawn/{frames}/click")
    assert _timed(vb, "mouse", action="move", x=41, y=30) < 1
    assert _timed(vb, "mouse", action="click", x=40, y=30) < 1 and _once()
    _site.posts = 0
    assert _timed(vb, "click", target="#buy") < 2 and _once()


def test_a_frame_that_keeps_the_moves_from_us(vb):
    _open(vb, "drawn/other/keeps")
    assert _timed(vb, "click", target="#buy") < 2 and _once()
    _site.posts = 0
    assert _timed(vb, "mouse", action="click", x=40, y=30) < 1 and _once()


def test_the_border_of_an_iframe(vb):
    _open(vb, "drawn/other/click")
    for action in ("move", "click"):
        assert _timed(vb, "mouse", action=action, x=2, y=30) < 1


def test_hover_on_several(vb):
    _open(vb, "drawn/other/two", "button")
    error = vb.error("hover", target="css=button")
    assert "strict mode violation" in error and "evaluate" not in error.lower(), error


# ─── what the target notices before the click ──────────────────────────────
_RESTLESS = f"""<style>@keyframes p {{50% {{transform: scale(1.05)}}}} .r:hover {{animation: p .6s infinite}} body {{margin: 0}}</style>
  <div style='padding:40px'><button id=buy class=r onclick="{_DID}">Buy</button></div>"""
_NOTES = """<script>addEventListener('DOMContentLoaded', () => { const seen = [];
  for (const k of ['mouseenter', 'mousedown'])
    document.getElementById('buy').addEventListener(k, () => { seen.push(k); document.body.dataset.seen = seen; }); })</script>"""
_AROUND = {
    "plain": "{}", "nested": "{}",
    # Its corners can't be reached: they are cut off, under something else, or outside of the window.
    "clipped": "<div style='width:120px;height:80px;overflow:hidden;position:relative'><div style='position:absolute;left:-20px;top:-20px'>{}</div></div>",
    "covered": "{}<div style='position:absolute;left:0;top:0;width:310px;height:30px;background:#eee'></div>"
               "<div style='position:absolute;left:0;top:100px;width:310px;height:120px;background:#eee'></div>",
    "over": "{}<div style='position:absolute;left:0;top:0;width:310px;height:210px;background:#eee'></div>",
    "outside": "<div style='position:absolute;left:-25px;top:-25px'>{}</div>", "below": "<div style='height:3000px'></div>{}"}


@pytest.fixture(scope="module")
def shapes():
    def outer(ask):
        name = ask.path.partition("?")[2]
        there = f"http://{ask.headers['Host']}".replace("127.0.0.1", "localhost")
        inside = {"nested": "/between", "full": "/full", "menu": "/menu", "more": "/more", "off": "/off", "over": "/full"}.get(name, "/in")
        ask.answer("<body style='margin:0'>" + _AROUND.get(name, "{}").format(
            f"<iframe name=one src='{there}{inside}' style='border:0;width:300px;height:200px'></iframe>"))
    site = Site({
        "/out": outer, "/did": "ok", "/in": _NOTES + _RESTLESS,
        "/between": lambda ask: ask.answer(
            f"<body style='margin:0'><iframe name=two src='http://127.0.0.1:{ask.headers['Host'].split(':')[1]}/in' "
            "style='border:0;width:250px;height:150px'></iframe>"),
        "/full": _RESTLESS.replace("<button id=buy", "<button id=buy style='position:fixed;inset:0;width:100%'"),
        "/off": f"""<button id=buy style='position:fixed;inset:0;width:100%' onmouseenter="this.disabled = true;
          setTimeout(() => {{ this.disabled = false }}, 700)" onclick="{_DID}">Buy</button>""",
        "/more": _RESTLESS + f"""<input type=checkbox id=box class=r onchange="{_DID}">
          <div id=own class=r role=combobox tabindex=0 style='width:90px' onclick="list.hidden = false">Choose</div>
          <div id=list role=listbox hidden><div role=option onclick="own.textContent = 'Red'; {_DID}">Red</div></div>
          <div id=cookie-banner class=cookie-consent>We use cookies <button class=r onclick="{_DID}">Accept all</button></div>""",
        "/menu": f"""<style>#list {{display: none}} #menu:hover #list {{display: block}}</style>
          <div style='padding:40px'><div id=menu>Menu<div id=list><button id=buy onclick="{_DID}">Item</button></div></div></div>"""})
    vb = Vb(site)

    def show(name, frame="one"):
        vb("frame")
        vb("go", url=f"{site.url}/out?{name}")
        vb("mouse", action="move", x=700, y=500)
        vb("frame", name=frame)
        time.sleep(0.6)
        site.posts = 0
        return vb
    yield show, site
    vb.close()
    site.close()


@pytest.mark.parametrize("speed", ["drawn", "slow"])
@pytest.mark.parametrize("verb,page", [("click", "pay"), ("dblclick", "pay"), ("check", "paybox")])
def test_nothing_else_is_pressed_if_it_comes_over_the_target(vb, speed, verb, page):
    _open(vb, f"{speed}/other/{page}")
    _site.hits.clear()
    error = vb.error(verb, target="#buy", timeout_ms=6000)
    time.sleep(0.3)
    assert "/pay" not in _site.hits and not _site.posts, (error, _site.hits)
    assert "covering" in error or "sits over it" in error, error


def test_a_target_that_fills_its_iframe_and_never_holds_still(shapes):
    show, site = shapes
    vb = show("full")
    assert "kept moving" in vb.error("click", target="#buy", timeout_ms=1500)
    time.sleep(0.2)
    assert not site.posts


@pytest.mark.parametrize("name", ["plain", "nested", "clipped", "covered", "outside", "below"])
def test_a_button_that_moves_while_the_mouse_is_on_it(shapes, name):
    show, site = shapes
    vb = show(name, "two" if name == "nested" else "one")
    assert _timed(vb, "click", target="#buy", timeout_ms=5000) < 2
    _until(lambda: site.posts)
    time.sleep(0.1)
    assert site.posts == 1


@pytest.mark.parametrize("name", ["plain", "nested", "clipped", "covered", "outside", "below"])
def test_the_mouse_comes_to_the_target_once(shapes, name):
    show, site = shapes
    vb = show(name, "two" if name == "nested" else "one")
    vb("click", target="#buy", timeout_ms=5000)
    _until(lambda: site.posts)
    assert vb("attr", target="body", name="data-seen")["value"] == "mouseenter,mousedown"


@pytest.mark.parametrize("verb,args", [
    ("dblclick", {"target": "#buy"}), ("check", {"target": "#box"}), ("select", {"target": "#own", "label": "Red"}),
    ("dismiss_banners", {})])
def test_the_other_verbs_on_a_restless_target(shapes, verb, args):
    show, site = shapes
    vb = show("more")
    said = vb(verb, **args)
    _until(lambda: site.posts)
    assert site.posts == (2 if verb == "dblclick" else 1), said


def test_a_button_that_the_mouse_disables_for_a_while(shapes):
    show, site = shapes
    vb = show("off")
    vb("click", target="#buy", timeout_ms=5000)
    _until(lambda: site.posts)
    time.sleep(0.1)
    assert site.posts == 1


def test_a_button_that_fills_an_iframe_under_something_else(shapes):
    show, site = shapes
    vb = show("over")
    assert "is covering" in vb.error("click", target="#buy", timeout_ms=1500)
    time.sleep(0.2)
    assert not site.posts


def test_a_menu_that_is_open_stays_open(shapes):
    show, site = shapes
    vb = show("menu")
    vb("hover", target="#menu")
    vb("click", target="#buy", timeout_ms=5000)
    _until(lambda: site.posts)
    assert site.posts == 1


# ─── the rule itself ───────────────────────────────────────────────────────
class _Frame:
    """Hears `counts`, one after the other, and then the last one for ever."""

    def __init__(self, *counts):
        self.counts, self.child_frames, self.listening = list(counts), [1], 0

    async def evaluate_handle(self, _js):
        self.listening += 1
        return self

    async def evaluate(self, _js):
        self.listening -= 1
        return self.counts.pop(0) if len(self.counts) > 1 else self.counts[0]


class _Page:
    def __init__(self, *frames):
        self.frames = frames


def _reached(page, limit_s=0.3, own=None, move=None):
    moves = []

    async def one():
        moves.append(1)
        if move:
            move()
    return asyncio.run(reach.reached(page, one, "click", time.monotonic() + limit_s, own)), len(moves)


def test_only_proof_holds_a_click_back():
    assert _reached(_Page(_Frame(1), _Frame(0)))[0] is False
    assert _reached(_Page(_Frame(0), _Frame(1)))[0] is False        # also further in
    assert _reached(_Page(_Frame(1, 1, 0))) == (True, 4)
    assert _reached(_Page(_Frame(0)), own=_Frame(0)) == (True, 2)       # nobody heard it
    assert _reached(_Page(_Frame(0)), own=_Frame(1)) == (True, 1)
    assert _reached(_Page()) == (True, 2)


def test_it_stops_listening_when_the_target_is_covered():
    frame, own = _Frame(0), _Frame(0)

    def covered():
        raise ValueError
    with pytest.raises(ValueError):
        _reached(_Page(frame), own=own, move=covered)
    assert frame.listening == own.listening == 0


def test_the_error_says_that_nothing_was_done():
    class Button(_Frame):
        async def hover(self, timeout):
            pass
    with pytest.raises(TimeoutError, match="click timed out after 200ms: nothing was done"):
        asyncio.run(reach.reach(_Page(_Frame(1), _Frame(0)), Button(0), "click", 200, across=True))


def test_a_page_that_hangs_does_not_outlast_the_limit(vb):
    _open(vb, "drawn/same/hover")
    vb("eval", expr="void setTimeout(() => { const t = Date.now(); while (Date.now() - t < 15000); }, 200)")
    time.sleep(0.6)
    began = time.monotonic()
    assert "Timeout" in vb.error("hover", target="#buy", timeout_ms=1500)
    assert time.monotonic() - began < 8


def test_the_look_before_a_click_has_a_limit():
    async def never(*_a, **_k):
        await asyncio.sleep(60)
    page = type("Page", (), {"frames": [1, 2]})
    with pytest.raises(TimeoutError, match="select"):
        asyncio.run(asyncio.wait_for(reach.reach(page, type("Loc", (), {"evaluate": never}), "select", 200), 5))

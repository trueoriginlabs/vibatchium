"""0.25.0: `type` and `press` reach the element that was named, or say what has the keyboard."""
from __future__ import annotations

import time

import pytest

from .local_site import WORDS, Site, Vb

SHADOW = """<script>
customElements.define('x-%(mode)s', class extends HTMLElement { constructor() { super();
  this.r = this.attachShadow({mode: '%(mode)s', delegatesFocus: %(delegates)s});
  this.r.innerHTML = '<div id=box%(mode)s><input id=in%(mode)s></div>'; window.r%(mode)s = this.r } });
</script><x-%(mode)s id=host%(mode)s></x-%(mode)s>"""
PAGES = {
    "/pay": f"""<title>pay</title><form action=/paid><label id=l>Note</label><div id=plain>plain</div>
<input id=amount name=amount value=100><input id=ro readonly value=fixed><textarea id=rot readonly>fixed</textarea>
<input id=dis disabled value=off><input id=hid style="display:none"><label id=lab for=name>Name</label><input id=name name=name>
<div id=wrap><input id=inner></div><label id=wl><span id=sp>Wrapped</span><input id=w></label>
<label id=dl><span id=dsp>Off</span><input id=dw disabled></label>
<button id={"x" * 300} type=button disabled class=long>Pay</button></form>
<div id=ed contenteditable><p id=para>text</p></div><div id=tab tabindex=0>box</div>{WORDS}<script>amount.focus()</script>""",
    "/shadow": "<title>shadow</title><input id=amount value=100>" + SHADOW % {"mode": "open", "delegates": "true"}
               + SHADOW % {"mode": "closed", "delegates": "true"} + WORDS + "<script>amount.focus()</script>",
    "/frames": f"<title>frames</title><input id=amount value=100><iframe id=f name=f src=/in></iframe>{WORDS}<script>amount.focus()</script>",
    "/thief": f"""<title>thief</title><input id=amount value=100><iframe name=f src=/in></iframe>{WORDS}
<script>amount.focus();amount.addEventListener('blur',()=>amount.focus())</script>""",
    "/in": "<input id=deep><input id=deep2>",
    "/play": f"<title>play</title>{WORDS}<p id=o></p><script>addEventListener('keydown',e=>o.textContent+=e.key)</script>",
    "/late": "<title>late</title><input id=amount value=100>" + WORDS + """<script>amount.focus();
setTimeout(()=>{const i=document.createElement('input');i.id='late';document.body.append(i)},1500)</script>""",
    "/moves": f"""<title>moves</title><input id=amount value=100><input id=from>{WORDS}
<script>document.querySelector('#from').addEventListener('focus',()=>amount.focus())</script>""",
}
STATE = """[amount.value, document.querySelector('#name').value, inner.value, w.value, ed.innerText.trim()].join('|')"""
CLEAN = "100||||text"


@pytest.fixture(scope="module", params=[False, True], ids=["", "humanize"])
def vb(request):
    site = Site(PAGES)
    vb = Vb(site)
    if request.param:
        vb("humanize_on")
    yield vb
    vb.close()
    site.close()


@pytest.mark.parametrize("target, names", [
    ("#l", ["<label id=l>", "<input id=amount> has it"]), ("#plain", ["<div id=plain>", "<input id=amount>"]),
    ("#wrap", ["<div id=wrap>"]), ("#dis", ["<input id=dis> is disabled"]), ("#hid", ["<input id=hid>"]),
    ("#ro", ["<input id=ro> is read-only"]), ("#rot", ["<textarea id=rot> is read-only"]),
    ("#para", ["<div id=ed>"]), ("#dsp", ["<span id=dsp>"]), ("body", ["<input id=amount> has it"]), ("html", ["<input id=amount>"])])
def test_type_refuses_what_would_go_elsewhere(vb, target, names):
    vb.go("/pay")
    t0 = time.monotonic()
    said = vb.error("type", target=target, text="7", timeout_ms=4000)
    assert vb.js(STATE) == CLEAN
    assert "nothing was typed" in said and all(n in said for n in names), said
    assert time.monotonic() - t0 < 3


def test_text_inside_an_editor_names_the_editor_also_when_it_has_the_keyboard(vb):
    vb.go("/pay")
    vb("click", target="#para")
    assert "<div id=ed>" in vb.error("type", target="#para", text="7")
    vb("type", target="#ed", text="7")
    assert "7" in vb.js("ed.innerText") and vb.js("amount.value") == "100"


@pytest.mark.parametrize("target, state", [
    ("#name", "100|7|||text"), ("#lab", "100|7|||text"), ("#sp", "100|||7|text"), ("#wl", "100|||7|text"), ("#amount", "7100||||text")])
def test_type_reaches_a_field_and_the_field_of_a_label(vb, target, state):
    vb.go("/pay")
    if target == "#amount":
        vb.js("amount.blur()")
    vb("type", target=target, text="7")
    got = vb.js(STATE)
    assert got == state or target == "#amount" and got == "1007||||text"        # humanize goes on at the end


@pytest.mark.parametrize("target, keys", [("#plain", "Enter"), ("#l", "Enter"), ("#dis", "Enter"), ("#sp + input + button", "Enter")])
def test_press_pays_nothing_from_an_element_without_the_keyboard(vb, target, keys):
    vb.go("/pay")
    said = vb.error("press", target=target, keys=keys, timeout_ms=1500)
    time.sleep(0.3)
    assert vb.site.count("/paid") == 0 and vb("url")["url"].endswith("/pay")
    assert "+" in target or "no key was pressed" in said and "<input id=amount> has it" in said


def test_press_is_fine_on_the_page_itself_and_on_what_can_have_the_keyboard(vb):
    vb.go("/play")
    vb("press", target="body", keys="a")
    vb("press", target="html", keys="b")
    vb("type", target="body", text="cd")            # nothing else has the keyboard
    assert vb.js("o.textContent") == "abcd"
    vb.go("/pay")
    vb("press", target="#tab", keys="a")
    vb("press", target="#ro", keys="a")             # read-only is no matter for a key
    assert vb.js(STATE) == CLEAN


@pytest.mark.parametrize("target, where", [
    ("#hostopen", "ropen"), ("#boxopen", None), ("#inopen", "ropen"), ("#hostclosed", "rclosed"), ("#inclosed", "rclosed")])
def test_web_components(vb, target, where):
    vb.go("/shadow")
    value = "document.querySelector('#host%s').shadowRoot"
    if where is None:
        assert "nothing was typed" in vb.error("type", target=target, text="7")
        vb("click", target="#inopen")
        where = "ropen"
    vb("type", target=target, text="7")
    if where == "ropen":
        assert vb.js((value % "open") + ".querySelector('input').value") == "7"
    else:
        assert vb("value", target="#inclosed")["value"] == "7"
    assert vb.js("amount.value") == "100"


def test_fields_in_a_frame(vb):
    vb.go("/frames")
    vb("frame", name="f")
    vb("type", target="#deep", text="7")
    vb("type", target="#deep2", text="8")
    assert [vb("value", target=t)["value"] for t in ("#deep", "#deep2")] == ["7", "8"]
    vb("frame")
    vb("type", target="#f", text="9")               # the frame itself: its field has the keyboard
    vb("press", target="#f", keys="0")
    vb("frame", name="f")
    assert vb("value", target="#deep2")["value"] == "890"
    vb.go("/frames")
    assert "no field in this frame" in vb.error("type", target="#f", text="9")
    vb("frame", name="f")
    assert vb("value", target="#deep")["value"] == ""
    vb("frame")
    assert vb.js("amount.value") == "100"


def test_a_page_that_takes_the_keyboard_back(vb):
    vb.go("/thief")
    vb("frame", name="f")
    said = vb.error("type", target="#deep", text="7")
    vb("frame")
    assert "nothing was typed" in said and vb.js("amount.value") == "100"
    vb.go("/moves")
    assert "<input id=amount> has it" in vb.error("type", target="#from", text="7")
    assert vb.js("amount.value") == "100"


def test_names_from_the_page_stay_short(vb):
    vb.go("/pay")
    said = vb.error("type", target=".long", text="7")
    assert "x" * 30 in said and "x" * 60 not in said


def test_type_waits_for_the_element_by_asking(vb):
    vb.go("/late")
    vb("type", target="#late", text="7", timeout_ms=5000)
    assert vb.js("document.querySelector('#late').value") == "7"
    t0 = time.monotonic()
    said = vb.error("type", target="#never", text="7", timeout_ms=1500)
    assert "1500ms" in said and "nothing on the page matched" in said and "\n" not in said
    assert time.monotonic() - t0 < 2.6
    vb.go("/late")
    vb.and_leave("type", after=0.4, target="#late", text="7")
    time.sleep(2)
    assert vb.js("document.querySelector('#late').value") == ""


def test_two_matches_are_not_guessed(vb):
    vb.go("/frames")
    vb("frame", name="f")
    assert "strict mode" in vb.error("type", target="input", text="7", timeout_ms=3000)
    vb("frame")

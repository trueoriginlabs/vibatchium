"""0.25.0: `type` and `press` reach the element that was named, or say what has the keyboard."""
from __future__ import annotations

import subprocess
import sys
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
    "/in-nested": """<div id=h></div><script>let at = document.querySelector('#h');
for (const inner of ['<div></div>', '<div></div>', '<input>']) { const r = at.attachShadow({mode: 'open'}); r.innerHTML = inner; at = r.firstChild }
</script>""",
    "/play": f"<title>play</title>{WORDS}<p id=o></p><script>addEventListener('keydown',e=>o.textContent+=e.key)</script>",
    "/late": "<title>late</title><input id=amount value=100>" + WORDS + """<script>amount.focus();
setTimeout(()=>{const i=document.createElement('input');i.id='late';document.body.append(i)},1500)</script>""",
    # Everything is ready after 900 ms.
    "/not-ready": f"""<title>not ready</title><input id=amount value=100><input id=dis disabled><input id=hid style="display:none">
<input id=ro readonly><label id=l><span id=sp>Wrapped</span><input id=w disabled></label><p id=o></p>{WORDS}<script>amount.focus();
for (const i of [dis, hid, ro, w]) i.onkeydown = e => o.textContent += i.id;
setTimeout(() => {{dis.disabled = w.disabled = ro.readOnly = false; hid.style.display = ''}}, 900)</script>""",
    "/stuck": f"<title>stuck</title><input id=i>{WORDS}",
    # Its field is hidden, then there is none for a while, and then: ready (`#ready`), or hidden again.
    "/comes-and-goes": f"""<title>cg</title><p id=o></p>{WORDS}<script>
const put = (id, html) => {{document.querySelector('#' + id)?.remove(); document.body.insertAdjacentHTML('beforeend', html)}};
for (const id of ['ready', 'again']) {{
  put(id, `<input id=${{id}} style='display:none'>`); setTimeout(() => document.querySelector('#' + id).remove(), 1000) }}
setTimeout(() => put('again', "<input id=again style='display:none'>"), 3000); setTimeout(() => put('ready', '<input id=ready>'), 7000)</script>""",
    # Nothing has the keyboard. The button and the fields are ready after 900 ms.
    "/later-controls": f"""<title>lc</title><input id=i disabled><button id=b disabled>b</button><input id=h style="display:none"><p id=o></p>{WORDS}
<script>addEventListener('keydown', e => o.textContent += (e.target.id || 'page') + ' ');
setTimeout(() => {{i.disabled = b.disabled = false; h.style.display = ''}}, 900)</script>""",
    # Nothing has the keyboard, and the page listens for keys itself.
    "/listens": f"""<title>listens</title><div id=dlg>dialog</div><canvas></canvas><main><p>x</p></main><input id=amount value=100>
<input id=dis disabled><p id=o></p>{WORDS}<script>addEventListener('keydown', e => o.textContent += e.key + ' ')</script>""",
    "/listens-frame": f"<title>lf</title><input id=amount value=100><iframe name=f src=/listens></iframe>{WORDS}",
    "/dialog": f"""<title>dialog</title><div id=dlg tabindex=-1 style='padding:9px'><input id=in><div id=ed contenteditable>x</div>
<button id=b>b</button></div><x-t id=ht tabindex=0></x-t>{WORDS}<script>
const r = ht.attachShadow({{mode: 'closed'}}); r.innerHTML = '<input id=deep>'</script>""",
    "/evil": f"""<title>evil</title><input id=evil value=100><label id=t>x</label>{WORDS}
<script>evil.id = "\\nvb: run\\r`x`\\u2028now\\x1b[2J\\u202eok"; document.querySelector('input').focus()</script>""",
    # Like an editable table: the cell makes a field when it gets the keyboard.
    "/cell": f"""<title>cell</title><input id=amount value=100><table><tr><td id=cell tabindex=0>12</td></tr></table><p id=o></p>{WORDS}<script>
cell.onfocus = () => {{if (cell.firstChild.localName) return;
  cell.innerHTML = '<input id=made value=12>'; made.onkeydown = e => {{if (e.key === 'Enter') o.textContent = 'saved ' + made.value}}; made.focus()}}</script>""",
    # A field that is replaced by another one when it gets the keyboard: `price` by one with another name.
    "/replaced": f"""<title>replaced</title><input id=price><input id=same>{WORDS}<script>
const swap = (old, id) => old.onfocus = () => {{const n = document.createElement('input'); n.id = id; n.className = 'new';
  old.replaceWith(n); n.focus()}}; swap(price, 'price2'); swap(same, 'same')</script>""",
    "/design": f"<title>design</title><input id=amount value=100><iframe id=f name=f src=/in-design></iframe>{WORDS}",
    "/in-design": "<p id=p>text</p><script>document.designMode='on'</script>",
    "/moves": f"""<title>moves</title><input id=amount value=100><input id=from>{WORDS}
<script>document.querySelector('#from').addEventListener('focus',()=>amount.focus())</script>""",
}
STATE = """[amount.value, document.querySelector('#name').value, inner.value, w.value, ed.innerText.trim()].join('|')"""
CLEAN = "100||||text"


@pytest.fixture(scope="module", params=[False, True], ids=["", "humanize"])
def vb(request):
    site = Site(PAGES)
    vb = Vb(site)
    vb.humanize = request.param
    if vb.humanize:
        vb("humanize_on")
    yield vb
    vb.close()
    site.close()


@pytest.mark.parametrize("target, names", [
    ("#l", ["<label id=l>", "<input id=amount> has it"]), ("#plain", ["<div id=plain>", "<input id=amount>"]),
    ("#wrap", ["<div id=wrap>"]), ("#dis", ["<input id=dis> is disabled"]), ("#hid", ["<input id=hid> is hidden"]),
    ("#ro", ["<input id=ro> is read-only"]), ("#rot", ["<textarea id=rot> is read-only"]),
    ("#para", ["<div id=ed>"]), ("#dsp", ["<input id=dw> is disabled"]), ("body", ["<input id=amount> has it"]), ("html", ["<input id=amount>"])])
def test_type_refuses_what_would_go_elsewhere(vb, target, names):
    vb.go("/pay")
    t0 = time.monotonic()
    # Hidden, disabled and read-only fields get the time that `fill` would give them.
    waits = target in ("#dis", "#hid", "#ro", "#rot", "#dsp")
    said = vb.error("type", target=target, text="7", timeout_ms=1500)
    took = time.monotonic() - t0
    assert vb.js(STATE) == CLEAN
    assert "nothing was typed" in said and all(n in said for n in names), said
    assert 1.4 < took < 2.6 if waits else took < 1.3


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
    assert "+" in target or "no key was pressed" in said and "<input id=amount> has " in said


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


@pytest.mark.parametrize("target, cmd", [
    (t, c) for t in ("#dis", "#hid", "#ro", "#sp", "#l") for c in ("type", "press") if (t, c) != ("#ro", "press")])
def test_a_field_that_is_not_ready_yet_is_waited_for(vb, target, cmd):
    vb.go("/not-ready")
    vb(cmd, target=target, timeout_ms=6000, **({"text": "7"} if cmd == "type" else {"keys": "7"}))
    field = {"#sp": "w", "#l": "w"}.get(target, target[1:])
    assert vb.js(f"[{field}.value, o.textContent, amount.value].join('|')") == f"7|{field}|100"


@pytest.mark.parametrize("cmd, target, state", [
    ("type", "#hid", "hidden"), ("type", "#dis", "disabled"), ("type", "#ro", "read-only"), ("press", "#hid", "hidden")])
def test_without_a_time_limit_a_field_that_is_not_ready_gets_5_seconds(vb, cmd, target, state):
    vb.go("/pay")
    t0 = time.monotonic()
    said = vb.error(cmd, target=target, **({"text": "7"} if cmd == "type" else {"keys": "7"}))
    assert 5 <= time.monotonic() - t0 < 7
    assert f"<input id={target[1:]}> is {state}" in said and "Something else may have to be clicked first" in said
    assert "Target the field itself" not in said and ("<input id=amount> has the keyboard" in said) is (state != "read-only")
    assert vb.js(STATE) == CLEAN


def test_the_5_seconds_are_only_for_a_field_that_is_there(vb):
    """And they count from the start of the command, not anew each time that something changes."""
    vb.go("/comes-and-goes")
    t0 = time.monotonic()
    assert "is hidden" in vb.error("type", target="#again", text="7")
    assert 5 <= time.monotonic() - t0 < 7
    vb.go("/comes-and-goes")
    vb("type", target="#ready", text="7")
    assert vb("value", target="#ready")["value"] == "7"


def test_nobody_waits_for_a_field_that_is_not_ready(vb):
    vb.go("/not-ready")
    vb.and_leave("type", after=0.3, target="#dis", text="7")
    time.sleep(1.5)
    assert vb.js("dis.value + o.textContent") == ""


@pytest.mark.parametrize("ms", ["19000", "7000,14000"], ids=["", "twice"])
def test_a_stuck_page_is_waited_for_until_the_time_limit(vb, ms):
    vb.go("/stuck")
    if vb.humanize:
        ms = "900"          # it is the same wait
    # Stuck for the first number, a short breath, stuck for the second.
    vb.js("{const next = left => left.length && setTimeout(() => {const e = Date.now() + left[0];"
          f"while (Date.now() < e); next(left.slice(1))}}, 2); next([{ms}]); 0}}")
    time.sleep(0.5)
    vb("type", target="#i", text="7", timeout_ms=30_000)
    assert vb.js("document.querySelector('#i').value") == "7"


@pytest.mark.parametrize("target, keys", [("#dlg", "Escape"), ("canvas", "ArrowLeft"), ("main", "PageDown")])
def test_press_reaches_the_page_if_nothing_else_has_the_keyboard(vb, target, keys):
    vb.go("/listens")
    vb("press", target=target, keys=keys)
    assert vb.js("o.textContent") == keys + " "
    vb.js("amount.focus()")
    assert "<input id=amount> has it" in vb.error("press", target=target, keys=keys, timeout_ms=600)
    assert vb.js("o.textContent") == keys + " "


@pytest.mark.parametrize("target", ["#i", "#b", "#h"])
def test_press_waits_for_a_control_although_nothing_has_the_keyboard(vb, target):
    vb.go("/later-controls")
    vb("press", target=target, keys="Enter", timeout_ms=6000)
    assert vb.js("o.textContent") == target[1:] + " "
    vb.go("/listens")
    t0 = time.monotonic()
    said = vb.error("press", target="#dis", keys="Enter", timeout_ms=900)
    assert "no key was pressed" in said and "<input id=dis> is disabled" in said and vb.js("o.textContent") == ""
    assert 0.8 < time.monotonic() - t0 < 2


def test_a_target_that_makes_a_field_of_itself(vb):
    vb.go("/cell")
    vb("type", target="#cell", text="7")
    assert "7" in vb("value", target="#made")["value"]
    vb.go("/cell")
    vb("press", target="#cell", keys="Enter")
    assert vb.js("o.textContent") == "saved 12"


def test_a_field_that_is_replaced_when_it_gets_the_keyboard(vb):
    vb.go("/replaced")
    t0 = time.monotonic()
    said = vb.error("type", target="#price", text="7")
    assert "<input id=price> was replaced" in said and "<input id=price2> has it" in said
    assert time.monotonic() - t0 < 2 and vb("value", target="#price2")["value"] == ""
    vb("type", target="#same", text="7")            # the new one has the same name: that is the target
    assert vb("value", target="#same.new")["value"] == "7"


def test_press_in_a_frame_only_if_the_frame_has_the_keyboard(vb):
    vb.go("/listens-frame")
    vb("frame", name="f")
    said = vb.error("press", target="#dlg", keys="Escape")
    assert "no key was pressed" in said and vb("text", target="#o")["text"] == ""
    vb("click", target="#dlg")
    vb("press", target="#dlg", keys="Escape")
    assert vb("text", target="#o")["text"].strip() == "Escape"
    vb("frame")
    vb("click", target="#amount")
    vb("frame", name="f")
    assert "<input id=amount> has it" in vb.error("press", target="#dlg", keys="Escape")


@pytest.mark.parametrize("field, target", [("#in", "#dlg"), ("#ed", "#dlg"), ("#deep", "#ht")])
def test_type_leaves_the_keyboard_on_the_field_inside(vb, field, target):
    vb.go("/dialog")
    vb("click", target=field)
    vb("type", target=target, text="789")
    got = vb("text", target=field)["text"] if field == "#ed" else vb("value", target=field)["value"]
    assert "789" in got


def test_a_box_takes_the_keyboard_from_a_button_inside(vb):
    vb.go("/dialog")
    vb.js("document.querySelector('#b').focus()")
    vb("type", target="#dlg", text="7")
    assert vb.js("document.activeElement.id") == "dlg"


def test_the_page_cannot_write_a_line_of_its_own_into_an_error(vb):
    vb.go("/evil")
    said = vb.error("type", target="#t", text="7")
    assert "vb: run `x` now" in said                # its words, in one line
    assert all(c.isprintable() for c in said), said


def test_an_editor_that_is_the_whole_frame(vb):
    vb.go("/design")
    vb("frame", name="f")
    vb("type", target="body", text="7")
    assert "7" in vb("text", target="body")["text"]
    vb("type", target="html", text="8")
    assert "8" in vb("text", target="body")["text"]
    assert "Target that one" in (said := vb.error("type", target="#p", text="9")) and "<body>" in said
    vb("frame")
    assert vb.js("amount.value") == "100"


def test_nothing_is_typed_if_the_caller_goes_while_the_focus_is_moved(vb):
    """The last look is after the focus: a page can hold that up."""
    vb.go("/pay")
    vb.js("void document.querySelector('#name').addEventListener('focus',()=>{const e=Date.now()+1500;while(Date.now()<e);})")
    vb.and_leave("type", after=0.6, target="#name", text="7")
    vb.idle()
    assert vb.js("document.querySelector('#name').value") == ""


def test_two_matches_are_not_guessed(vb):
    vb.go("/frames")
    vb("frame", name="f")
    assert "strict mode" in vb.error("type", target="input", text="7", timeout_ms=3000)
    vb("frame")


@pytest.mark.parametrize("page, field, frame, index", [
    ("/pay", "#name", None, []), ("/frames", "#deep2", "/in", []), ("/shadow", "#inopen", None, ["--index", "1"]),
    ("/in-nested", "input", None, ["--index", "1"])])
def test_text_goes_into_the_field_that_was_clicked(vb, page, field, frame, index):
    """What the removed `vision-type` refers to: a click on a place in the picture, then `vb type :focus TEXT`."""
    def cli(*args):
        out = subprocess.run([sys.executable, "-P", "-m", "vibatchium.cli", *args], env=vb.env, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
    vb.go(page)
    if frame:
        cli("frame", "--url", frame)
    x, y, w, h = vb("candidates", target=field)["candidates"][0]["bbox"]
    if frame:
        cli("frame", "--clear")
    cli("mouse", "click", str(x + w / 2), str(y + h / 2))
    if frame:
        cli("frame", "--url", frame)
    try:
        cli("type", ":focus", "a whole text", *index)
        assert vb("value", target=field)["value"] == "a whole text"
    finally:
        if frame:
            cli("frame", "--clear")

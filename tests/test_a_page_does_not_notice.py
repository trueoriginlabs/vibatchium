"""A page can put its own function in the place of `innerText` or `querySelectorAll` and count who
calls it. What vb reads and does runs in a world of its own, where the page can't see it. Here the
page counts everything that vb's and the driver's scripts use, over every command."""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from urllib.parse import unquote

import pytest

from vibatchium import signin
from vibatchium.daemon import read_page
from vibatchium.daemon.registry import current_session_ctx
from vibatchium.daemon.server import Daemon

from tests.local_site import WORDS, Site
from tests.test_lost_tabs import ARGS
from tests.test_right_page_right_element import _in_a_daemon

# `calls()` gives what was called since the last time. `prove()` calls each of them as the page
# itself would, and gives those that weren't counted.
HOOKS = """<script>(() => {
  const {keys, assign, getOwnPropertyDescriptor, defineProperty} = Object, {apply} = Reflect, {stringify} = JSON;
  let seen = {}, on = [];
  const hook = (owner, name) => {
    const d = getOwnPropertyDescriptor(owner, name);
    for (const part of ["value", "get", "set"]) {
      const real = d[part];
      if (typeof real === "function") d[part] = function (...args) { seen[name] = (seen[name] || 0) + 1; return apply(real, this, args); };
    }
    defineProperty(owner, name, d);
    on.push(name);
  };
  const hooks = [
    [HTMLElement.prototype, ["innerText", "outerText", "focus", "click", "hidden", "isContentEditable"]],
    [Node.prototype, ["textContent", "getRootNode", "contains", "ownerDocument", "parentElement", "nodeName", "isConnected"]],
    [Element.prototype, ["getAttribute", "hasAttribute", "setAttribute", "matches", "closest", "getClientRects",
      "getBoundingClientRect", "checkVisibility", "querySelector", "querySelectorAll", "innerHTML", "outerHTML",
      "attributes", "shadowRoot", "tagName", "scrollIntoView", "id"]],
    [Document.prototype, ["querySelector", "querySelectorAll", "getElementById", "elementFromPoint", "elementsFromPoint",
      "activeElement", "hasFocus", "body", "readyState", "createTreeWalker", "createElement", "title", "scripts", "documentElement"]],
    [DocumentFragment.prototype, ["querySelector", "querySelectorAll"]],
    [HTMLInputElement.prototype, ["value", "checked", "labels", "disabled", "type", "select", "setSelectionRange"]],
    [HTMLSelectElement.prototype, ["options", "value"]],
    [EventTarget.prototype, ["addEventListener", "removeEventListener", "dispatchEvent"]],
    [String.prototype, ["trim", "replace", "split", "slice", "toLowerCase", "charCodeAt", "startsWith", "includes", "match"]],
    [Array.prototype, ["map", "filter", "push", "join", "slice", "some", "forEach", "includes", "find"]],
    [Object, ["assign", "keys", "entries", "defineProperty", "getOwnPropertyNames", "getOwnPropertyDescriptor", "getPrototypeOf"]],
    [Array, ["from", "isArray"]], [JSON, ["stringify", "parse"]], [Math, ["round", "abs", "max", "min"]],
    [Date, ["now"]], [Performance.prototype, ["now"]], [RegExp.prototype, ["test", "exec"]],
    [Navigator.prototype, ["userAgent", "userAgentData", "webdriver"]],
    [window, ["getComputedStyle", "setTimeout", "requestAnimationFrame", "innerWidth", "innerHeight", "scrollY",
      "devicePixelRatio", "scrollTo", "scrollBy", "eval"]],
  ];
  window.moves = 0;
  onmousemove = () => { window.moves++; };
  const make = document.createElement.bind(document);
  window.calls = () => { const was = seen; seen = {}; return stringify(was); };
  window.prove = () => {
    seen = {};
    const box = make("div"), field = make("input"), menu = make("select");
    const has = {[0]: box};
    for (const [owner, names] of hooks) for (const name of names) {
      const self = owner === HTMLInputElement.prototype ? field : owner === HTMLSelectElement.prototype ? menu
        : owner === Document.prototype ? document : owner === DocumentFragment.prototype ? new DocumentFragment()
        : owner === String.prototype ? "a" : owner === Array.prototype ? [] : owner === RegExp.prototype ? /a/
        : owner === Navigator.prototype ? navigator : owner === Performance.prototype ? performance
        : owner.constructor && owner === owner.constructor.prototype ? box : owner;
      try { const got = self[name]; if (typeof got === "function") got.call(self, "a", () => {}); } catch (e) {}
    }
    const missed = [];
    for (const name of on) if (!seen[name]) missed[missed.length] = name;
    seen = {};
    return stringify(missed);
  };
  for (const [owner, names] of hooks) for (const name of names) hook(owner, name);
  seen = {};
})()</script>"""

# What the page does by itself on a click is not counted: `style` and `append` have no hook.
FIELDS = """<h1>Form</h1><button id=b>b</button><input id=i placeholder=name><input id=c type=checkbox>
<input id=f type=file><select id=s><option value=1>1</option><option value=2>2</option></select>
<a id=a href="#x">link</a><p id=p>words</p><form id=m><label>Mail <input id=mail required></label><button id=go>Send</button></form>
<button id=pick onclick="this.nextElementSibling.style.display='block'">Pick</button><div role=listbox style="display:none">
<div role=option onclick="this.append('!')">Port North</div><div role=option>Port South</div></div>
<div id=e contenteditable>text</div><article id=long>""" + WORDS * 3 + "</article>"

INNER = HOOKS + "<h2>Inner</h2><input id=in autofocus>"
# Where the target is: in the page, in a frame of the same site, in one of another site, which has a
# process of its own, and in a closed web component. In the frames, the frame is the chosen one.
TITLE = HOOKS + "<title>t</title>"
PLACES = {
    "page": TITLE + FIELDS + "<iframe name=q src=/inner></iframe>",
    "frame": TITLE + "<h1>Top</h1><iframe name=q src=/fields></iframe>" + WORDS,
    "far": TITLE + "<h1>Top</h1><iframe name=q src=FAR/fields></iframe>" + WORDS,
    "closed": TITLE + "<x-box><template shadowrootmode=closed>" + FIELDS + "</template></x-box><iframe name=q src=/inner></iframe>" + WORDS,
}
ARGS = {
    **ARGS, "attr": {"target": "#a", "name": "href"}, "act": {"intent": "press Send"}, "observe": {"intent": "press Send"},
    "candidates": {"target": "#p"}, "count": {"target": "#p"}, "highlight": {"target": "#p"}, "is": {"target": "#p"},
    "hover": {"target": "#p"}, "wait_selector": {"selector": "#p"}, "scroll": {"target": "#p"},
    "expect": {"target": "#p", "text_contains": "words", "url_contains": "http"},
    "extract_fields": {"fields": {"a": "#p", "b": "#a@href"}}, "find": {"kind": "text", "query": "words"},
    "wait_fn": {"expr": "document.querySelector('p')"}, "wait_url": {"pattern": "**/*"}, "text": {"settle": True},
    "eval": {"expr": "document.body.innerText"}, "eval_handle": {"expr": "document.body"},
}
# Other ways to use a command: what they need first, and the command itself.
MORE = {
    "a form that the browser refuses, by click": ([], ("click", {"target": "#go"})),
    "a form that the browser refuses, by key": ([], ("press", {"target": "#mail", "keys": "Enter"})),
    "a custom dropdown": ([], ("select", {"target": "#pick", "label": "Port North"})),
    "text in an editor": ([], ("type", {"target": "#e", "text": "a"})),
    "a file dialog": ([("upload_next", {"files": [__file__]}), ("click", {"target": "#f"})], ("upload_status", {"wait_s": 5})),
    "a click like a person's": ([("humanize_on", {})], ("click", {"target": "#b"})),
    "keys like a person's": ([("humanize_on", {})], ("type", {"target": "#i", "text": "ab"})),
    "a wheel like a person's": ([("humanize_on", {})], ("mouse", {"action": "wheel", "dy": 200})),
    "text of a target": ([], ("text", {"target": "#p"})), "HTML of a target": ([], ("html", {"target": "#p"})),
    "a second click that is waited for": ([], ("dblclick", {"target": "#b", "timeout_ms": 5000})),
    "Markdown of a target": ([], ("extract", {"target": "#long"})), "the main part": ([], ("extract", {"mode": "main"})),
    "links": ([], ("extract", {"mode": "links"})), "assets of a target": ([], ("extract", {"mode": "assets", "target": "#long"})),
    "fields of a target": ([], ("extract_fields", {"fields": {"a": "button"}, "target": "#m"})),
    "forms in a target": ([], ("detect_forms", {"target": "#m"})), "tiles": ([], ("screenshot", {"tiles": True})),
    "by role": ([], ("find", {"kind": "role", "query": "button"})), "a click by place": ([], ("mouse", {"action": "click", "x": 5, "y": 5})),
    "HTML that is checked": ([], ("safety_scan_html", {"target": "#p"})),
    "something that isn't there": ([], ("expect", {"target": "#none", "text_contains": "nowhere", "timeout_ms": 700})),
}
LEFT_OUT = {
    "asks Claude, with a key; its pictures and clicks are those of `screenshot` and `mouse`": {
        "vision_budget", "vision_clear_cache", "vision_click", "vision_find", "vision_stats", "vision_type"},
    "opens public test pages": {"fingerprint", "search"},
    "a person's own Chrome, with the same commands": {"attach"},
    "a picture stream for a person": {"liveview_start", "liveview_stop", "liveview_url"},
    "asks the browser, not the page": {
        "console_dump", "console_start", "console_stop", "cookies", "dialog_policy", "download_arm", "download_list",
        "download_save", "geolocation", "handle_dispose", "handle_dispose_all", "handle_list", "har_start", "har_stop",
        "media", "network_dump", "network_start", "network_stop", "page_close", "page_new", "page_switch", "pages",
        "record_start", "record_stop", "route_add", "route_clear", "route_list", "viewport", "wait_response"},
    "has nothing to do with a page": {
        "checkpoint_delete", "checkpoint_list", "clean", "geo_clear", "geo_info", "geo_set", "gpu_clear", "gpu_info", "gpu_set",
        "humanize_off", "humanize_status", "list_verbs", "persona_info", "persona_set", "ping", "plugin_list", "plugin_reload",
        "plugin_show", "profile_delete", "profile_list", "profile_new", "profile_use", "proxy_clear", "proxy_info", "proxy_set",
        "safety_scan", "safety_set", "safety_status", "session_close", "session_close_all", "session_delete", "session_lease",
        "session_lease_info", "session_list", "session_new", "session_release", "session_switch", "session_use", "set_log_verbs",
        "shutdown", "skill_import", "skill_list", "skill_rm", "skill_show", "skill_write", "sleep", "start", "status", "stop",
        "verify_url"},
}
# Those that open a page: it counts from its first moment on.
OPENS = {"go", "content", "explore", "checkpoint_load", "storage_restore", "reload", "back", "forward"}
BESIDE = {"fetch", "humanize_ambient", "login_check", "read", "storage_export"}
LEFT = set().union(*LEFT_OUT.values())
VERBS = sorted(Daemon.PAGE_VERBS - LEFT - OPENS)
CHANGES_NOTHING = Daemon.READ_VERBS - {"frame"}


def _page(html):
    return lambda r: r.answer(html.replace("FAR", f"http://localhost:{r.server.server_port}"))


@pytest.fixture(scope="module")
def own():
    s = Site({"/inner": INNER, "/fields": HOOKS + FIELDS, **{f"/{k}": _page(v) for k, v in PLACES.items()},
              "/signed-in": TITLE + """<b id=me>Ann</b><script>
              onpagehide = () => navigator.sendBeacon("/noticed?" + encodeURIComponent(calls()))</script>""" + WORDS})
    yield s
    s.close()


async def _ask_all(entry, call: str) -> dict:
    """What `calls()` or `prove()` says in the page and in its frame. Over CDP: the driver's own
    `evaluate` would be counted."""
    page, out = entry.session.page, {}
    for f in page.frames:
        cdp = await entry.session.context.new_cdp_session(f if "localhost" in f.url else page)
        where = "" if f is page.main_frame or "localhost" in f.url else "frames[0]."
        r = await cdp.send("Runtime.evaluate", {"expression": where + call})
        await cdp.detach()
        assert "exceptionDetails" not in r, (f.url, r)
        value = r["result"]["value"]
        out["page" if f is page.main_frame else "frame"] = json.loads(value) if isinstance(value, str) else value
    return out


async def _noticed(entry) -> dict:
    await asyncio.sleep(0.15)           # what a command leaves behind may come later
    return {k: v for k, v in (await _ask_all(entry, "calls()")).items() if v}


async def _open(do, entry, place):
    assert (await do("go", path="/" + place))["ok"]
    if place in ("frame", "far"):
        assert (await do("frame", name="q"))["ok"]


async def _ready(entry):
    """The hooks are there, in every frame, and each of them counts a call by the page itself."""
    missed = await _ask_all(entry, "prove()")
    assert missed == {"page": [], "frame": []}, missed


def _run(own, monkeypatch, steps):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    _in_a_daemon(own.url, steps)


async def _what_is_noticed(do, entry, place, cmd, args) -> dict:
    out = await do(cmd, **args)
    assert out["ok"], (place, cmd, out)
    return await _noticed(entry)


# ─── the tests ──────────────────────────────────────────────────────────


def test_every_command_is_tested_here_or_named():
    commands = set(Daemon()._handlers)
    tested = set(VERBS) | OPENS | BESIDE | {cmd for first, last in MORE.values() for cmd, _ in [*first, last]}
    assert not commands - tested - LEFT and not LEFT - commands and not tested & LEFT


@pytest.mark.parametrize("verbs", [VERBS[0::2], VERBS[1::2]], ids=["half1", "half2"])
@pytest.mark.parametrize("place", PLACES)
def test_a_page_does_not_notice_a_command(own, monkeypatch, tmp_path, place, verbs):
    seen = {}

    async def steps(do, entry):
        fresh = False
        for cmd in verbs:
            if not fresh:
                await _open(do, entry, place)
            args = {"timeout_ms": 5000, **ARGS.get(cmd, {})}
            if cmd == "wait_ref":
                await do("map")
                args["ref"] = entry.snapshot.refs[0]
            if cmd == "handle_eval":
                args["handle"] = (await do("eval_handle", expr="document.body"))["result"]["handle"]
            if cmd == "pdf":
                args["path"] = str(tmp_path / "p.pdf")
            await _ready(entry)
            if noticed := await _what_is_noticed(do, entry, place, cmd, args):
                seen[cmd] = noticed
            fresh = cmd in CHANGES_NOTHING
    _run(own, monkeypatch, steps)
    assert not seen


@pytest.mark.parametrize("place", PLACES)
def test_a_page_does_not_notice_the_other_ways(own, monkeypatch, place):
    seen = {}

    async def steps(do, entry):
        for what, (first, (cmd, args)) in MORE.items():
            await _open(do, entry, place)
            await _ready(entry)
            for before in first:
                assert (await do(before[0], **before[1]))["ok"], (place, what, before)
            if noticed := await _what_is_noticed(do, entry, place, cmd, args):
                seen[what] = noticed
            await do("humanize_off")
    _run(own, monkeypatch, steps)
    assert not seen


@pytest.mark.parametrize("cmd", sorted(OPENS))
def test_a_page_does_not_notice_how_it_is_opened(own, monkeypatch, tmp_path, cmd):
    """From its first moment on, so with the wait for its text, and with what `go` looks for."""
    async def steps(do, entry):
        path = str(tmp_path / "storage.json")
        await _open(do, entry, "page")
        if cmd in ("back", "forward"):
            assert (await do("go", path="/frame"))["ok"]
        if cmd == "forward":
            assert (await do("back"))["ok"]
        if cmd == "checkpoint_load":
            assert (await do("checkpoint_save", name="c"))["ok"]
        if cmd == "storage_restore":
            assert (await do("storage_export", path=path))["ok"]
        out = await entry.daemon.dispatch({"cmd": cmd, "id": "1", "args": {"_session": entry.name, **{
            "go": {"url": own.url + "/page"}, "content": {"html": TITLE + FIELDS}, "checkpoint_load": {"name": "c"},
            "explore": {"url": own.url + "/page", "keep_open": True, "skip_verify": True, "screenshot": "always"},
            "storage_restore": {"path": path}}.get(cmd, {})}})
        assert out["ok"], out
        assert not await _noticed(entry)
        assert not any((await _ask_all(entry, "prove()")).values())
    _run(own, monkeypatch, steps)


@pytest.mark.parametrize("place", ["page", "frame", "far"])
def test_a_page_does_not_notice_a_step_within_it(own, monkeypatch, place):
    """The page stays, so it would also see what vb does before the step."""
    async def steps(do, entry):
        await _open(do, entry, place)
        await entry.session.target.evaluate("location.hash = 'down'")
        await _ready(entry)
        for cmd in ("back", "forward"):
            assert not await _what_is_noticed(do, entry, place, cmd, {}), cmd
        assert entry.session.page.frames[place != "page"].url.endswith("#down")
    _run(own, monkeypatch, steps)


def test_a_page_does_not_notice_how_it_is_left(own, monkeypatch):
    async def steps(do, entry):
        await _open(do, entry, "page")
        await do("go", path="/signed-in")
        own.hits.clear()
        assert (await do("back"))["ok"] and own.wait_for("/noticed")
        assert [unquote(h) for h in own.hits if h.startswith("/noticed")] == ["/noticed?{}"]
    _run(own, monkeypatch, steps)


def test_a_page_does_not_notice_a_sign_in_check(own, monkeypatch):
    """It has a tab of its own, which is closed at the end. So the page says it when it goes."""
    async def steps(do, entry):
        signin.save(entry.profile_dir, own.url + "/signed-in", "#me", "Ann")
        out = await do("login_check")
        assert out["ok"] and out["result"]["status"] == "ok", out
        assert own.wait_for("/noticed")
        assert [unquote(h) for h in own.hits if h.startswith("/noticed")] == ["/noticed?{}"]
    _run(own, monkeypatch, steps)


@pytest.mark.parametrize("aloud", [False, True], ids=["as it is", "where the page can see it"])
@pytest.mark.parametrize("place", PLACES)
def test_a_page_does_not_notice_that_it_is_read(own, monkeypatch, place, aloud):
    """`read` in its browser, asked right before that is closed. And the same with a reading that is noticed."""
    async def allowed(*_):
        return []

    async def no(*_):
        return None, "this test wants the browser"
    monkeypatch.setattr(read_page._Guard, "check", allowed)
    monkeypatch.setattr(read_page, "_quick", no)
    seen = []

    async def steps(do, entry):
        d = entry.daemon
        one_shot = d.one_shot

        @contextlib.asynccontextmanager
        async def watched(*args):
            async with one_shot(*args) as waited:
                yield waited
                there = d.registry.peek(current_session_ctx.get())
                if aloud:
                    await there.session.page.evaluate("document.body.innerText", isolated_context=False)
                seen.append(await _noticed(there))
                await _ready(there)
        monkeypatch.setattr(d, "one_shot", watched)
        out = await do("read", url=f"{own.url}/{place}")
        assert out["ok"] and out["result"]["via"] == "browser" and "words" in out["result"]["markdown"].lower(), out
    _run(own, monkeypatch, steps)
    assert len(seen) == 1 and (seen[0]["page"]["innerText"] == 1 if aloud else seen == [{}]), seen


def test_a_page_does_not_notice_what_goes_on_beside(own, monkeypatch, tmp_path):
    pytest.importorskip("curl_cffi")

    async def steps(do, entry):
        await _open(do, entry, "page")
        await _ready(entry)
        for cmd, args in (("storage_export", {"path": str(tmp_path / "s.json")}),
                          ("fetch", {"url": own.url + "/inner", "allow_internal": True})):
            assert not await _what_is_noticed(do, entry, "page", cmd, args), cmd
        assert (await do("humanize_ambient", mode="on"))["ok"]
        ambient, moves = entry.daemon._ambient, 0
        for _ in range(4):
            await ambient._burst(entry.name, ambient._st[entry.name])
            moves = (await _ask_all(entry, "moves"))["page"]
        assert moves and not await _noticed(entry)
    _run(own, monkeypatch, steps)


@pytest.mark.parametrize("place", ["frame", "far"])
def test_a_target_in_a_frame_that_is_not_chosen(own, monkeypatch, place):
    """By its ref, and by the frame itself. Its own frame is found without the page noticing it."""
    async def steps(do, entry):
        await do("go", path="/" + place)
        text = (await do("map"))["result"]["text"]
        pick, name = (re.search(rf'"{word}".*?(@\w+)', text)[1] for word in ("Pick", "name"))
        await _ready(entry)
        out = await do("select", target=pick, label="Port North")
        assert out["ok"] and out["result"]["selected"] == ["Port North"], out
        assert (await do("click", target="iframe"))["ok"]
        out = await do("type", target="iframe", text="a", timeout_ms=1000)
        assert "no field in this frame has the keyboard" in str(out), out
        assert (await do("click", target=name))["ok"] and (await do("type", target="iframe", text="ab"))["ok"]
        assert (await do("value", target=name))["result"]["value"] == "ab"
        assert not await _noticed(entry)
    _run(own, monkeypatch, steps)


@pytest.mark.parametrize("cmd", ["type", "press", "click"])
def test_two_matches_in_a_closed_component_are_an_error(own, monkeypatch, cmd):
    async def steps(do, entry):
        await _open(do, entry, "closed")
        await _ready(entry)
        out = await do(cmd, target="button", **{"type": {"text": "a"}, "press": {"keys": "a"}}.get(cmd, {}))
        assert not out["ok"] and "resolved to 3 elements" in out["error"], out
        assert not await _noticed(entry)
    _run(own, monkeypatch, steps)


def test_only_wait_fn_in_page_is_noticed(own, monkeypatch):
    """The exception: `in_page` asks for the page's own world, and its text says so."""
    async def steps(do, entry):
        await _open(do, entry, "page")
        await _ready(entry)
        expr = {"expr": "document.body.innerText"}
        assert not await _what_is_noticed(do, entry, "page", "wait_fn", expr)
        noticed = await _what_is_noticed(do, entry, "page", "wait_fn", {**expr, "in_page": True})
        assert noticed["page"]["innerText"] == 1, noticed
    _run(own, monkeypatch, steps)


def test_a_command_in_the_pages_own_world_is_caught(own, monkeypatch):
    """This test can fail: the same check with a `text` that reads where the page can see it."""
    async def steps(do, entry):
        async def text(d, args):
            return {"text": await entry.session.page.evaluate("document.body.innerText", isolated_context=False)}
        entry.daemon._handlers["text"] = text
        await _open(do, entry, "page")
        await _ready(entry)
        noticed = await _what_is_noticed(do, entry, "page", "text", {})
        assert noticed["page"]["innerText"] == 1, noticed
    _run(own, monkeypatch, steps)

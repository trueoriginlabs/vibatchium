"""0.25.0: an input happens once, and not at all if nobody waits for it any more."""
from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time

import pytest

from vibatchium import client
from vibatchium.client import DaemonError

from .local_site import WORDS, Site, Vb

LATER = "<script>setTimeout(()=>{%s},1500)</script>"
BUY = "fetch('/buy',{method:'POST'})"
PAGES = {
    "/disabled": f"""<title>disabled</title><button id=b disabled onclick="{BUY}">Buy</button>
<button id=d disabled ondblclick="{BUY}">Buy</button><input id=i disabled><input id=ro readonly><input id=c type=checkbox disabled>
<input id=u type=checkbox checked disabled>{WORDS}""" + LATER % (
        "for (const e of document.querySelectorAll('button,input')) e.disabled=false;ro.readOnly=false"),
    "/covered": f"""<title>covered</title><button id=b onclick="{BUY}">Buy</button><button id=d ondblclick="{BUY}">Buy</button>
<div id=cover style='position:fixed;inset:0;background:#0008'></div>{WORDS}""" + LATER % "cover.remove()",
    "/now": f"<title>now</title><button id=b onclick=\"{BUY}\">Buy</button><input id=i>{WORDS}",
    "/slow-link": f"<title>slow link</title><a id=a href='/doc?ms=2500'>go</a>{WORDS}",
    "/slow-form": f"<title>slow form</title><form action=/doc><input type=hidden name=ms value=2500><input id=i name=q></form>{WORDS}",
    "/busy": f"""<title>busy</title><button id=b onclick="{BUY};const t=Date.now();while(Date.now()-t<2500);">Buy</button>
<input id=k onkeydown="{BUY};const t=Date.now();while(Date.now()-t<1500);">{WORDS}""",
    # Something covers the link for a moment, and the server behind it is slow.
    "/banner-link": f"""<title>banner</title><a id=a href='/doc?ms=2500'>go</a>
<div id=cover style='position:fixed;inset:0'>We use cookies<button onclick="cover.remove()">Accept all</button></div>{WORDS}
<script>setTimeout(()=>cover.remove(),700)</script>""",
    "/cover-over-frame": f"""<title>frame</title><iframe name=f src=/now></iframe>
<div id=cover style='position:fixed;inset:0'></div>{WORDS}""" + LATER % "cover.remove()",
    "/disabled-long": f"""<title>long</title><button id=b disabled onclick="{BUY}">Buy</button>{WORDS}
<script>setTimeout(()=>b.disabled=false,9000)</script>""",
    # `count` sees into a closed web component, a script in the page doesn't.
    "/closed": f"""<title>closed</title><x-c></x-c>{WORDS}<script>
const r = document.querySelector('x-c').attachShadow({{mode: 'closed'}});
r.innerHTML = '<button id=b>Order now</button><input id=i><button id=late disabled>Later</button><i class=two></i><i class=two></i>';
for (const b of r.querySelectorAll('button')) b.onclick = () => {BUY};
setTimeout(() => r.querySelector('#late').disabled = false, 900)</script>""",
    "/busy-buy": f"""<title>busy buy</title><button onclick="{BUY};const t=Date.now();while(Date.now()-t<5000);">Order now</button>{WORDS}""",
    "/hidden-checked": f"<title>h</title><input id=c type=checkbox checked style='display:none'>{WORDS}",
}


@pytest.fixture(scope="module", params=["1", "0"], ids=["", "no-self-heal"])
def vb(request):
    site = Site(PAGES)
    vb = Vb(site, VIBATCHIUM_SELF_HEAL=request.param)
    yield vb
    vb.close()
    site.close()


# ─── nobody waits any more ──────────────────────────────────────────────


@pytest.mark.parametrize("cmd, target", [("click", "#b"), ("dblclick", "#d")])
def test_a_click_that_nobody_waits_for_is_not_done(vb, cmd, target):
    vb.go("/disabled")
    vb.and_leave(cmd, target=target)
    vb.idle()
    time.sleep(1.8)                         # the button can be clicked now
    assert vb.js("document.querySelector('#b').disabled") is False
    assert vb.site.count("/buy") == 0
    assert vb(cmd, target=target)
    assert vb.site.wait_for("/buy") and vb.site.count("/buy") == 1


@pytest.mark.parametrize("cmd, args, state, before", [
    ("fill", {"target": "#i", "text": "late"}, "document.querySelector('#i').value", ""),
    ("fill", {"target": "#ro", "text": "late"}, "document.querySelector('#ro').value", ""),
    ("check", {"target": "#c"}, "document.querySelector('#c').checked", False),
    ("uncheck", {"target": "#u"}, "document.querySelector('#u').checked", True)])
def test_a_field_is_not_changed_when_nobody_waits(vb, cmd, args, state, before):
    vb.go("/disabled")
    vb.and_leave(cmd, **args)
    vb.idle()
    time.sleep(1.8)
    assert vb.js(state) == before
    vb(cmd, **args)
    assert vb.js(state) != before


@pytest.mark.parametrize("cmd, args", [
    ("click", {"target": "#b"}), ("eval", {"expr": BUY + ".then(()=>1)"}), ("press", {"target": "#b", "keys": "Enter"})])
def test_a_command_whose_caller_left_before_its_turn_is_not_run(vb, cmd, args):
    vb.go("/now")
    first = vb.request("eval", expr="new Promise(r=>setTimeout(r,1200))")
    time.sleep(0.2)
    vb.and_leave(cmd, after=0.3, **args)
    first.recv(1)
    first.close()
    vb.idle()
    time.sleep(0.3)
    assert vb.site.count("/buy") == 0


def test_a_client_that_only_closed_its_sending_half_still_waits(vb):
    vb.go("/disabled")
    line = vb.request("click", target="#b")
    line.shutdown(socket.SHUT_WR)
    line.settimeout(20)
    answer = json.loads(line.makefile().readline())
    line.close()
    assert answer["ok"] and vb.site.wait_for("/buy")


def test_a_registry_command_runs_although_its_caller_left(vb):
    vb.daemon.call("start", {"headless": True}, session="once-other")
    vb.request("session_close", name="once-other").close()
    end = time.monotonic() + 10
    while "once-other" in str(vb("session_list")) and time.monotonic() < end:
        time.sleep(0.1)
    assert '"running": true' not in json.dumps(
        [s for s in vb("session_list")["sessions"] if s["name"] == "once-other"])


async def test_the_captcha_gate_stops_waiting_for_a_caller_that_left(monkeypatch):
    from vibatchium.daemon import caller, captcha_gate
    here, there = socket.socketpair(socket.AF_UNIX)

    class Entry:
        inflight, session, profile_dir = 0, None, None

    async def challenge(page):
        return "cloudflare", None

    class Page:
        def is_closed(self):
            return False
    monkeypatch.setattr(captcha_gate, "probe", challenge)
    monkeypatch.setattr(captcha_gate, "_page", lambda entry: Page())
    with caller.on(here):
        assert not caller.gone()
        there.close()
        t0 = time.monotonic()
        with pytest.raises(caller.NotDone, match="click"):
            await captcha_gate._wait(Entry(), "click", "s", "cloudflare", t0, True)
        assert time.monotonic() - t0 < 5
    here.close()


# ─── it went out, and nobody heard of it ────────────────────────────────


@pytest.mark.parametrize("page, frame", [("/covered", None), ("/cover-over-frame", "f")])
def test_a_click_that_went_out_unheard_is_not_repeated_by_the_retry(vb, page, frame):
    """What waits for a cover can't be called off, so the retry is refused, once."""
    vb.go(page)
    if frame:
        vb("frame", name=frame)
    vb.and_leave("click", target="#b", timeout_ms=9000)
    assert "not done again" in (said := vb.error("click", target="#b")) and "Look at the page" in said
    assert vb.site.count("/buy") == 1
    vb("click", target="#b")
    assert vb.site.wait_for("/buy", 2) and vb.site.count("/buy") == 2


@pytest.mark.parametrize("look, args", [("text", {}), ("wait_selector", {"selector": "#b"}), ("wait_fn", {"expr": "1"})])
def test_after_a_look_at_the_page_the_same_click_is_a_new_one(vb, look, args):
    vb.go("/covered")
    vb.and_leave("click", target="#b")
    assert vb.site.wait_for("/buy")
    time.sleep(0.5)
    vb(look, **args)
    vb("click", target="#b")
    assert vb.site.wait_for("/buy", 2)


@pytest.mark.parametrize("page, cmd, args, done", [
    ("/covered", "dblclick", {"target": "#d"}, "/buy"),
    ("/slow-form", "press", {"target": "#i", "keys": "Enter"}, "/doc"),
    ("/busy", "keys", {"keys": "a"}, "/buy")])
def test_other_inputs_that_went_out_unheard_are_not_repeated(vb, page, cmd, args, done):
    vb.go(page)
    if cmd == "keys":
        vb("focus", target="#k")
    vb.and_leave(cmd, **args)
    assert "not done again" in vb.error(cmd, **args)
    assert vb.site.count(done) == 1


def test_text_that_was_typed_unheard_is_not_typed_again(vb):
    vb.go("/now")
    vb.and_leave("type", after=0.3, target="#i", text="abcdef", delay_ms=150)
    assert "not done again" in vb.error("type", target="#i", text="abcdef", delay_ms=150)
    assert vb.js("document.querySelector('#i').value") == "abcdef"


def test_what_is_remembered_of_an_unheard_input_has_no_text_in_it(monkeypatch):
    from types import SimpleNamespace

    from vibatchium.daemon import caller, server
    monkeypatch.setattr(caller, "gone", lambda: True)
    d, entry, args = server.Daemon(), SimpleNamespace(unheard=None), {"target": "#p", "text": "hunter2", "_lease": "a"}
    d._note_if_unheard("type", args, entry)
    assert entry.unheard and "hunter2" not in repr(entry.unheard)
    kept = entry.unheard
    d._refuse_a_repeat("type", {**args, "text": "hunter3"}, entry)              # another text is another command
    entry.unheard = kept
    with pytest.raises(caller.NotDone, match="not done again"):
        d._refuse_a_repeat("type", {**args, "timeout_ms": 5, "_lease": "b"}, entry)
    d._refuse_a_repeat("type", args, entry)                                     # once only
    entry.unheard = (kept[0], time.monotonic() - server.REPEAT_S + 1)
    with pytest.raises(caller.NotDone):
        d._refuse_a_repeat("type", args, entry)
    entry.unheard = (kept[0], time.monotonic() - server.REPEAT_S - 1)           # 2 minutes later it is a new one
    d._refuse_a_repeat("type", args, entry)


def test_an_input_that_may_have_gone_out_unheard_is_not_repeated(vb):
    """The page is stuck, so the click ends with an error, and its caller has gone before that."""
    vb.go("/busy")
    vb.and_leave("click", target="#b", timeout_ms=1000)
    assert "not done again" in vb.error("click", target="#b", timeout_ms=1000)
    assert vb.site.wait_for("/buy") and vb.site.count("/buy") == 1


# ─── vb itself doesn't click twice, and says what it did ────────────────


def test_auto_dismiss_does_not_click_again_after_a_click_that_went_out(vb):
    vb.go("/banner-link")
    out = vb("click", target="#a", timeout_ms=2000, auto_dismiss_banners=True)
    time.sleep(0.5)
    assert vb.site.count("/doc") == 1
    assert out["still_loading"] is True and "auto_dismissed" not in out


@pytest.mark.parametrize("page, cmd, args", [
    ("/slow-link", "click", {"target": "#a"}), ("/slow-form", "press", {"target": "#i", "keys": "Enter"})])
def test_a_slow_answer_to_an_input_that_went_out_is_a_success(vb, page, cmd, args):
    vb.go(page)
    out = vb(cmd, timeout_ms=1200, **args)
    assert out["still_loading"] is True and vb.site.count("/doc") == 1


@pytest.mark.parametrize("cmd, args", [("click", {"target": "#b"}), ("press", {"target": "#k", "keys": "a"})])
def test_an_input_that_may_have_gone_out_is_an_error_that_says_so(vb, cmd, args):
    vb.go("/busy")
    said = vb.error(cmd, timeout_ms=1000, **args)
    assert "may have gone out" in said and "ook at the page" in said and "\n" not in said
    assert vb.site.wait_for("/buy")


def test_act_does_not_try_again_after_a_click_that_may_have_gone_out(vb):
    """With a plan from the cache it asked the page anew after any error, and clicked again."""
    vb.go("/busy-buy")
    assert vb("observe", intent="press Order now", force=True)["plan"]
    out = vb("act", intent="press Order now")
    vb.js("0")                                  # the page can answer again
    time.sleep(0.5)
    assert vb.site.count("/buy") == 1
    assert "may have gone out" in out["error"] and out["steps"][-1]["error"] == out["error"] and len(out["steps"]) == 1
    assert out["executed"] == 0 and out["self_healed"] is False and out["cache_status"] == "hit"
    assert vb("observe", intent="press Order now")["cached"] is True        # nothing says that the plan is wrong


def test_the_time_limit_is_kept_and_the_error_names_it(vb):
    vb.go("/disabled-long")
    t0 = time.monotonic()
    said = vb.error("click", target="#b", timeout_ms=2500)
    assert "after 2500ms" in said and "is disabled" in said
    assert 2.2 < time.monotonic() - t0 < 3.6
    t0 = time.monotonic()
    said = vb.error("click", target="#nothing", timeout_ms=1500)
    assert "after 1500ms" in said and "nothing on the page matched" in said
    assert time.monotonic() - t0 < 2.6


def test_zero_means_no_limit(vb):
    vb.go("/disabled")
    assert vb("click", target="#b", timeout_ms=0) and vb.site.wait_for("/buy")


def test_a_box_that_is_checked_already_is_not_waited_for(vb):
    vb.go("/hidden-checked")
    t0 = time.monotonic()
    vb("check", target="#c", timeout_ms=8000)
    assert time.monotonic() - t0 < 2


@pytest.mark.parametrize("target", ["#b", "@role:button[name=Order now]", "@text:Order now"])
def test_a_click_in_a_closed_web_component_goes_out_at_once(vb, target):
    vb.go("/closed")
    t0 = time.monotonic()
    vb("click", target=target, timeout_ms=9000)
    assert vb.site.wait_for("/buy") and time.monotonic() - t0 < 3


def test_the_rest_in_a_closed_web_component(vb):
    vb.go("/closed")
    t0 = time.monotonic()
    vb("click", target="#late", timeout_ms=9000)            # waits until it is enabled
    assert vb.site.wait_for("/buy")
    vb("fill", target="#i", text="abc", timeout_ms=9000)
    assert vb("value", target="#i")["value"] == "abc"
    assert "Locator.click" in vb.error("click", target=".two", timeout_ms=9000)     # two of them
    assert time.monotonic() - t0 < 5


# ─── the clients ────────────────────────────────────────────────────────


def _bought_when_the_button_works(vb) -> int:
    end = time.monotonic() + 12
    while vb.js("document.querySelector('#b').disabled") and time.monotonic() < end:
        time.sleep(0.2)
    time.sleep(0.7)
    return vb.site.count("/buy")


def test_a_killed_command_line_orders_nothing(vb):
    vb.go("/disabled-long")
    p = subprocess.Popen([sys.executable, "-m", "vibatchium.cli", "click", "#b"], env=vb.env)
    time.sleep(4)
    assert p.poll() is None
    p.kill()
    p.wait()
    assert _bought_when_the_button_works(vb) == 0


def test_a_cancelled_mcp_call_orders_nothing(vb):
    from mcp import ClientSession, StdioServerParameters, types
    from mcp.client.stdio import stdio_client

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-m", "vibatchium.cli", "mcp"], env=vb.env)
        async with stdio_client(params, errlog=sys.__stderr__) as pipes, ClientSession(*pipes) as s:
            await s.initialize()
            await asyncio.to_thread(vb.go, "/disabled-long")
            number = s._request_id
            first = asyncio.create_task(s.call_tool("click", {"target": "#b"}))
            await asyncio.sleep(1.5)
            assert not first.done()
            await s.send_notification(types.ClientNotification(types.CancelledNotification(
                method="notifications/cancelled", params=types.CancelledNotificationParams(requestId=number))))
            await asyncio.wait({first}, timeout=5)
            first.exception()
            return await asyncio.to_thread(_bought_when_the_button_works, vb)
    assert asyncio.run(main()) == 0


def test_an_answer_that_is_no_json_says_so(vb):
    vb.go("/now")
    assert vb.js("new Date(Date.UTC(2026, 1, 3))").startswith("2026-02-03T00:00:00")
    assert vb("title")["title"] == "now"


def test_an_answer_that_is_too_deep_says_so():
    from vibatchium.daemon.server import _to_json
    deep = []
    for _ in range(200_000):
        deep = [deep]
    said = json.loads(_to_json({"id": "7", "ok": True, "result": {"value": deep}}))
    assert said["id"] == "7" and said["ok"] is False and "the command ran" in said["error"]
    while deep:             # else Python frees it level by level
        deep = deep[0]


class _Daemon:
    """A daemon that does `act` with each connection."""

    def __init__(self, path, act):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen()
        self.act = act
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                line, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.act, args=(line,), daemon=True).start()


def test_no_answer_is_a_daemon_error_in_one_line(tmp_path):
    silent = _Daemon(tmp_path / "a", lambda line: (line.recv(9999), time.sleep(5)))
    with pytest.raises(DaemonError) as err:
        client.call_on(tmp_path / "a", "click", {"target": "#b"}, timeout=0.5)
    assert "no answer from vb in 0.5 s" in str(err.value) and "\n" not in str(err.value)
    assert "may be done or may still happen" in str(err.value) and "ook at the page" in str(err.value)
    assert "calls it off" not in str(err.value)         # not true for `select` and others
    gone = _Daemon(tmp_path / "b", lambda line: (line.recv(9999), line.close()))
    with pytest.raises(DaemonError, match="closed the connection|lost"):
        client.call_on(tmp_path / "b", "click", {"target": "#b"})
    half = _Daemon(tmp_path / "c", lambda line: (line.recv(9999), line.sendall(b'{"id": "1", "ok"'), line.close()))
    with pytest.raises(DaemonError):
        client.call_on(tmp_path / "c", "click", {"target": "#b"})
    for d in (silent, gone, half):
        d.sock.close()


@pytest.mark.parametrize("kind", [DaemonError, TimeoutError, OSError])
def test_scripts_can_catch_the_time_limit_as_before(tmp_path, kind):
    """In 0.24.0 it was a `TimeoutError`. An error that the daemon answers with isn't one."""
    silent = _Daemon(tmp_path / "a", lambda line: (line.recv(9999), time.sleep(5)))
    with pytest.raises(kind, match="no answer from vb in 0.3 s: 'click' may be done"):
        client.call_on(tmp_path / "a", "click", {"target": "#b"}, timeout=0.3)
    says_no = _Daemon(tmp_path / "b", lambda line: (line.recv(9999), line.sendall(b'{"id": "1", "ok": false, "error": "x"}\n'), line.close()))
    with pytest.raises(DaemonError) as err:
        client.call_on(tmp_path / "b", "click", {"target": "#b"})
    assert not isinstance(err.value, OSError)
    silent.sock.close()
    says_no.sock.close()


def test_a_daemon_that_never_answers_is_not_alive(tmp_path):
    from vibatchium import login, sdk
    for name, act in (("a", lambda line: (line.recv(9999), time.sleep(9))), ("b", lambda line: (line.recv(9999), line.close()))):
        path = tmp_path / name
        d = _Daemon(path, act)
        assert sdk._daemon_socket_alive(path, attempts=2, timeout=0.3) is False
        assert login._sock_alive(path, timeout=0.3) is False
        starting = sdk.IsolatedDaemon(ready_timeout=1)
        starting._sock_path = path
        with pytest.raises(DaemonError, match="did not come up"):
            starting._await_ready()
        d.sock.close()
    answers = _Daemon(tmp_path / "c", lambda line: (line.recv(9999), line.sendall(b'{"id": "1", "ok": false, "error": "x"}\n'),
                                                    line.close()))
    assert sdk._daemon_socket_alive(tmp_path / "c") and login._sock_alive(tmp_path / "c")     # an error is an answer
    answers.sock.close()


@pytest.mark.parametrize("args, limit", [
    ({}, 120), ({"timeout_ms": 30_000}, 120), ({"timeout_ms": 200_000}, 230), ({"timeout_ms": None}, 120)])
def test_the_client_waits_longer_than_the_command(monkeypatch, tmp_path, args, limit):
    asked = []

    def connect(path, timeout):
        asked.append(timeout)
        raise client.DaemonNotRunning("x")
    monkeypatch.setattr(client, "_connect_path", connect)
    monkeypatch.setattr(client, "daemon_is_running", lambda: True)
    for call in (lambda: client.call("click", args), lambda: client.call_on(tmp_path / "a", "click", args)):
        with pytest.raises(client.DaemonNotRunning):
            call()
    assert asked == [limit, limit]
    with pytest.raises(client.DaemonNotRunning):
        client.call_on(tmp_path / "a", "click", args, timeout=2.0)
    assert asked[-1] == 2.0

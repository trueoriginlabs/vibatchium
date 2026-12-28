"""`explore` waits while Cloudflare checks the browser by itself, and says clearly when a page is
blocked. The checks here are local pages with the header and the script address of real ones."""
from __future__ import annotations

import http.server
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import pytest

from vibatchium.daemon import checkwait
from vibatchium.daemon.backends import is_walled

from .test_integration_daemon import IsolatedDaemon
from .test_right_page_right_element import _in_a_daemon

REAL = "<title>The real page</title><h1>Real text</h1><p>" + "What the site wanted to show. " * 8 + "</p>"
MARKUP = f'<div id="challenge-stage">{"Checking your browser before you go on. " * 5}</div>' \
         '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script>'
REDDIT = "Reddit - Prove your humanity"
ORDINARY = {
    "/ordinary": "<title>Just a moment</title><p>" + "A poem about waiting. " * 9 + "</p>",
    "/reddit": f"<title>{REDDIT}</title><p>Tick the box to go on.</p>",
    "/post": "<title>Prove your humanity : r/x</title><p>" + "A post. " * 20 + "</p>",
    "/real": REAL,
}


@pytest.fixture(scope="module")
def site():
    """/check?after=SECONDS shows a check and then loads itself again, which gives the real page.
    header=0 leaves the header out, title=... changes the title, box=1 adds Cloudflare's frame."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            at = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(at.query).items()}
            passed = "passed=1" in (self.headers.get("Cookie") or "")
            check = at.path == "/check" and not passed
            self.send_response(403 if check else 200 if at.path in (*ORDINARY, "/check") else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if check and q.get("header") != "0":
                self.send_header("cf-mitigated", "challenge")
            self.end_headers()
            body = ORDINARY.get(at.path, REAL if at.path == "/check" else "")
            if check:
                body = (f"<title>{q.get('title', 'Just a moment...')}</title>{MARKUP}<script>"
                        "const pass = () => {document.cookie = 'passed=1'; location.reload()};"
                        + (f"setTimeout(pass, {float(q['after']) * 1000});" if "after" in q else "")
                        + "</script>")
                if "box" in q:
                    body += "<iframe src=https://challenges.cloudflare.com/x></iframe>"
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def daemon(tmp_path_factory):
    if not shutil.which("google-chrome") and not shutil.which("google-chrome-stable"):
        pytest.skip("needs channel Chrome")
    run = IsolatedDaemon(tmp_path_factory.mktemp("checks"), {"VIBATCHIUM_MAX_EPHEMERAL": "4"}).start()
    yield run
    run.stop()


def _explore_all(daemon, urls):
    def one(url):
        t0 = time.monotonic()
        out = daemon.call("explore", {"url": url, "screenshot": "never"}, timeout=120)
        assert out["ok"], out
        return out["result"], time.monotonic() - t0
    with ThreadPoolExecutor(len(urls)) as pool:
        return list(pool.map(one, urls))


def _is_real(out):
    return (out["title"], out["status"]) == ("The real page", 200) and "Real text" in out["text"] \
        and not {"walled", "blocked", "hint", "advice"} & set(out)


def test_explore_waits_until_the_check_is_over(daemon, site):
    outs = _explore_all(daemon, [
        f"{site}/check?after=3", f"{site}/check?after=6&header=0", f"{site}/check?after=12",
        f"{site}/check?after=6&title=Nur einen Moment…".replace(" ", "%20")])
    for (out, _), after in zip(outs, (3, 6, 12, 6), strict=True):
        assert _is_real(out), out
        assert out.get("check_waited_ms", 0) < after * 1000, (after, out)
    # `go` takes a part of the time first. On a slow machine only this one surely has some left.
    assert outs[2][0]["check_waited_ms"] > 1000, outs[2]


def test_explore_gives_the_status_of_the_page_it_read(daemon, site):
    """This check is over before `go` returns: the title is the real one, the 403 is the check's."""
    [(out, took), (plain, _), (poem, poem_took)] = _explore_all(
        daemon, [f"{site}/check?after=0.7", f"{site}/real", f"{site}/ordinary"])
    assert _is_real(out), out
    assert took < 12
    assert _is_real(plain) and "check_waited_ms" not in plain
    assert "poem" in poem["text"] and "check_waited_ms" not in poem and poem_took < 12
    # Its title is enough to be marked. The advice has no command for a session that is gone.
    assert poem["walled"] == "cloudflare" and poem["session"] not in poem["advice"]


def test_a_check_that_never_ends_doesnt_hold_up_the_others(daemon, site):
    with ThreadPoolExecutor(1) as pool:
        four = pool.submit(_explore_all, daemon, [f"{site}/check"] * 4)
        time.sleep(4)       # they have all four places now
        [(fifth, _)] = _explore_all(daemon, [f"{site}/real"])
        checks = four.result()
    for out, took in checks:
        assert out["blocked"] is True and out["walled"] == "cloudflare" and out["status"] == 403, out
        assert 19_000 < out["check_waited_ms"] < 26_000 and took < 45, (took, out)
        assert "still there after 2" in out["advice"], out
        # This session is deleted: a command for it can't work.
        assert out["session"] not in out["advice"] and "vb show by-hand --url" in out["advice"]
    assert _is_real(fifth) and fifth["queued_ms"] > 3000, fifth


def test_go_returns_at_once_and_its_advice_works(daemon, site):
    t0 = time.monotonic()
    out = daemon.call("go", {"url": f"{site}/check?after=7"}, session="g1")["result"]
    assert time.monotonic() - t0 < 6.5 and out["walled"] == "cloudflare" and out["blocked"]
    wait = re.search(r'`vb --session g1 wait fn "(.+?)" --timeout (\d+)`', out["advice"])
    assert out["advice"].index("wait fn") < out["advice"].index("person"), out["advice"]
    assert "nodriver" not in out["advice"]
    assert daemon.call("wait_fn", {"expr": wait[1], "timeout_ms": int(wait[2])}, session="g1")["ok"]
    assert "Real text" in daemon.call("text", {"settle": True}, session="g1")["result"]["text"]


def test_reddits_check_is_blocked_although_it_has_status_200(daemon, site):
    for cmd, session in (("go", "r1"), ("explore", None)):
        out = daemon.call(cmd, {"url": f"{site}/reddit"}, session=session)["result"]
        assert out["status"] == 200 and out["blocked"] is True and out["walled"] == "reddit", out
        assert "HTTP 200" not in out["hint"] and "tick the box" in out["advice"], out
        assert "signed in to Reddit" in out["advice"] and "check_waited_ms" not in out
        out = daemon.call(cmd, {"url": f"{site}/post"}, session=session)["result"]
        assert not {"blocked", "walled", "hint"} & set(out), out
    daemon.call("go", {"url": f"{site}/reddit"}, session="r1")
    out = daemon.call("expect", {"screenshot": "never"}, session="r1")["result"]
    assert out["passed"] is False and out["failures"][0]["actual"] == "reddit-walled", out


def test_reddits_title_has_to_begin_with_it():
    assert is_walled(REDDIT, 200) == is_walled(f"  {REDDIT.upper()} ", 200) == "reddit"
    for title in ("Prove your humanity : r/x", f"Why do I see '{REDDIT}'? : r/help", "Reddit"):
        assert is_walled(title, 200) is None, title


def _in_process(site, monkeypatch, steps):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    _in_a_daemon(site, steps)


def test_a_check_that_ends_just_before_the_text_is_read(site, monkeypatch):
    """The verdict and the text have to be about the same page."""
    monkeypatch.setattr(checkwait, "LIMIT_S", 0.5)

    async def steps(do, entry):
        handlers = entry.daemon._handlers
        read, reads = handlers["text"], []

        async def text(d, args):
            reads.append(1)
            if len(reads) == 1:
                async with entry.session.page.expect_navigation():
                    await entry.session.page.evaluate("document.getElementById('b').click()")
            return await read(d, args)
        handlers["text"] = text
        await entry.session.page.context.add_init_script(
            "addEventListener('DOMContentLoaded', () => {const b = document.createElement('button');"
            "b.id = 'b'; b.onclick = () => {document.cookie = 'passed=1'; location.reload()};"
            "document.body.append(b)})")
        out = (await do("explore", url=f"{site}/check", screenshot="never", keep_open=True))["result"]
        assert _is_real(out), out
        assert out["check_waited_ms"] >= 500 and len(reads) == 2
    _in_process(site, monkeypatch, steps)


@pytest.mark.parametrize("box", [True, False])
def test_the_wait_ends_early_if_a_person_has_to_click(site, monkeypatch, box):
    monkeypatch.setattr(checkwait, "LIMIT_S", 7.0)

    async def steps(do, entry):
        async def frame(route):     # Cloudflare's box is in a closed shadow root
            await route.fulfill(content_type="text/html", body=(
                "<div id=d></div><script>d.attachShadow({mode: 'closed'}).innerHTML = "
                f"'<p>Verifying</p>{'<input type=checkbox>' if box else ''}'</script>"))
        await entry.session.context.route("https://challenges.cloudflare.com/**", frame)
        out = (await do("explore", url=f"{site}/check?box=1", screenshot="never"))["result"]
        assert out["blocked"] and out["walled"] == "cloudflare"
        assert (out["check_waited_ms"] < 5000) is box, out
        assert ("wants a click" in out["advice"]) is box, out
        # `explore` has closed the session, so there is nothing left to close.
        assert "vb show vbtest-lost" in out["advice"] and "session close" not in out["advice"]
    _in_process(site, monkeypatch, steps)


def test_no_title_of_a_page_gets_into_a_command():
    from vibatchium.daemon.handlers import _wall_advice
    for title in ("Just a moment' $(x)", 'Just a moment`x`', "Just a moment\"; x", "a" * 99):
        advice = _wall_advice("cloudflare", url="https://x.test/?a=1&b=2", name="s", prof="s", title=title)
        assert "wait fn" not in advice and title not in advice and "wait first" in advice
        assert "'https://x.test/?a=1&b=2'" in advice

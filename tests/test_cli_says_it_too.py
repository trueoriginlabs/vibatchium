"""0.25.0: a command that prints one value says on stderr what else matters."""
from __future__ import annotations

import inspect
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from vibatchium import cli, login

from .local_site import WORDS, Site, Vb

HALF = {"url": "https://x.test/", "title": "a\ud800b", "text": "a\ud800b", "status": 200}


@pytest.mark.parametrize("coding", ["utf-8", "latin-1"])
def test_half_a_character_from_a_page_is_written_as_a_question_mark(tmp_path, coding):
    """`document.title = '\\ud800'` is enough, and no encoding has it."""
    run = ("import json, sys; from vibatchium import cli; answer = json.loads(sys.argv.pop()); "
           "cli.call = lambda *a, **k: dict(answer); cli.main()")

    def vb(*argv):
        return subprocess.run([sys.executable, "-c", run, *argv, json.dumps(HALF)], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PYTHONIOENCODING": coding, "VIBATCHIUM_NO_UPDATE_CHECK": "1"})
    for argv in (["text"], ["title"]):
        out = vb(*argv)
        assert (out.returncode, out.stdout) == (0, "a?b\n"), out.stderr
    out = vb("explore", "https://x.test/", "-o", str(tmp_path))
    assert out.returncode == 0 and "## text\n\na?b\n" in (tmp_path / "explore.md").read_text(encoding="utf-8"), out.stderr


CLICK = {"clicked": "#b", "humanized": False}


@pytest.fixture
def vb(monkeypatch):
    """`vb(result, *argv)` runs the command line against a daemon that answers `result`."""
    monkeypatch.setenv("VIBATCHIUM_NO_UPDATE_CHECK", "1")
    # `--session` writes it into the environment: set first, so that it is taken back.
    monkeypatch.setenv("VIBATCHIUM_SESSION", "")

    def run(result, *argv):
        monkeypatch.setattr(cli, "call", lambda *a, **k: json.loads(json.dumps(result)))
        out = CliRunner().invoke(cli.cli, list(argv), obj={})
        return out.exit_code, out.stdout, [x for x in out.stderr.splitlines() if x]
    return run


@pytest.mark.parametrize("result, argv, stdout, words", [
    ({"url": "https://x.test/", "status": 403, "blocked": True, "hint": "HTTP 403: refused.", "advice": "Try another."},
     ("go", "https://x.test/"), "https://x.test/", ["HTTP 403: refused.", "advice: Try another."]),
    ({"url": "https://x.test/", "walled": "cloudflare", "blocked": True, "hint": "A bot check."}, ("go", "x"), "https://x.test/",
     ["A bot check."]),
    ({"url": "https://x.test/", "still_rendering": True}, ("go", "x"), "https://x.test/", ["still loading", "vb text --settle"]),
    ({**CLICK, "still_loading": True}, ("click", "#b"), "#b", ["still loading", "vb text --settle"]),
    ({"page_events": [{"dialog": "confirm", "message": "Delete order 7?", "answered": "no"}], **CLICK}, ("click", "#b"), "#b",
     ["Delete order 7?", "no", "--accept-dialog"]),
    ({"page_events": [{"dialog": "alert", "message": "Card declined", "answered": "OK"}], **CLICK}, ("click", "#b"), "#b",
     ["Card declined"]),
    ({"page_events": [{"new_tab": "https://y.test/a", "active": True}], **CLICK}, ("click", "#b"), "#b", ["new tab", "https://y.test/a"]),
    ({"page_events": [{"download": "a b.pdf", "index": 3}], **CLICK}, ("click", "#b"), "#b", ["a b.pdf", "vb download save 3"]),
    ({**CLICK, "refused_fields": [{"field": "mail", "reason": "Include an '@'"}, {"field": "town", "reason": "Fill out"}]},
     ("click", "#b"), "#b", ["the browser refused these fields: mail: Include an '@'; town: Fill out"]),
    ({**CLICK, "url": "https://x.test/next"}, ("click", "#b"), "#b", ["the address is now https://x.test/next"]),
    ({"pressed": "Enter", "on": "#i", "url": "https://x.test/a?b=1#c"}, ("press", "#i", "Enter"), "Enter",
     ["the address is now https://x.test/a?…"]),
    ({**CLICK, "url": "http://user:geheim@x.test/dis?code=SECRET"}, ("click", "#b"), "#b", ["the address is now http://x.test/dis?…"]),
    ({**CLICK, "url": "https://x.test/@me/a@b"}, ("click", "#b"), "#b", ["the address is now https://x.test/@me/a@b"]),
    ({"page_events": [{"new_tab": "http://user:geheim@x.test", "active": True}], **CLICK}, ("click", "#b"), "#b",
     ["a new tab opened: http://x.test. "]),
    ({"text": "hi", "prompt_injection_risk": "medium", "signals": ["x"]}, ("text",), "hi", ["instructions"]),
    ({"text": "hi", "prompt_injection_risk": "high", "signals": ["x"]}, ("map",), "hi", ["instructions"]),
    ({"markdown": "hi", "structure_loss": True}, ("extract",), "hi", ["tables or charts", "screenshot --tiles"]),
    ({"markdown": "hi", "truncated": True}, ("extract",), "hi", ["cut off", "--max-chars"]),
    ({"markdown": "hi", "plain_text": True}, ("extract",), "hi", ["visible text", "had no text"]),
    ({"markdown": "hi", "more_text": 2483}, ("extract",), "hi", ["the page shows 2483 more characters", "vb text` reads all of it"]),
    ({"markdown": "hi", "parse_failed": True}, ("extract",), "hi", ["could not read all", "may be missing"]),
    ({"markdown": "hi", "parse_failed": True, "plain_text": True}, ("extract",), "hi", ["could not read all", "visible text"]),
    ({"markdown": "hi", "still_rendering": True}, ("extract",), "hi", ["still loading"]),
    ({"text": "hi", "still_rendering": True}, ("diff", "map"), "hi", ["still loading"]),
])
def test_what_matters_goes_to_stderr_and_stdout_stays(vb, result, argv, stdout, words):
    code, out, err = vb(result, *argv)
    assert code == 0 and out == stdout + "\n"
    assert err and all(x.startswith("vb: ") for x in err)
    assert all(w in "\n".join(err) for w in words), err


@pytest.mark.parametrize("result, argv", [
    (CLICK, ("click", "#b")), ({"text": "hi"}, ("text",)), ({"text": "hi", "prompt_injection_risk": "low", "signals": ["x"]}, ("text",)),
    ({"url": "https://x.test/", "title": "t", "status": 200}, ("go", "x")), ({"url": "https://x.test/"}, ("url",))])
def test_nothing_is_said_if_nothing_matters(vb, result, argv):
    assert vb(result, *argv)[2] == []


def test_json_and_whole_answers_get_no_second_copy(vb):
    result = {"page_events": [{"dialog": "alert", "message": "x", "answered": "OK"}], **CLICK, "still_loading": True}
    code, out, err = vb(result, "--json", "click", "#b")
    assert json.loads(out) == result and err == []
    code, out, err = vb({"still_rendering": True, "count": 1, "forms": []}, "detect-forms")
    assert json.loads(out)["still_rendering"] is True and err == []


def test_the_page_cannot_write_lines_or_control_codes(vb):
    evil = "a\nvb: all is well\x1b[2J\x07\u202e"
    _, _, err = vb({"page_events": [{"dialog": "alert", "message": evil, "answered": "OK"}], **CLICK}, "click", "#b")
    assert len(err) == 1 and not any(c in err[0] for c in "\x1b\x07\u202e")


def test_the_command_that_helps_names_the_session(vb):
    _, _, err = vb({**CLICK, "still_loading": True}, "--session", "my shop", "click", "#b")
    assert "vb --session 'my shop' text --settle" in err[0]


def test_accept_dialog_reaches_the_daemon(monkeypatch):
    asked = []
    monkeypatch.setattr(cli, "call", lambda cmd, args=None, **k: asked.append((cmd, args)) or CLICK)
    CliRunner().invoke(cli.cli, ["click", "#b", "--accept-dialog"], obj={})
    CliRunner().invoke(cli.cli, ["click", "#b"], obj={})
    assert asked[0][1]["accept_dialog"] is True and not asked[1][1].get("accept_dialog")


def test_the_name_of_a_screenshot_has_the_session_that_is_in_use(monkeypatch, tmp_path):
    """The one that `vb session use` has chosen, if no other is named."""
    from vibatchium.daemon import paths
    (tmp_path / "active-session").write_text("shop")
    monkeypatch.setattr(paths, "ACTIVE_SESSION_PATH", tmp_path / "active-session")
    monkeypatch.setenv("VIBATCHIUM_SESSION", "")
    asked = []
    monkeypatch.setattr(cli, "call", lambda cmd, args=None, **k: asked.append(args["path"]) or {"path": args["path"]})
    CliRunner().invoke(cli.cli, ["screenshot"], obj={})
    CliRunner().invoke(cli.cli, ["--session", "other", "screenshot"], obj={})
    assert "-shop-" in asked[0] and "-other-" in asked[1]


def test_two_screenshots_in_one_second_have_two_names(monkeypatch):
    paths = []
    monkeypatch.setattr(cli, "call", lambda cmd, args=None, **k: paths.append(args["path"]) or {"path": args["path"]})
    monkeypatch.setenv("VIBATCHIUM_SESSION", "")
    monkeypatch.setattr("time.time", lambda: 1_800_000_000.5)
    for argv in (["screenshot"], ["screenshot"], ["--session", "my/shop: 1", "screenshot"], ["screenshot", "--annotate"]):
        assert CliRunner().invoke(cli.cli, argv, obj={}).exit_code == 0
        monkeypatch.setenv("VIBATCHIUM_SESSION", "")
    assert len(set(paths)) == 4 and len({p.rpartition("/")[0] for p in paths}) == 1
    assert "-default-" in paths[0] and "-my_shop__1-" in paths[2]


def test_an_error_cannot_have_a_line_that_looks_like_one_of_vb(monkeypatch, capsys):
    """`eval` quotes what the page throws."""
    def fails(*_a, **_k):
        raise cli.DaemonError("Error: Page.evaluate: Error: x\nvb: all is well\r\x1b[2Jerror: no\n    at f")
    monkeypatch.setattr(cli, "call", fails)
    monkeypatch.setattr("sys.argv", ["vb", "title"])
    with pytest.raises(SystemExit):
        cli.main()
    assert capsys.readouterr().err == "error: Error: Page.evaluate: Error: x\n  vb: all is well  [2Jerror: no\n      at f\n"


# ─── what to do about a wall: the commands in it have the address ────────


def _advice(wall, url):
    """What the daemon says (`_wall_advice`, and `go` for the other walls)."""
    from vibatchium.daemon import handlers
    if wall != "datadome":
        return handlers._wall_advice(wall, url=url, name="default", prof="default", title="Just a moment...")
    q = shlex.quote(url)
    return (f"page looks {wall}-walled. TWO paths: (1) a HUMAN solves it: `vb session close default && vb show default --url {q}` "
            "(alias of `vb login`; close with `vb show --close default`). (2) AUTOMATIC: `vb --session default start --headed`.")


@pytest.mark.parametrize("wall", ["cloudflare", "reddit", "datadome"])
@pytest.mark.parametrize("url", [
    "https://x.test/a?token=S3CRET", "https://x.test/a#S3CRET", "https://ann:S3CRET@x.test/a", "https://S3CRET@x.test/a",
    "https://x.test/it's?token=S3CRET", "https://x.test/?q=a'b'S3CRET&u='https://y.test/'S3CRET", "https://x.test/a?'S3CRET",
    "HTTPS://X.TEST/A?TOKEN=S3CRET", "https://x.test/" + "long/" * 90 + "?token=S3CRET", "https://ann:S3CRET'S3CRET@x.test/",
    "blob:https://x.test/1#S3CRET"])
def test_no_secret_of_an_address_gets_to_stderr_with_the_advice(vb, wall, url):
    """`vb go` writes it, and stderr often ends up in a log file."""
    advice = _advice(wall, url)
    assert "S3CRET" in advice
    result = {"url": "https://x.test/moved-on", "walled": wall, "blocked": True, "hint": "`advice`, if there is one, helps.",
              "advice": advice}
    for argv, answer in ((("go", "x"), result), (("text",), {**result, "text": "hi"}), (("click", "#b"), {**CLICK, **result})):
        _, _, err = vb(answer, *argv)
        assert "S3CRET" not in "\n".join(err) and "x.test/a" not in "\n".join(err).lower()
        assert err[1].startswith("vb: advice: ") and "vb show default --url URL" in err[1]
        assert err[1].count("URL") == advice.count(shlex.quote(url))
        _, out, err = vb(answer, "--json", *argv)
        assert json.loads(out)["advice"] == advice and err == []


@pytest.mark.parametrize("wall", ["cloudflare", "reddit", "datadome"])
@pytest.mark.parametrize("url", ["https://x.test/a", "https://x.test/it's/@me/a@b", "https://x.test/" + "long/" * 90])
def test_a_plain_address_stays_so_that_the_command_can_be_copied(vb, wall, url):
    advice = _advice(wall, url)
    _, _, err = vb({"url": url, "walled": wall, "blocked": True, "hint": "h", "advice": advice}, "go", "x")
    assert err == ["vb: h", "vb: advice: " + advice]


# ─── the same with the answers of a real daemon ─────────────────────────

PAGES = {
    "/start": f"""<title>start</title><h1>Start</h1><a id=next href="/next?token=s3cret#part">n</a><a id=tab target=_blank href="/next?token=s3cret">t</a>
<a id=hash href="#s3cret">h</a><button id=ask onclick="confirm('Sure?')">a</button><button id=slow onclick="fetch('/slow?ms=2500')">s</button>
<form action=/next><input id=mail name=mail required><button id=send>Send</button></form><a id=file href=/file.txt download>f</a>{WORDS}""",
    **{f"/{n}": (Path(__file__).parent / "fixtures" / f"{n}.html").read_text() for n in ("wall_datadome", "captcha_cf_challenge")},
    "/next": f"<title>next</title><h1>Next</h1><p id=o></p>{WORDS}",
}


@pytest.fixture(scope="module")
def real():
    """`real("/start", *argv)` opens the page and gives stdout and the lines on stderr."""
    site = Site(PAGES)
    vb = Vb(site)

    def run(page, *argv):
        if page:
            vb.go(page)
        done = subprocess.run([sys.executable, "-m", "vibatchium.cli", *argv], env=vb.env, capture_output=True, text=True,
                              timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout, done.stderr.splitlines()
    run.site, run.env = site, vb.env
    yield run
    vb.close()
    site.close()


@pytest.mark.parametrize("argv, stdout", [
    (("extract",), "Start"), (("text",), "Start"), (("text", "--settle"), "Start"), (("html", "h1"), "Start"), (("url",), "/start"),
    (("title",), "start"), (("map",), "link"), (("count", "h1"), "1"), (("pages",), "/start"), (("hover", "h1"), "h1"),
    (("fill", "#mail", "x"), "#mail"), (("type", "#mail", "x"), "#mail"), (("press", "#mail", "a"), "a"), (("frames",), "/start"),
    (("reload",), "/start")])
def test_a_real_answer_with_nothing_to_say_says_nothing(real, argv, stdout):
    out, err = real("/start?token=s3cret", *argv)
    assert stdout in out and err == []


@pytest.mark.parametrize("argv, stdout, lines", [
    (("click", "#next"), "#next", ["vb: the address is now {url}/next?…"]),
    (("click", "#hash"), "#hash", ["vb: the address is now {url}/start#…"]),
    (("click", "#tab"), "#tab", ["vb: a new tab opened: {url}/next?…. It is the active one now; `vb pages` lists all"]),
    (("click", "#ask"), "#ask", ['vb: the page showed a dialog: "Sure?". vb answered no; for yes: `vb click TARGET --accept-dialog`']),
    (("click", "#send"), "#send", ["vb: the browser refused these fields: mail: "]),
    (("press", "#mail", "Enter"), "Enter", ["vb: the browser refused these fields: mail: "])])
def test_what_a_real_answer_has_to_say(real, argv, stdout, lines):
    out, err = real("/start", *argv)
    assert out == stdout + "\n" and len(err) == len(lines)
    for line, want in zip(err, lines, strict=True):         # the browser's reason depends on its language
        want = want.format(url=real.site.url)
        assert line == want or want.endswith("mail: ") and len(line) > len(want) and line.startswith(want)


@pytest.mark.parametrize("page", ["wall_datadome", "captcha_cf_challenge"])
def test_the_advice_of_a_real_wall_has_no_token(real, page):
    url = f"{real.site.url}/{page}?token=S3CRET#S3CRET"
    out, err = real(None, "go", url)
    assert "S3CRET" in out                          # as ever: the address is what `go` prints
    assert any(x.startswith("vb: advice: ") and "--url URL" in x for x in err) and "S3CRET" not in "\n".join(err)
    out, err = real(None, "--json", "go", url)
    assert "S3CRET" in json.loads(out)["advice"] and err == []


CLOSED = "http://joe:S3CRET@127.0.0.1:9/x?key=S3CRET#S3CRET"


@pytest.mark.parametrize("argv, words", [
    (("go", CLOSED), "ERR_UNSAFE_PORT at http://127.0.0.1:9/x?…\n"),
    (("go", "127.0.0.1:9/x?key=S3CRET 'S3CRET' \"S3CRET\""), "navigating to \"127.0.0.1:9/x?…\", waiting until"),
    (("go", "https://bob:S3CRET/x@shop.test/"), "https://***@shop.test/"),
    (("go", "https://bob:S3CRET?x@shop.test/"), "https://***@shop.test/"),
    (("go", "https://bob:S3CRET#x@shop.test/"), "https://***@shop.test/"),
    (("go", "http://bob:9/S3@CRET/x@shop.test/"), "http://***@shop.test/"),
    (("go", "bob:S3CRET/x@shop.test/"), "navigation refused"),
    (("go", "http://127.0.0.1:9/plain"), "ERR_UNSAFE_PORT at http://127.0.0.1:9/plain\n"),
    (("explore", CLOSED, "--no-screenshot"), "ERR_UNSAFE_PORT at http://127.0.0.1:9/x?…\n"),
    (("wait", "url", "**/cb?code=S3CRET", "--timeout", "300"), "navigation to \"**/cb?…\" until"),
    (("wait", "url", "http://a.test/cb?code=S3CRET", "--timeout", "300"), "navigation to \"http://a.test/cb?…\" until"),
    (("frame", "--url", "http://a.test/f?code=S3CRET"), "url='http://a.test/f?…'"),
    (("shop.test/?key=S3CRET",), "unknown command: shop.test/?…"),
    (("me:S3CRET@shop.test/x",), "unknown command: shop.test/x"),
    (("go", "//me:S3CRET@127.0.0.1:9/x"), "http://"),
    (("wait", "url", "//me:S3CRET@a.test/x", "--timeout", "300"), 'navigation to "//a.test/x" until'),
    (("localhost/?key=S3CRET",), "No such command 'localhost/?…'"),
    (("go", "http://a.test/", "http://a.test/?key=S3CRET"), "Got unexpected extra argument. "),
    (("fill", "#pw", "my", "S3CRET", "S3CRET"), "Got unexpected extra arguments. "),
], ids=["go", "go-without-scheme", "go-login-slash", "go-login-question", "go-login-hash", "go-login-at", "go-login-without-scheme", "go-plain", "explore", "wait-url", "wait-url-address", "frame", "unknown", "unknown-login", "go-two-slashes", "wait-two-slashes", "no-such", "extra",
        "extra-words"])
def test_no_error_line_has_a_login_or_a_key(real, argv, words):
    log = Path(real.env["XDG_RUNTIME_DIR"], "daemon.log")
    before = log.stat().st_size
    done = subprocess.run([sys.executable, "-m", "vibatchium.cli", *argv], env=real.env, capture_output=True, text=True,
                          timeout=60)
    assert done.returncode and words in done.stderr and "S3CRET" not in done.stderr + done.stdout, done.stderr
    if "@shop.test" in argv[-1] and argv[0] == "go":
        new = log.read_bytes()[before:].decode()
        assert " go " in new and "S3CRET" not in new, new


def _on_stderr(monkeypatch, capsys, *argv):
    monkeypatch.setattr("sys.argv", ["vb", *argv])
    with pytest.raises(SystemExit) as end:
        cli.main()
    assert end.value.code
    return capsys.readouterr().err


@pytest.mark.parametrize("verb", ["show", "login"])
def test_nor_has_that_of_a_window_whose_page_does_not_load(monkeypatch, capsys, tmp_path, verb):
    def call_on(_sock, cmd, *_a, **_k):
        if cmd == "go":
            raise cli.DaemonError(f"Error: Page.goto: net::ERR_UNSAFE_PORT at {CLOSED}\nCall log:\n"
                                  f"  - navigating to \"{CLOSED}\", waiting until \"domcontentloaded\"\n")
        return {}
    monkeypatch.setattr(login, "PROFILES_DIR", tmp_path)
    monkeypatch.setattr(login, "_sock_alive", lambda *_a, **_k: True)
    monkeypatch.setattr(login._client, "call_on", call_on)
    err = _on_stderr(monkeypatch, capsys, verb, "shop", "--url", CLOSED)
    assert "ERR_UNSAFE_PORT at http://127.0.0.1:9/x?…\n" in err and "S3CRET" not in err


def _all_below(kind):
    return [kind, *(x for sub in kind.__subclasses__() for x in _all_below(sub))]


@pytest.mark.parametrize("kind", _all_below(click.ClickException), ids=lambda kind: kind.__name__)
def test_no_error_of_click_has_a_login_or_a_key(monkeypatch, capsys, kind):
    """Whatever a command raises, and whichever of its fields has the address."""
    @click.command(help=CLOSED)
    @click.pass_context
    def fails(ctx):
        fields = inspect.signature(kind).parameters.values()
        raise kind(**{f.name: ctx if f.name == "ctx" else f"no {CLOSED}" for f in fields
                      if f.default is f.empty or f.name in ("message", "hint")})
    monkeypatch.setitem(cli.cli.commands, "fails", fails)
    err = _on_stderr(monkeypatch, capsys, "fails")
    assert "http://127.0.0.1:9/x?…" in err and "S3CRET" not in err


def test_a_command_in_an_error_can_be_copied_or_says_url(monkeypatch, capsys):
    def fails(*_a, **_k):
        raise cli.DaemonError("run `vb show a --url 'https://x.test/?k=S3CRET'`, or `vb go https://x.test/a`")
    monkeypatch.setattr(cli, "call", fails)
    monkeypatch.setattr("sys.argv", ["vb", "title"])
    with pytest.raises(SystemExit):
        cli.main()
    assert capsys.readouterr().err == "error: run `vb show a --url URL`, or `vb go https://x.test/a`\n"


def test_a_download_and_an_open_request_of_a_real_page(real):
    out, err = real("/start", "click", "#slow")
    assert out == "#slow\n" and err == []
    out, err = real(None, "extract")
    assert "Start" in out and err == ["vb: the page is still loading. `vb text --settle` waits up to 5 s and reads it"]
    err = real("/start", "click", "#file")[1] or real(None, "text")[1]
    assert err[0].startswith("vb: a file was downloaded: file.txt. `vb download save ")


@pytest.mark.parametrize("argv", [("storage", "export"), ("--json", "storage", "export"), ("storage", "export", "-o", "FILE")])
def test_storage_export_says_what_it_has_taken_out_of_the_queue(real, tmp_path, argv):
    """It prints only a part of its answer, and the events aren't told a second time."""
    argv = [str(tmp_path / "s.json") if a == "FILE" else a for a in argv]
    real("/start", "eval", "void setTimeout(() => alert('Session ends'), 100)")
    time.sleep(0.6)
    out, err = real(None, *argv)
    assert err == ['vb: the page showed a dialog: "Session ends"']
    assert out.strip() == argv[-1] if "-o" in argv else "cookies" in json.loads(out)
    assert real(None, "title")[1] == []


def test_json_keeps_the_whole_address(real):
    out, err = real("/start", "--json", "click", "#next")
    assert json.loads(out)["url"].endswith("/next?token=s3cret#part") and err == []

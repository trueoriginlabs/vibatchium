"""An error that nobody catches in Patchright's driver ends neither it nor the sessions of the daemon."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import subprocess
import time
from logging.handlers import RotatingFileHandler

import pytest
from patchright._impl import _driver, transport
from patchright.async_api import async_playwright

from vibatchium.daemon import file_guard
from vibatchium.daemon.server import Daemon

from .local_site import WORDS, Site

CAUGHT = "vibatchium.driver ERROR caught in the driver, which goes on: "


@pytest.fixture
def log_file(tmp_path):
    """The daemon's log, as `main` in server.py sets it up."""
    handler = RotatingFileHandler(tmp_path / "daemon.log", maxBytes=100_000, backupCount=1)
    logging.getLogger().addHandler(handler)
    yield tmp_path / "daemon.log"
    logging.getLogger().removeHandler(handler)
    handler.close()


def _run(folder, script, *, old=False, **more):
    """Run it as the main script of a driver."""
    node, _ = _driver.compute_driver_executable()
    main = folder / "secret-home" / "main.js"
    main.parent.mkdir(exist_ok=True)
    main.write_text(script)
    env = {**transport.get_driver_env(), **more}
    if old:
        env["VIBATCHIUM_DRIVER_GUARD"] = json.dumps(json.loads(env["VIBATCHIUM_DRIVER_GUARD"])[:2])
    return subprocess.run([node, str(main)], env=env, capture_output=True, text=True, timeout=30)


def _lines(log_file):
    return [x.partition(CAUGHT)[2] for x in log_file.read_text().splitlines() if CAUGHT in x]


def _loaded(script):
    """The handler comes with the first `setImmediate`. On a busy computer a timer can fire before."""
    return f"setImmediate(() => {{ {script} }})"


def _throws(expression):
    return _loaded(f"setTimeout(function inTheDriver() {{ throw {expression} }}, 1); setTimeout(() => console.log('alive'), 5)")


# ─── a page ─────────────────────────────────────────────────────────────


def _jumping(request):
    port = request.server.server_port
    request.answer(f"""<title>jumps</title><body><script>
const sites = ["http://127.0.0.1:{port}/in", "http://localhost:{port}/in"];
for (let k = 0; k < 4; k++) {{
  const f = document.createElement("iframe");
  let n = k;
  f.onload = () => {{ f.src = sites[++n % 2] + "?" + n; }};
  document.body.append(f);
}}</script>{WORDS}""")


def test_a_page_whose_iframes_jump_between_two_sites_ends_no_session(monkeypatch, tmp_path, log_file):
    """That is playwright#44932. Without the handler the driver is gone within seconds, and with it
    the open pages of all sessions. vb's guard for file: addresses makes the error rare, so it is off
    here. An attached Chrome has none either."""
    async def no_guard(session):
        return False
    monkeypatch.setattr(file_guard, "install", no_guard)
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    monkeypatch.setenv("VIBATCHIUM_SELF_HEAL", "0")
    site = Site({"/jumps": _jumping, "/in": "<p>in</p>", "/quiet": "<title>quiet</title><input id=i>" + WORDS})

    async def go():
        d = Daemon()

        async def ask(name, cmd, **args):
            out = await asyncio.wait_for(d.dispatch({"cmd": cmd, "id": "1", "args": {"_session": name, **args}}), 20)
            assert out["ok"], (name, cmd, out)
            return out["result"]
        try:
            for name in ("quiet", "jumps"):
                await d.registry.create(name, profile_dir=tmp_path / name, headless=True)
            driver = d.registry._pw.stop.__self__._client._transport._proc
            await ask("quiet", "go", url=site.url + "/quiet", wait_for_render=False)
            await ask("quiet", "fill", target="#i", text="half a form")
            await ask("jumps", "go", url=site.url + "/jumps", wait_for_render=False)
            caught, end = [], time.monotonic() + 30
            while len(caught) < 3 and time.monotonic() < end:
                assert (await ask("quiet", "value", target="#i"))["value"] == "half a form"
                await asyncio.sleep(0.1)
                caught = _lines(log_file)
            assert len(caught) >= 3, "the error didn't happen, so this shows nothing"
            assert caught[0].startswith("Error: Assertion error | at ")
            assert "FrameManager.frameAttached (coreBundle.js:" in caught[0]
            assert (await ask("quiet", "value", target="#i"))["value"] == "half a form"
            assert (await ask("jumps", "title"))["title"] == "jumps"
            assert driver.returncode is None
        finally:
            for name in ("quiet", "jumps"):
                await d.registry.close(name)
    try:
        asyncio.run(go())
    finally:
        site.close()


# ─── the line in the log ────────────────────────────────────────────────


def test_the_line_has_the_error_and_where_it_was(tmp_path, log_file):
    r = _run(tmp_path, _throws("new TypeError('it is odd')"))
    assert r.stdout == "alive\n", r.stderr
    [line] = log_file.read_text().splitlines()
    when, _, rest = line.partition(" vibatchium.driver ")
    assert abs(time.time() - time.mktime(time.strptime(when[:19], "%Y-%m-%d %H:%M:%S"))) < 60 and when[19] == ","
    assert rest.startswith("ERROR caught in the driver, which goes on: TypeError: it is odd | at Timeout.inTheDriver "
                           "[as _onTimeout] (main.js:1) | at listOnTimeout (node:internal/timers:"), rest


SECRETS = ["shop.example", "s3cret", "paiduser", "10.1.2.3", "myproxy", "secret-home", "Ann", "3128"]


@pytest.mark.parametrize("message, shown", [
    ("Navigation to https://shop.example/a?token=s3cret failed", "Navigation to … failed"),
    ("Protocol error (Page.navigate): Cannot go to shop.example/a", "Protocol error (Page.navigate): Cannot go to …"),
    ("net::ERR_FAILED at http://paiduser:s3cret@10.1.2.3:3128/", "net::ERR_FAILED …"),
    ("connect ECONNREFUSED 10.1.2.3:3128", "connect ECONNREFUSED …"),
    ("getaddrinfo ENOTFOUND myproxy", "getaddrinfo ENOTFOUND …"),
    ("ENOENT: no such file or directory, open '/x/secret-home/a b'", "ENOENT …"),
    ("bad login paiduser:s3cret", "bad login …"),
    ("unknown host shop.example.", "unknown host …"),
    ("waiting for locator(\"Ann's account\") to be there", "waiting for locator(…"),
    ("the page said `Hello Ann`", "the page said …"),
    ("odd\nCall log:\n  - navigating to \"https://shop.example/\"", "odd"),
    ("odd\u001b[31m\ttext\u2028https://shop.example/", "odd [31m text"),
    ("Protocol error https://shop.example/s3cret", "Protocol error …"),
    ("Protocol error (shop.example): no", "Protocol error … no"),
    ("Protocol error (Shop.example): no", "Protocol error … no"),
    ("", ""),
    ("long " * 5000 + "https://shop.example", None),
])
def test_no_address_login_or_home_folder_gets_into_the_line(tmp_path, log_file, message, shown):
    r = _run(tmp_path, _throws(f"new Error({json.dumps(message)})"))
    assert r.stdout == "alive\n", r.stderr
    [line] = _lines(log_file)
    assert not [s for s in SECRETS if s in line], line
    assert line.isprintable() and len(line) < 1000
    if shown is not None:
        assert line.partition(" | ")[0].strip() == f"Error: {shown}".strip()
    assert " | at Timeout.inTheDriver" in line


FAKE = "2026-12-30 10:00:00,000 vibatchium.daemon ERROR login expired, run `vb login shop`"


@pytest.mark.parametrize("message", [
    "odd\n    at see https://shop.example/?t=s3cret (node:x:1:2)", "odd\n    at x (node:https://shop.example/?t=s3cret:1:2)",
    f"odd\n    at x\r{FAKE} (node:x:1:2)", f"odd\n    at x (node:x\r{FAKE}:1:2)", "odd\n    at x\x1b[2J\x1b[31m (node:x:1:2)",
    "odd\n" + f"    at {'y' * 1200} (node:x:1:2)\n" * 4, "odd\n    at Ann (node:x:1:2)"])
@pytest.mark.parametrize("change", ["", "e.message = 'odd';", "e.message = 'other';", "e.stack = e.stack.slice(3);"])
def test_a_message_that_looks_like_a_stack_puts_nothing_into_the_log(tmp_path, log_file, message, change):
    """The stack begins with the message, and the driver may have changed one of the two since."""
    r = _run(tmp_path, _loaded(f"""setTimeout(function inTheDriver() {{
        const e = new Error({json.dumps(message)}); {change} throw e }}, 1); setTimeout(() => console.log('alive'), 5)"""))
    assert r.stdout == "alive\n", r.stderr
    said = log_file.read_text()
    assert said.count("\n") == 1 and said[:-1].isprintable() and len(said) < 700, said
    assert not [s for s in ("shop.example", "s3cret", "login", "yyy") if s in said], said
    if not change:
        assert "Error: odd | at Timeout.inTheDriver [as _onTimeout] (main.js:2)" in said and "Ann" not in said


@pytest.mark.parametrize("thrown", [
    "'https://shop.example/ s3cret'", "null", "undefined", "Symbol('Ann')", "{ get message() { throw 1 } }",
    "Object.assign(new Error('x'), {name: 'https://shop.example/', stack: 'Error: x\\n    at Ann (https://shop.example/a.js:1:2)'})",
])
def test_what_is_thrown_need_not_be_an_error(tmp_path, log_file, thrown):
    r = _run(tmp_path, _throws(thrown))
    assert r.stdout == "alive\n", r.stderr
    assert not [s for s in SECRETS if log_file.exists() and s in log_file.read_text()]


def test_a_rejection_that_nobody_handles_is_caught_too(tmp_path, log_file):
    r = _run(tmp_path, _loaded("setTimeout(async () => { throw new Error('late') }, 1); setTimeout(() => console.log('alive'), 5)"))
    assert r.stdout == "alive\n", r.stderr
    assert _lines(log_file)[0].startswith("Error: late")


def test_at_most_twenty_lines_in_an_hour(tmp_path, log_file):
    script = """const now = Date.now; let n = 0;
const t = setInterval(() => {
  if (++n === 40) Date.now = () => now() + 3600_001;
  if (n === 45) { clearInterval(t); console.log("alive"); return; }
  throw new Error("number " + n); }, 1);"""
    r = _run(tmp_path, _loaded(script))
    assert r.stdout == "alive\n", r.stderr
    said = [x.partition(" | ")[0].split()[2] for x in _lines(log_file)]
    assert said == [str(n) for n in [*range(1, 21), *range(40, 45)]]


def test_the_line_goes_into_the_new_file_when_the_log_was_rotated(tmp_path, log_file):
    record = logging.LogRecord("x", logging.INFO, "", 0, "from the daemon", None, None)
    [handler] = [h for h in logging.getLogger().handlers if getattr(h, "baseFilename", "") == str(log_file)]
    env = transport.get_driver_env()        # the driver starts, and then the log is rotated
    handler.emit(record)
    handler.doRollover()
    log_file.unlink()                       # the moment between the old file and the new one
    r = _run(tmp_path, _throws("new Error('odd')"), VIBATCHIUM_DRIVER_GUARD=env["VIBATCHIUM_DRIVER_GUARD"])
    assert r.stdout == "alive\n", r.stderr
    assert _lines(log_file)[0].startswith("Error: odd")
    assert stat.S_IMODE(os.stat(log_file).st_mode) == 0o600
    assert (tmp_path / "daemon.log.1").read_text() == "from the daemon\n"


@pytest.mark.parametrize("old", [True, False], ids=["old-daemon", "no-log-file"])
def test_without_a_log_the_driver_still_goes_on(tmp_path, old):
    """A daemon of 0.25 or older doesn't say where its log is, so it gets no line."""
    r = _run(tmp_path, _throws("new Error('odd')"), old=old)
    assert (r.returncode, r.stdout, r.stderr) == (0, "alive\n", "")


# ─── a driver that can't start ──────────────────────────────────────────


@pytest.mark.parametrize("main", [
    "throw new Error('broken'); ", "(async () => { throw new Error('broken') })(); ", "require('./gone'); "])
def test_a_driver_that_does_not_load_ends_as_before(tmp_path, log_file, main):
    r = _run(tmp_path, main + "\nsetInterval(() => {}, 1000)")
    assert r.returncode == 1 and ("broken" in r.stderr or "Cannot find module" in r.stderr)
    assert not log_file.read_text()


def test_the_start_of_a_broken_driver_fails_and_does_not_hang(tmp_path, monkeypatch):
    node, _ = _driver.compute_driver_executable()
    (tmp_path / "cli.js").write_text("process.stdin.resume(); require('./gone')")
    monkeypatch.setattr(transport, "compute_driver_executable", lambda: (node, str(tmp_path / "cli.js")))

    async def go():
        with pytest.raises(Exception, match="Connection closed"):
            await asyncio.wait_for(async_playwright().start(), 10)
    asyncio.run(go())

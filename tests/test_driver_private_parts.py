"""Where vb uses names of Patchright that aren't public: they change without a word in an update."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import time

import pytest

from vibatchium.daemon import browser, file_chooser

from tests.local_site import WORDS, Site, Vb
from tests.test_right_page_right_element import _in_a_daemon, site  # noqa: F401


ENDS = {"killed": "", "by itself": "process.exit(0)",
        "pipe closed, but it hangs": "require('fs').closeSync(1); while (true);"}


@pytest.mark.parametrize("way", ENDS)
def test_a_dead_driver_is_noticed_at_once_and_replaced(site, monkeypatch, tmp_path, way):  # noqa: F811
    if ENDS[way]:
        (tmp_path / "ends.cjs").write_text(f"process.on('SIGUSR2', () => {{ {ENDS[way]} }});")
        monkeypatch.setenv("NODE_OPTIONS", f'--require "{tmp_path}/ends.cjs"')
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")

    async def steps(do, entry):
        registry = entry.daemon.registry
        assert (await do("go", path="/other"))["ok"]
        dead = registry._pw
        assert await registry._ensure_pw() is dead
        driver = dead.stop.__self__._client._transport._proc.pid
        os.kill(driver, signal.SIGUSR2 if ENDS[way] else signal.SIGKILL)
        try:
            began = time.monotonic()
            assert not (await do("text"))["ok"]
            assert (await do("go", path="/inner"))["ok"] and "Inner" in str(await do("text"))
            assert registry._pw is not dead and time.monotonic() - began < 20
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(driver, signal.SIGKILL)
    _in_a_daemon(site, steps)


def test_chrome_confirms_that_it_waits_for_a_file_dialog(tmp_path, caplog):
    """Without the confirmation, a click right after `upload_next` can come too early. A page that is
    busy for a while shows whether it is Chrome's answer or only the driver's."""
    caplog.set_level(logging.DEBUG, file_chooser.log.name)

    async def go():
        s = await browser.launch_session(tmp_path / "p", headless=True)
        await s.page.evaluate("void setTimeout(() => { const t = Date.now(); while (Date.now() - t < 500); }, 20)")
        await asyncio.sleep(0.1)
        start = time.monotonic()
        assert file_chooser.install(s)
        await file_chooser.ready(s)
        assert time.monotonic() - start > 0.2
        await browser.close_session(s)
    asyncio.run(go())
    assert "not confirmed" not in caplog.text


FIELDS = """<input id=i><select id=s><option value=0>0<option value=1>1</select><input type=checkbox id=c>
<button id=b onclick="document.title = 'hit'">b</button>"""
OPEN = "<script>const d = (document.querySelector('x-box')?.shadowRoot ?? document).querySelector('dialog'); d.showModal()</script>"
DIALOGS = {      # whether a person can use it
    "a dialog in an inert part": (True, f"<div inert><dialog>{FIELDS}</dialog></div>{OPEN}"),
    "in a web component": (True, f"<div inert><x-box><template shadowrootmode=open><dialog>{FIELDS}</dialog></template></x-box></div>{OPEN}"),
    "with a component in it": (True, f"<div inert><dialog><x-in><template shadowrootmode=open>{FIELDS}</template></x-in></dialog></div>{OPEN}"),
    "a dialog that is inert itself": (False, f"<dialog inert>{FIELDS}</dialog>{OPEN}"),
    "an inert part of a dialog": (False, f"<div inert><dialog><div inert>{FIELDS}</div></dialog></div>{OPEN}"),
    "a dialog that isn't modal": (False, f"<div inert><dialog open>{FIELDS}</dialog></div>"),
    "an inert part": (False, f"<div inert>{FIELDS}</div>"),
}


@pytest.fixture(scope="module")
def dialogs():
    own = Site({f"/{n}": f"<title>{n}</title>{WORDS}{html}" for n, (_, html) in enumerate(DIALOGS.values())})
    vb = Vb(own)
    yield vb
    vb.close()
    own.close()


@pytest.mark.parametrize("what", DIALOGS)
def test_an_open_dialog_can_be_used_where_a_person_can(dialogs, what):
    vb, usable = dialogs, DIALOGS[what][0]
    for cmd, args in (("fill", {"target": "#i", "text": "a"}), ("select", {"target": "#s", "value": "1"}),
                      ("check", {"target": "#c"}), ("click", {"target": "#b"})):
        if cmd == "select" and not usable:
            continue        # it waits for 30 s
        vb.go(f"/{list(DIALOGS).index(what)}")
        if usable:
            vb(cmd, **args, timeout_ms=3000)
        else:
            assert "ignores all input" in vb.error(cmd, **args, timeout_ms=1200)
    assert (vb("title")["title"] == "hit") is usable

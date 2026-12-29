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

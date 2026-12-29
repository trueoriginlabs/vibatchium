"""Where vb uses names of Patchright that aren't public: they change without a word in an update."""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from vibatchium.daemon import browser, file_chooser
from vibatchium.daemon.registry import SessionRegistry


def test_a_dead_driver_is_replaced(tmp_path):
    async def go():
        registry = SessionRegistry()
        dead = await registry._ensure_pw()
        assert await registry._ensure_pw() is dead
        os.kill(dead.stop.__self__._client._transport._proc.pid, signal.SIGKILL)
        for _ in range(100):
            if (new := await registry._ensure_pw()) is not dead:
                break
            await asyncio.sleep(0.05)
        s = await browser.launch_session(tmp_path / "p", headless=True, pw=new)
        assert await s.page.evaluate("1 + 1") == 2
        await browser.close_session(s)
        await registry._maybe_stop_pw()
    asyncio.run(go())


def test_chrome_confirms_that_it_waits_for_a_file_dialog(tmp_path, caplog):
    """Without the confirmation, a click right after `upload_next` can come too early."""
    caplog.set_level(logging.DEBUG, file_chooser.log.name)

    async def go():
        s = await browser.launch_session(tmp_path / "p", headless=True)
        assert file_chooser.install(s)
        await file_chooser.ready(s)
        await browser.close_session(s)
    asyncio.run(go())
    assert "not confirmed" not in caplog.text

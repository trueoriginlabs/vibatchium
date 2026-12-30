"""Small changes to Patchright's driver, made while it loads.

``install()`` has every driver this process starts load ``driver_guard.cjs``, which holds the
changes. If a new Patchright has written a line differently, that change isn't made: the driver
runs as it is, and the log says what ``MISSING`` has for it. The script also writes errors into the
daemon's log that would have ended the driver.
"""
from __future__ import annotations

import json
import logging
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

try:
    from patchright._impl import transport
except ImportError:     # too old: the daemon doesn't start, see updates.why_no_daemon
    transport = None

log = logging.getLogger("vibatchium.driver_guard")

_SCRIPT = Path(__file__).with_name("driver_guard.cjs")
_report = None      # the newest driver's open file; the script writes its answer to it

MISSING = {
    "forms": "while a route is set, going back to the answer to a form sends the form again",
    "auth": "behind a proxy with a login, a website that asks for a password leaves the page waiting",
    "iframe": "the crash of an iframe, such as an ad, ends the page for vb",
    "refs": "after `attach`, the refs of a page that Chrome has kept don't work",
    "inert": "an open dialog can't be used if it is in a part of the page that is `inert`",
    "tabs": "in a tab that an extension or another program has opened, commands can wait until their limit",
}


def install() -> None:
    """Have every driver started from now on load the script. Safe to repeat."""
    if transport is None:
        return
    plain = transport.get_driver_env
    if getattr(plain, "guarded", False):
        return

    def guarded_env() -> dict:
        global _report
        # Not the fonts: a font that never loads would cost the picture. See settle.picture.
        env = {**plain(), "PW_TEST_SCREENSHOT_NO_FONTS_READY": "1"}
        # Open until the next driver starts, which closes and deletes it.
        _report = None
        if not _SCRIPT.is_file():       # Node would refuse to start at all
            return env
        try:
            _report = tempfile.NamedTemporaryFile(prefix="vb-driver-guard-", buffering=0)
            _report.write(b"?")     # takes the space now, so the answer will fit
        except OSError:             # temp folder full or read-only: no answer, but the changes are made
            _report = None
        logs = [h.baseFilename for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
        env["VIBATCHIUM_DRIVER_GUARD"] = json.dumps(
            [_report and _report.name, env.get("NODE_OPTIONS"), True, logs[0] if logs else None])
        # In a quoted value Node drops each backslash and takes what follows as it is.
        script = '"' + str(_SCRIPT).replace("\\", "\\\\").replace('"', '\\"') + '"'
        env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --require {script}".strip()
        return env

    guarded_env.guarded = True
    transport.get_driver_env = guarded_env


def check() -> None:
    """Log what the newest driver couldn't change. Ask right after starting it: the next driver's
    answer replaces this one."""
    answer, more = "?", []
    if _report is not None:
        _report.seek(0)
        answer, *more = _report.read().decode().split("\n")
    if answer != "ok":
        log.warning("Patchright's driver runs without vibatchium's changes: %s",
                    "it did not load them, or could not say so" if answer == "?" else answer)
    for line in more:
        what, _, found = line.partition(": ")
        log.warning("%s: %s", MISSING.get(what, what), found)

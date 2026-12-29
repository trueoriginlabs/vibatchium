"""Small changes to Patchright's driver, made while it loads.

``install()`` has every driver this process starts load ``driver_guard.cjs``, which holds the
changes. If a new Patchright has written a line differently, that change isn't made: the driver
runs as it is, and the log says what ``MISSING`` has for it.
"""
from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

# Older Patchrights don't have this module, and give a proxy's login to any website that asks for
# one. So the daemon doesn't start on them, for example after a `git pull` without an install.
from patchright._impl import transport

log = logging.getLogger("vibatchium.driver_guard")

_SCRIPT = Path(__file__).with_name("driver_guard.cjs")
_report = None      # the newest driver's open file; the script writes its answer to it

MISSING = {
    "forms": "while a route is set, going back to the answer to a form sends the form again",
    "auth": "behind a proxy with a login, a website that asks for a password leaves the page waiting",
    "iframe": "the crash of an iframe, such as an ad, ends the page for vb",
}


def install() -> None:
    """Have every driver started from now on load the script. Safe to repeat."""
    plain = transport.get_driver_env
    if getattr(plain, "guarded", False):
        return

    def guarded_env() -> dict:
        global _report
        env = plain()
        # Open until the next driver starts, which closes and deletes it.
        _report = None
        if not _SCRIPT.is_file():       # Node would refuse to start at all
            return env
        try:
            _report = tempfile.NamedTemporaryFile(prefix="vb-driver-guard-", buffering=0)
            _report.write(b"?")     # takes the space now, so the answer will fit
        except OSError:             # temp folder full or read-only: no answer, but the changes are made
            _report = None
        env["VIBATCHIUM_DRIVER_GUARD"] = json.dumps([_report and _report.name, env.get("NODE_OPTIONS"), True])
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

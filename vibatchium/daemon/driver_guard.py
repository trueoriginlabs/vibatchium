"""Keep a proxy's login away from websites, the driver alive when a tab closes at once, and a form
from being sent again.

Patchright's driver answers every login prompt with the proxy's username and
password, so any website that asks for a password gets them (playwright#43326;
fixed in Playwright 1.65, not yet in Patchright's Python builds). ``install()``
has every driver this process starts load ``driver_guard.cjs``, which changes
that. The script reports whether it found the lines to change. Whoever starts a
driver keeps that answer with it (``login_safe``), and ``launch_session`` uses a
proxy with a login only on a driver that said "ok". More lines in the report say which
of the other changes didn't work. They only get into the log.
"""
from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

try:
    from patchright._impl import _transport
except ImportError:         # renamed in Playwright 1.65; only a proxy login is refused then
    _transport = None

log = logging.getLogger("vibatchium.driver_guard")

_SCRIPT = Path(__file__).with_name("driver_guard.cjs")
_report = None      # the newest driver's open file; the script writes its answer to it

MISSING = {
    "tabs": "a tab that closes at once can end this driver, and all sessions with it",
    "forms": "while a route is set, going back to the answer to a form sends the form again",
}

REFUSED = (
    "this session's proxy has a login, and vibatchium could not load the fix that "
    "stops Patchright from handing that login to any website that asks for a "
    "password. Not starting it. Check that the temp folder isn't full, then install the "
    "Patchright version vibatchium asks for (`vb update`, or `uv pip install -e .` in a "
    "git checkout) and restart with `vb shutdown`. If that doesn't help, reinstall "
    "patchright. A proxy that needs no login works either way."
)


def install() -> None:
    """Have every driver started from now on load the script. Safe to repeat."""
    plain = getattr(_transport, "get_driver_env", None)
    if plain is None or getattr(plain, "guarded", False):
        return

    def guarded_env() -> dict:
        global _report
        env = plain()
        # Open until the next driver starts, which closes and deletes it.
        _report = None
        if not _SCRIPT.is_file():       # Node would refuse to start at all
            return env
        try:
            report = tempfile.NamedTemporaryFile(prefix="vb-driver-guard-", buffering=0)
            report.write(b"?")      # takes the space now, so the answer will fit
        except OSError:
            # Temp folder full or read-only. Browsing must go on, so start the driver as
            # it is: with no report, active() is False and only a proxy login is refused.
            return env
        _report = report
        env["VIBATCHIUM_DRIVER_GUARD"] = json.dumps([report.name, env.get("NODE_OPTIONS")])
        # In a quoted value Node drops each backslash and takes what follows as it is.
        script = '"' + str(_SCRIPT).replace("\\", "\\\\").replace('"', '\\"') + '"'
        env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --require {script}".strip()
        return env

    guarded_env.guarded = True
    _transport.get_driver_env = guarded_env


def active() -> bool:
    """Did the newest driver load the script, and did it find the lines to change that
    keep a proxy login safe? Ask once, right after starting it: the next driver's answer
    replaces this one, and what is missing goes to the log."""
    answer, more = "not loaded", []
    if _report is not None:
        _report.seek(0)
        answer, *more = _report.read().decode().split("\n")
    if answer != "ok":
        log.warning("a proxy login would reach websites through this driver: %s", answer)
    for line in more:
        what, _, found = line.partition(": ")
        log.warning("%s: %s", MISSING.get(what, what), found)
    return answer == "ok"

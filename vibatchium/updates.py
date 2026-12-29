"""Tell people that their agent uses vibatchium, and when a newer version is out.

The daemon asks PyPI once a day (`ask_pypi`) and saves the answer. The CLI and
the MCP server only read that file, so they never wait for the network.

Nothing here may reach a website: no name in a page, a header or a window.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from . import __version__
from .daemon.paths import CONFIG_DIR, STATE_DIR, secure_write

PYPI_URL = "https://pypi.org/pypi/vibatchium/json"
ANSWER_FILE = STATE_DIR / "update.json"
SHOWN_DIR = STATE_DIR / "update-shown"
OFF_FILE = CONFIG_DIR / "no-update-check"
_DAY = 86400
# Every release names the oldest version without a known security hole as a link
# label in pyproject.toml, so one request answers both questions.
_SAFE_LABEL = re.compile(r"Oldest safe version: (\S+)")

_BANNER = r"""
 __   __ ____    vibatchium {version}
 \ \ / /| __ )   the open-source browser behind your agent
  \ V / |  _ \   github.com/trueoriginlabs/vibatchium
   \_/  |____/
"""


def banner(version: str = __version__) -> str:
    return _BANNER.format(version=version).strip("\n") + "\n"


def parse(version) -> tuple[int, ...] | None:
    """`1.2.3` as numbers. Anything else is None: the text comes from the network
    and ends up in front of an agent, so only plain numbers get through."""
    if isinstance(version, str) and re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,5}){2}", version):
        return tuple(int(n) for n in version.split("."))
    return None


def _yes(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false", "no", "off")


def switched_off() -> bool:
    return (any(_yes(k) for k in ("VIBATCHIUM_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER",
                                  "DO_NOT_TRACK", "CI"))
            or OFF_FILE.exists() or is_editable())


def is_editable() -> bool:
    """Installed with `pip install -e`: `git pull` updates it, not PyPI."""
    try:
        from importlib.metadata import Distribution
        durl = Distribution.from_name("vibatchium").read_text("direct_url.json")
        return bool(durl and '"editable":true' in durl.replace(" ", ""))
    except Exception:  # noqa: BLE001
        return False


def driver_too_old() -> bool:
    """Patchright from before 1.65, for example after a `git pull` without an install. It gives a
    proxy's login to any website that asks for one, so the daemon doesn't start on it."""
    from importlib.util import find_spec
    return find_spec("patchright._impl.transport") is None


def installed_extras() -> str:
    """`[all]` or the like: the extras of which every package is installed. Nobody keeps a note of
    them, and an install that doesn't name them leaves their packages as old as they are."""
    from importlib.metadata import PackageNotFoundError, distribution, requires
    needs: dict[str, set[str]] = {}
    try:
        lines = requires("vibatchium") or []
    except PackageNotFoundError:        # only its folder is there, for example by PYTHONPATH
        return ""
    for line in lines:
        if m := re.fullmatch(r"([\w.-]+).*extra == ['\"]([\w-]+)['\"].*", line):
            needs.setdefault(m[2], set()).add(m[1])

    def there(name: str) -> bool:
        try:
            return bool(distribution(name))
        except ImportError:
            return False
    have = {extra: names for extra, names in needs.items() if all(map(there, names))}
    most = sorted(e for e, names in have.items() if not any(names < more for more in have.values()))
    return f"[{','.join(most)}]" if most else ""


def repair_command() -> str:
    """Installs the packages that this version needs."""
    if not is_editable():
        return "vb update"
    from importlib.util import find_spec
    exe = shlex.quote(sys.executable)
    pip = f"{exe} -m pip install" if find_spec("pip") else f"uv pip install --python {exe}"
    return f"{pip} -e {shlex.quote(str(Path(__file__).resolve().parents[1]) + installed_extras())}"


def why_no_daemon() -> str | None:
    """The reason if the daemon can't start here, with the command that repairs it."""
    if not driver_too_old():
        return None
    return ("the installed Patchright is too old for this version of vibatchium, so the daemon doesn't "
            f"start. This installs the right one: {repair_command()}")


def is_uvx() -> bool:
    """Run through `uvx`: the environment is uv's cache, `vb update` can't change it."""
    parts = Path(sys.prefix).resolve().parts
    return any(p.startswith(("archive-v", "environments-v")) for p in parts)


# ─── daemon side ────────────────────────────────────────────────────────────

def _read_answer() -> dict:
    try:
        data = json.loads(ANSWER_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ask_pypi_if_due() -> None:
    """At most one request a day per machine. Never raises."""
    try:
        if switched_off():
            return
        old = _read_answer()
        asked, now = old.get("asked"), time.time()
        # A date in the future means the clock was wrong once: ask again.
        if isinstance(asked, (int, float)) and 0 <= now - asked < _DAY:
            return
        # Written before asking, so a failure also waits until tomorrow.
        secure_write(ANSWER_FILE, json.dumps({**old, "asked": now}))
        secure_write(ANSWER_FILE, json.dumps({"asked": now, **_ask_pypi()}))
    except Exception:  # noqa: BLE001
        pass


def _ask_pypi() -> dict:
    import urllib.request
    # No version and no id: PyPI learns the address and the name of the package.
    req = urllib.request.Request(PYPI_URL, headers={"User-Agent": "vibatchium"})
    with urllib.request.urlopen(req, timeout=5) as r:
        info = json.loads(r.read(5_000_000))["info"]
    safe = next((m.group(1) for label in (info.get("project_urls") or {})
                 if (m := _SAFE_LABEL.fullmatch(label))), None)
    return {"latest": info["version"], "safe": safe}


# ─── CLI and MCP side ───────────────────────────────────────────────────────

def available() -> dict | None:
    """The newer version, or None. Reads the saved answer, nothing else."""
    if switched_off():
        return None
    saved = _read_answer()
    mine, latest, safe = (parse(v) for v in (_on_disk(), saved.get("latest"),
                                             saved.get("safe")))
    if not mine or not latest or latest <= mine:
        return None
    security = bool(safe and mine < safe)
    new = saved["latest"]
    have = ".".join(map(str, mine))
    # uvx fetches the new version; stopping the daemon is what puts it to use.
    how = "uvx vibatchium@latest shutdown" if is_uvx() else "vb update"
    text = (f"vibatchium {have} has a known security hole. Version {new} fixes it."
            if security else f"vibatchium {new} is out. This machine has {have}.")
    return {"installed": have, "available": new, "security": security, "command": how,
            "note": f"{text} `{how}` installs it and closes open browser sessions, "
                    f"so the user decides when. To turn this off: touch {OFF_FILE}"}


def _on_disk() -> str:
    """The installed version. An MCP server that was running during `vb update` is
    older than that, and must not go on warning about itself."""
    try:
        from importlib.metadata import version
        disk = version("vibatchium")
    except Exception:  # noqa: BLE001
        disk = ""
    return max(__version__, disk, key=lambda v: parse(v) or (0,))


TERMINAL = "terminal"


def unattended() -> bool:
    """An agent that nobody watches (`claude -p`, the SDK): a notice would be wasted.
    MCP servers get the second variable only."""
    return (os.environ.get("CLAUDE_CODE_SESSION_ATTENDED") == "0"
            or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"))


def agent_session() -> str | None:
    """The agent session we run in, or None. Some agents only say that they are one."""
    if unattended():
        return None
    return next((v for k in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CURSOR_AGENT",
                             "GEMINI_CLI", "AI_AGENT") if (v := os.environ.get(k))), None)


def claim(update: dict, reader: str) -> bool:
    """Count one showing; False when there were enough. A security release: once a
    day at the terminal and once a day for agents. Any other: once at the terminal,
    and in three agent sessions, since a subagent or a cut-off output can swallow one."""
    where = TERMINAL if reader == TERMINAL else "agent"
    name = f"{update['available']}-{where}"
    try:
        SHOWN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if update["security"]:
            name += time.strftime("-%Y%m%d")
        elif where == "agent":
            if len(list(SHOWN_DIR.glob(f"{name}-*"))) >= 3:
                return False
            name += "-" + hashlib.sha256(reader.encode()).hexdigest()[:16]
        (SHOWN_DIR / name).touch(mode=0o600, exist_ok=False)
        return True
    except OSError:    # shown already, or nowhere to write it down: stay silent
        return False


def once_for(reader: str | None) -> dict | None:
    """The notice for this reader, if it is due. Counts as shown from now on."""
    if not reader:
        return None
    update = available()
    return update if update and claim(update, reader) else None

"""Is a saved session still signed in? `vb login NAME --check` asks, only when told to.

`vb login NAME --url URL --signed-in TARGET` remembers the page and something on it that
only a signed-in user sees. The check looks at that page and nothing else. A person hears
about it once, until a check finds the session signed in again.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import time
from pathlib import Path
from urllib.parse import urlsplit

from .daemon import elements
from .daemon.backends import is_walled
from .daemon.paths import CONFIG_DIR, secure_write
from .daemon.settle import bounded, wait_settled
from .proxy import mask_userinfo

FILE = "login-check.json"
# Only the owner can put it there: vb has no command for it, and agents can't write here.
NOTIFY_PROGRAM = CONFIG_DIR / "notify"
NOTIFY_TIMEOUT_S = 10
WAIT_S = 10          # for what a signed-in user sees, once the page has settled
LIMIT_S = 60         # for the whole look: a job's session waits meanwhile
EXIT_CODES = {"ok": 0, "needs_login": 3, "wrong_account": 4, "unknown": 5}


def save(profile_dir: Path, url: str, signed_in: str, account: str | None) -> None:
    secure_write(profile_dir / FILE, json.dumps(
        {"url": url, "signed_in": signed_in, "account": account, "told": False}))


def is_ours(profile_dir: Path, profiles_dir: Path) -> bool:
    """Is this a folder directly in vb's profiles folder? An agent may start a session on a
    folder of its own, and a check in there would be the agent's words to the owner."""
    try:
        return profile_dir.resolve().parent == profiles_dir.resolve()
    except OSError:
        return False


def load(profile_dir: Path) -> dict | None:
    try:
        doc = json.loads((profile_dir / FILE).read_text())
        return doc if doc["url"] and doc["signed_in"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def set_told(profile_dir: Path, told: bool) -> None:
    doc = load(profile_dir)
    if doc is not None and bool(doc.get("told")) != told:
        secure_write(profile_dir / FILE, json.dumps({**doc, "told": told}))


def moved(asked: str, now: str) -> bool:
    """Did the site send us to another page? `www.`, a final slash and the query don't count."""
    def key(url):
        u = urlsplit(url)
        return (u.hostname or "").removeprefix("www."), u.path.rstrip("/"), u.fragment
    return key(asked) != key(now)


def message(profile: str, conf: dict, status: str, *, running: str | None) -> str:
    """The one line for the person, with a command that works as it stands, unless its address may
    hold a login. `running`: the session that has the profile open now, so that no window could."""
    url = conf["url"]
    login = f"vb login {shlex.quote(profile)} --url {shlex.quote(url) if mask_userinfo(url) == url else 'URL'}"
    if running:
        login = f"vb session close {shlex.quote(running)} && {login}"
    what = ("sign in again" if status == "needs_login"
            else f"signed in, but not as {conf['account']}. Sign in again")
    return f"{profile}: {what} with `{login}`"


def _own_program(path: Path) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    return (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
            and not st.st_mode & 0o022 and os.access(path, os.X_OK))


async def deliver(text: str) -> str | None:
    """Give the person `text`: None when that worked, otherwise why not."""
    if NOTIFY_PROGRAM.exists():
        if not _own_program(NOTIFY_PROGRAM):
            return (f"{NOTIFY_PROGRAM} is not used: it has to be an executable file of yours "
                    f"that nobody else can change")
        cmd, given = [str(NOTIFY_PROGRAM)], text.encode()
    elif desktop := shutil.which("notify-send"):
        cmd, given = [desktop, "--", "vibatchium", text], b""
    else:
        return f"there is no {NOTIFY_PROGRAM} and no desktop notification"
    label = Path(cmd[0]).name
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return f"{label} did not start ({type(exc).__name__})"
    try:
        await asyncio.wait_for(proc.communicate(given), NOTIFY_TIMEOUT_S)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)     # and whatever it started
        await proc.wait()
        return f"{label} did not finish within {NOTIFY_TIMEOUT_S} s"
    return None if proc.returncode == 0 else f"{label} ended with an error ({proc.returncode})"


async def _visible(locator) -> bool:
    """Is any match visible? The first one may be a hidden entry of a mobile menu."""
    try:
        return await bounded(locator.filter(visible=True).first.is_visible(), "sign-in check", 3)
    except Exception:  # noqa: BLE001 — navigating or busy: not visible now
        return False


async def _asks_for_password(page) -> bool:
    return any(await asyncio.gather(
        *(_visible(f.locator('input[type="password"]')) for f in page.frames)))


async def look(page, conf: dict) -> tuple[str, str]:
    """`judge` with a limit for the whole look."""
    try:
        async with asyncio.timeout(LIMIT_S) as clock:
            return await judge(page, conf)
    except TimeoutError:
        if not clock.expired():
            raise
        return "unknown", f"the check took longer than {LIMIT_S} s"


async def judge(page, conf: dict) -> tuple[str, str]:
    """(status, reason) from one look at the page. The reason holds nothing from the page."""
    try:
        resp = await page.goto(conf["url"], wait_until="domcontentloaded", timeout=30_000)
    except Exception as exc:  # noqa: BLE001 — the text of the error repeats the address
        code = re.search(r"net::(ERR_\w+)", str(exc))
        return "unknown", f"the page did not load ({code[1] if code else type(exc).__name__})"
    await wait_settled(page)
    target = elements.resolve_target(page, None, conf["signed_in"])
    want = (conf.get("account") or "").casefold()
    deadline = time.monotonic() + WAIT_S
    while True:
        asks = await _asks_for_password(page)
        # A login page can hold the same words: "Account" is in "Create account".
        seen = await _visible(target) and not (asks and moved(conf["url"], page.url))
        text = None
        if seen:
            if not want:
                return "ok", "signed in"
            with contextlib.suppress(Exception):
                text = (await bounded(page.inner_text("body", timeout=5000), "page text")).casefold()
            if text is not None and want in text:
                return "ok", "signed in"
        # Only now: some pages show their login form for a moment.
        if time.monotonic() > deadline:
            break
        await asyncio.sleep(0.3)
    if seen:
        if text is None:
            return "unknown", "the text of the page could not be read, so neither could the account"
        return "wrong_account", "signed in, but the page doesn't show the expected account"
    title = ""
    with contextlib.suppress(Exception):
        title = await bounded(page.title(), "page title")
    if wall := is_walled(title, None):
        return "unknown", f"a bot check ({wall}) is in the way"
    if asks:
        return "needs_login", "the page asks for a password"
    if resp is not None and resp.status >= 400:
        return "unknown", f"the site answered with an error ({resp.status})"
    if moved(conf["url"], page.url):
        return "needs_login", "the site sent the browser to another page"
    return "unknown", ("the page has neither what a signed-in user sees nor a password field; "
                       "its layout may have changed")

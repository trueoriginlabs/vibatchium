"""Pluggable stealth backends (Wave 5.4).

Two backends ship today:

- **patchright** (default): canonical Patchright stack — `launch_persistent_context`
  + `channel='chrome'` + headed + no-viewport. The 2026 Cloudflare benchmark
  (Paterson) puts it at 25 OK / 3 gated / 3 blocked across 31 targets.

- **nodriver** (optional, opt-in via `pip install vibatchium[nodriver]`): uses
  the `nodriver` library to spawn Chrome with its hardened launch flags
  (no chromedriver injection, expert-mode CDP), then vibatchium connects via
  Patchright `connect_over_cdp` for the action layer. Same 2026 benchmark:
  28 OK / 3 gated / 0 blocked — the only tool with zero hard blocks. Useful
  when Patchright hits Cloudflare Turnstile interactive challenges.

The two backends ALWAYS produce the same `BrowserSession` object, so every
existing handler keeps working unchanged — the difference is in *how* Chrome
was launched, not the API surface.

`Backend.auto` picks `patchright` by default and surfaces an advisory in the
response when a Cloudflare wall is detected (status 403 / "Just a moment"
title) suggesting the user re-launch with `--backend nodriver`.
"""
from __future__ import annotations

import logging
from pathlib import Path

from patchright.async_api import Playwright, async_playwright

from .settle import bounded
from .browser import (
    BrowserSession,
    attach_session,
    coherent_headless_ua,
    disk_cache_mb,
    launch_session,
)

log = logging.getLogger("vibatchium.backends")


VALID_BACKENDS = {"patchright", "nodriver", "auto"}
DEFAULT_BACKEND = "patchright"


# Page titles / status codes Cloudflare and DataDome serve when walling a
# scraper. Used by the `_go` handler's auto-escalation hint.
# A check goes away by itself or when a person solves it. The block page does neither.
CLOUDFLARE_CHECK_TITLES = (
    "just a moment",
    "verifying you are human",
    "checking your browser",
)
CLOUDFLARE_BLOCK_TITLE = "attention required"
CLOUDFLARE_TITLES = (*CLOUDFLARE_CHECK_TITLES, CLOUDFLARE_BLOCK_TITLE)
DATADOME_TITLES = (
    "blocked - datadome",
    "you've been blocked",
)
# PerimeterX / HUMAN block page titles. These are deliberately the FULL,
# distinctive phrasings PerimeterX serves — NOT a bare "access denied", which
# countless legit Akamai/IIS/nginx 403 pages also use. Matching the short form
# would false-positive on ordinary forbidden responses (see the bench's
# wall_control.html: a legit "Access Denied" that must read as cleared, not
# walled).
PERIMETERX_TITLES = (
    "access to this page has been denied",
    "please verify you are a human",
)
# Reddit's own check. The title has to begin with it: a post can have the last words in its title.
REDDIT_TITLE = "reddit - prove your humanity"
WALL_TITLES = CLOUDFLARE_TITLES + DATADOME_TITLES + PERIMETERX_TITLES + (REDDIT_TITLE,)


def is_walled(title: str, status: int | None) -> str | None:
    """Return a defender name if the response looks like a bot wall, else None.

    Used by `_go` to surface `cloudflare_walled: <defender>` in the result
    when a navigation seems blocked. Caller can then advise switching to the
    nodriver backend (which sometimes gets through where patchright doesn't).

    Detection is TITLE-ONLY by design (status 403/429 alone is too noisy to be
    conclusive — many legit responses use them). That makes this a best-effort
    *upper-bound* signal: a body- or iframe-rendered challenge with an innocuous
    <title> reads as cleared. `vb bench` labels its published pass-rate
    accordingly (an optimistic upper bound), and callers must not treat a None
    return as a hard guarantee the page was reachable.
    """
    if status == 403 or status == 429:
        # status alone isn't conclusive — many legit 403/429 responses exist
        pass
    tl = (title or "").lower()
    for needle in CLOUDFLARE_TITLES:
        if needle in tl:
            return "cloudflare"
    for needle in DATADOME_TITLES:
        if needle in tl:
            return "datadome"
    for needle in PERIMETERX_TITLES:
        if needle in tl:
            return "perimeterx"
    if tl.strip().startswith(REDDIT_TITLE):
        return "reddit"
    return None


# Kasada's check has no title and comes with status 200. Its script has the same path at every customer.
# Their ordinary pages load `p.js` from there, and scripts of their own.
_KASADA_JS = r"""() => {
  const all = [...document.scripts], outer = all.filter(s => s.src).map(s => new URL(s.src).pathname);
  return outer.length > 0 && all.some(s => !s.src && s.text.includes('KPSDK')) && outer.every(p =>
    p.endsWith('/149e9513-01fa-4fb0-aad4-566afd725d1b/2d206a39-8ed7-437e-a3be-862e0f06eea3/ips.js'));
}"""


async def check_page(page) -> str | None:
    """The defender, if the page is a check that can't be told by its title."""
    try:
        return "kasada" if await bounded(page.evaluate(_KASADA_JS), "check page", 2) else None
    except Exception:  # noqa: BLE001 — not known
        return None


async def launch_patchright_session(
    profile_dir: Path,
    *,
    headless: bool = False,
    pw: Playwright | None = None,
    proxy: dict | None = None,
    timezone_id: str | None = None,
    gpu: bool = False,
    gpu_node: str | None = None,
    device_scale_factor: float | None = None,
    viewport: dict | None = None,
    executable_path: str | None = None,
    persona: dict | None = None,
) -> BrowserSession:
    """Canonical Patchright launch (current default)."""
    kw = {"executable_path": executable_path} if executable_path else {}
    # persona is forwarded only when set, so a default launch calls
    # launch_session with exactly the pre-0.20 keyword set.
    if persona:
        kw["persona"] = persona
    return await launch_session(profile_dir, headless=headless, pw=pw,
                                proxy=proxy, timezone_id=timezone_id, gpu=gpu,
                                gpu_node=gpu_node,
                                device_scale_factor=device_scale_factor,
                                viewport=viewport, **kw)


def _nodriver_cdp_url(browser, requested_port: int) -> str:
    """Resolve the CDP endpoint a nodriver Browser is really listening on.

    Prefers the host/port nodriver reports on `browser.config`, falling back to
    the port we asked for when a version doesn't expose one. Kept separate from
    the launch so the version-tolerance is unit-testable without a browser.
    """
    cfg = getattr(browser, "config", None)
    host = getattr(cfg, "host", None) or "127.0.0.1"
    port = getattr(cfg, "port", None) or requested_port
    return f"http://{host}:{port}"


def nodriver_library():
    try:
        import nodriver
    except ImportError as exc:
        raise RuntimeError(
            "nodriver backend requires `pip install vibatchium[nodriver]`. "
            f"(import error: {exc})"
        ) from exc
    return nodriver


async def launch_nodriver_session(
    profile_dir: Path,
    *,
    headless: bool = False,
    pw: Playwright | None = None,
    proxy: dict | None = None,
    timezone_id: str | None = None,
    gpu: bool = False,
) -> BrowserSession:
    """Launch Chrome via nodriver, then connect Patchright over CDP.

    Why two-layer: nodriver's launcher avoids the chromedriver injection
    surface entirely and sets stealth flags that Patchright doesn't (or sets
    differently). Patchright then connects via `connect_over_cdp` so the
    daemon's existing handlers (which call Playwright APIs) keep working.
    Patchright's CDP-message patches still apply over CDP (per the project
    README — they're at the client protocol layer, not the launch layer).

    Requires `pip install vibatchium[nodriver]` (which pulls the `nodriver` lib).
    """
    uc = nodriver_library()
    profile_dir.mkdir(parents=True, exist_ok=True)
    log.info("nodriver launch persistent context profile=%s headless=%s",
             profile_dir, headless)
    # Pick a free port via OS — nodriver wants a concrete port
    import socket as _sk
    sk = _sk.socket()
    sk.bind(("127.0.0.1", 0))
    port = sk.getsockname()[1]
    sk.close()

    # nodriver supports proxy via browser_args; passing through.
    extra_args = []

    # 0.19.0: route ANGLE at the real GPU on this path too. nodriver builds its
    # own argv, so it never saw `launch_session`'s injection and every nodriver
    # launch silently came up on SwiftShader — which is itself a detection
    # signal, so the backend we document as the ESCALATION was scoring on a
    # handicap the default path doesn't have. Same flags, same gate
    # (`gpu and headless`) as the patchright path.
    #
    # NOT plumbed here: per-render-node pinning. That works by injecting an EGL
    # vendor env var into the browser process, and nodriver spawns Chrome from
    # the daemon's own environment — mutating os.environ around the spawn would
    # race every other session launching concurrently. Unpinned GPU is correct
    # and safe; de-twinning stays patchright-only until nodriver takes an env.
    if gpu and headless:
        from ..gpu import GPU_ANGLE_ARGS
        extra_args.extend(GPU_ANGLE_ARGS)
    if proxy:
        extra_args.append(f"--proxy-server={proxy['server']}")
        # 0.6.11: WebRTC leak guard MUST accompany the proxy on the nodriver
        # path too — without it a page can discover the real IP via STUN even
        # though HTTP is tunneled. The patchright path adds these in
        # launch_session; nodriver launches Chrome itself, so add them here.
        from ..proxy import webrtc_leak_guard_args
        extra_args.extend(webrtc_leak_guard_args(proxy["server"]))
        # nodriver doesn't auto-inject Basic-Auth — caller must pass an
        # auth-handling extension or use a proxy URL that includes inline creds.
        # For now, warn if username/password present.
        if proxy.get("username") or proxy.get("password"):
            log.warning("nodriver proxy doesn't support inline auth; "
                        "use a Chrome extension or IP-allowlisted proxy")
    # De-Headless the UA on the nodriver path too — nodriver launches Chrome
    # itself (bypasses launch_session), so it doesn't inherit the patchright
    # path's `--user-agent` flag. Same browser-wide flag via browser_args.
    # The clean-UA probe needs a live patchright driver; reuse the shared one,
    # or spin a throwaway just for the probe on a cold nodriver-first launch.
    if headless:
        probe_pw, own_probe_pw = pw, False
        if probe_pw is None:
            probe_pw = await async_playwright().start()
            own_probe_pw = True
        try:
            clean_ua = await coherent_headless_ua(probe_pw)
        finally:
            if own_probe_pw:
                await probe_pw.stop()
        if clean_ua:
            extra_args.append(f"--user-agent={clean_ua}")
    # 0.18.13: pin + bound the disk cache here too. nodriver launches Chrome
    # itself, so like the UA flag above it inherits nothing from launch_session
    # — and without this its profiles keep growing the unreclaimable XDG cache
    # twin the patchright path just stopped creating.
    extra_args.append(f"--disk-cache-dir={profile_dir / 'ChromeCache'}")
    _cache_mb = disk_cache_mb()
    if _cache_mb > 0:
        extra_args.append(f"--disk-cache-size={_cache_mb * 1024 * 1024}")
    browser = await uc.start(
        user_data_dir=str(profile_dir),
        headless=headless,
        port=port,
        no_sandbox=False,
        browser_args=extra_args if extra_args else None,
    )
    # Ask nodriver where it ACTUALLY bound, don't assume it took our port.
    # nodriver treats `port` as a hint and picks its own free port when it
    # wants (0.50.x always does), publishing the real one on `browser.config`.
    # Trusting the requested port made every launch on this backend die with
    # `connect_over_cdp ... ECONNREFUSED` about a second in — the documented
    # "Hardened tier" escalation was unusable, and nothing caught it because
    # nothing measured it.
    cdp_url = _nodriver_cdp_url(browser, port)

    # Now connect Patchright over CDP and wrap as a BrowserSession.
    # We use attach_session for the Patchright side, but the underlying
    # Chrome process is owned by nodriver and must be closed via the
    # nodriver Browser handle on session teardown.
    sess = await attach_session(cdp_url, pw=pw)
    sess.mode = "launch"          # treat as launch (we own the Chrome process)
    sess.profile_dir = profile_dir
    sess.headless = headless      # record posture for the warm-claim guard
    sess.timezone_id = timezone_id  # record geo posture (observability/parity)
    sess.gpu = bool(gpu and headless)  # record GPU posture — without this the
    # daemon kept reporting gpu_ignored/"patchright-only" on a launch that did
    # get the ANGLE args, so `start` contradicted `gpu_info` in the same reply.
    sess._nodriver_browser = browser  # keep handle for cleanup
    if timezone_id:
        await _apply_geo_overrides_cdp(sess.context, timezone_id)
    return sess


async def _apply_geo_overrides_cdp(context, timezone_id: str) -> None:
    """Apply the timezone via CDP Emulation on the nodriver (connect_over_cdp)
    path, where the launch-time `timezone_id` context option isn't available.
    Covers existing pages and wires new ones. Defensive — a failure never breaks
    launch. Runtime-unverified (nodriver is opt-in; patchright is the tested geo
    path). (Locale is intentionally not overridden — see geo.py.)
    """
    import asyncio as _aio

    async def _apply(page) -> None:
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Emulation.setTimezoneOverride",
                           {"timezoneId": timezone_id})
        except Exception as exc:  # noqa: BLE001
            log.warning("nodriver geo override failed (%s): %s",
                        type(exc).__name__, exc)

    # Register the new-page hook BEFORE applying to existing pages, so a page
    # that opens during the awaits below can't slip through unhandled.
    context.on("page", lambda p: _aio.ensure_future(_apply(p)))
    for p in list(context.pages):
        await _apply(p)


def check_backend(backend: str) -> None:
    if backend not in VALID_BACKENDS:
        raise ValueError(
            f"unknown backend {backend!r}; valid: {sorted(VALID_BACKENDS)}"
        )


def check_binary(backend: str, executable_path: str | None, executable_source: str | None) -> None:
    """Raise if this backend can't start with this binary."""
    if backend == "nodriver" and executable_path and executable_source == "session":
        raise ValueError(
            "--browser-binary is patchright-only: the nodriver backend "
            "spawns Chrome itself. Start with --backend patchright, or "
            "clear the pin with `start --browser-binary ''`.")


async def launch(
    backend: str,
    profile_dir: Path,
    *,
    headless: bool = False,
    pw: Playwright | None = None,
    proxy: dict | None = None,
    timezone_id: str | None = None,
    gpu: bool = False,
    gpu_node: str | None = None,
    device_scale_factor: float | None = None,
    viewport: dict | None = None,
    executable_path: str | None = None,
    executable_source: str | None = None,
    persona: dict | None = None,
) -> BrowserSession:
    """Dispatch to the requested backend's launcher.

    `executable_path` (browser_binary.py) is patchright-only. `executable_source`
    says where it came from: a per-session pin ("session") on nodriver is
    REFUSED — the caller asked for that binary on this session and silently
    running another would change what they are testing — while the daemon-wide
    env default ("env") is skipped with a warning, so setting it doesn't break
    every nodriver session. `start` reports `browser_binary_ignored` either way.
    """
    check_backend(backend)
    if backend in ("patchright", "auto"):
        kw = {"executable_path": executable_path} if executable_path else {}
        if persona:
            kw["persona"] = persona
        return await launch_patchright_session(profile_dir, headless=headless,
                                                pw=pw, proxy=proxy,
                                                timezone_id=timezone_id, gpu=gpu,
                                                gpu_node=gpu_node,
                                                device_scale_factor=device_scale_factor,
                                                viewport=viewport, **kw)
    if backend == "nodriver":
        check_binary(backend, executable_path, executable_source)
        if executable_path:
            log.warning("ignoring VIBATCHIUM_BROWSER_BINARY=%s for a nodriver "
                        "launch (patchright-only)", executable_path)
        # gpu IS honoured on this path now; only gpu_node (render-node pinning)
        # is not, because it needs an env var and nodriver spawns Chrome itself.
        # device_scale_factor likewise cannot apply: nodriver spawns Chrome and we
        # connect_over_cdp to a context we did not create, and deviceScaleFactor is
        # a context-CREATION option. `start` reports scale_ignored so the drop is
        # visible in the response, not just silent. A persona is likewise not
        # applied (nodriver builds its own argv); `start` reports persona_ignored.
        return await launch_nodriver_session(profile_dir, headless=headless,
                                              pw=pw, proxy=proxy,
                                              timezone_id=timezone_id, gpu=gpu)
    raise AssertionError(f"unreachable backend: {backend}")


async def close(session: BrowserSession) -> None:
    """Tear down the Chrome process appropriately for its backend.

    For the patchright backend, defer to `browser.close_session`. For the
    nodriver backend, also stop the underlying `nodriver.Browser` to actually
    kill the Chrome process (Patchright's CDP disconnect alone doesn't).
    """
    from .browser import close_session as _close

    nd = getattr(session, "_nodriver_browser", None)
    try:
        await _close(session)
    finally:
        if nd is not None:
            try:
                nd.stop()  # nodriver Browser.stop is sync in current versions
            except Exception:  # noqa: BLE001
                pass

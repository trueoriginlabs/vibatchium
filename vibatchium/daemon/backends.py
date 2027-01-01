"""How the browser is started and closed, and how to tell that a page is a check for bots."""
from __future__ import annotations

from .browser import close_session as close, launch_session as launch  # noqa: F401 — the registry takes them from here
from .settle import bounded


def check_backend(backend: str) -> None:
    if backend not in ("patchright", "auto"):       # both are the same
        raise ValueError(f"unknown backend {backend!r}; there is only 'patchright'")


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
    when a navigation seems blocked.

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

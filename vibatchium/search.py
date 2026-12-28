"""Pure helpers for the ``search`` verb — SERP discovery over the same
curl_cffi lane ``fetch`` uses, so the *discovery* half of a research loop stops
depending on a hosted search API.

Why it exists (0.19.0): every agent research loop needs two capabilities — find
candidate URLs, then read them. vibatchium already owned the reading half
(``fetch``/``explore``). The finding half was outsourced to whatever hosted
search tool the harness happened to provide, which meant discovery went dark the
moment that tool ran out of budget — and the fallback everyone reached for, a
plain-HTTP scrape of an engine's HTML endpoint, is exactly the thing the engines
fingerprint-block. Search engines are themselves anti-bot walled, so putting
discovery on the impersonating lane is not scope creep: it is the same moat
applied one step earlier in the loop.

DESIGN NOTES, each one paid for:

* **Engine LADDER, not a single engine.** Reachability is time- and
  IP-dependent: the same DuckDuckGo HTML endpoint that serves 200s in one
  session answers a 202 challenge in the next. So ``ENGINE_ORDER`` is walked
  until one yields rows. The last step is the same page in a throwaway browser:
  it still answered while the light request was refused (2026-12). Bing used to
  be last. Over the light request its pages were mostly about something else (18
  of 18 ordinary queries on one day), so it is only asked by name, and its rows
  are left out if they don't match the query. DuckDuckGo's are always given: 50
  pages had no junk, and good ones match badly after a typing mistake.
* **Sessionless by construction.** Unlike ``fetch``, this lane never reuses a
  browser session's cookies — you do not want a logged-in identity attached to
  your search traffic, and a SERP needs no authentication. That makes the verb
  strictly lower blast-radius than ``fetch``: fixed engine allowlist, GET only,
  no credentials.
* **No date filter is exposed.** DuckDuckGo's ``&df=`` parameter mislabels
  article dates badly enough to have burned a research pass (two hits it dated
  to one month were actually from four and nineteen months earlier). A filter
  that silently lies is worse than no filter; confirm dates by opening the page.

This module is import-safe with ZERO optional deps — stdlib only, no HTML
parser — so the extractors are unit-testable against saved fixtures without the
daemon, ``curl_cffi``, or a network. The handler owns transport; this owns
URL-building, unwrapping, and extraction.
"""
from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from html import unescape
from urllib.parse import parse_qs, quote_plus, unquote, urlsplit

# ─── engines ─────────────────────────────────────────────────────────────
#
# Ordered cheapest/most-parseable first. `ddg` carries the richest snippets;
# `ddg-lite` is the same index behind a much smaller table-based page (a useful
# second try, since the two endpoints rate-limit independently); `browser` is
# the page of `ddg` in a throwaway browser session, which costs a Chrome start.
ENGINE_ORDER: tuple[str, ...] = ("ddg", "ddg-lite", "browser")
# `bing` is only used if the caller names it.
ENGINES: tuple[str, ...] = (*ENGINE_ORDER, "bing")

_ENGINE_ENDPOINTS: dict[str, str] = {
    "ddg": "https://html.duckduckgo.com/html/?q={q}",
    "ddg-lite": "https://lite.duckduckgo.com/lite/?q={q}",
    "browser": "https://html.duckduckgo.com/html/?q={q}",
    "bing": "https://www.bing.com/search?q={q}",
}

# Below this the answer has a hint to look twice.
MIN_MATCH = 0.34
# Below this Bing's results are left out: it fills up with pages that share one word of the query.
MIN_MATCH_BING = 0.6
# Of a long question, a result can only have some of the words.
_ENOUGH_WORDS = 12
# DuckDuckGo doesn't answer a longer query. Bytes, not characters: 265 Cyrillic ones (490 bytes)
# worked, 281 (519) didn't.
MAX_QUERY = 500

# Markers that mean "this response is a wall, not a result page". Checked
# case-insensitively against the body. Kept deliberately short and specific:
# a false positive here silently skips a working engine.
_WALL_MARKERS: tuple[str, ...] = (
    "unusual traffic",
    "are you a robot",
    "verify you are human",
    "please solve this captcha",
    "/sorry/index",
    "detected unusual activity",
    "solve the challenge below",
)

# DuckDuckGo's own box for "No results found for ...". The class, not the words: those come
# back in the query too.
_NOTHING_RE = re.compile(r"<\w{1,20}\b[^<>]{0,2000}\bclass=[\"'][^\"'<>]{0,2000}\bno-results\b", re.I)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Every inner-text capture below is BOUNDED (`.{0,_MAX_INNER}?`) rather than a
# bare `.*?`. With an unbounded lazy quantifier a single unbalanced `<a` makes
# each match attempt scan to end-of-document before failing, which is O(n²) over
# the whole page: measured 0.57s at 50 KB, 2.90s at 100 KB, 10.60s at 200 KB —
# four times the work per doubling, i.e. hours at the 5 MB body cap. This parse
# is plain synchronous CPU inside the daemon's coroutine, so that time blocks
# EVERY other session and verb, not just the search. The body is attacker-
# controlled (it is whatever a search endpoint returned), so the bound is a
# safety limit, not a tidiness one. No real result title or snippet approaches
# it; anything longer is malformed and deserves to be skipped.
_MAX_INNER = 4000

def _inner(tag: str) -> str:
    """What is between the tags, up to the next one of the same kind: these aren't put into each
    other, and without that many `<a>` that are never closed cost 15 s per MB."""
    return rf"((?:(?!<{tag}\b).)" + "{0," + str(_MAX_INNER) + "}?)"


# The same for the attributes of a tag: many `<a class="x" ` without a `>` cost as much.
_ATTRS = "[^<>]{0,4000}"

_ANCHOR_RE = re.compile(r"<a\b(" + _ATTRS + ")>" + _inner("a") + r"</a>", re.S | re.I)
_H2_RE = re.compile(r"<h2\b" + _ATTRS + ">" + _inner("h2") + r"</h2>", re.S | re.I)
_DDG_SNIPPET_RE = re.compile(
    r"<a\b" + _ATTRS + r"class=[\"']result__snippet[\"']" + _ATTRS + ">" + _inner("a") + r"</a>",
    re.S | re.I)
_LITE_SNIPPET_RE = re.compile(
    r"<td\b" + _ATTRS + r"class=[\"']result-snippet[\"']" + _ATTRS + ">" + _inner("td") + r"</td>",
    re.S | re.I)
_BING_SNIPPET_RE = re.compile(
    r"<p\b" + _ATTRS + r"class=[\"'][^\"'<>]{0,2000}b_lineclamp[^\"'<>]{0,2000}[\"']" + _ATTRS + ">"
    + _inner("p") + r"</p>", re.S | re.I)

#: Hosts that belong to the engines themselves. A result URL still pointing at
#: one of these is a redirector or an ad shim we failed to unwrap — emitting it
#: would record the search engine as the source of a claim.
_ENGINE_HOSTS = frozenset({
    "duckduckgo.com", "www.duckduckgo.com", "html.duckduckgo.com",
    "lite.duckduckgo.com", "bing.com", "www.bing.com",
})


def engines() -> tuple[str, ...]:
    """The engine tokens this build knows, those of the automatic order first."""
    return ENGINES


def engine_url(engine: str, query: str, *, site: str | None = None) -> str:
    """Build the SERP URL for ``engine``.

    ``site`` appends a ``site:`` operator — every supported engine honours it,
    so it belongs here rather than making callers hand-splice query syntax.
    """
    if engine not in _ENGINE_ENDPOINTS:
        raise ValueError(
            f"unknown engine {engine!r} — known: {', '.join(ENGINES)}")
    return _ENGINE_ENDPOINTS[engine].format(q=quote_plus(_whole_query(query, site)))


def _whole_query(query: str, site: str | None) -> str:
    q = query.strip()
    if not q:
        raise ValueError("search requires a non-empty query")
    return f"site:{site.strip()} {q}" if site else q


def looks_walled(status: int | None, body: str) -> str | None:
    """Return the reason this response is unusable, or None if it looks real.

    Anything other than a bare 200 is a wall. That is stricter than the usual
    2xx test on purpose: a rate-limited DuckDuckGo answers **202**, and treating
    that as success means parsing a challenge page into zero results and
    reporting "no matches" for a query that simply needed another engine.
    Redirects are followed by the transport, so a real SERP always lands on 200.

    Beyond the status we look for challenge text, because the interesting
    failure mode is a *200 that isn't a SERP* — an interstitial served with a
    success status, which a status check alone would wave through.
    """
    return status_wall(status) or marker_wall(body)


def status_wall(status: int | None) -> str | None:
    """The cheap half of ``looks_walled`` — status only, no body scan."""
    if status is None:
        return "no status"
    if int(status) != 200:
        return f"http {status}"
    return None


def marker_wall(body: str) -> str | None:
    """The body half — ONLY meaningful on a page that yielded no results.

    Every engine echoes the query back into the page (DuckDuckGo lite puts it in
    four separate places), and result titles quote it too. So scanning the whole
    body for challenge text means searching for "verify you are human" makes all
    three rungs reject a page containing five perfectly good results — verified
    against the saved fixture. Callers must parse first and consult this only
    when the parse came back empty, which is exactly when a challenge page and
    an empty result set need telling apart.
    """
    low = (body or "").lower()
    for marker in _WALL_MARKERS:
        if marker in low:
            return f"challenge marker: {marker}"
    return None


# ─── redirect unwrapping ─────────────────────────────────────────────────
#
# Neither engine links straight at the result: both bounce through a tracking
# redirector. Following those would cost one extra request per result AND leak
# the click back to the engine, so we decode them offline instead.

def unwrap_ddg(href: str) -> str:
    """Decode a DuckDuckGo ``/l/?uddg=<urlencoded>`` redirect to its target."""
    if not href:
        return ""
    if "uddg=" not in href:
        return href
    qs = parse_qs(urlsplit(href).query)
    target = (qs.get("uddg") or [""])[0]
    return target or href


def unwrap_bing(href: str) -> str:
    """Decode a Bing ``/ck/a?...&u=a1<base64url>`` redirect to its target.

    The ``u`` param is the real URL base64url-encoded behind a two-character
    ``a1`` type prefix, usually unpadded. Anything that doesn't decode to an
    http(s) URL is returned untouched — a redirector shape we don't recognise
    is better surfaced verbatim than silently mangled.
    """
    if not href:
        return ""
    qs = parse_qs(urlsplit(href).query)
    raw = (qs.get("u") or [""])[0]
    if not raw.startswith("a1"):
        return href
    token = raw[2:]
    token += "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(token).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return href
    return decoded if decoded.startswith(("http://", "https://")) else href


# ─── extraction ──────────────────────────────────────────────────────────

def _clean(fragment: str) -> str:
    """HTML fragment → single-line plain text (tags out, entities decoded)."""
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub(" ", fragment or ""))).strip()


def _attr(tag_attrs: str, name: str) -> str:
    """Read one attribute out of a raw tag's attribute text.

    The leading boundary is load-bearing: without it a request for `href`
    happily matched `data-href`, so an anchor could be selected and sourced from
    an attribute nobody meant to read.
    """
    m = re.search(rf"(?:^|\s){name}\s*=\s*[\"']([^\"']*)[\"']", tag_attrs, re.I)
    return unescape(m.group(1)) if m else ""


def _has_class(tag_attrs: str, cls: str) -> bool:
    return cls in _attr(tag_attrs, "class").split()


def _absolutise(url: str) -> str:
    """DDG emits protocol-relative hrefs (``//duckduckgo.com/...``)."""
    return "https:" + url if url.startswith("//") else url


def _pair(links: list[tuple[int, str, str]], snippets: list[tuple[int, str]],
          max_results: int) -> list[dict]:
    """Attach each title/url hit to the snippet that follows it in the document.

    Pairing is by POSITION IN THE PAGE, not by list index. Index-zipping looks
    equivalent and is subtly wrong: a single result rendered without a snippet
    shifts every later description onto the wrong link, and the output stays
    plausible enough that nobody notices. Scoping each snippet to the span
    between one result anchor and the next makes a missing snippet cost only its
    own row.
    """
    out: list[dict] = []
    for i, (pos, url, title) in enumerate(links):
        if max_results and len(out) >= max_results:
            break
        nxt = links[i + 1][0] if i + 1 < len(links) else None
        snippet = ""
        for spos, stext in snippets:
            if spos > pos and (nxt is None or spos < nxt):
                snippet = stext
                break
        out.append({
            "rank": len(out) + 1,
            "title": title,
            "url": url,
            "snippet": snippet,
        })
    return out


def _usable_result_url(url: str) -> bool:
    """Reject anything that must not be emitted as a source URL.

    The Bing path has always screened its output; the DuckDuckGo paths did not,
    so `javascript:` hrefs, bare relative paths, and DuckDuckGo's own `y.js` ad
    shim all passed straight through as "sources" — the precise outcome the Bing
    comment calls poisoning a citation trail. An engine-owned host here means we
    failed to unwrap a redirector, which is never a real result.
    """
    if not url.startswith(("http://", "https://")):
        return False
    return (urlsplit(url).hostname or "").lower() not in _ENGINE_HOSTS


def _anchors_with_class(body: str, cls: str) -> list[tuple[int, str, str]]:
    """Positioned ``(offset, url, title)`` for result anchors of one class."""
    hits: list[tuple[int, str, str]] = []
    for m in _ANCHOR_RE.finditer(body):
        if not _has_class(m.group(1), cls):
            continue
        url = unwrap_ddg(_absolutise(_attr(m.group(1), "href")))
        title = _clean(m.group(2))
        if title and _usable_result_url(url):
            hits.append((m.start(), url, title))
    return hits


def _positioned(pattern: re.Pattern[str], body: str) -> list[tuple[int, str]]:
    return [(m.start(), _clean(m.group(1))) for m in pattern.finditer(body)]


def _parse_ddg(body: str, max_results: int) -> list[dict]:
    return _pair(_anchors_with_class(body, "result__a"),
                 _positioned(_DDG_SNIPPET_RE, body), max_results)


def _parse_ddg_lite(body: str, max_results: int) -> list[dict]:
    return _pair(_anchors_with_class(body, "result-link"),
                 _positioned(_LITE_SNIPPET_RE, body), max_results)


def _parse_bing(body: str, max_results: int) -> list[dict]:
    # Scope to the organic list: take only <h2> headings that fall at or after
    # the first `b_algo` item. Everything before it is answer-box/inline-card
    # chrome, which would otherwise be emitted as rank 1 and silently displace
    # Bing's actual first organic hit.
    first_algo = body.find('class="b_algo"')
    floor = first_algo if first_algo >= 0 else 0
    links: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    for h in _H2_RE.finditer(body):
        if h.start() < floor:
            continue
        m = _ANCHOR_RE.search(h.group(1))
        if not m:
            continue
        url = unwrap_bing(_attr(m.group(1), "href"))
        title = _clean(m.group(2))
        # An href that survives unwrapping still pointing at bing.com is a
        # carousel/"Videos of…" tile whose target we cannot recover — emitting
        # the redirector as if it were a source would poison a citation trail.
        if not url.startswith(("http://", "https://")) or not title:
            continue
        if urlsplit(url).hostname in ("www.bing.com", "bing.com"):
            continue
        if url in seen:
            continue
        seen.add(url)
        links.append((h.start(), url, title))
    return _pair(links, _positioned(_BING_SNIPPET_RE, body), max_results)


_PARSERS = {
    "ddg": _parse_ddg,
    "ddg-lite": _parse_ddg_lite,
    "browser": _parse_ddg,
    "bing": _parse_bing,
}


def parse(engine: str, body: str, max_results: int = 10) -> list[dict]:
    """Extract ``[{rank, title, url, snippet}]`` from an engine's SERP HTML.

    Returns an empty list when the page yields nothing — the caller treats that
    as "this engine didn't answer" and advances the ladder, which is why a
    silent-empty parse must never raise.
    """
    if engine not in _PARSERS:
        raise ValueError(
            f"unknown engine {engine!r} — known: {', '.join(ENGINES)}")
    return _PARSERS[engine](body or "", max_results)


# ─── do the results have to do with the query? ───────────────────────────

_OPERATOR_RE = re.compile(
    r"(?<!\S)(?:-\S+|-?(?:site|intitle|allintitle|inurl|allinurl|intext|inbody|inanchor|filetype|ext|"
    r"before|after|lang|loc|region|related):\S*)", re.I)
_WORD_RE = re.compile(r"[^\W_]+")
# Written without spaces between words, or, as Korean, with endings on them: compared in pairs.
_PAIRS_RE = re.compile("[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\u0e00-\u0e7f]+")
_SMALL_WORDS = frozenset(
    "a an and are as at be by can do does for from how i in is it my not of on or s that the this to "
    "vs was what when where which who why will with you your".split())


def _fold(text: str) -> str:
    """Without case, accents and vowel signs, so that `Café` is found as `cafe`."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if unicodedata.category(c)[0] != "M")
    return unicodedata.normalize("NFC", plain).casefold()


def _words(query: str) -> list[str]:
    """What to look for: the words without their endings, pairs of characters for Chinese,
    Japanese, Korean and Thai."""
    out: list[str] = []
    for word in _WORD_RE.findall(_fold(_OPERATOR_RE.sub(" ", query))):
        for run in _PAIRS_RE.findall(word):
            out += [run[i:i + 2] for i in range(max(1, len(run) - 1))]
        out += [w[:-2] if len(w) >= 7 else w[:-1] if len(w) >= 5 else w
                for w in _PAIRS_RE.sub(" ", word).split() if w not in _SMALL_WORDS]
    return list(dict.fromkeys(out))


def match(query: str, rows: list[dict]) -> float:
    """How well the results match the query, 0 to 1: the share of its words that a result has in
    title, snippet or address, on average over the best three. 1 if there is no word to compare.
    Of a long question, `_ENOUGH_WORDS` of them are enough."""
    words = _words(query)
    if not words or not rows:
        return 1.0 if rows else 0.0
    shares = []
    for row in rows:
        text = _fold(" ".join((row["title"], row["snippet"], unquote(row["url"]))))
        # A short word has to begin one there: `ai` is in half of all addresses.
        found = sum(bool(re.search(rf"(?<![^\W_]){re.escape(w)}", text))
                    if len(w) <= 3 and not _PAIRS_RE.match(w) else w in text for w in words)
        shares.append(min(1.0, found / min(len(words), _ENOUGH_WORDS)))
    best = sorted(shares, reverse=True)[:3]
    return round(sum(best) / len(best), 2)


def did_you_mean(body: str) -> str:
    """What DuckDuckGo has searched for as well, because it takes the query for misspelled. Its
    results are about that then."""
    at = body.find('id="did_you_mean"')
    box = body[at:at + _MAX_INNER].partition("</div>")[0] if at >= 0 else ""
    link = _ANCHOR_RE.search(box)
    return _clean(link.group(2))[:MAX_QUERY] if link else ""


def says_nothing_found(body: str) -> bool:
    """Does the page itself say that there are no results? A page that vb can't read doesn't."""
    return _NOTHING_RE.search(body or "") is not None


# ─── the ladder ──────────────────────────────────────────────────────────

def resolve_ladder(engine: str | None) -> list[str]:
    """Turn an ``engine`` argument into the ordered list of engines to try."""
    token = (engine or "auto").lower()
    if token == "auto":
        return list(ENGINE_ORDER)
    if token in ENGINES:
        return [token]
    raise ValueError(
        f"unknown engine {token!r} — known: {', '.join(ENGINES)}, "
        "or 'auto' for the full ladder")


async def run_ladder(fetcher, query: str, *, engine: str | None = "auto",
                     max_results: int = 10, site: str | None = None, browse=None) -> dict:
    """Walk the engine ladder until one answers; return the result envelope.

    ``fetcher`` is an async ``(url) -> (status, body, error)`` callable, so the
    transport stays out of this module: the handler injects curl_cffi, and tests
    inject a dict. ``browse`` is the same for the ``browser`` step. A daemon from
    before 0.25.0 that goes on after an update loads this file without having one. Policy
    (what counts as an answer, what order to try, what to record) lives here where it can
    be tested without a network.

    Every rejection is accumulated into ``attempts`` rather than swallowed —
    "DuckDuckGo rate-limited, Bing served this" is the difference between
    trusting a thin result set and re-running the query, and only the caller can
    make that judgement.
    """
    attempts: list[dict] = []
    ladder = resolve_ladder(engine)
    reason = "all_declined"
    if ladder[0] in ENGINE_ORDER and len(_whole_query(query, site).encode()) > MAX_QUERY:
        ladder, reason = [], "query_too_long"
    for eng in ladder:
        get = browse if eng == "browser" else fetcher
        status, body, error = (await get(engine_url(eng, query, site=site)) if get else
                               (None, "", "not asked: the running vb daemon is older than this step"))
        rejected = error or status_wall(status)
        if rejected:
            attempts.append({"engine": eng, "status": status, "results": 0, "rejected": rejected})
            continue
        # PARSE BEFORE scanning for challenge text. The body echoes the query
        # back, so a query containing a marker phrase would otherwise reject a
        # page full of valid results.
        rows = parse(eng, body, max(max_results, 10))
        if not rows:
            nothing = says_nothing_found(body)
            attempts.append({"engine": eng, "status": status, "results": 0,
                             "rejected": "it says that there are no results" if nothing else
                             marker_wall(body) or "no results parsed"})
            if nothing:     # the other steps ask the same index
                reason = "no_matches"
                break
            continue
        meant = did_you_mean(body) if eng in ENGINE_ORDER else ""
        how_well = max(match(query, rows), match(meant, rows) if meant else 0.0)
        attempts.append({"engine": eng, "status": status, "results": len(rows[:max_results]), "match": how_well})
        if eng == "bing" and how_well < MIN_MATCH_BING:
            attempts[-1]["rejected"] = "the results are about something else"
            reason = "unrelated"
            continue
        rows = rows[:max_results]
        out = {"query": query, "site": site or None, "engine": eng, "ok": True,
               "count": len(rows), "results": rows, "match": how_well, "attempts": attempts,
               "reason": None}
        if meant:
            out["did_you_mean"] = meant
        if how_well < MIN_MATCH:
            out["hint"] = ("few words of the query are in these results: check that they are about "
                           "the right thing")
        return out

    # Different outcomes share ok=false, and conflating them sent users to change
    # their proxy when the web simply had no match. Say which happened.
    hint = {
        "no_matches": (
            "the engine says that it has no results — this is an empty result set, not a "
            "wall. Broaden the query or drop `--site`."),
        "query_too_long": (
            f"DuckDuckGo answers no query of more than {MAX_QUERY} characters (about half as many in "
            f"Cyrillic or Greek, a third in Chinese or Japanese), so it was not asked. Shorten it"
            f"{', `site` counts too' if site else ''}."),
        "unrelated": (
            "Bing's results had nothing to do with the query, so they are left out. Leave out "
            "`--engine bing`, or use other words."),
        "all_declined": (
            "no engine served a result page. Engines rate-limit PER IP, so "
            "route through a different egress (`--proxy`) or retry after a pause "
            "(the limit recovers). Check `attempts` — a transport error there is a "
            "client-side fault, not a wall."),
    }[reason]
    return {
        "query": query, "site": site or None, "engine": None, "ok": False,
        "count": 0, "results": [], "attempts": attempts,
        "reason": reason, "hint": hint,
    }

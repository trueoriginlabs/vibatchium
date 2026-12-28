"""0.19.0 — pure unit tests for the search-lane helpers (vibatchium/search.py).

No daemon, no curl_cffi, no network. The SERP extractors run against saved
fixtures (tests/fixtures/serp_*.html, captured live) and the engine ladder runs
against an injected fetcher, so the policy that decides "this engine declined,
try the next one" is testable without waiting for an engine to actually wall us.
"""
from __future__ import annotations

import asyncio
import socket
import time
import types
from pathlib import Path

import pytest

from vibatchium import search

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


# ─── engine_url ──────────────────────────────────────────────────────────
def test_engine_url_encodes_the_query():
    url = search.engine_url("ddg", "playwright stealth")
    assert url == "https://html.duckduckgo.com/html/?q=playwright+stealth"


def test_engine_url_site_prepends_the_operator():
    url = search.engine_url("bing", "cdp leak", site="github.com")
    assert "q=site%3Agithub.com+cdp+leak" in url


def test_engine_url_rejects_unknown_engine():
    with pytest.raises(ValueError, match="unknown engine"):
        search.engine_url("google", "x")


def test_engine_url_rejects_empty_query():
    with pytest.raises(ValueError, match="non-empty query"):
        search.engine_url("ddg", "   ")


# ─── looks_walled ────────────────────────────────────────────────────────
def test_looks_walled_passes_a_clean_200():
    assert search.looks_walled(200, "<html>results</html>") is None


def test_looks_walled_rejects_202_rate_limit():
    # The regression that motivates the strict check: DuckDuckGo answers a
    # rate-limited request with 202, which a `2xx == ok` test waves through and
    # then reports as "no results" for a perfectly good query.
    assert search.looks_walled(202, "<html>challenge</html>") == "http 202"


def test_looks_walled_rejects_non_200_statuses():
    assert search.looks_walled(429, "") == "http 429"
    assert search.looks_walled(403, "") == "http 403"
    assert search.looks_walled(None, "") == "no status"


def test_looks_walled_catches_a_challenge_served_with_200():
    reason = search.looks_walled(200, "<p>Please solve this CAPTCHA to continue</p>")
    assert reason and "challenge marker" in reason


# ─── redirect unwrapping ─────────────────────────────────────────────────
def test_unwrap_ddg_decodes_the_uddg_param():
    href = ("https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa%2Db"
            "&rut=deadbeef")
    assert search.unwrap_ddg(href) == "https://example.com/a-b"


def test_unwrap_ddg_passes_through_a_direct_link():
    assert search.unwrap_ddg("https://example.com/x") == "https://example.com/x"


def test_unwrap_bing_decodes_the_base64url_u_param():
    # a1 + unpadded base64url of the target
    href = ("https://www.bing.com/ck/a?!&&p=x&u=a1aHR0cHM6Ly9zY3JhcGZseS5pby9ibG9n"
            "L3Bvc3RzL3BsYXl3cmlnaHQtc3RlYWx0aC1ieXBhc3MtYm90LWRldGVjdGlvbg&ntb=1")
    assert search.unwrap_bing(href) == (
        "https://scrapfly.io/blog/posts/playwright-stealth-bypass-bot-detection")


def test_unwrap_bing_leaves_an_unrecognised_shape_alone():
    href = "https://www.bing.com/ck/a?!&&p=x&ntb=1"       # no u= param
    assert search.unwrap_bing(href) == href


def test_unwrap_bing_survives_undecodable_payload():
    href = "https://www.bing.com/ck/a?u=a1!!!not-base64!!!"
    assert search.unwrap_bing(href) == href


# ─── extraction, against live-captured fixtures ──────────────────────────
@pytest.mark.parametrize("engine,fixture", [
    ("ddg", "serp_ddg.html"),
    ("ddg-lite", "serp_ddg_lite.html"),
    ("bing", "serp_bing.html"),
])
def test_parse_extracts_organic_results(engine, fixture):
    rows = search.parse(engine, _fixture(fixture), max_results=5)
    assert len(rows) == 5
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5]
    for r in rows:
        assert r["title"]
        assert r["url"].startswith("https://")
        assert "<" not in r["title"] and "<" not in r["snippet"]


@pytest.mark.parametrize("engine,fixture", [
    ("ddg", "serp_ddg.html"),
    ("ddg-lite", "serp_ddg_lite.html"),
    ("bing", "serp_bing.html"),
])
def test_parse_unwraps_every_redirect(engine, fixture):
    # A redirector leaking into the output would poison a citation trail — the
    # agent would record duckduckgo.com/bing.com as the source of the claim.
    rows = search.parse(engine, _fixture(fixture), max_results=10)
    for r in rows:
        assert "duckduckgo.com/l/" not in r["url"]
        assert "bing.com/ck/a" not in r["url"]


def test_parse_max_results_caps_output():
    assert len(search.parse("ddg", _fixture("serp_ddg.html"), max_results=2)) == 2


def test_parse_all_three_engines_agree_on_the_top_domain():
    """Cross-engine sanity: the fixtures are one query, so the extractors should
    surface overlapping sources. Catches an extractor that "works" but is
    reading the wrong part of the page."""
    per_engine = [
        {r["url"] for r in search.parse(e, _fixture(f), 10)}
        for e, f in (("ddg", "serp_ddg.html"), ("ddg-lite", "serp_ddg_lite.html"),
                     ("bing", "serp_bing.html"))
    ]
    assert set.intersection(*per_engine)


def test_parse_empty_body_returns_no_rows_without_raising():
    for engine in search.ENGINE_ORDER:
        assert search.parse(engine, "", 5) == []


def test_parse_rejects_unknown_engine():
    with pytest.raises(ValueError, match="unknown engine"):
        search.parse("google", "<html></html>", 5)


def test_missing_snippet_does_not_shift_later_descriptions():
    """The bug position-scoped pairing exists to prevent: index-zipping titles
    against snippets means one result without a description silently slides
    every later snippet onto the wrong link."""
    body = (
        '<a class="result__a" href="https://a.example/">A</a>'
        # no snippet for A
        '<a class="result__a" href="https://b.example/">B</a>'
        '<a class="result__snippet" href="#">about B</a>'
        '<a class="result__a" href="https://c.example/">C</a>'
        '<a class="result__snippet" href="#">about C</a>'
    )
    rows = search.parse("ddg", body, 10)
    assert [(r["title"], r["snippet"]) for r in rows] == [
        ("A", ""), ("B", "about B"), ("C", "about C")]


def test_bing_skips_carousel_tiles_whose_target_cannot_be_recovered():
    body = (
        '<li class="b_algo"></li>'
        '<h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=x&amp;ntb=1">'
        'Videos of Something</a></h2>'
        '<h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9yZWFsLmV4YW1wbGUv">'
        'Real Result</a></h2>'
    )
    rows = search.parse("bing", body, 10)
    assert [r["url"] for r in rows] == ["https://real.example/"]


def test_bing_ignores_headings_before_the_organic_list():
    """An answer-box <h2> sits above the first b_algo; emitting it would
    displace Bing's actual first organic hit from rank 1."""
    body = (
        '<h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9hbnN3ZXIuZXhhbXBsZS8">'
        'Answer Box</a></h2>'
        '<li class="b_algo"></li>'
        '<h2><a href="https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9vcmdhbmljLmV4YW1wbGUv">'
        'First Organic</a></h2>'
    )
    rows = search.parse("bing", body, 10)
    assert [r["title"] for r in rows] == ["First Organic"]


# ─── ladder ──────────────────────────────────────────────────────────────
def test_resolve_ladder_auto_is_the_full_order():
    assert search.resolve_ladder("auto") == list(search.ENGINE_ORDER)
    assert search.resolve_ladder(None) == list(search.ENGINE_ORDER)


def test_resolve_ladder_pins_a_single_engine():
    assert search.resolve_ladder("bing") == ["bing"]


def test_resolve_ladder_rejects_unknown():
    with pytest.raises(ValueError, match="unknown engine"):
        search.resolve_ladder("google")


QUERY = "playwright stealth detection"       # of the saved pages


def _fetcher(responses: dict[str, tuple]):
    """Build an async fetcher that answers by engine-host substring."""
    async def get(url):
        for key, resp in responses.items():
            if key in url:
                return resp
        return None, "", "transport: unexpected url"
    return get


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_ladder_stops_at_the_first_engine_that_answers():
    out = _run(search.run_ladder(
        _fetcher({"duckduckgo.com/html": (200, _fixture("serp_ddg.html"), None)}),
        QUERY, max_results=3))
    assert out["ok"] is True
    assert out["engine"] == "ddg"
    assert out["count"] == 3
    assert [a["engine"] for a in out["attempts"]] == ["ddg"]


def test_ladder_advances_past_a_rate_limited_engine_to_the_browser():
    out = _run(search.run_ladder(
        _fetcher({
            "html.duckduckgo.com": (202, "<html>challenge</html>", None),
            "lite.duckduckgo.com": (429, "", None),
        }), QUERY, max_results=3, browse=_fetcher({"html.duckduckgo.com": (200, _fixture("serp_ddg.html"), None)})))
    assert out["ok"] is True and out["engine"] == "browser"
    assert [(a["engine"], a.get("rejected")) for a in out["attempts"]] == [
        ("ddg", "http 202"), ("ddg-lite", "http 429"), ("browser", None)]


def test_ladder_advances_past_a_transport_failure():
    out = _run(search.run_ladder(
        _fetcher({
            "html.duckduckgo.com": (None, "", "transport: connection reset"),
            "lite.duckduckgo.com": (200, _fixture("serp_ddg_lite.html"), None),
        }), QUERY, max_results=2))
    assert out["engine"] == "ddg-lite"
    assert out["attempts"][0]["rejected"] == "transport: connection reset"


def test_ladder_advances_when_a_200_parses_to_nothing():
    out = _run(search.run_ladder(
        _fetcher({
            "html.duckduckgo.com": (200, "<html><body>nothing here</body></html>", None),
            "lite.duckduckgo.com": (200, _fixture("serp_ddg_lite.html"), None),
        }), QUERY, max_results=2))
    assert out["engine"] == "ddg-lite"
    assert out["attempts"][0]["rejected"] == "no results parsed"


def test_ladder_exhausted_reports_ok_false_with_the_full_trace():
    out = _run(search.run_ladder(
        _fetcher({"duckduckgo.com": (403, "", None), "bing.com": (403, "", None)}),
        "q"))
    assert out["ok"] is False
    assert out["count"] == 0 and out["results"] == []
    assert len(out["attempts"]) == len(search.ENGINE_ORDER)
    assert out["hint"]


def test_ladder_pinned_engine_does_not_fall_through():
    out = _run(search.run_ladder(
        _fetcher({
            "html.duckduckgo.com": (403, "", None),
            "bing.com": (200, _fixture("serp_bing.html"), None),
        }), "q", engine="ddg"))
    assert out["ok"] is False
    assert [a["engine"] for a in out["attempts"]] == ["ddg"]


def test_ladder_threads_the_site_operator_through():
    seen: list[str] = []

    async def get(url):
        seen.append(url)
        return 200, _fixture("serp_ddg.html"), None

    out = _run(search.run_ladder(get, QUERY, site="github.com", max_results=1))
    assert out["site"] == "github.com"
    assert "site%3Agithub.com" in seen[0]


def test_exhausted_hint_names_the_per_ip_remedy():
    """A walled ladder is usually an egress problem, so the hint has to say so —
    an agent that reads 'retry later' will retry from the same IP and get the
    same wall."""
    out = _run(search.run_ladder(_fetcher({"": (403, "", None)}), "q"))
    assert out["ok"] is False
    assert "--proxy" in out["hint"] and "PER IP" in out["hint"]


# ─── regressions found by adversarial review ─────────────────────────────
def test_marker_in_the_QUERY_does_not_reject_a_page_full_of_results():
    """Engines echo the query into the page, so scanning the whole body for
    challenge text made searching for a marker phrase reject valid results."""
    body = _fixture("serp_ddg.html").replace(
        "playwright stealth detection", "verify you are human")
    assert len(search.parse("ddg", body, 5)) == 5           # still parses
    assert search.marker_wall(body) is not None             # marker IS present
    out = _run(search.run_ladder(
        _fetcher({"duckduckgo.com/html": (200, body, None)}),
        "verify you are human playwright stealth detection", max_results=5))
    assert out["ok"] is True and out["count"] == 5


def test_marker_still_rejects_a_challenge_page_that_yields_nothing():
    out = _run(search.run_ladder(
        _fetcher({"": (200, "<html>Please solve this CAPTCHA</html>", None)}), "q"))
    assert out["ok"] is False
    assert "challenge marker" in out["attempts"][0]["rejected"]
    assert out["reason"] == "all_declined"


NOTHING = """<div class="no-results__container result__title"><span class='no-results'><h1>No results found for
<strong>x</strong></h1></span></div>"""


def test_no_matches_only_if_the_page_says_so():
    asked = []

    async def get(url):
        asked.append(url)
        return 200, NOTHING, None
    out = _run(search.run_ladder(get, QUERY))
    assert out["ok"] is False and out["reason"] == "no_matches" and "not a wall" in out["hint"]
    assert len(asked) == 1          # the other steps ask the same index
    # A page that vb can't read is not "nothing found", nor is one that repeats the words of the query.
    for page in ("<html><body>nothing at all</body></html>", "<p>class=no-results: No results found</p>"):
        out = _run(search.run_ladder(_fetcher({"": (200, page, None)}), QUERY))
        assert out["reason"] == "all_declined", page


def test_bings_challenge_is_a_wall():
    page = "<html><h1>One last step</h1>Please solve the challenge below to continue</html>"
    out = _run(search.run_ladder(_fetcher({"": (200, page, None)}), QUERY, engine="bing"))
    assert "challenge marker" in out["attempts"][0]["rejected"]


@pytest.mark.parametrize("href", [
    "javascript:alert(1)",
    "/relative/path",
    "//duckduckgo.com/y.js?ad_domain=x.com&ad_provider=bingv7aa",
    "https://duckduckgo.com/l/?uddg=",          # empty target -> the redirector
])
def test_unusable_result_urls_are_dropped_not_emitted_as_sources(href):
    body = f'<a class="result__a" href="{href}">Sponsored Result</a>'
    assert search.parse("ddg", body, 10) == []


def test_attr_does_not_match_an_attribute_name_suffix():
    """`data-href` used to satisfy a request for `href`."""
    body = '<a data-href="https://evil.example/" href="https://real.example/">T</a>'
    body = body.replace("<a ", '<a class="result__a" ')
    rows = search.parse("ddg", body, 10)
    assert [r["url"] for r in rows] == ["https://real.example/"]


def test_unbalanced_anchors_do_not_blow_up_parse_time():
    """Unbounded lazy quantifiers made this O(n^2): 200 KB took 10.6s, and the
    parse runs synchronously on the daemon's shared event loop."""
    import time
    body = '<a class="result__a" href="https://e/">t' * 5000     # no closing tags
    t0 = time.monotonic()
    search.parse("ddg", body, 10)
    assert time.monotonic() - t0 < 2.0


# ─── results that have nothing to do with the query ──────────────────────
def _rows(*titles):
    return [{"title": t, "url": f"https://x.test/{n}", "snippet": ""} for n, t in enumerate(titles)]


@pytest.mark.parametrize("query, titles, least", [
    ("rust ownership explained", ["What is Ownership? The Rust Book", "Rust borrowing, an explanation", "Rust: explaining ownership"], 0.6),
    ("best hiking boots for wide feet", ["Best Hiking Boot for a Wide Foot 2026", "Wide feet: hiking boots"], 0.7),
    ("wetter morgen berlin", ["Das Wetter in Berlin morgen", "Wetterbericht Berlin"], 0.7),
    ("Straße nach Köln", ["Die Strasse nach Koeln und Köln"], 1),
    ("recette crêpes légères", ["Crêpe légère : la recette facile"], 1),
    ("рецепт борщу з пампушками", ["Рецепт Борщ с пампушками", "Борщ с пампушками"], 0.5),
    ("καιρός Αθήνα αύριο", ["Ο ΚΑΙΡΟΣ ΣΤΗΝ ΑΘΗΝΑ ΑΥΡΙΟ"], 1),
    ("東京 明日の天気", ["東京の天気予報(1時間・今日明日・週間)", "東京都の天気 - 日本気象協会"], 0.5),
    ("北京明天天气", ["北京天气预报 明天"], 0.6),
    ("서울 지하철 노선도", ["서울 지하철 노선도 | 1~9호선"], 1),
    ("วิธีทำต้มยำกุ้ง", ["สูตร ต้มยำกุ้งน้ำข้น พร้อมวิธีทำ"], 0.8),
    ("أخبار اليوم", ["أَخبار اليَوم العاجلة"], 1),
    ("हिन्दी समाचार आज", ["आज का हिन्दी समाचार"], 1),
    ("the who", ["The Who"], 1), ("site:x.test -y", ["Anything"], 1)])
def test_good_results_match_in_many_languages(query, titles, least):
    assert search.match(query, _rows(*titles)) >= least


@pytest.mark.parametrize("query", [
    "東京 明日の天気", "Tokyo weather tomorrow", "rust ownership explained", "wetter morgen berlin", "서울 지하철 노선도",
    "ai agents"])
def test_junk_does_not_match(query):
    rows = _rows("Gmail", "Sign in - Google Accounts", "Winter jackets for women, sale", "Fair prices again")
    assert search.match(query, rows) < search.MIN_MATCH
    assert search.match(query, []) == 0


def test_only_the_best_three_count_and_the_address_does_too():
    rows = [*_rows("a", "b", "c", "d"), *[{"title": "", "snippet": "", "url": u} for u in (
        "https://x.test/rust-ownership", "https://x.test/%E6%9D%B1%E4%BA%AC", "https://x.test/?q=rust+ownership")]]
    assert search.match("rust ownership", rows) == 0.67
    assert search.match("東京", rows[:6]) == 0.33


def test_unrelated_results_are_left_out_and_said():
    page = _fixture("serp_ddg.html")
    out = _run(search.run_ladder(_fetcher({"": (200, page, None)}), "tokyo weather tomorrow"))
    assert out["ok"] is False and out["results"] == [] and out["reason"] == "unrelated"
    assert out["attempts"][0]["match"] < 0.34 and "something else" in out["attempts"][0]["rejected"]
    assert "nothing to do with the query" in out["hint"]
    good = _run(search.run_ladder(_fetcher({"": (200, page, None)}), QUERY, max_results=1))
    assert good["match"] >= 0.7 and good["attempts"][0]["match"] == good["match"] and good["count"] == 1


def test_bing_is_asked_by_name_only_and_has_to_match_better():
    assert "bing" not in search.resolve_ladder("auto") and search.resolve_ladder("bing") == ["bing"]
    get = _fetcher({"": (200, _fixture("serp_bing.html"), None)})
    assert _run(search.run_ladder(get, QUERY, engine="bing"))["ok"] is True
    half = _run(search.run_ladder(get, "playwright kindergarten", engine="bing"))
    assert 0.34 < half["attempts"][0]["match"] < 0.6 and half["reason"] == "unrelated"


# ─── the exit code ───────────────────────────────────────────────────────
@pytest.mark.parametrize("flags", [[], ["--urls"], ["--json"]])
@pytest.mark.parametrize("reason", ["all_declined", "unrelated", "no_matches", None])
def test_the_exit_code_says_whether_there_is_an_answer(monkeypatch, flags, reason):
    from click.testing import CliRunner

    from vibatchium import cli
    rows = [] if reason else [{"rank": 1, "title": "T", "url": "https://x.test/", "snippet": ""}]
    answer = {"ok": not reason, "results": rows, "reason": reason, "engine": None if reason else "ddg",
              "attempts": [{"engine": "ddg", "rejected": "http 202"}], "hint": "wait"}
    monkeypatch.setattr(cli, "call", lambda *a, **k: answer)
    top = [f for f in flags if f == "--json"]
    out = CliRunner().invoke(cli.cli, [*top, "search", "x", *[f for f in flags if f not in top]], obj={})
    assert out.exit_code == (1 if reason else 0)
    if "--urls" in flags:
        assert out.stdout == ("" if reason else "https://x.test/\n") and ("wait" in out.stderr) == bool(reason)


# ─── the browser step ────────────────────────────────────────────────────
@pytest.fixture
def searching(monkeypatch):
    """`searching(steps)` runs `steps(ask, daemon, site)` with a daemon whose light requests are refused.
    The search page is a local one."""
    from vibatchium import fetch
    from vibatchium.daemon.server import Daemon

    from .local_site import Site
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    site = Site({"/serp": _fixture("serp_ddg.html")})
    for engine in search.ENGINE_ORDER:
        monkeypatch.setitem(search._ENGINE_ENDPOINTS, engine, site.url + "/serp?q={q}")

    class Refused:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, url, **_):
            return types.SimpleNamespace(status_code=202, content=b"")
    monkeypatch.setattr(fetch, "load_curl_cffi", lambda _: types.SimpleNamespace(AsyncSession=Refused))
    monkeypatch.setattr(fetch, "pick_impersonate", lambda *_: "chrome")

    def run(steps):
        async def go():
            d = Daemon()

            async def ask(**args):
                return await asyncio.wait_for(
                    d.dispatch({"cmd": "search", "id": "1", "args": {"query": QUERY, **args}}), 60)
            try:
                await steps(ask, d, site)
            finally:
                await d.registry.close_all()
        asyncio.run(go())
    yield run
    site.close()


def _no_trace(d):
    from vibatchium.daemon.registry import PROFILES_DIR
    assert d.registry.count_ephemeral() == 0
    assert not [p for p in PROFILES_DIR.glob("_ex-*")]


def test_the_browser_answers_when_the_light_request_is_refused(searching):
    async def steps(ask, d, site):
        out = (await ask(max_results=3))["result"]
        assert out["ok"] is True and out["engine"] == out["via"] == "browser" and out["count"] == 3, out
        assert [a["engine"] for a in out["attempts"]] == ["ddg", "ddg-lite", "browser"]
        assert out["results"][0]["url"].startswith("https://") and site.count("/serp") == 1
        _no_trace(d)
        only = (await ask(engine="browser"))["result"]
        assert only["ok"] is True and len(only["attempts"]) == 1
    searching(steps)


def test_a_search_gives_up_waiting_for_a_place(searching, monkeypatch):
    from vibatchium.daemon import handlers_extra
    assert handlers_extra.SEARCH_QUEUE_S == 20
    monkeypatch.setattr(handlers_extra, "SEARCH_QUEUE_S", 1.0)
    monkeypatch.setenv("VIBATCHIUM_MAX_EPHEMERAL", "1")

    async def steps(ask, d, site):
        async with d.one_shot(0):                       # an explore has the only place
            t0 = time.monotonic()
            out = (await ask())["result"]
            assert 0.9 < time.monotonic() - t0 < 4
            assert out["ok"] is False and "MAX_EPHEMERAL" in out["attempts"][-1]["rejected"]
            assert d.registry.count_ephemeral() == 1 and site.count("/serp") == 0
            waits = asyncio.ensure_future(ask())
            await asyncio.sleep(0.3)
        assert (await waits)["result"]["ok"] is True        # the place was free in time
        _no_trace(d)
    searching(steps)


def test_an_error_frees_the_place(searching, monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_MAX_EPHEMERAL", "1")

    async def steps(ask, d, site):
        monkeypatch.setitem(search._ENGINE_ENDPOINTS, "browser", "http://127.0.0.1:9/{q}")
        out = (await ask())["result"]
        assert "browser: " in out["attempts"][-1]["rejected"] and "\n" not in out["attempts"][-1]["rejected"]
        _no_trace(d)
        monkeypatch.setitem(search._ENGINE_ENDPOINTS, "browser", site.url + "/serp?ms=5000&q={q}")
        out = (await ask(timeout_ms=1500))["result"]
        assert "browser: " in out["attempts"][-1]["rejected"] and out["reason"] == "all_declined"
        _no_trace(d)
        start = d._handlers["start"]

        async def broken(*_):
            raise RuntimeError("no Chrome here")
        d._handlers["start"] = broken
        assert "no Chrome here" in (await ask())["result"]["attempts"][-1]["rejected"]
        _no_trace(d)
        d._handlers["start"] = start
        monkeypatch.setitem(search._ENGINE_ENDPOINTS, "browser", site.url + "/serp?q={q}")
        assert (await ask())["result"]["ok"] is True
    searching(steps)


def test_no_browser_with_a_proxy_or_for_a_caller_that_left(searching, monkeypatch):
    from vibatchium.daemon import caller, handlers_extra
    monkeypatch.setenv("VIBATCHIUM_MAX_EPHEMERAL", "1")
    here, there = socket.socketpair()

    async def steps(ask, d, site):
        started, start = [], d._handlers["start"]

        async def counted(daemon, args):
            started.append(args)
            return await start(daemon, args)
        d._handlers["start"] = counted
        out = (await ask(proxy="http://127.0.0.1:9", allow_internal=True))["result"]
        assert "--proxy" in out["attempts"][-1]["rejected"] and out["proxied"] is True
        monkeypatch.setattr(handlers_extra, "SEARCH_QUEUE_S", 8.0)
        async with d.one_shot(0):
            with caller.on(here):
                waits = asyncio.ensure_future(ask())        # it leaves while it waits for a place
                await asyncio.sleep(0.5)
                there.close()
                t0 = time.monotonic()
                assert "caller had gone" in (await waits)["result"]["attempts"][-1]["rejected"]
                assert time.monotonic() - t0 < 2
        with caller.on(here):
            await ask()
        assert len(started) == 1 and site.count("/serp") == 0        # that one was our own
    searching(steps)
    here.close()

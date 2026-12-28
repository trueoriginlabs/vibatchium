"""0.25.0: `extract` doesn't lose text without a word, and what v0.24.0 calls still works."""
from __future__ import annotations

import asyncio

import pytest

from vibatchium import extract, search
from vibatchium.extract import extract_with_signals, html_to_markdown

from .local_site import LONG, WORDS, Site, Vb

PNG = "data:image/png;base64," + "iVBORw0KGgo" * 400


@pytest.mark.parametrize("html, md", [
    ("<p>one</p><embed src=x.swf><p>two</p>", "one\n\ntwo"),
    ("<p>one</p><object><embed src=x></object><p>two</p>", "one\n\ntwo"),
    ("<p>one</p><img alt><p>two</p>", "one\n\ntwo"),
    ("<p>one</p><img alt src><a href>three</a><p>two</p>", "one\n\nthree\n\ntwo"),
    ("<p>one</p><svg width height></svg><td colspan>two</td>", "one\n\n | two"),
])
def test_what_follows_is_not_lost(html, md):
    out, sig = extract_with_signals(html)
    assert out == md and "parse_failed" not in sig


@pytest.mark.parametrize("html, md", [
    ("<header>Menu</header><article><header><h1>Headline</h1></header><p>Text</p></article>", "# Headline\n\nText"),
    ("<main><header><h2>Title</h2><nav>Menu</nav></header>Text</main><header>Menu</header>", "## Title\n\nText"),
    ("<section><header>Part one</header><p>Text</p></section>", "Part one\n\nText"),
    ("<nav><section><header>Menu</header></section></nav><header>Menu</header><p>Text</p>", "Text"),
    ("<article>A</article><header>Menu</header>B", "A\n\nB"),
])
def test_the_header_of_an_article_is_kept_and_that_of_the_site_is_not(html, md):
    assert html_to_markdown(html) == md


FORM = """<form><h1>Report</h1><p>All of the page is in here.</p><select><option>Pick me</option></select><button>Send</button>
<textarea>typed</textarea><script>code</script><header>Menu</header><p>The end</p></form>"""


def test_a_page_inside_one_form_is_kept_and_a_form_on_a_page_is_not():
    md, sig = extract_with_signals("<p>Hi</p>" + FORM + "<p>after</p>")
    assert md == "Hi\n\n# Report\n\nAll of the page is in here.\n\nThe end\n\nafter"
    assert sig["forms_kept"] == 1 and sig["forms"] == 0
    md, sig = extract_with_signals("<p>" + "A page with text of its own. " * 9 + "</p>" + FORM)
    assert "Report" not in md and sig["forms"] == 1 and "forms_kept" not in sig


@pytest.mark.parametrize("html, md", [
    (f"<p>a <img src='{PNG}' alt='A red dot'> b</p>", "a A red dot b"), (f"<p>a<img src=' {PNG}'></p>", "a"),
    ("<img src='DATA:image/gif;base64,R0lG' alt=x>", "x"), ("<img src=/a.png alt=x>", "![x](/a.png)")])
def test_a_picture_in_the_page_itself_is_its_alt_text(html, md):
    assert html_to_markdown(html) == md


def test_a_parser_that_fails_says_so(monkeypatch):
    real = extract._MarkdownExtractor.handle_data

    def breaks(self, data):
        if "bad" in data:
            raise ValueError("broken")
        real(self, data)
    monkeypatch.setattr(extract._MarkdownExtractor, "handle_data", breaks)
    md, sig = extract_with_signals("<p>one</p><p>bad</p><p>two</p>")
    assert md == "one" and sig["parse_failed"] is True


# ─── with a real page ────────────────────────────────────────────────────
MENU = "".join(f"<li>Department {n} of the shop</li>" for n in range(40))
PAGES = {
    "/form": f"<title>f</title><form>{LONG}<button>Send</button></form>",
    "/menu": f"<title>m</title><nav><ul>{MENU}</ul></nav><p>Choose one</p>",
    "/short": "<title>s</title><nav>Home About</nav><p>Only a few words here.</p>",
    "/article": f"<title>a</title><article id=a><header><h1>Headline</h1></header>{LONG}</article>{WORDS}",
}


@pytest.fixture(scope="module")
def vb():
    site = Site(PAGES)
    vb = Vb(site)
    yield vb
    vb.close()
    site.close()


def test_a_page_in_one_form_is_read(vb):
    vb.go("/form")
    out = vb("extract")
    assert out["markdown"].count("ordinary words") == 160 and "Send" not in out["markdown"]
    assert "plain_text" not in out and "their text is in the markdown" in out["forms_hint"]


def test_the_visible_text_if_the_markdown_is_nearly_empty(vb):
    vb.go("/menu")
    out = vb("extract")
    assert out["plain_text"] is True and out["markdown"].count("Department") == 40 and "Choose one" in out["markdown"]
    assert out["chars"] == len(out["markdown"])
    out = vb("extract", max_chars=50)
    assert len(out["markdown"]) == 50 and out["truncated"] is True and out["plain_text"] is True
    out = vb("extract", target="nav")
    assert "plain_text" not in out and "Department 39" in out["markdown"]
    vb.go("/short")
    out = vb("extract")
    assert out["markdown"] == "Only a few words here." and "plain_text" not in out


@pytest.mark.parametrize("args", [{}, {"mode": "main"}, {"target": "#a"}])
def test_the_headline_is_there_in_each_mode(vb, args):
    vb.go("/article")
    assert vb("extract", **args)["markdown"].startswith("# Headline")


@pytest.mark.parametrize("read, plain", [("The whole visible text", True), (None, False)])
def test_after_a_failed_parse_the_visible_text_is_given(read, plain):
    from vibatchium.daemon import handlers

    async def text():
        if read is None:
            raise TimeoutError
        return read
    sig = {**extract._EMPTY_SIGNALS, "parse_failed": True}
    md, is_plain = asyncio.run(handlers._or_visible_text("The", sig, text))
    out = handlers._markdown_response(md, sig, 40_000, is_plain)
    assert out["parse_failed"] is True and out.get("plain_text", False) is plain
    assert out["markdown"] == (read or "The")


# ─── a daemon from before the update ─────────────────────────────────────


def test_a_daemon_of_0_24_can_use_these_modules():
    """After an update it goes on running, and loads `search.py` and `extract.py` only when they are
    needed. These are its calls, and what it reads from the answers."""
    # handlers_extra._search
    page = "<a class='result__a' href='https://x.test/rust'>Rust ownership explained</a>"
    asked = []

    async def get(url):
        asked.append(url)
        return answers.pop(0)
    for engine in ("auto", "ddg", "ddg-lite", "bing"):
        search.resolve_ladder(engine)
    with pytest.raises(ValueError):
        search.resolve_ladder("nope")
    answers = [(200, page, None)]
    out = asyncio.run(search.run_ladder(get, "rust ownership", engine="auto", max_results=10, site=None))
    assert out["ok"] is True and out["engine"] == "ddg" and out["reason"] is None
    assert out["results"] == [{"rank": 1, "title": "Rust ownership explained", "url": "https://x.test/rust", "snippet": ""}]
    # It has no browser to offer: the ladder ends there, with a reason.
    answers = [(202, "", None), (None, "", "transport: x")]
    out = asyncio.run(search.run_ladder(get, "rust", engine="auto", max_results=10, site="x.test"))
    assert out["ok"] is False and out["results"] == [] and out["count"] == 0 and out["reason"] == "all_declined" and out["hint"]
    assert [a["engine"] for a in out["attempts"]] == ["ddg", "ddg-lite", "browser"]
    assert "older" in out["attempts"][-1]["rejected"] and answers == [] and len(asked) == 3
    # handlers._extract and _markdown_response
    for html in ("<p>x</p>", "", FORM, "<img alt><p>x</p>"):
        md, sig = extract_with_signals(html)
        assert isinstance(md, str) and isinstance(sig["structure_loss"], bool)
        assert all(isinstance(sig[k], int) for k in ("tables", "table_rows", "table_cells", "svg", "canvas", "img"))
        assert sig.get("forms") in (0, None)        # else it would say that they are left out
    # handlers._extract_fields
    assert extract.parse_field_specs({"a[]": "img@src"}) == [{"name": "a", "selector": "img", "mode": "src", "array": True}]

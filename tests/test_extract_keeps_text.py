"""0.25.0: `extract` doesn't lose text without a word, and what v0.24.0 calls still works."""
from __future__ import annotations

import asyncio

import pytest

from vibatchium import dom_js, extract, read, search
from vibatchium.daemon.handlers import _beside_the_visible_text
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


def test_only_the_named_forms_are_kept():
    page = "<p>Hi</p>" + FORM + "<textarea>out</textarea><nav><form>Menu</form></nav><form>Second</form><p>after</p>"
    md, sig = extract_with_signals(page, keep_forms=[0])
    assert md == "Hi\n\n# Report\n\nAll of the page is in here.\n\nThe end\n\nout\n\nafter"
    assert sig["forms_kept"] == 1 and sig["forms"] == 1 and sig["form_chars"] == len("Second")
    md, sig = extract_with_signals(page, keep_forms=[1])
    assert md == "Hi\n\nout\nSecond\n\nafter" and sig["forms_kept"] == 1
    md, sig = extract_with_signals(page)
    assert "Report" not in md and "Second" not in md and sig["forms"] == 2 and "forms_kept" not in sig


def test_only_text_at_the_first_level_of_a_form_is_counted():
    """What is in its buttons, lists and menus isn't text that gets lost."""
    boxes = "<button>Send it</button><select><option>Pick me</option></select><nav>Menu</nav><textarea>typed</textarea>"
    assert extract_with_signals(f"<form>four{boxes}</form>")[1]["form_chars"] == 4
    assert extract_with_signals(f"<nav><form>four</form></nav>{boxes}")[1]["form_chars"] == 0


@pytest.mark.parametrize("words, forms, keep", [
    (0, [(True, False)], [0]), (199, [(True, False), (False, True)], [0]), (200, [(True, False)], []),
    (5000, [(True, True), (True, False)], [0]), (0, [(False, True)], []), (0, [(True, True)] * 2, []), (0, [], [])])
def test_which_forms_are_the_page(words, forms, keep):
    sig = {"words": words, "forms": len(forms) if len(forms) != 2 or forms[0] != forms[1] else 1}
    assert extract.forms_to_keep(sig, [{"seen": a, "holds": b} for a, b in forms]) == keep


@pytest.mark.parametrize("html, md", [
    (f"<p>a <img src='{PNG}' alt='A red dot'> b</p>", "a A red dot b"), (f"<p>a<img src=' {PNG}'></p>", "a"),
    ("<img src='DATA:image/gif;base64,R0lG' alt=x>", "x"),
    (f"<a href=/item/0><img src='{PNG}' data-src=/a.jpg alt=''></a>", "[image](/item/0)"),
    (f"<a href=/item/0><img src='{PNG}'><b>Lamp</b></a><a href=/1><img src='{PNG}' alt=Chair></a>", "[**Lamp**](/item/0)[Chair](/1)"),
    (f"<a><img src='{PNG}'></a><a href=/x></a>", ""), ("<img src=/a.png alt=x>", "![x](/a.png)")])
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


@pytest.mark.parametrize("html, md", [
    ("<p>a</p><button>Add to cart</button><p>b</p>", "a\n\nb"), (f"<button>{'x' * 200}</button>", ""),
    (f"<p>a</p><button>{'x' * 201}</button>", "a\n\n" + "x" * 201),
    ("<button><div>3:02</div><h3>Headline</h3></button><button>Share</button>", "3:02\n\n### Headline"),
    ("<h2><button>How long?</button></h2><p>Three days.</p>", "## How long?\n\nThree days."),
    ("<nav><h3><button>Menu</button></h3></nav><p>a</p>", "a"), ("<button><svg><title>no</title></svg><script>no</script></button>", ""),
    ("<button><h3>Card</h3><form>name</form>text</button>", "### Card\n\nname\ntext"),
    ("<button>one</button><nav><button>two</button></nav><button><h4>Three</h4></button>", "#### Three")])
def test_a_part_of_the_page_in_a_button_is_kept_and_a_label_is_not(html, md):
    out, sig = extract_with_signals(html)
    assert out == md == read.page(html, "https://a.test/").markdown and not sig["forms"]


def test_the_amounts_are_those_beside_the_buttons():
    page = f"<p>four</p>{ORDER}{_card(1)}<button>Buy</button>"
    md, sig = extract_with_signals(page)
    assert (sig["words"], sig["button_chars"] > 100, sig["beside_buttons"]) == (4, True, "four") and "Offer 1" in md
    signals = read.page(page, "https://a.test/").signals
    assert {k: signals[k] for k in ("words", "button_chars", "form_chars", "beside_buttons")} == {
        k: sig[k] for k in ("words", "button_chars", "form_chars", "beside_buttons")}


def test_read_keeps_the_form_beside_the_cards():
    page = ORDER + "".join(map(_card, range(6)))
    out = read.quick_page(page, "https://a.test/")
    assert "# Your order" in out.markdown and "### Offer 5" in out.markdown and not out.thin
    assert read.quick_page(page + "<script>1</script>", "https://a.test/").thin       # the browser says what the form is
    out = read.quick_page(f"<button>Menu<form><h1>Report</h1>{LONG}</form>", "https://a.test/")
    assert out.markdown.startswith("Menu\n\n# Report") and out.markdown.count("ordinary words") == 160


def test_headings_that_nobody_sees_make_no_button_a_part_of_the_page():
    page = "<noscript><h2>Please turn on JavaScript</noscript><select><h2></select><p>a</p><button>Add to cart</button>"
    assert html_to_markdown(page) == "a" == read.page(page, "https://a.test/").markdown


@pytest.mark.parametrize("box", ["<noscript><p>x</noscript>", "<noframes><p>x</noframes>", "<noembed><p>x</noembed>",
                                 "<iframe><p>x</iframe>", "<select><option><p>x</select>", "<object><p>x</object>",
                                 "<template><p>x</template>", "<svg><g></svg>", "<svg><g>", "<svg><desc><p>x</p></desc></svg>"])
def test_what_is_open_in_a_box_that_ends_does_not_take_the_rest(box):
    """`read` gets the HTML as the page wrote it."""
    assert read.page(f"<p>before</p>{box}<p>after</p>", "https://a.test/").markdown == "before\n\nafter"


def test_a_second_look_that_fails_leaves_the_first(monkeypatch):
    monkeypatch.setattr(extract, "_LONGEST", 300)
    md, sig = extract_with_signals(f"<p>first</p><button><h3>{'x' * 290}</h3></button><p>last</p>")
    assert md == "first\n\nlast" and sig["parse_failed"] is True


# ─── with a real page ────────────────────────────────────────────────────
def _card(n: int) -> str:
    return f"<button><h3>Offer {n}</h3><p>{'Some words about an offer. ' * 5}</p></button>"


ORDER = f"<form><h1>Your order</h1><p>{'The order number 8841 comes on Friday. ' * 4}</p><button>Send</button></form>"
MENU = "".join(f"<li>Department {n} of the shop</li>" for n in range(40))
COOKIES = " ".join(["We use cookies for this and that, and a cookie for the rest."] * 40)
RESULTS = "".join(f"<p>Result number {n} of the search, with some words.</p>" for n in range(40))
BUTTONS = "".join(f"<button>Size number {n} of this shoe</button>" for n in range(12))
PAGES = {
    "/form": f"<title>f</title><form>{LONG}<button>Send</button></form>",
    "/menu": f"<title>m</title><nav><ul>{MENU}</ul></nav><a href=/home><img src=/logo.png></a>",
    "/order": f"<title>o</title><nav><ul>{MENU}</ul></nav><p>Your order 8841 was cancelled. <a href='/refund?id=8841'>Refund form</a></p>",
    "/only-form": "<title>of</title><aside><form><button>Pay the bill</button></form></aside>",
    "/hidden-form": f"<title>h</title><p>The order was sent.</p><form style='display:none'>{COOKIES}</form>",
    "/invisible-form": f"<title>h</title><p>The order was sent.</p><div style='visibility:hidden'><form>{COOKIES}</form></div>",
    "/results-in-form": f"""<title>r</title><div id=all><p>{"Words around the form. " * 12}</p><nav><form>Menu</form></nav>
<form><h1>Results</h1>{RESULTS}</form></div>""",
    "/box-in-form": f"""<title>b</title><div id=all><article><p>{"Words of the article. " * 12}</p>
<form>{"<p>Tell us what you think about this page.</p>" * 20}</form></article></div>""",
    "/watches": f"""<title>0</title><div id=all><p>x</p><form><h1>R</h1>{RESULTS}</form></div><script>
for (const what of ['checkVisibility', 'closest', 'matches']) {{ const real = Element.prototype[what];
  Element.prototype[what] = function (...a) {{ document.title = +document.title + 1; return real.apply(this, a) }} }}</script>""",
    "/buttons": f"""<title>bt</title><nav><ul>{MENU}</ul></nav><main><p>Pick a size.</p>{BUTTONS}</main>""",
    "/only-buttons": f"""<title>bt</title><p>Something about us</p><main>{BUTTONS}</main>""",
    "/order-and-cards": f"<title>oc</title><main>{ORDER}{_card(1)}{_card(2)}{_card(3)}</main>",
    "/plans": "<title>p</title><main><button>Small, 5 a month</button><button><h3>Medium</h3>9 a month</button>"
              "<button>Large, 15 a month</button><button>Huge, 40 a month</button></main>",
    "/quiz": f"<title>q</title><button>Red</button><button>Blue</button><button hidden><h2>Well done</h2>{WORDS}</button>",
    "/button-left-open": f"<title>lo</title><button>Menu<form><h1>Report</h1>{LONG}</form>",
    "/short": "<title>s</title><nav>Home About</nav><p>Only a few words here.</p>",
    "/left-open": f"<title>l</title><div id=all><p>The beginning.</p><div><button>press</div>{LONG}<div><button />press</div><p>The end.</p></div>",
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
    assert "plain_text" not in out and "text is in the markdown" in out["forms_hint"] and out["forms"] == 1


@pytest.mark.parametrize("args", [{}, {"target": "main"}, {"mode": "main"}])
def test_cards_in_buttons_do_not_take_the_place_of_the_rest(vb, args):
    """What is decided by the amount of text was decided by the text of the cards too."""
    vb.go("/order-and-cards")
    out = vb("extract", **args)
    assert "# Your order" in out["markdown"] and "8841" in out["markdown"] and "### Offer 3" in out["markdown"]
    assert "Send" not in out["markdown"] and out["forms_hint"].startswith("1 form(s) whose text is in")


@pytest.mark.parametrize("page, there", [
    ("/plans", ["Medium", "Small, 5", "Large, 15", "Huge, 40"]), ("/quiz", ["Red", "Blue"]),
    ("/button-left-open", ["Report", "ordinary words"])])
def test_a_few_buttons_are_not_taken_for_the_page(vb, page, there):
    vb.go(page)
    out = vb("extract")
    assert out["plain_text"] is True
    assert {x: out["markdown"].count(x.strip("# ")) for x in there if x != "ordinary words"} == {x: 1 for x in there if x != "ordinary words"}


def test_after_a_failed_parse_a_page_of_buttons_has_both():
    async def read():
        return "one two"
    out = asyncio.run(_beside_the_visible_text("### one", {"words": 0, "parse_failed": True, "beside_buttons": ""}, read))
    assert out == ("### one\n\none two", {"plain_text": True})
    out = asyncio.run(_beside_the_visible_text("### one", {"words": 0, "beside_buttons": "![](/a.png)"}, read))
    assert out == ("![](/a.png)\n\none two", {"plain_text": True})


@pytest.mark.parametrize("args", [{}, {"target": "body"}])
def test_a_form_that_nobody_sees_does_not_fill_a_short_page(vb, args):
    for page in ("/hidden-form", "/invisible-form"):
        vb.go(page)
        out = vb("extract", **args)
        assert "cookie" not in out["markdown"] and "The order was sent." in out["markdown"], page
        assert "left out" in out["forms_hint"] and str(len(COOKIES)) in out["forms_hint"]


@pytest.mark.parametrize("args", [{}, {"target": "#all"}, {"mode": "main"}])
@pytest.mark.parametrize("page, there, gone", [
    ("/results-in-form", "Result number 39", None),         # a headline in the form, and text around it
    ("/box-in-form", None, "Tell us what you think")])      # a box beside an article
def test_a_form_stays_if_it_holds_the_content(vb, args, page, there, gone):
    vb.go(page)
    md = vb("extract", **args)["markdown"]
    assert (there is None or there in md) and (gone is None or gone not in md)


def test_the_question_about_the_forms_is_asked_only_if_there_is_more_text_in_them(vb):
    """In vb's own world, and the page doesn't see it."""
    vb.go("/watches")
    vb("extract")
    vb("extract", target="#all")
    assert vb("title")["title"] == "0"


def test_a_short_page_stays_as_it_is(vb):
    """A confirmation is short. The menus of the shop were given in its place."""
    vb.go("/order")
    md = "Your order 8841 was cancelled. [Refund form](/refund?id=8841)"
    out = vb("extract")
    assert out["markdown"] == md and "plain_text" not in out
    assert out["more_text"] == len(vb("text")["text"].strip()) - len(md) > 800
    assert vb("extract", max_chars=30)["markdown"] == md[:30]
    out = vb("extract", target="p")
    assert out["markdown"] == md and "more_text" not in out
    vb.go("/short")
    out = vb("extract")
    assert out["markdown"] == "Only a few words here." and "plain_text" not in out and "more_text" not in out


def test_the_visible_text_follows_if_the_markdown_has_none(vb):
    vb.go("/menu")
    out = vb("extract")
    assert out["plain_text"] is True and out["markdown"].count("Department") == 40 and "more_text" not in out
    assert out["markdown"].startswith("[![](/logo.png)](/home)\n\n") and out["chars"] == len(out["markdown"])
    out = vb("extract", max_chars=50)
    assert len(out["markdown"]) == 50 and out["truncated"] is True and out["plain_text"] is True
    out = vb("extract", target="nav")
    assert "plain_text" not in out and "Department 39" in out["markdown"]
    vb.go("/only-form")
    out = vb("extract", target="aside")
    assert out["plain_text"] is True and "Pay" in out["markdown"]
    assert "left out" not in out["forms_hint"] and "without" not in out["forms_hint"]       # all of it is there


@pytest.mark.parametrize("args", [{}, {"target": "#all"}, {"mode": "main"}])
def test_what_is_never_closed_does_not_take_the_rest(vb, args):
    """The HTML of a part is written by the browser too, with every end tag."""
    vb.go("/left-open")
    md = vb("extract", **args)["markdown"]
    assert md.startswith("The beginning.") and md.endswith("The end.") and "press" not in md


def test_main_does_not_give_the_whole_page_for_a_short_block(vb):
    vb.go("/buttons")
    out = vb("extract", mode="main")
    assert out["main_content"] is True and "Pick a size." in out["markdown"]
    assert "Department" not in out["markdown"] and "plain_text" not in out and "more_text" not in out
    vb.go("/only-buttons")
    out = vb("extract", mode="main")                    # that block has no text at all
    assert out["main_content"] is False and out["main_fallback"] is True and "Something about us" in out["markdown"]


@pytest.mark.parametrize("closed", [False, True])
def test_the_target_may_be_gone_after_the_first_question(monkeypatch, closed):
    """The second one is whether it is inside of an article."""
    from types import SimpleNamespace

    from vibatchium.daemon import handlers
    from vibatchium.daemon.server import Daemon

    class Loc:
        async def inner_html(self, **_):
            return "<header>Sold out</header><p>The last one is gone.</p>"

        async def evaluate_all(self, *_):
            if closed:
                raise RuntimeError("Page crashed")
            return False

        async def evaluate(self, *_a, **_k):
            raise RuntimeError("Timeout 30000ms exceeded")

        async def inner_text(self, **_):
            return "The last one is gone."
    monkeypatch.setattr(handlers, "_resolve_target", lambda *_: Loc())
    d = Daemon()
    monkeypatch.setattr(d.registry, "get", lambda *_: SimpleNamespace())
    ask = d._handlers["extract"](d, {"target": "#x"})
    if closed:
        with pytest.raises(RuntimeError, match="crashed"):
            asyncio.run(ask)
    else:
        assert asyncio.run(ask)["markdown"] == "The last one is gone."


@pytest.mark.parametrize("args", [{}, {"mode": "main"}, {"target": "#a"}])
def test_the_headline_is_there_in_each_mode(vb, args):
    vb.go("/article")
    assert vb("extract", **args)["markdown"].startswith("# Headline")


@pytest.mark.parametrize("read", ["The whole visible text", None])
def test_after_a_failed_parse_the_visible_text_follows(read):
    from vibatchium.daemon import handlers

    async def text():
        if read is None:
            raise TimeoutError
        return read
    sig = {**extract._EMPTY_SIGNALS, "parse_failed": True, "words": 3}
    md, seen = asyncio.run(handlers._beside_the_visible_text("The", sig, text))
    out = handlers._markdown_response(md, sig, 40_000, seen)
    assert out["parse_failed"] is True and out.get("plain_text", False) is bool(read)
    assert out["markdown"] == ("The\n\nThe whole visible text" if read else "The")


def test_a_page_that_crashes_while_its_text_is_read_is_no_success():
    from vibatchium.daemon import handlers

    async def crashes():
        raise RuntimeError("Page.inner_text: Page crashed")
    with pytest.raises(RuntimeError, match="crashed"):
        asyncio.run(handlers._beside_the_visible_text("", dict(extract._EMPTY_SIGNALS), crashes))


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
        assert "forms_kept" not in sig              # it only knows that they are left out
    # handlers._extract_fields
    assert extract.parse_field_specs({"a[]": "img@src"}) == [{"name": "a", "selector": "img", "mode": "src", "array": True}]


FORMS = ["<form>a</form>", "<button><h3>Card</h3><form>a</form></button><form>b</form>", "<button>go<form>a</form></button>",
         "<button hidden><form>a</form></button><form>b</form>", "<nav hidden><form>a</form></nav><form>b</form>",
         "<div hidden><form>a</form></div>", "<header hidden><form>a</form></header>",
         "<main><header hidden><form>a</form></header></main>", "<header><section hidden><form>a</form></section></header>",
         "<template hidden><form>a</form></template><form>b</form>", "<noscript hidden><form>a</form></noscript>",
         "<div hidden><template><form>a</form></template><noscript><form>a</form></noscript></div><form>b</form>",
         "<aside><button><h3>x</h3><form>a</form></button></aside><form><button>x</button></form>"]


def test_the_page_and_both_parsers_count_the_same_forms(vb):
    """If they don't, none is kept: `forms_to_keep` takes it that the page has changed."""
    for html in FORMS:
        vb("content", html=html)
        page = vb("eval", expr="document.documentElement.outerHTML")["value"]
        count = len(vb("eval", expr=f"({dom_js.KEEP_FORMS_PAGE})()")["value"])
        assert (extract_with_signals(page)[1]["forms"], read.page(page, "https://a.test/").signals["forms"]) == (count, count), html

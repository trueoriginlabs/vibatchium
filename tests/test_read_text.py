"""What `read` makes of HTML (0.27.0), without a daemon."""
from __future__ import annotations

import itertools
import re
import time

import pytest

from vibatchium import read

U = "https://a.test/dir/page"


def md(html, **kw):
    return read.page(html, U, **kw).markdown


# ─── characters ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("raw, header, want", [
    ("Привет".encode("cp1251"), "text/html; charset=windows-1251", "Привет"),
    ("Привет".encode("cp1251"), 'text/html; charset="Windows-1251"', "Привет"),
    ("日本".encode("cp932"), "text/html;charset=Shift_JIS", "日本"),
    ("中文".encode("gbk"), "text/html; charset=gb2312", "中文"),
    ("한국".encode("cp949"), "text/html; charset=euc-kr", "한국"),
    ("“é€”".encode("cp1252"), "text/html; charset=iso-8859-1", "“é€”"),      # as browsers do
    ("é".encode(), "text/html", "é"), (b"\xef\xbb\xbf\xc3\xa9", "text/html; charset=latin1", "é"),
    ("é".encode("utf-16"), "text/html", "é"), (b"a\xffb", "text/html; charset=utf-8", "a�b"),
    (b"\xe9", "text/html", None), (b"x", "text/html; charset=utf-7", None), (b"x", "text/html; charset=rot13", None),
    (b"x", "text/html; charset=idna", None), (b"x", "text/html; charset=no-such", None)])
def test_characters(raw, header, want):
    assert read.decode(raw, header, False) == want


@pytest.mark.parametrize("tag", ['<meta charset="windows-1251">', "<META CHARSET=windows-1251 />",
                                 '<meta http-equiv="Content-Type" content="text/html; charset=windows-1251">',
                                 '<!-- <meta charset="utf-8"> --><meta charset="windows-1251">'])
def test_characters_named_in_the_page(tag):
    assert read.decode(tag.encode() + "Привет".encode("cp1251"), "text/html", False).endswith("Привет")


def test_a_cut_in_the_middle_of_a_letter():
    raw = "ab€".encode()
    assert read.decode(raw[:-1], "text/html", True) == "ab" and read.decode(raw[:-1], "text/html", False) is None


# ─── addresses ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("head, href, want", [
    ("", "/x", "https://a.test/x"), ("", "x y", "https://a.test/dir/x%20y"), ("", "?q=1", "https://a.test/dir/page?q=1"),
    ("", "//b.test/x", "https://b.test/x"), ("", " /a\nb ", "https://a.test/ab"), ("", "mailto:a@b.test", "mailto:a@b.test"),
    ("<base href='https://c.test/d/'><base href='https://no.test/'>", "x", "https://c.test/d/x"),
    ("<base target=_blank><base href='/e/'>", "x", "https://a.test/e/x"), ("", "http://[", "http://[")])
def test_links_are_whole(head, href, want):
    assert md(f"<head>{head}</head><p><a href='{href}'>go</a>") == f"[go]({want})"


def test_a_picture_and_a_link_that_leads_nowhere():
    assert md("<img src=/p.png alt=Cat>") == "![Cat](https://a.test/p.png)"
    assert md("<p>a <a href=' javascript:go()'>press</a> b") == "a press b"


# ─── what the page hides ───────────────────────────────────────────────────
@pytest.mark.parametrize("html, want, hidden", [
    ("<p hidden>no</p><p>yes", "yes", 2), ("<p hidden>no<p>yes", "yes", 2), ("<div><p hidden>no</div>yes", "yes", 2),
    ("<div style='color:red; DISPLAY : none !important'>no</div>yes", "yes", 2),
    ("<div style='display:none;display:block'>yes</div>", "yes", 0), ("<div style='background:url(display:none)'>yes</div>", "yes", 0),
    ("<ul><li hidden>no<li>yes</ul>", "- yes", 2), ("<ul><li hidden>no<ul><li>no</ul>no<li>yes</ul>", "- yes", 6),
    ("<table><tr><td hidden>no<td>yes</table>", "| yes", 2), ("<table><tr hidden><td>no<tr><td>yes</table>", "| yes", 2),
    ("<dl><dt hidden>no<dd>yes</dl>", "yes", 2), ("<div hidden>no</span>no</b>no</div>yes", "yes", 6),
    ("<div hidden>no<br><img src=x>no</div>yes", "yes", 4), ("<div hidden/>no</div>yes", "yes", 2),
    ("<span><div hidden>no</span>no</div>yes", "yes", 4), ("<b>a<p hidden>no</b>no</p>yes", "**a**yes", 4),
    ("<table hidden><tr><td>no</div>no</table>yes", "yes", 4), ("<input hidden>yes", "yes", 0),
    ("<body style='display:none'>yes", "yes", 0), ("<div hidden><script>var no</script>no</div>yes", "yes", 2),
    ("<a href=/x hidden>no</a>yes", "yes", 2), ("<p hidden=until-found>no</p>yes", "yes", 2),
    ("<nav><p hidden>no</p>menu</nav>yes", "yes", 0), ("<svg><path hidden/></svg>yes", "yes", 0)])
def test_hidden_text(html, want, hidden):
    out = read.page(html, U)
    assert (out.markdown.strip(), out.hidden) == (want, hidden)


def test_a_link_that_never_ends_does_not_take_the_rest():
    assert md("<div><a href=/x>go</div><p>after") == "[go](https://a.test/x)\n\nafter"
    assert "after" in md("<a href=/x><p hidden>no</a></p><p>after</p>")


@pytest.mark.parametrize("left_open", [
    "<form><input name=q><button name=go /></form>", "<div><button>go</div>", "<select><option>a<option>b</select>",
    "<select><option>a</select>", "<header><form><button>go</form></header>", "<div><select><option>a</div>", "</button></nav></form>",
    "<header></button>menu</header>", "<form><textarea>x</textarea><select><option>a</form>", "<nav><nav>menu</nav></nav>"])
def test_what_is_never_closed_does_not_take_the_rest(left_open):
    """Buttons and options are often left open. Their text isn't for the reader, but what follows them is."""
    out = read.page(f"<p>before</p>{left_open}<p>after</p>", U)
    assert [line for line in out.markdown.split("\n") if line] == ["before", "after"], out.markdown
    assert out.prose == len("beforeafter")


def test_ordinary_pages_stay_as_extract_has_them():
    from vibatchium.extract import html_to_markdown
    html = ("<title>t</title><nav>menu</nav><h1>Head <em>line</em></h1><p>One<br>two <b>three</b></p><ul><li>a<ol><li>b</ol></ul>"
            "<table><tr><th>x<th>y<tr><td>1<td>2</table><pre>  code\n    more</pre><blockquote>said</blockquote><footer>f</footer>")
    assert md(html) == html_to_markdown(html)


FRAMED = ("<frameset cols='20%,*'><frame src=/a><frame src=/b><noframes><body>" + "<p>Your browser has no frames, words. " * 20
          + "</body></noframes></frameset>")


@pytest.mark.parametrize("raw", [True, False])
@pytest.mark.parametrize("name", ["noframes", "noembed"])
def test_what_is_for_browsers_without_frames_is_no_text(monkeypatch, raw, name):
    """No browser shows it. Older versions of Python read its tags as tags."""
    from vibatchium.extract import html_to_markdown
    if not raw:
        monkeypatch.setattr(read._Reader, "CDATA_CONTENT_ELEMENTS", ("script", "style"))
    html = f"<p>before</p><{name}><body><p>no <a href=/x>no</a></body></{name}><p>after</p>"
    assert md(html) == html_to_markdown(html) == "before\n\nafter"
    assert read.page(FRAMED, U, xml=True).markdown == read.page(FRAMED, U).markdown == ""


# ─── enough, or not ────────────────────────────────────────────────────────
@pytest.mark.parametrize("html, thin", [
    ("<div id=app></div><script src=/a.js></script>", True), ("<p>short", False),
    ("<p>short<script type='application/ld+json'>{}</script>", False), ("<p>short<script type=module src=x></script>", True),
    ("<ul>" + "<li><a href=/x>a link with some words</a>" * 100 + "</ul><script>1</script>", True),
    ("<p>" + "words " * 200 + "<script>1</script>", False), ("<p hidden>" + "words " * 200 + "</p><script>1</script>", True),
    ("<nav>" + "words " * 200 + "</nav><script>1</script>", True), ("<frameset><frame src=/a></frameset>", True),
    (FRAMED, True), (FRAMED.replace("<p>", "<li><a href=/x>"), True), ("<head><title>t</title>" + FRAMED, True),
    ("<frameset><frame src=/a></frameset><p>" + "words " * 200, True), ("<frameset cols=*></frameset>" + "words " * 200, True),
    ("words " * 200 + "<!-- <frameset><frame src=/a></frameset> -->", False),
    ("words " * 200 + "<template><frameset><frame src=/a></frameset></template>", False),
    ("words " * 200 + "<div hidden><frame src=/a></div>", False), ("words " * 200 + "<noscript><frame src=/a></noscript>", False),
    ("<meta http-equiv=refresh content='0;url=/x'>moved", True)])
def test_thin(html, thin):
    assert read.quick_page(html, U).thin is thin


def test_a_page_that_is_one_form():
    form = "<form action=/x>" + "<p>words of the page</p>" * 9 + "</form>"
    assert "words of the page" in read.quick_page(form, U).markdown
    assert read.quick_page(form + "<script>1</script>", U).thin


def test_the_title():
    assert read.page("<title> A \n &amp; B </title><svg><title>icon</title></svg><p>x", U).title == "A & B"


@pytest.mark.parametrize("piece", ["<div>", "<p hidden>", "</b>", "<b>", "<li hidden>", "<td>", "<!--", "<a href=x>", "<a ",
                                   "<meta charset", "<div hidden>x</span>", "<table><tr><td>", "<form>", "display:none;",
                                   "<select><option>", "<option>", "<button />", "<form><button>x</form>", "</button>", "<nav>x",
                                   "<header><select><option>x</header>", "<footer hidden><button>x</b>", "<button>",
                                   "<button><h3>x", "<button><h3>x</h3></button>", "<h2><button>x", "<button><table><td>",
                                   "<button><table><td><h3>x", "<li><ol>", "<ol><li>x", "<ul><li>", "<h1>", "<hr>", "<blockquote>",
                                   "<td>x", "<head>", "<head>x", "<a href=x>y", "<a href=x><td>", "<template shadowrootmode=open>", "<nav><button><h3>x</h3></button>", "<form><h3><button>x"])
def test_no_page_takes_long(piece):
    """Twice the page may take a little more than twice the time, and become twice the text."""
    def took(n):
        html, a = piece * n, time.perf_counter()
        read.decode(html.encode(), "text/html", False)
        long.append(len(read.page(html, U).markdown) / len(html))
        return time.perf_counter() - a
    long = []
    small = max(min(took(10_000) for _ in range(2)), 0.01)
    assert took(40_000) < 12 * small + 0.2
    assert max(long) < 20


@pytest.mark.parametrize("base", ["http://shop.test/" + "x" * 1_000_000, "http://shop.test/" + "x" * 2_000])
def test_a_long_address_is_not_repeated_for_ever(base):
    md = read.page(f"<base href='{base}/'>" + "<a href=y>word</a> " * 20_000, U).markdown
    assert md.startswith("[word](http://shop.test/x") and md.count("word") == 20_000 and len(md) < 12_000_000


def test_a_small_page_does_not_become_a_huge_text():
    a = time.perf_counter()
    out = read.page("<p>first</p>" + "<ol>" * 32 + "<li>" * 1_200_000, U)
    assert out.signals["parse_failed"] and out.markdown.startswith("first") and len(out.markdown) < 10_200_000
    assert time.perf_counter() - a < 8


def test_a_list_goes_so_deep():
    lines = read.page("<ul><li>x" * 40 + "</ul>" * 40, U).markdown.splitlines()
    assert lines[31] == "  " * 31 + "- x" and {len(line) for line in lines[32:]} <= {len(lines[31]), len(lines[31]) + 2}


# ─── a time limit ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("piece", ["<p>x", "</b>", "words <b>x</b> ", "<button><h3>x</h3></button>", "<form>x</form>"])
def test_it_stops_when_told_to(piece):
    asked = []

    def until():
        asked.append(1)
        return len(asked) > 3
    out = read.quick_page("<p>first</p>" + piece * 50_000, U, until=until)
    assert out.signals["parse_failed"] and out.markdown.startswith("first") and len(asked) == 4


def test_what_was_read_before_the_limit_stays():
    """A page with content in a button is read twice, and the second time may be cut short."""
    html = "<p>first</p><button><h3>Title</h3></button>" + "<p>x" * 50_000 + "<p>last"
    asked = []
    read.page(html, U, until=lambda: asked.append(1))
    now = itertools.count(1)
    out = read.page(html, U, until=lambda: next(now) > len(asked) * 3 // 4)
    assert out.markdown.endswith("last") and out.signals["parse_failed"]


# ─── where the head ends, and links ────────────────────────────────────────
@pytest.mark.parametrize("html, text", [
    ("<head><title>T</title><h1>One</h1><p>Two", "# One\n\nTwo"), ("<head><title>T</title>One<p>Two", "One\n\nTwo"),
    ("<html><head><meta charset=utf-8><link rel=x><style>no</style><script>no</script>\n <body>One", "One"),
    ("<head><noscript><img src=/no></noscript><title>T</title></head>One", "One"), ("<head><head><title>T</title></head>One", "One"),
    ("<p>One<head><title>no</title>Two", "OneTwo"), ("<head></body>One", "One"),
    ("<a href=/1><h2>Headline</h2>More<a href=/2>Tag</a></a>", None), ("One <a href=/1>open", "One [open](https://a.test/1)"),
    ("<a href=/1>one<div>two<a href=/2>three</a>four</div>", "[one two](https://a.test/1)[three](https://a.test/2)four"),
    ("<a href=/1>one<div hidden><a href=/2>no</a></div>two", "[one](https://a.test/1)two"),
    ("<a href=/1>one<table><tr><td><a href=/2>two</a></table>", None)])
def test_as_a_browser_reads_it(html, text):
    out = read.page(html, U).markdown
    if text is None:
        for word in re.findall(r">([A-Za-z]+)<", html):
            assert word in out, out
    else:
        assert out == text


def test_text_in_a_web_component_is_counted():
    html = "<p>One</p><x-a><template shadowrootmode=open><style>no</style><p>four</p></template></x-a><template>no</template>"
    out = read.page(html, U)
    assert out.markdown == "One" and out.left_out == 4


# ─── what is left out ──────────────────────────────────────────────────────
@pytest.mark.parametrize("html, left", [
    ("<header>abc</header><nav>de</nav><aside>f</aside><footer>gh</footer><form>i<button>jk</button></form>", 11),
    ("<footer>ab<script>no</script><style>no</style><svg><text>no</text></svg><noscript>no</noscript></footer>", 2),
    ("<form>ab<select><option>no<option>no</select><textarea>no</textarea></form>", 2),
    ("<footer hidden>no</footer><footer><p style='display:none'>no</p>ab</footer>", 2),
    ("<head><title>no</title></head><script>no</script><button>ab</button>", 2),
    ("<article><header>given</header></article>", 0), ("<aside><p>ab<div><nav>cd", 4)])
def test_it_counts_what_it_leaves_out(html, left):
    assert read.page(f"<p>given</p>{html}", U).left_out == left


@pytest.mark.parametrize("prose, script, thin", [(599, 0, True), (600, 0, False), (3000, 300_000, False), (3000, 400_000, True)])
def test_little_text_and_little_text_for_its_size(prose, script, thin):
    html = f"<p>{'x' * prose}</p><script>{'y' * script}</script>"
    assert read.page(html, U).thin is thin
    assert not read.page(html.replace("<script>", "<script type=text/plain>"), U).thin      # nothing that could add to it


# ─── buttons ───────────────────────────────────────────────────────────────
LONG = "word " * 60


@pytest.mark.parametrize("html, want, left", [
    ("<button>Add to cart</button>", "", 11),
    ("<ul><li><button><div>3:02</div><h3>Headline</h3></button></ul>", "- 3:02\n\n### Headline", 0),       # a card
    ("<h2><button aria-expanded=false>How long?</button></h2><p>Three days.", "## How long?\n\nThree days.", 0),
    ("<h2><span><button>How long?</button></span></h2>", "## How long?", 0),
    ("<button>How long?</button><div>Three days.</div>", "Three days.", 9),
    (f"<button>{LONG}</button>", LONG.strip(), 0), (f"<button>{'x' * 200}</button>", "", 200),
    ("<nav><button><h3>Menu</h3></button></nav>", "", 4), ("<nav><h3><button>Menu</button></h3>x</nav>", "", 5),
    (f"<footer><button>{LONG}</button></footer>", "", 299), ("<form><h3><button>Send</button></h3></form>", "", 4),
    ("<button hidden><h3>no</h3></button>", "", 0), ("<div style='display:none'><button>no</button></div>", "", 0),
    ("<button>ab<h3 hidden>no</h3></button>", "", 2), ("<button><svg><title>no</title></svg></button>", "", 0),
    (f"<button>ab<script>{LONG}</script><style>{LONG}</style></button>", "", 2),
    ("<a href=/x><button>Buy</button></a>", "", 3), ("<a href=/x>go <button>Buy</button></a>", "[go](https://a.test/x)", 3),
    ("<a href=/x><button><h3>News</h3></button></a>", "[### News](https://a.test/x)", 0),
    ("<button><a href=/x>go</a></button>", "", 2), ("<button><h3><a href=/x>go</a></h3></button>", "### [go](https://a.test/x)", 0),
    ("<button>one<button>two", "", 6), ("<button><h3>One</h3><button>two</button>", "### One", 3),
    ("<button>one</button><b>after</b><button><h3>Two</h3></button>", "**after**\n\n### Two", 3)])
def test_a_button_is_a_label_or_holds_the_content(html, want, left):
    """A label is left out and counted. With a heading, in one, or longer than a label can be, it is content."""
    out = read.page(f"<p>before</p>{html}", U)
    assert (out.markdown.removeprefix("before").strip(), out.left_out) == (want, left)


@pytest.mark.parametrize("button", ["<button>press", "<button/>", "<div><button name=a />"])
def test_a_button_that_never_ends_does_not_hide_the_page(button):
    out = read.quick_page(f"<p>before</p>{button}<p>after {LONG}</p><p>the end</p>", U)
    assert "after word" in out.markdown and out.markdown.endswith("the end") and out.left_out == 0
    assert out.prose > 300
    short = read.quick_page(f"<p>before</p>{button}<p>after</p>", U)
    assert "after" not in short.markdown and short.left_out >= 5


def test_a_button_in_a_page_that_is_one_form():
    form = f"<form><h3><button>Question</button></h3><p>{LONG}</p><button>Send</button></form>"
    out = read.quick_page(form, U)
    assert out.markdown.startswith("### Question") and "Send" not in out.markdown and out.left_out == 4

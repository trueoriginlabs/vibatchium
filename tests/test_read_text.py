"""What `read` makes of HTML (0.27.0), without a daemon."""
from __future__ import annotations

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


# ─── enough, or not ────────────────────────────────────────────────────────
@pytest.mark.parametrize("html, thin", [
    ("<div id=app></div><script src=/a.js></script>", True), ("<p>short", False),
    ("<p>short<script type='application/ld+json'>{}</script>", False), ("<p>short<script type=module src=x></script>", True),
    ("<ul>" + "<li><a href=/x>a link with some words</a>" * 100 + "</ul><script>1</script>", True),
    ("<p>" + "words " * 200 + "<script>1</script>", False), ("<p hidden>" + "words " * 200 + "</p><script>1</script>", True),
    ("<nav>" + "words " * 200 + "</nav><script>1</script>", True), ("<frameset><frame src=/a></frameset>", True),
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
                                   "<header><select><option>x</header>", "<footer hidden><button>x</b>"])
def test_no_page_takes_long(piece):
    """Twice the page may take a little more than twice the time."""
    def took(n):
        html, a = piece * n, time.perf_counter()
        read.decode(html.encode(), "text/html", False)
        read.page(html, U)
        return time.perf_counter() - a
    small = max(min(took(20_000) for _ in range(2)), 0.01)
    assert took(80_000) < 12 * small + 0.2


# ─── what is left out ──────────────────────────────────────────────────────
@pytest.mark.parametrize("html, left", [
    ("<header>abc</header><nav>de</nav><aside>f</aside><footer>gh</footer><form>i<button>no</button></form>", 9),
    ("<footer>ab<script>no</script><style>no</style><svg><text>no</text></svg><noscript>no</noscript></footer>", 2),
    ("<form>ab<select><option>no<option>no</select><textarea>no</textarea></form>", 2),
    ("<footer hidden>no</footer><footer><p style='display:none'>no</p>ab</footer>", 2),
    ("<head><title>no</title></head><script>no</script><button>no</button>", 0),
    ("<article><header>given</header></article>", 0), ("<aside><p>ab<div><nav>cd", 4)])
def test_it_counts_what_it_leaves_out(html, left):
    assert read.page(f"<p>given</p>{html}", U).left_out == left


@pytest.mark.parametrize("prose, script, thin", [(599, 0, True), (600, 0, False), (3000, 300_000, False), (3000, 400_000, True)])
def test_little_text_and_little_text_for_its_size(prose, script, thin):
    html = f"<p>{'x' * prose}</p><script>{'y' * script}</script>"
    assert read.page(html, U).thin is thin
    assert not read.page(html.replace("<script>", "<script type=text/plain>"), U).thin      # nothing that could add to it

"""What `read` makes of a page's HTML, without a browser: which characters, which text, and whether
that is enough or the page needs its scripts."""
from __future__ import annotations

import codecs
import dataclasses
import re
from urllib.parse import urljoin

from .extract import _CONTENT, _HEADINGS, _NO_TEXT, _SKIP_SUBTREE, _MarkdownExtractor, _structure_loss

#: With scripts, a page is read in a browser if it has fewer characters than this outside of links, or less
#: text than this part of its HTML. Shops and lists can send a few entries and fetch the rest.
THIN = 600
SPARSE = 0.008

# ─── characters ────────────────────────────────────────────────────────────
#: The names that pages use, as browsers read them, and what Python calls that. Any other name, such as
#: `utf-7` or one that Python alone knows, is left to the browser.
_CHARSETS = {name: codec for codec, names in {
    "utf-8": "utf-8 utf8 unicode-1-1-utf-8", "utf-16-le": "utf-16 utf-16le unicode", "utf-16-be": "utf-16be",
    "cp1252": "windows-1252 cp1252 x-cp1252 iso-8859-1 iso8859-1 iso88591 iso_8859-1 latin1 latin-1 l1 ascii us-ascii",
    "iso8859-2": "iso-8859-2 iso8859-2 iso_8859-2 latin2 l2", "iso8859-3": "iso-8859-3 latin3",
    "iso8859-4": "iso-8859-4 latin4", "iso8859-5": "iso-8859-5 iso8859-5 cyrillic", "iso8859-6": "iso-8859-6 arabic",
    "iso8859-7": "iso-8859-7 iso8859-7 greek", "iso8859-8": "iso-8859-8 iso-8859-8-i hebrew logical",
    "iso8859-10": "iso-8859-10 latin6", "iso8859-13": "iso-8859-13", "iso8859-14": "iso-8859-14",
    "iso8859-15": "iso-8859-15 iso8859-15 latin9 l9", "iso8859-16": "iso-8859-16",
    "cp866": "ibm866 cp866 866", "koi8-r": "koi8-r koi8 koi koi8_r", "koi8-u": "koi8-u koi8-ru",
    "mac-roman": "macintosh mac x-mac-roman", "mac-cyrillic": "x-mac-cyrillic x-mac-ukrainian",
    "cp874": "windows-874 iso-8859-11 tis-620", "cp1250": "windows-1250 cp1250 x-cp1250",
    "cp1251": "windows-1251 cp1251 x-cp1251", "cp1253": "windows-1253 cp1253", "cp1254": "windows-1254 cp1254 iso-8859-9 latin5",
    "cp1255": "windows-1255 cp1255", "cp1256": "windows-1256 cp1256", "cp1257": "windows-1257 cp1257",
    "cp1258": "windows-1258 cp1258", "gb18030": "gb18030 gbk gb2312 gb_2312-80 x-gbk chinese",
    "big5hkscs": "big5 big5-hkscs x-x-big5 cn-big5", "euc_jp": "euc-jp x-euc-jp",
    "cp932": "shift_jis shift-jis sjis x-sjis ms_kanji windows-31j", "iso2022_jp": "iso-2022-jp",
    "cp949": "euc-kr ks_c_5601-1987 korean windows-949 ksc5601"}.items() for name in names.split()}
_BOMS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
_IN_HEADER = re.compile(r"""charset\s{0,9}=\s{0,9}["']?([^\s"';,]{1,60})""", re.I)
_IN_META = re.compile(rb"""<meta[\s/][^>]{0,500}?charset\s{0,9}=\s{0,9}["']?\s{0,9}([^\s"'/>;]{1,60})""", re.I)


def decode(raw: bytes, content_type: str, cut: bool) -> str | None:
    """The text, or None if its character set isn't known. ``cut``: it goes on after ``raw``."""
    for mark, codec in _BOMS:
        if raw.startswith(mark):
            return raw[len(mark):].decode(codec, "replace")
    named = None
    if found := _IN_HEADER.search(content_type):
        named = found[1]
    elif found := _IN_META.search(_without_comments(raw[:16384])):
        named = found[1].decode("latin-1")
        if named.lower().startswith("utf-16"):      # it was readable up to here, so it isn't that
            named = "utf-8"
    if named is not None:
        codec = _CHARSETS.get(named.lower())
        return None if codec is None else raw.decode(codec, "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        if cut and exc.start >= len(raw) - 3:       # in the middle of a letter
            return raw[:exc.start].decode("utf-8")
        return None


def _without_comments(head: bytes) -> bytes:
    out, at = [], 0
    while (begin := head.find(b"<!--", at)) >= 0:
        out.append(head[at:begin])
        if (at := head.find(b"-->", begin + 4) + 3) < 3:
            return b"".join(out)
    return b"".join([*out, head[at:]])


# ─── text ──────────────────────────────────────────────────────────────────
_VOID = frozenset("area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr".split())
_CELLS = frozenset(("td", "th"))
_ROWS = frozenset(("tr", "td", "th"))
_ROW_GROUPS = frozenset(("tbody", "thead", "tfoot", "tr", "td", "th", "caption", "colgroup"))
#: What an end tag inside of them can't close outside of them.
_WALLS = frozenset(("table", "td", "th", "caption", "template", "object", "marquee", "applet", "html"))
_LISTS = frozenset(("ul", "ol", "menu", "dl"))
#: These begin on a line of their own, so an open <p> ends before them.
_ENDS_P = frozenset(
    "address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption figure footer form h1 h2 h3 "
    "h4 h5 h6 header hgroup hr li listing main menu nav ol p plaintext pre search section summary table ul xmp".split())
_BLOCKS = _ENDS_P | _ROW_GROUPS | _WALLS | {"body", "iframe", "select", "button", "textarea", "title", "script", "style"}
_INNER = _BLOCKS - _WALLS - _ROW_GROUPS
_NOT_WALLED = _WALLS | _ROW_GROUPS
#: Whatever else begins ends the <head>, also without its end tag.
_IN_HEAD = frozenset("html head base basefont bgsound link meta title noscript noframes style script template".split())
#: Whole addresses may add so many characters to a page. After that, links stay as the page wrote them.
_MORE_ADDRESS = 5_000_000
#: So many tags and pieces of text between two looks at the time.
_LOOK_AT = 512
#: An <svg> ends before these, unless they are in a part of it that holds HTML.
_ENDS_SVG = frozenset(
    "b big blockquote body br center code dd div dl dt em embed h1 h2 h3 h4 h5 h6 head hr i img li listing menu meta nobr ol p "
    "pre ruby s small span strong strike sub sup table tt u ul var".split())
_RUNS = re.compile(r"^(?:|module|(?:text|application)/(?:x-)?(?:java|ecma|j)script)$", re.I)


@dataclasses.dataclass
class Page:
    markdown: str
    title: str
    signals: dict           # as `extract.extract_with_signals` gives them
    prose: int              # characters outside of links
    hidden: int             # characters left out because the page hides them
    left_out: int           # characters left out in headers, menus, asides, footers, forms and buttons
    scripted: bool          # it has scripts, or leads on to other pages by itself
    framed: bool            # its text is in other pages: it is made of frames

    @property
    def thin(self) -> bool:
        sig = self.signals
        # If most of the text is in forms, only a browser can say whether they are the page.
        return self.framed or self.scripted and (
            self.prose < THIN or sig["words"] + sig["button_chars"] < SPARSE * sig["html_chars"] or sig["form_chars"] > sig["words"])


class _OutOfTime(Exception):
    pass


class _Reader(_MarkdownExtractor):
    """The Markdown of `extract`, with whole addresses and without what the page itself hides.

    An element ends where a browser would end it, also without its end tag: `<p hidden>` must not take
    the rest of the page with it."""

    def __init__(self, url: str, *, xml: bool = False, until=None, **how) -> None:
        super().__init__(**how)
        self._base, self._based, self._xml = url, False, xml
        self._open: list[str] = []                  # the elements that are open here
        self._at: dict[str, list[int]] = {}         # where in it each kind is
        self._hidden_from: int | None = None        # where in it the hidden one is
        self._skipped = 0                           # open ones whose text is no text of the page
        self._deep: list[int] = []                  # for each open one: how much deeper in what is left out it is
        self._title: list[str] = []
        self.titled = self.scripted = self.framed = False
        self._shadows: list[int] = []               # the places of the open templates whose text is shown
        self._until, self._steps, self._added = until, 0, 0
        self.prose = self.hidden = self.left_out = 0
        self._button_places: list[int] = []         # of each in `_in_buttons`
        self._kept: list[int] = []                  # the places of the open ones that are kept

    # ── which elements are open ─────────────────────────────────────────
    def _last(self, kinds) -> int:
        return max((at[-1] for k in kinds if (at := self._at.get(k))), default=-1)

    def _step(self) -> None:
        self._steps += 1
        if not self._steps % _LOOK_AT and self._until and self._until():
            raise _OutOfTime

    def _begin(self, tag: str, shadow: bool = False) -> None:
        if shadow:
            self._shadows.append(len(self._open))
        self._at.setdefault(tag, []).append(len(self._open))
        self._open.append(tag)
        self._deep.append(0)
        self._skipped += tag in _SKIP_SUBTREE
        self._no_text += tag in _NO_TEXT and not shadow

    def _end_from(self, place: int) -> None:
        while len(self._open) > place:
            tag = self._open.pop()
            self._at[tag].pop()
            if self._button_places and self._button_places[-1] == len(self._open):
                self._button_places.pop()
                self._judge_button()
            if self._kept and self._kept[-1] == len(self._open):
                self._kept.pop()
                self._skipped += 1
                self._box_edge = True
            self._skipped -= tag in _SKIP_SUBTREE
            if self._shadows and self._shadows[-1] == len(self._open):
                self._shadows.pop()
            else:
                self._no_text -= tag in _NO_TEXT
            self._skip_depth -= self._deep.pop()    # `extract` waits for an end tag that may never come
        self._in_form = self._in_form and self._skip_depth > 0
        if self._hidden_from is not None and place <= self._hidden_from:
            self._hidden_from = None
        if self._a_href is not None and not self._at.get("a"):     # without this it would take all that follows
            self._end_link()

    # It finds the ends by itself, also those without a tag.
    def _enter(self, tag: str) -> None:
        pass

    _leave = _enter

    def _in_heading(self) -> bool:
        return any(self._at.get(h) for h in _HEADINGS)

    def _in_a_box(self) -> bool:
        """Is the form that began last in a box that `extract` leaves out, or nowhere in the page? Like `skipped`
        in dom_js._FORMS_OF."""
        header = self._at.get("header") or [len(self._open)]
        content = min((at[0] for k in _CONTENT if (at := self._at.get(k))), default=len(self._open))
        return len(self._at["form"]) > 1 or header[0] < content or any(
            self._at.get(k) for k in ("nav", "footer", "aside", "button", "select", "svg", "object", "canvas", "template"))

    def close(self) -> None:
        super().close()
        self._end_link()

    def _end_before(self, tag: str) -> None:
        """What a start tag ends without a word."""
        if tag not in _IN_HEAD:
            self._end_head()
        if tag in _ENDS_SVG and not self._xml and (pictures := self._at.get("svg", []) + self._at.get("math", [])):
            html = self._last(("foreignobject", "desc", "annotation-xml"))
            inner = [at for at in pictures if at > html]
            if inner and self._last(("title",)) < min(inner):
                self._end_from(min(inner))
        if tag == "a":              # in a cell the first one goes on in a browser, but Markdown has no link in a link
            self._end_link()
        for ended, walls in ((_ROW_GROUPS, ("table",)) if tag in ("tbody", "thead", "tfoot") else
                             (_ROWS, ("table",)) if tag == "tr" else (_CELLS, ("tr", "table")) if tag in _CELLS else
                             (("li",), _LISTS | _WALLS) if tag == "li" else
                             (("dt", "dd"), _LISTS | _WALLS) if tag in ("dt", "dd") else
                             (("option",), ("select",)) if tag == "option" else
                             (("button",), _WALLS) if tag == "button" else ((), ()),
                             (("p",), _WALLS | {"button"}) if tag in _ENDS_P else ((), ())):
            wall = self._last(walls)
            places = [at[-1] for k in ended if (at := self._at.get(k)) and at[-1] > wall]
            if places:
                self._end_from(min(places))

    def _end_head(self) -> None:
        if self._open and self._open[-1] == "head":
            self._end_from(len(self._open) - 1)

    # ── tags ────────────────────────────────────────────────────────────
    def handle_startendtag(self, tag, attrs):
        """Only in XML, and in pictures that are XML, does the / end anything."""
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and (self._xml or self._at.get("svg") or self._at.get("math")):
            self.handle_endtag(tag)

    def handle_starttag(self, tag, attrs):
        self._step()
        if tag == "head" and not {"html"}.issuperset(self._open):    # there is one, or it is too late for one
            return
        had = {}
        for k, v in attrs:
            had.setdefault(k, v or "")              # the first one counts
        if tag == "base" and not self._based and had.get("href"):
            self._base, self._based = self._whole(had["href"]), True
        elif tag == "script":
            self.scripted |= bool(_RUNS.match(had.get("type", "").partition(";")[0].strip()))
        elif tag == "frame" or tag == "meta" and had.get("http-equiv", "").strip().lower() == "refresh":
            self.scripted = True
        self._end_before(tag)
        self.framed |= tag in ("frame", "frameset") and self._hidden_from is None and not self._no_text
        hides = "hidden" in had or _not_shown(had.get("style", ""))
        if tag not in _VOID:
            if hides and self._hidden_from is None and tag not in ("html", "body"):
                self._hidden_from = len(self._open)
            self._begin(tag, tag == "template" and had.get("shadowrootmode", "").lower() in ("open", "closed"))
        if self._hidden_from is not None or hides and tag in _VOID:
            if tag == "form" and not self._skip_depth and not self._in_a_box():     # the page counts it too, see forms_to_keep
                self._forms += 1
                self.sig["forms"] += 1
            return
        before = self._skip_depth
        super().handle_starttag(tag, [(k, self._whole(v) if (tag, k) in (("a", "href"), ("img", "src")) and v else v)
                                      for k, v in had.items()])
        if tag not in _VOID:
            self._deep[-1] = self._skip_depth - before
        if tag == "button":
            self._button_places.append(len(self._open) - 1)
            if not self._drops(tag):
                self._kept.append(len(self._open) - 1)
                self._skipped -= 1

    def handle_endtag(self, tag):
        self._step()
        if tag in ("body", "html", "br"):
            self._end_head()
        at = self._at.get(tag)
        inner = () if tag in _BLOCKS else _INNER
        if not at or tag not in _NOT_WALLED and at[-1] < max(self._last(_WALLS), self._last(inner)):
            # It ends nothing here. But what began before a hidden element, such as a link, may end inside of it.
            was_hidden = self._hidden_from is not None and not (at and tag not in _BLOCKS and at[-1] < self._hidden_from)
        else:
            was_hidden = self._hidden_from is not None and at[-1] >= self._hidden_from
            left_out = self._deep[at[-1]]
            self._end_from(at[-1])
            if left_out:
                return
        if not was_hidden and not self._skip_depth:
            super().handle_endtag(tag)

    def handle_data(self, data):
        self._step()
        if not data.isspace():
            self._end_head()
        if self._at.get("title") and not self.titled and not self._at.get("svg"):
            self._title.append(data)
        elif self._title:
            self.titled = True
        chars = len(" ".join(data.split()))
        n = 0 if self._skipped else chars
        if self._hidden_from is not None:
            self.hidden += n
            return
        if self._skip_depth:
            if not self._no_text:
                self.left_out += chars
        elif self._a_href is None:
            self.prose += n
        super().handle_data(data)

    # ── addresses ───────────────────────────────────────────────────────
    def _whole(self, address: str) -> str:
        address = re.sub(r"[\t\r\n]", "", address.strip()).replace(" ", "%20")
        scheme = address.partition(":")[0].strip().lower()
        if scheme in ("javascript", "vbscript"):    # leads nowhere without the page
            return ""
        if scheme == "data":
            return address
        if self._added > _MORE_ADDRESS:
            return address
        try:
            whole = urljoin(self._base, address)
        except ValueError:
            return address
        self._added += max(0, len(whole) - len(address))
        return whole

    def title(self) -> str:
        return " ".join("".join(self._title).split())


def _not_shown(style: str) -> bool:
    shown = True
    for part in style.split(";"):
        name, _, value = part.partition(":")
        if name.strip().lower() == "display":
            shown = value.lower().replace("!important", "").strip() != "none"
    return not shown


def page(html: str, url: str, *, xml: bool = False, keep_forms=(), until=None) -> Page:
    """`url` is where the page is from: its links are relative to that. When ``until()`` is true, reading
    ends there: `parse_failed`."""
    return _with_buttons(html, url, xml=xml, keep_forms=keep_forms, until=until)[0]


def _with_buttons(html: str, url: str, **how) -> tuple[Page, set[int]]:
    """What a button is, is known only when it ends, so pages where one holds content are read twice.
    Returns their numbers too."""
    out, content = _read(html, url, **how)
    return _again(out, content, html, url, **how, keep_buttons=content), content


def _again(out: Page, wanted, html: str, url: str, **how) -> Page:
    """With more kept, if there is something to keep. What is there already is better than a part of that."""
    if not wanted or out.signals.get("parse_failed"):
        return out
    more = _read(html, url, **how)[0]
    more.signals["beside_buttons"] = out.signals["beside_buttons"]
    if more.signals.get("parse_failed"):
        out.signals["parse_failed"] = True
        return out
    return more


def _read(html: str, url: str, **how) -> tuple[Page, set[int]]:
    parser, failed = _Reader(url, **how), False
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — what there is until then is still worth something
        failed = True
        parser._end_link()
    md = parser.result()
    sig = {**parser.sig, **parser.amounts(), "text_chars": len(md), "beside_buttons": len(md),
           "html_chars": len(html), "structure_loss": _structure_loss(parser.sig, len(md), len(html))}
    if failed:
        sig["parse_failed"] = True
    return Page(md, parser.title(), sig, parser.prose, parser.hidden, parser.left_out, parser.scripted,
                parser.framed), parser.content_buttons


def quick_page(html: str, url: str, *, xml: bool = False, until=None) -> Page:
    """Without a browser nobody can say which forms hold the content. If the forms have most of the text,
    and there are no scripts that a browser could run, all of them stay."""
    out, content = _with_buttons(html, url, xml=xml, until=until)
    if out.signals["form_chars"] > out.signals["words"] and not out.scripted:
        out = _again(out, True, html, url, xml=xml, keep_forms=range(out.signals["forms"]), keep_buttons=content, until=until)
    return out

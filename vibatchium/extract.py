"""Dependency-free HTML → Markdown extraction for the ``extract`` verb.

0.9.0 (competitive-landscape lesson): OSS scrapers (Crawl4AI, Firecrawl) win on
clean, RAG-ready markdown output. ``extract`` makes vibatchium a drop-in for the
*authenticated* pages those stateless tools can't reach — it returns LLM-ready
markdown (and selector-scoped text), NOT a base64 screenshot, so it never
re-creates the explore token-burn.

The converter is built on the stdlib ``html.parser`` with NO third-party
dependency, so ``extract`` works on a bare install and stays in the lean MCP
surface (LLM-ready markdown tolerates minor imperfection; we optimize for clean
structure — headings, links, lists, code — not byte-perfect rendering).
"""
from __future__ import annotations

import logging
import re
from html.parser import HTMLParser

log = logging.getLogger("vibatchium.extract")

# Tags whose entire subtree is boilerplate/non-content — dropped wholesale.
_SKIP_SUBTREE = {
    "script", "style", "noscript", "template", "svg", "head", "title",
    "nav", "footer", "aside", "header", "form", "button", "select",
    "option", "iframe", "object", "canvas",
    "noframes", "noembed",      # for browsers without frames: no other one shows it
}
# Left out as well, but nothing that a reader misses: it isn't shown, or it is there to be chosen or filled in.
_NO_TEXT = _SKIP_SUBTREE - {"header", "nav", "aside", "footer", "form", "button"} | {"textarea"}
# A button with more characters than this is no label. It holds a part of the page, or its end tag is missing.
_LABEL = 200
# In these a <header> holds the headline, not the menu of the site.
_CONTENT = {"article", "main", "section"}
# Boxes that a browser starts on a line of their own.
_BOXES = {"div", "dl", "dt", "dd", "main", "figcaption", "details", "summary", "address", "fieldset",
          "legend", "hgroup", "search", "menu", "dialog", "center", "dir", "listing", "xmp", "marquee"}
# Lists in lists are indented so many times and no more: each level makes each of its lines longer.
_DEEPEST = 31
# Reading ends when so much text has come out: a small page can be written to become a huge one.
_LONGEST = 10_000_000
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

# An svg this small in BOTH dimensions is a decorative icon (chevron, glyph,
# social/link icon), not dropped chart content — exclude it from the signal.
_ICON_SVG_MAX_PX = 64


def _px(value: str | None) -> float | None:
    """Parse a leading CSS pixel length (``16``, ``16px``, ``24 ``) to a float;
    None for missing / non-numeric (e.g. ``100%``, ``1em``) so it's treated as
    'unknown size' = potentially content."""
    if not value:
        return None
    m = re.match(r"\s*([0-9]*\.?[0-9]+)", value)
    return float(m.group(1)) if m else None


def _svg_is_icon(attrs) -> bool:
    """An svg with explicit width AND height both <= _ICON_SVG_MAX_PX is a
    decorative icon. Missing/relative dimensions => unknown => not an icon."""
    d = dict(attrs)
    w, h = _px(d.get("width")), _px(d.get("height"))
    return w is not None and h is not None and w <= _ICON_SVG_MAX_PX and h <= _ICON_SVG_MAX_PX


class TooLong(Exception):
    """The text of this page has no end that anybody could use."""


class _MarkdownExtractor(HTMLParser):
    # In these a browser sees no tags but their own end, so `<noscript><p>x</noscript>` ends there.
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, "noscript", "iframe", "noembed", "noframes")

    def __init__(self, *, keep_forms=(), keep_buttons=(), inside_content: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._keep_forms = keep_forms                   # their numbers, from 0
        self._forms = 0
        self._in_kept_form = False
        self._keep_buttons = keep_buttons               # their numbers, from 0
        self._buttons = self._headings = self._chars = 0
        self._in_buttons: list[tuple] = []              # each open one: its number, and what there was before it
        self.content_buttons: set[int] = set()          # those that hold content, known only when they end
        self._no_text = self._open_headings = 0         # open ones of `_NO_TEXT` and `_HEADINGS`
        self._content_depth = int(inside_content)       # open article, main and section
        # How much text is outside of forms, how much of that in the buttons that are kept, and how much
        # in the forms that are dropped.
        self._in_form = False
        self.outside_chars = self.button_chars = self.form_chars = 0
        self._out: list[str] = []
        self._length = 0
        self._skip_depth = 0          # >0 ⇒ inside a dropped subtree
        self._list_stack: list[list] = []   # each: [kind, counter]
        self._a_href: str | None = None
        self._a_text: list[str] = []
        self._a_picture = False       # a picture without address and name is in the open link
        self._pre_depth = 0
        self._box_edge = False        # a box began or ended; the next text starts a line
        self._line_open = False       # there is text on the current line
        self._one_line = False        # inside a heading or a cell: a space instead
        self._around: list[bool] = []   # `_one_line` outside of each open heading and table
        self._marks = 0               # **, * or ` at the end of the output, still without text
        self._outside = (False, False, 0)     # the three values from before the open link
        # 0.10.0: structure-loss accounting — count the visual/structural
        # elements that Markdown extraction degrades (tables linearized to
        # pipe-runs) or drops wholesale (svg/canvas charts), so a caller can
        # decide whether a pixel (VLM) read would recover lost signal.
        # `svg_icon` tracks decorative icon-sized svgs (ubiquitous chevrons /
        # glyphs) so they don't masquerade as dropped chart content.
        self.sig: dict[str, int] = {
            "tables": 0, "table_rows": 0, "table_cells": 0,
            "svg": 0, "svg_icon": 0, "canvas": 0, "img": 0, "forms": 0,
        }

    # ── emit helpers ────────────────────────────────────────────────────
    def _emit(self, text: str) -> None:
        self._length += len(text)
        if self._length > _LONGEST:
            self._length = 0        # said once: what ends the last link may still come
            raise TooLong
        if self._a_href is not None:
            self._a_text.append(text)
        else:
            self._out.append(text)

    def _nl(self, n: int = 1) -> None:
        self._line_open, self._marks = False, 0
        self._box_edge = self._a_href is not None       # what follows the link starts a line
        self._emit("\n" * n)

    def _put_before_marks(self, text: str, unless: tuple) -> None:
        buf = self._a_text if self._a_href is not None else self._out
        at = len(buf) - self._marks
        if self._last_char(at) not in unless:
            buf.insert(at, text)

    def _break(self) -> None:
        """If a box began or ended, start a new line, ahead of a ** that waits for its text."""
        if not self._box_edge:
            return
        self._box_edge = False
        if self._pre_depth:
            self._put_before_marks("\n", ("\n", ""))
        elif self._a_href is not None or self._one_line:
            self._put_before_marks(" ", (" ", "\n", ""))
        elif self._line_open:
            self._put_before_marks("\n", ())
            self._line_open = False

    def _visible(self) -> None:
        """Called before text or an image is emitted."""
        self._break()
        self._line_open, self._marks = True, 0

    def _open_mark(self, mark: str) -> None:
        self._break()
        self._emit(mark)
        self._marks += 1

    def _close_mark(self, mark: str) -> None:
        self._emit(mark)
        if self._marks:         # nothing in it, like <i class=icon></i>: still no text
            self._marks += 1

    def _drops(self, tag: str) -> bool:
        if tag == "header":
            return not self._content_depth
        if tag == "button":
            return self._in_buttons[-1][0] not in self._keep_buttons
        if tag == "form":       # one in a button goes or stays with it
            return not (self._in_buttons or self._in_kept_form or self._forms in self._keep_forms)
        return tag in _SKIP_SUBTREE or tag == "textarea" and self._in_kept_form

    # ── buttons: the label of one is left out, a part of the page in one is kept ──
    def _enter(self, tag: str) -> None:
        self._no_text += tag in _NO_TEXT
        self._open_headings += tag in _HEADINGS and not self._no_text

    def _leave(self, tag: str) -> None:
        self._no_text = max(0, self._no_text - (tag in _NO_TEXT))
        self._open_headings = max(0, self._open_headings - (tag in _HEADINGS and not self._no_text))
        if tag == "button" and self._in_buttons:
            self._judge_button()

    def _in_heading(self) -> bool:
        return self._open_headings > 0

    def _judge_button(self) -> None:
        number, headings, chars = self._in_buttons.pop()
        if self._headings > headings or self._chars - chars > _LABEL:
            self.content_buttons.add(number)

    def close(self) -> None:
        super().close()
        while self._in_buttons:
            self._judge_button()

    # ── tags ────────────────────────────────────────────────────────────
    def handle_starttag(self, tag, attrs):
        self._enter(tag)
        if tag == "button":
            self._in_buttons.append((self._buttons, self._headings - self._in_heading(), self._chars))
            self._buttons += 1
        self._headings += tag in _HEADINGS and not self._no_text
        if self._skip_depth:
            if tag in _SKIP_SUBTREE or tag == "textarea":
                self._skip_depth += 1
            return
        if self._drops(tag):
            # count the structure-bearing visuals we DROP (vector/canvas charts)
            # before discarding the subtree. A decorative icon-sized <svg> is
            # not content, so tally it separately and net it out of the signal.
            if tag in ("svg", "canvas"):
                self.sig[tag] += 1
                if tag == "svg" and _svg_is_icon(attrs):
                    self.sig["svg_icon"] += 1
            # 0.14.0: <form> is dropped from markdown (it's interaction, not prose)
            # but count it so `extract` can HINT the agent to `map`/detect_forms
            # instead of silently swallowing the page's forms. A form nested in an
            # already-skipped subtree (nav>form) returns above, so only top-level
            # content forms are tallied.
            elif tag == "form":
                self._forms += 1
                self.sig["forms"] += 1
                self._in_form = True
            self._skip_depth += 1
            return
        if tag in _CONTENT:
            self._content_depth += 1
        elif tag == "form" and not self._in_kept_form:
            self._in_kept_form = True
            if not self._in_buttons:        # the page doesn't count those either (dom_js._FORMS_OF)
                self._forms += 1
                self.sig["forms_kept"] = self.sig.get("forms_kept", 0) + 1
        ad = {k: v or "" for k, v in attrs}     # <img alt> has None
        # structure-loss accounting (independent of the emission chain below).
        if tag == "table":
            self.sig["tables"] += 1
        elif tag == "tr":
            self.sig["table_rows"] += 1
        elif tag in ("td", "th"):
            self.sig["table_cells"] += 1
        elif tag == "img":
            self.sig["img"] += 1
        if tag in _HEADINGS:
            self._nl(2)
            self._emit("#" * _HEADINGS[tag] + " ")
            self._around.append(self._one_line)
            self._one_line = True
        elif tag in _BOXES or tag in ("table", "header", "form", "button"):
            self._box_edge = True
            if tag == "table":
                self._around.append(self._one_line)
        elif tag in ("p", "section", "article", "figure"):
            self._nl(2)
        elif tag == "br":
            self._nl(1)
        elif tag == "hr":
            self._nl(2); self._emit("---"); self._nl(2)
        elif tag in ("strong", "b"):
            self._open_mark("**")
        elif tag in ("em", "i"):
            self._open_mark("*")
        elif tag == "code" and self._pre_depth == 0:
            self._open_mark("`")
        elif tag == "pre":
            self._pre_depth += 1
            self._nl(2); self._emit("```"); self._nl(1)
        elif tag == "blockquote":
            self._nl(2); self._emit("> ")
        elif tag in ("ul", "ol"):
            self._list_stack.append([tag, 0])
            self._box_edge = True
        elif tag == "li":
            depth = min(max(0, len(self._list_stack) - 1), _DEEPEST)
            indent = "  " * depth
            self._nl(1)
            if self._list_stack and self._list_stack[-1][0] == "ol":
                self._list_stack[-1][1] += 1
                self._emit(f"{indent}{self._list_stack[-1][1]}. ")
            else:
                self._emit(f"{indent}- ")
        elif tag == "a":
            self._a_href = dict(attrs).get("href")
            self._a_text = []
            self._a_picture = False
            if self._a_href is not None:
                self._outside = (self._box_edge, self._line_open, self._marks)
                self._box_edge, self._marks = False, 0
        elif tag == "img":
            alt = ad.get("alt", "").strip()
            src = ad.get("src", "").strip()
            if src[:5].lower() == "data:":      # the picture itself, up to megabytes of it
                src = ""
                self._a_picture = not alt
            if src or alt:
                self._visible()
            if src:
                self._emit(f"![{alt}]({src})")
            elif alt:
                self._emit(alt)
        elif tag in ("td", "th"):
            self._emit(" | ")
            self._line_open, self._box_edge, self._marks = False, False, 0
            self._one_line = True
        elif tag == "tr":
            self._nl(1)
            self._one_line = False

    def handle_endtag(self, tag):
        self._leave(tag)
        if self._skip_depth:
            if tag in _SKIP_SUBTREE or tag == "textarea":
                self._skip_depth -= 1
                self._in_form = self._in_form and self._skip_depth > 0
            return
        if tag in _CONTENT:
            self._content_depth = max(0, self._content_depth - 1)
        elif tag == "form":
            self._in_kept_form = False
        if tag in _HEADINGS:
            self._nl(2)
            self._one_line = self._around.pop() if self._around else False
        elif tag in _BOXES or tag in ("header", "form", "button"):
            self._box_edge = True
        elif tag == "table":
            self._one_line = self._around.pop() if self._around else False
            self._line_open = self._box_edge = True
        elif tag in ("p", "section", "article", "figure"):
            self._nl(2)
        elif tag in ("strong", "b"):
            self._close_mark("**")
        elif tag in ("em", "i"):
            self._close_mark("*")
        elif tag == "code" and self._pre_depth == 0:
            self._close_mark("`")
        elif tag == "pre":
            self._pre_depth = max(0, self._pre_depth - 1)
            self._nl(1); self._emit("```"); self._nl(2)
        elif tag == "blockquote":
            self._nl(2)
        elif tag in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            self._box_edge = True
            if not self._list_stack:
                self._nl(1)
        elif tag == "li":
            self._box_edge = True
        elif tag == "a":
            self._end_link()

    def _end_link(self) -> None:
        if self._a_href is not None:
            # Shops put a placeholder where a picture comes later: the address is worth keeping.
            text = "".join(self._a_text).strip() or ("image" if self._a_picture and self._a_href else "")
            href, inside = self._a_href, self._box_edge
            self._a_href, self._a_text = None, []
            self._box_edge, self._line_open, self._marks = self._outside
            if text:
                self._visible()
                self._out.append(f"[{text}]({href})" if href else text)
            self._box_edge = self._box_edge or inside

    def _last_char(self, end: int | None = None) -> str:
        buf = self._a_text if self._a_href is not None else self._out
        for i in range(len(buf) if end is None else end, 0, -1):
            if buf[i - 1]:
                return buf[i - 1][-1]
        return ""

    def handle_data(self, data):
        chars = len(" ".join(data.split()))
        self._chars += 0 if self._no_text else chars
        if self._skip_depth:
            if self._in_form and self._skip_depth == 1:
                self.form_chars += chars
            return
        self.outside_chars += chars
        self.button_chars += chars if self._in_buttons else 0
        if self._pre_depth:
            if data.startswith("\n"):
                self._box_edge = False
            self._visible()
            self._emit(data)
            return
        # collapse intra-run whitespace; block boundaries are emitted as newlines
        collapsed = re.sub(r"\s+", " ", data)
        # don't double a space already laid down by a marker / prior chunk
        if collapsed.startswith(" ") and self._last_char() in (" ", "\n", ""):
            collapsed = collapsed[1:]
        if collapsed == " ":
            if not self._box_edge:
                self._put_before_marks(" ", (" ", "\n", ""))
        elif collapsed:
            if self._box_edge and not self._marks:
                collapsed = collapsed.lstrip()
            self._visible()
            self._emit(collapsed)

    def amounts(self) -> dict[str, int]:
        """What is decided by the amount of text goes by ``words``. A few cards in buttons don't show that
        the rest of the page was understood."""
        return {"words": self.outside_chars - self.button_chars, "button_chars": self.button_chars,
                "form_chars": self.form_chars}

    def result(self) -> str:
        md = "".join(self._out)
        md = re.sub(r"(?<![ \t])[ \t]+\n", "\n", md)   # strip trailing spaces at line ends
        md = re.sub(r"\n{3,}", "\n\n", md)         # collapse blank-line runs
        # NOTE: intra-line spaces are NOT globally collapsed — <pre> content is
        # emitted verbatim, so collapsing would corrupt code-block indentation.
        return md.strip()


def html_to_markdown(html: str) -> str:
    """Convert an HTML string to clean, LLM-ready Markdown. Boilerplate
    subtrees (script/style/nav/footer/aside/form/…) are dropped, and the header
    of the site. So is the label of a button, but not a part of the page in one: a heading
    is in it or around it, or it has more than 200 characters."""
    md, _sig = extract_with_signals(html)
    return md


_EMPTY_SIGNALS: dict[str, object] = {
    "tables": 0, "table_rows": 0, "table_cells": 0, "svg": 0, "svg_icon": 0,
    "canvas": 0, "img": 0, "forms": 0, "text_chars": 0, "html_chars": 0,
    "structure_loss": False, "words": 0, "button_chars": 0, "form_chars": 0, "beside_buttons": 0,
}

# With less text than this outside of the forms, a form is the page.
_LITTLE = 200


def forms_to_keep(sig: dict, forms: list[dict]) -> list[int]:
    """Some sites wrap the whole page or their results in a form. Which ones are that, and not a box
    for cookies or a search field? ``forms``: what the page says about each (`dom_js.KEEP_FORMS_PAGE`)."""
    if len(forms) != sig["forms"]:      # it has changed since then
        return []
    return [n for n, f in enumerate(forms) if f["seen"] and (f["holds"] or sig["words"] < _LITTLE)]

# A field-spec suffix after the last ``@`` is treated as the extraction mode only
# when it's a bare ``html`` or attribute-name token — so an ``@`` inside an
# attribute-value selector (``a[title="x@y"]``) is left intact.
_FIELD_MODE_RE = re.compile(r"^(?:html|[A-Za-z_][\w:-]*)$")


def parse_field_specs(fields: dict) -> list[dict]:
    """Parse a declarative ``{name: selector}`` field map into a normalized
    instruction list for the in-page extractor (:mod:`vibatchium.dom_js`).

    Grammar (obscura-compatible so agent knowledge transfers, plus our ``@html``):

      * a NAME ending in ``[]`` returns EVERY match as an array (``imgs[]``);
        otherwise the first match, or ``null``.
      * a SELECTOR may carry a trailing ``@<attr>`` to read that attribute or
        ``@html`` to read ``innerHTML``; with no ``@`` suffix the element's text
        (``innerText`` / ``textContent``) is returned.

    Only the LAST ``@`` splits, and only when its suffix is a bare
    attribute-name / ``html`` token. Pure — no I/O, unit-tested.

    Returns a list of ``{name, selector, mode, array}`` dicts (``mode`` is
    ``"text"``, ``"html"``, or an attribute name).
    """
    specs: list[dict] = []
    for raw_name, raw_sel in fields.items():
        name = str(raw_name)
        array = False
        if name.endswith("[]"):
            array = True
            name = name[:-2]
        sel = str(raw_sel).strip()
        mode = "text"
        at = sel.rfind("@")
        if at > 0:
            suffix = sel[at + 1:]
            if _FIELD_MODE_RE.match(suffix):
                mode = suffix  # "html" is handled specially in JS; attrs pass through
                sel = sel[:at].strip()
        specs.append({"name": name, "selector": sel, "mode": mode, "array": array})
    return specs


def _structure_loss(sig: dict, text_chars: int, html_chars: int) -> bool:
    """Heuristic: did Markdown extraction probably lose meaningful visual or
    structural signal that a pixel (VLM) read would recover?

    Deliberately conservative — a false positive nudges a caller toward an
    expensive pixel read, the very cost `extract` exists to avoid. Fires when:
      * a genuine DATA table is present — multi-row (>=2) AND wide (averaging
        >=3 cells/row) — which linearizes to ambiguous ``|`` runs with no
        alignment. Small / 2-column / single-row layout tables read fine as
        markdown, so they do NOT count;
      * a ``<canvas>`` or a non-icon ``<svg>`` is present — vector/canvas charts
        and diagrams are dropped wholesale; decorative icon-sized svgs don't;
      * the page is image-heavy (>=3 imgs) but yielded little text (alt-text only).
    """
    multicol_tables = (
        sig["tables"] >= 1
        and sig["table_rows"] >= 2
        and sig["table_cells"] >= 3 * sig["table_rows"]
    )
    content_svg = sig["svg"] - sig.get("svg_icon", 0)
    dropped_visuals = sig["canvas"] >= 1 or content_svg >= 1
    image_heavy_thin_text = sig["img"] >= 3 and text_chars < 400
    return bool(multicol_tables or dropped_visuals or image_heavy_thin_text)


def _parse(html: str, **how) -> tuple[_MarkdownExtractor, bool]:
    """The parser after its work, and whether it failed on the way: then the rest is missing."""
    parser = _MarkdownExtractor(**how)
    try:
        parser.feed(html)
        parser.close()
    except TooLong:
        log.warning("the text of this page is too long; what comes after %d characters is missing", _LONGEST)
        return parser, True
    except Exception:  # noqa: BLE001 — never let a malformed page raise; best-effort
        log.warning("the HTML parser failed; the text after that point is missing", exc_info=True)
        return parser, True
    return parser, False


def extract_with_signals(html: str, *, inside_content: bool = False, keep_forms=()) -> tuple[str, dict]:
    """Like :func:`html_to_markdown`, but also return *structure-loss signals*
    so a caller can decide whether to escalate to a pixel (VLM) read.

    Returns ``(markdown, signals)`` where ``signals`` carries the element
    counts plus ``text_chars``, ``html_chars`` and a ``structure_loss`` bool.
    ``parse_failed`` is there if the parser gave up on the way. ``words`` is how much text went
    into the Markdown, without names of pictures and addresses, ``button_chars`` how much from buttons
    comes on top of that, and ``form_chars`` how much is in the forms that are left out.
    ``beside_buttons`` is the length of the Markdown without any button.
    ``keep_forms``: the numbers of those that stay (`forms_to_keep`), counted from 0 without those
    in other boxes that are left out.
    ``inside_content``: the HTML is from inside an article, main or section.
    Pure and cheap, no extra dependency.
    """
    if not html:
        return "", dict(_EMPTY_SIGNALS)
    how = {"inside_content": inside_content, "keep_forms": keep_forms}
    parser, failed = _parse(html, **how)
    md = parser.result()
    beside_buttons = len(md)
    if parser.content_buttons and not failed:       # what a button is, is known only when it ends
        again, failed = _parse(html, **how, keep_buttons=parser.content_buttons)
        if not failed:
            parser, md = again, again.result()
    sig = dict(parser.sig)
    if failed:
        sig["parse_failed"] = True
    sig.update(parser.amounts(), beside_buttons=beside_buttons)
    sig["text_chars"] = len(md)
    sig["html_chars"] = len(html)
    sig["structure_loss"] = _structure_loss(sig, len(md), len(html))
    return md, sig

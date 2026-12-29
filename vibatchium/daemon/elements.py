"""@eN element-ref model built on Playwright's `page.aria_snapshot(mode='ai')`.

Playwright already produces a YAML-style accessibility-tree snapshot with stable
`[ref=eN]` markers that resolve via the `aria-ref=eN` selector engine. We use it
as-is, but display refs in Vibium's `@eN` style (substitute on output, reverse
on input) so this CLI feels native to anyone migrating from Vibium.

Public API:
- `take_snapshot(page) -> Snapshot`   — captures the AI-mode AX snapshot
- `Snapshot.text(indent)`             — Vibium-style human-readable map
- `resolve(page, ref)`                — returns a Locator for an `@eN` ref
- `diff(prev, new)`                   — line-based diff of two snapshots
"""
from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass, field

from patchright.async_api import TimeoutError as PlaywrightTimeoutError


REF_RE = re.compile(r"\[ref=((?:f\d+)?e\d+)\]")  # f1e5 = element e5 in document 1 of the tab: an iframe, or a page after the first


def _to_vibium(yaml_text: str) -> str:
    """Substitute Playwright's `[ref=eN]` markers with Vibium-style `@eN`."""
    return REF_RE.sub(lambda m: f"@{m.group(1)}", yaml_text)


def _normalize_ref(ref: str) -> str:
    """Accept `@e3`, `e3`, or `[ref=e3]`; return canonical playwright form `e3`."""
    ref = ref.strip()
    if ref.startswith("@"):
        return ref[1:]
    m = REF_RE.match(ref)
    if m:
        return m.group(1)
    return ref


@dataclass
class Snapshot:
    url: str
    raw_yaml: str  # playwright's raw output, with [ref=eN] markers
    refs: list[str] = field(default_factory=list)  # ['e1', 'e2', ...] in document order
    page: object = field(default=None, repr=False, compare=False)   # the tab it was taken in
    incomplete: bool = False        # an iframe didn't answer and is empty in it

    def text(self, indent: bool = True) -> str:
        """Render in Vibium-friendly form (`@eN` notation).

        Playwright's output is already indented YAML; we substitute the ref
        notation and optionally flatten indents for compact listings.
        """
        out = _to_vibium(self.raw_yaml)
        if not indent:
            out = "\n".join(line.lstrip() for line in out.splitlines())
        return out

    def json(self) -> dict:
        return {"url": self.url, "yaml": self.text(indent=True), "refs": self.refs}


def _tab_of(surface):
    return getattr(surface, "page", surface)    # a frame knows its page


IFRAMES_S = 5.0
MAP_S = 30.0


async def take_snapshot(page, depth: int | None = None, boxes: bool | None = None) -> Snapshot:
    """The driver waits until its time limit for an iframe whose script hangs, such as an ad, and then
    leaves out what is in it. If the page itself needs longer than IFRAMES_S, it gets the rest of MAP_S."""
    # A Frame has no aria_snapshot of its own; its <body> locator does.
    surface = page if hasattr(page, "aria_snapshot") else page.locator("body")
    began = time.monotonic()
    try:
        raw = await surface.aria_snapshot(mode="ai", depth=depth, boxes=boxes, timeout=IFRAMES_S * 1000)
        late = time.monotonic() - began > IFRAMES_S - 0.5
    except PlaywrightTimeoutError:
        raw = await surface.aria_snapshot(mode="ai", depth=depth, boxes=boxes, timeout=(MAP_S - IFRAMES_S) * 1000)
        late = time.monotonic() - began > MAP_S - 0.5
    refs = REF_RE.findall(raw)
    return Snapshot(url=page.url, raw_yaml=raw, refs=refs, page=_tab_of(page), incomplete=late and "iframe" in raw)


def resolve(page, snap: Snapshot | None, ref: str):
    """Return a Playwright Locator for an `@eN`/`eN`/`[ref=eN]` reference.

    Playwright's `aria-ref=` selector engine resolves against the page's current
    accessibility tree directly, and each tab counts its refs from e1. So a ref of
    another tab would name some other element here.
    """
    if snap is not None and snap.page is not None and snap.page is not _tab_of(page):
        raise RuntimeError(f"ref {ref!r} is from another tab than the active one. "
                           f"Run `map_compact` (`vb map`) for fresh refs.")
    canonical = _normalize_ref(ref)
    return page.locator(f"aria-ref={canonical}")


# ─── semantic-prefix shortcuts (Wave 7.7.9) ────────────────────────────
#
# Three consecutive agent runs reached for `@text:Foo` / `@label:Foo` /
# `@role:button` syntax that didn't exist — they expected MCP-style shortcuts
# for Playwright's getByText / getByLabel / getByRole. Adding them now so the
# muscle-memory works.

_SEMANTIC_PREFIX_RE = re.compile(
    r"^@(text|label|role|placeholder|testid|title|alt):(.+)$",
    re.DOTALL,
)
_ROLE_WITH_NAME_RE = re.compile(r"^([a-z]+)(?:\[name=(.+)\])?$")

# CSS-pattern detectors that have to match an actual selector shape, not just
# a stray character — we need "Mr. Smith" and "More information..." to be
# treated as text, but "h1.title" and "input[type=text]" to stay as CSS.
_CSS_CLASS_PATTERN_RE = re.compile(r"\w\.\w")   # foo.bar
_CSS_ID_PATTERN_RE = re.compile(r"\w#\w")        # foo#bar
_PW_SELECTOR_PREFIXES = ("text=", "role=", "label=", "xpath=", "css=",
                         "data-testid=", "id=", "//", "..")


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


# `button:has-text("Pay now")`, `a:text-is("Cart")`, `li:nth-child(2) a`: a word
# glued to `:name(`. Visible text with a colon has a space after it.
_CSS_PSEUDO_FN_RE = re.compile(r"\w:[a-z][a-z-]*\(")


def _looks_like_plain_text(target: str) -> bool:
    """Heuristic: should a bare quoted target be treated as visible text?

    Permissive — leans toward text when ambiguous. Specifically rejects:
    - Single-word strings (could be HTML tags)
    - Starts with CSS sigil: . # [ *
    - Contains [ or ] (attribute selectors)
    - Contains CSS combinators: ` > `, ` ~ `, ` + `
    - Starts with a Playwright selector-engine prefix or XPath
    - Contains a word-dot-word pattern (CSS class: `h1.title`, `button.submit`)
    - Contains a word-hash-word pattern (CSS id: `div#main`)
    - Contains a pseudo-class call (`button:has-text("Pay now")`)

    Specifically ALLOWS (text with dots, commas, etc.):
    - "Mr. Smith", "More information...", "Hello, world!"
    """
    t = target.strip()
    if " " not in t:
        return False
    if t[0] in "#.[*":
        return False
    if any(p in t for p in (" > ", " ~ ", " + ", "[", "]")):
        return False
    if any(t.startswith(p) for p in _PW_SELECTOR_PREFIXES):
        return False
    if _CSS_PSEUDO_FN_RE.search(t):
        return False
    if _CSS_CLASS_PATTERN_RE.search(t) or _CSS_ID_PATTERN_RE.search(t):
        return False
    return True


def resolve_target(page, snap: Snapshot | None, target: str):
    """Map a target string to a Playwright Locator, recognizing:

    1. `@eN` / `eN` / `[ref=eN]`  → aria-ref selector (existing)
    2. `@text:Foo`                → page.get_by_text("Foo")
    3. `@label:Email`             → page.get_by_label("Email")
    4. `@role:button`             → page.get_by_role("button")
    5. `@role:button[name=Submit]`→ page.get_by_role("button", name="Submit")
    6. `@placeholder:Search`      → page.get_by_placeholder("Search")
    7. `@testid:foo`              → page.get_by_test_id("foo")
    8. `@title:Foo`               → page.get_by_title("Foo")
    9. `@alt:Foo`                 → page.get_by_alt_text("Foo")
    10. `"Multi word text"`       → page.get_by_text(...) auto-fallback
    11. anything else             → page.locator(...) raw selector

    `page` accepts either a Page or a Frame (both have get_by_* methods).
    """
    t = target.strip()

    # 1. @eN / eN / [ref=eN] ref — all three spellings resolve via the aria-ref
    # engine (not a CSS `[ref=...]` attribute match), so ref-taking verbs and the
    # semantic `find`/`candidates`/`detect_forms` scoping agree on every spelling.
    if re.fullmatch(r"@?(?:f\d+)?e\d+", t) or REF_RE.fullmatch(t):
        return resolve(page, snap, t)

    # 2-9. @prefix:value semantic shortcuts
    m = _SEMANTIC_PREFIX_RE.match(t)
    if m:
        kind, raw_value = m.group(1), m.group(2)
        value = _strip_quotes(raw_value)
        if kind == "text":
            return page.get_by_text(value)
        if kind == "label":
            return page.get_by_label(value)
        if kind == "placeholder":
            return page.get_by_placeholder(value)
        if kind == "testid":
            return page.get_by_test_id(value)
        if kind == "title":
            return page.get_by_title(value)
        if kind == "alt":
            return page.get_by_alt_text(value)
        if kind == "role":
            role_m = _ROLE_WITH_NAME_RE.match(value)
            if role_m:
                role = role_m.group(1)
                name = role_m.group(2)
                if name:
                    return page.get_by_role(role, name=_strip_quotes(name))
                return page.get_by_role(role)
            # Fall through to raw locator if format doesn't match

    # 10. Plain-text auto-fallback
    if _looks_like_plain_text(t):
        return page.get_by_text(t)

    # 11. Raw Playwright/CSS selector
    return page.locator(t)


# ─── compact one-liner render (0.14.1) ──────────────────────────────────────
#
# Renders each aria-snapshot node as `@eN role "name" [state…]`, PRESERVING the
# state brackets ([checked]/[disabled]/[expanded]/[selected]/[level=N]) that the
# old regex-scrape silently dropped.
#
# We anchor on the real `[ref=eN]` MARKER in the RAW YAML (not the `@eN`-rewritten
# text) and take everything BEFORE it as the head. Playwright's mode='ai' key ends
# in `[ref=eN]`, so the head carries the role, name and state brackets, while the
# tail carries only decoration the compact form discards — a `[cursor=pointer]`
# token, an inline `: value` when the node has a single text child, and (when the
# accessible name forces YAML to single-quote the whole key) a closing `'`. Cutting
# at the marker means NO trailing token can drop the element (the class of bug that
# `[cursor=pointer]`, and before it the state brackets, kept reopening) and page
# text that merely looks like `@eN` is never mistaken for a ref — it isn't a marker.
#
# name tolerates backslash-escaped quotes (Playwright renders names via JSON.stringify).
_COMPACT_HEAD_RE = re.compile(r'^(?P<role>\S+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$')
_COMPACT_STATE_RE = re.compile(r"\[([^\]]+)\]")

# Actionable roles surfaced by `interactive=True` (state-bearing controls + links).
_INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "searchbox", "checkbox", "radio",
    "combobox", "listbox", "option", "switch", "slider", "spinbutton",
    "menuitem", "menuitemcheckbox", "menuitemradio", "tab", "treeitem",
})


def compact_lines(snap: Snapshot, *, interactive_only: bool = False) -> list[tuple[str, str]]:
    """Render a snapshot as `@eN role "name" [state…]` one-liners.

    Returns ``[(ref, line)]`` (ref without the ``@``) so a caller can attach
    per-ref data (e.g. a bounding box). Only lines carrying an ``@eN`` ref are
    emitted; with ``interactive_only`` non-actionable roles are skipped.
    """
    out: list[tuple[str, str]] = []
    for raw in snap.raw_yaml.splitlines():
        marks = list(REF_RE.finditer(raw))
        if not marks:
            continue                                  # no [ref=eN] marker → not addressable
        mark = marks[-1]                              # the ref terminates the key
        ref = mark.group(1)
        head = raw[: mark.start()].strip()            # everything before the marker
        if head.startswith("-"):
            head = head[1:].lstrip()                  # YAML list bullet
        if head.startswith("'"):
            head = head[1:].lstrip()                  # opening quote of a YAML-quoted key
        parsed = _COMPACT_HEAD_RE.match(head)
        if not parsed:
            continue
        role = parsed.group("role").rstrip(":")
        if interactive_only and role not in _INTERACTIVE_ROLES:
            continue
        name = parsed.group("name")
        states = _COMPACT_STATE_RE.findall(parsed.group("rest") or "")
        parts = [f"@{ref}", role]
        if name is not None:
            parts.append(f'"{name}"')
        parts.extend(f"[{s}]" for s in states)
        out.append((ref, " ".join(parts)))
    return out


# ─── diff ──────────────────────────────────────────────────────────────────


def diff(prev: Snapshot | None, new: Snapshot) -> str:
    """Unified diff of two snapshots' YAML text.

    Format: standard `+`/`-` line markers. Empty string if identical.
    Next to a snapshot of another tab, everything is new.
    """
    prev_text = _to_vibium(prev.raw_yaml).splitlines() if prev and prev.page is new.page else []
    new_text = _to_vibium(new.raw_yaml).splitlines()
    out_lines = []
    for line in difflib.unified_diff(prev_text, new_text, lineterm="", n=2):
        if line.startswith("---") or line.startswith("+++"):
            continue
        out_lines.append(line)
    return "\n".join(out_lines) if out_lines else "(no changes)"

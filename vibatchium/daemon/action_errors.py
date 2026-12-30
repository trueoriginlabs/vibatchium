"""One line saying why a click, fill or similar timed out.

Playwright's message is a retry log: 20 to 30 lines, the reason somewhere in
the middle, a blank line last. Agents read the tail (`| tail -1`) or skim, so
in a real run one lost eight 30-second clicks to an open drawer without seeing
why. The full log still goes to the daemon log.
"""
from __future__ import annotations

import re

_ACTION_TIMEOUT_RE = re.compile(
    r"^(?:Locator|Page|Frame)\.(click|dblclick|hover|tap|fill|type|press|check|"
    r"uncheck|set_checked|select_option|focus|set_input_files): "
    r"Timeout (\d+)ms exceeded")
_RESOLVED_RE = re.compile(r"locator resolved to (<[^\n]*)")
_WAITING_RE = re.compile(r"waiting for (.+)")
_INERT_RE = re.compile(r"^\s*(?:-|\d+ ×) element is inert$", re.M)
_MAX_HTML = 120


def _blockers(text: str) -> list[str]:
    """What the log says lies over the target: `<b> intercepts pointer events`, or `<b> from <a> subtree
    intercepts …`. Without a pattern: the names come from the page, and one of any length must not take long."""
    found = []
    for line in text.split("\n"):
        element, over, _ = line.rpartition(" intercepts pointer events")
        if over and "<" in element:
            element = element[element.index("<"):]
            inner, whose, _ = element.partition("> from <")
            if whose and element.endswith("> subtree"):
                found.append(inner + ">")
            elif element.endswith(">"):
                found.append(element)
    return found


def _short(html: str) -> str:
    return html if len(html) <= _MAX_HTML else html[:_MAX_HTML] + "…"


def explain_action_timeout(exc: BaseException) -> str | None:
    """A one-line reason for an action timeout, or None for anything else."""
    text = str(exc)
    head = _ACTION_TIMEOUT_RE.match(text)
    if head is None:
        return None
    action, ms = head.group(1), head.group(2)
    prefix = f"{action} timed out after {ms}ms: "
    resolved = _RESOLVED_RE.search(text)
    if resolved is None:
        waiting = _WAITING_RE.search(text)
        what = waiting.group(1).strip() if waiting else "the target"
        return (prefix + f"nothing on the page matched {what}. Read the page "
                f"again (map_compact) for current refs and names.")
    target = resolved.group(1)
    if _INERT_RE.search(text):
        return (prefix + f"{_short(target)} is in a part of the page that ignores all input for now, "
                f"usually because a menu or dialog is open somewhere else on it. Finish with that one, then retry.")
    blockers = _blockers(text)
    if blockers and re.match(r"<(?:html|body)\b", blockers[-1]):
        return (prefix + "an open menu or dialog is making the rest of the page "
                "ignore clicks. Finish choosing in it, or close it with `keys` "
                "Escape, then retry.")
    if blockers:
        if re.match(r'<input\b[^>]*type="(?:radio|checkbox)"', target):
            return (prefix + f"{_short(target)} is a hidden input, and "
                    f"{_short(blockers[-1])} sits over it. Click its visible "
                    f"label instead.")
        return (prefix + f"{_short(blockers[-1])} is covering {_short(target)}. "
                f"Close or finish that first (often a drawer, popup or banner; "
                f"`keys` Escape can do it), then retry.")
    if "not enabled" in text or "not editable" in text:
        return (prefix + f"{_short(target)} is disabled. Something on the page "
                f"has to enable it first, usually a required field or checkbox.")
    if "not visible" in text:
        return (prefix + f"{_short(target)} is on the page but not visible. It "
                f"may sit in a closed menu or tab; open that first.")
    if action == "select_option":
        return (prefix + f"{_short(target)} is hidden, probably behind a custom "
                f"dropdown. Run select on the visible control instead, with the "
                f"option's label.")
    if "not stable" in text:
        return prefix + f"{_short(target)} kept moving (an animation or a reflow)."
    return prefix + f"{_short(target)} never became ready to act on."


_LOG_LINE = r"\s*(?:-|\d+ ×) "
_ACTED = re.compile(_LOG_LINE + r'(?:performing [a-z ]+ action|elementHandle\.press\(".*"\))')
_DONE = re.compile(_LOG_LINE + r"[a-z ]+ action done")
_NOT_YET = re.compile(_LOG_LINE + r"(?:<.*> intercepts pointer events|retrying [a-z ]+ action.*)")


def went_out(exc: BaseException) -> str:
    """Did the click or key go out before this Playwright error? "no", "maybe" or "yes". The log
    says that it is about to do it, only then finds that something covers the button, and tries
    again: the last try counts. Whole lines only, because the log also quotes the page."""
    out = "no"
    for line in str(exc).partition("\nCall log:\n")[2].splitlines():
        if _ACTED.fullmatch(line):
            out = "maybe"
        elif _DONE.fullmatch(line):
            out = "yes"
        elif _NOT_YET.fullmatch(line):
            out = "no"
    return out


def had_acted(exc: BaseException) -> bool:
    """If the tab closed during the command, that is what it was for, like a "Close" button, or
    Enter in a login window."""
    return went_out(exc) != "no"

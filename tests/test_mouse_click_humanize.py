"""`mouse click` honours humanize: a path and a dwell, and it still lands.

The page itself records the mouse events, so the assertions are about what Chrome
received, not what the daemon says it sent.
"""
from __future__ import annotations

import pytest

from vibatchium.client import call

MARKUP = ('<div id="t" style="position:absolute;left:100px;top:100px;'
          'width:200px;height:120px;background:#39c"></div>')

# Installed by its own eval: a <script> inserted via innerHTML never executes.
RECORDER = """
window.__ev = {moves: 0, down: null, up: null};
document.addEventListener('mousemove', () => { window.__ev.moves++; });
document.addEventListener('mousedown', e => { window.__ev.down = e.timeStamp; });
document.addEventListener('mouseup',   e => { window.__ev.up   = e.timeStamp; });
1
"""


def _events():
    return call("eval", {"expr": "window.__ev"})["value"]


@pytest.fixture
def page(local_server):
    call("go", {"url": f"{local_server}/blank.html"})
    call("eval", {"expr": f"document.body.innerHTML = {MARKUP!r}; 1"})
    call("eval", {"expr": RECORDER})
    return None


def _click(x, y):
    return call("mouse", {"action": "click", "x": x, "y": y})


def test_humanize_on_produces_a_trajectory_and_dwell(page):
    call("humanize_on", {})
    try:
        res = _click(200, 160)
        assert res["humanized"] is True, "handler must report it humanized"
        ev = _events()
        assert ev["moves"] > 1, \
            f"humanized click must move along a path, saw {ev['moves']} mousemove(s)"
        assert ev["down"] is not None and ev["up"] is not None
        assert ev["up"] - ev["down"] > 0, \
            "humanized click must hold the button for a sampled dwell, not 0ms"
    finally:
        call("humanize_off", {})


def test_humanize_off_is_unchanged(page):
    call("humanize_off", {})
    res = _click(200, 160)
    assert res["humanized"] is False
    ev = _events()
    # A teleport: Chrome synthesises at most the one move implied by the click.
    assert ev["moves"] <= 1, \
        f"unhumanized click should not draw a path, saw {ev['moves']} moves"


def test_the_click_lands_on_target(page):
    """Humanization must not cost accuracy — the click still hits the box."""
    call("humanize_on", {})
    try:
        call("eval", {"expr":
                      "document.getElementById('t').addEventListener("
                      "'click', () => { window.__hit = true; }); 1"})
        _click(200, 160)
        assert call("eval", {"expr": "window.__hit === true"})["value"] is True
    finally:
        call("humanize_off", {})

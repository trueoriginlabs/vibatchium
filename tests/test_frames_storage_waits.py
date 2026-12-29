"""Frames, storage round-trip, waits, network capture, multi-page."""

import pytest

from vibatchium.client import DaemonError, call


def test_frames_list(local_server):
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 200})  # let iframe load
    res = call("frames")
    frames = res["frames"]
    # main + iframe
    assert len(frames) == 2
    assert any(f["is_main"] for f in frames)
    assert any("iframe.html" in (f["url"] or "") for f in frames)


def test_frame_switch_and_interact(local_server):
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 300})
    call("frame", {"url": "iframe.html"})
    # inside iframe, count its button
    n = call("count", {"target": "#inner-btn"})["count"]
    assert n == 1
    # back to main
    call("frame", {})
    n = call("count", {"target": "#inner-btn"})["count"]
    assert n == 0  # not in main frame's DOM


def test_storage_roundtrip(local_server, tmp_path):
    call("go", {"url": f"{local_server}/simple.html"})
    # write a localStorage value via eval
    call("eval", {"expr": "localStorage.setItem('vibatchium_test_key', 'roundtrip_ok'); 'set'"})
    state_path = tmp_path / "state.json"
    call("storage_export", {"path": str(state_path)})
    assert state_path.exists()
    # state json should contain the value
    contents = state_path.read_text()
    assert "vibatchium_test_key" in contents
    assert "roundtrip_ok" in contents


def test_wait_load_networkidle(local_server):
    call("go", {"url": f"{local_server}/simple.html"})
    res = call("wait_load", {"state": "networkidle"})
    assert res["state"] == "networkidle"


def test_wait_fn(local_server):
    call("go", {"url": f"{local_server}/simple.html"})
    res = call("wait_fn", {"expr": "document.title.length > 0"})
    assert res["satisfied"] is True


@pytest.mark.parametrize("in_page", [False, True])
def test_wait_fn_sees_one_of_the_two_worlds(local_server, in_page):
    """Without `in_page` what `eval` left behind, with it what the page's own scripts did."""
    call("go", {"url": f"{local_server}/simple.html"})
    call("content", {"html": "<script>window.ofThePage = 1</script><p>words</p>"})
    call("eval", {"expr": "window.ofEval = 1"})
    seen, unseen = ("window.ofThePage", "window.ofEval") if in_page else ("window.ofEval", "window.ofThePage")
    assert call("wait_fn", {"expr": seen, "in_page": in_page})["satisfied"]
    with pytest.raises(DaemonError, match="Timeout 600ms exceeded") as failed:
        call("wait_fn", {"expr": unseen, "in_page": in_page, "timeout_ms": 600})
    assert ("--in-page" in str(failed.value)) is not in_page


@pytest.mark.parametrize("expr, hint", [
    ("app.ready", True), ("window.app.ready", True), ("() => window.app.ready", True), ("app ready", False), ("(", False)])
def test_wait_fn_says_why_an_expression_fails_at_once(local_server, expr, hint):
    call("go", {"url": f"{local_server}/simple.html"})
    call("content", {"html": "<script>window.app = {ready: 1}</script><p>words</p>"})
    with pytest.raises(DaemonError, match="Error: ") as failed:
        call("wait_fn", {"expr": expr, "timeout_ms": 5000})
    assert "Timeout" not in str(failed.value) and ("--in-page" in str(failed.value)) is hint
    if hint:
        assert call("wait_fn", {"expr": expr, "in_page": True})["satisfied"]


def test_network_capture(local_server):
    call("network_start", {"max": 100})
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 200})
    res = call("network_dump")
    events = res["events"]
    assert any(ev.get("url", "").endswith("/simple.html") for ev in events), \
        f"expected /simple.html in {events[:3]}"
    call("network_stop")


def test_network_capture_with_url_filter(local_server):
    """url_filter discards events whose URL does not match the substring."""
    call("network_start", {"max": 100, "url_filter": "no-such-url-segment-xyz"})
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 200})
    res = call("network_dump")
    assert res["events"] == [], "filter should have rejected every event"
    call("network_stop")


def test_network_capture_with_response_headers(local_server):
    """capture_response_headers=True populates events[].headers (response only)."""
    call(
        "network_start",
        {
            "max": 100,
            "url_filter": "/simple.html",
            "capture_response_headers": True,
        },
    )
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 200})
    res = call("network_dump")
    responses = [
        ev for ev in res["events"]
        if ev.get("phase") == "response" and ev.get("url", "").endswith("/simple.html")
    ]
    assert responses, "expected at least one filtered response event"
    # headers field present + dict-shaped
    assert "headers" in responses[0]
    assert isinstance(responses[0]["headers"], dict)
    call("network_stop")


def test_network_capture_response_bodies(local_server):
    """0.9.1: capture_response_bodies grabs the response body into the ring
    buffer. This is the race-free submit-capture primitive — arm capture,
    fire a SEPARATE click that triggers an XHR, then dump and read the body (no
    session-lock deadlock like wait_response). simple.html's #trigger-fetch
    button does fetch('/api-test') → JSON, the same shape as a GraphQL submit
    response carrying a new id."""
    call("network_start", {
        "max": 100,
        "url_filter": "/api-test",
        "capture_response_bodies": True,
    })
    call("go", {"url": f"{local_server}/simple.html"})
    call("click", {"target": "#trigger-fetch"})
    call("sleep", {"ms": 300})
    res = call("network_dump")
    bodies = [
        ev for ev in res["events"]
        if ev.get("phase") == "response" and "/api-test" in ev.get("url", "")
    ]
    assert bodies, f"expected an /api-test response event, got {res['events'][:3]}"
    ev = bodies[0]
    # By dump time the body fetch has completed (body_pending cleared, text set).
    # NOTE: this proves end-to-end capture, not the network_dump DRAIN in
    # isolation — on loopback resp.body() resolves within the settle sleep, so
    # the drain's pending list is usually empty here. The drain is the safety
    # net for a slow real-world body (e.g. a large GraphQL response) and is
    # statically bounded by wait_for(timeout=10); a loopback harness can't
    # deterministically hold a body in-flight past the response event to isolate
    # it.
    assert "body_pending" not in ev
    assert '"hello":"world"' in ev.get("text", ""), \
        f"expected captured JSON body, got {ev.get('text')!r}"
    call("network_stop")


def test_network_capture_bodies_opt_in(local_server):
    """Body capture is opt-in: without capture_response_bodies, the matching
    response event carries no `text`/`b64` (only the cheap metadata)."""
    call("network_start", {"max": 100, "url_filter": "/api-test"})
    call("go", {"url": f"{local_server}/simple.html"})
    call("click", {"target": "#trigger-fetch"})
    call("sleep", {"ms": 300})
    res = call("network_dump")
    matched = [ev for ev in res["events"] if "/api-test" in ev.get("url", "")]
    # Non-vacuous: prove the event was actually captured before asserting it
    # carries no body (else a missed fetch would pass this test trivially).
    assert any(ev.get("phase") == "response" for ev in matched), \
        f"expected an /api-test response event, got {res['events'][:3]}"
    for ev in matched:
        assert "text" not in ev and "b64" not in ev
    call("network_stop")


def test_network_capture_body_truncation(local_server):
    """max_body caps the captured body and flags truncated. A small cap on the
    26-byte /api-test JSON proves the byte-cap + the truncated marker (and that
    an ASCII cut stays `text`, not b64)."""
    call("network_start", {
        "max": 100,
        "url_filter": "/api-test",
        "capture_response_bodies": True,
        "max_body": 10,
    })
    call("go", {"url": f"{local_server}/simple.html"})
    call("click", {"target": "#trigger-fetch"})
    call("sleep", {"ms": 300})
    res = call("network_dump")
    bodies = [
        ev for ev in res["events"]
        if ev.get("phase") == "response" and "/api-test" in ev.get("url", "")
    ]
    assert bodies, f"expected an /api-test response event, got {res['events'][:3]}"
    ev = bodies[0]
    assert ev.get("truncated") is True
    assert ev.get("text") == '{"hello":"', f"got {ev.get('text')!r}"  # first 10 bytes
    call("network_stop")


def test_pages_lifecycle():
    res = call("pages")
    initial = len(res["pages"])
    call("page_new")
    res = call("pages")
    assert len(res["pages"]) == initial + 1
    call("page_close")
    res = call("pages")
    assert len(res["pages"]) == initial


def test_viewport_set_get():
    call("viewport", {"width": 800, "height": 600})
    res = call("viewport")
    assert res["width"] == 800
    assert res["height"] == 600

"""Tests for sessions as folders on disk."""
from vibatchium.client import call


def _names(listed):
    return [s["name"] for s in listed["sessions"]]


def test_session_lifecycle():
    # list existing
    initial = call("session_list")
    assert initial["active"] in _names(initial)
    # create
    res = call("session_new", {"name": "vibatchium_test_prof"})
    assert res["created"] is True or res.get("exists")
    # listed
    listed = call("session_list")
    assert "vibatchium_test_prof" in _names(listed)
    # cannot delete active (skip — would require switching sessions)
    # delete
    call("session_delete", {"name": "vibatchium_test_prof"})
    after = call("session_list")
    assert "vibatchium_test_prof" not in _names(after)


def test_count_extra(local_server):
    """Sanity: count + content + map_compact extras."""
    call("go", {"url": f"{local_server}/simple.html"})
    assert call("count", {"target": "input"})["count"] == 2  # #q and #file
    # buttons: counter + submit + reject-banner + accept-banner + trigger-fetch
    assert call("count", {"target": "button"})["count"] >= 4
    res = call("map_compact")
    assert res["count"] > 0

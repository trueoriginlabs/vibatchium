"""Tests for profile management."""
from vibatchium.client import call


def test_profile_lifecycle():
    # list existing
    initial = call("profile_list")
    assert initial["active"] in initial["profiles"]
    # create
    res = call("profile_new", {"name": "vibatchium_test_prof"})
    assert res["created"] is True or res.get("exists")
    # listed
    listed = call("profile_list")
    assert "vibatchium_test_prof" in listed["profiles"]
    # cannot delete active (skip — would require switching sessions)
    # delete
    call("profile_delete", {"name": "vibatchium_test_prof"})
    after = call("profile_list")
    assert "vibatchium_test_prof" not in after["profiles"]


def test_count_extra(local_server):
    """Sanity: count + content + map_compact extras."""
    call("go", {"url": f"{local_server}/simple.html"})
    assert call("count", {"target": "input"})["count"] == 2  # #q and #file
    # buttons: counter + submit + reject-banner + accept-banner + trigger-fetch
    assert call("count", {"target": "button"})["count"] >= 4
    res = call("map_compact")
    assert res["count"] > 0

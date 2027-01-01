"""Tests for Wave 4: HAR export."""
import json

from vibatchium.client import call


def test_har_capture_writes_valid_har(local_server, tmp_path):
    """har start → navigate → har stop writes a valid HAR 1.2 doc."""
    har_path = tmp_path / "test.har"
    call("har_start", {"path": str(har_path)})
    call("go", {"url": f"{local_server}/simple.html"})
    call("sleep", {"ms": 300})
    res = call("har_stop")
    assert res["recording"] is False
    assert res["entries"] >= 1
    assert har_path.exists()
    doc = json.loads(har_path.read_text())
    assert doc["log"]["version"] == "1.2"
    assert doc["log"]["creator"]["name"] == "vibatchium"
    # at least one entry should be the simple.html request
    urls = [e["request"]["url"] for e in doc["log"]["entries"]]
    assert any("simple.html" in u for u in urls), f"no simple.html in HAR: {urls}"
    # first entry should have status + content-size
    e0 = doc["log"]["entries"][0]
    assert e0["response"]["status"] == 200
    assert e0["response"]["content"]["size"] > 0


def test_har_url_filter(local_server, tmp_path):
    """har_start with url_filter only records matching URLs."""
    har_path = tmp_path / "filtered.har"
    call("har_start", {"path": str(har_path), "url_filter": "api-test"})
    call("go", {"url": f"{local_server}/simple.html"})
    # trigger the api-test fetch
    call("click", {"target": "#trigger-fetch"})
    call("sleep", {"ms": 400})
    res = call("har_stop")
    doc = json.loads(har_path.read_text())
    # should only contain api-test entries, NOT simple.html
    urls = [e["request"]["url"] for e in doc["log"]["entries"]]
    assert all("api-test" in u for u in urls), f"non-filtered URL leaked: {urls}"

"""What a session is called and where it is are text in the pages of the live view, whatever is in them."""
from __future__ import annotations

import json
import socket
import time
from urllib.parse import quote, urlsplit

import pytest

from vibatchium.liveview import _render_viewer

from .local_site import Site, Vb

RUN = "<img src=x onerror=\"document.title='RAN'\">"
NAME = "a'\"" + RUN + "<!--<script>"
AT = "data:text/html,<title>there</title>" + RUN


@pytest.fixture(scope="module")
def view():
    pytest.importorskip("aiohttp")

    def to(url):
        def answer(ask):
            ask.send_response(302)
            ask.send_header("Location", url)
            ask.send_header("Content-Length", "0")
            ask.end_headers()
        return answer
    odd = json.dumps("<i>odd")
    site = Site({
        "/": "<title>t</title>words", "/to-data": to("data:text/html,<i>odd"), "/to-odd": to("/x?<i>odd#<i>odd"),
        "/go-data": "<script>location = 'data:text/html,<i>odd'</script>words",
        "/click-data": "<a id=a href='data:text/html,<i>odd' target=_blank>go</a>words",
        "/open-data": "<button id=a onclick=\"open('data:text/html,<i>odd')\">go</button>words",
        "/open-blank": "<button id=a onclick=\"open('about:blank?<i>odd#<i>odd')\">go</button>words",
        "/go-blob": f"<script>location = URL.createObjectURL(new Blob([{odd}], {{type: 'text/html'}})) + '#<i>odd'</script>words",
        "/push": "<script>history.pushState(0, '', '/y?<i>odd#<i>odd')</script>words"})
    vb = Vb(site)
    vb("go", url=AT, _session=NAME)
    vb("go", url=site.url + "/", _session="b")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    started = vb("liveview_start", port=port)
    yield vb, site, started["url"]
    vb.close()
    site.close()


def _shown(vb, url) -> str:
    vb("go", url=url, _session="b")
    time.sleep(1)
    assert vb("title", _session="b")["title"] != "RAN"
    return vb("text", _session="b")["text"]


def test_the_overview(view):
    vb, _, url = view
    text = _shown(vb, url)
    assert NAME in text and "onerror" in text.replace(NAME, "") and "patchright" in text, text
    link = vb("eval", expr="[...document.querySelectorAll('#sessions a')].map(a => a.href).join(' ')", _session="b")
    assert "/viewer/" + quote(NAME, safe="!*'()") in json.dumps(link), link


def test_the_viewer(view):
    vb, _, url = view
    at = urlsplit(url)
    _shown(vb, f"{at.scheme}://{at.netloc}/viewer/{quote(NAME, safe='')}?{at.query}")
    assert NAME in vb("title", _session="b")["title"]


def test_the_name_ends_no_script():
    html = _render_viewer("</script><script>x", False)
    assert html.count("</script>") == _render_viewer("a", False).count("</script>") and "<script>x" not in html


@pytest.mark.parametrize("path", ["/to-data", "/to-odd", "/go-data", "/click-data", "/open-data", "/open-blank", "/go-blob", "/push"])
def test_no_page_has_a_tag_in_its_address(view, path):
    """Chrome writes it as %3C, or doesn't go there. So it takes somebody who sends vb to a `data:` address."""
    vb, site, _ = view
    try:
        vb("go", url=site.url + path, _session="c")
    except Exception:  # noqa: BLE001 — Chrome refuses the redirect
        pass
    if "click" in path or "open" in path:
        vb("click", target="#a", _session="c")
        time.sleep(0.5)
    urls = json.dumps(vb("pages", _session="c"))
    assert "<i>" not in urls and "data:" not in urls, urls


@pytest.mark.parametrize("url", ["file://localhost/etc/passwd", "file://localhost/nothing-there", "ftp://localhost/x"])
def test_verify_url_asks_only_the_web(view, url):
    vb = view[0]
    assert "http:// or https://" in vb.error("verify_url", url=url, check_http=True)

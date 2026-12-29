"""`wait url` ends when the address is right and the page is read in, not when its last picture has loaded.
Real Chrome, a private daemon and a local site."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from .local_site import LONG, WORDS, Site, Vb


def _begins_only(request):
    request.send_response(200)
    request.send_header("Content-Type", "text/html")
    request.end_headers()
    request.wfile.write(f"<title>begun</title>{WORDS}".encode())
    request.wfile.flush()
    time.sleep(8)


PAGES = {
    "/start": f"""<title>start</title><a id=pic href=/picture>a</a> <a id=slow href='/late?ms=1500'>b</a>
<a id=begins href=/begins>c</a> <button id=app onclick="history.pushState({{}}, '', '/app');
fetch('/slow?ms=1500&body=Here').then(r => r.text()).then(t => document.getElementById('out').textContent = t)">d</button>
<p id=out></p>{WORDS}""",
    "/picture": f"<title>picture</title><h1>There</h1><img src='/slow?ms=60000'>{WORDS}",
    "/late": f"<title>late</title><img src='/slow?ms=60000'>{WORDS}",
    "/begins": _begins_only,
    "/builds": f"""<title>builds</title><p id=x>x</p><script>
setInterval(() => document.getElementById('x').textContent += ' more words again and again', 100)</script>{LONG}""",
}


@pytest.fixture(scope="module", params=["1", "0"], ids=["", "no-self-heal"])
def vb(request):
    site = Site(PAGES)
    vb = Vb(site, VIBATCHIUM_SELF_HEAL=request.param)
    yield vb
    vb.close()
    site.close()


def _timed(call, *args, **kw):
    began = time.monotonic()
    return call(*args, **kw), time.monotonic() - began


def _go(vb, path="/start"):
    vb("go", url=vb.site.url + path, wait_for_render=False)


def test_a_picture_that_never_loads(vb):
    _go(vb)
    vb("click", target="#pic")
    out, took = _timed(vb, "wait_url", pattern="**/picture")
    assert out["url"].endswith("/picture") and "still_rendering" not in out and took < 4, (out, took)
    # Also if it has been there for long.
    assert _timed(vb, "wait_url", pattern="**/picture")[1] < 4


def test_an_address_that_comes_later(vb):
    _go(vb)
    vb.js("void setTimeout(() => document.getElementById('slow').click(), 300)")
    out, took = _timed(vb, "wait_url", pattern="**/late*")
    assert "/late" in out["url"] and 1 < took < 6 and vb("title")["title"] == "late", (out, took)


def test_the_text_that_the_new_address_asks_for_is_there(vb):
    """As after `go`: it waits a moment for what the page has asked its server."""
    _go(vb)
    vb("click", target="#app")
    out, took = _timed(vb, "wait_url", pattern="**/app")
    assert "still_rendering" not in out and took < 5 and "Here" in vb("text")["text"], (out, took)


def test_a_page_that_goes_on_changing(vb):
    _go(vb, "/builds")
    out, took = _timed(vb, "wait_url", pattern="**/builds")
    assert out["still_rendering"] is True and 4 < took < 8, (out, took)
    # The time limit counts for this too, and the address is right all the same.
    out, took = _timed(vb, "wait_url", pattern="**/builds", timeout_ms=1500)
    assert out["still_rendering"] is True and took < 3, (out, took)


def test_a_page_that_is_not_read_in(vb):
    _go(vb)
    vb("click", target="#begins")
    error, took = _timed(vb.error, "wait_url", pattern="**/begins", timeout_ms=2000)
    assert "address is right" in error and took < 4.4, (error, took)


def test_another_address(vb):
    _go(vb)
    error, took = _timed(vb.error, "wait_url", pattern="**/never", timeout_ms=1500)
    assert "Timeout 1500ms" in error and took < 3, (error, took)


def test_the_command_line_prints_the_address(vb):
    _go(vb, "/picture")
    out = subprocess.run([sys.executable, "-m", "vibatchium.cli", "wait", "url", "**/picture"], env=vb.env,
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and out.stdout.strip().endswith("/picture"), out

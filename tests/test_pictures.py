"""A font that never loads doesn't hold up a picture, and `vb explore` takes one only if the page has no
text. Real Chrome, a private daemon and a local site."""
from __future__ import annotations

import ast
import base64
import json
import os
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pytest

import vibatchium

from .local_site import WORDS, Site, Vb


def _font(ms):
    return f"<style>@font-face {{font-family: late; src: url('/slow?ms={ms}')}} p, h1 {{font-family: late}}</style>"


PAGES = {
    "/never": f"<title>never</title>{_font(60000)}<h1>Late</h1><button>b</button>{WORDS * 8}",
    # The font fails after a second, and the page turns red then.
    "/soon": f"""<title>soon</title>{_font(1200)}<h1>Late</h1>{WORDS}
<script>document.fonts.ready.then(() => document.body.style.background = 'rgb(255, 0, 0)')</script>""",
    "/words": f"<title>words</title><h1>Words</h1>{WORDS}",
    "/drawing": "<title>drawing</title><canvas width=300 height=200></canvas>",
}


@pytest.fixture(scope="module")
def vb():
    site = Site(PAGES)
    vb = Vb(site)
    yield vb
    vb.close()
    site.close()


def _quick(call, *args, **kw):
    began = time.monotonic()
    out = call(*args, **kw)
    assert time.monotonic() - began < 6, time.monotonic() - began
    return out


@pytest.mark.parametrize("cmd, args", [
    ("screenshot", {}), ("screenshot", {"full_page": True}), ("screenshot", {"tiles": True}),
    ("screenshot_annotate", {"path": "FILE"}), ("expect", {"text_contains": "Late", "screenshot": "always"})],
    ids=["plain", "full-page", "tiles", "annotate", "expect"])
def test_a_font_that_never_loads(vb, tmp_path, cmd, args):
    vb("go", url=vb.site.url + "/never", wait_for_render=False)
    if args.get("path"):
        args = {"path": str(tmp_path / "a.png")}
    out = _quick(vb, cmd, **args)
    assert "screenshot_error" not in out and out.get("passed", True), out


def test_explore_of_a_page_with_a_font_that_never_loads(vb):
    began = time.monotonic()
    out = vb("explore", url=vb.site.url + "/never", screenshot="always", skip_verify=True)
    assert out["screenshot_b64"] and time.monotonic() - began < 15, out.get("screenshot_error")


def test_a_font_that_comes_soon_is_waited_for(vb):
    from PIL import Image
    vb("go", url=vb.site.url + "/soon", wait_for_render=False)
    out = _quick(vb, "screenshot")
    image = Image.open(BytesIO(base64.b64decode(out["png_b64"]))).convert("RGB")
    assert image.getpixel((image.width - 3, image.height - 3)) == (255, 0, 0)


def test_every_picture_goes_the_same_way():
    """Only the live view doesn't wait: its next frame has the font. What stands in an `except ImportError`
    is for a daemon from before an update."""
    found = set()
    for path in Path(vibatchium.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and getattr(node.type, "id", "") == "ImportError":
                node.body = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "screenshot":
                found.add(path.name)
    assert found - {"cli.py"} == {"settle.py", "liveview.py"}


# ─── the command line ───────────────────────────────────────────────────


@pytest.fixture
def cli(vb):
    def run(*args):
        out = subprocess.run([sys.executable, "-m", "vibatchium.cli", "--json", "explore", "--skip-verify", *args],
                             env=vb.env, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out
        return json.loads(out.stdout)
    return run


@pytest.mark.parametrize("path, options, taken", [
    ("/words", [], False), ("/words", ["--auto-screenshot"], False), ("/words", ["--screenshot"], True),
    ("/drawing", [], True), ("/drawing", ["--no-screenshot"], False)])
def test_explore_takes_a_picture_only_if_there_is_no_text(vb, cli, path, options, taken):
    out = cli(vb.site.url + path, *options)
    assert ("screenshot_path" in out) is taken, out
    if taken:
        assert Path(out["screenshot_path"]).read_bytes().startswith(b"\x89PNG")


def test_the_summary_is_written_without_a_picture_too(vb, cli, tmp_path):
    out = cli(vb.site.url + "/words", "-o", str(tmp_path / "one"))
    text = Path(out["markdown_path"]).read_text()
    assert "Enough words" in text and "landing.png" not in text and "screenshot_path" not in out
    out = cli(vb.site.url + "/words", "-o", str(tmp_path / "two"), "--screenshot")
    assert "landing.png" in Path(out["markdown_path"]).read_text() and (tmp_path / "two/landing.png").exists()


def test_old_pictures_of_explore_go(vb, cli):
    folder = Path(vb.daemon.runtime_dir) / "vibatchium/explores"
    folder.mkdir(parents=True, exist_ok=True)
    outside = folder.parent / "explore-1-mine.png"
    outside.write_text("mine")
    day = 86400
    ages = {"explore-1-aaaaaaaa.png": 2 * day, "explore-2-bbbbbbbb.png": day - 600, "notes.txt": 9 * day}
    for name, age in ages.items():
        (folder / name).write_text("x")
        os.utime(folder / name, (time.time() - age,) * 2)
    os.utime(outside, (time.time() - 9 * day,) * 2)
    (folder / "explore-3-cccccccc.png").symlink_to(outside)
    cli(vb.site.url + "/words")
    left = {p.name for p in folder.iterdir()}
    assert "explore-1-aaaaaaaa.png" not in left and {"explore-2-bbbbbbbb.png", "notes.txt"} <= left
    assert outside.read_text() == "mine"

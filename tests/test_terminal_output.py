"""What a page says reaches a terminal without control codes, and a pipe as it is."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import click
import pytest

BAD = "a\x1b[2Jb\x07c\x9b31md\re\tf\r\ng\x7f \u00e9\u2615"
RUN = f"""
import sys
from vibatchium import cli
answers = {{"title": {{"title": {BAD!r}}}, "extract": {{"markdown": {BAD!r}}},
           "search": {{"ok": True, "engine": "ddg", "attempts": [], "results": [{{"rank": 1, "title": {BAD!r}, "url": "https://a.test/", "snippet": {BAD!r}}}]}}}}
cli.call = lambda cmd, *a, **k: answers[cmd]
sys.argv = ["vb", *sys.argv[1:]]
cli.main()
"""


def _run(args, terminal: bool) -> str:
    env = {**os.environ, "VIBATCHIUM_NO_UPDATE_CHECK": "1"}
    cmd = [sys.executable, "-c", RUN, *args]
    if not terminal:
        return subprocess.run(cmd, env=env, capture_output=True, timeout=30, check=True).stdout.decode()
    ours, theirs = os.openpty()
    p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=theirs, stderr=subprocess.DEVNULL)
    os.close(theirs)
    out = b""
    try:
        while piece := os.read(ours, 65536):
            out += piece
    except OSError:         # the other end is closed
        pass
    os.close(ours)
    assert p.wait(30) == 0
    return out.decode().replace("\r\n", "\n")       # the terminal's own


@pytest.mark.parametrize("args", [["title"], ["extract"], ["search", "x"]], ids=lambda a: a[0])
def test_a_terminal_gets_no_control_codes(args):
    shown = _run(args, terminal=True)
    assert "a [2Jb c 31md e\tf\ng  \u00e9\u2615" in shown
    assert all(c.isprintable() or c in "\n\t" for c in shown)


def test_a_pipe_and_json_get_it_as_it_is():
    assert _run(["title"], terminal=False) == click.unstyle(BAD) + "\n"       # click has always done that
    assert json.loads(_run(["--json", "title"], terminal=True))["title"] == BAD

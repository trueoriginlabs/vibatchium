"""Standard output that is a terminal goes through `cli._Terminal`, but not where another program writes to it."""
from __future__ import annotations

import os
import pty
import subprocess
import sys
import time
from pathlib import Path

import pytest

import vibatchium

FROM = str(Path(vibatchium.__file__).parents[1])
FROM_HERE = "from vibatchium.cli import main; main()"


def _env(tmp_path) -> dict:
    return {**os.environ, "PYTHONPATH": FROM, "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path), "TERM": "xterm"}


def _on_a_terminal(tmp_path, *argv, until: bytes, send: bytes = b"") -> bytes:
    outer, inner = pty.openpty()
    p = subprocess.Popen([sys.executable, "-c", FROM_HERE, *argv],
                         stdin=subprocess.PIPE, stdout=inner, stderr=inner, env=_env(tmp_path))
    os.close(inner)
    said, end = b"", time.monotonic() + 30
    os.set_blocking(outer, False)
    try:
        p.stdin.write(send)
        p.stdin.flush()
        while until not in said and time.monotonic() < end:
            try:
                said += os.read(outer, 65536)
            except BlockingIOError:
                time.sleep(0.05)
            except OSError:         # it has ended
                break
        return said
    finally:
        p.kill()
        p.wait()
        p.stdin.close()
        os.close(outer)


def test_the_mcp_server_runs(tmp_path):
    ask = (b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
           b'"capabilities":{},"clientInfo":{"name":"t","version":"1"}}}\n')
    said = _on_a_terminal(tmp_path, "mcp", until=b'"serverInfo"', send=ask)
    assert b'"serverInfo"' in said, said[-2000:]


def test_the_log_of_the_rest_server_has_its_colours(tmp_path):
    pytest.importorskip("uvicorn")
    import socket
    import threading
    import urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    def ask():
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/openapi.json", timeout=5).read()
                return
            except urllib.error.HTTPError:
                return
            except OSError:
                time.sleep(0.2)
    threading.Thread(target=ask, daemon=True).start()
    said = _on_a_terminal(tmp_path, "serve", "--port", str(port), until=b"HTTP/1.1")
    line = next((ln for ln in said.splitlines() if b"HTTP/1.1" in ln), b"")
    assert b"\x1b[" in line and b" [0m" not in line, said[-2000:]


def test_the_rest_goes_through_it(tmp_path):
    try:
        said = _on_a_terminal(tmp_path, "safety", "scan", "a\x1b]52;c;eA==\x07b", until=b"52;c")
        assert b"\x1b]" not in said, said
    finally:                        # it has started a daemon
        subprocess.run([sys.executable, "-c", FROM_HERE, "shutdown"], env=_env(tmp_path), timeout=30, check=True)
        assert not (tmp_path / "vibatchium" / "daemon.pid").exists()

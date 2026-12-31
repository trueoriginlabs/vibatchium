"""A local site, a private daemon and a client that can hang up, for the tests of what vb's
inputs do and say (0.25.0)."""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import types
from urllib.parse import parse_qs, urlsplit

from vibatchium.client import DaemonError
from vibatchium.sdk import IsolatedDaemon

WORDS = "<p>" + "Enough words that the page counts as finished soon. " * 4 + "</p>"
LONG = "<p>" + "Some ordinary words of a longer page. " * 160 + "</p>"


def _nothing_seen(_page):
    return None


async def _nothing(*_):
    pass


# A tab that answers.
PAGE = types.SimpleNamespace(evaluate=_nothing)
# For a made-up session: what a real one has to do with inputs.
NO_INPUTS = {"noticed": None, "pulse": None, "input_watch": _nothing_seen, "input_begins": _nothing, "forget_input": _nothing}


class Answer:
    """What a made-up curl_cffi gives for a request with `stream=True`."""

    def __init__(self, url: str, body: bytes, status: int = 200) -> None:
        self.url, self.status_code, self.headers, self.redirect_url, self._body = url, status, {}, "", body

    async def aiter_content(self):
        yield self._body

    async def aclose(self):
        pass


class Site:
    """`pages` maps a path to HTML. `/slow?ms=N&body=X` answers after N ms, `/doc?ms=N` is a page
    that does, `/file.txt` is a download. A function in `pages` answers by itself. `hits` are the
    requests, POSTs with their body, `posts` how many of them were POSTs."""

    def __init__(self, pages: dict[str, str], host: str = "127.0.0.1") -> None:
        self.hits: list[str] = []
        self.posts = 0
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, body: str, code=200, kind="text/html", **more):
                self.send_response(code)
                data = body.encode()
                for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), **more}.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                site.posts += 1
                self.do_GET()

            def do_GET(self):
                site.hits.append(self.path)
                url = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                time.sleep(int(q.get("ms", 0)) / 1000)
                if url.path == "/slow":
                    return self.answer(q.get("body", "NEW RESULT"), kind="text/plain")
                if url.path == "/doc":
                    return self.answer("<title>doc</title><h1>The new page</h1>" + WORDS)
                if url.path == "/file.txt":
                    return self.answer("data", kind="application/octet-stream",
                                       Content_Disposition="attachment; filename=file.txt")
                if callable(pages.get(url.path)):
                    return pages[url.path](self)
                if url.path in pages:
                    return self.answer(pages[url.path], int(q.get("status", 200)))
                self.answer("ok", 200 if self.command == "POST" else 404)

        self._server = http.server.ThreadingHTTPServer((host, 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://{host}:{self._server.server_port}"

    def count(self, path: str) -> int:
        return sum(h.partition("?")[0] == path for h in self.hits)

    def wait_for(self, path: str, n: int = 1, limit: float = 10) -> bool:
        end = time.monotonic() + limit
        while self.count(path) < n and time.monotonic() < end:
            time.sleep(0.02)
        return self.count(path) >= n

    def close(self) -> None:
        self._server.shutdown()


@contextlib.contextmanager
def own_chrome(url: str):
    """A Chrome that vb didn't start: its process and its address."""
    prof = tempfile.mkdtemp(prefix="vb-attach-")
    p = subprocess.Popen(["google-chrome", "--headless", "--remote-debugging-port=0", "--no-first-run",
                          f"--user-data-dir={prof}", url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        ready = os.path.join(prof, "DevToolsActivePort")
        for _ in range(100):
            if os.path.exists(ready) and open(ready).read().count("\n"):
                break
            time.sleep(0.1)
        yield p, f"http://127.0.0.1:{open(ready).read().split()[0]}"
    finally:
        p.terminate()
        p.wait()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)        # its helpers can outlive it, and write to the profile
        for _ in range(50):
            shutil.rmtree(prof, ignore_errors=True)
            if not os.path.exists(prof):
                break
            time.sleep(0.1)


class Vb:
    """`vb(cmd, **args)` gives the result, `vb.error(cmd, ...)` the text of the refusal."""

    def __init__(self, site: Site, **env: str) -> None:
        self.site = site
        self.daemon = IsolatedDaemon(extra_env={"VIBATCHIUM_PLUGINS": "0", **env}).start()
        try:
            self("start", headless=True)
        except BaseException:       # nobody gets this object, so nobody would close it
            self.close()
            raise

    def __call__(self, cmd, **args):
        return self.daemon.call(cmd, args)

    def error(self, cmd, **args) -> str:
        try:
            out = self(cmd, **args)
        except DaemonError as exc:
            return str(exc)
        raise AssertionError(f"{cmd} was a success: {out}")

    @property
    def env(self) -> dict[str, str]:
        """For a command line that talks to this daemon."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("VIBATCHIUM_")}
        return {**env, "XDG_RUNTIME_DIR": str(self.daemon.runtime_dir), "HOME": str(self.daemon.home),
                "VIBATCHIUM_NO_UPDATE_CHECK": "1"}

    def go(self, path, **args):
        """Open a page in the only tab, and forget what the site was asked before."""
        while len(self("pages")["pages"]) > 1:
            self("page_close")
        out = self("go", url=self.site.url + path, wait_until="load", wait_for_render=False, **args)
        self.site.hits.clear()
        return out

    def js(self, expr):
        return self("eval", expr=expr)["value"]

    def request(self, cmd, **args) -> socket.socket:
        """Send a command and don't wait for the answer: the caller holds the line."""
        line = socket.socket(socket.AF_UNIX)
        line.connect(str(self.daemon.sock_path))
        line.sendall((json.dumps({"id": "1", "cmd": cmd, "args": args}) + "\n").encode())
        return line

    def and_leave(self, cmd, after: float = 0.4, **args) -> None:
        """A client that is killed `after` seconds."""
        line = self.request(cmd, **args)
        time.sleep(after)
        line.close()

    def idle(self) -> None:
        """Wait until the session has no command under way. Doesn't touch the page."""
        line = self.request("cookies")
        line.settimeout(20)
        line.recv(1)
        line.close()

    def close(self) -> None:
        self.daemon.stop()

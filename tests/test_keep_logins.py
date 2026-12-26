"""A login that a site keeps in a cookie without an expiry date survives a restart of Chrome."""
from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading

import pytest

from vibatchium.daemon import registry as R
from vibatchium.sdk import isolated_daemon


class _Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if self.path == "/login":
            for c in ("sid=1; HttpOnly", "strict=1; SameSite=Strict", "__Host-h=1; Secure; Path=/",
                      "part=1; Secure; SameSite=None; Partitioned"):
                self.send_header("Set-Cookie", c)
        self.end_headers()
        sent = sorted(c.split("=")[0] for c in self.headers.get("Cookie", "").split("; ") if c)
        self.wfile.write(f"<p>cookies: {' '.join(sent)}</p>".encode())

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


ALL = "cookies: __Host-h part sid strict"


def test_a_login_survives_close_explore_and_a_daemon_restart(site, tmp_path):
    home = tmp_path / "home"

    def read(d):
        d.call("go", {"url": site, "wait_for_render": False}, session="shop")
        return d.call("text", session="shop")["text"].strip()

    with isolated_daemon(home=str(home), warm=False) as d:
        d.call("go", {"url": f"{site}/login", "wait_for_render": False}, session="shop")
        d.call("page_new", {"url": f"{site}/other"}, session="shop")
        d.call("session_close", {"name": "shop"})
        assert read(d) == ALL
        d.call("session_close", {"name": "shop"})
        assert read(d) == ALL
        # The tabs of last time don't come back.
        assert len(d.call("pages", session="shop")["pages"]) == 1
        for _ in range(2):      # each one closes the session
            assert d.call("explore", {"url": site}, session="shop")["text"].strip() == ALL
    with isolated_daemon(home=str(home), warm=True) as d:
        d.call("session_new", {"name": "shop"})     # starts a Chrome ahead of time
        assert read(d) == ALL


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """A closed profile that Chrome has used before, inside vb's own profiles folder."""
    monkeypatch.setattr(R, "PROFILES_DIR", tmp_path / "profiles")
    p = tmp_path / "profiles" / "shop"
    (p / "Default" / "Sessions").mkdir(parents=True)
    (p / "Default" / "Sessions" / "Tabs_1").write_bytes(b"tabs")
    (p / "Default" / "Preferences").write_text('{"session": {"other": 5}, "ä": 1}')
    return p


def _state(p):
    return ((p / "Default" / "Preferences").read_bytes(), (p / "Default" / "Sessions").exists())


def test_only_the_one_setting_changes(profile):
    R._keep_logins(profile)
    prefs = profile / "Default" / "Preferences"
    assert json.loads(prefs.read_text()) == {
        "session": {"other": 5, "restore_on_startup": 1}, "ä": 1}
    assert prefs.stat().st_mode & 0o777 == 0o600
    assert not (profile / "Default" / "Sessions").exists()


def test_no_restore_pages_bubble_after_a_crash(profile):
    # Its button would find nothing: the list of old tabs is gone.
    prefs = profile / "Default" / "Preferences"
    prefs.write_text('{"profile": {"exit_type": "Crashed", "name": "x"}}')
    R._keep_logins(profile)
    assert json.loads(prefs.read_text())["profile"] == {"exit_type": "Normal", "name": "x"}


def test_a_folder_of_the_user_is_left_alone(profile, monkeypatch, tmp_path):
    # `start --profile /home/me/some-chrome`: the list of open tabs there is theirs.
    monkeypatch.setattr(R, "PROFILES_DIR", tmp_path / "elsewhere")
    before = _state(profile)
    R._keep_logins(profile)
    assert _state(profile) == before


def test_a_profile_that_chrome_has_open_is_left_alone(profile):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(profile)])
    try:
        os.symlink(f"{socket.gethostname()}-{p.pid}", profile / "SingletonLock")
        before = _state(profile)
        R._keep_logins(profile)
        assert _state(profile) == before
    finally:
        p.kill()
        p.wait()


def test_a_leftover_lock_after_a_power_cut_does_not_cost_the_login(profile):
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", profile / "SingletonLock")
    R._keep_logins(profile)
    assert "restore_on_startup" in (profile / "Default" / "Preferences").read_text()


@pytest.mark.parametrize("text", ["{broken", "[]", '{"session": 3}', "\udcff"])
def test_settings_vb_cannot_read_do_not_stop_the_launch(profile, text):
    prefs = profile / "Default" / "Preferences"
    prefs.write_bytes(text.encode(errors="surrogateescape"))
    before = _state(profile)
    R._keep_logins(profile)
    assert _state(profile) == before


def test_a_new_profile_starts_as_before(profile):
    (profile / "Default" / "Preferences").unlink()
    R._keep_logins(profile)
    assert not (profile / "Default" / "Preferences").exists()

"""`vb status` shows the versions of the daemon and the CLI, and says when they differ."""
from __future__ import annotations

import json

from click.testing import CliRunner

from vibatchium import cli


def test_status_version_mismatch(monkeypatch):
    monkeypatch.setattr(cli, "daemon_is_running", lambda: True)
    monkeypatch.setattr(cli, "call", lambda *a, **k: {
        "running": False, "session": None, "mode": None, "pid": 1,
        "version": "0.0.1", "running_sessions": []})
    r = CliRunner().invoke(cli.cli, ["--json", "status"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["daemon_version"] == "0.0.1"
    assert out["client_version"] == cli.__version__
    assert out["version_mismatch"] is True


def test_status_version_match(monkeypatch):
    monkeypatch.setattr(cli, "daemon_is_running", lambda: True)
    monkeypatch.setattr(cli, "call", lambda *a, **k: {
        "running": False, "session": None, "mode": None, "pid": 1,
        "version": cli.__version__, "running_sessions": []})
    r = CliRunner().invoke(cli.cli, ["--json", "status"])
    out = json.loads(r.output)
    assert out["version_mismatch"] is False
    assert out["daemon_version"] == cli.__version__


async def test_status_and_ping_report_version():
    from vibatchium import __version__
    from vibatchium.daemon.server import Daemon
    d = Daemon()
    r = await d.dispatch({"id": "1", "cmd": "status", "args": {}})
    assert r["ok"] and r["result"]["version"] == __version__
    p = await d.dispatch({"id": "2", "cmd": "ping", "args": {}})
    assert p["ok"] and p["result"]["version"] == __version__

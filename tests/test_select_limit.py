"""`select` has a limit of its own, also over MCP and on the command line."""
from click.testing import CliRunner

from vibatchium import cli, mcp_server


def test_the_command_line_passes_its_limit(monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "call", lambda cmd, args=None, **k: sent.append((cmd, args)) or {"selected": ["b"]})
    assert CliRunner().invoke(cli.cli, ["select", "#s", "--label", "b", "--timeout", "1200"]).exit_code == 0
    assert CliRunner().invoke(cli.cli, ["select", "#s", "--label", "b"]).exit_code == 0
    assert [args["timeout_ms"] for _, args in sent] == [1200, 30_000]


def test_the_tool_has_it():
    schema = next(t[2] for t in mcp_server.TOOLS if t[0] == "select")
    assert "timeout_ms" in schema["properties"]

"""Commands that were removed. Old calls say so in one line, on every surface, and do nothing. Of the
vault and the goals the old files stay; `vb secret show` reads the vault for a person."""
from __future__ import annotations

import base64
import json
import os
import pty
import re
import subprocess
import sys

import pytest
from click.testing import CliRunner

from vibatchium import caps, gone
from vibatchium.cli import cli
from vibatchium.gone import GONE

SIGN_IN = ("secret_init", "secret_set", "secret_list", "secret_delete", "secret_totp",
           "wait_email_code")
REMOVED_IN = {"0.23.0": {*SIGN_IN, *(c for c in GONE if c.startswith("goal_"))},
              "0.28.0": {"research", "act", "observe", "observe_clear_cache", "vision_click", "vision_find",
                        "vision_type", "vision_stats", "vision_clear_cache", "vision_budget",
                        "eval_handle", "handle_eval", "handle_list", "handle_dispose", "handle_dispose_all",
                        "skill_list", "skill_show", "skill_write", "skill_rm", "skill_import",
                        "profile_list", "profile_new", "profile_use", "profile_delete"}}
KEY = base64.b64encode(b"\x07" * 32).decode()


def _daemon(monkeypatch):
    monkeypatch.setenv("VIBATCHIUM_PLUGINS", "0")
    from vibatchium.daemon.server import Daemon
    return Daemon()


async def test_the_daemon_says_the_command_is_gone(monkeypatch):
    d = _daemon(monkeypatch)
    for cmd in GONE:
        out = await d.dispatch({"cmd": cmd, "args": {"site": "x", "value": "hunter2"}, "id": "1"})
        assert out["ok"] is False and out["error"] == GONE[cmd]
    assert not set(GONE) & set(d._handlers)


def test_every_text_says_when_and_is_one_line():
    assert len(REMOVED_IN["0.23.0"]) == 22
    assert set(GONE) == set().union(*REMOVED_IN.values())
    for version, commands in REMOVED_IN.items():
        for cmd in commands:
            assert f"removed in {version}" in GONE[cmd] and "\n" not in GONE[cmd]
            assert "session prune" not in GONE[cmd]
    assert all(("vb login" in GONE[cmd]) is (cmd in SIGN_IN) for cmd in REMOVED_IN["0.23.0"])


def test_every_command_that_a_text_names_instead_exists():
    for text in {*GONE.values(), gone.USE_SECRET}:
        instead = re.split(r"removed in [\d.]+\. ", text)[1]
        for line in re.findall(r"`vb ([^`]+)`", instead):
            group = cli
            for word in line.split():
                if (found := getattr(group, "commands", {}).get(word)) is None:
                    break
                group = found
            assert group is not cli and not group.hidden, line


def test_the_command_line_knows_every_removed_name():
    assert set(gone.CLI_NAMES.values()) <= set(GONE)
    for name in gone.CLI_NAMES:
        assert cli.commands[name.split()[0]].hidden


def test_a_group_can_have_a_text_for_one_of_its_commands(monkeypatch):
    monkeypatch.setitem(gone.CLI_NAMES, "goal show", "secret_set")
    assert gone.cli_refusal("goal", ("show", "--all")) == GONE["secret_set"]
    assert gone.cli_refusal("goal", ("new", "show")) == gone.cli_refusal("goal") == GONE["goal_new"]


async def test_fill_with_a_vault_reference_touches_nothing(monkeypatch):
    # Ignoring it would clear the field and report success.
    d = _daemon(monkeypatch)
    with pytest.raises(ValueError, match="Nothing was filled.*vb login"):
        await d._handlers["fill"](d, {"target": "#p", "use_secret": "x.test:password"})


async def test_mcp_and_rest_say_so_under_any_caps(monkeypatch):
    from fastapi.testclient import TestClient

    from vibatchium import mcp_server
    from vibatchium.rest import build_app
    for active in (None, {"nav"}):
        monkeypatch.setattr(mcp_server, "_ACTIVE_CAPS", active)
        out = await mcp_server.call_tool("secret_set", {"site": "x", "key": "y", "value": "z"})
        assert out.isError and "vb login" in out.content[0].text
    for spec in (None, "nav"):
        r = TestClient(build_app(require_auth=False, caps=spec)).post("/v1/goal_new", json={})
        assert r.status_code == 410 and "removed in 0.23.0" in r.json()["detail"]
    assert not set(GONE) & {t[0] for t in mcp_server.TOOLS}


@pytest.mark.parametrize("args", [
    ["secret"], ["secret", "set", "x.test", "password", "hunter2"],
    ["secret", "set", "x.test", "password", "--stdin"], ["wait-email-code", "x.test", "--timeout", "5"],
    ["goal", "new", "buy it", "--budget", "steps=3"], ["goal"],
    ["fill", "#p", "--use-secret", "x.test:password"],
    ["fill", "#p", "--use-secret", "x.test:password", "--allow-cross-origin"],
    ["research", "--target", "https://x.test", "--intent", "hunter2"], ["research", "--help"],
    ["act", "fill Password with hunter2"], ["--session", "s", "observe", "hunter2", "--llm"], ["observe-clear-cache"],
    ["vision-type", "the box", "hunter2"], ["vision", "budget", "--reset", "all"], ["vision"],
    ["handle", "create", "hunter2"], ["handle", "clear"],
    ["skill", "write", "x.test", "--body", "hunter2"],
    ["start", "--backend", "nodriver"], ["evals", "run", "--backends", "patchright,nodriver"],
    ["profile", "list"], ["profile", "delete", "hunter2", "--yes"]])
def test_the_cli_says_so_without_calling_the_daemon(monkeypatch, args):
    monkeypatch.setattr("vibatchium.cli.call", lambda *a, **k: pytest.fail("called the daemon"))
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 2 and re.search(r"removed in 0\.2[38]\.0", r.output) and "hunter2" not in r.output
    assert r.output.count("\n") == 1


# ─── while an old and a new version run side by side, just after an update ───

REFS = [{"use_secret": "x.test:password"}, {"text": "a", "use_secret": "x.test:password"},
        {"text": "a", "allow_cross_origin": True}]


def test_a_server_that_was_started_before_the_update_goes_on_working():
    # Up to 0.22, the MCP server and `vb serve --caps` import this on every call.
    from vibatchium.secrets import agent_surface_violation
    for cmd, args in (("status", {}), ("go", {"url": "https://x.test"}), ("status", None),
                      ("fill", {"target": "#a", "text": "b"})):
        assert agent_surface_violation(cmd, args) is None
    # Its daemon may still have the vault: what the old check refused stays refused.
    for args in REFS:
        assert "Nothing was filled" in agent_surface_violation("fill", {"target": "#a", **args})
    for cmd in SIGN_IN:
        assert agent_surface_violation(cmd, {"site": "x"}) == GONE[cmd]


# What the modules that a daemon imports at its start have got since 0.25.0. A new one that somebody else
# imports at the top of a file goes in here too.
NEW_NAMES = {"updates": ("driver_too_old", "installed_extras", "repair_command", "why_no_daemon"),
             "proxy": ("short_address",), "daemon.paths": ("session_path",), "daemon.settle": ("left_s", "picture"),
             "daemon.backends": ("check_backend", "check_page"), "daemon.browser": ("KEEP_NO_PAGES", "Pulse")}
LATE = ("login", "signin", "browser_binary", "display", "extract", "fetch", "geo", "gpu", "humanize", "persona",
        "search", "tiles")


def test_a_daemon_that_was_started_before_the_update_can_load_the_new_files():
    """It imports these only when a command needs them, and what is in memory stays old. Without `login`, no
    session starts on a profile that has been used."""
    code = """if True:
        import importlib, json, sys
        from vibatchium.daemon import server
        server.Daemon()
        names, late = json.loads(sys.argv[1])
        for module, gone in names.items():
            for name in gone:
                vars(importlib.import_module("vibatchium." + module)).pop(name, None)
        assert not [m for m in ("login", "signin") if "vibatchium." + m in sys.modules]
        for module in late:
            importlib.import_module("vibatchium." + module)"""
    r = subprocess.run([sys.executable, "-c", code, json.dumps([NEW_NAMES, LATE])], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("args", REFS)
async def test_new_servers_send_no_vault_option_to_an_old_daemon(monkeypatch, args):
    from fastapi.testclient import TestClient

    from vibatchium import client, mcp_server, rest
    sent = []

    def call(*a, **k):
        sent.append(a)
        return {}
    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(client, "daemon_is_running", lambda: True)
    monkeypatch.setattr(mcp_server, "daemon_call", call)
    monkeypatch.setattr(mcp_server, "daemon_is_running", lambda: True)
    monkeypatch.setattr(mcp_server, "_ACTIVE_CAPS", None)
    out = await mcp_server.call_tool("fill", {"target": "#p", **args})
    assert out.isError and "Nothing was filled" in out.content[0].text
    for spec in (None, "input"):
        web = TestClient(rest.build_app(require_auth=False, caps=spec))
        r = web.post("/v1/fill", json={"target": "#p", **args})
        assert r.status_code == 410 and "Nothing was filled" in r.json()["detail"]
    assert sent == []


async def test_a_vault_fill_over_mcp_is_not_answered_with_text_is_missing():
    # That answer comes from the MCP library and invites a retry with an empty text.
    from mcp import types

    from vibatchium import mcp_server
    ask = types.CallToolRequest(method="tools/call", params=types.CallToolRequestParams(
        name="fill", arguments={"target": "#p", "use_secret": "x.test:password"}))
    out = (await mcp_server.server.request_handlers[types.CallToolRequest](ask)).root
    assert out.isError and "vb login" in out.content[0].text


async def test_fill_without_text_says_what_is_missing(monkeypatch):
    d = _daemon(monkeypatch)
    with pytest.raises(ValueError, match="fill needs `text`"):
        await d._handlers["fill"](d, {"target": "#p"})


@pytest.mark.parametrize("spec", ["nav,secrets", "nav,goals", "nav,skills"])
def test_serve_starts_with_old_caps(spec):
    from vibatchium.rest import _allowed_verbs
    assert _allowed_verbs(spec) == _allowed_verbs("nav")
    assert _allowed_verbs("secrets") == {"status"}      # not "no filter"


def test_old_caps_in_an_agents_config_still_start_the_server():
    assert caps.verb_in_caps("go", caps.resolve_caps("lean,secrets,goals,skills"))
    only = caps.resolve_caps("secrets")          # must not turn into "no filter"
    assert only is not None and not caps.verb_in_caps("go", only)
    with pytest.raises(caps.CapsError):
        caps.resolve_caps("secretz")


def test_the_suite_never_looks_at_the_real_vault():
    from vibatchium import old_vault
    assert "vbtest-vault-" in str(old_vault.VAULT_PATH)


# ─── vb secret show ─────────────────────────────────────────────────────


@pytest.fixture
def vault(tmp_path):
    """A home with an old vault file in it, and the environment of a person's terminal."""
    secret = pytest.importorskip("nacl.secret")
    path = tmp_path / ".config" / "vibatchium" / "secrets.enc"
    path.parent.mkdir(parents=True)
    path.write_bytes(secret.SecretBox(base64.b64decode(KEY)).encrypt(json.dumps(
        {"version": 1, "sites": {"x.test": {"username": "al", "password": "hun\x1bter 2ü"}}}).encode()))
    (path.parent / "goals.db").write_bytes(b"old goals")
    (tmp_path / "run").mkdir()
    env = {"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run"), "LANG": "C.UTF-8",
           "PATH": os.environ["PATH"], "TERM": "dumb", "VIBATCHIUM_NO_UPDATE_CHECK": "1",
           "VIBATCHIUM_SECRETS_KEY": KEY}
    return path, env


def _at_a_terminal(env, typed="y\n", *args):
    """Run `vb secret show` with a real pseudo-terminal on stdin, stdout and stderr."""
    ours, theirs = pty.openpty()
    p = subprocess.Popen([sys.executable, "-m", "vibatchium.cli", *(args or ("secret", "show"))],
                         stdin=theirs, stdout=theirs, stderr=theirs, env=env)
    os.close(theirs)
    os.write(ours, typed.encode())
    out = b""
    while True:
        try:
            chunk = os.read(ours, 4096)
        except OSError:                     # Linux: EIO once the other side is closed
            break
        if not chunk:
            break
        out += chunk
    os.close(ours)
    return p.wait(timeout=30), out.decode()


def test_secret_show_prints_the_vault_and_changes_nothing(vault):
    path, env = vault
    before = {f: f.read_bytes() for f in path.parent.iterdir()}         # vault and goals.db
    code, out = _at_a_terminal(env)
    assert code == 0 and "x.test" in out and "username: al" in out
    assert r"password: hun\x1bter 2ü" in out        # an escape code must not run
    # Nothing else in that home either: no daemon was started and no log written.
    assert {f: f.read_bytes() for f in path.parents[2].rglob("*") if not f.is_dir()} == before


def test_secret_show_prints_nothing_after_a_no(vault):
    code, out = _at_a_terminal(vault[1], "n\n")
    assert code == 1 and "hun" not in out


@pytest.mark.parametrize("extra", [
    {"CLAUDE_CODE_SESSION_ID": "1"}, {"CLAUDECODE": "1"}, {"CODEX_THREAD_ID": "1"}, {"CURSOR_AGENT": "1"},
    {"GEMINI_CLI": "1"}, {"CLAUDE_CODE_SESSION_ATTENDED": "0"}])
def test_secret_show_refuses_an_agent_even_at_a_terminal(vault, extra):
    code, out = _at_a_terminal({**vault[1], **extra})
    assert code == 2 and "agent session" in out and "hun" not in out


def test_secret_show_refuses_a_pipe(vault):
    r = subprocess.run([sys.executable, "-m", "vibatchium.cli", "secret", "show"], input="y\n",
                       env=vault[1], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "real terminal" in r.stderr and "hun" not in r.stdout + r.stderr


@pytest.mark.parametrize("change, says", [
    ({"VIBATCHIUM_SECRETS_KEY": base64.b64encode(b"\x08" * 32).decode()}, "could not be read"),
    ({"VIBATCHIUM_SECRETS_KEY": "short"}, "not valid base64"),
    ({"VIBATCHIUM_VAULT_PATH": "/nonexistent/secrets.enc"}, "no vault file")])
def test_secret_show_explains_what_is_wrong(vault, change, says):
    code, out = _at_a_terminal({**vault[1], **change})
    assert code == 1 and says in out.replace("\r\n", " ") and "Traceback" not in out

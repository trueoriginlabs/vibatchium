"""0.27.0: a command that 0.28.0 removes says so once per session, and vb's own texts stop naming it."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from vibatchium import cli, gone, mcp_server, setup_cmd
from vibatchium.gone import GOING, going

from .local_site import WORDS, Site, Vb

PAGE = ("<title>Shop</title><h1>Shop</h1>" + WORDS + "<label>Email <input id=mail></label>"
        "<button onclick=\"document.title='cart'\">Add to cart</button>")
GOES = re.compile(r"\b(vb research|vb act|vb observe|`observe`|`act`|nodriver|vision[-_]click|eval_handle|vb skill|vb profile)\b")


@pytest.fixture(scope="module")
def vb():
    site = Site({"/": PAGE})
    vb = Vb(site, VIBATCHIUM_SKILLS="1")
    yield vb
    vb.close()
    site.close()


def run(vb, *argv):
    out = subprocess.run([sys.executable, "-m", "vibatchium.cli", *argv], env=vb.env, capture_output=True, text=True,
                         timeout=50, cwd=vb.daemon.home)
    return out.returncode, out.stdout, out.stderr


def test_every_notice_says_when_what_instead_and_where_to_object():
    for text in GOING.values():
        assert "to be removed in vibatchium 0.28.0" in text and "github.com/trueoriginlabs/vibatchium/issues" in text
        assert "\n" not in text and "session prune" not in text


@pytest.mark.parametrize("cmd, args, result, what", [
    ("act", {}, {}, "act"), ("observe", {}, {}, "observe"), ("vision_budget", {}, {}, "vision"),
    ("handle_dispose_all", {}, {}, "handles"), ("skill_rm", {}, {}, "skills"), ("profile_use", {}, {}, "profile"),
    ("start", {"backend": "nodriver"}, {}, "nodriver"), ("start", {"backend": "auto"}, {}, None), ("start", {}, {}, None),
    ("go", {}, {"skills": {"host": "x.test"}}, "skills"), ("go", {}, {}, None), ("session_list", {}, {}, None),
    ("checkpoint_save", {}, {}, None), ("eval", {}, {}, None), ("geo_set", {}, {}, None)])
def test_what_goes(cmd, args, result, what):
    assert going(cmd, args, result) == what and (what is None or what in GOING)


def test_every_command_in_the_table_is_one():
    assert set(gone._GOING_COMMANDS) <= {t[3] for t in mcp_server.TOOLS}


def test_once_per_session_and_first_in_the_answer(vb):
    vb.go("/")
    first = vb("act", intent="click Add to cart")
    assert next(iter(first)) == "going_away" and first["going_away"] == GOING["act"] and first["executed"] == 1
    assert "going_away" not in vb("act", intent="click Add to cart")
    # Another group has its own.
    assert vb("eval_handle", expr="document.body")["going_away"] == GOING["handles"]
    assert "going_away" not in vb("handle_list")
    # Another session hears it too.
    vb("start", _session="second", headless=True)
    try:
        vb("go", _session="second", url=vb.site.url + "/")
        assert vb("act", _session="second", intent="click Add to cart")["going_away"]
    finally:
        vb("session_close", name="second")


def test_without_an_open_session_once_a_day(vb):
    vb("session_new", name="idle")
    assert vb("profile_list", _session="idle")["going_away"] == GOING["profile"]
    assert "going_away" not in vb("profile_list", _session="idle")
    assert "going_away" not in vb("profile_list", _session="never-seen")


def test_a_note_that_comes_with_a_page_says_it(vb):
    vb("skill_write", host="127.0.0.1", title="t", body="hello")
    try:
        vb("start", _session="notes", headless=True)
        out = vb("go", _session="notes", url=vb.site.url + "/")
        assert out["skills"] and out["going_away"] == GOING["skills"]
        assert "going_away" not in vb("go", _session="notes", url=vb.site.url + "/")
    finally:
        vb("skill_rm", host="127.0.0.1", file="t.md")
        vb("session_close", name="notes")


def test_the_command_line_says_it_on_stderr_and_keeps_its_output(vb):
    vb("start", _session="cli", headless=True)
    try:
        vb("go", _session="cli", url=vb.site.url + "/")
        code, out, err = run(vb, "--session", "cli", "--json", "observe", "click Add to cart")
        assert code == 0 and "going_away" not in json.loads(out) and err.splitlines() == ["vb: " + GOING["observe"]]
        assert run(vb, "--session", "cli", "observe", "click Add to cart")[2] == ""
    finally:
        vb("session_close", name="cli")


def test_research_says_it_once_per_call(vb, tmp_path):
    for _ in range(2):
        code, _, err = run(vb, "research", "--target", vb.site.url + "/", "--intent", "click Add to cart", "--intent",
                           "Email", "--output-dir", str(tmp_path))
        assert code == 0, err
        assert err.count("to be removed") == 1 and GOING["research"] in err
    assert "going_away" not in "".join(p.read_text() for p in tmp_path.glob("*.md"))


@pytest.mark.parametrize("wants", [
    ["click", "@role:button[name=Add to cart]"], ["fill", "@role:textbox[name=Email]", "a@b.test"],
    ["dismiss-banners", "--prefer", "accept"], ["map"], ["screenshot", "-o", "page.png"], ["mouse", "click", "30", "60"],
    ["eval", "document.querySelector('h1').textContent"], ["candidates", "button"]])
def test_what_the_texts_name_works(vb, wants):
    vb.go("/")
    code, out, err = run(vb, *wants)
    assert code == 0 and "to be removed" not in err, (out, err)


def test_nodriver_that_is_not_installed(monkeypatch):
    from vibatchium.daemon import backends
    monkeypatch.setitem(sys.modules, "nodriver", None)
    with pytest.raises(RuntimeError, match="to be removed in vibatchium 0.28.0"):
        backends.nodriver_library()


@pytest.mark.parametrize("display", [None, ":99"])
def test_the_advice_at_a_wall(monkeypatch, display):
    if display:
        monkeypatch.setenv("DISPLAY", display)
    else:
        monkeypatch.delenv("DISPLAY", raising=False)
    site = Site({"/": "<title>Access to this page has been denied</title>" + WORDS})
    vb = Vb(site)
    try:
        advice = vb("go", url=site.url + "/")["advice"]
    finally:
        vb.close()
        site.close()
    assert "vb show default --url" in advice and "nodriver" not in advice
    assert ("start --headed" in advice) is bool(display)


# ─── the texts vb writes for agents ─────────────────────────────────────────

def test_the_texts_for_agents_do_not_name_what_goes():
    for text in (setup_cmd._doc_block("/x/vb"), setup_cmd._skill_md("/x/vb"), setup_cmd._skill_md(None),
                 mcp_server._INSTRUCTIONS):
        assert not GOES.findall(text)
    advice = Path(sys.modules["vibatchium"].__file__).with_name("daemon") / "handlers.py"
    assert "--backend nodriver" not in advice.read_text()


def test_the_tool_list_says_what_goes(monkeypatch):
    monkeypatch.setattr(mcp_server, "_plugin_tools", list)
    monkeypatch.setattr(mcp_server, "_ACTIVE_CAPS", None)
    tools = {t.name: t.description for t in asyncio.run(mcp_server.list_tools())}
    said = {name for name, text in tools.items() if text.startswith("To be removed in 0.28.0. ")}
    assert said == set(gone._GOING_COMMANDS)
    assert "eval_handle" not in tools["eval"]


# ─── what setup does to a file of the user ──────────────────────────────────

@pytest.fixture
def docs(monkeypatch, tmp_path):
    monkeypatch.setattr(setup_cmd, "STATE_DIR", tmp_path / "state")
    path = tmp_path / "CLAUDE.md"

    def write(text, dry_run=False):
        path.write_text(text)
        res = setup_cmd.SetupResult("claude")
        setup_cmd._write_docs(res, path, "/x/vb", dry_run)
        return res, path.read_text(), list((tmp_path / "state").rglob("*.md"))
    return write


MINE = "My own words about links.\n"
OLD = f"# Mine\n\n{setup_cmd._BLOCK_BEGIN}\nold text\n{MINE}{setup_cmd._BLOCK_END}\n\nMore of mine.\n"


def test_text_of_the_user_between_the_markers_is_kept_and_named(docs):
    res, now, copies = docs(OLD)
    assert res.docs == "updated" and MINE not in now and now.startswith("# Mine\n\n") and now.endswith("\n\nMore of mine.\n")
    assert len(copies) == 1 and MINE in copies[0].read_text() and copies[0].stat().st_mode & 0o777 == 0o600
    assert len(res.notes) == 1 and str(copies[0]) in res.notes[0]


def test_a_look_or_no_change_leaves_no_copy(docs):
    res, now, copies = docs(OLD, dry_run=True)
    assert res.docs == "would-updated" and now == OLD and not copies and not res.notes
    res, _, copies = docs(setup_cmd._doc_block("/x/vb"))
    assert res.docs == "unchanged" and not copies and not res.notes


def test_without_a_copy_nothing_is_replaced(docs, monkeypatch, tmp_path):
    (tmp_path / "state").write_text("a file where the folder should be")
    res, now, _ = docs(OLD)
    assert res.docs == "failed" and now == OLD


def test_old_text_outside_of_the_block_is_named_and_left(docs):
    theirs = "Use `vb research --target X` and vb --session s act \"y\".\n"
    res, now, _ = docs(theirs)
    assert now.startswith(theirs) and len(res.notes) == 1
    assert "`vb research`" in res.notes[0] and "`vb --session s act`" in res.notes[0] and "edit it yourself" in res.notes[0]
    assert not docs("We do research, and act on it. The vb session list is long.\n")[0].notes


def test_an_update_from_the_old_version_can_load_the_new_setup():
    """`vb update` runs on in the process of the old version: its gone.py has none of the new names."""
    code = ("import sys, types; import vibatchium; old = types.ModuleType('vibatchium.gone'); "
            "old.GONE, old.GONE_BUCKETS, old.USE_SECRET, old.refusal = {}, frozenset(), '', lambda *a: None; "
            "sys.modules['vibatchium.gone'] = old; from vibatchium.setup_cmd import run_setup; "
            "from vibatchium.daemon import backends")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=50)


def test_an_update_passes_the_notes_on(monkeypatch, capsys):
    note = "vb's block in /h/CLAUDE.md was replaced."
    row = {"agent": "claude", "docs": "updated", "skill": "updated", "notes": [note]}
    monkeypatch.setattr(setup_cmd, "run_setup", lambda: {"results": [row]})
    cli._refresh_agent_integration()
    assert note in capsys.readouterr().err

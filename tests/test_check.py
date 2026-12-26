"""scripts/check.py: every check has to fail on the thing it is there for."""
from __future__ import annotations

import importlib.util
import json
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/check.py"
spec = importlib.util.spec_from_file_location("vb_check", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

GREEN = {"lint": "success", "pytest-macos": "failure",
         **{f"pytest (3.{n})": "success" for n in (11, 12, 13, 14)}}


def github(monkeypatch, *runs):
    """Fake `gh`: one dict of job -> conclusion per test run on the commit."""
    def run(*cmd):
        if cmd[2] == "list":
            out = [{"databaseId": i} for i in range(len(runs))]
        else:
            out = {"jobs": [{"name": n, "conclusion": c} for n, c in runs[int(cmd[3])].items()]}
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")
    monkeypatch.setattr(check, "run", run)


def test_green_tests_pass_and_macos_does_not_count(monkeypatch):
    github(monkeypatch, GREEN)
    assert check.tests_green("c" * 40) is None


def test_one_green_run_is_enough_while_another_still_runs(monkeypatch):
    github(monkeypatch, {**GREEN, "lint": ""}, GREEN)
    assert check.tests_green("c" * 40) is None


@pytest.mark.parametrize("runs", [
    [],
    [{**GREEN, "pytest (3.12)": "failure"}],
    [{**GREEN, "pytest (3.12)": ""}],
    [{**GREEN, "pytest (3.12)": "skipped"}],
    [{"lint": "success"}],                          # someone took the test jobs out
    [{**GREEN, "pytest (3.12)": "cancelled"}, {**GREEN, "pytest (3.13)": "failure"}],
])
def test_anything_less_than_green_is_refused(monkeypatch, runs):
    github(monkeypatch, *runs)
    assert "not green" in check.tests_green("c" * 40)


def test_no_answer_from_github_is_a_no(monkeypatch):
    monkeypatch.setattr(check, "run", lambda *c: types.SimpleNamespace(
        returncode=1, stdout="", stderr="HTTP 403"))
    assert "HTTP 403" in check.tests_green("c" * 40)


@pytest.mark.parametrize("file,old,new", [
    ("vibatchium/__init__.py", '"1.2.3"', '"1.2.4"'),
    (".claude-plugin/plugin.json", "1.2.3", "1.2.2"),
    ("server.json", '"packages": [{"version": "1.2.3"', '"packages": [{"version": "1.2.2"'),
    ("CHANGELOG.md", "## [1.2.3] — 2026-01-02", "## [1.2.3]"),      # no date yet
])
def test_a_version_left_behind_is_seen(tmp_path, file, old, new):
    files = {"vibatchium/__init__.py": '__version__ = "1.2.3"\n',
             ".claude-plugin/plugin.json": '{"version": "1.2.3"}',
             "server.json": '{"version": "1.2.3", "packages": [{"version": "1.2.3"}]}',
             "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.3] — 2026-01-02\n\n- x\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    assert set(check.versions(tmp_path).values()) == {"1.2.3"}
    assert old in files[file]
    (tmp_path / file).write_text(files[file].replace(old, new))
    assert len(set(check.versions(tmp_path).values())) > 1


def test_section_stops_at_the_next_version():
    text = "# Log\n\n## [Unreleased]\n\n## [1.2.3] — 2026-01-02\n\nnew\n\n### fix\n\n## [1.2.2] — x\nold\n"
    assert check.section(text, "1.2.3") == "new\n\n### fix"
    assert check.section(text, "1.2.2") == "old"
    assert check.section(text, "Unreleased") == check.section(text, "9.9.9") == ""


def test_release_refuses_an_old_version_and_leftover_entries(monkeypatch, tmp_path):
    (tmp_path / "CHANGELOG.md").write_text("## [Unreleased]\n- x\n## [1.2.3] — 2026-01-02\n- y\n")
    answers = {"rev-parse": "c" * 40, "status": "", "tag": "v1.2.3 v1.10.0 v0.9.0-rc1"}
    monkeypatch.setattr(check, "REPO", tmp_path)
    monkeypatch.setattr(check, "versions", lambda: {"vibatchium/__init__.py": "1.2.3"})
    monkeypatch.setattr(check, "tests_green", lambda commit: None)
    monkeypatch.setattr(check, "run", lambda *c: types.SimpleNamespace(stdout=answers[c[1]]))
    bad = check.release("1.2.3")
    assert ["Unreleased" in b for b in bad] == [True, False] and "isn't newer than 1.10.0" in bad[1]


@pytest.mark.parametrize("files,size", [
    (["README.md", "tests/test_x.py"], "none"),
    (["README.md", "vibatchium/daemon/elements.py"], "one reviewer"),
    (["README.md", "vibatchium/proxy.py"], "risky"),
    ([".github/workflows/publish.yml"], "risky"),
    (["vibatchium/daemon/server.py"], "risky"),
])
def test_review_size_follows_the_files(files, size):
    assert check.review(files).startswith(size)


def test_every_risky_file_still_exists():
    """A renamed file would silently lose its review."""
    assert [f for f in check.RISKY if not (SCRIPT.parent.parent / f).is_file()] == []

#!/usr/bin/env python3
"""The checks every change and every release goes through, the same here and on GitHub.

    python scripts/check.py                   # lint, versions, changelog, skill text (seconds)
    python scripts/check.py --release 0.23.0  # may this commit go out as 0.23.0? (needs `gh`)
    python scripts/check.py --notes 0.23.0    # that version's changelog, for the release page

The tests are not run here: they start Chrome and take long. GitHub runs them on every pull
request, and `--release` refuses a commit on which they aren't green.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GITHUB = "trueoriginlabs/vibatchium"
JOBS = {"lint", "pytest (3.11)", "pytest (3.12)", "pytest (3.13)", "pytest (3.14)"}
# How much review a change needs, by the files it touches. See CONTRIBUTING.md.
# AGENTS.md and the skill are not harmless: agents do what they say.
HARMLESS = re.compile(r"^(tests|docs|assets|bench)/|^(README|CHANGELOG|CONTRIBUTING)\.md$")
RISKY = (
    ".github/workflows/publish.yml", ".github/workflows/publish-mcp.yml",
    ".github/workflows/test.yml", "scripts/check.py", "pyproject.toml", "vibatchium/goals/allowlist.py",
    *(f"vibatchium/{name}.py" for name in (
        "secrets", "login", "proxy", "fetch", "fspolicy", "client", "updates", "caps", "rest",
        "mcp_server", "setup_cmd", "browser_binary")),
    *(f"vibatchium/daemon/{name}.py" for name in (
        "secret_guard", "driver_guard", "file_guard", "server", "paths", "backends", "browser")),
)


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)


def number(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"not a version like 0.23.0: {version!r}")
    return tuple(int(n) for n in version.split("."))


def versions(repo: Path = REPO) -> dict[str, str]:
    """Every place that names the version. The first one is what gets built."""
    init = (repo / "vibatchium/__init__.py").read_text()
    server = json.loads((repo / "server.json").read_text())
    released = re.search(r"^## \[(\d[^\]]*)\] — \d{4}-\d\d-\d\d$",
                         (repo / "CHANGELOG.md").read_text(), re.M)
    return {
        "vibatchium/__init__.py": re.search(r'^__version__ = "([^"]+)"', init, re.M)[1],
        "plugin.json": json.loads((repo / ".claude-plugin/plugin.json").read_text())["version"],
        "server.json": server["version"],
        "server.json, package": server["packages"][0]["version"],
        "CHANGELOG.md, newest dated section": released[1] if released else "none",
    }


def section(changelog: str, name: str) -> str:
    """The text below `## [name]`, up to the next version."""
    found = re.search(rf"^## \[{re.escape(name)}\][^\n]*\n(.*?)(?=^## \[|\Z)", changelog, re.M | re.S)
    return found[1].strip() if found else ""


def basic() -> list[str]:
    bad = []
    lint = run(sys.executable, "-m", "ruff", "check", "vibatchium/", "tests/", "scripts/")
    if lint.returncode:
        bad.append("lint:\n" + lint.stdout + lint.stderr)
    skill = run(sys.executable, "scripts/sync_skill.py", "--check")
    if skill.returncode:
        bad.append("skill text:\n" + skill.stderr)
    found = versions()
    if len(set(found.values())) > 1:
        bad.append("versions differ:\n" + "\n".join(f"  {v}  {k}" for k, v in found.items()))
    return bad


def review(files: list[str], deleted: list[str] = ()) -> str:
    if risky := [f for f in files if f in RISKY]:
        return ("risky: a test that fails without the change, and up to three reviewers ("
                + ", ".join(risky) + ")")
    if gone := [f for f in deleted if f.startswith("tests/")]:
        return "one reviewer who didn't write it (deleted: " + ", ".join(gone) + ")"
    if all(HARMLESS.search(f) for f in files):
        return "none, the checks are enough"
    return "one reviewer who didn't write it"


def tests_green(commit: str) -> str | None:
    """None if one run of the tests on this very commit passed, else what is wrong."""
    listed = run("gh", "run", "list", "-R", GITHUB, "--workflow", "tests", "--commit", commit,
                 "--json", "databaseId")
    if listed.returncode:
        return "can't ask GitHub about the tests: " + listed.stderr.strip()
    seen = []
    for one in json.loads(listed.stdout):
        view = run("gh", "run", "view", str(one["databaseId"]), "-R", GITHUB, "--json", "jobs")
        if view.returncode:
            return "can't ask GitHub about the tests: " + view.stderr.strip()
        found = {j["name"]: j["conclusion"] or "running" for j in json.loads(view.stdout)["jobs"]}
        jobs = {name: found.get(name, "missing") for name in sorted(JOBS)}
        if set(jobs.values()) == {"success"}:
            return None
        seen.append(", ".join(f"{name}: {how}" for name, how in jobs.items()))
    return f"tests are not green on {commit[:7]}: " + (" | ".join(seen) or "no run")


def release(version: str) -> list[str]:
    bad = []
    commit = run("git", "rev-parse", "HEAD").stdout.strip()
    if run("git", "status", "--porcelain").stdout.strip():
        bad.append("there are unsaved changes")
    if versions()["vibatchium/__init__.py"] != version:
        bad.append(f"the code is {versions()['vibatchium/__init__.py']}, not {version}")
    changelog = (REPO / "CHANGELOG.md").read_text()
    if not section(changelog, version):
        bad.append(f"no changelog for {version}")
    if section(changelog, "Unreleased"):
        bad.append("the changelog still has entries under [Unreleased]")
    tags = [t[1:] for t in run("git", "tag", "--list", "v*").stdout.split()
            if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
    if version in tags:     # fine only in the release job, which runs on that very tag
        if run("git", "rev-list", "-n1", f"v{version}").stdout.strip() != commit:
            bad.append(f"v{version} already exists on another commit")
        tags.remove(version)
    if not tags:
        bad.append("no earlier tags here: fetch them first")
    else:
        a, b, c = max(map(number, tags))
        if number(version) not in {(a, b, c + 1), (a, b + 1, 0), (a + 1, 0, 0)}:
            bad.append(f"{version} doesn't follow {a}.{b}.{c}")
    if problem := tests_green(commit):
        bad.append(problem)
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--release", metavar="VERSION")
    ap.add_argument("--notes", metavar="VERSION")
    args = ap.parse_args(argv)
    if args.notes:
        text = section((REPO / "CHANGELOG.md").read_text(), args.notes)
        print(text or f"no changelog for {args.notes}", file=sys.stdout if text else sys.stderr)
        return 0 if text else 1
    bad = basic()
    if args.release:
        number(args.release)
        bad += release(args.release)
    for problem in bad:
        print("✗", problem, file=sys.stderr)
    if not bad:
        print("✓ all checks passed")
        diff = ("git", "diff", "--no-renames", "--name-only", "origin/master...HEAD")
        changed = run(*diff).stdout.split()
        if changed and not args.release:
            print("review:", review(changed, run(*diff, "--diff-filter=D").stdout.split()))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

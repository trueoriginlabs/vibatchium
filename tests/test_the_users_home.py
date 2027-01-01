"""Whoever runs `pytest` keeps their own vibatchium: its logins, its sessions, and which one is active."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_a_test_run_does_not_touch_the_users_home(tmp_path):
    """Two runs at once, of tests that make and delete profiles with fixed names."""
    home = tmp_path / "home"
    for name, text in {"active-session": "mine", "active-profile": "mine", "profiles/mine/Cookies": "a login",
                       "profiles/vibatchium_test_prof/Cookies": "another"}.items():
        file = home / ".config/vibatchium" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def all_of_it():
        return {str(p.relative_to(home)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in home.rglob("*")}
    before = all_of_it()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "VIBATCHIUM_", "PYTEST"))}
    runs = [subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                              "tests/test_observe_profile.py", "-k", "lifecycle"], cwd=ROOT, text=True,
                             env={**env, "HOME": str(home), "PYTHONPATH": str(ROOT)},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(2)]
    for run in runs:
        said = run.communicate(timeout=100)[0]
        assert run.returncode == 0 and " passed" in said, said[-2000:]
    assert all_of_it() == before

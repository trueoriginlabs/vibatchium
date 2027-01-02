"""An update replaces vb's files while a daemon goes on running. What that one loads only now is new, and finds the old
modules in its memory: a new name that is imported from one of those ends every start of a browser."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from tests.local_site import Site
from vibatchium.sdk import IsolatedDaemon

REPO = Path(__file__).resolve().parent.parent
OLD = "723dcc7"        # 0.27.0. By its number: a clone without tags has it too


def older(folder: Path) -> None:
    """The files of 0.27.0."""
    old = subprocess.run(["git", "-C", str(REPO), "archive", OLD, "vibatchium"], capture_output=True)
    if old.returncode:
        pytest.skip("this clone goes back less far than 0.27.0")
    tarfile.open(fileobj=io.BytesIO(old.stdout)).extractall(folder, filter="data")


def update(folder: Path) -> None:
    shutil.rmtree(folder / "vibatchium")
    shutil.copytree(REPO / "vibatchium", folder / "vibatchium", ignore=shutil.ignore_patterns("__pycache__"))


def test_late_loaded_files_do_without_the_names_that_are_new():
    """Those that `paths` and `gone` have got since 0.27."""
    subprocess.run([sys.executable, "-c", """
from vibatchium.daemon import paths
from vibatchium import gone
for module, names in (paths, "HOME_CACHE_DIR answers missing_runtime_dir"), (gone, "CLI_NAMES NODRIVER"):
    for name in names.split():
        delattr(module, name)
import vibatchium.login, vibatchium.sdk, vibatchium.cli
"""], check=True, timeout=60, env={**os.environ, "PYTHONPATH": str(REPO)})


def _chromes(home) -> list[str]:
    return [p.name for p in Path("/proc").iterdir() if p.name.isdigit() and _has(p, os.fsencode(f"--user-data-dir={home}"))]


def _has(process: Path, word: bytes) -> bool:
    try:
        return word in (process / "cmdline").read_bytes()
    except OSError:
        return False


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="the browsers are counted in /proc")
def test_an_older_daemon_goes_on_with_the_new_files_under_it(tmp_path):
    older(tmp_path)
    site = Site({"/": "<title>t</title><p>hello page</p>"})
    try:
        with IsolatedDaemon(extra_env={"PYTHONPATH": str(tmp_path), "VIBATCHIUM_PLUGINS": "0"}) as vb:
            assert vb.call("status")["version"] == "0.27.0"
            update(tmp_path)
            vb.call("session_new", {"name": "s"})
            vb.call("start", {"_session": "s"})
            vb.call("go", {"url": site.url + "/", "_session": "s"})
            assert vb.call("extract", {"_session": "s"})["markdown"] == "hello page"
            assert vb.call("explore", {"url": site.url + "/"})["text"].strip() == "hello page"
            assert _chromes(vb.home)
            vb.call("session_close", {"name": "s"})
            assert _chromes(vb.home) == []
    finally:
        site.close()

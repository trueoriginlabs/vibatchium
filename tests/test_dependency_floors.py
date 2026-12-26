"""pip may not choose a version of an optional dependency that has known security holes.

uv.lock pins fixed versions, but a `pip install` never reads it: only the ranges in
pyproject.toml decide there, and they are written twice, in the extra and in `all`.
"""
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement  # comes with pytest

EXTRAS = tomllib.loads(
    (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
)["project"]["optional-dependencies"]


@pytest.mark.parametrize("extra", ["annotate", "all"])
@pytest.mark.parametrize("version, allowed", [("12.3.0", False), ("13.0.0", True)])
def test_pillow_with_known_holes_is_not_allowed(extra, version, allowed):
    assert _allows(extra, "pillow", version) is allowed


@pytest.mark.parametrize("extra", ["liveview", "all"])
@pytest.mark.parametrize("version, allowed", [("3.14.3", False), ("3.14.4", True)])
def test_aiohttp_with_known_holes_is_not_allowed(extra, version, allowed):
    assert _allows(extra, "aiohttp", version) is allowed


def _allows(extra: str, name: str, version: str) -> bool:
    found = [r for r in map(Requirement, EXTRAS[extra]) if r.name == name]
    assert len(found) == 1, f"{name} should be in [{extra}] once"
    return found[0].specifier.contains(version)

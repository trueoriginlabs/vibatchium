"""0.9.0 — stealth drift tripwire.

The landscape lesson was "CI-gate the stealth so a silent Patchright change
can't re-arm the Runtime.enable leak without failing the build." The behavioral
posture itself (navigator.webdriver, chrome.runtime shape, de-Headless'd UA,
--no-sandbox, file perms) is already pinned by `test_wave7_stealth_gate.py`, and
`publish.yml` now runs that suite as a release gate.

This file adds the missing piece: a **version drift tripwire**. Patchright's
Runtime.enable patch is the whole product's stealth foundation, and the dep
floats within a range — `uv lock --upgrade` or a fresh `pip install` can bump it
with zero symptom. Pinning a vetted (major, minor) set here means any bump trips
this test ON PURPOSE, forcing a human to re-run the full stealth suite against
the new Patchright and add it to the allowlist — so a regressed posture can't
ship silently.

(A bespoke JS Runtime.enable getter-trap probe was prototyped and removed: it
could not be positively verified to fire in CI — i.e. it risked passing
vacuously — and a green gate that can't detect the thing it guards is worse than
no gate. See CONTRIBUTING.md.)
"""
from __future__ import annotations

import pytest

# (major, minor) Patchright releases whose stealth posture has been verified
# against test_wave7_stealth_gate.py. Bump deliberately after re-running that
# suite — NOT implicitly via a lockfile refresh. Only what pyproject.toml allows.
#
# (1, 66) added 2026-12-30 against patchright 1.66.1 and Chrome 159: this gate,
# the wave7 posture suite, the full suite, and `vb fingerprint` headless and
# headed next to 1.61.2.
_VETTED_PATCHRIGHT = {(1, 66)}


def test_patchright_version_is_vetted():
    """Fail when the installed Patchright minor isn't vetted, so a silent bump
    forces a re-vet of the stealth suite instead of shipping unverified."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        ver = version("patchright")
    except PackageNotFoundError:
        pytest.skip("patchright not installed")
    parts = ver.split(".")
    try:
        mm = (int(parts[0]), int(parts[1]))
    except (IndexError, ValueError):
        pytest.fail(f"unparseable patchright version {ver!r}")
    assert mm in _VETTED_PATCHRIGHT, (
        f"patchright {ver} (minor {mm}) is NOT vetted for stealth. Re-run "
        f"`pytest tests/test_wave7_stealth_gate.py` against it, then add {mm} to "
        f"_VETTED_PATCHRIGHT here."
    )

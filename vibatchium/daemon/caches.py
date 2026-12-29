"""The caches of a profile that nobody has used for a while.

They are most of what profiles take on disk, and Chrome builds each of them again. Logins, storage and
settings are elsewhere. A profile in use keeps its caches: `SessionRegistry.in_use` says which are."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path

log = logging.getLogger("vibatchium.caches")

IDLE_S = 14 * 86400.0
_DAY = 86400.0
FOLDERS = ("ChromeCache", "component_crx_cache", "extensions_crx_cache", "WasmTtsEngine", "CertificateRevocation",
           "OnDeviceHeadSuggestModel", "ActorSafetyLists", "hyphen-data", "ZxcvbnData", "GrShaderCache",
           "GraphiteDawnCache", "ShaderCache",
           *(f"Default/{d}" for d in ("Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache")))
# Chrome writes one of these each time it runs. The date of the folder itself says less: others write there too.
_WRITTEN_IN_USE = ("Local State", "Default/Preferences", "Default/Cookies", "Default/Network/Cookies", "Default/History")
_ASIDE = ".vb-caches-"


def dir_size(p: Path) -> int:
    """Total size of a directory tree (follows no symlinks). 0 if missing."""
    total = 0
    try:
        for root, _dirs, files in os.walk(p):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def _is_folder(path: Path) -> bool:
    """A folder itself, not a link to one."""
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _unused(profile: Path, idle_s: float) -> bool:
    """Nobody has used it for so long. False too if nothing shows when it was used."""
    dates = []
    for name in _WRITTEN_IN_USE:
        with contextlib.suppress(OSError):
            dates.append((profile / name).lstat().st_mtime)
    return bool(dates) and time.time() - max(dates) >= idle_s


def _to_clear(profile: Path) -> list[Path]:
    if not _is_folder(profile):
        return []
    found = [profile / f for f in FOLDERS if not f.startswith("Default/") or _is_folder(profile / "Default")]
    found += profile.glob(_ASIDE + "*")         # a daemon that ended while it deleted
    return [p for p in found if _is_folder(p)]


def _size(profile: Path) -> int:
    return sum(map(dir_size, _to_clear(profile)))


def find(profiles_dir: Path, idle_s: float) -> dict[str, int]:
    """The unused profiles that have caches, and how many bytes these are."""
    try:
        profiles = sorted(profiles_dir.iterdir())
    except OSError:
        return {}
    sizes = {p.name: _size(p) for p in profiles if _unused(p, idle_s)}
    return {name: size for name, size in sizes.items() if size}


def _put_aside(profile: Path):
    """Take the caches away from Chrome at once, and give what deletes them. That can take long, and a
    Chrome that starts meanwhile finds no half of a cache."""
    # The dates stay as they were: `clean` and `session prune` see by them how long nobody was here.
    dates = [(p, p.lstat()) for p in (profile, profile / "Default") if _is_folder(p)]
    token, aside = secrets.token_hex(4), []
    for i, folder in enumerate(_to_clear(profile)):
        was = folder.lstat()
        try:
            aside.append(folder.rename(profile / f"{_ASIDE}{token}-{i}"))
        except OSError as exc:
            log.warning("cache %s stays: %s", folder, exc)
            continue
        if folder.name == "ChromeCache":        # to `clean`, it shows that no older cache is in use
            with contextlib.suppress(OSError):
                folder.mkdir(mode=0o700)
                os.utime(folder, ns=(was.st_atime_ns, was.st_mtime_ns))

    def delete() -> int:
        for folder in aside:
            shutil.rmtree(folder, ignore_errors=True)
        for path, was in dates:
            with contextlib.suppress(OSError):
                os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
        return _size(profile)
    return delete


async def in_thread(fn, *args):
    """`asyncio.to_thread`, but the end of the daemon doesn't wait for it."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def tell(result, error) -> None:
        if not done.done():
            done.set_exception(error) if error else done.set_result(result)

    def run() -> None:
        result = error = None
        try:
            result = fn(*args)
        except Exception as exc:  # noqa: BLE001 — for the one who waits
            error = exc
        with contextlib.suppress(RuntimeError):         # the loop is closed
            loop.call_soon_threadsafe(tell, result, error)
    threading.Thread(target=run, daemon=True).start()
    return await done


async def clear(registry, profiles_dir: Path, *, idle_s: float = IDLE_S, keep=(), apply: bool = True) -> dict[str, int]:
    """Delete the caches of the unused profiles, or only say which. The caller must not hold the
    registry's lock: nobody waits meanwhile."""
    cleared = {}
    for name, size in (await in_thread(find, profiles_dir, idle_s)).items():
        profile = profiles_dir / name
        if name in keep:
            continue
        async with registry.mutate_lock:        # so that none of vb's sessions starts there just now
            if registry.in_use(profile) or not _unused(profile, idle_s):
                continue
            delete = _put_aside(profile) if apply else None
        cleared[name] = max(0, size - await in_thread(delete)) if delete else size
    return cleared


def due(stamp: Path) -> bool:
    """Has nobody done it for a day? Then it is done now, whatever comes of it."""
    try:
        with contextlib.suppress(FileNotFoundError):
            if 0 <= time.time() - stamp.stat().st_mtime < _DAY:
                return False
        stamp.touch(mode=0o600)
        os.utime(stamp)
        return True
    except OSError:
        return False

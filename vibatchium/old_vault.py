"""Read the vault file that vb up to 0.22 kept passwords in. Read only: nothing here writes
or deletes it. Used by `vb secret show`, and goes away with it in a later version.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

VAULT_PATH = Path(os.environ.get("VIBATCHIUM_VAULT_PATH")
                  or Path.home() / ".config" / "vibatchium" / "secrets.enc")


class VaultUnreadable(RuntimeError):
    """The message is safe to show: it holds no key and no stored value."""


def _key() -> bytes:
    raw = os.environ.get("VIBATCHIUM_SECRETS_KEY")
    if not raw:
        try:
            import keyring
            raw = keyring.get_password("vibatchium", "secrets-key")
        except ImportError:
            raise VaultUnreadable(_MISSING) from None
        except Exception as exc:  # noqa: BLE001 — a locked or absent keyring
            raise VaultUnreadable(f"the system keyring did not answer "
                                  f"({type(exc).__name__})") from None
    if not raw:
        raise VaultUnreadable("no key found: neither in the system keyring nor in "
                              "VIBATCHIUM_SECRETS_KEY")
    try:
        return base64.b64decode(raw)
    except ValueError:
        raise VaultUnreadable("the vault key is not valid base64") from None


_MISSING = ("reading the vault needs two packages: install `vibatchium[secrets]` into the "
            "environment vb runs from")


def read() -> dict[str, dict[str, str]]:
    """{site: {name: value}}, or VaultUnreadable."""
    if not VAULT_PATH.exists():
        raise VaultUnreadable(f"there is no vault file at {VAULT_PATH}")
    try:
        from nacl.secret import SecretBox
    except ImportError:
        raise VaultUnreadable(_MISSING) from None
    key = _key()
    try:
        return json.loads(SecretBox(key).decrypt(VAULT_PATH.read_bytes()))["sites"]
    except Exception:  # noqa: BLE001 — its text could quote what it was reading
        raise VaultUnreadable(f"{VAULT_PATH} could not be read with this key") from None

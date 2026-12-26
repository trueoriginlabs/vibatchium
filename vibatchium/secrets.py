"""Only for a server that was started before an update to 0.23.0. Remove in 0.24.0.

The MCP server and `vb serve --caps` of 0.19.4 to 0.22 import this name on every call, after
the update from the new files on disk. Without it, each tool of an open agent session would
fail until that session is restarted.
"""
from __future__ import annotations

from .gone import refusal


def agent_surface_violation(cmd: str, args: dict | None) -> str | None:
    return refusal(cmd, args)

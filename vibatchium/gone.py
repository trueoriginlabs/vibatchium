"""Commands that were removed, and the one line they answer with.

Every surface asks here (daemon, CLI, MCP, REST), so an old script or agent gets the
same answer everywhere instead of "unknown command".
"""
from __future__ import annotations

_SIGN_IN = ("The vault and one-time codes were removed in 0.23.0. Sign in by hand once with "
            "`vb login NAME --url URL`; the profile stays signed in.")
_GOALS = ("Goals were removed in 0.23.0. Drive the session with the normal commands. "
          "The old goals.db was left where it is.")

GONE: dict[str, str] = {
    **dict.fromkeys(("secret_init", "secret_set", "secret_list", "secret_delete",
                     "secret_totp", "wait_email_code"), _SIGN_IN),
    **dict.fromkeys((f"goal_{verb}" for verb in (
        "new", "list", "show", "events", "next", "step", "ask", "answer", "done", "fail",
        "pause", "resume", "cancel", "spawn", "tree", "artifacts")), _GOALS),
}
USE_SECRET = "Nothing was filled. " + _SIGN_IN


def refusal(cmd: str, args: dict | None) -> str | None:
    """Why this call can't be passed on to a daemon, or None. The daemon may be an older one
    that still runs and has the vault."""
    if cmd in GONE:
        return GONE[cmd]
    if cmd == "fill" and args and (args.get("use_secret") or args.get("allow_cross_origin")):
        return USE_SECRET
    return None


# Capability buckets that held only removed commands. A `--caps` written into an agent's
# config long ago must not stop its MCP server from starting.
GONE_BUCKETS = frozenset({"secrets", "goals"})

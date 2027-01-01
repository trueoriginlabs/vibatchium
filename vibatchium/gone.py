"""Commands that were removed, and the one line they answer with. At the end: the ones that go next.

Every surface asks here (daemon, CLI, MCP, REST), so an old script or agent gets the
same answer everywhere instead of "unknown command".
"""
from __future__ import annotations

_SIGN_IN = ("The vault and one-time codes were removed in 0.23.0. Sign in by hand once with "
            "`vb login NAME --url URL`; the profile stays signed in.")
_GOALS = ("Goals were removed in 0.23.0. Drive the session with the normal commands. "
          "The old goals.db was left where it is.")

_VISION = ("The vision commands were removed in 0.28.0. Take `vb screenshot -o page.png`, find the place in the picture "
           "and click it with `vb mouse click X Y`; then `vb type :focus TEXT` types there. After `vb start --scale 2`, "
           "divide X and Y by 2.")

GONE: dict[str, str] = {
    **dict.fromkeys(("secret_init", "secret_set", "secret_list", "secret_delete",
                     "secret_totp", "wait_email_code"), _SIGN_IN),
    **dict.fromkeys((f"goal_{verb}" for verb in (
        "new", "list", "show", "events", "next", "step", "ask", "answer", "done", "fail",
        "pause", "resume", "cancel", "spawn", "tree", "artifacts")), _GOALS),
    "research": "`vb research` was removed in 0.28.0. Use `vb read URL`, or `vb explore URL -o DIR` with a folder for "
                "each page. If a page has text that reads like instructions to an agent, the first line of the file says "
                "so. To have that text marked, as `research` did, run `vb start` and then `vb safety set wrap` first. Its profiles "
                "are still there: `vb session delete research-1`, and so on.",
    "act": "`vb act` was removed in 0.28.0. Name the element: `vb click \"@role:button[name=Sign up]\"`, "
           "`vb fill \"@role:textbox[name=Email]\" TEXT` or `vb select \"@label:State\" --label Texas`. `vb map` lists "
           "what there is. For cookie banners there is `vb dismiss-banners --prefer accept`.",
    "observe": "`vb observe` was removed in 0.28.0. `vb map` lists what can be clicked and filled in, with a ref for "
               "each, as in `vb click @e3`.",
    "observe_clear_cache": "`vb observe-clear-cache` was removed in 0.28.0. It cleared what `observe` had kept, and that "
                           "is gone too: nothing reads the file any more.",
    **dict.fromkeys(("vision_click", "vision_find", "vision_type", "vision_stats", "vision_clear_cache",
                     "vision_budget"), _VISION),
    **dict.fromkeys(("eval_handle", "handle_eval", "handle_list", "handle_dispose", "handle_dispose_all"),
                    "JavaScript handles were removed in 0.28.0. Do it in one `vb eval`: an expression can find an element "
                    "and use it, as in `vb eval \"document.querySelectorAll('p').length\"`."),
    **dict.fromkeys(("skill_list", "skill_show", "skill_write", "skill_rm", "skill_import"),
                    "Skill notes per site were removed in 0.28.0. Keep them where your agent keeps its own instructions. "
                    "Your notes are still there, as Markdown files in ~/.config/vibatchium/skills."),
    **dict.fromkeys(("profile_list", "profile_new", "profile_use", "profile_delete"),
                    "The `profile` commands were removed in 0.28.0. `vb session list`, `vb session new NAME`, "
                    "`vb session use NAME` and `vb session delete NAME` do the same. Your profiles are still there."),
}
USE_SECRET = "Nothing was filled. " + _SIGN_IN
NODRIVER = ("Nothing was started. The nodriver backend was removed in 0.28.0. Start without `--backend`, or with "
            "\"patchright\": in vb's own measurements both backends scored the same.")

# What a removed command was called on the command line, and its name in GONE. For a group, its first word is
# enough; an entry with the second word as well comes first.
CLI_NAMES: dict[str, str] = {
    "goal": "goal_new",
    "wait-email-code": "wait_email_code",
    "research": "research",
    "act": "act",
    "observe": "observe",
    "observe-clear-cache": "observe_clear_cache",
    "vision-click": "vision_click",
    "vision-find": "vision_find",
    "vision-type": "vision_type",
    "vision": "vision_stats",
    "handle": "eval_handle",
    "skill": "skill_list",
    "profile": "profile_list",
}


def cli_refusal(name: str, args: tuple[str, ...] = ()) -> str:
    """What the removed command line `vb name args` answers."""
    for known in (" ".join((name, *args[:1])), name):
        if known in CLI_NAMES:
            return GONE[CLI_NAMES[known]]
    raise KeyError(name)


def refusal(cmd: str, args: dict | None) -> str | None:
    """Why this call can't be passed on to a daemon, or None. The daemon may be an older one
    that still runs and has the vault."""
    if cmd in GONE:
        return GONE[cmd]
    if cmd == "fill" and args and (args.get("use_secret") or args.get("allow_cross_origin")):
        return USE_SECRET
    if cmd == "start" and args and args.get("backend") == "nodriver":
        return NODRIVER
    return None


# Capability buckets that held only removed commands. A `--caps` written into an agent's
# config long ago must not stop its MCP server from starting.
GONE_BUCKETS = frozenset({"secrets", "goals", "skills"})


# ─── what the next version removes ──────────────────────────────────────────

GOING_IN = "0.30.0"
# What goes, by a short name: one line with the version, what to use instead, and where to object:
# https://github.com/trueoriginlabs/vibatchium/issues
GOING: dict[str, str] = {}
_GOING_COMMANDS: dict[str, str] = {}        # a command's name in the daemon -> the short name


def going(cmd: str) -> str | None:
    """The key in GOING of this command, or None."""
    return _GOING_COMMANDS.get(cmd)

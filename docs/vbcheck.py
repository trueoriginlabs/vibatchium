#!/usr/bin/env python3
"""Which copies of vibatchium are on this machine, do they have the hole, were they used,
and is their code still as it was installed?

Only reads files. Starts nothing it finds, sends nothing, and prints no passwords, cookies,
commands or web addresses. Run it with:  python3 -I vbcheck.py      (about a minute)
"""
import base64
import csv
import glob
import hashlib
import json
import os
import re
import subprocess
import time

HOME = os.path.expanduser("~")
SKIP = "node_modules .cache Caches .git .trash .Trash __pycache__ profiles".split()
# "vb fetch", "vb --session x search", "/path/to/vibatchium fetch", "$VB fetch"
CALL = re.compile(r"""(?:(?<![\w.-])(?:vb|vibatchium)|\$\{?VB\}?)["'\\]*(?:\s+--?[\w-]+(?:[ =][^\s|;&]+)?)*\s+(?:fetch|search)\b""")


def start(*cmd):
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="ignore",
                            env={**os.environ, "LC_ALL": "C"})       # grep is about ten times faster this way


def read(path):
    try:
        with open(path, errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def short(path):
    return path.replace(HOME, "~")


def version(info, name):
    """Version from the folder name, or from the source if the package was installed from a checkout."""
    found = re.search(rf"/{name}-([^/]+)\.dist-info$", info)[1]
    checkout = re.search(r'"url":\s*"file://([^"]+)"', read(f"{info}/direct_url.json"))
    source = checkout and re.search(r'__version__\s*=\s*"([^"]+)"', read(f"{checkout[1]}/{name}/__init__.py"))
    return f"{source[1]} (checkout in {short(checkout[1])})" if source else found


def has_hole(v):
    """curl_cffi 0.17.0 was the first release without it."""
    major, minor = (int(n) for n in v.split(".")[:2])
    return (major, minor) < (0, 17) or v.startswith(("0.17.0a", "0.17.0b"))


def odd_code(site):
    """Files that differ from the checksum noted when they were installed, and code that no package claims."""
    claimed, odd = set(), []
    for record in glob.glob(f"{glob.escape(site)}/*.dist-info/RECORD"):
        for row in csv.reader(read(record).splitlines()):
            if not row:
                continue
            path = os.path.normpath(os.path.join(site, row[0]))
            claimed.add(path)
            if len(row) > 1 and row[1].startswith("sha256=") and os.path.isfile(path):
                with open(path, "rb") as f:
                    digest = base64.urlsafe_b64encode(hashlib.sha256(f.read()).digest()).decode().rstrip("=")
                if digest != row[1][7:]:
                    odd.append(("changed since it was installed", path))
    for folder, _, files in os.walk(site):
        for f in files:
            path = os.path.join(folder, f)
            # uv and virtualenv put these two into every environment
            if f.endswith((".py", ".so", ".pth")) and path not in claimed and not f.startswith("_virtualenv."):
                odd.append(("belongs to no package", path))
    return odd


def used(line):
    """True if this log line is an agent running vb fetch or vb search (not just talking about it)."""
    try:
        o = json.loads(line)
    except ValueError:
        return False
    calls = []
    message, payload = o.get("message"), o.get("payload")
    if isinstance(message, dict) and isinstance(message.get("content"), list):           # Claude Code
        calls = [(c.get("name", ""), (c.get("input") or {}).get("command", ""))
                 for c in message["content"] if isinstance(c, dict) and c.get("type") == "tool_use"]
    elif isinstance(payload, dict) and str(payload.get("type")).endswith("_call"):       # Codex
        calls = [(payload.get("name", ""), str(payload.get("arguments") or payload.get("input") or payload.get("action")))]
    return any(re.search(r"vibatchium__(fetch|search)$", str(n)) or CALL.search(str(c)) for n, c in calls)


# The slow parts, side by side.
roots = [d for d in (HOME, "/opt", "/usr/local", "/usr/lib/python3", "/Library/Frameworks") if os.path.isdir(d)]
prune = [w for name in SKIP for w in ("-o", "-name", name)][1:]
walk = start("find", *roots, "-xdev", "-maxdepth", "11", "(", *prune, ")", "-prune", "-o", "-type", "d", "(",
             "-name", "vibatchium-*.dist-info", "-o", "-name", "curl_cffi-*.dist-info", ")", "-print")
CALLS = r'"name":"mcp__[a-z_]*vibatchium__(fetch|search)"|"(command|cmd|input)(\\)*":.*(vb|VB|vibatchium)[^|;&]* (fetch|search)'
logs = {name: start("grep", "-rhE", "--include=*.jsonl", CALLS, folder)
        for name, folder in (("Claude Code", f"{HOME}/.claude/projects"), ("Codex", f"{HOME}/.codex/sessions"))
        if os.path.isdir(folder)}

print("1. COPIES")
places = {}
for info in walk.communicate()[0].splitlines():
    places.setdefault(os.path.dirname(info), []).append(info)
holes = 0
for site, infos in sorted(places.items()):
    vb = [version(i, "vibatchium") for i in infos if "/vibatchium-" in i]
    lib = [i for i in infos if "/curl_cffi-" in i]
    print(f"   {short(site)}\n      vibatchium: {vb[0] if vb else 'not here'}")
    if not lib:
        print("      curl_cffi: not here, so vb fetch and vb search could not run")
    for i in lib:
        v = version(i, "curl_cffi")
        holes += has_hole(v)
        print(f"      curl_cffi: {v}, installed {day(os.path.getmtime(i))}: {'HAS THE HOLE' if has_hole(v) else 'fixed'}")
print(f"   => {holes} place(s) with the hole")

print("2. RUNNING PROGRAMS THAT STILL HOLD A REPLACED COPY")
if os.path.isdir("/proc/self"):
    old = [maps.split("/")[2] for maps in glob.glob("/proc/[0-9]*/maps") if re.search(r"curl_cffi.*\(deleted\)", read(maps))]
    print(f"   => {len(old)}" + (f": process {', '.join(old)}" if old else ""))
else:
    print("   => can't tell on this system")

print("3. WAS vb fetch OR vb search USED? (counts only)")
for name, grep in logs.items():
    days = [m[1] for m in (re.search(r'"timestamp":\s*"(\d{4}-\d\d-\d\d)', line) for line in grep.stdout if used(line)) if m]
    print(f"   {name}: {len(days)} calls" + (f", {min(days)} to {max(days)} (UTC)" if days else ""))
for f in (".bash_history", ".zsh_history", ".local/share/fish/fish_history"):
    if os.path.isfile(f"{HOME}/{f}"):
        print(f"   {f}: {sum(1 for line in read(f'{HOME}/{f}').splitlines() if CALL.search(line))} commands")
failed = [line[:10] for f in glob.glob(f"{os.environ.get('XDG_STATE_HOME') or HOME + '/.local/state'}/vibatchium/daemon*.log*")
          for line in read(f).splitlines() if re.match(r"\d{4}-.*\b(fetch|search) failed", line)]
print(f"   vb's own log: {len(failed)} failed calls" + (f", {min(failed)} to {max(failed)} (local time)" if failed else ""))

print("4. SAVED PROXIES WITH A PASSWORD")
names = [f.split("/")[-2] for f in glob.glob(f"{HOME}/.config/vibatchium/profiles/*/proxy.json") if re.search(r'://[^/"\s]*@', read(f))]
print(f"   => {len(names)} session(s)" + (f": {', '.join(sorted(names))}" if names else ""))

print("5. CODE IN THE PLACES ABOVE THAT ISN'T AS IT WAS INSTALLED")
odd = [(what, path) for site, infos in sorted(places.items()) if any(os.path.exists(f"{i}/RECORD") for i in infos)
       for what, path in odd_code(site)]
print(f"   => {len(odd)}" + "".join(f"\n      {what}: {short(path)}" for what, path in odd[:40]) + ("\n      ..." if len(odd) > 40 else ""))

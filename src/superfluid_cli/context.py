"""Facts about the environment a step ran in: git state, boot ID, paths."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from typing import Dict, Optional

_boot_id_cache: Optional[str] = None


def _git(args, cwd: str) -> Optional[str]:
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"  # never take the index lock just to look
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def git_context(cwd: str) -> Dict[str, str]:
    """Git HEAD and a hash of `git status --porcelain`. Empty outside git."""
    status = _git(["status", "--porcelain"], cwd)
    if status is None:
        return {}
    ctx = {"git_status_hash": hashlib.sha256(status.encode("utf-8")).hexdigest()[:12]}
    head = _git(["rev-parse", "HEAD"], cwd)
    if head:
        ctx["git_head"] = head.strip()
    return ctx


def git_branch(cwd: str) -> Optional[str]:
    out = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    return out.strip() if out else None


def boot_id() -> str:
    """An identifier that changes every time the machine restarts."""
    global _boot_id_cache
    if _boot_id_cache is not None:
        return _boot_id_cache
    value = ""
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            value = f.read().strip()
    except OSError:
        try:
            out = subprocess.run(
                ["sysctl", "-n", "kern.boottime"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).stdout.decode("utf-8", "replace")
            # "{ sec = 1765370000, usec = 123456 } Wed Dec 10 ..."
            m = re.search(r"sec\s*=\s*(\d+),\s*usec\s*=\s*(\d+)", out)
            value = f"{m.group(1)}.{m.group(2)}" if m else out.strip()
        except (OSError, subprocess.SubprocessError):
            value = ""
    _boot_id_cache = value
    return value


def pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def same_dir(a: str, b: str) -> bool:
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return a == b


def short_path(path: str) -> str:
    """Show a path with the home folder as ~."""
    home = os.path.expanduser("~")
    if home and home != "/":
        for h in {home, os.path.realpath(home)}:
            if path == h:
                return "~"
            if path.startswith(h.rstrip("/") + "/"):
                return "~" + path[len(h.rstrip("/")):]
    return path


# ---------------------------------------------------------------------------
# Shell history, for `sfl last`.


def history_files() -> list:
    """$HISTFILE if set, else ~/.zsh_history and ~/.bash_history, newest first."""
    candidates = []
    env = os.environ.get("HISTFILE")
    if env:
        candidates.append(os.path.expanduser(env))
    home = os.path.expanduser("~")
    candidates += [os.path.join(os.environ.get("ZDOTDIR", home), ".zsh_history"),
                   os.path.join(home, ".bash_history")]
    seen, found = set(), []
    for path in candidates:
        if path not in seen and os.path.isfile(path):
            seen.add(path)
            found.append(path)
    if not env:
        found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return found


def _unmetafy(data: bytes) -> bytes:
    """zsh stores some bytes as 0x83 followed by the byte XOR 32."""
    if b"\x83" not in data:
        return data
    out = bytearray()
    it = iter(data)
    for b in it:
        if b == 0x83:
            nxt = next(it, None)
            if nxt is not None:
                out.append(nxt ^ 32)
        else:
            out.append(b)
    return bytes(out)


_ZSH_EXT = re.compile(r"^: \d+:\d+;")


def read_history(path: str, limit_bytes: int = 256 * 1024) -> list:
    """Commands from a zsh or bash history file, oldest first."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit_bytes))
            data = f.read()
    except OSError:
        return []
    if "zsh" in os.path.basename(path) or data.startswith(b": "):
        data = _unmetafy(data)
    text = data.decode("utf-8", "replace")
    raw_lines = text.split("\n")
    if size > limit_bytes:
        raw_lines = raw_lines[1:]  # first line may be cut
    commands, current = [], None
    for line in raw_lines:
        if current is not None:
            current += "\n" + line
        else:
            if line.startswith("#") and line[1:].strip().isdigit():
                continue  # bash HISTTIMEFORMAT timestamps
            current = _ZSH_EXT.sub("", line)
        if current.endswith("\\") and not current.endswith("\\\\"):
            current = current[:-1]  # zsh continues multi-line commands with a backslash
            continue
        if current.strip():
            commands.append(current.strip())
        current = None
    return commands


def last_command(skip_prefixes=("sfl", "superfluid")) -> tuple:
    """(command, history file) for the newest command that isn't Superfluid itself."""
    for path in history_files():
        for cmd in reversed(read_history(path)):
            first = cmd.split(None, 1)[0] if cmd.split() else ""
            if os.path.basename(first) in skip_prefixes:
                continue
            return cmd, path
    return None, None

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

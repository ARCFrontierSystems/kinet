"""Protected files and check steps: the guard against weakening tests.

`kinet run --protect GLOB` names files (tests, test config) that repairs must
not change. Kinet fingerprints every matching file (SHA-256 of its content)
when the run starts and after each step, and compares before any resume.

`kinet run -c CMD` marks a step as a check (a test, lint or typecheck). A
repair that weakens a check step (removes, edits, skips or unmarks it, or
marks it done without running it) needs a person's approval.

Both approvals can only be given at an interactive terminal: never through
--json, --events, --yes, a detached run or the MCP server. This is a guard
rail and an audit trail, not a security boundary: anything running as the
same user can still edit files or Kinet's state directly.

Nothing here ever writes into the user's project; files are only read.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from typing import Any, Dict, List, Optional, Sequence

# Folders skipped while looking for protected files, unless a pattern names them.
SKIP_DIRS = (".git", "node_modules")
MAX_FILES = 50_000

# Commands that look like checks (tests, lint, type checks). A heuristic, used
# only to suggest -c; nothing is marked automatically.
_CHECK_RE = re.compile(
    r"""(?x)
    \b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|tests|lint|typecheck|type-check|check)\b
    | \bnpx\s+(?:jest|vitest|eslint|tsc|mocha|playwright\s+test)\b
    | (?:^|[\s;&|(])(?:jest|vitest|mocha|eslint|rspec|phpunit|pytest|tox|nox|mypy|pyright|ctest)\b
    | \bpython3?\s+-m\s+(?:pytest|unittest|mypy|tox)\b
    | \bruff\s+check\b | \bflake8\b | \bpylint\b
    | \btsc\b[^&|;]*--noEmit
    | \bgo\s+(?:test|vet)\b
    | \bcargo\s+(?:test|clippy|check)\b
    | \bmake\s+(?:test|tests|check|lint)\b
    | \bmvn\w*\s+(?:test|verify)\b | \bgradlew?\s+(?:test|check)\b
    | \b(?:dotnet|swift)\s+test\b
    | \bbundle\s+exec\s+(?:rspec|rake\s+test)\b | \brake\s+test\b
    | \bmix\s+test\b
    """
)

# Config files that change what a check checks, by tool. Suggested for
# --protect when a check step uses that tool and the file exists.
_CONFIG_FILES = [
    (re.compile(r"\b(?:npm|pnpm|yarn|bun|npx|jest|vitest|mocha|eslint|playwright)\b"),
     ["package.json", "jest.config.*", "vitest.config.*", ".mocharc*", "playwright.config.*",
      ".eslintrc*", "eslint.config.*", "tsconfig.json"]),
    (re.compile(r"\btsc\b"), ["tsconfig.json", "tsconfig.*.json"]),
    (re.compile(r"\b(?:pytest|tox|nox|unittest|mypy|pyright|ruff|flake8|pylint)\b"),
     ["pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "noxfile.py", "conftest.py", "mypy.ini",
      "ruff.toml", ".flake8", ".pylintrc", "pyrightconfig.json"]),
    (re.compile(r"\bcargo\b"), ["Cargo.toml"]),
    (re.compile(r"\bgo\s"), ["go.mod"]),
    (re.compile(r"\bmake\b"), ["Makefile", "GNUmakefile"]),
    (re.compile(r"\b(?:mvn\w*)\b"), ["pom.xml"]),
    (re.compile(r"\bgradlew?\b"), ["build.gradle", "build.gradle.kts"]),
    (re.compile(r"\b(?:rspec|rake)\b"), [".rspec", "Rakefile"]),
]
_TEST_DIRS = ("tests", "test", "__tests__", "spec")


def looks_like_check(cmd: str) -> bool:
    return bool(_CHECK_RE.search(cmd))


# ---------------------------------------------------------------------------
# Patterns


def validate(pattern: str) -> Optional[str]:
    """Why a --protect pattern can't be used, or None if it's fine."""
    p = pattern.strip()
    if not p:
        return "it is empty"
    if p.startswith("/") or p.startswith("~"):
        return "it must be relative to the workflow's folder"
    if ".." in p.replace("\\", "/").split("/"):
        return "it may not leave the workflow's folder ('..')"
    return None


def _normalize(pattern: str) -> str:
    p = pattern.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/") or p


def _glob_regex(pattern: str) -> "re.Pattern[str]":
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1:j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out))


class Matcher:
    """Gitignore-like matching relative to the workflow's folder.

    A pattern without a slash (`*.test.ts`, `tests`) matches a file or folder
    name at any depth; one with a slash (`tests/**`, `src/*.py`) is anchored
    to the folder. Matching a folder protects everything inside it.
    """

    def __init__(self, patterns: Sequence[str]):
        self.patterns = [_normalize(p) for p in patterns if p.strip()]
        self._parts = []
        for p in self.patterns:
            if "/" in p:
                self._parts.append(("path", _glob_regex(p)))
            else:
                self._parts.append(("name", p))

    def __bool__(self) -> bool:
        return bool(self.patterns)

    def _one(self, rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        for kind, pat in self._parts:
            if kind == "name":
                if fnmatch.fnmatchcase(name, pat):  # type: ignore[arg-type]
                    return True
            elif pat.fullmatch(rel):  # type: ignore[union-attr]
                return True
        return False

    def matches(self, rel: str) -> bool:
        parts = rel.split("/")
        for i in range(len(parts), 0, -1):
            if self._one("/".join(parts[:i])):
                return True
        return False

    def names_dir(self, name: str) -> bool:
        return any(name in p for p in self.patterns)


# ---------------------------------------------------------------------------
# Fingerprints


def _hash_file(path: str) -> str:
    if os.path.islink(path):
        try:
            return "link:" + os.readlink(path)
        except OSError as e:
            return f"unreadable:{e.errno}"
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError as e:
        return f"unreadable:{e.errno}"
    return h.hexdigest()


def matching_files(root: str, patterns: Sequence[str], limit: Optional[int] = None) -> List[str]:
    """Relative paths (with /) of files under `root` that match, sorted."""
    m = Matcher(patterns)
    if not m or not os.path.isdir(root):
        return []
    found: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = sorted(d for d in dirnames
                             if d not in SKIP_DIRS or m.names_dir(d))
        # A symlinked folder is not walked into; treat it like a file (its target is fingerprinted).
        for d in list(dirnames):
            if os.path.islink(os.path.join(dirpath, d)):
                dirnames.remove(d)
                filenames.append(d)
        for name in filenames:
            rel = rel_dir + name
            if m.matches(rel):
                found.append(rel)
                if limit is not None and len(found) > limit:
                    return sorted(found)
    return sorted(found)


def snapshot(root: str, patterns: Sequence[str]) -> Dict[str, str]:
    """{relative path: content hash} for every protected file."""
    return {rel: _hash_file(os.path.join(root, rel)) for rel in matching_files(root, patterns)}


def diff(old: Optional[Dict[str, str]], new: Dict[str, str]) -> Dict[str, List[str]]:
    old = old or {}
    return {
        "changed": sorted(p for p in new if p in old and new[p] != old[p]),
        "added": sorted(p for p in new if p not in old),
        "deleted": sorted(p for p in old if p not in new),
    }


def any_change(d: Dict[str, List[str]]) -> bool:
    return any(d.get(k) for k in ("changed", "added", "deleted"))


def change_lines(d: Dict[str, List[str]], indent: str = "    ", limit: int = 20) -> List[str]:
    items = ([("changed", p) for p in d.get("changed", [])] + [("added", p) for p in d.get("added", [])]
             + [("deleted", p) for p in d.get("deleted", [])])
    out = [f"{indent}{what:<8} {path}" for what, path in items[:limit]]
    if len(items) > limit:
        out.append(f"{indent}... and {len(items) - limit} more")
    return out


def count(d: Dict[str, List[str]]) -> int:
    return sum(len(d.get(k, [])) for k in ("changed", "added", "deleted"))


# ---------------------------------------------------------------------------
# Check steps


def weakenings(before: List[Dict[str, Any]], after: List[Any]) -> List[Dict[str, Any]]:
    """How an edit weakened check steps. `before` holds step dicts, `after` Step objects.

    A check step is weakened when it is removed, loses its check mark, gets a
    different command, becomes skipped, or becomes done without running.
    Steps are matched by their stable `sid`.
    """
    now = {s.sid: s for s in after if s.sid}
    out: List[Dict[str, Any]] = []
    for b in before:
        if not b.get("check"):
            continue
        sid = b.get("sid")
        a = now.get(sid) if sid else None
        base = {"step": b.get("n"), "cmd": b.get("cmd")}
        if a is None:
            out.append(dict(base, what="removed"))
            continue
        base["step"] = a.n
        if not a.check:
            out.append(dict(base, what="unmarked"))
        if a.cmd != b.get("cmd"):
            out.append(dict(base, what="replaced", to=a.cmd))
        if a.status == "skipped" and b.get("status") != "skipped":
            out.append(dict(base, what="skipped"))
        if a.status == "done" and b.get("status") != "done":
            out.append(dict(base, what="marked done without running"))
    return out


def weakening_text(w: Dict[str, Any]) -> str:
    what = w["what"]
    if what == "replaced":
        return f"step {w['step']} replaced ('{w['cmd']}' -> '{w['to']}')"
    return f"step {w['step']} {what} ('{w['cmd']}')"


def suggest_config(root: str, check_cmds: List[str], patterns: Sequence[str]) -> List[str]:
    """Existing config and test folders that checks depend on but nothing protects."""
    m = Matcher(patterns)
    wanted: List[str] = []
    for cmd in check_cmds:
        for tool, globs in _CONFIG_FILES:
            if tool.search(cmd):
                for g in globs:
                    if g not in wanted:
                        wanted.append(g)
    out: List[str] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for g in wanted:
        for name in names:
            if fnmatch.fnmatchcase(name, g) and os.path.isfile(os.path.join(root, name)) \
                    and not m.matches(name) and name not in out:
                out.append(name)
    if check_cmds:
        for d in _TEST_DIRS:
            if os.path.isdir(os.path.join(root, d)) and not m.matches(d + "/x") and d + "/**" not in out:
                out.append(d + "/**")
    return out


# ---------------------------------------------------------------------------
# What happened, for summaries, status, log, explain and --json


def relevant(wf: Any) -> bool:
    """Whether to show the guard line at all (only for workflows that use it)."""
    return bool(wf.protect or wf.audit or any(s.check for s in wf.steps))


def _approver(entry: Dict[str, Any]) -> str:
    return "approved in terminal" if entry.get("approved") == "terminal" else "not approved"


def audit_text(entry: Dict[str, Any]) -> str:
    if entry.get("kind") == "protected_files_changed":
        n = count(entry.get("files") or {})
        by = f" by step {entry['step']}" if entry.get("step") else ""
        what = f"{n} protected file{'s' if n != 1 else ''} changed{by}"
    else:
        what = weakening_text(entry)
    text = f"{what} ({_approver(entry)}"
    return text + (", later undone)" if entry.get("undone") else ")")


def summary(wf: Any) -> Dict[str, Any]:
    """The guard section of --json output, plus the one plain line people see."""
    active = [e for e in wf.audit if not e.get("undone")]
    undone = [e for e in wf.audit if e.get("undone")]
    if active:
        line = "Checks weakened: " + "; ".join(audit_text(e) for e in active)
    else:
        line = "Checks weakened: none"
    if undone:
        line += f"  ({len(undone)} approved change{'s' if len(undone) != 1 else ''} later undone)"
    return {
        "check_steps": [s.n for s in wf.steps if s.check],
        "protect": list(wf.protect),
        "protected_files": len(wf.protected or {}),
        "repairs": [dict(e, text=audit_text(e)) for e in wf.audit],
        "weakened": [audit_text(e) for e in active],
        "summary": line,
    }

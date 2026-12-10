"""Split a command string into steps.

Only `&&` at the top level separates steps. Anything that the shell would
treat as a different kind of separator (`||`, `;`, `&`, a line break, ...) is
refused rather than guessed at, so a step never runs with a meaning the user
did not intend. Each step is later run whole with `/bin/sh -c`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

SECRET_NAME_RE = re.compile(r"TOKEN|KEY|SECRET|PASSWORD|PASS|AUTH|CREDENTIAL", re.IGNORECASE)
NAME_ASSIGN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")

_WHAT = {
    "'||'": "'||' at top level",
    "';'": "';' at top level",
    "'&'": "a single '&' at top level",
    "'|&'": "'|&' at top level",
    "'$('": "'$(' (command substitution) at top level",
    "'`'": "'`' (command substitution) at top level",
    "'<<'": "'<<' (here-document) at top level",
    "'('": "'(' (subshell) at top level",
    "')'": "')' at top level",
    "a line break": "a line break at top level",
}


class ParseError(Exception):
    """A command string Superfluid will not split.

    `found` names the construct (e.g. "'||'"), `message` is a full sentence,
    and `segments` is a best-effort split on `&&` used to suggest `-s` steps
    (None when no useful suggestion exists).
    """

    def __init__(self, found: str, message: str, segments: Optional[List[str]] = None):
        super().__init__(message)
        self.found = found
        self.message = message
        self.segments = segments


class _Unclosed(Exception):
    def __init__(self, what: str):
        self.what = what


def is_secret_name(name: str) -> bool:
    """True if an environment variable name looks like it holds a secret."""
    return bool(SECRET_NAME_RE.search(name))


# ---------------------------------------------------------------------------
# Low-level skipping helpers. Each takes the index of an opening character and
# returns the index just past its matching close, or raises _Unclosed.


def _skip_single(text: str, i: int) -> int:
    j = text.find("'", i + 1)
    if j < 0:
        raise _Unclosed("an unclosed ' quote")
    return j + 1


def _skip_backtick(text: str, i: int) -> int:
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "`":
            return j + 1
        j += 1
    raise _Unclosed("an unclosed '`'")


def _skip_dollar(text: str, i: int) -> int:
    """text[i] == '$'. Skip $(...), $((...)) or ${...}; otherwise one char."""
    if text.startswith("$(", i):
        return _skip_group(text, i + 1, "(", ")", "an unclosed '$('")
    if text.startswith("${", i):
        return _skip_group(text, i + 1, "{", "}", "an unclosed '${'")
    return i + 1


def _skip_double(text: str, i: int) -> int:
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
        elif c == '"':
            return j + 1
        elif c == "`":
            j = _skip_backtick(text, j)
        elif c == "$":
            j = _skip_dollar(text, j)
        else:
            j += 1
    raise _Unclosed('an unclosed " quote')


def _skip_group(text: str, i: int, open_c: str, close_c: str, what: str) -> int:
    """text[i] == open_c. Quote-aware and nesting-aware."""
    depth = 0
    j = i
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            j = _skip_single(text, j)
            continue
        if c == '"':
            j = _skip_double(text, j)
            continue
        if c == "`":
            j = _skip_backtick(text, j)
            continue
        if c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise _Unclosed(what)


# ---------------------------------------------------------------------------


@dataclass
class _Scan:
    segments: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    unclosed: Optional[str] = None


_WORD_BREAKS = set(" \t\r\n&|;()<>")


def _scan(text: str) -> _Scan:
    """Walk the string once, splitting on top-level `&&` and noting problems."""
    out = _Scan()
    n = len(text)
    i = 0
    start = 0
    word_start = True
    try:
        while i < n:
            c = text[i]
            if c == "\\":
                i += 2
                word_start = False
                continue
            if c == "'":
                i = _skip_single(text, i)
                word_start = False
                continue
            if c == '"':
                i = _skip_double(text, i)
                word_start = False
                continue
            if c == "`":
                out.problems.append("'`'")
                i = _skip_backtick(text, i)
                word_start = False
                continue
            if c == "$":
                if text.startswith("$((", i):
                    i = _skip_group(text, i + 1, "(", ")", "an unclosed '$(('")
                elif text.startswith("$(", i):
                    out.problems.append("'$('")
                    i = _skip_dollar(text, i)
                else:
                    i = _skip_dollar(text, i)
                word_start = False
                continue
            if c == "#" and word_start:
                # A comment runs to the end of the line; it belongs to this step.
                nl = text.find("\n", i)
                i = n if nl < 0 else nl
                continue
            if c == "&":
                if text.startswith("&&", i):
                    out.segments.append(text[start:i])
                    i += 2
                    start = i
                elif i > 0 and text[i - 1] in "<>":
                    i += 1  # redirect such as 2>&1 or <&3
                else:
                    out.problems.append("'&'")
                    i += 1
                word_start = True
                continue
            if c == "|":
                if text.startswith("||", i):
                    out.problems.append("'||'")
                    i += 2
                elif text.startswith("|&", i):
                    out.problems.append("'|&'")
                    i += 2
                else:
                    i += 1  # a pipe inside one step is fine
                word_start = True
                continue
            if c == ";":
                out.problems.append("';'")
                i += 1
                word_start = True
                continue
            if c in "\n\r":
                out.problems.append("a line break")
                i += 1
                word_start = True
                continue
            if c == "<" and text.startswith("<<", i):
                out.problems.append("'<<'")
                i += 3 if text.startswith("<<<", i) else 2
                word_start = True
                continue
            if c == "(":
                out.problems.append("'('")
                i = _skip_group(text, i, "(", ")", "an unclosed '('")
                word_start = True
                continue
            if c == ")":
                out.problems.append("')'")
                i += 1
                word_start = True
                continue
            word_start = c in _WORD_BREAKS
            i += 1
        out.segments.append(text[start:])
    except _Unclosed as u:
        out.unclosed = u.what
    return out


def split_steps(text: str) -> List[str]:
    """Split one command string into steps on top-level `&&`.

    Raises ParseError for unsupported syntax or empty steps.
    """
    scan = _scan(text)
    if scan.unclosed:
        raise ParseError(scan.unclosed, f"found {scan.unclosed}.", None)
    segments = [s.strip() for s in scan.segments]
    if scan.problems:
        found = scan.problems[0]
        suggestion = [s for s in segments if s] or None
        raise ParseError(found, f"found {_WHAT.get(found, found)}.", suggestion)
    if any(not s for s in segments):
        raise ParseError("an empty step", "found an empty step (nothing between '&&'s, or nothing at all).", None)
    return segments


# ---------------------------------------------------------------------------
# Built-in steps: `cd <path>` and `export NAME=value ...`


@dataclass
class Builtin:
    kind: str  # "cd" or "export"
    names: List[str] = field(default_factory=list)  # for export


def _simple_words(cmd: str) -> Optional[List[str]]:
    """Split on unquoted whitespace, keeping quotes in the words.

    Returns None if the command contains any shell operator, redirect,
    comment or command substitution: such a step is not a plain built-in.
    """
    words: List[str] = []
    cur_start: Optional[int] = None
    i = 0
    n = len(cmd)
    try:
        while i < n:
            c = cmd[i]
            if c in " \t":
                if cur_start is not None:
                    words.append(cmd[cur_start:i])
                    cur_start = None
                i += 1
                continue
            if c in "&|;<>()`\n\r":
                return None
            if c == "#" and cur_start is None:
                return None
            if cur_start is None:
                cur_start = i
            if c == "\\":
                i += 2
            elif c == "'":
                i = _skip_single(cmd, i)
            elif c == '"':
                j = _skip_double(cmd, i)
                if "$(" in cmd[i:j] or "`" in cmd[i:j]:
                    return None
                i = j
            elif c == "$":
                if cmd.startswith("$(", i) and not cmd.startswith("$((", i):
                    return None
                i = _skip_dollar(cmd, i)
            else:
                i += 1
    except _Unclosed:
        return None
    if cur_start is not None:
        words.append(cmd[cur_start:])
    return words


def builtin(cmd: str) -> Optional[Builtin]:
    """Recognize a step Superfluid handles itself, or return None."""
    words = _simple_words(cmd.strip())
    if not words:
        return None
    if words[0] == "cd" and len(words) == 2:
        return Builtin("cd")
    if words[0] == "export" and len(words) >= 2:
        names = []
        for w in words[1:]:
            m = NAME_ASSIGN_RE.match(w)
            if not m:
                return None
            names.append(m.group(1))
        return Builtin("export", names)
    return None


def redact_secret_exports(cmd: str) -> Tuple[str, List[str]]:
    """Rewrite `export API_TOKEN=abc` as `export API_TOKEN="$API_TOKEN"`.

    The rewritten step is what gets saved: it holds no secret, and when it
    runs again it takes the value from the environment instead. Returns the
    command unchanged (and no names) if it has no secret-looking assignment.
    """
    b = builtin(cmd)
    if b is None or b.kind != "export" or not any(is_secret_name(n) for n in b.names):
        return cmd, []
    words = _simple_words(cmd.strip()) or []
    out = [words[0]]
    secret: List[str] = []
    for w in words[1:]:
        name = NAME_ASSIGN_RE.match(w).group(1)  # type: ignore[union-attr]
        if is_secret_name(name):
            out.append(f'{name}="${name}"')
            secret.append(name)
        else:
            out.append(w)
    return " ".join(out), secret


# ---------------------------------------------------------------------------
# Side-effect heuristic. Before retrying or rerunning a step that matches,
# Superfluid asks first. This is a heuristic list, not a guarantee.

SIDE_EFFECT_PATTERNS = [
    (r"\bgit\s+push\b", "git push"),
    (r"\bnpm\s+publish\b", "npm publish"),
    (r"\bpip\s+upload\b", "pip upload"),
    (r"\btwine\s+upload\b", "twine upload"),
    (r"\bdocker\s+push\b", "docker push"),
    (r"\bkubectl\s+(apply|delete)\b", "kubectl apply/delete"),
    (r"\bterraform\s+(apply|destroy)\b", "terraform apply/destroy"),
    (r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*)\b", "rm -rf"),
    (r"\bcurl\b.*(-X\s*|--request[=\s]+)['\"]?(POST|PUT|DELETE|PATCH)\b", "curl -X POST/PUT/DELETE/PATCH"),
    (r"\bdeploy", "deploy"),
    (r"\brelease\b", "release"),
    (r"\bmigrate", "migrate"),
]
_SIDE_EFFECT_RES = [(re.compile(p, re.IGNORECASE), label) for p, label in SIDE_EFFECT_PATTERNS]


def side_effect_match(cmd: str) -> Optional[str]:
    """Name the risky pattern a command matches, or None."""
    for regex, label in _SIDE_EFFECT_RES:
        if regex.search(cmd):
            return label
    return None

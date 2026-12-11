"""Human terminal output.

Two colors with meaning (green = done, red = failed), amber for warnings,
gray for everything secondary. NO_COLOR is respected, and ASCII symbols are
used when the output encoding is not UTF-8. Every screen ends with a `Next:`
line naming the exact command to run.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import shlex
import shutil
import sys
from typing import Iterable, List, Optional, TextIO

from . import parser, runner, state
from .context import short_path
from .state import KinetError, Step, Workflow

UNICODE_SYMBOLS = {
    "done": "✓", "failed": "✗", "running": "●", "pending": "○",
    "stalled": "◌", "skipped": "↷", "interrupted": "✗",
}
ASCII_SYMBOLS = {
    "done": "ok", "failed": "x", "running": "*", "pending": "-",
    "stalled": "~", "skipped": ">", "interrupted": "x",
}
SYMBOL_COLOR = {"done": "32", "failed": "31", "interrupted": "31", "stalled": "33", "skipped": "90", "pending": "90"}
MAX_CMD_WIDTH = 44


class Style:
    def __init__(self, stream: Optional[TextIO] = None):
        stream = stream or sys.stdout
        try:
            tty = stream.isatty()
        except (AttributeError, ValueError):
            tty = False
        self.color = tty and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "").replace("_", "")
        self.unicode = encoding.startswith("utf8")

    def _paint(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color and text else text

    def green(self, t: str) -> str:
        return self._paint(t, "32")

    def red(self, t: str) -> str:
        return self._paint(t, "31")

    def amber(self, t: str) -> str:
        return self._paint(t, "33")

    def gray(self, t: str) -> str:
        return self._paint(t, "90")

    def bold(self, t: str) -> str:
        return self._paint(t, "1")

    def sym(self, status: str) -> str:
        table = UNICODE_SYMBOLS if self.unicode else ASCII_SYMBOLS
        s = table.get(status, "?")
        if not self.unicode:
            s = s.ljust(2)
        return self._paint(s, SYMBOL_COLOR.get(status, ""))

    @property
    def dot(self) -> str:
        return "·" if self.unicode else "-"

    @property
    def arrow(self) -> str:
        return "→" if self.unicode else "->"

    @property
    def redo(self) -> str:
        return "↻" if self.unicode else "~>"

    @property
    def undo_mark(self) -> str:
        return "↺" if self.unicode else "<~"

    @property
    def dash(self) -> str:
        return "–" if self.unicode else "-"

    def fail_mark(self) -> str:
        return self.red("✗" if self.unicode else "x")

    def warn_mark(self) -> str:
        return self.amber("!")


# ---------------------------------------------------------------------------
# Small formatters


def fmt_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    if seconds < 60:
        return f"{seconds:.1f}s"
    total = int(round(seconds))
    if total < 3600:
        return f"{total // 60}m {total % 60}s"
    return f"{total // 3600}h {(total % 3600) // 60}m"


def fmt_rough(seconds: float) -> str:
    """Rounded duration for estimates: 41s, 3m 12s, 1h 5m."""
    if seconds < 60:
        return f"{max(1, int(round(seconds)))}s"
    return fmt_duration(seconds)


def fmt_ranges(numbers: Iterable[int], dash: str = "–") -> str:
    """[1, 2, 3, 5] -> '1–3 and 5'."""
    nums = sorted(set(numbers))
    parts: List[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if i == j else f"{nums[i]}{dash}{nums[j]}")
        i = j + 1
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def steps_phrase(numbers: List[int], dash: str = "–") -> str:
    """'step 1' or 'steps 1–2'."""
    return ("step " if len(numbers) == 1 else "steps ") + fmt_ranges(numbers, dash)


def _local(iso: Optional[str]) -> Optional[_dt.datetime]:
    dt = state.parse_iso(iso)
    return dt.astimezone() if dt else None


def when_clock(iso: Optional[str]) -> str:
    """14:33 today; Dec 9 14:33 this year; 2024-12-09 14:33 otherwise."""
    dt = _local(iso)
    if not dt:
        return "?"
    now = _dt.datetime.now().astimezone()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if dt.year == now.year:
        return f"{dt:%b} {dt.day} {dt:%H:%M}"
    return dt.strftime("%Y-%m-%d %H:%M")


def when_relative(iso: Optional[str]) -> str:
    """14:33 today; yesterday; 3 days ago; Dec 3; 2024-12-03."""
    dt = _local(iso)
    if not dt:
        return "?"
    now = _dt.datetime.now().astimezone()
    days = (now.date() - dt.date()).days
    if days <= 0:
        return dt.strftime("%H:%M")
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    if dt.year == now.year:
        return f"{dt:%b} {dt.day}"
    return dt.strftime("%Y-%m-%d")


def one_line(cmd: str) -> str:
    return cmd.replace("\r", "").replace("\n", " ↵ ")


def _cmd_width(steps: List[Step]) -> int:
    return min(MAX_CMD_WIDTH, max((len(one_line(s.cmd)) for s in steps), default=0))


def _line(*parts: str) -> str:
    return "  ".join(p for p in parts if p != "").rstrip()


# ---------------------------------------------------------------------------
# Step lines


def step_right(style: Style, step: Step, live: bool = False) -> str:
    """The text after the command: duration, exit code, state notes."""
    st = step.status
    if st == "done":
        return fmt_duration(step.duration_s)
    if st == "failed":
        bits = [f"exit {step.exit}"] if step.exit is not None else []
        if step.note:
            bits.append(step.note)
        bits.append(fmt_duration(step.duration_s))
        return "  ".join(b for b in bits if b)
    if st == "interrupted":
        return style.amber(step.note or "interrupted")
    if st == "skipped":
        return style.gray("skipped")
    if st == "stalled":
        return style.amber(f"stalled {style.dot} {step.note}" if step.note else "stalled")
    if st == "running" and not live:
        now = _dt.datetime.now(_dt.timezone.utc)
        started = state.parse_iso(step.started_at)
        if not started:
            return "running"
        text = fmt_duration(max(0.0, (now - started).total_seconds()))
        last = state.parse_iso(step.last_output_at)
        if last is not None:
            quiet = (now - last).total_seconds()
            text += ", still printing" if quiet < 15 else f", quiet for {fmt_rough(quiet)}"
        return text
    return ""


class StepLines:
    """Formats `✓ 1/3  cmd   41.2s` lines with aligned columns."""

    def __init__(self, style: Style, wf: Workflow, numbered_of_total: bool = True):
        self.style = style
        self.total = len(wf.steps)
        self.of_total = numbered_of_total
        self.width = _cmd_width(wf.steps)
        self.label_width = len(f"{self.total}/{self.total}") if numbered_of_total else len(str(self.total))

    def line(self, step: Step, right: str = "", status: Optional[str] = None) -> str:
        label = f"{step.n}/{self.total}" if self.of_total else str(step.n)
        cmd = one_line(step.cmd)
        return _line(
            self.style.sym(status or step.status) + " " + label.ljust(self.label_width),
            cmd.ljust(self.width) if right else cmd,
            right,
        )


class HumanUI(runner.UI):
    """Live progress while steps run (mockups 1, 2, 4)."""

    def __init__(self, style: Style, wf: Workflow, out: Optional[TextIO] = None, terminal: bool = False):
        self.style = style
        self.out = out or sys.stdout
        self.lines = StepLines(style, wf)
        self.terminal = terminal  # step output shares our screen (pty mode)
        self.printed = False
        self.last_byte = b"\n"

    def _print(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def output(self, wf: Workflow, step: Step, chunk: bytes) -> None:
        if chunk:
            self.printed = True
            self.last_byte = chunk[-1:]

    def step_already(self, wf: Workflow, step: Step) -> None:
        if step.status == "skipped":
            self._print(self.lines.line(step, self.style.gray("skipped")))
        else:
            self._print(self.lines.line(step, self.style.gray(f"done earlier {self.style.dot} not rerun")))

    def step_start(self, wf: Workflow, step: Step) -> None:
        self.printed = False
        self.last_byte = b"\n"
        self._print(self.lines.line(step))

    def step_end(self, wf: Workflow, step: Step) -> None:
        if self.terminal and not self.printed and os.environ.get("TERM") != "dumb":
            self.out.write("\x1b[1A\r\x1b[K")  # nothing printed: replace the ● line
        self._print(self.lines.line(step, step_right(self.style, step, live=True)))
        for line in step_detail(self.style, step):
            self._print(line)

    def warning(self, code: str, message: str) -> None:
        if code == "stalled":
            return  # the stalled step's own lines say it better
        self._print(f"{self.style.warn_mark()} {message}")

    def retrying(self, wf: Workflow, step: Step, attempt: int, times: int, delay: float) -> None:
        wait = f" in {fmt_duration(delay)}" if delay else ""
        self._print(self.style.amber(self.style.redo) + f" step {step.n} failed; trying again{wait} "
                    f"(attempt {attempt} of {times})")


# ---------------------------------------------------------------------------
# Screens. Each returns a list of lines.


def step_detail(style: Style, step: Step) -> List[str]:
    """Lines under a finished step: the last error line, or the stall explanation."""
    tail = [x for x in (step.stderr_tail or "").split("\n") if x.strip()]
    if step.status == "stalled":
        if (step.note or "").startswith("timed out"):
            return []
        out = ["  It may be waiting for input. Last line printed:" if tail else
               "  It may be waiting for input. It printed nothing."]
        out += [f"    {tail[-1].strip()}"] if tail else []
        return out
    if step.status == "failed" and tail:
        return [style.gray("  " + fit_line(error_line(tail)))]
    return []


_ERROR_RE = re.compile(r"\b(?:error|Error|ERROR|ERR!|FAIL|FAILED|fatal|Fatal)\b|\w+Error\b|\w+Exception\b")


def error_line(lines: List[str]) -> str:
    """The line that best explains a failure: the first error-looking line
    (usually the root cause), else the last line printed."""
    for line in lines:
        if _ERROR_RE.search(line):
            return line.strip()
    return lines[-1].strip() if lines else ""


def fit_line(text: str, indent: int = 2) -> str:
    """Shorten text to fit the terminal width on one line."""
    width = max(40, shutil.get_terminal_size((100, 24)).columns - indent)
    ell = "…" if (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "").startswith("utf8") else "..."
    return text if len(text) <= width else text[: width - len(ell)] + ell


def detached_header(style: Style, wf: Workflow) -> List[str]:
    """Mockup 17."""
    d = style.dot
    n = len(wf.steps)
    lines = [f"{style.arrow} kinet  {n} step{'s' if n != 1 else ''} {d} detached {d} id {wf.id}"]
    width = len(str(n))
    for s in wf.steps:
        lines.append(style.gray(f"  {str(s.n).rjust(width)}  ") + one_line(s.cmd) + step_tags(style, s))
    lines += ["  Safe to close this terminal. Check in with: kinet status"]
    return lines


def run_header(style: Style, wf: Workflow) -> List[str]:
    """Mockup 1 header plus the parsed step list, so quoting mistakes show."""
    d = style.dot
    n = len(wf.steps)
    lines = [f"{style.arrow} kinet  {n} step{'s' if n != 1 else ''}  {d}  {short_path(wf.cwd)}  {d}  id {wf.id}"]
    width = len(str(n))
    for s in wf.steps:
        lines.append(style.gray(f"  {str(s.n).rjust(width)}  ") + one_line(s.cmd) + step_tags(style, s))
    lines.append("")
    return lines


def step_tags(style: Style, step: Step) -> str:
    tags = []
    if parser.builtin(step.cmd):
        tags.append("built-in")
    if step.once:
        tags.append("run once")
    if step.check:
        tags.append("check")
    return style.gray("  (" + ", ".join(tags) + ")") if tags else ""


def dry_run(style: Style, commands: List[str], cwd: str, once: Optional[List[bool]] = None,
            check: Optional[List[bool]] = None, protect_globs: Optional[List[str]] = None,
            protected_files: int = 0, suggestions: Optional[List[dict]] = None) -> List[str]:
    d = style.dot
    n = len(commands)
    once = once or [False] * n
    check = check or [False] * n
    lines = [f"{style.arrow} kinet  dry run  {d}  {n} step{'s' if n != 1 else ''}  {d}  {short_path(cwd)}", ""]
    width = len(str(n))
    for i, (c, o, k) in enumerate(zip(commands, once, check), 1):
        lines.append(f"  {str(i).rjust(width)}  {one_line(c)}" + step_tags(style, Step(n=i, cmd=c, once=o, check=k)))
    if protect_globs:
        lines += ["", protect_line(style, protect_globs, protected_files)]
    if suggestions:
        lines += [""] + warnings_lines(style, suggestions)
    lines += ["", "Nothing was run.", "Next: the same command without --dry-run"]
    return lines


def protect_line(style: Style, globs: List[str], count: int, indent: str = "  ") -> str:
    return style.gray(f"{indent}Protected: {', '.join(globs)}  ({count} file{'s' if count != 1 else ''} now)")


def protected_changed(style: Style, d: dict, globs: List[str], changes: Optional[List[str]] = None) -> List[str]:
    """Protected files changed since the last step finished, with a short diff."""
    from . import protect

    n = protect.count(d)
    return [
        f"{style.warn_mark()} {n} protected file{'s' if n != 1 else ''} changed since the last step finished "
        f"(--protect {' '.join(globs)}):",
    ] + protect.change_lines(d) + ([""] + [style.gray(x) if not x.strip().startswith(("+", "-")) else x
                                           for x in changes] + [""] if changes else []) + [
        "  Tests and their config are protected so a repair can't make a check pass by weakening it.",
    ]


def check_weakened(style: Style, found: List[dict], op: str) -> List[str]:
    from . import protect

    head = ("Abandoning this workflow would drop check steps that have not passed:" if op == "abandon"
            else f"This {op} would weaken a check step:")
    return [f"{style.warn_mark()} {head}"] + [
        f"    {protect.weakening_text(w)}" for w in found
    ] + ["  Check steps are protected so a repair can't make a failing check pass by removing it."]


def guard_lines(style: Style, wf: Workflow) -> List[str]:
    """The plain 'Checks weakened: ...' line, for workflows that use checks or --protect."""
    from . import protect

    if not protect.relevant(wf):
        return []
    line = protect.summary(wf)["summary"]
    return [style.amber(line) if wf.audit else style.gray(line)]


def continue_header(style: Style, wf: Workflow) -> List[str]:
    d = style.dot
    nxt = wf.resume_step()
    where = f"continuing at step {nxt.n} of {len(wf.steps)}" if nxt else "nothing left to run"
    return [f"{style.arrow} kinet  {where}  {d}  {short_path(wf.cwd)}  {d}  id {wf.id}", ""]


def warnings_lines(style: Style, warnings: List[dict]) -> List[str]:
    return [f"{style.warn_mark()} {w['message']}" for w in warnings]


def _next(cmd: str, id_hint: str = "") -> str:
    return f"Next: {cmd}{id_hint}"


def after_run(style: Style, wf: Workflow, outcome: runner.Outcome, id_hint: str = "",
              menu: bool = False) -> List[str]:
    """What to show once the runner stops (mockups 2 and 5)."""
    dash = style.dash
    lines: List[str] = []
    if wf.state == "finished":
        repairs = len(wf.edits)
        extra = f"  ({repairs} repair{'s' if repairs != 1 else ''})" if repairs else ""
        n = len(wf.steps)
        lines.append(style.green("✓" if style.unicode else "ok") + f" Finished {n} step{'s' if n != 1 else ''} "
                     f"in {fmt_duration(outcome.elapsed_s)}{extra}")
        if outcome.saved_steps and outcome.time_saved_s >= 0.5:
            their = "its last run time" if len(outcome.saved_steps) == 1 else "their last run times"
            lines.append(f"  About {fmt_rough(outcome.time_saved_s)} saved by not rerunning "
                         f"{steps_phrase(outcome.saved_steps, dash)} (based on {their}).")
        lines += ["  " + x for x in guard_lines(style, wf)]
        return lines

    if outcome.protected_step is not None:
        from . import protect

        changes = outcome.protected_changes or {}
        n = protect.count(changes)
        diff = protect.diff_lines(wf.cwd, state.copies_dir(wf.id), wf.protected, changes)
        return ["", f"{style.warn_mark()} Step {outcome.protected_step} was added or edited by a repair, and it "
                    f"changed {n} protected file{'s' if n != 1 else ''}:"] + protect.change_lines(changes) + (
            [""] + diff + [""] if diff else []) + [
            "  Stopped so a person can check this.",
            "",
            _next("kinet continue", id_hint) + style.gray("   (in a terminal: you will be asked to approve)"),
        ] + guard_lines(style, wf)

    if outcome.refused_step is not None:
        step = wf.steps[outcome.refused_step - 1]
        return [""] + once_refused(style, step, id_hint)

    stopped = wf.problem_step() or wf.resume_step()
    lines_steps = StepLines(style, wf)
    if stopped is not None:
        for s in wf.steps:
            if s.n > stopped.n and s.status == "pending":
                lines.append(lines_steps.line(s, style.gray("pending")))
    lines.append("")
    done_before = [s.n for s in wf.steps if s.status == "done" and stopped is not None and s.n < stopped.n]
    if done_before:
        is_are = "is" if len(done_before) == 1 else "are"
        saved_txt = f" {steps_phrase(done_before, dash).capitalize()} {is_are} saved and will not rerun."
    else:
        saved_txt = ""
    if outcome.paused:
        lines.append(f"Paused before step {stopped.n}.{saved_txt}" if stopped else "Paused.")
        lines.append(_next("kinet continue", id_hint))
    elif wf.state == "interrupted":
        where = f"at step {stopped.n}" if stopped else "between steps"
        lines.append(f"Interrupted {where}.{saved_txt}")
        lines.append(_next("kinet continue", id_hint))
    elif stopped is not None and stopped.status == "stalled":
        lines.append(f"Stopped step {stopped.n}.{saved_txt}")
        if menu:
            pass  # the key menu follows
        elif (stopped.note or "").startswith("timed out"):
            lines.append(_next(f"kinet retry --timeout <longer>{id_hint}") + style.gray("   or change it:  kinet fix"))
        else:
            lines.append(_next(f"kinet fix{id_hint}") + style.gray("   (add a non-interactive flag such as --yes)"))
    else:
        lines.append(f"Stopped at step {stopped.n}.{saved_txt}" if stopped else "Stopped.")
        if not menu:
            lines.append(_next("kinet continue", id_hint) + style.gray("   (after fixing the problem)"))
    if wf.audit:
        lines += guard_lines(style, wf)
    return lines


def status(style: Style, wf: Workflow, id_hint: str = "") -> List[str]:
    """Mockup 3."""
    d = style.dot
    head = [f"workflow {wf.id}", wf.state]
    nxt = wf.resume_step()
    if wf.state in ("running", "detached") and nxt is not None:
        head.append(f"step {nxt.n} of {len(wf.steps)}")
        started = state.parse_iso(wf.runner.get("started_at"))
        if started:
            head.append(fmt_rough((_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()))
    else:
        head += [short_path(wf.cwd), when_clock(wf.updated_at)]
    lines = warnings_lines(style, wf.warnings)
    lines.append(f"  {d}  ".join(head))
    lines.append("")
    sl = StepLines(style, wf, numbered_of_total=False)
    for s in wf.steps:
        right = step_right(style, s)
        if s.once:
            right = (right + "  " if right else "") + style.gray("run once")
        if s.check:
            right = (right + "  " if right else "") + style.gray("check")
        lines.append(sl.line(s, right))
        if s.status in ("failed", "interrupted") and s.stderr_tail:
            tail = [x for x in s.stderr_tail.split("\n") if x.strip()]
            if tail:
                lines.append(style.gray("  " + fit_line(error_line(tail))))
    lines.append("")
    guard = guard_lines(style, wf)
    if guard:
        if wf.protect:
            guard.insert(0, protect_line(style, wf.protect, len(wf.protected or {}), indent=""))
        lines += guard + [""]
    if wf.state in ("running", "detached"):
        lines.append(_next("kinet status", id_hint) + style.gray("   (it is still running; check again later)"))
    elif wf.state == "finished":
        lines.append("Next: nothing left to run. Start another with: kinet run '…'" if style.unicode
                     else "Next: nothing left to run. Start another with: kinet run '...'")
    elif wf.state == "abandoned":
        lines.append("Next: nothing; this workflow was abandoned. See others with: kinet history")
    else:
        lines.append(_next("kinet continue", id_hint))
    return lines


def history(style: Style, workflows: List[Workflow]) -> List[str]:
    """Mockup 9."""
    if not workflows:
        return ["No workflows yet.", "", "Next: kinet run 'npm install && npm test'"]
    rows = [("ID", "STATE", "STEPS", "DIR", "UPDATED")]
    for wf in workflows:
        rows.append((wf.id, wf.state, f"{wf.done_count()}/{len(wf.steps)}", short_path(wf.cwd),
                     when_relative(wf.updated_at)))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    lines = []
    for r in rows:
        lines.append("   ".join(r[i].ljust(widths[i]) for i in range(4)) + "   " + r[4])
    lines += ["", f"Next: kinet status --id {workflows[0].id}" + style.gray("   (details of one workflow)")]
    return lines


def nothing_waiting(style: Style, cwd: str, last_cmd: Optional[str] = None) -> List[str]:
    """Mockup 11."""
    lines = [
        f"No workflow waiting in {short_path(cwd)}.",
        "",
        "  Start one:      kinet run 'npm install && npm test'",
    ]
    if last_cmd:
        shown = one_line(last_cmd)
        shown = shown if len(shown) <= 40 else shown[:39] + ("…" if style.unicode else "~")
        lines.append(f"  Recover last:   kinet last      (last command: {shown})")
    lines.append("  Past runs:      kinet history")
    return lines


def parse_error(style: Style, err: parser.ParseError) -> List[str]:
    """Mockup 8."""
    lines = [f"{style.fail_mark()} Kinet can't split this safely: {err.message}"]
    if err.found == "an empty step":
        lines.append("  Check for a doubled or trailing '&&'.")
        return lines
    if err.segments is None:
        lines.append("  Check the quoting. Wrap the whole sequence in single quotes: kinet run '...'")
        return lines
    lines.append("  Supported between steps: &&")
    lines.append("  Or give each step separately:")
    lines.append("    kinet run " + " ".join(f"-s {shlex.quote(s)}" for s in err.segments))
    return lines


def error(style: Style, err: KinetError) -> List[str]:
    lines = [f"{style.fail_mark()} {err.message}"]
    if err.hint:
        lines += [f"  {h}" for h in err.hint.split("\n")]
    return lines


# ---------------------------------------------------------------------------
# Repairs (mockups 4, 6, 7, 19)

_WHAT_TWICE = (("publish", "publish"), ("push", "push"), ("deploy", "deploy"), ("release", "release"),
               ("upload", "upload"), ("migrate", "migrate"), ("apply", "apply changes"))


def _twice(cmd: str) -> str:
    low = cmd.lower()
    for word, verb in _WHAT_TWICE:
        if word in low:
            return f"could {verb} twice"
    return "could repeat what it already did"


def once_refused(style: Style, step: Step, id_hint: str = "") -> List[str]:
    """Mockup 19."""
    return [
        f"{style.fail_mark()} Step {step.n} is run-once and has already started:",
        f"    {one_line(step.cmd)}",
        f"  Running it again {_twice(step.cmd)}. To override: kinet rerun {step.n} --force-once{id_hint}",
        "",
        f"Next: kinet skip {step.n}{id_hint}" + style.gray("   (if it already did its work)"),
    ]


def side_effect_warning(style: Style, steps: List[Step], verb: str) -> List[str]:
    """Mockup 7, without the question (the caller asks)."""
    if len(steps) == 1:
        head = f"Step {steps[0].n} looks like it may change something outside this machine:"
        tail = "Running it again could repeat that change."
    else:
        head = (f"{steps_phrase([s.n for s in steps], style.dash).capitalize()} look like they may change "
                f"something outside this machine:")
        tail = "Running them again could repeat those changes."
    return [f"{style.warn_mark()} {head}"] + [f"    {one_line(s.cmd)}" for s in steps] + [f"  {tail}"]


def stale_warning(style: Style, steps: List[int], head_changed: bool, id_hint: str = "",
                  countdown: bool = True) -> List[str]:
    """Mockup 6."""
    what = "The git commit changed" if head_changed else "Files changed"
    why = "git HEAD differs" if head_changed else "git status differs"
    it = "It" if len(steps) == 1 else "They"
    lines = [
        f"{style.warn_mark()} {what} since {steps_phrase(steps, style.dash)} finished ({why}).",
        f"  {it} will not rerun. If that is wrong:  kinet rerun {steps[0]}{id_hint}",
    ]
    if countdown:
        lines.append(f"  Continuing in 3s {style.dash if not style.unicode else '—'} press Ctrl+C to stop.")
    return lines


def edit_line(style: Style, entry: dict) -> str:
    line = _edit_line(style, entry)
    if entry.get("approved") == "terminal":
        line += style.gray("   (check weakened; approved in terminal)")
    return line


def _edit_line(style: Style, entry: dict) -> str:
    op, n = entry["op"], entry.get("step")
    mark = style.amber(style.redo)
    if op == "replace":
        return f"{mark} step {n}  {one_line(entry['from'])}  {style.arrow}  {one_line(entry['to'])}"
    if op == "insert":
        return f"{mark} new step {n}  {one_line(entry['cmd'])}"
    if op == "skip":
        return f"{style.amber(style.sym('skipped').strip())} step {n}  {one_line(entry['cmd'])}  skipped"
    if op == "rerun":
        count = len(entry.get("prev", []))
        nums = list(range(n, n + count)) or [n]
        return f"{mark} {steps_phrase(nums, style.dash)} will run again"
    return f"{mark} {op}"


def undo_line(style: Style, entry: dict) -> str:
    op, n = entry["op"], entry.get("step")
    mark = style.amber(style.undo_mark)
    if op == "replace":
        return f"{mark} undid replace: step {n} is back to  {one_line(entry['from'])}"
    if op == "insert":
        return f"{mark} undid insert: removed step {n}  {one_line(entry['cmd'])}"
    if op == "skip":
        return f"{mark} undid skip: step {n} will run again"
    if op == "rerun":
        count = len(entry.get("prev", []))
        nums = list(range(n, n + count)) or [n]
        return f"{mark} undid rerun: {steps_phrase(nums, style.dash)} back to how they were"
    return f"{mark} undid {op}"


# ---------------------------------------------------------------------------
# Help (mocks 13-14) and menus (mocks 2, 10)


def main_help(style: Style) -> List[str]:
    """Mockup 14 (with commands that exist so far)."""
    return [
        f"Kinet {style.dash if not style.unicode else '—'} Keep moving.",
        "",
        "  Run steps and keep progress     kinet run 'npm install && npm run build'",
        "  Pick up after a failure         kinet continue",
        "  Change the step that failed     kinet fix",
        "  See what went wrong             kinet why",
        "  Save the version that worked    kinet export",
        "",
        "  Every command: kinet help all   Details: kinet help <command>",
    ]


def help_all(style: Style, commands, groups) -> List[str]:
    lines = [f"Kinet {'—' if style.unicode else '-'} every command", ""]
    width = max(len(c[0]) for c in commands)
    alias_width = max(len(", ".join(c[1])) for c in commands)
    for key, title in groups:
        lines.append(title)
        for name, aliases, group, summary, _ in commands:
            if group == key:
                summary = summary if style.unicode else summary.replace("✗", "x")
                lines.append(f"  {name.ljust(width)}  {style.gray(', '.join(aliases).ljust(alias_width))}  {summary}")
        lines.append("")
    lines += ["Shared options: --json  --yes  --id ID", "Details and examples: kinet help <command>"]
    return lines


def command_help(style: Style, info, options_text: str) -> List[str]:
    """`kinet help <command>`: examples first, then the options."""
    name, aliases, _, summary, examples = info
    dash = "—" if style.unicode else "-"
    lines = [f"kinet {name} {dash} {summary if style.unicode else summary.replace('✗', 'x')}"]
    if aliases:
        lines.append(style.gray("Also: " + ", ".join(f"kinet {a}" for a in aliases)))
    lines.append("")
    lines += [f"  {e}" for e in examples]
    lines += ["", options_text.rstrip()]
    return lines


def where_phrase(wf: Workflow) -> str:
    n = len(wf.steps)
    problem = wf.problem_step()
    nxt = wf.resume_step()
    if problem is not None:
        verb = {"failed": "failed", "interrupted": "interrupted", "stalled": "stalled"}[problem.status]
        return f"{verb} at step {problem.n} of {n}"
    if wf.state in ("running", "detached") and nxt is not None:
        return f"running step {nxt.n} of {n}"
    if nxt is not None:
        return f"{wf.state} before step {nxt.n} of {n}"
    return wf.state


def guided_menu(style: Style, wf: Workflow, keys: List[tuple]) -> List[str]:
    """Mockup 10. `keys` are (key, label) pairs, shown in two columns."""
    d = style.dot
    lines = [f"Kinet {d} {short_path(wf.cwd)} {d} {where_phrase(wf)}", ""]
    sl = StepLines(style, wf, numbered_of_total=False)
    for s in wf.steps:
        right = f"exit {s.exit}" if s.status == "failed" and s.exit is not None else (
            step_right(style, s) if s.status in ("interrupted", "stalled", "skipped") else "")
        lines.append("  " + sl.line(s, right))
    lines.append("")
    cells = [f"{style.bold(k)}  {label}" for k, label in keys]
    plain = [f"{k}  {label}" for k, label in keys]
    width = max(len(c) for c in plain[0::2]) + 4 if plain else 0
    for i in range(0, len(cells), 2):
        left = cells[i] + " " * (width - len(plain[i]))
        right = cells[i + 1] if i + 1 < len(cells) else ""
        lines.append(("  " + left + right).rstrip())
    lines.append("")
    return lines


def failure_menu(style: Style, keys: List[tuple]) -> str:
    """Mockup 2's key line, e.g. `What next?  [c]ontinue  [r]eplace ...`."""
    return "What next?  " + "  ".join(f"[{style.bold(k)}]{word[1:]}" if word.startswith(k) else f"[{style.bold(k)}] {word}"
                                      for k, word in keys)


# ---------------------------------------------------------------------------
# Stats and prompt (mocks 20, 21)


def _amount(seconds: float) -> str:
    if seconds >= 3600:
        return f"about {seconds / 3600:.1f} hours"
    if seconds >= 60:
        return f"about {int(round(seconds / 60))} minute{'s' if round(seconds / 60) != 1 else ''}"
    return f"about {int(round(seconds))} second{'s' if round(seconds) != 1 else ''}"


def stats_lines(style: Style, month: dict, total: dict) -> List[str]:
    d = style.dot
    w = len(str(total["workflows"]))
    return [
        f"This month:  {str(month['workflows']).rjust(w)} workflow{'s' if month['workflows'] != 1 else ''} {d} "
        f"{month['repairs']} repair{'s' if month['repairs'] != 1 else ''} {d} {_amount(month['saved_s'])} not rerun",
        f"All time:    {str(total['workflows']).rjust(w)} workflow{'s' if total['workflows'] != 1 else ''} {d} "
        f"{total['repairs']} repair{'s' if total['repairs'] != 1 else ''} {d} {_amount(total['saved_s'])} not rerun",
        style.gray("Time not rerun is an estimate, based on how long those steps took when they last ran."),
    ]


def prompt_segment(style: Style, wf: Optional[Workflow]) -> str:
    """Mockup 21: `✗ 2/3`, or nothing when no workflow waits."""
    if wf is None or wf.closed:
        return ""
    problem = wf.problem_step()
    step = problem or wf.resume_step()
    if step is None:
        return ""
    status = problem.status if problem else ("running" if wf.state in ("running", "detached") else "pending")
    table = UNICODE_SYMBOLS if style.unicode else ASCII_SYMBOLS
    return f"{table[status]} {step.n}/{len(wf.steps)}"


def emit(lines: List[str], out: Optional[TextIO] = None) -> None:
    out = out or sys.stdout
    if lines:
        out.write("\n".join(lines) + "\n")
        out.flush()

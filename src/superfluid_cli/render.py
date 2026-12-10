"""Human terminal output.

Two colors with meaning (green = done, red = failed), amber for warnings,
gray for everything secondary. NO_COLOR is respected, and ASCII symbols are
used when the output encoding is not UTF-8. Every screen ends with a `Next:`
line naming the exact command to run.
"""

from __future__ import annotations

import datetime as _dt
import os
import shlex
import sys
from typing import Iterable, List, Optional, TextIO

from . import parser, runner, state
from .context import short_path
from .state import SflError, Step, Workflow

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
        return style.amber("stalled")
    if st == "running" and not live:
        started = state.parse_iso(step.started_at)
        if started:
            elapsed = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()
            return f"running {fmt_duration(max(0.0, elapsed))}"
        return "running"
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

    def __init__(self, style: Style, wf: Workflow, out: Optional[TextIO] = None):
        self.style = style
        self.out = out or sys.stdout
        self.lines = StepLines(style, wf)

    def _print(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def step_already(self, wf: Workflow, step: Step) -> None:
        if step.status == "skipped":
            self._print(self.lines.line(step, self.style.gray("skipped")))
        else:
            self._print(self.lines.line(step, self.style.gray(f"done earlier {self.style.dot} not rerun")))

    def step_start(self, wf: Workflow, step: Step) -> None:
        self._print(self.lines.line(step))

    def step_end(self, wf: Workflow, step: Step) -> None:
        self._print(self.lines.line(step, step_right(self.style, step, live=True)))

    def warning(self, code: str, message: str) -> None:
        self._print(f"{self.style.warn_mark()} {message}")


# ---------------------------------------------------------------------------
# Screens. Each returns a list of lines.


def run_header(style: Style, wf: Workflow) -> List[str]:
    """Mockup 1 header plus the parsed step list, so quoting mistakes show."""
    d = style.dot
    n = len(wf.steps)
    lines = [f"{style.arrow} superfluid  {n} step{'s' if n != 1 else ''}  {d}  {short_path(wf.cwd)}  {d}  id {wf.id}"]
    width = len(str(n))
    for s in wf.steps:
        tag = style.gray("  (built-in)") if parser.builtin(s.cmd) else ""
        lines.append(style.gray(f"  {str(s.n).rjust(width)}  ") + one_line(s.cmd) + tag)
    lines.append("")
    return lines


def dry_run(style: Style, commands: List[str], cwd: str) -> List[str]:
    d = style.dot
    n = len(commands)
    lines = [f"{style.arrow} superfluid  dry run  {d}  {n} step{'s' if n != 1 else ''}  {d}  {short_path(cwd)}", ""]
    width = len(str(n))
    for i, c in enumerate(commands, 1):
        tag = style.gray("  (built-in)") if parser.builtin(c) else ""
        lines.append(f"  {str(i).rjust(width)}  {one_line(c)}{tag}")
    lines += ["", "Nothing was run.", "Next: the same command without --dry-run"]
    return lines


def continue_header(style: Style, wf: Workflow) -> List[str]:
    d = style.dot
    nxt = wf.resume_step()
    where = f"continuing at step {nxt.n} of {len(wf.steps)}" if nxt else "nothing left to run"
    return [f"{style.arrow} superfluid  {where}  {d}  {short_path(wf.cwd)}  {d}  id {wf.id}", ""]


def warnings_lines(style: Style, warnings: List[dict]) -> List[str]:
    return [f"{style.warn_mark()} {w['message']}" for w in warnings]


def _next(cmd: str, id_hint: str = "") -> str:
    return f"Next: {cmd}{id_hint}"


def after_run(style: Style, wf: Workflow, outcome: runner.Outcome, id_hint: str = "") -> List[str]:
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
        return lines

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
    if wf.state == "interrupted":
        where = f"at step {stopped.n}" if stopped else "between steps"
        lines.append(f"Interrupted {where}.{saved_txt}")
        lines.append(_next("sfl continue", id_hint))
    else:
        lines.append(f"Stopped at step {stopped.n}.{saved_txt}" if stopped else "Stopped.")
        lines.append(_next("sfl continue", id_hint) + style.gray("   (after fixing the problem)"))
    return lines


def status(style: Style, wf: Workflow, id_hint: str = "") -> List[str]:
    """Mockup 3."""
    d = style.dot
    head = [f"workflow {wf.id}", wf.state]
    nxt = wf.resume_step()
    if wf.state in ("running", "detached") and nxt is not None:
        head.append(f"step {nxt.n} of {len(wf.steps)}")
    head += [short_path(wf.cwd), when_clock(wf.updated_at)]
    lines = warnings_lines(style, wf.warnings)
    lines.append(f"  {d}  ".join(head))
    lines.append("")
    sl = StepLines(style, wf, numbered_of_total=False)
    for s in wf.steps:
        lines.append(sl.line(s, step_right(style, s)))
    lines.append("")
    if wf.state in ("running", "detached"):
        lines.append(_next("sfl status", id_hint) + style.gray("   (it is still running; check again later)"))
    elif wf.state == "finished":
        lines.append("Next: nothing left to run. Start another with: sfl run '…'" if style.unicode
                     else "Next: nothing left to run. Start another with: sfl run '...'")
    elif wf.state == "abandoned":
        lines.append("Next: nothing; this workflow was abandoned. See others with: sfl history")
    else:
        lines.append(_next("sfl continue", id_hint))
    return lines


def history(style: Style, workflows: List[Workflow]) -> List[str]:
    """Mockup 9."""
    if not workflows:
        return ["No workflows yet.", "", "Next: sfl run 'npm install && npm test'"]
    rows = [("ID", "STATE", "STEPS", "DIR", "UPDATED")]
    for wf in workflows:
        rows.append((wf.id, wf.state, f"{wf.done_count()}/{len(wf.steps)}", short_path(wf.cwd),
                     when_relative(wf.updated_at)))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    lines = []
    for r in rows:
        lines.append("   ".join(r[i].ljust(widths[i]) for i in range(4)) + "   " + r[4])
    lines += ["", f"Next: sfl status --id {workflows[0].id}" + style.gray("   (details of one workflow)")]
    return lines


def nothing_waiting(style: Style, cwd: str) -> List[str]:
    """Mockup 11 (without `sfl last`, which arrives in a later milestone)."""
    return [
        f"No workflow waiting in {short_path(cwd)}.",
        "",
        "  Start one:      sfl run 'npm install && npm test'",
        "  Past runs:      sfl history",
    ]


def parse_error(style: Style, err: parser.ParseError) -> List[str]:
    """Mockup 8."""
    lines = [f"{style.fail_mark()} Superfluid can't split this safely: {err.message}"]
    if err.found == "an empty step":
        lines.append("  Check for a doubled or trailing '&&'.")
        return lines
    if err.segments is None:
        lines.append("  Check the quoting. Wrap the whole sequence in single quotes: sfl run '...'")
        return lines
    lines.append("  Supported between steps: &&")
    lines.append("  Or give each step separately:")
    lines.append("    sfl run " + " ".join(f"-s {shlex.quote(s)}" for s in err.segments))
    return lines


def error(style: Style, err: SflError) -> List[str]:
    lines = [f"{style.fail_mark()} {err.message}"]
    if err.hint:
        lines += [f"  {h}" for h in err.hint.split("\n")]
    return lines


def emit(lines: List[str], out: Optional[TextIO] = None) -> None:
    out = out or sys.stdout
    if lines:
        out.write("\n".join(lines) + "\n")
        out.flush()

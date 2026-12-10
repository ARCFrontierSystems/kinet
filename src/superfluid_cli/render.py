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
        return [style.gray("  " + tail[-1])]
    return []


def detached_header(style: Style, wf: Workflow) -> List[str]:
    """Mockup 17."""
    d = style.dot
    n = len(wf.steps)
    lines = [f"{style.arrow} superfluid  {n} step{'s' if n != 1 else ''} {d} detached {d} id {wf.id}"]
    width = len(str(n))
    for s in wf.steps:
        lines.append(style.gray(f"  {str(s.n).rjust(width)}  ") + one_line(s.cmd) + step_tags(style, s))
    lines += ["  Safe to close this terminal. Check in with: sfl status"]
    return lines


def run_header(style: Style, wf: Workflow) -> List[str]:
    """Mockup 1 header plus the parsed step list, so quoting mistakes show."""
    d = style.dot
    n = len(wf.steps)
    lines = [f"{style.arrow} superfluid  {n} step{'s' if n != 1 else ''}  {d}  {short_path(wf.cwd)}  {d}  id {wf.id}"]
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
    return style.gray("  (" + ", ".join(tags) + ")") if tags else ""


def dry_run(style: Style, commands: List[str], cwd: str, once: Optional[List[bool]] = None) -> List[str]:
    d = style.dot
    n = len(commands)
    once = once or [False] * n
    lines = [f"{style.arrow} superfluid  dry run  {d}  {n} step{'s' if n != 1 else ''}  {d}  {short_path(cwd)}", ""]
    width = len(str(n))
    for i, (c, o) in enumerate(zip(commands, once), 1):
        lines.append(f"  {str(i).rjust(width)}  {one_line(c)}" + step_tags(style, Step(n=i, cmd=c, once=o)))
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
        lines.append(_next("sfl continue", id_hint))
    elif wf.state == "interrupted":
        where = f"at step {stopped.n}" if stopped else "between steps"
        lines.append(f"Interrupted {where}.{saved_txt}")
        lines.append(_next("sfl continue", id_hint))
    elif stopped is not None and stopped.status == "stalled":
        lines.append(f"Stopped step {stopped.n}.{saved_txt}")
        if (stopped.note or "").startswith("timed out"):
            lines.append(_next(f"sfl retry --timeout <longer>{id_hint}") + style.gray("   or change it:  sfl fix"))
        else:
            lines.append(_next(f"sfl fix{id_hint}") + style.gray("   (add a non-interactive flag such as --yes)"))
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
        lines.append(sl.line(s, right))
        if s.status in ("failed", "interrupted") and s.stderr_tail:
            last = [x for x in s.stderr_tail.split("\n") if x.strip()][-1:]
            lines += [style.gray("  " + x) for x in last]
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
        f"  Running it again {_twice(step.cmd)}. To override: sfl rerun {step.n} --force-once{id_hint}",
        "",
        f"Next: sfl skip {step.n}{id_hint}" + style.gray("   (if it already did its work)"),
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
        f"  {it} will not rerun. If that is wrong:  sfl rerun {steps[0]}{id_hint}",
    ]
    if countdown:
        lines.append(f"  Continuing in 3s {style.dash if not style.unicode else '—'} press Ctrl+C to stop.")
    return lines


def edit_line(style: Style, entry: dict) -> str:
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


def emit(lines: List[str], out: Optional[TextIO] = None) -> None:
    out = out or sys.stdout
    if lines:
        out.write("\n".join(lines) + "\n")
        out.flush()

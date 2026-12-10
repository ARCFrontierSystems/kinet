"""Command line: argument parsing and command dispatch.

Both `sfl` and `superfluid` call `main`. Modules are imported inside
functions so that `main` can refuse Windows cleanly before anything that
needs a POSIX system is loaded.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional

from . import __version__

EXAMPLES = """\
examples:
  sfl run 'npm install && npm run build && npm test'
  sfl continue                 pick up at the step that failed
  sfl fix                      edit the failed step, then continue
  sfl skip                     skip the failed step, then continue
  sfl status                   see every step

Steps are split only on &&. Quote the whole sequence.
"""


# ---------------------------------------------------------------------------
# Prompts


def confirm(args: argparse.Namespace, question: str, lines: Optional[List[str]] = None,
            warnings: Optional[List[Dict[str, Any]]] = None, code: str = "needs_confirmation",
            yes_argv: Optional[List[str]] = None) -> bool:
    """Ask a yes/no question, or refuse with exit 4 when we may not prompt.

    `--yes` accepts. In --json mode or without a terminal we never prompt.
    """
    from . import menu, render
    from .state import SflError

    if getattr(args, "yes", False):
        return True
    if not menu.interactive(getattr(args, "json", False)):
        argv = yes_argv or ["sfl"] + [a for a in getattr(args, "raw_argv", []) if a != "--json"] + ["--yes"]
        how = " ".join(argv) if yes_argv else "add --yes"
        screen = list(lines or []) + [
            f"  {question}",
            f"  Not asking, because this is not an interactive terminal. To go ahead anyway: {how}",
        ]
        argv = argv + ["--json"]
        raise SflError(code, f"{question} Confirmation is required; add --yes to accept.", 4,
                       "Add --yes to accept.", warnings=warnings,
                       next=[{"action": "confirm", "argv": argv}], lines=screen)
    if lines:
        render.emit(lines)
    return menu.ask_yes_no("  " + question)


def _cancelled():
    from .state import SflError

    return SflError("cancelled", "Cancelled. Nothing was changed.", 1)


# ---------------------------------------------------------------------------
# Argument parsing


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # never print usage and exit; let main decide
        from .state import SflError

        raise SflError("usage_error", message[0].upper() + message[1:] + ".", 2, f"See: {self.prog} --help")


class _StepAction(argparse.Action):
    """-s and -o both add a step, in order; -o marks it run-once."""

    def __call__(self, parser, namespace, values, option_string=None):
        items = list(getattr(namespace, self.dest, None) or [])
        items.append((values, bool(self.const)))
        setattr(namespace, self.dest, items)


def _shared() -> argparse.ArgumentParser:
    p = _Parser(add_help=False)
    g = p.add_argument_group("shared options")
    g.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="print exactly one JSON object to stdout; never prompt")
    g.add_argument("--yes", "-y", action="store_true", default=argparse.SUPPRESS,
                   help="accept warnings and confirmations")
    g.add_argument("--id", metavar="ID", default=argparse.SUPPRESS,
                   help="act on this workflow instead of the current one")
    return p


def _repair_flags(p: argparse.ArgumentParser, no_run: bool = True) -> None:
    if no_run:
        p.add_argument("--no-run", action="store_true", help="make the change but don't continue")
    p.add_argument("--dry-run", action="store_true", help="show the change without saving it")


def build_parser() -> argparse.ArgumentParser:
    shared = _shared()
    p = _Parser(
        prog="sfl",
        description="Superfluid — Keep moving. A resilient command runner for humans and AI.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[shared],
    )
    p.add_argument("--version", action="version", version=f"superfluid {__version__}")
    sub = p.add_subparsers(dest="verb", metavar="<command>", parser_class=_Parser)
    raw = argparse.RawDescriptionHelpFormatter

    def add(name, aliases, help_text, description, epilog, func):
        sp = sub.add_parser(name, aliases=aliases, parents=[shared], help=help_text, description=description,
                            epilog=epilog, formatter_class=raw)
        sp.set_defaults(func=func, canonical=name)
        return sp

    run = add("run", ["start"], "start a workflow", "Run steps in order, saving progress after each one.",
              "examples:\n  sfl run 'npm install && npm run build && npm test'\n"
              "  sfl run -s 'npm ci' -s 'npm test' -o 'npm publish'\n  sfl run --dry-run 'a && b'\n", cmd_run)
    run.add_argument("text", nargs="*", metavar="'CMD && CMD'", help="steps as one quoted string, split on &&")
    run.add_argument("-s", "--step", dest="steps", action=_StepAction, const=False, metavar="CMD",
                     help="add one step as written (not split); repeat for more")
    run.add_argument("-o", "--once", dest="steps", action=_StepAction, const=True, metavar="CMD",
                     help="add a run-once step: never started a second time")
    run.add_argument("--dry-run", action="store_true", help="show the parsed steps and run nothing")

    add("continue", ["resume", "go"], "resume from the first step not done",
        "Resume from the first step that is not done or skipped.",
        "examples:\n  sfl continue\n  sfl continue --id 20261210-1432-k7q2\n", cmd_continue)

    retry = add("retry", ["again"], "run the failed step again, then continue",
                "Run the failed step (or step N) again, then continue. Retries more than once only if asked.",
                "examples:\n  sfl retry\n  sfl retry 3\n  sfl retry --times 3 --delay 10s\n", cmd_retry)
    retry.add_argument("step", nargs="?", type=int, metavar="N")
    retry.add_argument("--times", type=int, default=1, metavar="K", help="try up to K times (default 1)")
    retry.add_argument("--delay", default=None, metavar="DURATION", help="wait between tries, e.g. 10s, 2m")
    _repair_flags(retry)

    skip = add("skip", [], "skip a step, then continue", "Mark the failed step (or step N) skipped, then continue.",
               "examples:\n  sfl skip\n  sfl skip 3 --no-run\n", cmd_skip)
    skip.add_argument("step", nargs="?", type=int, metavar="N")
    _repair_flags(skip)

    replace = add("replace", ["fix", "edit"], "change a step's command, then continue",
                  "Swap the failed step's (or step N's) command, then continue. "
                  "With no command, edit the old one in place.",
                  "examples:\n  sfl fix\n  sfl replace 2 'npm run build:prod'\n  sfl replace 'npm ci'\n",
                  cmd_replace)
    replace.add_argument("words", nargs="*", metavar="[N] ['CMD']")
    _repair_flags(replace)

    insert = add("insert", ["add"], "add a step, then continue", "Add a step before or after step N, then continue.",
                 "examples:\n  sfl insert --before 2 'npm ci'\n  sfl insert --after 3 'npm run lint'\n", cmd_insert)
    insert.add_argument("words", nargs="*", metavar="'CMD'")
    where = insert.add_mutually_exclusive_group()
    where.add_argument("--before", type=int, metavar="N")
    where.add_argument("--after", type=int, metavar="N")
    _repair_flags(insert)

    rerun = add("rerun", ["invalidate"], "mark step N and later steps to run again",
                "Mark step N and every later step pending, so `sfl continue` runs them again.",
                "examples:\n  sfl rerun 1\n  sfl rerun 4 --force-once\n", cmd_rerun)
    rerun.add_argument("step", type=int, metavar="N")
    rerun.add_argument("--force-once", action="store_true", help="allow run-once steps to start again (asks first)")
    _repair_flags(rerun, no_run=False)

    undo = add("undo", [], "reverse the last replace/insert/skip/rerun",
               "Reverse the most recent replace, insert, skip or rerun.", "examples:\n  sfl undo\n", cmd_undo)
    _repair_flags(undo, no_run=False)

    add("status", ["st"], "show every step", "Show every step: state, duration, failure and what to do next.",
        "examples:\n  sfl status\n  sfl status --json\n", cmd_status)
    add("history", ["ls"], "recent workflows", "List recent workflows, newest first.",
        "examples:\n  sfl history\n", cmd_history)
    return p


# ---------------------------------------------------------------------------
# Helpers shared by commands


def _json(args) -> bool:
    return bool(getattr(args, "json", False))


def _styles():
    from .render import Style

    return Style(sys.stdout), Style(sys.stderr)


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|m|h)?\s*$", re.IGNORECASE)


def parse_duration(text: str) -> float:
    """'30s', '10m', '1h' or plain seconds."""
    from .state import SflError

    m = _DURATION_RE.match(text or "")
    if not m:
        raise SflError("usage_error", f"Can't read the duration {text!r}.", 2, "Use for example 30s, 10m or 1h.")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[(m.group(2) or "s").lower()]


def _no_workflow_error(cwd: str):
    from .context import short_path
    from .state import SflError

    return SflError(
        "no_workflow",
        f"No workflow waiting in {short_path(cwd)}.",
        3,
        "Start one:  sfl run 'npm install && npm test'\nPast runs:  sfl history",
    )


def _resolve(args):
    """Return (workflow id, explicit) for --id or the current workflow."""
    from . import state

    wf_id = getattr(args, "id", None)
    if wf_id:
        if not os.path.exists(state.workflow_path(wf_id)):
            raise state.SflError("no_workflow", f"No workflow with id {wf_id}.", 3, "See past runs with: sfl history")
        return wf_id, True
    current = state.find_current(os.getcwd())
    if current is None:
        raise _no_workflow_error(os.getcwd())
    return current.id, False


def _id_hint(wf, explicit: bool) -> str:
    """Add --id to suggested commands when the workflow isn't the current one."""
    from . import state

    if not explicit:
        return ""
    current = state.find_current(os.getcwd())
    return "" if current is not None and current.id == wf.id else f" --id {wf.id}"


def _stale_steps(wf):
    """Done steps whose saved git context differs from now: (numbers, head_changed)."""
    from . import context

    cache: Dict[str, Dict[str, str]] = {}
    stale: List[int] = []
    head_changed = False
    for s in wf.steps:
        if s.status != "done" or not s.context or "git_status_hash" not in s.context:
            continue
        where = s.context.get("cwd") or wf.cwd
        if where not in cache:
            cache[where] = context.git_context(where) if os.path.isdir(where) else {}
        now = cache[where]
        if not now:
            continue
        if now.get("git_head") != s.context.get("git_head"):
            stale.append(s.n)
            head_changed = True
        elif now.get("git_status_hash") != s.context.get("git_status_hash"):
            stale.append(s.n)
    return stale, head_changed


def _execute(args, command: str, wf, header_lines: List[str], explicit: bool, resume: bool = False,
             retry_step: Optional[int] = None, times: int = 1, delay: float = 0.0) -> int:
    """Run the engine for a locked workflow and report the result."""
    from . import jsonout, menu, render, runner

    from . import state

    json_mode = _json(args)
    out_style, _ = _styles()
    hint = _id_hint(wf, explicit)
    if not json_mode:
        render.emit(header_lines)
        header_lines = []
    if resume:
        # Steps this resume will run that already ran once and look risky.
        to_run = [s for s in wf.steps if s.status not in ("done", "skipped")
                  and not (s.once and s.started_once and not s.force_once)]
        yes_argv = ["sfl", "continue"] + (["--id", wf.id] if hint else []) + ["--yes"]
        _confirm_side_effects(
            args, to_run, "Run it again", yes_argv=yes_argv,
            declined=state.SflError("cancelled", "Stopped before running anything.", 1,
                                    f"Next: sfl continue{hint}"),
        )
        state.save(wf)  # keep the approval if the run is interrupted before the step
    pre_warnings: List[Dict[str, Any]] = []
    stale, head_changed = _stale_steps(wf) if resume else ([], False)
    if stale:
        pre_warnings.append({
            "code": "stale_context",
            "message": (f"{'The git commit' if head_changed else 'Files'} changed since "
                        f"{render.steps_phrase(stale)} finished. They will not rerun; "
                        f"if that is wrong use: sfl rerun {stale[0]}"),
            "steps": stale,
        })
    if json_mode:
        ui: runner.UI = runner.UI()
    else:
        render.emit(header_lines)
        ui = render.HumanUI(out_style, wf)
        if stale:
            countdown = menu.interactive() and not getattr(args, "yes", False)
            render.emit(render.stale_warning(out_style, stale, head_changed, hint, countdown))
            if countdown:
                try:
                    time.sleep(3)
                except KeyboardInterrupt:
                    render.emit(["", "Stopped before running anything.", f"Next: sfl continue{hint}"])
                    return 130
            render.emit([""])
    outcome = runner.Engine(wf, ui, json_mode).run(retry_step=retry_step, times=times, delay=delay)
    outcome.warnings[:0] = pre_warnings
    if json_mode:
        jsonout.emit(jsonout.run_result(command, wf, outcome, explicit_id=bool(hint)))
    else:
        render.emit(render.after_run(out_style, wf, outcome, hint))
    return outcome.exit_code


def _once_refusal(wf, step, explicit: bool):
    from . import jsonout, render, state

    hint = _id_hint(wf, explicit)
    err_style = _styles()[1]
    message = f"Step {step.n} is run-once and has already started, so it will not run again."
    return state.SflError(
        "run_once_refused", message, 7, f"To override: sfl rerun {step.n} --force-once{hint}",
        warnings=[{"code": "run_once_refused", "message": message, "step": step.n}],
        next=jsonout.next_actions(wf, bool(hint), refused_step=step.n),
        lines=render.once_refused(err_style, step, hint),
    )


def _confirm_side_effects(args, steps, verb: str, yes_argv: Optional[List[str]] = None,
                          declined=None) -> None:
    """Ask before running again steps that look like they change things elsewhere.

    Steps already approved (by retry or rerun) are not asked about again; an
    approval is used up when the step starts.
    """
    from . import parser, render

    risky = [s for s in steps if s.attempts > 0 and not s.allow_rerun and parser.side_effect_match(s.cmd)]
    if not risky:
        return
    lines = render.side_effect_warning(_styles()[0], risky, verb)
    warnings = [{
        "code": "side_effect_risk",
        "message": f"Step {s.n} ({s.cmd}) may change something outside this machine "
                   f"(matches '{parser.side_effect_match(s.cmd)}'); running it again could repeat that.",
        "step": s.n,
    } for s in risky]
    question = lines[-1].strip() + f" {verb} anyway?"
    if not confirm(args, question, lines[:-1], warnings, yes_argv=yes_argv):
        raise declined or _cancelled()
    for s in risky:
        s.allow_rerun = True


def _repair(args, command: str, edit: Callable, auto_continue: bool = True) -> int:
    """Lock, load, apply an edit, save, then continue unless told not to.

    `edit(wf, explicit)` returns None when nothing changed (it has printed
    why), or a dict with `lines` (what changed), optional `run` (engine
    options) and optional `entry` (the edit-log entry).
    """
    from . import jsonout, render, state

    json_mode = _json(args)
    out_style, _ = _styles()
    wf_id, explicit = _resolve(args)
    lock = state.WorkflowLock(wf_id).acquire()
    try:
        wf = state.load(wf_id, holding_lock=True)
        if wf.state == "abandoned":
            raise state.SflError("abandoned", f"Workflow {wf.id} was abandoned; it can't be changed.", 3)
        result = edit(wf, explicit)
        if result is None:
            return 0
        hint = _id_hint(wf, explicit)
        lines: List[str] = result.get("lines", [])
        entry = result.get("entry")
        if getattr(args, "dry_run", False):
            if json_mode:
                jsonout.emit(jsonout.envelope(command, True, wf, bool(hint), dry_run=True, edit=entry))
            else:
                render.emit(lines + ["", "Dry run: nothing was saved.", "Next: the same command without --dry-run"])
            return 0
        if getattr(args, "no_run", False) or not auto_continue:
            state.settle_state(wf)
            state.save(wf)
            if json_mode:
                jsonout.emit(jsonout.envelope(command, True, wf, bool(hint), edit=entry))
            else:
                render.emit(lines + ["", f"Next: sfl continue{hint}"])
            return 0
        state.save(wf)
        return _execute(args, command, wf, lines + [""], explicit, resume=True, **result.get("run", {}))
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Commands


def cmd_run(args) -> int:
    from . import jsonout, parser, render, state

    json_mode = _json(args)
    if args.text and args.steps:
        raise state.SflError("usage_error", "Give the steps as one quoted string or with -s/-o, not both.", 2,
                             "Example: sfl run -s 'npm install' -s 'npm test'")
    once: List[bool] = []
    if args.text:
        source: Optional[str] = " ".join(args.text)
        commands = parser.split_steps(source)
        once = [False] * len(commands)
    elif args.steps:
        commands = [c.strip() for c, _ in args.steps]
        once = [o for _, o in args.steps]
        if any(not c for c in commands):
            raise state.SflError("usage_error", "A step given with -s or -o is empty.", 2)
        source = None
    else:
        raise state.SflError("usage_error", "Nothing to run.", 2,
                             "Example: sfl run 'npm install && npm test'")

    cwd = os.getcwd()
    out_style, _ = _styles()
    if args.dry_run:
        if json_mode:
            steps = [{"n": i, "cmd": c, "builtin": bool(parser.builtin(c)), "once": o}
                     for i, (c, o) in enumerate(zip(commands, once), 1)]
            jsonout.emit({"superfluid": jsonout.SCHEMA, "ok": True, "command": "run", "dry_run": True,
                          "cwd": cwd, "steps": steps, "warnings": [], "next": []})
        else:
            render.emit(render.dry_run(out_style, commands, cwd, once))
        return 0

    previous = state.find_current(cwd)
    wf = state.Workflow.new(cwd, commands, source, once)
    lock = state.WorkflowLock(wf.id).acquire()
    try:
        state.save(wf)
        header = render.run_header(out_style, wf)
        if previous is not None:
            header = [out_style.gray(
                f"(Workflow {previous.id} was still waiting here; it stays in history. "
                f"Return to it with: sfl continue --id {previous.id})"
            )] + header
        return _execute(args, "run", wf, header, explicit=False)
    finally:
        lock.release()


def cmd_continue(args) -> int:
    from . import jsonout, render, state

    wf_id, explicit = _resolve(args)
    lock = state.WorkflowLock(wf_id).acquire()
    try:
        wf = state.load(wf_id, holding_lock=True)
        out_style, _ = _styles()
        if wf.state == "abandoned":
            raise state.SflError("abandoned", f"Workflow {wf.id} was abandoned; it will not run again.", 3,
                                 "Start a new one with: sfl run '...'")
        if wf.state == "finished":
            if _json(args):
                jsonout.emit(jsonout.envelope("continue", True, wf, exit_code=0, time_saved_s=0.0))
            else:
                render.emit([f"Workflow {wf.id} already finished. Nothing to continue.", "",
                             "Next: sfl run '...'   (start a new workflow)"])
            return 0
        header = render.warnings_lines(out_style, wf.warnings) + render.continue_header(out_style, wf)
        return _execute(args, "continue", wf, header, explicit, resume=True)
    finally:
        lock.release()


def cmd_retry(args) -> int:
    from . import state

    if args.times < 1:
        raise state.SflError("usage_error", "--times must be 1 or more.", 2)
    delay = parse_duration(args.delay) if args.delay else 0.0

    def edit(wf, explicit):
        if args.step is not None:
            step = state.get_step(wf, args.step)
        else:
            step = wf.problem_step()
            if step is None:
                raise state.SflError("nothing_to_retry", "No step has failed, so there is nothing to retry.", 2,
                                     "To resume: sfl continue")
        if step.once and step.started_once and not step.force_once:
            raise _once_refusal(wf, step, explicit)
        _confirm_side_effects(args, [step], "Retry")
        if step.status in ("done", "skipped"):
            state.reset_step(step)
        tries = f" (up to {args.times} tries)" if args.times > 1 else ""
        style = _styles()[0]
        return {
            "lines": [style.amber(style.redo) + f" retrying step {step.n}{tries}"],
            "run": {"retry_step": step.n, "times": args.times, "delay": delay},
        }

    return _repair(args, "retry", edit)


def cmd_skip(args) -> int:
    from . import render, state

    def edit(wf, explicit):
        n = args.step if args.step is not None else state.default_step(wf).n
        entry = state.edit_skip(wf, n)
        return {"lines": [render.edit_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "skip", edit)


def cmd_replace(args) -> int:
    from . import menu, render, state

    words = list(args.words)
    n: Optional[int] = None
    if words and words[0].isdigit():
        n = int(words.pop(0))
    new_cmd: Optional[str] = " ".join(words).strip() if words else None

    def edit(wf, explicit):
        step = state.get_step(wf, n) if n is not None else state.default_step(wf)
        cmd = new_cmd
        if cmd is None:
            if not menu.interactive(_json(args)):
                raise state.SflError("usage_error", f"Give the new command: sfl replace {step.n} '<cmd>'", 2)
            print(f"Edit step {step.n} (Enter to save and continue, Ctrl+C to cancel):", flush=True)
            try:
                cmd = menu.edit_line("> ", step.cmd)
            except KeyboardInterrupt:
                raise _cancelled()
            if cmd is None:
                raise _cancelled()
            cmd = cmd.strip()
        if not cmd:
            raise state.SflError("usage_error", "The new command is empty.", 2,
                                 f"To skip the step instead: sfl skip {step.n}")
        if cmd == step.cmd:
            from . import jsonout

            if _json(args):
                jsonout.emit(jsonout.envelope("replace", True, wf, unchanged=True))
            else:
                render.emit([f"Step {step.n} is unchanged.", "", f"Next: sfl retry {step.n}"
                             + _styles()[0].gray("   (to run it again as it is)")])
            return None
        entry = state.edit_replace(wf, step.n, cmd)
        return {"lines": [render.edit_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "replace", edit)


def cmd_insert(args) -> int:
    from . import render, state

    cmd = " ".join(args.words).strip()
    if not cmd:
        raise state.SflError("usage_error", "Give the command to insert.", 2,
                             "Example: sfl insert --before 2 'npm ci'")

    def edit(wf, explicit):
        if args.before is not None:
            index = state.get_step(wf, args.before).n - 1
        elif args.after is not None:
            index = state.get_step(wf, args.after).n
        else:
            index = state.default_step(wf).n - 1
        entry = state.edit_insert(wf, index, cmd)
        return {"lines": [render.edit_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "insert", edit)


def cmd_rerun(args) -> int:
    from . import render, state

    def edit(wf, explicit):
        state.get_step(wf, args.step)
        affected = wf.steps[args.step - 1:]
        locked = [s for s in affected if s.once and s.started_once]
        if locked and not args.force_once:
            raise _once_refusal(wf, locked[0], explicit)
        if locked:
            style = _styles()[0]
            lines = [f"{style.warn_mark()} Run-once {render.steps_phrase([s.n for s in locked], style.dash)} "
                     f"already started:"] + [f"    {render.one_line(s.cmd)}" for s in locked]
            warnings = [{"code": "run_once_refused", "step": s.n,
                         "message": f"Step {s.n} is run-once and has already started."} for s in locked]
            if not confirm(args, "Allow it to start again?" if len(locked) == 1 else "Allow them to start again?",
                           lines, warnings):
                raise _cancelled()
        _confirm_side_effects(args, affected, "Rerun")
        entry = state.edit_rerun(wf, args.step)
        for s in locked:
            s.force_once = True
        return {"lines": [render.edit_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "rerun", edit, auto_continue=False)


def cmd_undo(args) -> int:
    from . import render, state

    def edit(wf, explicit):
        entry = state.undo_last(wf)
        return {"lines": [render.undo_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "undo", edit, auto_continue=False)


def cmd_status(args) -> int:
    from . import jsonout, render, state

    wf_id, explicit = _resolve(args)
    wf = state.load(wf_id)
    if _json(args):
        jsonout.emit(jsonout.envelope("status", True, wf, explicit_id=bool(_id_hint(wf, explicit))))
    else:
        out_style, _ = _styles()
        render.emit(render.status(out_style, wf, _id_hint(wf, explicit)))
    return 0


def cmd_history(args, limit: int = 20) -> int:
    from . import jsonout, render, state

    workflows = state.load_all()[:limit]
    if _json(args):
        jsonout.emit({
            "superfluid": jsonout.SCHEMA, "ok": True, "command": "history",
            "workflows": [{
                "id": w.id, "state": w.state, "cwd": w.cwd, "steps_done": w.done_count(),
                "steps_total": len(w.steps), "created_at": w.created_at, "updated_at": w.updated_at,
            } for w in workflows],
            "warnings": [], "next": [],
        })
    else:
        out_style, _ = _styles()
        render.emit(render.history(out_style, workflows))
    return 0


def cmd_default(args) -> int:
    """Bare `sfl`: status of the waiting workflow, or how to start one."""
    from . import jsonout, render, state

    if getattr(args, "id", None):
        return cmd_status(args)
    wf = state.find_current(os.getcwd())
    if wf is not None:
        return cmd_status(args)
    if _json(args):
        jsonout.emit({"superfluid": jsonout.SCHEMA, "ok": True, "command": "status", "workflow": None,
                      "failed_step": None, "warnings": [], "next": jsonout.next_actions(None)})
    else:
        out_style, _ = _styles()
        render.emit(render.nothing_waiting(out_style, os.getcwd()))
    return 0


# ---------------------------------------------------------------------------


def _guess_command(argv: List[str]) -> Optional[str]:
    for a in argv:
        if not a.startswith("-"):
            return a
    return None


def main(argv: Optional[List[str]] = None) -> int:
    if sys.platform.startswith("win") or os.name == "nt":
        sys.stderr.write("Superfluid does not support Windows yet. It runs on macOS and Linux.\n")
        return 1

    from . import jsonout, parser, render
    from .state import SflError

    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv
    command = _guess_command(argv)
    _, err_style = _styles()
    try:
        args = build_parser().parse_args(argv)
        args.raw_argv = argv
        command = getattr(args, "canonical", None) or ("status" if not getattr(args, "verb", None) else command)
        func = getattr(args, "func", cmd_default)
        return func(args)
    except parser.ParseError as e:
        if json_mode:
            jsonout.emit(jsonout.parse_error(command, e))
        else:
            render.emit(render.parse_error(err_style, e), sys.stderr)
        return 2
    except SflError as e:
        if json_mode:
            jsonout.emit(jsonout.error(command, e))
        else:
            render.emit(e.lines if e.lines else render.error(err_style, e), sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        return 141

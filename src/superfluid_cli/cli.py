"""Command line: argument parsing and command dispatch.

Both `sfl` and `superfluid` call `main`.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from . import __version__

EXAMPLES = """\
examples:
  sfl run 'npm install && npm run build && npm test'
  sfl continue                 pick up at the step that failed
  sfl status                   see every step
  sfl history                  recent workflows

Steps are split only on &&. Quote the whole sequence.
"""


def _is_interactive(json_mode: bool) -> bool:
    try:
        return not json_mode and sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def confirm(args: argparse.Namespace, question: str, code: str = "needs_confirmation") -> bool:
    """Ask a yes/no question, or refuse with exit 4 when we may not prompt.

    `--yes` accepts. In --json mode or without a terminal we never prompt.
    """
    from .state import SflError

    if getattr(args, "yes", False):
        return True
    if not _is_interactive(getattr(args, "json", False)):
        raise SflError(code, f"{question} Confirmation is required.", 4, "Add --yes to accept.")
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------------------
# Argument parsing


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # never print usage and exit; let main decide
        from .state import SflError

        raise SflError("usage_error", message[0].upper() + message[1:] + ".", 2, f"See: {self.prog} --help")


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

    run = sub.add_parser(
        "run", aliases=["start"], parents=[shared], help="start a workflow",
        description="Run steps in order, saving progress after each one.",
        epilog="examples:\n  sfl run 'npm install && npm run build && npm test'\n"
               "  sfl run -s 'make || true' -s 'make test'\n  sfl run --dry-run 'a && b'\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    run.add_argument("text", nargs="*", metavar="'CMD && CMD'", help="steps as one quoted string, split on &&")
    run.add_argument("-s", "--step", dest="steps", action="append", metavar="CMD",
                     help="add one step as written (not split); repeat for more")
    run.add_argument("--dry-run", action="store_true", help="show the parsed steps and run nothing")
    run.set_defaults(func=cmd_run, canonical="run")

    cont = sub.add_parser(
        "continue", aliases=["resume", "go"], parents=[shared], help="resume from the first step not done",
        description="Resume from the first step that is not done or skipped.",
    )
    cont.set_defaults(func=cmd_continue, canonical="continue")

    st = sub.add_parser("status", aliases=["st"], parents=[shared], help="show every step",
                        description="Show every step: state, duration, failure and what to do next.")
    st.set_defaults(func=cmd_status, canonical="status")

    hist = sub.add_parser("history", aliases=["ls"], parents=[shared], help="recent workflows",
                          description="List recent workflows, newest first.")
    hist.set_defaults(func=cmd_history, canonical="history")
    return p


# ---------------------------------------------------------------------------
# Helpers shared by commands


def _json(args) -> bool:
    return bool(getattr(args, "json", False))


def _styles():
    from .render import Style

    return Style(sys.stdout), Style(sys.stderr)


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


def _execute(args, command: str, wf, header_lines: List[str], explicit: bool) -> int:
    """Run the engine for a locked workflow and report the result."""
    from . import jsonout, render, runner

    json_mode = _json(args)
    out_style, _ = _styles()
    if json_mode:
        ui: runner.UI = runner.UI()
    else:
        render.emit(header_lines)
        ui = render.HumanUI(out_style, wf)
    outcome = runner.Engine(wf, ui, json_mode).run()
    hint = _id_hint(wf, explicit)
    if json_mode:
        jsonout.emit(jsonout.run_result(command, wf, outcome, explicit_id=bool(hint)))
    else:
        render.emit(render.after_run(out_style, wf, outcome, hint))
    return outcome.exit_code


# ---------------------------------------------------------------------------
# Commands


def cmd_run(args) -> int:
    from . import jsonout, parser, render, state

    json_mode = _json(args)
    if args.text and args.steps:
        raise state.SflError("usage_error", "Give the steps as one quoted string or with -s, not both.", 2,
                             "Example: sfl run -s 'npm install' -s 'npm test'")
    if args.text:
        source: Optional[str] = " ".join(args.text)
        commands = parser.split_steps(source)
    elif args.steps:
        commands = [s.strip() for s in args.steps]
        if any(not c for c in commands):
            raise state.SflError("usage_error", "A step given with -s is empty.", 2)
        source = None
    else:
        raise state.SflError("usage_error", "Nothing to run.", 2,
                             "Example: sfl run 'npm install && npm test'")

    cwd = os.getcwd()
    out_style, _ = _styles()
    if args.dry_run:
        if json_mode:
            steps = [{"n": i, "cmd": c, "builtin": bool(parser.builtin(c))} for i, c in enumerate(commands, 1)]
            jsonout.emit({"superfluid": jsonout.SCHEMA, "ok": True, "command": "run", "dry_run": True,
                          "cwd": cwd, "steps": steps, "warnings": [], "next": []})
        else:
            render.emit(render.dry_run(out_style, commands, cwd))
        return 0

    previous = state.find_current(cwd)
    wf = state.Workflow.new(cwd, commands, source)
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
        return _execute(args, "continue", wf, header, explicit)
    finally:
        lock.release()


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
            render.emit(render.error(err_style, e), sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        return 141

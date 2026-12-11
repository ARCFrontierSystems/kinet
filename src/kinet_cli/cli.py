"""Command line: argument parsing and command dispatch.

The `kinet` command calls `main`. Modules are imported inside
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

# Every command: name, aliases, help group, one-line summary, examples.
# Help screens, typo correction and shell completions all read this list.
COMMANDS = [
    ("run", ["start"], "run", "Start a workflow: run steps in order, saving progress after each",
     ["kinet run 'npm install && npm run build && npm test'",
      "kinet run -s 'npm ci' -s 'npm test' -o 'npm publish'",
      "kinet run -f steps.txt          (one step per line)",
      "kinet run @release              (a list saved with kinet save)",
      "kinet run --detach 'make data && make train'",
      "kinet run -s 'npm ci' -c 'npm test' --protect 'tests/**'   (check + protected tests)"]),
    ("continue", ["resume", "go"], "run", "Pick up from the first step that is not done",
     ["kinet continue", "kinet continue --id 20261210-1432-k7q2"]),
    ("status", ["st"], "run", "Show every step: state, time, failure, what to do next",
     ["kinet status", "kinet status --json"]),
    ("explain", ["why"], "run", "A short summary of what failed, for you or an AI assistant",
     ["kinet why", "kinet explain 2", "kinet explain --json"]),
    ("log", [], "run", "Print a step's saved output", ["kinet log", "kinet log 2"]),
    ("pause", ["stop"], "run", "Stop a running workflow after its current step (from any terminal)",
     ["kinet pause"]),
    ("replace", ["fix", "edit"], "repair", "Change a step's command, then continue",
     ["kinet fix", "kinet replace 2 'npm run build:prod'"]),
    ("insert", ["add"], "repair", "Add a step, then continue",
     ["kinet insert --before 2 'npm ci'", "kinet insert --after 3 'npm run lint'"]),
    ("skip", [], "repair", "Skip a step, then continue", ["kinet skip", "kinet skip 3 --no-run"]),
    ("retry", ["again"], "repair", "Run the failed step again, then continue",
     ["kinet retry", "kinet retry --times 3 --delay 10s"]),
    ("rerun", ["invalidate"], "repair", "Mark step N and later steps to run again",
     ["kinet rerun 1", "kinet rerun 4 --force-once"]),
    ("undo", [], "repair", "Reverse the last replace, insert, skip or rerun", ["kinet undo"]),
    ("export", [], "reuse", "Write the repaired steps as a shell script or Markdown",
     ["kinet export --sh > setup.sh", "kinet export --md"]),
    ("save", [], "reuse", "Save the repaired step list under a name", ["kinet save release", "kinet run @release"]),
    ("last", [], "reuse", "Turn the last command in your shell history into a workflow (asks first)",
     ["kinet last", "kinet last --dry-run"]),
    ("history", ["ls"], "manage", "Recent workflows; --stats adds time not rerun",
     ["kinet history", "kinet history --stats"]),
    ("abandon", [], "manage", "Close the workflow without running more", ["kinet abandon"]),
    ("clean", [], "manage", "Delete old finished and abandoned workflows",
     ["kinet clean", "kinet clean --older-than 7d --dry-run"]),
    ("doctor", [], "manage", "Check the installation", ["kinet doctor"]),
    ("prompt", [], "shell", "Short status for your shell prompt, e.g. ✗ 2/3",
     ["kinet prompt", "PS1='$(kinet prompt) '\"$PS1\"      (bash; zsh: setopt prompt_subst)"]),
    ("completions", [], "shell", "Print a tab-completion script for bash, zsh or fish",
     ["eval \"$(kinet completions zsh)\"       (add to ~/.zshrc)",
      "eval \"$(kinet completions bash)\"      (add to ~/.bashrc)",
      "kinet completions fish > ~/.config/fish/completions/kinet.fish"]),
    ("mcp", [], "shell", "Start the MCP server for AI agents (JSON-RPC on stdin/stdout)", ["kinet mcp"]),
    ("help", [], "shell", "Examples-first help", ["kinet help", "kinet help all", "kinet help fix"]),
]
GROUPS = [("run", "Run and check"), ("repair", "Repair"), ("reuse", "Reuse"), ("manage", "Manage"),
          ("shell", "Shell and agents")]
STEP_VERBS = ("retry", "again", "skip", "replace", "fix", "edit", "rerun", "invalidate", "log")


def command_info(name: str):
    for entry in COMMANDS:
        if name == entry[0] or name in entry[1]:
            return entry
    return None


def all_verbs() -> List[str]:
    return [v for name, aliases, *_ in COMMANDS for v in [name] + aliases]


# ---------------------------------------------------------------------------
# Prompts


def confirm(args: argparse.Namespace, question: str, lines: Optional[List[str]] = None,
            warnings: Optional[List[Dict[str, Any]]] = None, code: str = "needs_confirmation",
            yes_argv: Optional[List[str]] = None) -> bool:
    """Ask a yes/no question, or refuse with exit 4 when we may not prompt.

    `--yes` accepts. In --json mode or without a terminal we never prompt.
    """
    from . import menu, render
    from .state import KinetError

    if getattr(args, "yes", False):
        return True
    if not menu.interactive(getattr(args, "json", False)):
        argv = yes_argv or ["kinet"] + [a for a in getattr(args, "raw_argv", []) if a != "--json"] + ["--yes"]
        how = " ".join(argv) if yes_argv else "add --yes"
        screen = list(lines or []) + [
            f"  {question}",
            f"  Not asking, because this is not an interactive terminal. To go ahead anyway: {how}",
        ]
        argv = argv + ["--json"]
        raise KinetError(code, f"{question} Confirmation is required; add --yes to accept.", 4,
                       "Add --yes to accept.", warnings=warnings,
                       next=[{"action": "confirm", "argv": argv}], lines=screen)
    if lines:
        render.emit(lines)
    return menu.ask_yes_no("  " + question)


def _cancelled():
    from .state import KinetError

    return KinetError("cancelled", "Cancelled. Nothing was changed.", 1)


# ---------------------------------------------------------------------------
# Argument parsing


class _Parser(argparse.ArgumentParser):
    kinet_name: Optional[str] = None  # set on command parsers

    def error(self, message):  # never print usage and exit; let main decide
        from .state import KinetError

        hint = f"See: kinet help {self.kinet_name}" if self.kinet_name else "See: kinet help"
        raise KinetError("usage_error", message[0].upper() + message[1:] + ".", 2, hint)

    def print_help(self, file=None):
        from . import render

        style = _styles()[0]
        if self.kinet_name:
            lines = render.command_help(style, command_info(self.kinet_name), self.format_help())
        else:
            lines = render.main_help(style)
        render.emit(lines, file)


class _StepAction(argparse.Action):
    """-s, -o and -c all add a step, in order; -o marks it run-once, -c a check."""

    def __call__(self, parser, namespace, values, option_string=None):
        items = list(getattr(namespace, self.dest, None) or [])
        items.append((values, self.const))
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
    g.add_argument("--events", action="store_true", default=argparse.SUPPRESS,
                   help="stream one JSON line per event to stdout (implies --json)")
    return p


def _limit_flags(p: argparse.ArgumentParser) -> None:
    """Options for every command that runs steps."""
    p.add_argument("--notify", action="store_true", help="show a desktop notification when it stops")
    p.add_argument("--stall", metavar="DURATION",
                   help="stop a step after this long with no output (default 10m; 'off' to disable)")
    p.add_argument("--timeout", metavar="DURATION", help="stop a step after this long in total (default: none)")


def _repair_flags(p: argparse.ArgumentParser, no_run: bool = True) -> None:
    if no_run:
        p.add_argument("--no-run", action="store_true", help="make the change but don't continue")
    p.add_argument("--dry-run", action="store_true", help="show the change without saving it")


def build_parser() -> argparse.ArgumentParser:
    shared = _shared()
    p = _Parser(prog="kinet", parents=[shared], add_help=True)
    p.add_argument("--version", action="version", version=f"kinet {__version__}")
    sub = p.add_subparsers(dest="verb", metavar="<command>", parser_class=_Parser)
    p.kinet_commands = {}  # type: ignore[attr-defined]

    def add(name, func):
        _, aliases, _, summary, _ = command_info(name)
        sp = sub.add_parser(name, aliases=aliases, parents=[shared], help=summary, prog=f"kinet {name}")
        sp.kinet_name = name
        sp.set_defaults(func=func, canonical=name)
        p.kinet_commands[name] = sp  # type: ignore[attr-defined]
        return sp

    run = add("run", cmd_run)
    run.add_argument("text", nargs="*", metavar="'CMD && CMD'", help="steps as one quoted string, split on &&")
    run.add_argument("-s", "--step", dest="steps", action=_StepAction, const="step", metavar="CMD",
                     help="add one step as written (not split); repeat for more")
    run.add_argument("-o", "--once", dest="steps", action=_StepAction, const="once", metavar="CMD",
                     help="add a run-once step: never started a second time")
    run.add_argument("-c", "--check", dest="steps", action=_StepAction, const="check", metavar="CMD",
                     help="add a check step (test, lint, typecheck): repairs can't weaken it without "
                          "a person's approval")
    run.add_argument("--protect", action="append", metavar="GLOB",
                     help="files repairs must not change, e.g. 'tests/**' or '*.test.ts'; repeat for more")
    run.add_argument("--dry-run", action="store_true", help="show the parsed steps and run nothing")
    run.add_argument("-f", "--file", metavar="FILE", help="read steps from a file: one per line, # for comments")
    run.add_argument("--detach", action="store_true", help="run in the background; safe to close the terminal")
    _limit_flags(run)

    _limit_flags(add("continue", cmd_continue))
    add("status", cmd_status)
    exp = add("explain", cmd_explain)
    exp.add_argument("step", nargs="?", type=int, metavar="N")
    log = add("log", cmd_log)
    log.add_argument("step", nargs="?", type=int, metavar="N")
    add("pause", cmd_pause)

    replace = add("replace", cmd_replace)
    replace.add_argument("words", nargs="*", metavar="[N] ['CMD']")
    _repair_flags(replace)
    _limit_flags(replace)

    insert = add("insert", cmd_insert)
    insert.add_argument("words", nargs="*", metavar="'CMD'")
    where = insert.add_mutually_exclusive_group()
    where.add_argument("--before", type=int, metavar="N")
    where.add_argument("--after", type=int, metavar="N")
    _repair_flags(insert)
    _limit_flags(insert)

    skip = add("skip", cmd_skip)
    skip.add_argument("step", nargs="?", type=int, metavar="N")
    _repair_flags(skip)
    _limit_flags(skip)

    retry = add("retry", cmd_retry)
    retry.add_argument("step", nargs="?", type=int, metavar="N")
    retry.add_argument("--times", type=int, default=1, metavar="K", help="try up to K times (default 1)")
    retry.add_argument("--delay", default=None, metavar="DURATION", help="wait between tries, e.g. 10s, 2m")
    _repair_flags(retry)
    _limit_flags(retry)

    rerun = add("rerun", cmd_rerun)
    rerun.add_argument("step", type=int, metavar="N")
    rerun.add_argument("--force-once", action="store_true", help="allow run-once steps to start again (asks first)")
    _repair_flags(rerun, no_run=False)

    _repair_flags(add("undo", cmd_undo), no_run=False)

    export = add("export", cmd_export)
    fmt = export.add_mutually_exclusive_group()
    fmt.add_argument("--sh", dest="format", action="store_const", const="sh", help="a shell script (default)")
    fmt.add_argument("--md", dest="format", action="store_const", const="md", help="a Markdown snippet")
    save = add("save", cmd_save)
    save.add_argument("name")
    last = add("last", cmd_last)
    last.add_argument("--dry-run", action="store_true", help="show the steps without running them")
    _limit_flags(last)
    add("mcp", cmd_mcp)
    hist = add("history", cmd_history)
    hist.add_argument("--stats", action="store_true", help="add totals of time not rerun")
    add("abandon", cmd_abandon)
    clean = add("clean", cmd_clean)
    clean.add_argument("--older-than", default="30d", metavar="DURATION", help="default 30d")
    clean.add_argument("--dry-run", action="store_true", help="list what would be deleted")
    add("doctor", cmd_doctor)
    add("prompt", cmd_prompt)
    comp = add("completions", cmd_completions)
    comp.add_argument("shell", choices=["bash", "zsh", "fish"])
    hlp = add("help", cmd_help)
    hlp.add_argument("topic", nargs="?", metavar="COMMAND|all")

    hidden = sub.add_parser("__complete", parents=[shared])  # used by the completion scripts
    hidden.add_argument("what", choices=["verbs", "steps", "ids", "flags"])
    hidden.add_argument("arg", nargs="?")
    hidden.add_argument("--describe", action="store_true")
    hidden.set_defaults(func=cmd_complete, canonical="__complete")
    return p


# ---------------------------------------------------------------------------
# Helpers shared by commands


def _json(args) -> bool:
    return bool(getattr(args, "json", False))


def _styles():
    from .render import Style

    return Style(sys.stdout), Style(sys.stderr)


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|m|h|d)?\s*$", re.IGNORECASE)


def parse_duration(text: str) -> float:
    """'30s', '10m', '1h', '30d' or plain seconds. 'off' or 'none' mean 0."""
    from .state import KinetError

    if (text or "").strip().lower() in ("off", "none", "no"):
        return 0.0
    m = _DURATION_RE.match(text or "")
    if not m:
        raise KinetError("usage_error", f"Can't read the duration {text!r}.", 2, "Use for example 30s, 10m or 1h.")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[(m.group(2) or "s").lower()]


def _apply_limits(args, wf) -> None:
    """--stall/--timeout given now are saved with the workflow for later resumes."""
    for flag, key in (("stall", "stall_s"), ("timeout", "timeout_s")):
        value = getattr(args, flag, None)
        if value is not None:
            seconds = parse_duration(value)
            wf.limits[key] = seconds or None


def _no_workflow_error(cwd: str):
    from . import state
    from .context import same_dir, short_path
    from .render import when_relative

    hint = "Start one:  kinet run 'npm install && npm test'\nPast runs:  kinet history"
    last = next((w for w in state.load_all() if same_dir(w.cwd, cwd)), None)
    if last is not None:
        hint = (f"The last one here, {last.id}, {last.state} ({when_relative(last.updated_at)}).\n"
                f"See it:     kinet status --id {last.id}\n") + hint
    return state.KinetError("no_workflow", f"No workflow waiting in {short_path(cwd)}.", 3, hint)


def _resolve(args):
    """Return (workflow id, explicit) for --id or the current workflow."""
    from . import state

    wf_id = getattr(args, "id", None)
    if wf_id:
        if not os.path.exists(state.workflow_path(wf_id)):
            raise state.KinetError("no_workflow", f"No workflow with id {wf_id}.", 3, "See past runs with: kinet history")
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
             retry_step: Optional[int] = None, times: int = 1, delay: float = 0.0,
             protected_checked: bool = False, start_warnings: Optional[List[Dict[str, Any]]] = None) -> int:
    """Run the engine for a locked workflow and report the result."""
    from . import jsonout, menu, render, runner

    from . import state

    json_mode = _json(args)
    out_style, _ = _styles()
    hint = _id_hint(wf, explicit)
    if not json_mode:
        render.emit(header_lines)
        header_lines = []
    if resume and not protected_checked:
        _check_protected(args, wf, explicit)
    if resume:
        # Steps this resume will run that already ran once and look risky.
        to_run = [s for s in wf.steps if s.status not in ("done", "skipped")
                  and not (s.once and s.started_once and not s.force_once)]
        yes_argv = ["kinet", "continue"] + (["--id", wf.id] if hint else []) + ["--yes"]
        _confirm_side_effects(
            args, to_run, "Run it again", yes_argv=yes_argv,
            declined=state.KinetError("cancelled", "Stopped before running anything.", 1,
                                    f"Next: kinet continue{hint}"),
        )
        state.save(wf)  # keep the approval if the run is interrupted before the step
    pre_warnings: List[Dict[str, Any]] = list(start_warnings or [])
    stale, head_changed = _stale_steps(wf) if resume else ([], False)
    if stale:
        pre_warnings.append({
            "code": "stale_context",
            "message": (f"{'The git commit' if head_changed else 'Files'} changed since "
                        f"{render.steps_phrase(stale)} finished. They will not rerun; "
                        f"if that is wrong use: kinet rerun {stale[0]}"),
            "steps": stale,
        })
    _apply_limits(args, wf)
    events = getattr(args, "events", False)
    engine = runner.Engine(wf, None, json_mode, echo=not events)
    if events:
        ui: runner.UI = jsonout.EventsUI(wf)
    elif json_mode:
        ui = runner.UI()
    else:
        render.emit(header_lines)
        ui = render.HumanUI(out_style, wf, terminal=engine.terminal)
        if stale:
            countdown = menu.interactive() and not getattr(args, "yes", False)
            render.emit(render.stale_warning(out_style, stale, head_changed, hint, countdown))
            if countdown:
                try:
                    time.sleep(3)
                except KeyboardInterrupt:
                    render.emit(["", "Stopped before running anything.", f"Next: kinet continue{hint}"])
                    return 130
            render.emit([""])
    engine.ui = ui
    outcome = engine.run(retry_step=retry_step, times=times, delay=delay)
    outcome.warnings[:0] = pre_warnings
    if getattr(args, "notify", False):
        runner.notify_outcome(wf, outcome)
    problem = wf.problem_step()
    offer = (menu.interactive(json_mode) and not getattr(args, "no_menu", False)
             and outcome.refused_step is None and wf.state == "failed"
             and problem is not None and problem.status in ("failed", "stalled"))
    args.offer_menu = offer
    args.wf_id_ran = wf.id
    if events:
        ui.finished(jsonout.run_result(command, wf, outcome, explicit_id=bool(hint)))  # type: ignore[attr-defined]
    elif json_mode:
        jsonout.emit(jsonout.run_result(command, wf, outcome, explicit_id=bool(hint)))
    else:
        render.emit(render.after_run(out_style, wf, outcome, hint,
                                     menu=offer or getattr(args, "menu_follows", False)))
    return outcome.exit_code


def _once_refusal(wf, step, explicit: bool):
    from . import jsonout, render, state

    hint = _id_hint(wf, explicit)
    err_style = _styles()[1]
    message = f"Step {step.n} is run-once and has already started, so it will not run again."
    return state.KinetError(
        "run_once_refused", message, 7, f"To override: kinet rerun {step.n} --force-once{hint}",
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


# ---------------------------------------------------------------------------
# The guard: protected files and check steps. Only a person can approve.

# Set while the MCP server runs a tool call: such calls can never approve.
_MCP_MODE = False


def _person_can_approve(args) -> bool:
    """A person can only approve at an interactive terminal: never with --json,
    --events, through the MCP server, or by passing --yes."""
    from . import menu

    if _MCP_MODE or _json(args) or getattr(args, "events", False):
        return False
    return menu.interactive()


def _human_argv(args, fallback: List[str]) -> List[str]:
    raw = [a for a in getattr(args, "raw_argv", []) or []
           if a not in ("--json", "--events", "--yes", "-y")]
    return ["kinet"] + raw if raw else fallback


def _needs_person(args, code: str, message: str, screen: List[str], human: List[str],
                  details: Dict[str, Any]):
    import shlex

    from . import state

    cmd = " ".join(shlex.quote(a) for a in human)
    lines = screen + [
        "",
        "  Kinet won't do this without a person's approval, and it can only be given in an interactive",
        "  terminal (not with --yes, --json or MCP).",
        f"  Next: ask the user to run this in their terminal:  {cmd}",
    ]
    return state.KinetError(
        code, message, 8, f"Ask the user to run this in their terminal: {cmd}",
        warnings=[dict({"code": code, "message": message}, **details)],
        next=[{"action": "ask_user", "argv": human,
               "message": "Stop and ask the user. Only a person at an interactive terminal can approve "
                          "this; --yes, --json and MCP cannot."}],
        lines=lines, details=details,
    )


def _check_protected(args, wf, explicit: bool) -> None:
    """Before a resume: refuse (exit 8) if protected files changed since the
    last good fingerprints, unless a person at the terminal approves."""
    from . import menu, protect, render, state

    if not wf.protect:
        return
    store = state.copies_dir(wf.id, create=True)
    now = protect.snapshot(wf.cwd, wf.protect, store)
    d = protect.diff(wf.protected, now)
    if not protect.any_change(d):
        if wf.guard_stop:
            wf.guard_stop = None  # the files were put back
            state.save(wf)
        return
    hint = _id_hint(wf, explicit)
    style = _styles()[0]
    n = protect.count(d)
    message = (f"{n} protected file{'s' if n != 1 else ''} changed since the last step finished "
               f"(--protect {' '.join(wf.protect)}). A person must approve this before the workflow continues.")
    changes = protect.diff_lines(wf.cwd, store, wf.protected, d)
    screen = render.protected_changed(style, d, wf.protect, changes)
    if not _person_can_approve(args):
        human = _human_argv(args, ["kinet", "continue"] + (["--id", wf.id] if hint else []))
        raise _needs_person(args, "protected_files_changed", message, screen, human,
                            {"files": d, "diff": "\n".join(protect.diff_lines(wf.cwd, store, wf.protected, d, indent=""))})
    render.emit(screen)
    if not menu.ask_yes_no("  Accept these changes and continue?"):
        raise state.KinetError("cancelled", "Stopped; nothing was run.", 1,
                             f"Next: kinet continue{hint}   (after putting the files back)")
    wf.protected = now
    entry: Dict[str, Any] = {"at": state.now_iso(), "kind": "protected_files_changed", "files": d,
                             "approved": "terminal"}
    if wf.guard_stop:
        entry["step"] = wf.guard_stop.get("step")
        wf.guard_stop = None
    wf.audit.append(entry)
    state.save(wf)


def _guard_checks(args, wf, before: List[Dict[str, Any]], entry: Optional[Dict[str, Any]],
                  op: str, explicit: bool) -> List[Dict[str, Any]]:
    """After an edit is applied in memory, before it is saved: refuse (exit 8)
    if it weakens a check step, unless a person at the terminal approves.
    Returns the weakenings (for --dry-run, which saves nothing)."""
    from . import menu, protect, render, state

    found = protect.weakenings(before, wf.steps)
    if not found or getattr(args, "dry_run", False):
        return found
    style = _styles()[0]
    texts = [protect.weakening_text(w) for w in found]
    message = (f"This {op} weakens a check step: {'; '.join(texts)}. A person must approve it.")
    screen = render.check_weakened(style, found, op)
    if not _person_can_approve(args):
        raise _needs_person(args, "check_step_protected", message, screen,
                            _human_argv(args, ["kinet", op]), {"weakened": found})
    render.emit(screen)
    if not menu.ask_yes_no("  Approve this?"):
        raise _cancelled()
    ids = []
    for w in found:
        ids.append(len(wf.audit))
        wf.audit.append(dict(w, at=state.now_iso(), kind="check_weakened", op=op, approved="terminal"))
    if entry is not None:
        entry["approved"] = "terminal"
        entry["audit"] = ids
    # A replaced check step was approved as written: it may change protected files.
    for w in found:
        if w["what"] == "replaced":
            for s in wf.steps:
                if s.n == w["step"] and s.check:
                    s.approved_edit = True
    return found


def _guard_abandon(args, wf) -> None:
    """Abandoning a workflow whose checks have not passed drops those checks."""
    from . import menu, protect, render, state

    found = [{"step": s.n, "cmd": s.cmd, "what": "abandoned before passing"}
             for s in wf.steps if s.check and s.status not in ("done", "skipped")]
    if not found or wf.closed:
        return
    texts = [protect.weakening_text(w) for w in found]
    message = f"Abandoning this workflow drops check steps that have not passed: {'; '.join(texts)}."
    screen = render.check_weakened(_styles()[0], found, "abandon")
    if not _person_can_approve(args):
        raise _needs_person(args, "check_step_protected", message, screen,
                            _human_argv(args, ["kinet", "abandon"]), {"weakened": found})
    render.emit(screen)
    if not menu.ask_yes_no("  Approve this?"):
        raise _cancelled()
    for w in found:
        wf.audit.append(dict(w, at=state.now_iso(), kind="check_weakened", op="abandon", approved="terminal"))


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
            raise state.KinetError("abandoned", f"Workflow {wf.id} was abandoned; it can't be changed.", 3)
        will_run = auto_continue and not getattr(args, "no_run", False) and not getattr(args, "dry_run", False)
        if will_run:
            _check_protected(args, wf, explicit)  # before changing anything
        before = [s.to_dict() for s in wf.steps]
        result = edit(wf, explicit)
        if result is None:
            return 0
        hint = _id_hint(wf, explicit)
        lines: List[str] = result.get("lines", [])
        entry = result.get("entry")
        weakened = _guard_checks(args, wf, before, entry, command, explicit)
        if getattr(args, "dry_run", False):
            if weakened:
                from . import protect

                lines = lines + [_styles()[0].amber("  Needs a person's approval in a terminal: ")
                                 + "; ".join(protect.weakening_text(w) for w in weakened)]
            if json_mode:
                jsonout.emit(jsonout.envelope(command, True, wf, bool(hint), dry_run=True, edit=entry,
                                              needs_person=bool(weakened)))
            else:
                render.emit(lines + ["", "Dry run: nothing was saved.", "Next: the same command without --dry-run"])
            return 0
        if getattr(args, "no_run", False) or not auto_continue:
            state.settle_state(wf)
            state.save(wf)
            if json_mode:
                jsonout.emit(jsonout.envelope(command, True, wf, bool(hint), edit=entry))
            else:
                render.emit(lines + ["", f"Next: kinet continue{hint}"])
            return 0
        state.save(wf)
        return _execute(args, command, wf, lines + [""], explicit, resume=True, protected_checked=True,
                        **result.get("run", {}))
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# Commands


def _read_steps_file(path: str) -> List[str]:
    from .state import KinetError

    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise KinetError("usage_error", f"Can't read {path}: {e.strerror}.", 2)
    steps = [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    if not steps:
        raise KinetError("usage_error", f"{path} has no steps (blank lines and # comments are ignored).", 2)
    return steps


def cmd_run(args) -> int:
    from . import parser, state

    given = [bool(args.text), bool(args.steps), bool(args.file)]
    if sum(given) > 1:
        raise state.KinetError("usage_error", "Give the steps one way: a quoted string, -s/-o, or -f FILE.", 2,
                             "Example: kinet run -s 'npm install' -s 'npm test'")
    once: List[bool] = []
    check: List[bool] = []
    protect_globs: List[str] = []
    source: Optional[str] = None
    if args.text and len(args.text) == 1 and args.text[0].startswith("@"):
        saved = state.load_named(args.text[0][1:])
        commands = [s["cmd"] for s in saved["steps"]]
        once = [bool(s.get("once")) for s in saved["steps"]]
        check = [bool(s.get("check")) for s in saved["steps"]]
        protect_globs = [g for g in saved.get("protect") or [] if isinstance(g, str)]
        source = args.text[0]
    elif args.text:
        source = " ".join(args.text)
        commands = parser.split_steps(source)
    elif args.steps:
        commands = [c.strip() for c, _ in args.steps]
        once = [kind == "once" for _, kind in args.steps]
        check = [kind == "check" for _, kind in args.steps]
        if any(not c for c in commands):
            raise state.KinetError("usage_error", "A step given with -s, -o or -c is empty.", 2)
    elif args.file:
        commands = _read_steps_file(args.file)
        source = f"-f {args.file}"
    else:
        raise state.KinetError("usage_error", "Nothing to run.", 2,
                             "Example: kinet run 'npm install && npm test'")
    for g in getattr(args, "protect", None) or []:
        if g not in protect_globs:
            protect_globs.append(g)
    return _start_workflow(args, commands, once or [False] * len(commands), source,
                           check or [False] * len(commands), protect_globs)


def _protection_dropped(prev, commands: List[str], check: List[bool],
                        protect_globs: List[str]) -> Optional[Dict[str, Any]]:
    """A new run that has fewer checks or protected patterns than the workflow it takes over from."""
    if prev is None:
        return None
    new_checks = {c for c, k in zip(commands, check) if k}
    checks = [s.cmd for s in prev.steps if s.check and s.cmd not in new_checks]
    globs = [g for g in prev.protect if g not in protect_globs]
    if not checks and not globs:
        return None
    parts = []
    if checks:
        parts.append("check step" + ("s " if len(checks) != 1 else " ") + ", ".join(f"'{c}'" for c in checks))
    if globs:
        parts.append("--protect " + " ".join(globs))
    return {"code": "protection_dropped", "from": prev.id, "checks": checks, "protect": globs,
            "message": f"Workflow {prev.id} in this folder ({prev.state}) had {' and '.join(parts)}, which this "
                       f"run does not. This is recorded in this workflow's 'Checks weakened' line."}


def _run_suggestions(cwd: str, commands: List[str], once: List[bool], check: List[bool],
                     protect_globs: List[str], matched: List[str]) -> List[Dict[str, Any]]:
    """Warnings that suggest (never apply) check marks and protected files."""
    import shlex

    from . import protect

    out: List[Dict[str, Any]] = []
    for g in protect_globs:
        if g in protect.KNOWN_CONFIG:
            continue  # protecting a config file that does not exist yet is the point
        if not any(protect.Matcher([g]).matches(f) for f in matched):
            out.append({"code": "protect_no_match",
                        "message": f"--protect '{g}' matches no files in this folder (yet).", "glob": g})
    looks = [i for i, c in enumerate(commands) if not check[i] and protect.looks_like_check(c)]
    marked = [c for c, k in zip(commands, check) if k]
    config = protect.suggest_config(cwd, marked + [commands[i] for i in looks], protect_globs)
    if looks or config:
        argv = ["kinet", "run"]
        for i, c in enumerate(commands):
            flag = "-c" if (check[i] or i in looks) else ("-o" if once[i] else "-s")
            argv += [flag, c]
        for g in protect_globs + config:
            argv += ["--protect", g]
        suggestion = " ".join(shlex.quote(a) for a in argv)
    if looks:
        nums = [i + 1 for i in looks]
        what = (f"Step {nums[0]} looks" if len(nums) == 1
                else f"Steps {', '.join(str(n) for n in nums)} look")
        out.append({"code": "check_suggested",
                    "message": f"{what} like a test, lint or typecheck. Mark checks with -c so a repair "
                               f"can't skip or change them without a person's approval: {suggestion}",
                    "steps": nums, "argv": argv})
    if config:
        how = "(included in the command above)" if looks else f"To protect them as well: {suggestion}"
        out.append({"code": "protect_suggested",
                    "message": f"Checks depend on files nothing protects: {', '.join(config)}. {how}",
                    "files": config, "argv": argv})
    return out


def _start_workflow(args, commands: List[str], once: List[bool], source: Optional[str],
                    check: Optional[List[bool]] = None, protect_globs: Optional[List[str]] = None) -> int:
    from . import jsonout, parser, protect, render, state

    json_mode = _json(args)
    cwd = os.getcwd()
    out_style, _ = _styles()
    check = check or [False] * len(commands)
    protect_globs = list(protect_globs or [])
    for g in protect_globs:
        why = protect.validate(g)
        if why:
            raise state.KinetError("usage_error", f"Can't protect '{g}': {why}.", 2,
                                 "Example: kinet run --protect 'tests/**' -s 'npm ci' -c 'npm test'")
    matched = protect.matching_files(cwd, protect_globs, limit=protect.MAX_FILES) if protect_globs else []
    if len(matched) > protect.MAX_FILES:
        raise state.KinetError("usage_error", f"--protect matches more than {protect.MAX_FILES} files; "
                                            "use narrower patterns.", 2)
    suggestions = _run_suggestions(cwd, commands, once, check, protect_globs, matched)
    dropped = _protection_dropped(state.find_replaced(cwd), commands, check, protect_globs)
    if dropped:
        suggestions.insert(0, dropped)
    if getattr(args, "dry_run", False):
        if json_mode:
            steps = [{"n": i, "cmd": c, "builtin": bool(parser.builtin(c)), "once": o, "check": k}
                     for i, (c, o, k) in enumerate(zip(commands, once, check), 1)]
            jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "run", "dry_run": True,
                          "cwd": cwd, "steps": steps, "protect": protect_globs, "protected_files": len(matched),
                          "warnings": suggestions, "next": []})
        else:
            render.emit(render.dry_run(out_style, commands, cwd, once, check, protect_globs, len(matched),
                                       suggestions))
        return 0

    previous = state.find_current(cwd)
    wf = state.Workflow.new(cwd, commands, source, once, check, protect_globs)
    if protect_globs:
        wf.protected = protect.snapshot(cwd, protect_globs, state.copies_dir(wf.id, create=True))
    if dropped:
        wf.audit.append({"at": state.now_iso(), "kind": "protection_dropped", "from": dropped["from"],
                         "checks": dropped["checks"], "protect": dropped["protect"], "approved": None})
    _apply_limits(args, wf)
    lock = state.WorkflowLock(wf.id).acquire()
    if getattr(args, "detach", False):
        return _run_detached(args, wf, lock)
    try:
        state.save(wf)
        header = render.run_header(out_style, wf)
        if suggestions:
            header = header[:-1] + render.warnings_lines(out_style, suggestions) + [""]
        if previous is not None:
            header = [out_style.gray(
                f"(Workflow {previous.id} was still waiting here; it stays in history. "
                f"Return to it with: kinet continue --id {previous.id})"
            )] + header
        return _execute(args, "run", wf, header, explicit=False, start_warnings=suggestions)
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
            raise state.KinetError("abandoned", f"Workflow {wf.id} was abandoned; it will not run again.", 3,
                                 "Start a new one with: kinet run '...'")
        if wf.state == "finished":
            if _json(args):
                jsonout.emit(jsonout.envelope("continue", True, wf, exit_code=0, time_saved_s=0.0))
            else:
                render.emit([f"Workflow {wf.id} already finished. Nothing to continue.", "",
                             "Next: kinet run '...'   (start a new workflow)"])
            return 0
        header = render.warnings_lines(out_style, wf.warnings) + render.continue_header(out_style, wf)
        return _execute(args, "continue", wf, header, explicit, resume=True)
    finally:
        lock.release()


def cmd_retry(args) -> int:
    from . import state

    if args.times < 1:
        raise state.KinetError("usage_error", "--times must be 1 or more.", 2)
    delay = parse_duration(args.delay) if args.delay else 0.0

    def edit(wf, explicit):
        if args.step is not None:
            step = state.get_step(wf, args.step)
        else:
            step = wf.problem_step()
            if step is None:
                raise state.KinetError("nothing_to_retry", "No step has failed, so there is nothing to retry.", 2,
                                     "To resume: kinet continue")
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
                raise state.KinetError("usage_error", f"Give the new command: kinet replace {step.n} '<cmd>'", 2)
            print(f"Edit step {step.n} (Enter to save and continue, Ctrl+C to cancel):", flush=True)
            try:
                cmd = menu.edit_line("> ", step.cmd)
            except KeyboardInterrupt:
                raise _cancelled()
            if cmd is None:
                raise _cancelled()
            cmd = cmd.strip()
        if not cmd:
            raise state.KinetError("usage_error", "The new command is empty.", 2,
                                 f"To skip the step instead: kinet skip {step.n}")
        if cmd == step.cmd:
            from . import jsonout

            if _json(args):
                jsonout.emit(jsonout.envelope("replace", True, wf, unchanged=True))
            else:
                render.emit([f"Step {step.n} is unchanged.", "", f"Next: kinet retry {step.n}"
                             + _styles()[0].gray("   (to run it again as it is)")])
            return None
        entry = state.edit_replace(wf, step.n, cmd)
        return {"lines": [render.edit_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "replace", edit)


def cmd_insert(args) -> int:
    from . import render, state

    cmd = " ".join(args.words).strip()
    if not cmd:
        raise state.KinetError("usage_error", "Give the command to insert.", 2,
                             "Example: kinet insert --before 2 'npm ci'")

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
        for i in entry.get("audit") or []:
            if isinstance(i, int) and 0 <= i < len(wf.audit):
                wf.audit[i]["undone"] = state.now_iso()
        return {"lines": [render.undo_line(_styles()[0], entry)], "entry": entry}

    return _repair(args, "undo", edit, auto_continue=False)


def _run_detached(args, wf, lock) -> int:
    from . import detach, jsonout, render, runner, state

    wf.state = "detached"
    wf.runner = {"pid": None, "detached": True}
    state.save(wf)

    def background() -> int:
        try:
            outcome = runner.Engine(wf, runner.UI(), json_mode=False, terminal=False, echo=False,
                                    detached=True).run()
            if getattr(args, "notify", False):
                runner.notify_outcome(wf, outcome)
            print(f"finished with exit code {outcome.exit_code}; state {wf.state}", flush=True)
            return outcome.exit_code
        finally:
            lock.release()

    if not detach.start(wf.id, lock, background):
        raise state.KinetError("detach_failed", "The background runner did not start.", 1,
                             f"Its log: {os.path.join(state.logs_dir(wf.id), 'runner.log')}")
    if _json(args):
        jsonout.emit(jsonout.envelope("run", True, state.load(wf.id), detached=True))
    else:
        render.emit(render.detached_header(_styles()[0], wf))
    return 0


def _pick_log_step(wf, n: Optional[int]):
    from . import state

    if n is not None:
        return state.get_step(wf, n)
    for want in (("running",), ("failed", "interrupted", "stalled")):
        for s in wf.steps:
            if s.status in want and s.log:
                return s
    logged = [s for s in wf.steps if s.log]
    if not logged:
        raise state.KinetError("no_log", "No step of this workflow has saved output yet.", 1)
    return max(logged, key=lambda s: s.finished_at or s.started_at or "")


def cmd_log(args) -> int:
    from . import jsonout, runner, state

    wf_id, _ = _resolve_recent(args)
    wf = state.load(wf_id)
    step = _pick_log_step(wf, args.step)
    if not step.log or not os.path.exists(step.log):
        raise state.KinetError("no_log", f"Step {step.n} has no saved output yet.", 1,
                             "Built-in cd/export steps and steps that have not run have none.")
    with open(step.log, "rb") as f:
        data = f.read()
    from . import protect, render

    if _json(args):
        jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "log", "step": step.n,
                      "path": step.log, "text": "\n".join(runner.clean_text(data)), "check_step": step.check,
                      "guard": protect.summary(wf), "warnings": [], "next": []})
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        guard = render.guard_lines(_styles()[1], wf)
        if guard:  # on stderr, so the step's own output can still be piped or saved as it was
            render.emit([""] + guard, sys.stderr)
    return 0


def cmd_pause(args) -> int:
    from . import jsonout, render, state

    wf_id, explicit = _resolve(args)
    wf = state.load(wf_id)
    hint = _id_hint(wf, explicit)
    running = state.is_locked(wf_id) and wf.state in ("running", "detached")
    if running:
        with state.open_private(state.pause_path(wf_id), "wb") as f:
            f.write(state.now_iso().encode())
    if _json(args):
        jsonout.emit(jsonout.envelope("pause", True, wf, bool(hint), pause_requested=running))
        return 0
    current = wf.resume_step()
    if running:
        now = f" (step {current.n}, {render.one_line(current.cmd)})" if current else ""
        render.emit([f"Asked workflow {wf.id} to pause after the step it is running{now}.", "",
                     f"Next: kinet status{hint}" + _styles()[0].gray("   (to see when it has stopped)")])
    else:
        render.emit([f"Workflow {wf.id} isn't running, so there is nothing to pause.", "",
                     f"Next: kinet continue{hint}" if not wf.closed else "Next: kinet history"])
    return 0


def cmd_abandon(args) -> int:
    from . import jsonout, render, state

    wf_id, explicit = _resolve(args)
    try:
        lock = state.WorkflowLock(wf_id).acquire()
    except state.LockedError as e:
        e.hint = "Pause it first with: kinet pause"
        raise
    try:
        wf = state.load(wf_id, holding_lock=True)
        _guard_abandon(args, wf)
        wf.state = "abandoned"
        state.save(wf)
    finally:
        lock.release()
    if _json(args):
        jsonout.emit(jsonout.envelope("abandon", True, wf))
    else:
        render.emit([f"Workflow {wf.id} abandoned. It stays in history but will not run again.", "",
                     "Next: kinet run '...'" + _styles()[0].gray("   (start a new one)")])
    return 0


def cmd_clean(args) -> int:
    import datetime as _dt
    import shutil

    from . import jsonout, render, state

    age = parse_duration(args.older_than)
    cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=age)
    old = []
    for wf in state.load_all():
        updated = state.parse_iso(wf.updated_at)
        if wf.closed and updated is not None and updated <= cutoff and not state.is_locked(wf.id):
            old.append(wf)
    known = set(state.list_ids())
    orphans = []
    for folder in ("logs", "copies"):
        root = os.path.join(state.state_home(), folder)
        if os.path.isdir(root):
            for name in os.listdir(root):
                path = os.path.join(root, name)
                if name not in known and os.path.isdir(path) and os.path.getmtime(path) <= cutoff.timestamp():
                    orphans.append(path)
    if not args.dry_run:
        for wf in old:
            state.remove_workflow(wf.id)
        for path in orphans:
            shutil.rmtree(path, ignore_errors=True)
    if _json(args):
        jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "clean", "dry_run": args.dry_run,
                      "removed": [w.id for w in old], "orphan_logs": orphans, "warnings": [], "next": []})
        return 0
    style = _styles()[0]
    if not old and not orphans:
        render.emit([f"Nothing to clean: no finished or abandoned workflows older than {args.older_than}.", "",
                     "Next: kinet history"])
        return 0
    verb = "Would delete" if args.dry_run else "Deleted"
    lines = [f"{verb} {len(old)} workflow{'s' if len(old) != 1 else ''} finished or abandoned more than "
             f"{args.older_than} ago" + (f", and {len(orphans)} leftover log folder{'s' if len(orphans) != 1 else ''}"
                                         if orphans else "") + "."]
    lines += [style.gray(f"  {w.id}  {w.state}  {render.short_path(w.cwd)}") for w in old]
    lines += ["", "Next: the same command without --dry-run" if args.dry_run else "Next: kinet history"]
    render.emit(lines)
    return 0


def cmd_doctor(args) -> int:
    import platform
    import shutil
    import stat as _stat

    from . import jsonout, render, state

    checks = []

    def check(status: str, name: str, detail: str) -> None:
        checks.append({"status": status, "name": name, "detail": detail})

    v = sys.version_info
    check("ok" if v >= (3, 9) else "fail", "python", f"Python {v.major}.{v.minor}.{v.micro} at {sys.executable}")
    system = platform.system()
    check("ok" if system in ("Darwin", "Linux") else "fail", "platform", f"{system} ({platform.machine()})")
    check("ok" if os.access("/bin/sh", os.X_OK) else "fail", "shell", "/bin/sh runs each step")

    home = state.state_home()
    if not os.path.exists(home):
        check("ok", "state_folder", f"{home} (will be created on first run)")
    else:
        mode = _stat.S_IMODE(os.stat(home).st_mode)
        probe = os.path.join(home, ".doctor-probe")
        try:
            with state.open_private(probe, "wb") as f:
                f.write(b"ok")
            os.unlink(probe)
            writable = True
        except OSError:
            writable = False
        if not writable:
            check("fail", "state_folder", f"{home} is not writable")
        elif mode & 0o077:
            check("warn", "state_folder", f"{home} can be read by other users (mode {mode:o}); fix: chmod 700 '{home}'")
        else:
            check("ok", "state_folder", f"{home} (private)")
        loose = []
        for root, _, files in os.walk(home):
            for name in files:
                path = os.path.join(root, name)
                try:
                    if _stat.S_IMODE(os.stat(path).st_mode) & 0o077:
                        loose.append(path)
                except OSError:
                    pass
        if loose:
            check("warn", "permissions", f"{len(loose)} file(s) readable by others, e.g. {loose[0]}; fix: chmod 600")
        else:
            check("ok", "permissions", "state files are private")

    damaged, repaired, running = [], [], []
    for wf_id in state.list_ids():
        try:
            with open(state.workflow_path(wf_id)) as f:
                before = __import__("json").load(f).get("state")
        except (OSError, ValueError):
            before = None
        try:
            wf = state.load(wf_id)  # repairs runners that died (stale locks)
        except state.KinetError:
            damaged.append(wf_id)
            continue
        if before in ("running", "detached") and wf.state == "interrupted":
            repaired.append(wf_id)
        elif wf.state in ("running", "detached"):
            running.append(wf_id)
    if damaged:
        check("warn", "workflows", f"{len(damaged)} unreadable workflow file(s): {', '.join(damaged[:3])}")
    if repaired:
        check("warn", "stale_locks", f"marked {len(repaired)} workflow(s) whose runner had stopped as interrupted: "
                                     f"{', '.join(repaired[:3])}")
    else:
        check("ok", "stale_locks", f"none ({len(running)} running now)")

    for cmd in ("kinet",):
        found = shutil.which(cmd)
        if not found:
            check("warn", cmd, f"'{cmd}' is not on PATH")
            continue
        try:
            with open(found, "rb") as f:
                ours = b"kinet_cli" in f.read(4096)
        except OSError:
            ours = False
        check("ok" if ours else "warn", cmd,
              found if ours else f"{found} is first on PATH but does not look like Kinet")
    check("ok" if shutil.which("git") else "warn", "git",
          "found (used to notice changed files)" if shutil.which("git") else "not found; staleness checks are off")
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    check("ok" if "utf" in enc else "warn", "encoding", f"output encoding {enc or 'unknown'}"
          + ("" if "utf" in enc else "; plain ASCII symbols will be used"))

    failed = any(c["status"] == "fail" for c in checks)
    if _json(args):
        jsonout.emit({"kinet": jsonout.SCHEMA, "ok": not failed, "command": "doctor", "checks": checks,
                      "warnings": [], "next": []})
    else:
        style = _styles()[0]
        mark = {"ok": style.green("✓" if style.unicode else "ok"), "warn": style.warn_mark(),
                "fail": style.fail_mark()}
        lines = [f"{mark[c['status']]} {c['name']:<13} {c['detail']}" for c in checks]
        problems = sum(1 for c in checks if c["status"] != "ok")
        lines += ["", "Everything looks fine." if not problems else
                  f"{problems} thing{'s' if problems != 1 else ''} to look at (above)."]
        render.emit(lines)
    return 1 if failed else 0


def _resolve_recent(args):
    """Like _resolve, but falls back to the newest workflow here even if it
    finished: exporting or explaining the version that worked must work."""
    from . import state
    from .context import same_dir

    try:
        return _resolve(args)
    except state.KinetError as e:
        if e.code != "no_workflow" or getattr(args, "id", None):
            raise
        last = next((w for w in state.load_all() if same_dir(w.cwd, os.getcwd())), None)
        if last is None:
            raise
        return last.id, True


def cmd_explain(args) -> int:
    from . import explain, jsonout, state

    wf_id, explicit = _resolve_recent(args)
    wf = state.load(wf_id)
    step = explain.pick_step(wf, args.step)
    facts = explain.facts(wf, step)
    if _json(args):
        out = jsonout.envelope("explain", True, wf, bool(_id_hint(wf, explicit)))
        out.update(facts)
        jsonout.emit(out)
    else:
        from . import render

        render.emit(explain.lines(_styles()[0], wf, facts))
    return 0


def cmd_export(args) -> int:
    from . import export, jsonout, render, state

    wf_id, _ = _resolve_recent(args)
    wf = state.load(wf_id)
    text, summary = export.build(wf, args.format or "sh")
    if _json(args):
        out = {"kinet": jsonout.SCHEMA, "ok": True, "command": "export", "workflow_id": wf.id,
               "script": text, "warnings": [], "next": []}
        out.update(summary)
        jsonout.emit(out)
        return 0
    sys.stdout.write(text)
    sys.stdout.flush()
    if not sys.stdout.isatty():
        err = _styles()[1]
        where = export.stdout_path()
        repaired = summary["repaired"]
        note = ""
        if repaired:
            first = repaired[0]
            note = (f" ({len(repaired)} repaired: step {first['n']} is now {render.one_line(first['cmd'])})"
                    if len(repaired) == 1 else f" ({len(repaired)} repaired)")
        mark = err.green("✓" if err.unicode else "ok")
        render.emit([f"{mark} Wrote {summary['steps']} step{'s' if summary['steps'] != 1 else ''}"
                     + (f" to {where}" if where else "") + note], sys.stderr)
    return 0


def cmd_save(args) -> int:
    from . import jsonout, render, state

    wf_id, _ = _resolve_recent(args)
    wf = state.load(wf_id)
    if os.path.exists(state.saved_path(args.name)):
        if not confirm(args, f"A step list is already saved as @{args.name}. Replace it?"):
            raise _cancelled()
    data = state.save_named(args.name, wf)
    skipped = [s.n for s in wf.steps if s.status == "skipped"]
    if _json(args):
        jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "save", "name": args.name,
                      "steps": data["steps"], "from": wf.id, "warnings": [],
                      "next": [{"action": "run", "argv": ["kinet", "run", "@" + args.name, "--json"]}]})
        return 0
    style = _styles()[0]
    n = len(data["steps"])
    lines = [f"{style.green('✓' if style.unicode else 'ok')} Saved {n} step{'s' if n != 1 else ''} as "
             f"@{args.name} (from workflow {wf.id})."]
    if skipped:
        lines.append(style.gray(f"  {render.steps_phrase(skipped).capitalize()} skipped, so not included."))
    lines += ["", f"Next: kinet run @{args.name}" + style.gray("   (in any folder)")]
    render.emit(lines)
    return 0


def cmd_last(args) -> int:
    from . import context, jsonout, parser, render, state

    cmd, path = context.last_command()
    if not cmd:
        raise state.KinetError(
            "no_history", "Couldn't find a command in your shell history.", 3,
            "Kinet reads $HISTFILE, ~/.zsh_history or ~/.bash_history. Many shells only save history\n"
            "when they exit; in zsh, 'setopt INC_APPEND_HISTORY' saves each command right away.")
    commands = parser.split_steps(cmd)
    style = _styles()[0]
    if not _json(args):
        width = len(str(len(commands)))
        render.emit([f"Last command in your shell history ({context.short_path(path)}):", f"    {render.one_line(cmd)}",
                     "", f"As {len(commands)} step{'s' if len(commands) != 1 else ''}:"]
                    + [f"  {str(i).rjust(width)}  {render.one_line(c)}" for i, c in enumerate(commands, 1)] + [""])
    if args.dry_run:
        if _json(args):
            jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "last", "dry_run": True,
                          "found": cmd, "history_file": path, "steps": commands, "warnings": [], "next": []})
        else:
            render.emit(["Nothing was run.", "Next: kinet last" + style.gray("   (to run it)")])
        return 0
    if not confirm(args, f"Run {'it' if len(commands) == 1 else 'them'} as a workflow in "
                         f"{context.short_path(os.getcwd())}?"):
        raise state.KinetError("cancelled", "Nothing was run.", 1)
    return _start_workflow(args, commands, [False] * len(commands), cmd)


def cmd_mcp(args) -> int:
    from . import mcp

    return mcp.serve()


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


def _stats():
    """Totals from stats.json: this calendar month (local time) and all time."""
    import datetime as _dt

    from . import state

    now = _dt.datetime.now().astimezone()
    month = {"workflows": 0, "repairs": 0, "saved_s": 0.0}
    total = {"workflows": 0, "repairs": 0, "saved_s": 0.0}
    for e in state.read_stats()["finished"]:
        when = state.parse_iso(e.get("at"))
        for bucket in (total, month) if when and when.astimezone().strftime("%Y-%m") == now.strftime("%Y-%m") \
                else (total,):
            bucket["workflows"] += 1
            bucket["repairs"] += int(e.get("repairs") or 0)
            bucket["saved_s"] += float(e.get("saved_s") or 0.0)
    for b in (month, total):
        b["saved_s"] = round(b["saved_s"], 1)
    return month, total


def cmd_history(args, limit: int = 20) -> int:
    from . import jsonout, render, state

    workflows = state.load_all()[:limit]
    stats = _stats() if getattr(args, "stats", False) else None
    if _json(args):
        out = {
            "kinet": jsonout.SCHEMA, "ok": True, "command": "history",
            "workflows": [{
                "id": w.id, "state": w.state, "cwd": w.cwd, "steps_done": w.done_count(),
                "steps_total": len(w.steps), "created_at": w.created_at, "updated_at": w.updated_at,
            } for w in workflows],
            "warnings": [], "next": [],
        }
        if stats:
            out["stats"] = {"this_month": stats[0], "all_time": stats[1], "estimate": True}
        jsonout.emit(out)
    else:
        out_style, _ = _styles()
        lines = render.history(out_style, workflows)
        if stats:
            lines = render.stats_lines(out_style, *stats) + [""] + lines
        render.emit(lines)
    return 0


def cmd_help(args) -> int:
    from . import render, state

    style = _styles()[0]
    topic = getattr(args, "topic", None)
    if not topic:
        render.emit(render.main_help(style))
    elif topic == "all":
        render.emit(render.help_all(style, COMMANDS, GROUPS))
    else:
        info = command_info(topic)
        if info is None:
            raise state.KinetError("usage_error", f"Kinet has no command '{topic}'.", 2, "See every command: kinet help all")
        parser = build_parser().kinet_commands[info[0]]  # type: ignore[attr-defined]
        render.emit(render.command_help(style, info, parser.format_help()))
    return 0


def cmd_prompt(args) -> int:
    """Never fails and never prompts: it runs inside the shell prompt."""
    from . import render, state

    try:
        wf = state.find_current(os.getcwd())
        text = render.prompt_segment(render.Style(sys.stdout), wf)
    except Exception:  # noqa: BLE001 - a broken prompt is worse than an empty one
        text = ""
    if text:
        print(text)
    return 0


def cmd_completions(args) -> int:
    from importlib import resources

    # One path piece per joinpath: Python 3.9 inside a zipapp accepts no more.
    script = resources.files(__package__).joinpath("completions").joinpath(f"kinet.{args.shell}").read_text(
        encoding="utf-8")
    sys.stdout.write(script)
    return 0


def cmd_complete(args) -> int:
    """Hidden helper for the completion scripts. Quiet and fast; never fails."""
    from . import render, state

    out: List[str] = []
    try:
        if args.what == "verbs":
            for name, aliases, _, summary, _ in COMMANDS:
                for v in [name] + aliases:
                    out.append(f"{v}\t{summary}" if args.describe else v)
        elif args.what == "steps":
            wf = state.find_current(os.getcwd()) if not getattr(args, "id", None) else state.load(args.id)
            if wf is not None:
                out = [f"{s.n}\t{render.one_line(s.cmd)}" for s in wf.steps]
        elif args.what == "ids":
            out = [w.id for w in state.load_all()[:20]]
        elif args.what == "flags" and args.arg:
            info = command_info(args.arg)
            if info is not None:
                parser = build_parser().kinet_commands[info[0]]  # type: ignore[attr-defined]
                out = sorted({o for a in parser._actions for o in a.option_strings if o.startswith("--")})
    except Exception:  # noqa: BLE001
        out = []
    if out:
        sys.stdout.write("\n".join(out) + "\n")
    return 0


def cmd_default(args) -> int:
    """Bare `kinet`: a guided menu in a terminal; otherwise status or how to start."""
    from . import jsonout, menu, render, state

    if getattr(args, "id", None):
        wf = state.load(args.id)
    else:
        wf = state.find_current(os.getcwd())
    if wf is not None and menu.interactive(_json(args)) and not state.is_locked(wf.id) and not wf.closed:
        return _guided_menu(args, wf)
    if wf is not None:
        return cmd_status(args)
    if _json(args):
        jsonout.emit({"kinet": jsonout.SCHEMA, "ok": True, "command": "status", "workflow": None,
                      "failed_step": None, "warnings": [], "next": jsonout.next_actions(None)})
    else:
        from . import context

        out_style, _ = _styles()
        try:
            last_cmd, _ = context.last_command()
        except Exception:  # noqa: BLE001 - a hint is never worth an error
            last_cmd = None
        render.emit(render.nothing_waiting(out_style, os.getcwd(), last_cmd))
    return 0


# ---------------------------------------------------------------------------
# Key menus (mockups 2 and 10). Each choice runs the same command a user
# could type, with menus inside it turned off; this loop shows the next one.


def _run_sub(parent, argv: List[str]) -> int:
    from . import parser as step_parser
    from . import render
    from .state import KinetError

    if getattr(parent, "notify", False) and argv[0] in ("continue", "replace", "insert", "skip", "retry"):
        argv = argv + ["--notify"]
    err_style = _styles()[1]
    try:
        sub_args = build_parser().parse_args(argv)
        sub_args.raw_argv = argv
        sub_args.no_menu = True
        sub_args.menu_follows = True
        return sub_args.func(sub_args)
    except step_parser.ParseError as e:
        render.emit(render.parse_error(err_style, e), sys.stderr)
        return 2
    except KinetError as e:
        render.emit(e.lines if e.lines else render.error(err_style, e), sys.stderr)
        return e.exit_code


def _ask_new_step(n: int) -> Optional[str]:
    from . import menu

    print(f"Insert a step before step {n} (Enter to add and continue, Ctrl+C to cancel):", flush=True)
    try:
        text = menu.edit_line("> ", "")
    except KeyboardInterrupt:
        return None
    return (text or "").strip() or None


def _menu_action(args, wf, key: str) -> Optional[int]:
    """Run a menu choice. Returns an exit code, or None to show the menu again."""
    from . import state

    step = wf.problem_step() or wf.resume_step()
    n = str(step.n) if step is not None else None
    ident = ["--id", wf.id]
    if key == "c":
        return _run_sub(args, ["continue"] + ident)
    if key == "r" and n:
        return _run_sub(args, ["replace", n] + ident)
    if key == "s" and n:
        return _run_sub(args, ["skip", n] + ident)
    if key == "i" and n:
        text = _ask_new_step(step.n)
        return None if text is None else _run_sub(args, ["insert", "--before", n] + ident + ["--", text])
    if key == "u" and wf.edits:
        _run_sub(args, ["undo"] + ident)
        return None
    if key == "l":
        _run_sub(args, ["log"] + ([n] if n else []) + ident)
        return None
    if key == "e":
        _run_sub(args, ["explain"] + ([n] if n and step.status != "pending" else []) + ident)
        return None
    if key == "x":
        _run_sub(args, ["export"] + ident)
        return None
    if key == "h":
        _run_sub(args, ["history"])
        return None
    if key == "?":
        _run_sub(args, ["help", "all"])
        return None
    return None


def _after_action(args, wf_id: str, code: int) -> int:
    """After a menu choice ran steps: offer the failure menu again if it failed."""
    from . import menu, state

    try:
        wf = state.load(wf_id)
    except state.KinetError:
        return code
    problem = wf.problem_step()
    if wf.state == "failed" and problem is not None and problem.status in ("failed", "stalled") \
            and menu.interactive() and code not in (4, 7, 130, 143):
        return _failure_menu(args, wf_id, code)
    return code


def _failure_menu(args, wf_id: str, code: int) -> int:
    from . import menu, render, state

    style = _styles()[0]
    keys = [("c", "continue"), ("r", "replace"), ("i", "insert"), ("s", "skip"), ("e", "explain"), ("q", "quit")]
    while True:
        print("", flush=True)
        print(render.failure_menu(style, keys), flush=True)
        key = menu.read_key("> ")
        if key == "q":
            return code
        wf = state.load(wf_id)
        if key not in dict(keys):
            continue
        result = _menu_action(args, wf, key)
        if result is not None:
            return _after_action(args, wf_id, result)


def _guided_menu(args, wf) -> int:
    from . import menu, render

    style = _styles()[0]
    while True:
        step = wf.problem_step() or wf.resume_step()
        keys = []
        if step is not None:
            keys += [("c", f"Continue from step {step.n}"), ("r", f"Replace step {step.n}"),
                     ("i", f"Insert a step before {step.n}"), ("s", f"Skip step {step.n}")]
            if wf.problem_step() is not None:
                keys.append(("e", "Explain the failure"))
            keys.append(("x", "Export as a script"))
            if step.log:
                keys.append(("l", f"Show step {step.n}'s output"))
        else:
            keys.append(("c", "Finish the workflow"))
        if wf.edits:
            keys.append(("u", "Undo the last repair"))
        keys += [("h", "History"), ("?", "All commands"), ("q", "Quit")]
        render.emit(render.guided_menu(style, wf, keys))
        key = menu.read_key("Choose: ")
        if key == "q":
            return 0
        if key not in dict(keys):
            from . import state

            wf = state.load(wf.id)
            continue
        result = _menu_action(args, wf, key)
        if result is not None:
            return _after_action(args, wf.id, result)
        from . import state

        print("", flush=True)
        wf = state.load(wf.id)


# ---------------------------------------------------------------------------


def _verb_index(argv: List[str]) -> Optional[int]:
    """Position of the command word (skipping top-level options)."""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--id":
            i += 2
            continue
        if a == "--":
            return i + 1 if i + 1 < len(argv) else None
        if not a.startswith("-"):
            return i
        i += 1
    return None


def _guess_command(argv: List[str]) -> Optional[str]:
    i = _verb_index(argv)
    return argv[i] if i is not None else None


def _correct_typo(argv: List[str], json_mode: bool) -> List[str]:
    """Mockup 13: suggest the closest command; never run a guess without asking."""
    import difflib
    import shlex
    import shutil

    from . import menu
    from .state import KinetError

    i = _verb_index(argv)
    if i is None:
        return argv
    word = argv[i]
    verbs = all_verbs()
    if word in verbs or word == "__complete":
        return argv
    guess = difflib.get_close_matches(word, verbs, n=1, cutoff=0.75)
    if guess:
        question = f"Kinet has no command '{word}'. Did you mean {guess[0]}?"
        if menu.interactive(json_mode):
            if menu.ask_yes_no(question, default=True):
                return argv[:i] + [guess[0]] + argv[i + 1:]
            raise KinetError("usage_error", f"Kinet has no command '{word}'.", 2, "See every command: kinet help all")
        fixed = ["kinet"] + argv[:i] + [guess[0]] + argv[i + 1:]
        raise KinetError("unknown_command", question, 2, "Try: " + " ".join(shlex.quote(a) for a in fixed),
                       next=[{"action": "suggestion", "argv": [a for a in fixed if a != "--json"] + ["--json"]}])
    rest = argv[i:]
    if " " in word or shutil.which(word):
        hint = "To run it as a step: kinet run " + shlex.quote(" ".join(rest))
    else:
        hint = "See every command: kinet help all"
    raise KinetError("unknown_command", f"Kinet has no command '{word}'.", 2, hint)


def main(argv: Optional[List[str]] = None) -> int:
    if sys.platform.startswith("win") or os.name == "nt":
        sys.stderr.write("Kinet does not support Windows yet. It runs on macOS and Linux.\n")
        return 1

    from . import jsonout, parser, render
    from .state import KinetError

    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv or "--events" in argv
    command = _guess_command(argv)
    _, err_style = _styles()
    try:
        argv = _correct_typo(argv, json_mode)
        args = build_parser().parse_args(argv)
        args.raw_argv = argv
        if getattr(args, "events", False):
            args.json = True  # never prompt; machine output only
        command = getattr(args, "canonical", None) or ("status" if not getattr(args, "verb", None) else command)
        func = getattr(args, "func", cmd_default)
        code = func(args)
        if getattr(args, "offer_menu", False):
            code = _failure_menu(args, args.wf_id_ran, code)
        return code
    except parser.ParseError as e:
        if json_mode:
            jsonout.emit(jsonout.parse_error(command, e))
        else:
            render.emit(render.parse_error(err_style, e), sys.stderr)
        return 2
    except KinetError as e:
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

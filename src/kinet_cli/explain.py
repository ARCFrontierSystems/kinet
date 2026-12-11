"""`kinet explain`: a compact failure summary for people (mockup 15) and agents."""

from __future__ import annotations

import subprocess
from typing import Any, Dict, List, Optional

from . import context, render
from .state import KinetError, Step, Workflow

ERROR_LINES = 5


def _uncommitted(cwd: str) -> Optional[int]:
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return len([line for line in out.stdout.decode("utf-8", "replace").splitlines() if line.strip()])


def pick_step(wf: Workflow, n: Optional[int]) -> Step:
    from .state import get_step

    if n is not None:
        return get_step(wf, n)
    stop = wf.guard_stop or {}
    if isinstance(stop.get("step"), int) and 1 <= stop["step"] <= len(wf.steps):
        return wf.steps[stop["step"] - 1]  # stopped because it changed protected files
    step = wf.problem_step()
    if step is None:
        what = "finished" if wf.state == "finished" else "has no failed step"
        raise KinetError("nothing_to_explain", f"Workflow {wf.id} {what}; there is no failure to explain.", 2,
                       "See every step with: kinet status")
    return step


def facts(wf: Workflow, step: Step) -> Dict[str, Any]:
    """Everything explain shows, as data (this is also the --json body)."""
    from .cli import _stale_steps  # same check `continue` uses

    ctx = context.git_context(wf.cwd) if wf.cwd else {}
    stale, head_changed = _stale_steps(wf)
    git: Optional[Dict[str, Any]] = None
    if ctx:
        git = {
            "branch": context.git_branch(wf.cwd),
            "head": ctx.get("git_head"),
            "uncommitted_files": _uncommitted(wf.cwd),
            "changed_since_steps": stale,
            "head_changed": head_changed,
        }
    tail = [x for x in (step.stderr_tail or "").split("\n") if x.strip()]
    stopped = bool(wf.guard_stop) and wf.guard_stop.get("step") == step.n
    return {
        "failed_step": step.n,
        "status": step.status,
        "cmd": step.cmd,
        "exit": step.exit,
        "duration_s": step.duration_s,
        "note": step.note,
        "stderr_tail": step.stderr_tail,
        "last_error_lines": tail[-ERROR_LINES:],
        "log": step.log,
        "git_changes": git,
        "cwd": wf.cwd,
        "done_steps": [{"n": s.n, "cmd": s.cmd} for s in wf.steps if s.status == "done"],
        "skipped_steps": [{"n": s.n, "cmd": s.cmd} for s in wf.steps if s.status == "skipped"],
        "remaining_steps": [{"n": s.n, "cmd": s.cmd} for s in wf.steps
                            if s.status not in ("done", "skipped") and s.n != step.n],
        "repairs": len(wf.edits),
        "check_step": step.check,
        "stopped_for": "protected_files_changed" if stopped else None,
        "protected_changes": (wf.guard_stop or {}).get("files") if stopped else None,
        "guard": _guard(wf),
        "checks_weakened": _guard(wf)["summary"],
    }


def _guard(wf: Workflow) -> Dict[str, Any]:
    from . import protect

    return protect.summary(wf)


def _step_list(items: List[Dict[str, Any]], dash: str) -> str:
    if not items:
        return "none"
    if len(items) == 1:
        return f"{items[0]['n']} ({render.one_line(items[0]['cmd'])})"
    return render.fmt_ranges([i["n"] for i in items], dash)


def _stop_lines(style: "render.Style", wf: Workflow, f: Dict[str, Any]) -> List[str]:
    from . import protect, state

    changes = f["protected_changes"] or {}
    n = protect.count(changes)
    out = [f"Step {f['failed_step']} of {len(wf.steps)} changed {n} protected file{'s' if n != 1 else ''} and the "
           f"run stopped: {render.one_line(f['cmd'])}",
           "It was added or edited by a repair, so the change needs a person's approval."]
    out += protect.change_lines(changes, indent="  ")
    diff = protect.diff_lines(wf.cwd, state.copies_dir(wf.id), wf.protected, changes, indent="  ")
    if diff:
        out += [""] + diff
    out += [f"Directory: {context.short_path(f['cwd'])}"]
    out += render.guard_lines(style, wf)
    out += ["", "Next: kinet continue   (in a terminal: you will be asked to approve, or put the files back first)",
            "For an AI assistant: kinet explain --json"]
    return out


def lines(style: "render.Style", wf: Workflow, f: Dict[str, Any]) -> List[str]:
    if f.get("stopped_for") == "protected_files_changed":
        return _stop_lines(style, wf, f)
    verb = {"failed": "failed", "stalled": "stalled", "interrupted": "was interrupted"}.get(f["status"], f["status"])
    how = []
    if f["exit"] is not None:
        how.append(f"exit {f['exit']}")
    if f["note"]:
        how.append(f["note"])
    if f["duration_s"] is not None:
        how.append(render.fmt_duration(f["duration_s"]))
    out = [f"Step {f['failed_step']} of {len(wf.steps)} {verb}: {render.one_line(f['cmd'])}"
           + (f"   ({', '.join(how)})" if how else "")]
    where = f"Directory: {context.short_path(f['cwd'])}"
    git = f["git_changes"]
    if git:
        g = f"{git['branch'] or 'detached'} @ {git['head'][:7]}" if git["head"] else "no commits yet"
        if git["uncommitted_files"]:
            g += f", {git['uncommitted_files']} uncommitted file{'s' if git['uncommitted_files'] != 1 else ''}"
        if git["changed_since_steps"]:
            g += f", changed since {render.steps_phrase(git['changed_since_steps'], style.dash)} finished"
        where += f"   Git: {g}"
    out.append(where)
    if f["last_error_lines"]:
        out.append("Last error lines:" if f["status"] == "failed" else "Last lines printed:")
        out += [f"  {x}" for x in f["last_error_lines"]]
    elif f["status"] == "failed":
        out.append("It printed nothing.")
    out.append(f"Done: {_step_list(f['done_steps'], style.dash)}   "
               f"Still to run: {_step_list(f['remaining_steps'], style.dash)}")
    if f["log"]:
        out.append(style.gray(f"Full output: kinet log {f['failed_step']}"))
    out += render.guard_lines(style, wf)
    out += ["", "For an AI assistant: kinet explain --json"]
    return out

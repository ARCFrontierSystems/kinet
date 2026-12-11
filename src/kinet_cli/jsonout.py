"""Machine-readable output.

With --json every command prints exactly one JSON object to stdout and
nothing else. `"kinet": 1` is the schema version: within version 1
fields may be added, never removed or renamed.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from . import parser, runner, state
from .state import KinetError, Workflow

SCHEMA = state.SCHEMA


def _argv(*parts: str, wf_id: Optional[str] = None) -> List[str]:
    argv = ["kinet", *parts]
    if wf_id:
        argv += ["--id", wf_id]
    return argv + ["--json"]


def ask_user(wf: Workflow, explicit_id: bool = False) -> Dict[str, Any]:
    argv = ["kinet", "continue"] + (["--id", wf.id] if explicit_id else [])
    return {"action": "ask_user", "argv": argv,
            "message": "Stop and ask the user. Only a person at an interactive terminal can approve this; "
                       "--yes, --json and MCP cannot."}


def next_actions(wf: Optional[Workflow], explicit_id: bool = False,
                 refused_step: Optional[int] = None, protected_step: Optional[int] = None) -> List[Dict[str, Any]]:
    """Commands an agent can run next. Only commands that exist are listed."""
    if wf is None:
        return [{"action": "run", "argv": ["kinet", "run", "<cmd && cmd>", "--json"]}]
    if protected_step is not None:
        return [ask_user(wf, explicit_id)]
    wf_id = wf.id if explicit_id else None
    if refused_step is not None:
        n = str(refused_step)
        return [
            {"action": "skip", "argv": _argv("skip", n, wf_id=wf_id)},
            {"action": "rerun", "argv": _argv("rerun", n, "--force-once", "--yes", wf_id=wf_id)},
        ]
    if wf.state in ("running", "detached"):
        return [{"action": "status", "argv": _argv("status", wf_id=wf_id)}]
    if wf.state in ("finished", "abandoned"):
        return []
    step = wf.problem_step() or wf.resume_step()
    actions = [{"action": "continue", "argv": _argv("continue", wf_id=wf_id)}]
    if step is not None:
        n = str(step.n)
        actions += [
            {"action": "replace", "argv": _argv("replace", n, "<cmd>", wf_id=wf_id)},
            {"action": "insert", "argv": _argv("insert", "--before", n, "<cmd>", wf_id=wf_id)},
            {"action": "skip", "argv": _argv("skip", n, wf_id=wf_id)},
        ]
    actions.append({"action": "status", "argv": _argv("status", wf_id=wf_id)})
    return actions


def envelope(command: str, ok: bool, wf: Optional[Workflow] = None, explicit_id: bool = False,
             warnings: Optional[List[Dict[str, str]]] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kinet": SCHEMA, "ok": ok, "command": command}
    if wf is not None:
        out["workflow"] = wf.public()
        problem = wf.problem_step()
        out["failed_step"] = problem.n if problem else None
    out["warnings"] = list(wf.warnings if wf is not None else []) + list(warnings or [])
    out["next"] = (next_actions(wf, explicit_id, extra.pop("refused_step", None), extra.pop("protected_step", None))
                   if wf is not None else [])
    if wf is not None:
        from . import protect

        out["guard"] = protect.summary(wf)
    out.update(extra)
    return out


def run_result(command: str, wf: Workflow, outcome: runner.Outcome, explicit_id: bool = False) -> Dict[str, Any]:
    return envelope(
        command,
        wf.state == "finished",
        wf,
        explicit_id,
        warnings=outcome.warnings,
        exit_code=outcome.exit_code,
        time_saved_s=outcome.time_saved_s,
        refused_step=outcome.refused_step,
        protected_step=outcome.protected_step,
    )


def error(command: Optional[str], err: KinetError, **extra: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {"code": err.code, "message": err.message}
    if err.hint:
        body["hint"] = err.hint
    body.update(getattr(err, "details", None) or {})
    body.update(extra)
    out: Dict[str, Any] = {"kinet": SCHEMA, "ok": False, "command": command, "error": body}
    out["warnings"] = list(getattr(err, "warnings", None) or [])
    out["next"] = list(getattr(err, "next", None) or [])
    return out


def parse_error(command: Optional[str], err: parser.ParseError) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "code": "unsupported_syntax",
        "message": f"Kinet can't split this safely: {err.message}",
        "found": err.found,
    }
    if err.segments:
        body["suggestion"] = ["kinet", "run"] + [x for s in err.segments for x in ("-s", s)] + ["--json"]
    return {"kinet": SCHEMA, "ok": False, "command": command, "error": body}


def emit(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class EventsUI(runner.UI):
    """`--events`: one JSON object per line on stdout as things happen.

    Events: step_started, step_output (a chunk of text), step_finished,
    step_stalled, workflow_finished (which carries the final --json result).
    """

    def __init__(self, wf: Workflow):
        import codecs

        self.wf = wf
        self._decoder_factory = codecs.getincrementaldecoder("utf-8")
        self._decoder = self._decoder_factory("replace")

    def emit(self, event: str, **data: Any) -> None:
        line = {"kinet": SCHEMA, "event": event, "workflow": self.wf.id, "time": state.now_iso()}
        line.update(data)
        sys.stdout.write(json.dumps(line, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def step_start(self, wf: Workflow, step) -> None:
        self._decoder = self._decoder_factory("replace")
        self.emit("step_started", step=step.n, cmd=step.cmd, attempt=step.attempts)

    def output(self, wf: Workflow, step, chunk: bytes) -> None:
        text = self._decoder.decode(chunk)
        if text:
            self.emit("step_output", step=step.n, data=text)

    def step_end(self, wf: Workflow, step) -> None:
        rest = self._decoder.decode(b"", final=True)
        if rest:
            self.emit("step_output", step=step.n, data=rest)
        if step.status == "stalled":
            tail = [x for x in (step.stderr_tail or "").split("\n") if x.strip()]
            self.emit("step_stalled", step=step.n, note=step.note, last_line=tail[-1] if tail else None)
        self.emit("step_finished", step=step.n, status=step.status, exit=step.exit, duration_s=step.duration_s,
                  note=step.note)

    def finished(self, result: Dict[str, Any]) -> None:
        wf = result.get("workflow") or {}
        self.emit("workflow_finished", state=wf.get("state"), exit_code=result.get("exit_code"),
                  failed_step=result.get("failed_step"), result=result)

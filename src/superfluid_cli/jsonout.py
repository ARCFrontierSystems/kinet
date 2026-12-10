"""Machine-readable output.

With --json every command prints exactly one JSON object to stdout and
nothing else. `"superfluid": 1` is the schema version: within version 1
fields may be added, never removed or renamed.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from . import parser, runner, state
from .state import SflError, Workflow

SCHEMA = state.SCHEMA


def _argv(*parts: str, wf_id: Optional[str] = None) -> List[str]:
    argv = ["sfl", *parts]
    if wf_id:
        argv += ["--id", wf_id]
    return argv + ["--json"]


def next_actions(wf: Optional[Workflow], explicit_id: bool = False) -> List[Dict[str, Any]]:
    """Commands an agent can run next. Only commands that exist are listed."""
    if wf is None:
        return [{"action": "run", "argv": ["sfl", "run", "<cmd && cmd>", "--json"]}]
    wf_id = wf.id if explicit_id else None
    if wf.state in ("failed", "interrupted", "paused", "stalled"):
        return [
            {"action": "continue", "argv": _argv("continue", wf_id=wf_id)},
            {"action": "status", "argv": _argv("status", wf_id=wf_id)},
        ]
    if wf.state in ("running", "detached"):
        return [{"action": "status", "argv": _argv("status", wf_id=wf_id)}]
    return []


def envelope(command: str, ok: bool, wf: Optional[Workflow] = None, explicit_id: bool = False,
             warnings: Optional[List[Dict[str, str]]] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"superfluid": SCHEMA, "ok": ok, "command": command}
    if wf is not None:
        out["workflow"] = wf.public()
        problem = wf.problem_step()
        out["failed_step"] = problem.n if problem else None
    out["warnings"] = list(wf.warnings if wf is not None else []) + list(warnings or [])
    out["next"] = next_actions(wf, explicit_id) if wf is not None else []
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
    )


def error(command: Optional[str], err: SflError, **extra: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {"code": err.code, "message": err.message}
    if err.hint:
        body["hint"] = err.hint
    body.update(extra)
    return {"superfluid": SCHEMA, "ok": False, "command": command, "error": body}


def parse_error(command: Optional[str], err: parser.ParseError) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "code": "unsupported_syntax",
        "message": f"Superfluid can't split this safely: {err.message}",
        "found": err.found,
    }
    if err.segments:
        body["suggestion"] = ["sfl", "run"] + [x for s in err.segments for x in ("-s", s)] + ["--json"]
    return {"superfluid": SCHEMA, "ok": False, "command": command, "error": body}


def emit(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

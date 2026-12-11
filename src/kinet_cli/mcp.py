"""`kinet mcp`: a Model Context Protocol server on stdin/stdout.

JSON-RPC 2.0, one message per line, standard library only. Implements
`initialize`, `tools/list`, `tools/call` (and `ping`). Every tool runs the same
code as the matching CLI command with --json and returns the same envelope,
as text content and as structuredContent. Nothing ever prompts: a step that
needs confirmation comes back as a `needs_confirmation` error, and the agent
can call again with `yes: true`.

stdout carries only protocol messages. Step output goes to stderr (and to the
step logs); steps get /dev/null as stdin, so they can never read the
protocol stream.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

from . import __version__

PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "Kinet runs a sequence of shell commands and saves progress after every step. When a step fails, "
    "read failed_step and next in the result, repair with replace/insert/skip/retry, and the workflow "
    "continues from the failed step; earlier successful steps are not rerun. Pass cwd as your project folder. "
    "If a result has error code protected_files_changed or check_step_protected (exit 8), stop and ask the "
    "user: only a person at a terminal can approve changing protected files or weakening a check step."
)

_CWD = {"type": "string", "description": "Project folder to run in (default: the server's folder)."}
_ID = {"type": "string", "description": "Workflow id; default is the newest unfinished workflow in cwd."}
_STEP = {"type": "integer", "minimum": 1, "description": "Step number (default: the failed step)."}
_YES = {"type": "boolean", "description": "Accept a side-effect or run-once confirmation."}
_NO_RUN = {"type": "boolean", "description": "Make the change but do not continue running."}
_STALL = {"type": "string", "description": "Stop a step after this long with no output, e.g. 2m (default 10m)."}
_TIMEOUT = {"type": "string", "description": "Stop a step after this long in total, e.g. 1h."}


def _tool(name: str, description: str, props: Dict[str, Any], required: Optional[List[str]] = None):
    schema: Dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


TOOLS = [
    _tool("run", "Start a workflow. Give `command` (steps joined with &&) or `steps` (one command per item). "
                 "Returns when it finishes or a step fails.",
          {"command": {"type": "string", "description": "e.g. npm install && npm run build && npm test"},
           "steps": {"type": "array", "items": {"type": "string"}, "description": "One command per step."},
           "once": {"type": "array", "items": {"type": "integer"},
                    "description": "Step numbers (in `steps`) that must never start twice, e.g. a publish."},
           "checks": {"type": "array", "items": {"type": "integer"},
                      "description": "Step numbers (in `steps`) that are checks (tests, lint, typecheck). "
                                     "Skipping or changing a check later needs the user's approval."},
           "protect": {"type": "array", "items": {"type": "string"},
                       "description": "Files repairs must not change, e.g. tests/** or *.test.ts. Changing "
                                      "them later needs the user's approval."},
           "cwd": _CWD, "stall": _STALL, "timeout": _TIMEOUT}),
    _tool("status", "Show every step of a workflow: state, exit code, duration, last output lines.",
          {"cwd": _CWD, "id": _ID}),
    _tool("explain", "Compact failure summary: failed step, exit code, last error lines, git changes, "
                     "done and remaining steps.",
          {"cwd": _CWD, "id": _ID, "step": _STEP}),
    _tool("replace", "Change a step's command, then continue from it.",
          {"cmd": {"type": "string"}, "step": _STEP, "cwd": _CWD, "id": _ID, "yes": _YES, "no_run": _NO_RUN,
           "stall": _STALL, "timeout": _TIMEOUT}, ["cmd"]),
    _tool("insert", "Add a step (default: before the failed step), then continue.",
          {"cmd": {"type": "string"}, "before": {"type": "integer", "minimum": 1},
           "after": {"type": "integer", "minimum": 1}, "cwd": _CWD, "id": _ID, "yes": _YES, "no_run": _NO_RUN,
           "stall": _STALL, "timeout": _TIMEOUT}, ["cmd"]),
    _tool("skip", "Mark a step skipped (default: the failed step), then continue.",
          {"step": _STEP, "cwd": _CWD, "id": _ID, "yes": _YES, "no_run": _NO_RUN,
           "stall": _STALL, "timeout": _TIMEOUT}),
    _tool("retry", "Run the failed step (or `step`) again, then continue. Tries more than once only if "
                   "`times` > 1.",
          {"step": _STEP, "times": {"type": "integer", "minimum": 1},
           "delay": {"type": "string", "description": "Wait between tries, e.g. 10s."},
           "cwd": _CWD, "id": _ID, "yes": _YES, "no_run": _NO_RUN, "stall": _STALL, "timeout": _TIMEOUT}),
    _tool("continue", "Resume from the first step that is not done or skipped.",
          {"cwd": _CWD, "id": _ID, "yes": _YES, "stall": _STALL, "timeout": _TIMEOUT}),
    _tool("export", "The repaired steps as a shell script (sh) or Markdown (md).",
          {"format": {"type": "string", "enum": ["sh", "md"]}, "cwd": _CWD, "id": _ID}),
]
_TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    pass


def _common(a: Dict[str, Any], argv: List[str], *flags: str) -> None:
    if a.get("id"):
        argv += ["--id", str(a["id"])]
    if "yes" in flags and a.get("yes"):
        argv.append("--yes")
    if "no_run" in flags and a.get("no_run"):
        argv.append("--no-run")
    for key in ("stall", "timeout"):
        if key in flags and a.get(key) is not None:
            argv += [f"--{key}", str(a[key])]


def tool_argv(name: str, a: Dict[str, Any]) -> List[str]:
    """Translate a tool call into the equivalent CLI arguments."""
    limits = ("stall", "timeout")
    if name == "run":
        argv = ["run"]
        _common(a, argv, *limits)
        if a.get("command") and a.get("steps"):
            raise ToolError("Give either `command` or `steps`, not both.")
        for glob in a.get("protect") or []:
            argv.append(f"--protect={glob}")
        if a.get("command"):
            if a.get("checks") or a.get("once"):
                raise ToolError("`checks` and `once` need `steps` (one command per item), not `command`.")
            return argv + ["--", str(a["command"])]
        steps = a.get("steps") or []
        if not steps:
            raise ToolError("Give `command` or `steps`.")
        once = set(a.get("once") or [])
        checks = set(a.get("checks") or [])
        if once & checks:
            raise ToolError("A step can't be both in `once` and in `checks`.")
        for i, cmd in enumerate(steps, 1):
            flag = "--once" if i in once else ("--check" if i in checks else "--step")
            argv.append(f"{flag}={cmd}")
        return argv
    if name in ("status", "continue"):
        argv = [name]
        _common(a, argv, "yes", *limits)
        return argv
    if name == "explain":
        argv = ["explain"]
        _common(a, argv)
        return argv + ([str(a["step"])] if a.get("step") else [])
    if name == "export":
        argv = ["export", "--md" if a.get("format") == "md" else "--sh"]
        _common(a, argv)
        return argv
    if name in ("skip", "retry"):
        argv = [name]
        _common(a, argv, "yes", "no_run", *limits)
        if name == "retry":
            if a.get("times"):
                argv += ["--times", str(a["times"])]
            if a.get("delay"):
                argv += ["--delay", str(a["delay"])]
        return argv + ([str(a["step"])] if a.get("step") else [])
    if name == "replace":
        argv = ["replace"]
        _common(a, argv, "yes", "no_run", *limits)
        return argv + ["--"] + ([str(a["step"])] if a.get("step") else []) + [str(a["cmd"])]
    if name == "insert":
        argv = ["insert"]
        _common(a, argv, "yes", "no_run", *limits)
        if a.get("before") and a.get("after"):
            raise ToolError("Give `before` or `after`, not both.")
        if a.get("before"):
            argv += ["--before", str(a["before"])]
        if a.get("after"):
            argv += ["--after", str(a["after"])]
        return argv + ["--", str(a["cmd"])]
    raise ToolError(f"Unknown tool: {name}")


def call_tool(name: str, arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    """Run one tool in-process; returns (the --json envelope, exit code)."""
    from . import cli

    if name not in _TOOL_NAMES:
        raise ToolError(f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise ToolError("`arguments` must be an object.")
    argv = tool_argv(name, arguments)
    argv.insert(1, "--json")
    cwd = arguments.get("cwd") or os.getcwd()
    if not os.path.isdir(cwd):
        raise ToolError(f"cwd is not a folder: {cwd}")
    buf = io.StringIO()
    old_cwd = os.getcwd()
    old_mode = cli._MCP_MODE
    os.chdir(cwd)
    cli._MCP_MODE = True  # a tool call can never approve a protected change
    try:
        with contextlib.redirect_stdout(buf):
            code = cli.main(argv)
    finally:
        cli._MCP_MODE = old_mode
        os.chdir(old_cwd)
    text = buf.getvalue().strip()
    try:
        envelope = json.loads(text.splitlines()[-1]) if text else None
    except ValueError:
        envelope = None
    if not isinstance(envelope, dict):
        envelope = {"kinet": 1, "ok": False, "command": name,
                    "error": {"code": "internal_error", "message": "The command produced no JSON result."}}
    return envelope, code


def _result(envelope: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(envelope, ensure_ascii=False)}],
        "structuredContent": envelope,
        "isError": "error" in envelope,
    }


def handle(message: Any) -> Optional[Dict[str, Any]]:
    """Answer one JSON-RPC message (None for notifications)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return _error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid request")
    method = message["method"]
    msg_id = message.get("id")
    is_notification = "id" not in message
    params = message.get("params") or {}
    try:
        if method == "initialize":
            wanted = params.get("protocolVersion")
            result: Dict[str, Any] = {
                "protocolVersion": wanted if wanted in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "kinet", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            if name not in _TOOL_NAMES:
                return None if is_notification else _error(msg_id, -32602, f"Unknown tool: {name}")
            try:
                envelope, _ = call_tool(name, params.get("arguments") or {})
            except ToolError as e:
                envelope = {"kinet": 1, "ok": False, "command": name,
                            "error": {"code": "invalid_arguments", "message": str(e)}}
            result = _result(envelope)
        elif method.startswith("notifications/"):
            return None
        else:
            return None if is_notification else _error(msg_id, -32601, f"Method not found: {method}")
    except Exception as e:  # noqa: BLE001 - one bad call must not stop the server
        return None if is_notification else _error(msg_id, -32603, f"Internal error: {e}")
    return None if is_notification else {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    out = stdout or sys.stdout  # keep the real stdout: tool calls redirect sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply: Optional[Dict[str, Any]] = _error(None, -32700, "Parse error")
        else:
            reply = handle(message)
        if reply is not None:
            out.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out.flush()
    return 0

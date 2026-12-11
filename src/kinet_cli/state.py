"""Workflow model, atomic JSON storage, locks and lifetime stats.

Layout of the state folder:

    workflows/<id>.json      the workflow (written atomically)
    workflows/<id>.json.bak  the previous good version
    workflows/<id>.lock      held with flock by whichever process runs it
    stats.json               totals of time not rerun
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import secrets
import string
import time
from dataclasses import dataclass, field, fields
from typing import Any, Dict, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # Windows: refused in cli.main before we get here
    fcntl = None  # type: ignore

from . import context

SCHEMA = 1

STEP_STATES = ("pending", "running", "done", "failed", "interrupted", "stalled", "skipped")
WORKFLOW_STATES = ("running", "detached", "failed", "interrupted", "paused", "finished", "abandoned")
CLOSED_STATES = ("finished", "abandoned")
DEFAULT_STALL_S = 600.0
FILE_MODE = 0o600
DIR_MODE = 0o700


class KinetError(Exception):
    """An error shown to the user with a code (for JSON) and an exit status."""

    def __init__(self, code: str, message: str, exit_code: int = 1, hint: Optional[str] = None,
                 warnings: Optional[List[Dict[str, str]]] = None, next: Optional[List[Dict[str, Any]]] = None,
                 lines: Optional[List[str]] = None, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.hint = hint
        self.warnings = warnings or []  # extra warning objects for --json
        self.next = next or []          # next actions for --json
        self.lines = lines              # a fully rendered human screen, if any
        self.details = details or {}    # extra fields for the --json error body


class LockedError(KinetError):
    def __init__(self, wf_id: str, pid: Optional[int]):
        who = f"another process (pid {pid})" if pid else "another process"
        super().__init__(
            "locked",
            f"Workflow {wf_id} is being run by {who}.",
            5,
            "Wait for it to finish, or check on it with: kinet status",
        )


# ---------------------------------------------------------------------------
# Paths


def state_home() -> str:
    explicit = os.environ.get("KINET_HOME")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg and os.path.isabs(xdg):
        return os.path.join(xdg, "kinet")
    return os.path.join(os.path.expanduser("~"), ".local", "state", "kinet")


def _ensure_dir(path: str) -> str:
    if not os.path.isdir(path):
        os.makedirs(path, mode=DIR_MODE, exist_ok=True)
        os.chmod(path, DIR_MODE)
    return path


def workflows_dir(create: bool = False) -> str:
    path = os.path.join(state_home(), "workflows")
    if create:
        _ensure_dir(state_home())
        _ensure_dir(path)
    return path


def workflow_path(wf_id: str) -> str:
    return os.path.join(workflows_dir(), wf_id + ".json")


def lock_path(wf_id: str) -> str:
    return os.path.join(workflows_dir(), wf_id + ".lock")


def pause_path(wf_id: str) -> str:
    return os.path.join(workflows_dir(), wf_id + ".pause")


def copies_dir(wf_id: str, create: bool = False) -> str:
    """Copies of protected files (by content hash), so a change can be shown as a diff."""
    path = os.path.join(state_home(), "copies", wf_id)
    if create:
        _ensure_dir(state_home())
        _ensure_dir(os.path.join(state_home(), "copies"))
        _ensure_dir(path)
    return path


def logs_dir(wf_id: str, create: bool = False) -> str:
    path = os.path.join(state_home(), "logs", wf_id)
    if create:
        _ensure_dir(state_home())
        _ensure_dir(os.path.join(state_home(), "logs"))
        _ensure_dir(path)
    return path


def new_log_path(wf_id: str, n: int) -> str:
    """logs/<id>/<n>.log, or <n>.2.log etc. if steps were renumbered."""
    d = logs_dir(wf_id, create=True)
    path = os.path.join(d, f"{n}.log")
    k = 2
    while os.path.exists(path):
        path = os.path.join(d, f"{n}.{k}.log")
        k += 1
    return path


def open_private(path: str, mode: str = "ab"):
    """Open a file created with mode 600."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC), FILE_MODE)
    return os.fdopen(fd, mode)


# ---------------------------------------------------------------------------
# Time and IDs


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: Optional[str]) -> Optional[_dt.datetime]:
    if not value:
        return None
    try:
        return _dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


_B36 = string.digits + string.ascii_lowercase


def new_id() -> str:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
    while True:
        wf_id = stamp + "-" + "".join(secrets.choice(_B36) for _ in range(4))
        if not os.path.exists(workflow_path(wf_id)):
            return wf_id


# ---------------------------------------------------------------------------
# Model


def _to_dict(obj, always: Tuple[str, ...], skip: Tuple[str, ...] = ()) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for f in fields(obj):
        if f.name in ("extra",) or f.name in skip:
            continue
        value = getattr(obj, f.name)
        if f.name not in always and (value is None or value is False or value == 0 and f.name == "attempts"):
            continue
        if isinstance(value, list) and value and hasattr(value[0], "to_dict"):
            value = [v.to_dict() for v in value]
        out[f.name] = value
    out.update(obj.extra)
    return out


def _from_dict(cls, data: Dict[str, Any]):
    names = {f.name for f in fields(cls)} - {"extra", "warnings", "run_cmd"}
    known = {k: v for k, v in data.items() if k in names}
    extra = {k: v for k, v in data.items() if k not in names}
    return cls(**known, extra=extra)


@dataclass
class Step:
    n: int
    cmd: str
    status: str = "pending"
    once: bool = False
    exit: Optional[int] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_s: Optional[float] = None
    attempts: int = 0
    pid: Optional[int] = None
    boot_id: Optional[str] = None
    started_once: bool = False
    # Set by `rerun --force-once`: allows one more start of a run-once step.
    force_once: bool = False
    # Set when the user approved running a risky step again; used up when it starts.
    allow_rerun: bool = False
    note: Optional[str] = None
    stderr_tail: Optional[str] = None
    log: Optional[str] = None  # this step's output log (kept across attempts)
    last_output_at: Optional[str] = None  # refreshed every few seconds while running
    context: Optional[Dict[str, str]] = None
    # Effects of built-in steps, replayed when a workflow resumes.
    set_cwd: Optional[str] = None
    set_env: Optional[Dict[str, str]] = None
    unsaved_env: Optional[List[str]] = None
    # Names whose literal values were removed from `cmd` before saving.
    secret_env: Optional[List[str]] = None
    # A check step (test, lint, typecheck): repairs that weaken it need a person's approval.
    check: bool = False
    # Stable identity across renumbering, so edits can be compared before and after.
    sid: Optional[str] = None
    # None for a step from the original run; "insert" or "replace" when a repair made it.
    origin: Optional[str] = None
    # A person approved (at a terminal) the edit that made this step.
    approved_edit: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)
    # Never saved: the command as typed, used only by the run that created it.
    run_cmd: Optional[str] = field(default=None, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        return _to_dict(self, always=("n", "cmd", "status", "once", "check"), skip=("run_cmd",))

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Step":
        return _from_dict(cls, data)

    def public(self) -> Dict[str, Any]:
        """The step as shown in --json output."""
        d = self.to_dict()
        for k in ("pid", "boot_id", "set_env", "unsaved_env", "context", "secret_env", "sid", "approved_edit"):
            d.pop(k, None)
        return d


@dataclass
class Workflow:
    id: str
    cwd: str
    steps: List[Step]
    state: str = "running"
    created_at: str = ""
    updated_at: str = ""
    # Precise creation time, so two workflows started in the same second sort right.
    created_ts: float = 0.0
    shell: str = "/bin/sh"
    source: Optional[str] = None
    env: Dict[str, str] = field(default_factory=dict)
    env_unsaved: List[str] = field(default_factory=list)
    context: Dict[str, str] = field(default_factory=dict)
    runner: Dict[str, Any] = field(default_factory=lambda: {"pid": None, "detached": False})
    # Per-step limits in seconds; None means no limit. Set by --stall/--timeout.
    limits: Dict[str, Optional[float]] = field(default_factory=lambda: {"stall_s": DEFAULT_STALL_S, "timeout_s": None})
    edits: List[Dict[str, Any]] = field(default_factory=list)
    # --protect patterns, and the fingerprints of matching files at the last good moment.
    protect: List[str] = field(default_factory=list)
    protected: Optional[Dict[str, str]] = None
    # Append-only record of approved weakenings and protected-file changes (undo never removes it).
    audit: List[Dict[str, Any]] = field(default_factory=list)
    # Set when a repair-made step changed protected files and the run stopped for a person.
    guard_stop: Optional[Dict[str, Any]] = None
    extra: Dict[str, Any] = field(default_factory=dict)
    # Not saved: problems noticed while loading (e.g. recovered from backup).
    warnings: List[Dict[str, str]] = field(default_factory=list, repr=False)

    @classmethod
    def new(cls, cwd: str, commands: List[str], source: Optional[str], once: Optional[List[bool]] = None,
            check: Optional[List[bool]] = None, protect: Optional[List[str]] = None) -> "Workflow":
        from .parser import redact_secret_exports

        now = now_iso()
        once = once or [False] * len(commands)
        check = check or [False] * len(commands)
        steps = []
        for i, (typed, o, c) in enumerate(zip(commands, once, check)):
            saved_cmd, secret = redact_secret_exports(typed)
            steps.append(Step(n=i + 1, cmd=saved_cmd, once=o, check=c, sid=new_sid(), secret_env=secret or None,
                              run_cmd=typed if secret else None))
        if source is not None and any(s.secret_env for s in steps):
            source = " && ".join(s.cmd for s in steps)  # never keep a secret in the source either
        return cls(
            id=new_id(), cwd=cwd, steps=steps, created_at=now, updated_at=now, created_ts=time.time(),
            source=source, context=context.git_context(cwd), protect=list(protect or []),
        )

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"kinet": SCHEMA}
        d.update(_to_dict(self, always=tuple(f.name for f in fields(self)), skip=("warnings",)))
        d["steps"] = [s.to_dict() for s in self.steps]
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Workflow":
        data = dict(data)
        data.pop("kinet", None)
        data["steps"] = [Step.from_dict(s) for s in data.get("steps", [])]
        wf = _from_dict(cls, data)
        _renumber(wf)  # also gives steps saved by older versions a stable id
        return wf

    def public(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "cwd": self.cwd,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "steps": [s.public() for s in self.steps],
        }

    # Convenience -----------------------------------------------------------

    @property
    def closed(self) -> bool:
        return self.state in CLOSED_STATES

    def resume_step(self) -> Optional[Step]:
        """First step that is not done or skipped."""
        for s in self.steps:
            if s.status not in ("done", "skipped"):
                return s
        return None

    def problem_step(self) -> Optional[Step]:
        for s in self.steps:
            if s.status in ("failed", "interrupted", "stalled"):
                return s
        return None

    def done_count(self) -> int:
        return sum(1 for s in self.steps if s.status in ("done", "skipped"))


# ---------------------------------------------------------------------------
# Repairs. Each edit appends to wf.edits with enough data to reverse it.

RUN_FIELDS = ("exit", "started_at", "finished_at", "duration_s", "pid", "boot_id", "note",
              "stderr_tail", "last_output_at", "context", "set_cwd", "set_env", "unsaved_env")


def get_step(wf: Workflow, n: int) -> Step:
    if not 1 <= n <= len(wf.steps):
        count = len(wf.steps)
        raise KinetError("no_such_step", f"There is no step {n}; this workflow has {count} step{'s' if count != 1 else ''}.",
                       2, "See them with: kinet status")
    return wf.steps[n - 1]


def default_step(wf: Workflow) -> Step:
    """The step a repair acts on when no number is given."""
    step = wf.problem_step() or wf.resume_step()
    if step is None:
        raise KinetError("no_step_waiting", "Every step is already done; there is nothing to repair.", 2,
                       "Pick a step by number, e.g.: kinet rerun 2")
    return step


def new_sid() -> str:
    return secrets.token_hex(4)


def _renumber(wf: Workflow) -> None:
    for i, s in enumerate(wf.steps):
        s.n = i + 1
        if not s.sid:
            s.sid = new_sid()


def reset_step(step: Step) -> None:
    """Forget a step's last run so it will run again (keeps run-once history)."""
    for name in RUN_FIELDS:
        setattr(step, name, None)
    step.status = "pending"


def _log(wf: Workflow, op: str, **data: Any) -> Dict[str, Any]:
    entry = {"at": now_iso(), "op": op}
    entry.update(data)
    wf.edits.append(entry)
    return entry


def _typed_step(n: int, typed: str, once: bool = False) -> Step:
    from .parser import redact_secret_exports

    saved, secret = redact_secret_exports(typed)
    return Step(n=n, cmd=saved, once=once, sid=new_sid(), secret_env=secret or None,
                run_cmd=typed if secret else None)


def edit_replace(wf: Workflow, n: int, new_cmd: str) -> Dict[str, Any]:
    step = get_step(wf, n)
    prev = step.to_dict()
    fresh = _typed_step(n, new_cmd)
    step.cmd, step.secret_env, step.run_cmd = fresh.cmd, fresh.secret_env, fresh.run_cmd
    step.origin, step.approved_edit = "replace", False
    reset_step(step)
    step.attempts = 0
    return _log(wf, "replace", step=n, **{"from": prev["cmd"], "to": step.cmd, "prev": prev})


def edit_insert(wf: Workflow, before_index: int, cmd: str) -> Dict[str, Any]:
    """Insert so the new step ends up at position before_index + 1."""
    step = _typed_step(0, cmd)
    step.origin = "insert"
    wf.steps.insert(before_index, step)
    _renumber(wf)
    return _log(wf, "insert", step=step.n, cmd=step.cmd)


def edit_skip(wf: Workflow, n: int) -> Dict[str, Any]:
    step = get_step(wf, n)
    if step.status in ("done", "skipped"):
        raise KinetError("cannot_skip", f"Step {n} is already {step.status}.", 2, "See all steps with: kinet status")
    prev = step.to_dict()
    step.status = "skipped"
    return _log(wf, "skip", step=n, cmd=step.cmd, prev=prev)


def edit_rerun(wf: Workflow, n: int) -> Dict[str, Any]:
    get_step(wf, n)
    prev = [s.to_dict() for s in wf.steps[n - 1:]]
    for s in wf.steps[n - 1:]:
        reset_step(s)
    return _log(wf, "rerun", step=n, prev=prev)


def undo_last(wf: Workflow) -> Dict[str, Any]:
    """Reverse the newest edit and remove it from the log."""
    if not wf.edits:
        raise KinetError("nothing_to_undo", f"Workflow {wf.id} has no repairs to undo.", 2)
    entry = wf.edits[-1]
    op, n = entry.get("op"), entry.get("step")

    def mismatch() -> KinetError:
        return KinetError("cannot_undo", f"Can't safely undo the last {op}: the steps no longer match it.", 1,
                        "See the steps with: kinet status")

    if not isinstance(n, int) or not 1 <= n <= len(wf.steps):
        raise mismatch()
    if op in ("replace", "skip"):
        expected = entry["to"] if op == "replace" else entry["cmd"]
        if wf.steps[n - 1].cmd != expected:
            raise mismatch()
        wf.steps[n - 1] = Step.from_dict(entry["prev"])
    elif op == "insert":
        if wf.steps[n - 1].cmd != entry["cmd"]:
            raise mismatch()
        del wf.steps[n - 1]
    elif op == "rerun":
        prev = [Step.from_dict(d) for d in entry["prev"]]
        current = wf.steps[n - 1:n - 1 + len(prev)]
        if len(current) != len(prev) or [s.cmd for s in current] != [s.cmd for s in prev]:
            raise mismatch()
        wf.steps[n - 1:n - 1 + len(prev)] = prev
    else:
        raise mismatch()
    _renumber(wf)
    wf.edits.pop()
    return entry


def settle_state(wf: Workflow) -> None:
    """Pick the workflow state after an edit that is not followed by a run."""
    problem = wf.problem_step()
    if problem is not None:
        wf.state = "interrupted" if problem.status == "interrupted" else "failed"
    else:
        wf.state = "paused"


# ---------------------------------------------------------------------------
# Atomic JSON


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_file(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        os.fchmod(fd, FILE_MODE)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_json(path: str) -> Dict[str, Any]:
    with open(path, "rb") as f:
        data = json.loads(f.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def atomic_write_json(path: str, obj: Dict[str, Any]) -> None:
    """Write tmp, fsync, keep the current good version as .bak, rename over."""
    data = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path + ".tmp"
    _write_file(tmp, data)
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                current = f.read()
            json.loads(current.decode("utf-8"))  # only back up a good file
        except (OSError, ValueError):
            current = None
        if current is not None:
            _write_file(path + ".bak.tmp", current)
            os.replace(path + ".bak.tmp", path + ".bak")
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


# ---------------------------------------------------------------------------
# Locks


class WorkflowLock:
    """Exclusive flock on <id>.lock, held for the whole run."""

    def __init__(self, wf_id: str):
        self.wf_id = wf_id
        self.fd: Optional[int] = None

    def acquire(self) -> "WorkflowLock":
        workflows_dir(create=True)
        fd = os.open(lock_path(self.wf_id), os.O_RDWR | os.O_CREAT, FILE_MODE)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LockedError(self.wf_id, lock_holder(self.wf_id))
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self.fd = fd
        return self

    def hand_over(self) -> None:
        """Close our copy without unlocking: a forked child keeps holding it."""
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def release(self) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None

    def __enter__(self) -> "WorkflowLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def is_locked(wf_id: str) -> bool:
    """True if some process is running this workflow right now."""
    probe = WorkflowLock(wf_id)
    try:
        probe.acquire()
    except LockedError:
        return True
    probe.release()
    return False


def remove_workflow(wf_id: str) -> None:
    """Delete a workflow's state files and logs (used by `kinet clean`)."""
    import shutil

    base = workflow_path(wf_id)
    for path in (base, base + ".bak", base + ".tmp", base + ".bak.tmp", lock_path(wf_id), pause_path(wf_id)):
        try:
            os.unlink(path)
        except OSError:
            pass
    shutil.rmtree(logs_dir(wf_id), ignore_errors=True)
    shutil.rmtree(copies_dir(wf_id), ignore_errors=True)


def lock_holder(wf_id: str) -> Optional[int]:
    try:
        with open(lock_path(wf_id)) as f:
            return int(f.read().strip() or 0) or None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Load and save


def save(wf: Workflow) -> None:
    wf.updated_at = now_iso()
    workflows_dir(create=True)
    atomic_write_json(workflow_path(wf.id), wf.to_dict())


def _read_with_backup(path: str, wf_id: str) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    try:
        return _read_json(path), []
    except (OSError, ValueError) as first_error:
        if isinstance(first_error, FileNotFoundError):
            raise KinetError("no_workflow", f"No workflow with id {wf_id}.", 3, "See past runs with: kinet history")
        try:
            data = _read_json(path + ".bak")
        except (OSError, ValueError):
            raise KinetError(
                "state_damaged",
                f"The saved state for workflow {wf_id} is damaged and has no usable backup.",
                1,
                f"The file is {path}",
            )
        return data, [{
            "code": "recovered_from_backup",
            "message": f"The state file for {wf_id} was damaged; loaded the previous saved version instead.",
        }]


def _check_schema(data: Dict[str, Any], wf_id: str) -> None:
    version = data.get("kinet")
    if version != SCHEMA:
        raise KinetError(
            "unsupported_state_version",
            f"Workflow {wf_id} was saved in a format this version of Kinet does not know "
            f"(format {version!r}, expected {SCHEMA}).",
            1,
            "Upgrade Kinet, or start a new workflow.",
        )


def _repair_running(wf: Workflow) -> bool:
    """Mark steps left 'running' by a runner that is gone. Returns True if changed."""
    changed = False
    for s in wf.steps:
        if s.status == "running":
            s.status = "interrupted"
            s.note = "outcome unknown"
            s.pid = None
            changed = True
    if wf.state in ("running", "detached"):
        wf.state = "interrupted"
        changed = True
    if changed:
        wf.runner["pid"] = None
    return changed


def _looks_live(wf: Workflow) -> bool:
    return wf.state in ("running", "detached") or any(s.status == "running" for s in wf.steps)


def load(wf_id: str, holding_lock: bool = False) -> Workflow:
    """Load a workflow. Steps left running by a dead runner become interrupted.

    If the caller holds the workflow's lock, any 'running' step is stale by
    definition. Otherwise the lock is probed: if nobody holds it, the runner
    is gone (whether it died, was killed, or the machine restarted).
    """
    path = workflow_path(wf_id)
    data, warnings = _read_with_backup(path, wf_id)
    _check_schema(data, wf_id)
    wf = Workflow.from_dict(data)
    if _looks_live(wf):
        if holding_lock:
            if _repair_running(wf):
                save(wf)
        else:
            probe = WorkflowLock(wf_id)
            try:
                probe.acquire()
            except LockedError:
                # Someone holds the lock. Only a different boot or a dead PID
                # (impossible while the lock is held) would mean it is stale.
                pass
            else:
                try:
                    data2, warnings2 = _read_with_backup(path, wf_id)
                    _check_schema(data2, wf_id)
                    wf = Workflow.from_dict(data2)
                    warnings = warnings or warnings2
                    if _repair_running(wf):
                        save(wf)
                finally:
                    probe.release()
    wf.warnings = warnings
    return wf


def list_ids() -> List[str]:
    d = workflows_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted((n[:-5] for n in names if n.endswith(".json")), reverse=True)


def load_all() -> List[Workflow]:
    """Every readable workflow, newest first. Unreadable ones are skipped."""
    out = []
    for wf_id in list_ids():
        try:
            out.append(load(wf_id))
        except KinetError:
            continue
    out.sort(key=lambda w: (w.created_at, w.created_ts, w.id), reverse=True)
    return out


def find_replaced(cwd: str) -> Optional[Workflow]:
    """The workflow a new run in this folder takes over from: the newest one here,
    if it is still waiting or was abandoned (not if it finished)."""
    for wf in load_all():
        if context.same_dir(wf.cwd, cwd):
            return None if wf.state == "finished" else wf
    return None


def find_current(cwd: str) -> Optional[Workflow]:
    """Newest workflow for this directory that is not finished or abandoned."""
    for wf in load_all():
        if not wf.closed and context.same_dir(wf.cwd, cwd):
            return wf
    return None


# ---------------------------------------------------------------------------
# Saved step lists (`kinet save <name>`, `kinet run @name`)

_NAME_RE = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def saved_path(name: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise KinetError("bad_name", f"Can't use {name!r} as a name.", 2,
                       "Use letters, digits, dot, dash or underscore, e.g. release or build-and-test.")
    return os.path.join(state_home(), "saved", name + ".json")


def save_named(name: str, wf: Workflow) -> Dict[str, Any]:
    _ensure_dir(state_home())
    _ensure_dir(os.path.join(state_home(), "saved"))
    data = {
        "kinet": SCHEMA, "name": name, "saved_at": now_iso(), "from": wf.id,
        # Skipped steps are left out, except check steps: a check is never dropped quietly.
        "steps": [dict({"cmd": s.cmd, "once": s.once}, **({"check": True} if s.check else {}))
                  for s in wf.steps if s.status != "skipped" or s.check],
    }
    if wf.protect:
        data["protect"] = list(wf.protect)
    atomic_write_json(saved_path(name), data)
    return data


def load_named(name: str) -> Dict[str, Any]:
    path = saved_path(name)
    try:
        data = _read_json(path)
    except (OSError, ValueError):
        names = list_named()
        hint = ("Saved: " + ", ".join("@" + n for n in names)) if names else "Save one with: kinet save <name>"
        raise KinetError("no_saved", f"Nothing is saved as {name!r}.", 3, hint)
    _check_schema(data, "@" + name)
    return data


def list_named() -> List[str]:
    try:
        return sorted(n[:-5] for n in os.listdir(os.path.join(state_home(), "saved")) if n.endswith(".json"))
    except OSError:
        return []


# ---------------------------------------------------------------------------
# Lifetime stats


def stats_path() -> str:
    return os.path.join(state_home(), "stats.json")


def record_finish(wf: Workflow, saved_s: float) -> None:
    """Add a finished workflow's time-not-rerun to stats.json."""
    _ensure_dir(state_home())
    lock_fd = os.open(os.path.join(state_home(), "stats.lock"), os.O_RDWR | os.O_CREAT, FILE_MODE)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        stats = read_stats()
        stats["finished"].append({
            "at": now_iso(),
            "id": wf.id,
            "saved_s": round(saved_s, 1),
            "repairs": len(wf.edits),
        })
        atomic_write_json(stats_path(), stats)
    finally:
        os.close(lock_fd)


def read_stats() -> Dict[str, Any]:
    try:
        data = _read_json(stats_path())
        if data.get("kinet") == SCHEMA and isinstance(data.get("finished"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"kinet": SCHEMA, "finished": []}

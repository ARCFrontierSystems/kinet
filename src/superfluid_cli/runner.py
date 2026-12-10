"""Run steps one at a time, saving state before and after each.

Each step runs as `/bin/sh -c <cmd>` in a new session, so a signal can be
sent to its whole process group. Superfluid catches SIGINT, SIGTERM and SIGHUP,
forwards them to the running step, waits up to 5 seconds, then kills it. An
interrupted step is never marked done, whatever its exit code.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import context, parser, state
from .state import Step, Workflow

SHELL = "/bin/sh"
KILL_GRACE_S = 5.0
HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
INTERRUPT_EXIT = {signal.SIGINT: 130, signal.SIGTERM: 143, signal.SIGHUP: 129}
SIGNAL_NOTE = {
    signal.SIGINT: "interrupted (Ctrl+C)",
    signal.SIGTERM: "interrupted (SIGTERM)",
    signal.SIGHUP: "interrupted (terminal closed)",
}


class UI:
    """Callbacks for showing progress. The base class shows nothing."""

    def step_already(self, wf: Workflow, step: Step) -> None:
        pass

    def step_start(self, wf: Workflow, step: Step) -> None:
        pass

    def step_end(self, wf: Workflow, step: Step) -> None:
        pass

    def warning(self, code: str, message: str) -> None:
        pass

    def retrying(self, wf: Workflow, step: Step, attempt: int, times: int, delay: float) -> None:
        pass


@dataclass
class Outcome:
    exit_code: int
    elapsed_s: float
    time_saved_s: float
    saved_steps: List[int]
    ran_steps: List[int]
    signal: Optional[int] = None
    warnings: List[Dict[str, str]] = field(default_factory=list)
    refused_step: Optional[int] = None  # a run-once step that was not started again


def _killpg(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


class _Signals:
    def __init__(self) -> None:
        self.received: Optional[int] = None
        self.received_at = 0.0
        self.count = 0
        self.child_pgid: Optional[int] = None
        self._old: Dict[int, object] = {}

    def install(self) -> None:
        for sig in HANDLED_SIGNALS:
            self._old[sig] = signal.signal(sig, self._handle)

    def restore(self) -> None:
        for sig, old in self._old.items():
            signal.signal(sig, old)  # type: ignore[arg-type]
        self._old.clear()

    def _handle(self, signum, frame) -> None:
        self.count += 1
        if self.received is None:
            self.received = signum
            self.received_at = time.monotonic()
        if self.child_pgid:
            # A second Ctrl+C means "stop now".
            _killpg(self.child_pgid, signal.SIGKILL if self.count > 1 else signum)


class Engine:
    def __init__(self, wf: Workflow, ui: Optional[UI] = None, json_mode: bool = False):
        self.wf = wf
        self.ui = ui or UI()
        self.json_mode = json_mode
        self.sig = _Signals()
        self.cwd = wf.cwd
        self.env: Dict[str, str] = dict(os.environ)
        self.warnings: List[Dict[str, str]] = []

    # ------------------------------------------------------------------

    def _warn(self, code: str, message: str) -> None:
        self.warnings.append({"code": code, "message": message})
        self.ui.warning(code, message)

    def _apply_effects(self, step: Step) -> None:
        """Replay what a finished built-in step changed."""
        if step.set_cwd:
            self.cwd = step.set_cwd
        if step.set_env:
            self.env.update(step.set_env)
        for name in step.unsaved_env or []:
            if name not in os.environ:
                self._warn(
                    "env_not_saved",
                    f"{name} was set by step {step.n}, but its value was not saved because the name looks "
                    f"secret. Export it in your shell before continuing, or rerun step {step.n}.",
                )

    def _spawn_and_wait(self, argv: List[str], capture: bool = False, step: Optional[Step] = None) -> Tuple[int, bytes]:
        if capture:
            stdout = subprocess.PIPE
        elif self.json_mode:
            stdout = sys.stderr.fileno()  # keep our stdout clean for JSON
        else:
            stdout = None
        sys.stdout.flush()
        sys.stderr.flush()
        proc = subprocess.Popen(argv, cwd=self.cwd, env=self.env, stdout=stdout, start_new_session=True)
        self.sig.child_pgid = proc.pid
        if self.sig.received is not None:  # arrived while starting
            _killpg(proc.pid, self.sig.received)
        if step is not None:
            step.pid = proc.pid
            state.save(self.wf)
        out = b""
        killed = False
        while True:
            try:
                o, _ = proc.communicate(timeout=0.1)
                out = o or b""
                break
            except subprocess.TimeoutExpired:
                if (
                    self.sig.received is not None
                    and not killed
                    and time.monotonic() - self.sig.received_at > KILL_GRACE_S
                ):
                    _killpg(proc.pid, signal.SIGKILL)
                    killed = True
        self.sig.child_pgid = None
        return proc.returncode, out

    def _run_builtin(self, step: Step, b: parser.Builtin) -> int:
        """Evaluate cd/export with the real shell so quoting and $VARS behave."""
        cmd = step.run_cmd or step.cmd
        if b.kind == "cd":
            rc, out = self._spawn_and_wait([SHELL, "-c", f"{cmd} >/dev/null && pwd"], capture=True)
            if rc == 0:
                path = out.decode("utf-8", "surrogateescape").rstrip("\n")
                step.set_cwd = path
                self.cwd = path
            return rc
        if not step.run_cmd:
            missing = [n for n in step.secret_env or [] if n not in self.env]
            if missing:
                names = ", ".join(missing)
                step.note = f"{names} not set (value was not saved)"
                self._warn(
                    "env_not_saved",
                    f"Step {step.n} sets {names}, whose value was not saved because the name looks secret. "
                    f"Export it in your shell, then run: sfl continue",
                )
                return 1
        script = cmd + " && printf '%s\\0' " + " ".join(f'"${{{n}-}}"' for n in b.names)
        rc, out = self._spawn_and_wait([SHELL, "-c", script], capture=True)
        if rc != 0:
            return rc
        values = out.decode("utf-8", "surrogateescape").split("\0")[: len(b.names)]
        saved: Dict[str, str] = {}
        unsaved: List[str] = []
        for name, value in zip(b.names, values):
            self.env[name] = value
            if parser.is_secret_name(name):
                unsaved.append(name)
                if name not in self.wf.env_unsaved:
                    self.wf.env_unsaved.append(name)
                self.wf.env.pop(name, None)
                self._warn(
                    "env_not_saved",
                    f"{name} looks secret, so its value is kept only while this run lasts. "
                    f"Before a later 'sfl continue', export it in your shell.",
                )
            else:
                saved[name] = value
                self.wf.env[name] = value
        step.set_env = saved or None
        step.unsaved_env = unsaved or None
        return 0

    def _run_step(self, step: Step) -> None:
        wf = self.wf
        b = parser.builtin(step.cmd)
        step.status = "running"
        step.started_at = state.now_iso()
        step.finished_at = None
        step.duration_s = None
        step.exit = None
        step.note = None
        step.pid = None
        step.set_cwd = step.set_env = step.unsaved_env = None
        step.attempts += 1
        step.allow_rerun = False  # an approval covers one start
        step.boot_id = context.boot_id()
        if step.once:
            step.started_once = True
            step.force_once = False  # an override allows exactly one more start
        wf.state = "running"
        wf.runner["pid"] = os.getpid()
        state.save(wf)
        self.ui.step_start(wf, step)

        t0 = time.monotonic()
        try:
            if b is None:
                rc, _ = self._spawn_and_wait([SHELL, "-c", step.cmd], step=step)
            else:
                rc = self._run_builtin(step, b)
        except OSError as e:
            rc = 127
            step.note = f"could not start: {e.strerror or e}"
        step.run_cmd = None  # the typed command is used once, never kept
        step.duration_s = round(time.monotonic() - t0, 1)
        step.finished_at = state.now_iso()
        step.pid = None

        if self.sig.received is not None:
            # Hard rule: an interrupted step is never done, whatever it returned.
            step.status = "interrupted"
            step.exit = rc if rc >= 0 else None
            step.note = SIGNAL_NOTE.get(self.sig.received, "interrupted")
        elif rc == 0:
            step.status = "done"
            step.exit = 0
            ctx = context.git_context(self.cwd)
            step.context = dict(ctx, cwd=self.cwd) if ctx else None
        else:
            step.status = "failed"
            if rc < 0:
                step.exit = 128 - rc
                try:
                    step.note = f"killed by {signal.Signals(-rc).name}"
                except ValueError:
                    step.note = f"killed by signal {-rc}"
            else:
                step.exit = rc
        state.save(wf)
        self.ui.step_end(wf, step)

    # ------------------------------------------------------------------

    def _pause(self, seconds: float) -> bool:
        """Sleep, waking early on a signal. Returns False if interrupted."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.sig.received is not None:
                return False
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))
        return self.sig.received is None

    def run(self, retry_step: Optional[int] = None, times: int = 1, delay: float = 0.0) -> Outcome:
        """Run from the first step that is not done or skipped.

        `retry_step`/`times`/`delay`: the user asked (with `retry --times`) for
        that step to be attempted up to `times` times. Nothing else is ever
        retried automatically. The caller must hold the workflow's lock.
        """
        wf = self.wf
        t0 = time.monotonic()
        saved_steps = [s for s in wf.steps if s.status == "done"]
        ran: List[int] = []
        refused: Optional[Step] = None
        self.sig.install()
        try:
            for step in wf.steps:
                if step.status == "done":
                    self._apply_effects(step)
                    self.ui.step_already(wf, step)
                    continue
                if step.status == "skipped":
                    self.ui.step_already(wf, step)
                    continue
                if self.sig.received is not None:
                    break
                if step.once and step.started_once and not step.force_once:
                    refused = step  # hard rule: never start a run-once step twice
                    break
                ran.append(step.n)
                attempt = 1
                self._run_step(step)
                while (
                    step.status == "failed" and step.n == retry_step and attempt < times
                    and not step.once and self.sig.received is None
                ):
                    attempt += 1
                    self.ui.retrying(wf, step, attempt, times, delay)
                    if not self._pause(delay):
                        break
                    self._run_step(step)
                if step.status != "done":
                    break
        finally:
            self.sig.restore()

        time_saved = round(sum((s.duration_s or 0.0 for s in saved_steps), 0.0), 1)
        problem = wf.problem_step()
        if self.sig.received is not None:
            wf.state = "interrupted"
            exit_code = INTERRUPT_EXIT.get(self.sig.received, 130)
        elif refused is not None:
            wf.state = {"interrupted": "interrupted", "failed": "failed", "stalled": "failed"}.get(
                refused.status, "paused")
            exit_code = 7
            self.warnings.append({
                "code": "run_once_refused",
                "message": f"Step {refused.n} is run-once and has already started, so it was not run again.",
            })
        elif problem is not None:
            wf.state = "failed"
            exit_code = problem.exit if problem.exit else 1
        elif wf.resume_step() is None:
            wf.state = "finished"
            exit_code = 0
        else:  # should not happen; keep it resumable
            wf.state = "interrupted"
            exit_code = 1
        wf.runner["pid"] = None
        state.save(wf)
        if wf.state == "finished":
            try:
                state.record_finish(wf, time_saved)
            except OSError:
                pass  # stats are a nicety; never fail a finished run over them
        return Outcome(
            exit_code=exit_code,
            elapsed_s=round(time.monotonic() - t0, 1),
            time_saved_s=time_saved,
            saved_steps=[s.n for s in saved_steps],
            ran_steps=ran,
            signal=self.sig.received,
            warnings=self.warnings,
            refused_step=refused.n if refused is not None else None,
        )

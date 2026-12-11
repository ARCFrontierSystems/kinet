"""Run steps one at a time, saving state before and after each.

Each step runs as `/bin/sh -c <cmd>` in a new session, so a signal can be
sent to its whole process group.

Output: in a terminal the step runs on a pseudo-terminal of its own, so
colors, progress bars and prompts behave normally while every byte is also
written to logs/<id>/<n>.log. Your keystrokes are forwarded to it, and
Ctrl+C stops it. Otherwise (pipes, --json, detached) its output goes to our
stderr and the log, and its stdin is /dev/null so a hidden prompt fails at
once instead of hanging.

Kinet catches SIGINT, SIGTERM and SIGHUP, forwards them to the running
step, waits up to 5 seconds, then kills it. An interrupted step is never
marked done, whatever its exit code. A step with no output for --stall, or
running longer than --timeout, is stopped and marked stalled.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import select
import signal
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import BinaryIO, Dict, List, Optional, Tuple

try:
    import termios
    import tty
except ImportError:  # pragma: no cover
    termios = None  # type: ignore
    tty = None  # type: ignore

from . import context, parser, state
from .state import Step, Workflow

SHELL = "/bin/sh"
KILL_GRACE_S = 5.0
TAIL_LINES = 40
TAIL_BYTES = 64 * 1024
PROGRESS_SAVE_S = 5.0
DRAIN_S = 0.2
HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
INTERRUPT_EXIT = {signal.SIGINT: 130, signal.SIGTERM: 143, signal.SIGHUP: 129}
SIGNAL_NOTE = {
    signal.SIGINT: "interrupted (Ctrl+C)",
    signal.SIGTERM: "interrupted (SIGTERM)",
    signal.SIGHUP: "interrupted (terminal closed)",
}
STALL_EXIT = 6
PAUSE_EXIT = 1
PROTECTED_EXIT = 8  # needs a person at a terminal: protected files changed or a check weakened

_ANSI_RE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


# "Go to column 1" (\r or ESC[G) followed by "erase line" (ESC[K): what spinners
# and progress bars send to wipe their own line.
_ERASE_LINE_RE = re.compile(rb"(?:\r|\x1b\[[01]?G)\x1b\[[012]?K")
_COLUMN_ONE_RE = re.compile(rb"\x1b\[[01]?G")
_ERASED = "\x00"


def clean_text(data: bytes) -> List[str]:
    """Bytes of terminal output -> plain lines, as they would look on screen.

    Escape codes are removed; a line that was erased (spinners, progress bars)
    keeps only what was written after the erase, and \\r overwrites.
    """
    data = _ERASE_LINE_RE.sub(_ERASED.encode(), data)
    data = _COLUMN_ONE_RE.sub(b"\r", data)
    text = _ANSI_RE.sub(b"", data).decode("utf-8", "replace")
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if _ERASED in line:
            line = line.rsplit(_ERASED, 1)[1]
        if "\r" in line:
            parts = [p for p in line.split("\r") if p]
            line = parts[-1] if parts else ""
        lines.append(line.rstrip())
    while lines and not lines[-1]:
        lines.pop()
    return lines


def fmt_limit(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds % 3600 == 0 and seconds >= 3600:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0 and seconds >= 60:
        return f"{seconds // 60}m"
    return f"{seconds}s"


class UI:
    """Callbacks for showing progress. The base class shows nothing."""

    def step_already(self, wf: Workflow, step: Step) -> None:
        pass

    def step_start(self, wf: Workflow, step: Step) -> None:
        pass

    def output(self, wf: Workflow, step: Step, chunk: bytes) -> None:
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
    paused: bool = False
    stalled_step: Optional[int] = None
    # A step added or edited by a repair changed protected files: stopped for a person to check.
    protected_step: Optional[int] = None
    protected_changes: Optional[Dict[str, List[str]]] = None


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
            self._old[sig] = signal.signal(sig, self.handle)

    def restore(self) -> None:
        for sig, old in self._old.items():
            signal.signal(sig, old)  # type: ignore[arg-type]
        self._old.clear()

    def handle(self, signum, frame=None) -> None:
        self.count += 1
        if self.received is None:
            self.received = signum
            self.received_at = time.monotonic()
        if self.child_pgid:
            # A second Ctrl+C means "stop now".
            _killpg(self.child_pgid, signal.SIGKILL if self.count > 1 else signum)


def _make_controlling_tty() -> None:  # runs in the child, after setsid
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _copy_winsize(src_fd: int, dst_fd: int) -> None:
    try:
        size = fcntl.ioctl(src_fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
        fcntl.ioctl(dst_fd, termios.TIOCSWINSZ, size)
    except OSError:
        pass


class Engine:
    def __init__(self, wf: Workflow, ui: Optional[UI] = None, json_mode: bool = False,
                 terminal: Optional[bool] = None, echo: bool = True, detached: bool = False):
        self.wf = wf
        self.ui = ui or UI()
        self.json_mode = json_mode
        self.detached = detached
        self.echo = echo
        if terminal is None:
            terminal = not json_mode and not detached and _isatty(sys.stdout) and termios is not None
        self.terminal = terminal
        self.sig = _Signals()
        self.cwd = wf.cwd
        self.env: Dict[str, str] = dict(os.environ)
        self.warnings: List[Dict[str, str]] = []
        self.stopped_for: Optional[str] = None  # "stall" or "timeout" for the current step

    # ------------------------------------------------------------------

    def _warn(self, code: str, message: str, **extra) -> None:
        w = {"code": code, "message": message}
        w.update(extra)
        self.warnings.append(w)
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

    def _protected_after(self, step: Step) -> Optional[Dict[str, List[str]]]:
        """Compare protected files after a step. Steps from the original run (or
        ones a person approved) may change them; the new fingerprints are kept.
        A step that a repair added or edited may not: return what it changed."""
        from . import protect

        wf = self.wf
        if not wf.protect:
            return None
        now = protect.snapshot(wf.cwd, wf.protect, state.copies_dir(wf.id, create=True))
        d = protect.diff(wf.protected, now)
        if not protect.any_change(d):
            return None
        if step.origin is None or step.approved_edit:
            # Accepted, but recorded: a change made by something else while this step
            # ran looks the same, so it is always shown in the summary.
            wf.audit.append({"at": state.now_iso(), "kind": "changed_during_step", "step": step.n,
                             "cmd": step.cmd, "files": d, "approved": None})
            wf.protected = now
            state.save(wf)
            return None
        wf.guard_stop = {"at": state.now_iso(), "step": step.n, "cmd": step.cmd, "files": d}
        state.save(wf)
        return d

    def _pause_requested(self) -> bool:
        return os.path.exists(state.pause_path(self.wf.id))

    # Built-in steps -----------------------------------------------------

    def _run_quiet(self, argv: List[str]) -> Tuple[int, bytes]:
        """Run a short helper command, capturing stdout (used for cd/export)."""
        sys.stdout.flush()
        sys.stderr.flush()
        proc = subprocess.Popen(argv, cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, start_new_session=True)
        self.sig.child_pgid = proc.pid
        if self.sig.received is not None:
            _killpg(proc.pid, self.sig.received)
        out = b""
        while True:
            try:
                o, _ = proc.communicate(timeout=0.1)
                out = o or b""
                break
            except subprocess.TimeoutExpired:
                if self.sig.received is not None and time.monotonic() - self.sig.received_at > KILL_GRACE_S:
                    _killpg(proc.pid, signal.SIGKILL)
        self.sig.child_pgid = None
        return proc.returncode, out

    def _run_builtin(self, step: Step, b: parser.Builtin) -> int:
        """Evaluate cd/export with the real shell so quoting and $VARS behave."""
        cmd = step.run_cmd or step.cmd
        if b.kind == "cd":
            rc, out = self._run_quiet([SHELL, "-c", f"{cmd} >/dev/null && pwd"])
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
                    f"Export it in your shell, then run: kinet continue",
                )
                return 1
        script = cmd + " && printf '%s\\0' " + " ".join(f'"${{{n}-}}"' for n in b.names)
        rc, out = self._run_quiet([SHELL, "-c", script])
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
                    f"Before a later 'kinet continue', export it in your shell.",
                )
            else:
                saved[name] = value
                self.wf.env[name] = value
        step.set_env = saved or None
        step.unsaved_env = unsaved or None
        return 0

    # Normal steps -------------------------------------------------------

    def _run_captured(self, step: Step, cmd: str) -> Tuple[int, bytes]:
        """Run one step, copying its output to the screen and its log.

        Returns (exit status, the last bytes of output).
        """
        if not step.log:
            step.log = state.new_log_path(self.wf.id, step.n)
        log = state.open_private(step.log, "ab")
        log.write(f"=== step {step.n} · attempt {step.attempts} · {step.started_at} · $ {cmd}\n".encode("utf-8"))
        log.flush()

        sys.stdout.flush()
        sys.stderr.flush()
        stdin_fd: Optional[int] = None
        saved_tty = None
        master: Optional[int] = None
        old_winch = None
        sink: Optional[BinaryIO]
        if self.terminal:
            master, slave = os.openpty()
            _copy_winsize(sys.stdout.fileno(), slave)
            proc = subprocess.Popen([SHELL, "-c", cmd], cwd=self.cwd, env=self.env, stdin=slave, stdout=slave,
                                    stderr=slave, start_new_session=True, preexec_fn=_make_controlling_tty)
            os.close(slave)
            out_fd = master
            sink = sys.stdout.buffer
            if _isatty(sys.stdin):
                stdin_fd = sys.stdin.fileno()
                saved_tty = termios.tcgetattr(stdin_fd)
                tty.setraw(stdin_fd, termios.TCSANOW)  # keep anything typed ahead
            elif not _closed(sys.stdin):
                stdin_fd = sys.stdin.fileno()

            def on_winch(signum, frame):
                _copy_winsize(sys.stdout.fileno(), master)
            old_winch = signal.signal(signal.SIGWINCH, on_winch)
        else:
            r, w = os.pipe()
            proc = subprocess.Popen([SHELL, "-c", cmd], cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=w, stderr=w, start_new_session=True)
            os.close(w)
            out_fd = r
            sink = sys.stderr.buffer if self.echo else None

        self.sig.child_pgid = proc.pid
        if self.sig.received is not None:  # arrived while starting
            _killpg(proc.pid, self.sig.received)
        step.pid = proc.pid
        state.save(self.wf)

        limits = self.wf.limits or {}
        stall_s = limits.get("stall_s")
        timeout_s = limits.get("timeout_s")
        start = last_activity = last_save = time.monotonic()
        tail = b""
        stop_at: Optional[float] = None  # when we began stopping it (stall/timeout)
        killed = False
        exited_at: Optional[float] = None
        try:
            while True:
                now = time.monotonic()
                fds = [out_fd] + ([stdin_fd] if stdin_fd is not None else [])
                try:
                    ready, _, _ = select.select(fds, [], [], 0.1)
                except InterruptedError:
                    ready = []
                except (OSError, ValueError):
                    ready = [out_fd]
                if out_fd in ready:
                    try:
                        data = os.read(out_fd, 65536)
                    except OSError as e:
                        if e.errno not in (errno.EIO, errno.EBADF):
                            raise
                        data = b""
                    if not data:
                        break  # output closed
                    if sink is not None:
                        try:
                            sink.write(data)
                            sink.flush()
                        except (OSError, ValueError):
                            sink = None
                    log.write(data)
                    tail = (tail + data)[-TAIL_BYTES:]
                    last_activity = time.monotonic()
                    self.ui.output(self.wf, step, data)
                if stdin_fd is not None and stdin_fd in ready:
                    try:
                        data = os.read(stdin_fd, 1024)
                    except OSError:
                        data = b""
                    if not data:
                        stdin_fd = None
                        if master is not None:
                            try:
                                os.write(master, b"\x04")  # end of input
                            except OSError:
                                pass
                    else:
                        if b"\x03" in data:
                            self.sig.handle(signal.SIGINT)  # Ctrl+C stops the step
                        data = data.replace(b"\x03", b"").replace(b"\x1a", b"")
                        if data and master is not None:
                            try:
                                os.write(master, data)
                            except OSError:
                                pass
                        last_activity = time.monotonic()

                now = time.monotonic()
                if proc.poll() is not None:
                    # Children left in the background can keep the output open; stop
                    # reading shortly after the step itself has exited.
                    if exited_at is None:
                        exited_at = now
                    elif now - exited_at > DRAIN_S:
                        break
                    continue
                if stop_at is None and self.sig.received is None:
                    if timeout_s and now - start > timeout_s:
                        self.stopped_for = "timeout"
                    elif stall_s and now - last_activity > stall_s:
                        self.stopped_for = "stall"
                    if self.stopped_for:
                        stop_at = now
                        _killpg(proc.pid, signal.SIGTERM)
                if not killed:
                    began = stop_at if stop_at is not None else (
                        self.sig.received_at if self.sig.received is not None else None)
                    if began is not None and now - began > KILL_GRACE_S:
                        _killpg(proc.pid, signal.SIGKILL)
                        killed = True
                if now - last_save > PROGRESS_SAVE_S:
                    step.last_output_at = _iso_ago(time.monotonic() - last_activity)
                    state.save(self.wf)
                    last_save = now
            rc = proc.wait()
            if sink is not None and tail and not tail.endswith((b"\n", b"\r")):
                try:  # the step left the cursor mid-line (e.g. a prompt): end that line
                    sink.write(b"\r\n" if self.terminal else b"\n")
                    sink.flush()
                except (OSError, ValueError):
                    pass
        finally:
            self.sig.child_pgid = None
            if saved_tty is not None:
                termios.tcsetattr(stdin_fd if stdin_fd is not None else sys.stdin.fileno(), termios.TCSADRAIN,
                                  saved_tty)
            if old_winch is not None:
                signal.signal(signal.SIGWINCH, old_winch)
            os.close(out_fd)
            log.close()
        return rc, tail

    # ------------------------------------------------------------------

    def _run_step(self, step: Step) -> None:
        wf = self.wf
        b = parser.builtin(step.cmd)
        step.status = "running"
        step.started_at = state.now_iso()
        for name in ("finished_at", "duration_s", "exit", "note", "pid", "stderr_tail", "last_output_at",
                     "set_cwd", "set_env", "unsaved_env"):
            setattr(step, name, None)
        step.attempts += 1
        step.allow_rerun = False  # an approval covers one start
        step.boot_id = context.boot_id()
        if step.once:
            step.started_once = True
            step.force_once = False  # an override allows exactly one more start
        wf.state = "detached" if self.detached else "running"
        wf.runner["pid"] = os.getpid()
        wf.runner["detached"] = self.detached
        state.save(wf)
        self.ui.step_start(wf, step)

        self.stopped_for = None
        tail = b""
        t0 = time.monotonic()
        try:
            if b is None:
                rc, tail = self._run_captured(step, step.run_cmd or step.cmd)
            else:
                rc = self._run_builtin(step, b)
        except OSError as e:
            rc = 127
            step.note = f"could not start: {e.strerror or e}"
        step.run_cmd = None  # the typed command is used once, never kept
        step.duration_s = round(time.monotonic() - t0, 1)
        step.finished_at = state.now_iso()
        step.pid = None
        if tail:
            lines = clean_text(tail)[-TAIL_LINES:]
            step.stderr_tail = "\n".join(lines) or None

        limits = wf.limits or {}
        if self.sig.received is not None:
            # Hard rule: an interrupted step is never done, whatever it returned.
            step.status = "interrupted"
            step.exit = rc if rc >= 0 else None
            step.note = SIGNAL_NOTE.get(self.sig.received, "interrupted")
        elif self.stopped_for is not None:
            step.status = "stalled"
            step.exit = rc if rc >= 0 else None
            if self.stopped_for == "timeout":
                step.note = f"timed out after {fmt_limit(limits.get('timeout_s') or 0)}"
            else:
                step.note = f"no output for {fmt_limit(limits.get('stall_s') or 0)}"
            self._warn("stalled", f"Step {step.n} was stopped: {step.note}.", step=step.n)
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
        try:
            os.unlink(state.pause_path(wf.id))  # an old request must not stop this run
        except OSError:
            pass
        wf.runner["started_at"] = state.now_iso()
        saved_steps = [s for s in wf.steps if s.status == "done"]
        ran: List[int] = []
        refused: Optional[Step] = None
        paused = False
        guarded: Optional[Step] = None
        changes: Optional[Dict[str, List[str]]] = None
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
                if ran and self._pause_requested():
                    paused = True
                    break
                if step.once and step.started_once and not step.force_once:
                    refused = step  # hard rule: never start a run-once step twice
                    break
                ran.append(step.n)
                attempt = 1
                self._run_step(step)
                while (
                    step.status == "failed" and step.n == retry_step and attempt < times
                    and not step.once and self.sig.received is None and not self._pause_requested()
                ):
                    attempt += 1
                    self.ui.retrying(wf, step, attempt, times, delay)
                    if not self._pause(delay):
                        break
                    self._run_step(step)
                changes = self._protected_after(step)
                if changes is not None:
                    guarded = step
                    break
                if step.status != "done":
                    break
        finally:
            self.sig.restore()
            try:
                os.unlink(state.pause_path(wf.id))
            except OSError:
                pass

        time_saved = round(sum((s.duration_s or 0.0 for s in saved_steps), 0.0), 1)
        problem = wf.problem_step()
        stalled = problem.n if problem is not None and problem.status == "stalled" else None
        if self.sig.received is not None:
            wf.state = "interrupted"
            exit_code = INTERRUPT_EXIT.get(self.sig.received, 130)
        elif paused:
            wf.state = "paused"
            exit_code = PAUSE_EXIT
        elif guarded is not None:
            wf.state = "failed" if problem is not None else "paused"
            exit_code = PROTECTED_EXIT
            from . import protect

            self.warnings.append({
                "code": "protected_files_changed",
                "message": (f"Step {guarded.n} was added or edited by a repair and changed "
                            f"{protect.count(changes or {})} protected file(s). A person must approve "
                            f"this in a terminal before the workflow continues."),
                "step": guarded.n,
                "files": changes,
            })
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
            exit_code = STALL_EXIT if stalled else (problem.exit if problem.exit else 1)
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
            paused=paused,
            stalled_step=stalled,
            protected_step=guarded.n if guarded is not None else None,
            protected_changes=changes if guarded is not None else None,
        )


def notify(message: str, title: str = "Kinet") -> None:
    """Desktop notification (macOS: osascript, Linux: notify-send). Silently
    does nothing if neither is available. Text is passed as arguments, never
    pasted into a script."""
    import shutil

    if sys.platform == "darwin" and shutil.which("osascript"):
        argv = ["osascript", "-e", "on run argv", "-e",
                "display notification (item 1 of argv) with title (item 2 of argv)", "-e", "end run",
                message, title]
    elif shutil.which("notify-send"):
        argv = ["notify-send", "--", title, message]
    else:
        return
    try:
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def notify_outcome(wf: Workflow, outcome: "Outcome") -> None:
    where = context.short_path(wf.cwd)
    problem = wf.problem_step()
    if wf.state == "finished":
        message = f"Finished {len(wf.steps)} step{'s' if len(wf.steps) != 1 else ''} in {where}"
    elif problem is not None and problem.status == "failed":
        message = f"Step {problem.n} failed in {where}: {problem.cmd} (exit {problem.exit})"
    elif problem is not None and problem.status == "stalled":
        message = f"Step {problem.n} stalled in {where}: {problem.cmd}"
    else:
        message = f"Workflow {wf.state} in {where}"
    notify(message)


def _isatty(stream) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def _closed(stream) -> bool:
    try:
        stream.fileno()
        return False
    except (AttributeError, ValueError, OSError):
        return True


def _iso_ago(seconds: float) -> str:
    import datetime as _dt

    when = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=max(0.0, seconds))
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")

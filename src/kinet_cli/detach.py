"""Run a workflow in the background (`kinet run --detach`).

The foreground process takes the workflow's lock, then double-forks. The
background runner inherits the lock (flock locks belong to the open file, so
the parent simply closes its copy without unlocking), starts a new session so
closing the terminal does not stop it, sends its own output to
logs/<id>/runner.log, and runs the steps. `kinet status`, `kinet log` and
`kinet pause` work from any terminal. A restart still stops it; the next load
then marks the running step "interrupted (outcome unknown)".
"""

from __future__ import annotations

import os
import select
import sys
import traceback
from typing import Callable

from . import state

READY = b"ok"
READY_TIMEOUT_S = 10.0


def start(wf_id: str, lock: "state.WorkflowLock", run: Callable[[], int]) -> bool:
    """Start `run` in a background process. Returns True once it has begun.

    Only returns in the foreground process; the background one exits when
    `run` is done.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # first child
        try:
            os.close(r)
            os.setsid()
            if os.fork() > 0:
                os._exit(0)
            _background(wf_id, w, run)
        finally:
            os._exit(1)
    os.close(w)
    lock.hand_over()
    os.waitpid(pid, 0)
    ready, _, _ = select.select([r], [], [], READY_TIMEOUT_S)
    ok = bool(ready) and os.read(r, len(READY)) == READY
    os.close(r)
    return ok


def _background(wf_id: str, ready_fd: int, run: Callable[[], int]) -> None:
    code = 1
    try:
        log_path = os.path.join(state.logs_dir(wf_id, create=True), "runner.log")
        log = state.open_private(log_path, "ab")
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        os.close(devnull)
        os.chdir("/")
        os.write(ready_fd, READY)
        os.close(ready_fd)
        code = run()
    except BaseException:  # never let an error escape into the caller's code
        try:
            traceback.print_exc()
            sys.stderr.flush()
        except Exception:
            pass
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(code)

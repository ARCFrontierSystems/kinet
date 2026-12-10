"""Shared helpers: every test gets its own temporary SUPERFLUID_HOME."""

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


class TempHomeCase(unittest.TestCase):
    """Sets SUPERFLUID_HOME (in this process too) and a scratch work folder."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="sfl-test-"))
        self.home = os.path.join(self.tmp, "state")
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)
        self._old_home = os.environ.get("SUPERFLUID_HOME")
        os.environ["SUPERFLUID_HOME"] = self.home
        self.env = dict(os.environ)
        self.env.update({
            "SUPERFLUID_HOME": self.home,
            "NO_COLOR": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": SRC,
            "TZ": "UTC",
        })
        self.env.pop("XDG_STATE_HOME", None)
        # Never read the real user's shell history or dotfiles.
        self.fake_home = os.path.join(self.tmp, "home")
        os.makedirs(self.fake_home)
        self.env["HOME"] = self.fake_home
        for var in ("HISTFILE", "ZDOTDIR"):
            self.env.pop(var, None)
        self._cleanup_pgids = []

    def tearDown(self):
        for pgid in self._cleanup_pgids:
            try:
                os.killpg(pgid, 9)
            except OSError:
                pass
        if self._old_home is None:
            os.environ.pop("SUPERFLUID_HOME", None)
        else:
            os.environ["SUPERFLUID_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)

    # Running the CLI ----------------------------------------------------

    def argv(self, *args):
        return [sys.executable, "-m", "superfluid_cli", *args]

    def sfl(self, *args, cwd=None, timeout=60, env=None, input=None):
        return subprocess.run(
            self.argv(*args),
            cwd=cwd or self.work,
            env=env or self.env,
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True,
        )

    def sfl_json(self, *args, **kw):
        proc = self.sfl(*args, "--json", **kw)
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            self.fail(f"stdout is not one JSON object:\n{proc.stdout!r}\nstderr:\n{proc.stderr}")
        return proc, data

    def spawn(self, *args, cwd=None):
        return subprocess.Popen(
            self.argv(*args),
            cwd=cwd or self.work,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    # Reading state ------------------------------------------------------

    def state_files(self):
        return sorted(glob.glob(os.path.join(self.home, "workflows", "*.json")))

    def only_state(self):
        files = self.state_files()
        self.assertEqual(len(files), 1, files)
        with open(files[0]) as f:
            return json.load(f)

    def wait_for(self, predicate, timeout=10.0, what="condition"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                value = predicate()
            except (OSError, ValueError, IndexError, KeyError):
                value = None
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def wait_running_pid(self, step_index=0):
        """Wait until a step is running with a child PID recorded."""
        def check():
            files = self.state_files()
            if not files:
                return None
            with open(files[0]) as f:
                data = json.load(f)
            step = data["steps"][step_index]
            return step.get("pid") if step["status"] == "running" else None
        pid = self.wait_for(check, what="step to start")
        self._cleanup_pgids.append(pid)
        return pid

    def read_lines(self, name):
        path = os.path.join(self.work, name)
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return f.read().split()

    # Driving the CLI through a pseudo-terminal ------------------------------

    def run_pty(self, *args, script=(), cwd=None, env=None, timeout=20, argv=None):
        """Run sfl on a pty. `script` is a list of (wait_for, send) byte pairs:
        when `wait_for` appears in the output, `send` is typed. Returns
        (exit_code, output text with escape codes removed)."""
        import pty
        import re
        import select

        argv = argv or self.argv(*args)
        env = dict(env or self.env)
        cwd = cwd or self.work
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.chdir(cwd)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)
        out = b""
        status = 0
        steps = list(script)
        seen = 0  # each trigger is looked for only in output after the previous one
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                if steps and steps[0][0] in out[seen:]:
                    seen = out.index(steps[0][0], seen) + len(steps[0][0])
                    time.sleep(0.15)
                    os.write(fd, steps.pop(0)[1])
                    continue
                r, _, _ = select.select([fd], [], [], 0.1)
                if r:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
                else:
                    done, status = os.waitpid(pid, os.WNOHANG)
                    if done:
                        pid = 0
                        break
            else:
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
                os.waitpid(pid, 0)
                pid = 0
                self.fail(f"pty run timed out; output so far:\n{out.decode(errors='replace')}")
        finally:
            if pid:
                _, status = os.waitpid(pid, 0)
            os.close(fd)
        code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out.decode("utf-8", "replace")).replace("\r", "")
        return code, text

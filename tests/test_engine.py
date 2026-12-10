"""Running, failing, resuming, signals and locks — through the real CLI."""

import json
import os
import signal
import time
import unittest

from helpers import TempHomeCase


class EngineTests(TempHomeCase):
    def touch(self, *parts):
        open(os.path.join(self.work, *parts), "w").close()

    def test_fail_then_continue_runs_only_remaining_steps(self):
        p = self.kinet("run", "echo 1 >> c && test -f ok && echo 3 >> c")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(self.read_lines("c"), ["1"])
        data = self.only_state()
        self.assertEqual([s["status"] for s in data["steps"]], ["done", "failed", "pending"])

        self.touch("ok")
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read_lines("c"), ["1", "3"])
        data = self.only_state()
        self.assertEqual(data["state"], "finished")
        self.assertEqual([s["attempts"] for s in data["steps"]], [1, 2, 1])
        self.assertIn("done earlier", p.stdout)

    def test_each_side_effect_happens_exactly_once(self):
        p = self.kinet("run", "echo a >> c && echo b >> c && test -f ok1 && echo d >> c && test -f ok2 && echo f >> c")
        self.assertNotEqual(p.returncode, 0)
        for _ in range(2):  # failing again does not repeat earlier steps
            self.assertNotEqual(self.kinet("continue").returncode, 0)
        self.touch("ok1")
        self.assertNotEqual(self.kinet("continue").returncode, 0)
        self.touch("ok2")
        self.assertEqual(self.kinet("continue").returncode, 0)
        self.assertEqual(self.read_lines("c"), ["a", "b", "d", "f"])

    def test_done_never_set_on_nonzero_exit(self):
        for code in (1, 2, 7, 255):
            with self.subTest(code=code):
                p = self.kinet("run", f"exit {code}", "--json")
                self.assertEqual(p.returncode, code)
                step = json.loads(p.stdout)["workflow"]["steps"][0]
                self.assertEqual((step["status"], step["exit"]), ("failed", code))

    def test_step_killed_by_signal_is_failed(self):
        p, data = self.kinet_json("run", "-s", "kill -9 $$")
        step = data["workflow"]["steps"][0]
        self.assertEqual(step["status"], "failed")
        self.assertEqual(step["exit"], 137)
        self.assertEqual(p.returncode, 137)

    def test_exit_code_is_the_failed_steps(self):
        self.assertEqual(self.kinet("run", "true && exit 3 && true").returncode, 3)

    def test_builtins_survive_resume(self):
        p = self.kinet("run", "mkdir -p sub && cd sub && export NODE_ENV=test && test -f ok && pwd > where && echo $NODE_ENV > val")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.touch("sub", "ok")
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(os.path.join(self.work, "sub", "where")) as f:
            self.assertEqual(f.read().strip(), os.path.join(self.work, "sub"))
        with open(os.path.join(self.work, "sub", "val")) as f:
            self.assertEqual(f.read().strip(), "test")
        self.assertEqual(self.only_state()["env"], {"NODE_ENV": "test"})

    def test_secret_export_value_never_saved(self):
        p, data = self.kinet_json("run", "export NODE_ENV=x API_TOKEN=hunter2 && test -n \"$API_TOKEN\" && false")
        self.assertEqual([s["status"] for s in data["workflow"]["steps"]], ["done", "done", "failed"])
        self.assertIn("env_not_saved", [w["code"] for w in data["warnings"]])
        self.assertNotIn("hunter2", p.stdout)
        self.assertNoSecretSaved("hunter2")
        self.assertIn("API_TOKEN", self.only_state()["env_unsaved"])
        self.assertEqual(self.only_state()["env"], {"NODE_ENV": "x"})

    def assertNoSecretSaved(self, secret):
        for root, _, files in os.walk(self.home):
            for name in files:
                with open(os.path.join(root, name), errors="replace") as f:
                    self.assertNotIn(secret, f.read(), name)

    def test_pending_secret_export_reads_value_from_shell_on_resume(self):
        self.kinet("run", "test -f ok && export API_TOKEN=hunter2 && test \"$API_TOKEN\" = fromshell")
        self.assertNoSecretSaved("hunter2")
        self.touch("ok")
        p, data = self.kinet_json("continue")
        self.assertEqual(p.returncode, 1)
        step = data["workflow"]["steps"][1]
        self.assertEqual(step["status"], "failed")
        self.assertIn("API_TOKEN not set", step["note"])
        env = dict(self.env, API_TOKEN="fromshell")
        p = self.kinet("continue", env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNoSecretSaved("hunter2")

    def test_cd_to_missing_dir_fails(self):
        p, data = self.kinet_json("run", "cd nowhere && echo x > never")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(data["workflow"]["steps"][0]["status"], "failed")
        self.assertFalse(os.path.exists(os.path.join(self.work, "never")))

    def test_continue_on_finished_workflow_by_id(self):
        p, data = self.kinet_json("run", "true")
        wf_id = data["workflow"]["id"]
        p = self.kinet("continue", "--id", wf_id)
        self.assertEqual(p.returncode, 0)
        self.assertIn("already finished", p.stdout)
        self.assertEqual(self.kinet("continue").returncode, 3)  # nothing current


class SignalTests(TempHomeCase):
    def _interrupt(self, sig, expected_exit):
        proc = self.spawn("run", "sleep 30 && echo never > never")
        child = self.wait_running_pid()
        os.kill(proc.pid, sig)
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, expected_exit, out + err)
        data = self.only_state()
        self.assertEqual(data["state"], "interrupted")
        self.assertEqual([s["status"] for s in data["steps"]], ["interrupted", "pending"])

        def gone():
            try:
                os.killpg(child, 0)
            except ProcessLookupError:
                return True
            return False
        self.wait_for(gone, timeout=5, what="child process group to exit")
        return data

    def test_sigint(self):
        self._interrupt(signal.SIGINT, 130)

    def test_sigterm(self):
        self._interrupt(signal.SIGTERM, 143)

    def test_interrupted_step_that_exits_zero_is_not_done(self):
        proc = self.spawn("run", "-s", "trap 'exit 0' INT; sleep 30")
        self.wait_running_pid()
        os.kill(proc.pid, signal.SIGINT)
        proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 130)
        self.assertEqual(self.only_state()["steps"][0]["status"], "interrupted")

    def test_interrupted_step_reruns_on_continue(self):
        self._interrupt(signal.SIGINT, 130)
        with open(os.path.join(self.only_state_path()), "r") as f:
            data = json.load(f)
        data["steps"][0]["cmd"] = "true"  # pretend the user fixed it (repair commands come later)
        with open(self.only_state_path(), "w") as f:
            json.dump(data, f)
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.work, "never")))

    def only_state_path(self):
        return self.state_files()[0]

    def test_sigkill_runner_marks_outcome_unknown(self):
        proc = self.spawn("run", "sleep 30")
        child = self.wait_running_pid()
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        os.killpg(child, signal.SIGKILL)  # the orphaned step keeps our pipes open
        proc.communicate(timeout=10)
        p, data = self.kinet_json("status")
        self.assertEqual(p.returncode, 0)
        step = data["workflow"]["steps"][0]
        self.assertEqual(step["status"], "interrupted")
        self.assertEqual(step["note"], "outcome unknown")
        self.assertEqual(data["workflow"]["state"], "interrupted")


class LockTests(TempHomeCase):
    def test_two_concurrent_continues(self):
        p = self.kinet("run", "test -f go && sleep 2 && echo ran >> c")
        self.assertEqual(p.returncode, 1)
        open(os.path.join(self.work, "go"), "w").close()
        first = self.spawn("continue")
        self.wait_running_pid(step_index=1)
        second = self.kinet("continue")
        self.assertEqual(second.returncode, 5, second.stdout + second.stderr)
        self.assertIn("being run by another process", second.stderr)
        out, err = first.communicate(timeout=20)
        self.assertEqual(first.returncode, 0, out + err)
        self.assertEqual(self.read_lines("c"), ["ran"])

    def test_locked_in_json_mode(self):
        p = self.kinet("run", "test -f go && sleep 2")
        open(os.path.join(self.work, "go"), "w").close()
        first = self.spawn("continue")
        self.wait_running_pid(step_index=1)
        second, data = self.kinet_json("continue")
        self.assertEqual(second.returncode, 5)
        self.assertEqual(data["error"]["code"], "locked")
        first.communicate(timeout=20)

    def test_status_works_while_running(self):
        proc = self.spawn("run", "sleep 2")
        self.wait_running_pid()
        p = self.kinet("status")
        self.assertEqual(p.returncode, 0)
        self.assertIn("running", p.stdout)
        proc.communicate(timeout=20)


if __name__ == "__main__":
    unittest.main()

"""Milestone 3: output capture and logs, stalls and timeouts, detached runs,
pause, abandon, clean and doctor."""

import json
import os
import signal
import stat
import time
import unittest

from helpers import TempHomeCase


class LogTests(TempHomeCase):
    def test_output_goes_to_log_and_stderr_not_stdout(self):
        p = self.kinet("run", "printf 'marker%s\\n' -one && printf 'marker%s\\n' -two >&2")
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("marker-one", p.stdout)
        self.assertIn("marker-one", p.stderr)
        self.assertIn("marker-two", p.stderr)
        steps = self.only_state()["steps"]
        for step, text in zip(steps, ("marker-one", "marker-two")):
            with open(step["log"], "rb") as f:
                self.assertIn(text.encode(), f.read())
            self.assertEqual(stat.S_IMODE(os.stat(step["log"]).st_mode), 0o600)

    def test_log_command(self):
        self.kinet("run", "-s", "echo hello", "-s", "echo boom >&2; exit 3")
        p = self.kinet("log", "1")
        self.assertEqual(p.returncode, 0)
        self.assertIn("hello", p.stdout)
        p = self.kinet("log")  # defaults to the failed step
        self.assertIn("boom", p.stdout)
        p, data = self.kinet_json("log", "2")
        self.assertEqual(data["step"], 2)
        self.assertIn("boom", data["text"])

    def test_log_attempts_are_kept(self):
        self.kinet("run", "-s", "echo try >> n; echo attempt-$(wc -l < n); false")
        self.kinet("retry")
        p = self.kinet("log", "1")
        self.assertIn("attempt 1", p.stdout)
        self.assertIn("attempt 2", p.stdout)

    def test_failure_tail(self):
        p, data = self.kinet_json("run", "-s", "seq 1 100; echo 'src/app.ts(14,3): error TS2304' >&2; exit 2")
        step = data["workflow"]["steps"][0]
        lines = step["stderr_tail"].split("\n")
        self.assertEqual(len(lines), 40)
        self.assertEqual(lines[-1], "src/app.ts(14,3): error TS2304")
        self.assertTrue(step["log"].endswith("1.log"))
        p = self.kinet("status")
        self.assertIn("  src/app.ts(14,3): error TS2304", p.stdout)
        p = self.kinet("continue")
        self.assertIn("  src/app.ts(14,3): error TS2304", p.stdout)

    def test_no_log_yet(self):
        self.kinet("run", "-s", "cd .", "-s", "false")
        p, data = self.kinet_json("log", "1")
        self.assertEqual(data["error"]["code"], "no_log")

    def test_renumbered_steps_get_their_own_log(self):
        self.kinet("run", "-s", "echo first", "-s", "false")
        self.kinet("insert", "--before", "1", "echo inserted")
        logs = [s.get("log") for s in self.only_state()["steps"]]
        self.assertEqual(len(set(logs)), 3, logs)


class OutputCleaningTests(unittest.TestCase):
    def test_erased_spinner_line_disappears(self):
        from kinet_cli.runner import clean_text
        # npm 12: a spinner frame, then "go to column 1" + "erase line".
        raw = b"Found 1 error in src/app.ts\x1b[90m:1\x1b[0m\r\n\r\n\xe2\xa0\x99\x1b[1G\x1b[0K\r\n"
        self.assertEqual(clean_text(raw), ["Found 1 error in src/app.ts:1"])
        self.assertEqual(clean_text(b"working \xe2\xa0\x99\r\x1b[Kdone\n"), ["done"])

    def test_progress_overwrites_keep_final_state(self):
        from kinet_cli.runner import clean_text
        self.assertEqual(clean_text(b"10%\r50%\r100% done\n"), ["100% done"])
        self.assertEqual(clean_text(b"\x1b[1Gstep 1\x1b[1Gstep 2\n"), ["step 2"])

    def test_error_line_prefers_the_cause(self):
        from kinet_cli.render import error_line
        self.assertEqual(error_line(["> tsc -p .", "src/app.ts:1:24 - error TS2307: Cannot find module",
                                     "1 import x", "Found 1 error in src/app.ts:1"]),
                         "src/app.ts:1:24 - error TS2307: Cannot find module")
        self.assertEqual(error_line(["Traceback (most recent call last):", "  File x",
                                     "ModuleNotFoundError: No module named 'config'"]),
                         "ModuleNotFoundError: No module named 'config'")
        self.assertEqual(error_line(["building", "nothing matched"]), "nothing matched")


class FailureDetailTests(TempHomeCase):
    def test_failure_shows_error_not_spinner_debris(self):
        step = ("printf 'src/app.ts:1:24 - error TS2307: Cannot find module x\\n\\nFound 1 error\\n\\n'; "
                "printf '\\342\\240\\231\\033[1G\\033[0K\\n'; exit 2")
        p = self.kinet("run", "-s", step)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("  src/app.ts:1:24 - error TS2307: Cannot find module x", p.stdout)
        self.assertNotIn("\u2819", p.stdout)
        p = self.kinet("status")
        self.assertIn("  src/app.ts:1:24 - error TS2307: Cannot find module x", p.stdout)


class StallTests(TempHomeCase):
    def test_stall_stops_quiet_step(self):
        t0 = time.time()
        p, data = self.kinet_json("run", "--stall", "1s", "-s", "printf '? Deploy to production? (y/N) '; sleep 30")
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(p.returncode, 6)
        step = data["workflow"]["steps"][0]
        self.assertEqual(step["status"], "stalled")
        self.assertEqual(step["note"], "no output for 1s")
        self.assertIn("stalled", [w["code"] for w in data["warnings"]])
        p = self.kinet("status")
        self.assertIn("stalled · no output for 1s", p.stdout)

    def test_stall_screen(self):
        p = self.kinet("run", "--stall", "1s", "-s", "printf '? Deploy to production? (y/N) '; sleep 30")
        self.assertEqual(p.returncode, 6)
        self.assertIn("It may be waiting for input. Last line printed:", p.stdout)
        self.assertIn("    ? Deploy to production? (y/N)", p.stdout)
        self.assertIn("Next: kinet fix", p.stdout)

    def test_stall_setting_is_kept_for_continue(self):
        self.kinet("run", "--stall", "1s", "-s", "test -f ok || sleep 30", "-s", "echo b")
        t0 = time.time()
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 6)
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(self.only_state()["limits"]["stall_s"], 1.0)
        self.assertEqual(self.kinet("continue", "--stall", "off", "--timeout", "1s").returncode, 6)
        self.assertEqual(self.only_state()["limits"], {"stall_s": None, "timeout_s": 1.0})

    def test_output_keeps_a_step_alive(self):
        p = self.kinet("run", "--stall", "1s", "-s", "for i in 1 2 3 4; do echo $i; sleep 0.5; done")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_timeout(self):
        p, data = self.kinet_json("run", "--timeout", "1s", "-s", "while true; do echo tick; sleep 0.2; done")
        self.assertEqual(p.returncode, 6)
        self.assertEqual(data["workflow"]["steps"][0]["note"], "timed out after 1s")

    def test_default_stall_is_ten_minutes(self):
        self.kinet("run", "true")
        self.assertEqual(self.only_state()["limits"], {"stall_s": 600.0, "timeout_s": None})

    def test_stdin_is_dev_null_without_a_terminal(self):
        t0 = time.time()
        p, data = self.kinet_json("run", "-s", "read answer || exit 9")
        self.assertEqual(p.returncode, 9)
        self.assertLess(time.time() - t0, 5)
        p = self.kinet("run", "-s", "read answer || exit 9", input="yes\n")
        self.assertEqual(p.returncode, 9)  # piped input is not passed to steps


class TerminalTests(TempHomeCase):
    """Steps run on a pseudo-terminal when Kinet is in one."""

    def test_step_sees_a_terminal_and_output_is_logged(self):
        code, out = self.run_pty("run", "-s", "test -t 0 && test -t 1 && echo IS-A-$((1+1))-TTY")
        self.assertEqual(code, 0, out)
        self.assertIn("IS-A-2-TTY", out)
        with open(self.only_state()["steps"][0]["log"], "rb") as f:
            self.assertIn(b"IS-A-2-TTY", f.read())

    def test_keystrokes_are_forwarded(self):
        code, out = self.run_pty("run", "-s", "printf 'name? '; read x; echo \"got $x\"",
                                 script=[(b"name? ", b"bob\r")])
        self.assertEqual(code, 0, out)
        self.assertIn("got bob", out)

    def test_ctrl_c_interrupts_the_step(self):
        code, out = self.run_pty("run", "sleep 30 && echo never", script=[(b"1/2  sleep 30", b"\x03")])
        self.assertEqual(code, 130, out)
        self.assertEqual(self.only_state()["steps"][0]["status"], "interrupted")
        self.assertIn("Interrupted at step 1", out)

    def test_terminal_is_restored(self):
        # After kinet exits (even on Ctrl+C), the user's terminal is back in normal line mode.
        import shlex, sys
        kinet = " ".join(shlex.quote(a) for a in self.argv())
        shell = f"{kinet} run 'sleep 30'; stty -a | grep -Eo '(-)?icanon' | head -1"
        code, out = self.run_pty(argv=["/bin/sh", "-c", shell], script=[(b"1/1  sleep 30", b"\x03")])
        self.assertEqual(out.strip().splitlines()[-1], "icanon", out)


class DetachTests(TempHomeCase):
    def wait_state(self, want, timeout=15):
        return self.wait_for(lambda: self.only_state()["state"] == want, timeout, f"state {want}")

    def test_detached_run_survives_and_reports(self):
        t0 = time.time()
        p = self.kinet("run", "--detach", "echo a >> out && sleep 1.5 && echo b >> out")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(time.time() - t0, 3)
        self.assertIn("Safe to close this terminal", p.stdout)
        p, data = self.kinet_json("status")
        self.assertEqual(data["workflow"]["state"], "detached")
        self.wait_state("finished")
        self.assertEqual(self.read_lines("out"), ["a", "b"])
        wf = self.only_state()
        self.assertTrue(os.path.exists(os.path.join(self.home, "logs", wf["id"], "runner.log")))

    def test_detached_json(self):
        p, data = self.kinet_json("run", "--detach", "sleep 0.5")
        self.assertEqual(p.returncode, 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["workflow"]["state"], "detached")
        self.assertEqual(p.stdout.count("\n"), 1)
        self.wait_state("finished")

    def test_detached_failure_is_recorded(self):
        self.kinet("run", "--detach", "true && exit 4")
        self.wait_state("failed")
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 4)

    def test_killed_runner_means_outcome_unknown(self):
        self.kinet("run", "--detach", "sleep 30")
        child = self.wait_running_pid()
        runner_pid = self.only_state()["runner"]["pid"]
        os.kill(runner_pid, signal.SIGKILL)
        os.killpg(child, signal.SIGKILL)
        time.sleep(0.3)
        p, data = self.kinet_json("status")
        self.assertEqual(data["workflow"]["steps"][0]["note"], "outcome unknown")

    def test_pause_from_another_terminal(self):
        self.kinet("run", "--detach", "echo one >> p && sleep 1 && echo two >> p")
        self.wait_running_pid(step_index=1)
        p = self.kinet("pause")
        self.assertEqual(p.returncode, 0)
        self.assertIn("pause after the step it is running", p.stdout)
        self.wait_state("paused")
        self.assertEqual(self.read_lines("p"), ["one"])
        self.assertEqual(self.kinet("continue").returncode, 0)
        self.assertEqual(self.read_lines("p"), ["one", "two"])


class PauseAbandonTests(TempHomeCase):
    def test_pause_foreground_run(self):
        proc = self.spawn("run", "sleep 1 && echo two >> p")
        self.wait_running_pid()
        self.assertEqual(self.kinet("stop").returncode, 0)
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 1, out + err)
        self.assertIn("Paused before step 2", out)
        self.assertEqual(self.only_state()["state"], "paused")
        self.assertEqual(self.read_lines("p"), [])

    def test_pause_when_not_running(self):
        self.kinet("run", "false")
        p = self.kinet("pause")
        self.assertEqual(p.returncode, 0)
        self.assertIn("isn't running", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "workflows", self.only_state()["id"] + ".pause")))

    def test_old_pause_request_does_not_stop_a_new_run(self):
        self.kinet("run", "false && true")
        wf_id = self.only_state()["id"]
        with open(os.path.join(self.home, "workflows", wf_id + ".pause"), "w") as f:
            f.write("old")
        self.assertEqual(self.kinet("replace", "1", "true").returncode, 0)

    def test_abandon(self):
        _, data = self.kinet_json("run", "false")
        wf_id = data["workflow"]["id"]
        p = self.kinet("abandon")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.only_state()["state"], "abandoned")
        self.assertEqual(self.kinet("continue").returncode, 3)
        p, data = self.kinet_json("continue", "--id", wf_id)
        self.assertEqual((p.returncode, data["error"]["code"]), (3, "abandoned"))

    def test_abandon_running_workflow_refused(self):
        proc = self.spawn("run", "sleep 2")
        self.wait_running_pid()
        p = self.kinet("abandon")
        self.assertEqual(p.returncode, 5)
        self.assertIn("kinet pause", p.stderr)
        proc.communicate(timeout=15)

    def test_no_workflow_message_mentions_last_one(self):
        _, data = self.kinet_json("run", "true")
        p = self.kinet("status")
        self.assertEqual(p.returncode, 3)
        self.assertIn(f"The last one here, {data['workflow']['id']}, finished", p.stderr)


class CleanDoctorTests(TempHomeCase):
    def age(self, days):
        path = self.state_files()[0]
        with open(path) as f:
            data = json.load(f)
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        data["updated_at"] = old
        with open(path, "w") as f:
            json.dump(data, f)
        return data["id"]

    def test_clean_removes_only_old_closed_workflows(self):
        self.kinet("run", "echo hi")
        old_id = self.age(40)
        self.kinet("run", "echo hi")  # finished, recent
        self.kinet("run", "false")  # open
        p, data = self.kinet_json("clean", "--dry-run")
        self.assertEqual(data["removed"], [old_id])
        self.assertEqual(len(self.state_files()), 3)
        p, data = self.kinet_json("clean")
        self.assertEqual(data["removed"], [old_id])
        self.assertEqual(len(self.state_files()), 2)
        self.assertFalse(os.path.exists(os.path.join(self.home, "logs", old_id)))
        p, data = self.kinet_json("clean", "--older-than", "0s")
        self.assertEqual(len(data["removed"]), 1)  # the recent finished one; the open one stays
        self.assertEqual(self.only_state()["state"], "failed")

    def test_doctor(self):
        self.kinet("run", "true")
        p = self.kinet("doctor")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("python", p.stdout)
        p, data = self.kinet_json("doctor")
        names = {c["name"]: c["status"] for c in data["checks"]}
        self.assertEqual(names["python"], "ok")
        self.assertEqual(names["permissions"], "ok")
        os.chmod(self.state_files()[0], 0o644)
        _, data = self.kinet_json("doctor")
        self.assertEqual({c["name"]: c["status"] for c in data["checks"]}["permissions"], "warn")

    def test_doctor_repairs_stale_runner(self):
        _, data = self.kinet_json("run", "true")
        path = self.state_files()[0]
        with open(path) as f:
            wf = json.load(f)
        wf["state"] = "running"
        wf["steps"][0]["status"] = "running"
        with open(path, "w") as f:
            json.dump(wf, f)
        _, data = self.kinet_json("doctor")
        self.assertEqual({c["name"]: c["status"] for c in data["checks"]}["stale_locks"], "warn")
        self.assertEqual(self.only_state()["steps"][0]["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()

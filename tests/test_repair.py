"""Milestone 2: repair commands, undo, run-once steps, side-effect warnings, staleness."""

import json
import os
import subprocess
import unittest

from helpers import TempHomeCase

from kinet_cli.parser import side_effect_match


class RepairCase(TempHomeCase):
    def touch(self, *parts):
        open(os.path.join(self.work, *parts), "w").close()

    def cmds(self):
        return [s["cmd"] for s in self.only_state()["steps"]]

    def statuses(self):
        return [s["status"] for s in self.only_state()["steps"]]

    def failed_run(self):
        """echo a >> c, false, echo c >> c — fails at step 2."""
        p = self.kinet("run", "-s", "echo a >> c", "-s", "false", "-s", "echo c >> c")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)


class ReplaceTests(RepairCase):
    def test_replace_and_continue(self):
        self.failed_run()
        p = self.kinet("replace", "2", "echo b >> c")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("↻ step 2  false  →  echo b >> c", p.stdout)
        self.assertIn("done earlier", p.stdout)
        self.assertEqual(self.read_lines("c"), ["a", "b", "c"])
        edits = self.only_state()["edits"]
        self.assertEqual([(e["op"], e["step"], e["from"], e["to"]) for e in edits],
                         [("replace", 2, "false", "echo b >> c")])

    def test_replace_defaults_to_failed_step_and_alias(self):
        self.failed_run()
        p = self.kinet("fix", "echo b >> c")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.cmds(), ["echo a >> c", "echo b >> c", "echo c >> c"])

    def test_replace_no_run(self):
        self.failed_run()
        p = self.kinet("replace", "2", "true", "--no-run")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.statuses(), ["done", "pending", "pending"])
        self.assertEqual(self.read_lines("c"), ["a"])
        self.assertIn("Next: kinet continue", p.stdout)

    def test_replace_dry_run_saves_nothing(self):
        self.failed_run()
        before = self.only_state()
        p = self.kinet("replace", "2", "true", "--dry-run")
        self.assertEqual(p.returncode, 0)
        self.assertIn("Dry run", p.stdout)
        self.assertEqual(self.only_state(), before)

    def test_replace_without_command_needs_terminal(self):
        self.failed_run()
        p, data = self.kinet_json("replace", "2")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(data["error"]["code"], "usage_error")

    def test_replace_unchanged(self):
        self.failed_run()
        p = self.kinet("replace", "2", "false")
        self.assertEqual(p.returncode, 0)
        self.assertIn("unchanged", p.stdout)
        self.assertEqual(self.only_state()["edits"], [])

    def test_replace_never_saves_secret(self):
        self.failed_run()
        p = self.kinet("replace", "2", "export API_TOKEN=s3cret")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for root, _, files in os.walk(self.home):
            for name in files:
                with open(os.path.join(root, name)) as f:
                    self.assertNotIn("s3cret", f.read())

    def test_json_envelope(self):
        self.failed_run()
        p, data = self.kinet_json("replace", "2", "true", "--no-run")
        self.assertTrue(data["ok"])
        self.assertEqual(data["edit"]["op"], "replace")
        self.assertEqual([a["action"] for a in data["next"]][:1], ["continue"])


class InsertSkipTests(RepairCase):
    def test_insert_before_and_after_renumber(self):
        self.failed_run()
        self.kinet("insert", "--before", "2", "echo x >> c", "--no-run")
        self.kinet("add", "--after", "4", "echo z >> c", "--no-run")
        self.assertEqual(self.cmds(), ["echo a >> c", "echo x >> c", "false", "echo c >> c", "echo z >> c"])
        self.assertEqual([s["n"] for s in self.only_state()["steps"]], [1, 2, 3, 4, 5])

    def test_insert_default_is_before_failed_step_then_continues(self):
        self.failed_run()
        p = self.kinet("insert", "echo x >> c")
        self.assertEqual(p.returncode, 1)  # runs the new step, then the still-failing one
        self.assertEqual(self.read_lines("c"), ["a", "x"])
        self.assertEqual(self.statuses(), ["done", "done", "failed", "pending"])

    def test_insert_out_of_range(self):
        self.failed_run()
        p, data = self.kinet_json("insert", "--before", "9", "true")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(data["error"]["code"], "no_such_step")

    def test_skip_then_continue(self):
        self.failed_run()
        p = self.kinet("skip")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.statuses(), ["done", "skipped", "done"])
        self.assertEqual(self.read_lines("c"), ["a", "c"])

    def test_skip_done_step_refused(self):
        self.failed_run()
        p = self.kinet("skip", "1")
        self.assertEqual(p.returncode, 2)


class RerunUndoTests(RepairCase):
    def test_rerun_marks_pending_without_running(self):
        self.failed_run()
        self.kinet("replace", "2", "true", "--no-run")
        p = self.kinet("rerun", "1")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.statuses(), ["pending"] * 3)
        self.assertEqual(self.only_state()["state"], "paused")
        self.assertEqual(self.read_lines("c"), ["a"])
        self.assertEqual(self.kinet("continue").returncode, 0)
        self.assertEqual(self.read_lines("c"), ["a", "a", "c"])

    def test_undo_each_operation(self):
        self.failed_run()
        original = self.only_state()["steps"]
        self.kinet("insert", "--before", "1", "echo first", "--no-run")
        self.kinet("skip", "3", "--no-run")
        self.kinet("replace", "4", "echo C", "--no-run")
        self.kinet("rerun", "2")
        self.assertEqual(len(self.only_state()["edits"]), 4)
        for _ in range(4):
            p = self.kinet("undo")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        data = self.only_state()
        self.assertEqual(data["edits"], [])
        self.assertEqual([(s["n"], s["cmd"], s["status"]) for s in data["steps"]],
                         [(s["n"], s["cmd"], s["status"]) for s in original])
        self.assertEqual(data["state"], "failed")
        p, err = self.kinet_json("undo")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(err["error"]["code"], "nothing_to_undo")

    def test_repairs_counted_in_summary(self):
        self.failed_run()
        self.kinet("insert", "--before", "2", "true", "--no-run")
        p = self.kinet("replace", "3", "true")
        self.assertIn("(2 repairs)", p.stdout)


class RetryTests(RepairCase):
    def test_retry_runs_failed_step_once_by_default(self):
        p = self.kinet("run", "echo x >> n && false")
        self.assertEqual(p.returncode, 1)
        p = self.kinet("retry")
        self.assertEqual(p.returncode, 1)
        data = self.only_state()
        self.assertEqual(data["steps"][1]["attempts"], 2)  # never more than asked

    def test_retry_times_until_success(self):
        p = self.kinet("run", "-s", "echo x >> n; test $(wc -l < n) -ge 4")
        self.assertEqual(p.returncode, 1)
        p = self.kinet("retry", "--times", "5", "--delay", "0.1s")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.read_lines("n")), 4)
        self.assertIn("attempt 3 of 5", p.stdout)

    def test_retry_times_stops_at_limit(self):
        self.kinet("run", "-s", "echo x >> n; false")
        p = self.kinet("retry", "--times", "3")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.read_lines("n")), 4)  # 1 original + 3 tries

    def test_retry_nothing_failed(self):
        self.kinet("run", "true && sleep 0")
        _, data = self.kinet_json("retry", "--id", self.only_state()["id"])
        self.assertEqual(data["error"]["code"], "nothing_to_retry")

    def test_bad_delay(self):
        self.failed_run()
        self.assertEqual(self.kinet("retry", "--delay", "soon").returncode, 2)


class RunOnceTests(RepairCase):
    def test_once_step_refused_everywhere_until_forced(self):
        p = self.kinet("run", "-s", "echo build", "-o", "echo p >> pub; false", "-s", "echo after")
        self.assertEqual(p.returncode, 1)
        self.assertTrue(self.only_state()["steps"][1]["started_once"])

        p = self.kinet("continue")
        self.assertEqual(p.returncode, 7)
        self.assertIn("Step 2 is run-once and has already started", p.stdout)
        self.assertIn("kinet rerun 2 --force-once", p.stdout)
        p, data = self.kinet_json("continue")
        self.assertEqual(p.returncode, 7)
        self.assertIn("run_once_refused", [w["code"] for w in data["warnings"]])
        self.assertEqual([a["action"] for a in data["next"]], ["skip", "rerun"])

        for args in (("retry",), ("retry", "2"), ("rerun", "2"), ("rerun", "1")):
            with self.subTest(args=args):
                p = self.kinet(*args)
                self.assertEqual(p.returncode, 7, p.stdout + p.stderr)
        self.assertEqual(self.read_lines("pub"), ["p"])

        p, data = self.kinet_json("rerun", "2", "--force-once")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(data["error"]["code"], "needs_confirmation")
        self.assertEqual(self.kinet("rerun", "2", "--force-once", "--yes").returncode, 0)
        self.assertEqual(self.kinet("continue").returncode, 1)
        self.assertEqual(self.read_lines("pub"), ["p", "p"])
        self.assertEqual(self.kinet("continue").returncode, 7)  # the override was used up
        self.assertEqual(self.read_lines("pub"), ["p", "p"])

    def test_once_step_runs_normally_the_first_time(self):
        p = self.kinet("run", "-s", "test -f ok", "-o", "echo p >> pub")
        self.assertEqual(p.returncode, 1)
        self.touch("ok")
        self.assertEqual(self.kinet("continue").returncode, 0)
        self.assertEqual(self.read_lines("pub"), ["p"])

    def test_interrupted_once_step_is_protected(self):
        import signal
        proc = self.spawn("run", "-o", "sleep 30")
        self.wait_running_pid()
        os.kill(proc.pid, signal.SIGINT)
        proc.communicate(timeout=15)
        self.assertEqual(self.kinet("continue").returncode, 7)

    def test_skip_is_allowed(self):
        self.kinet("run", "-o", "false", "-s", "echo after >> c")
        self.assertEqual(self.kinet("skip", "1").returncode, 0)
        self.assertEqual(self.read_lines("c"), ["after"])


class SideEffectTests(RepairCase):
    def test_patterns(self):
        for cmd in ["git push origin main", "npm publish", "twine upload dist/*", "docker push x",
                    "kubectl apply -f a.yml", "kubectl delete pod x", "terraform apply", "terraform destroy",
                    "rm -rf build", "rm -fr build", "curl -X POST https://x", "curl --request DELETE x",
                    "npm run deploy", "./release.sh", "python manage.py migrate", "pip upload x"]:
            self.assertIsNotNone(side_effect_match(cmd), cmd)
        for cmd in ["git status", "npm test", "rm -f x", "curl https://x", "make build", "git pull"]:
            self.assertIsNone(side_effect_match(cmd), cmd)

    def test_retry_risky_step_needs_yes(self):
        self.kinet("run", "-s", "true", "-s", "echo x >> c; false # deploy")
        p, data = self.kinet_json("retry")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(data["error"]["code"], "needs_confirmation")
        self.assertEqual([w["code"] for w in data["warnings"]], ["side_effect_risk"])
        self.assertEqual(data["next"][0]["argv"], ["kinet", "retry", "--yes", "--json"])
        self.assertEqual(self.read_lines("c"), ["x"])  # nothing ran
        p = self.kinet("retry")
        self.assertEqual(p.returncode, 4)
        self.assertIn("may change something outside this machine", p.stderr)
        self.assertEqual(self.kinet("retry", "--yes").returncode, 1)
        self.assertEqual(self.read_lines("c"), ["x", "x"])

    def test_rerun_risky_done_step_needs_yes(self):
        self.kinet("run", "-s", "echo release-notes", "-s", "false")
        self.assertEqual(self.kinet("rerun", "1").returncode, 4)
        self.assertEqual(self.kinet("rerun", "1", "--yes").returncode, 0)

    def test_first_run_of_risky_step_does_not_ask(self):
        self.failed_run()
        self.assertEqual(self.kinet("replace", "2", "echo deploy").returncode, 0)


class ContinueSideEffectTests(RepairCase):
    """`continue` (and repairs that continue) ask before re-running a tried risky step."""

    def risky_failure(self):
        p = self.kinet("run", "-s", "echo a >> c", "-s", "echo push >> c; test -f ok # git push")
        self.assertEqual(p.returncode, 1)

    def test_continue_asks_in_json_mode(self):
        self.risky_failure()
        p, data = self.kinet_json("continue")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(data["error"]["code"], "needs_confirmation")
        self.assertEqual([w["code"] for w in data["warnings"]], ["side_effect_risk"])
        self.assertEqual(data["next"][0]["argv"], ["kinet", "continue", "--yes", "--json"])
        self.assertEqual(self.read_lines("c"), ["a", "push"])  # nothing ran
        self.touch("ok")
        self.assertEqual(self.kinet("continue", "--yes").returncode, 0)
        self.assertEqual(self.read_lines("c"), ["a", "push", "push"])

    def test_continue_without_terminal_says_how(self):
        self.risky_failure()
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 4)
        self.assertIn("Run it again anyway?", p.stderr)
        self.assertIn("kinet continue --yes", p.stderr)

    def test_approval_from_rerun_is_not_asked_twice_and_is_used_up(self):
        self.risky_failure()
        self.assertEqual(self.kinet("rerun", "2", "--yes").returncode, 0)
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)  # ran (and failed again) without asking
        self.assertEqual(self.kinet("continue").returncode, 4)  # the approval covered one start

    def test_insert_before_risky_step_saves_edit_then_asks(self):
        self.risky_failure()
        p, data = self.kinet_json("insert", "touch ok")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(data["next"][0]["argv"], ["kinet", "continue", "--yes", "--json"])
        self.assertEqual(self.cmds()[1], "touch ok")  # the edit was saved
        self.assertEqual(self.kinet("continue", "--yes").returncode, 0)

    def test_first_attempt_never_asks(self):
        p = self.kinet("run", "-s", "test -f ok", "-s", "echo x >> c # deploy")
        self.assertEqual(p.returncode, 1)
        self.touch("ok")
        self.assertEqual(self.kinet("continue").returncode, 0)

    def test_declining_runs_nothing(self):
        self.risky_failure()
        code, out = self.run_pty("continue", script=[(b"[y/N]", b"\r")])
        self.assertEqual(code, 1, out)
        self.assertIn("Running it again could repeat that change. Run it again anyway? [y/N]", out)
        self.assertIn("Stopped before running anything.", out)
        self.assertEqual(self.read_lines("c"), ["a", "push"])


class StalenessTests(RepairCase):
    def setUp(self):
        super().setUp()
        git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        with open(os.path.join(self.work, "tracked.txt"), "w") as f:
            f.write("one\n")
        subprocess.run(git + ["add", "."], cwd=self.work, check=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], cwd=self.work, check=True)

    def test_files_changed_since_steps_finished(self):
        p = self.kinet("run", "echo a && test -f ok")
        self.assertEqual(p.returncode, 1)
        self.assertIn("cwd", self.only_state()["steps"][0]["context"])
        p, data = self.kinet_json("status")
        self.assertEqual(data["warnings"], [])
        self.touch("ok")  # the "fix" changes git status
        p, data = self.kinet_json("continue")
        self.assertEqual(p.returncode, 0)
        stale = [w for w in data["warnings"] if w["code"] == "stale_context"]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["steps"], [1])

    def test_human_warning_without_terminal_has_no_countdown(self):
        self.kinet("run", "echo a && test -f ok")
        self.touch("ok")
        p = self.kinet("continue")
        self.assertEqual(p.returncode, 0)
        self.assertIn("Files changed since step 1 finished (git status differs).", p.stdout)
        self.assertIn("kinet rerun 1", p.stdout)
        self.assertNotIn("Continuing in 3s", p.stdout)

    def test_no_warning_when_nothing_changed(self):
        self.kinet("run", "echo a && test -f ../ok")
        open(os.path.join(self.tmp, "ok"), "w").close()  # outside the repo
        _, data = self.kinet_json("continue")
        self.assertEqual(data["warnings"], [])

    def test_head_change(self):
        self.kinet("run", "echo a && test -f ok")
        subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", "two"], cwd=self.work, check=True)
        self.touch("ok")
        p = self.kinet("continue")
        self.assertIn("The git commit changed since step 1 finished", p.stdout)


class InteractiveTests(RepairCase):
    """Driven through a pseudo-terminal with scripted keys."""

    def test_fix_edits_the_old_command_in_place(self):
        self.kinet("run", "-s", "echo a >> c", "-s", "echo b >> c; false")
        # Prefilled with the old command: go to the end, delete "; false", save.
        code, out = self.run_pty("fix", script=[(b"> ", b"\x05" + b"\x7f" * 7 + b"\r")])
        self.assertEqual(code, 0, out)
        self.assertIn("Edit step 2 (Enter to save and continue, Ctrl+C to cancel):", out)
        self.assertEqual(self.cmds(), ["echo a >> c", "echo b >> c"])
        self.assertEqual(self.read_lines("c"), ["a", "b", "b"])

    def test_fix_editing_keys(self):
        self.kinet("run", "-s", "echo hello", "-s", "false")
        # Home, Ctrl+K (clear), type; left, left, right; Ctrl+W deletes "printf "; type.
        keys = b"\x01\x0bprintf x\x1b[D\x1b[D\x1b[C\x17echo done "
        code, out = self.run_pty("replace", "1", "--no-run", script=[(b"> ", keys + b"\r")])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.cmds(), ["echo done x", "false"])

    def test_fix_ctrl_c_cancels(self):
        self.failed_run()
        code, out = self.run_pty("fix", script=[(b"> ", b"\x03")])
        self.assertEqual(code, 1, out)
        self.assertIn("Cancelled", out)
        self.assertEqual(self.only_state()["edits"], [])

    def test_side_effect_prompt(self):
        self.kinet("run", "-s", "echo x >> c; false # git push")
        code, out = self.run_pty("retry", script=[(b"[y/N]", b"n\r")])
        self.assertEqual(code, 1, out)
        self.assertIn("Running it again could repeat that change. Retry anyway? [y/N]", out)
        self.assertEqual(self.read_lines("c"), ["x"])
        code, out = self.run_pty("retry", script=[(b"[y/N]", b"y\r"), (b"What next?", b"q")])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.read_lines("c"), ["x", "x"])

    def test_staleness_countdown_can_be_stopped(self):
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        self.kinet("run", "echo a >> c && test -f ok && echo b >> c")
        self.touch("ok")
        code, out = self.run_pty("continue", script=[(b"press Ctrl+C", b"\x03")])
        self.assertEqual(code, 130, out)
        self.assertIn("Continuing in 3s", out)
        self.assertEqual(self.read_lines("c"), ["a"])
        code, out = self.run_pty("continue", "--yes")
        self.assertEqual(code, 0, out)
        self.assertNotIn("Continuing in 3s", out)
        self.assertEqual(self.read_lines("c"), ["a", "b"])


if __name__ == "__main__":
    unittest.main()

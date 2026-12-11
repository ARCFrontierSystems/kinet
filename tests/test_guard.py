"""Protected files and check steps: only a person at a terminal can weaken them."""

import json
import os

from helpers import TempHomeCase

from kinet_cli import mcp, protect


class GuardCase(TempHomeCase):
    def write(self, rel, text="x\n"):
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def setUp(self):
        super().setUp()
        self.write("tests/a.test.js", "expect(1).toBe(1)\n")
        self.write("src/app.js", "module.exports = 1\n")

    def project_files(self):
        out = []
        for dirpath, _, names in os.walk(self.work):
            out += [os.path.relpath(os.path.join(dirpath, n), self.work) for n in names]
        return sorted(out)

    def check_run(self):
        """echo a >> c (done), check `test -f pass` (fails), echo c >> c (pending)."""
        p = self.kinet("run", "--protect", "tests/**", "-s", "echo a >> c", "-c", "test -f pass", "-s", "echo c >> c")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def assert_needs_person(self, proc, data, code):
        self.assertEqual(proc.returncode, 8, proc.stdout + proc.stderr)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], code)
        self.assertEqual(data["next"][0]["action"], "ask_user")
        self.assertNotIn("--json", data["next"][0]["argv"])
        self.assertNotIn("--yes", data["next"][0]["argv"])

    def steps(self):
        return self.only_state()["steps"]


class MatcherTests(GuardCase):
    def test_patterns(self):
        m = protect.Matcher(["*.test.ts", "tests/**", "src/*.py", "fixtures"])
        self.assertTrue(m.matches("a.test.ts"))
        self.assertTrue(m.matches("deep/er/b.test.ts"))
        self.assertTrue(m.matches("tests/x/y.js"))
        self.assertTrue(m.matches("src/a.py"))
        self.assertFalse(m.matches("src/sub/a.py"))
        self.assertTrue(m.matches("lib/fixtures/data.json"))  # a name matches a folder at any depth
        self.assertFalse(m.matches("src/app.js"))

    def test_skips_git_and_node_modules_unless_named(self):
        self.write("node_modules/pkg/x.test.js")
        self.write(".git/x.test.js")
        self.assertEqual(protect.matching_files(self.work, ["*.test.js"]), ["tests/a.test.js"])
        self.assertIn("node_modules/pkg/x.test.js", protect.matching_files(self.work, ["node_modules/**"]))

    def test_symlinked_folder_is_not_followed(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "z.test.js"), "w") as f:
            f.write("x")
        os.symlink(outside, os.path.join(self.work, "linked"))
        self.assertEqual(protect.matching_files(self.work, ["*.test.js"]), ["tests/a.test.js"])

    def test_bad_patterns_refused(self):
        for bad in ("/etc/**", "../x", "~/x", " "):
            p = self.kinet("run", "--protect", bad, "true")
            self.assertEqual(p.returncode, 2, bad)
        self.assertEqual(self.state_files(), [])

    def test_check_suggestion_heuristic(self):
        for cmd in ("npm test", "npm run lint", "pytest -q", "python -m pytest", "go test ./...", "cargo test",
                    "make test", "npx tsc --noEmit", "ruff check .", "yarn typecheck"):
            self.assertTrue(protect.looks_like_check(cmd), cmd)
        for cmd in ("npm install", "npm run build", "make", "go build", "echo test", "cargo build"):
            self.assertFalse(protect.looks_like_check(cmd), cmd)


class ProtectedFilesTests(GuardCase):
    def test_fingerprints_saved_outside_the_project(self):
        before = self.project_files()
        self.check_run()
        self.assertFalse(os.path.exists(os.path.join(self.work, ".git")))  # works outside git
        data = self.only_state()
        self.assertEqual(data["protect"], ["tests/**"])
        self.assertEqual(list(data["protected"]), ["tests/a.test.js"])
        self.assertEqual(self.project_files(), sorted(before + ["c"]))  # only the step's own output

    def test_changed_test_blocks_continue(self):
        self.check_run()
        self.write("tests/a.test.js", "// expect(1).toBe(2)\n")
        self.write("pass")
        proc, data = self.kinet_json("continue")
        self.assert_needs_person(proc, data, "protected_files_changed")
        self.assertEqual(data["error"]["files"], {"changed": ["tests/a.test.js"], "added": [], "deleted": []})
        self.assertEqual(self.read_lines("c"), ["a"])  # nothing ran
        self.assertEqual(self.steps()[1]["status"], "failed")

    def test_added_and_deleted_files_detected(self):
        self.check_run()
        os.unlink(os.path.join(self.work, "tests/a.test.js"))
        self.write("tests/new.test.js")
        proc, data = self.kinet_json("continue")
        self.assertEqual(proc.returncode, 8)
        self.assertEqual(data["error"]["files"],
                         {"changed": [], "added": ["tests/new.test.js"], "deleted": ["tests/a.test.js"]})

    def test_no_bypass_through_flags_or_repairs(self):
        self.check_run()
        self.write("tests/a.test.js", "changed\n")
        self.write("pass")
        attempts = [
            ("continue", "--yes"),
            ("continue", "--events"),
            ("retry",),
            ("retry", "--yes"),
            ("insert", "--before", "2", "true"),
            ("replace", "3", "echo z >> c"),
        ]
        for argv in attempts:
            proc = self.kinet(*argv)
            self.assertEqual(proc.returncode, 8, (argv, proc.stdout, proc.stderr))
            if "--events" in argv:
                self.assertEqual(json.loads(proc.stdout)["error"]["code"], "protected_files_changed")
            else:
                self.assertIn("tests/a.test.js", proc.stderr)
        self.assertEqual(self.read_lines("c"), ["a"])
        self.assertEqual([s["cmd"] for s in self.steps()], ["echo a >> c", "test -f pass", "echo c >> c"])

    def test_mcp_cannot_approve(self):
        self.check_run()
        self.write("tests/a.test.js", "changed\n")
        for name, args in (("continue", {"yes": True}), ("retry", {"yes": True}), ("skip", {"step": 3, "yes": True})):
            envelope, code = mcp.call_tool(name, dict(args, cwd=self.work))
            self.assertEqual(code, 8, (name, envelope))
            self.assertEqual(envelope["next"][0]["action"], "ask_user")

    def test_person_approves_in_terminal(self):
        self.check_run()
        self.write("tests/a.test.js", "fixed the test\n")
        self.write("pass")
        code, out = self.run_pty("continue", script=[(b"Accept these changes", b"y\n")])
        self.assertEqual(code, 0, out)
        self.assertIn("changed  tests/a.test.js", out)
        self.assertIn("Checks weakened: 1 protected file changed (approved in terminal)", out)
        audit = self.only_state()["audit"]
        self.assertEqual(audit[0]["kind"], "protected_files_changed")
        self.assertEqual(audit[0]["approved"], "terminal")
        self.assertEqual(self.read_lines("c"), ["a", "c"])

    def test_person_declines(self):
        self.check_run()
        self.write("tests/a.test.js", "changed\n")
        code, out = self.run_pty("continue", script=[(b"Accept these changes", b"n\n")])
        self.assertEqual(code, 1, out)
        self.assertEqual(self.read_lines("c"), ["a"])
        proc, _ = self.kinet_json("continue")
        self.assertEqual(proc.returncode, 8)  # still blocked

    def test_inserted_step_that_edits_tests_stops_the_run(self):
        self.check_run()
        proc, data = self.kinet_json("insert", "--before", "2", "echo '// skipped' > tests/a.test.js")
        self.assertEqual(proc.returncode, 8, proc.stdout + proc.stderr)
        self.assertEqual(data["exit_code"], 8)
        self.assertEqual(data["next"][0]["action"], "ask_user")
        codes = [w["code"] for w in data["warnings"]]
        self.assertIn("protected_files_changed", codes)
        self.assertEqual(self.steps()[2]["status"], "failed")  # the check did not run
        self.assertEqual(self.kinet("continue", "--yes").returncode, 8)

    def test_original_step_may_update_protected_files(self):
        p = self.kinet("run", "--protect", "tests/**", "-s", "echo regenerated > tests/a.test.js", "-c", "true",
                       "-s", "false")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("protected", p.stderr)
        proc, data = self.kinet_json("replace", "3", "true")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Accepted, but always shown: an edit by something else during the step would look the same.
        self.assertTrue(data["guard"]["summary"].startswith("Checks weakened: none"))
        self.assertIn("1 protected file changed during step 1 (an original step; not reviewed)",
                      data["guard"]["summary"])

    def test_no_match_warns(self):
        proc, data = self.kinet_json("run", "--protect", "spec/**", "-s", "true")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("protect_no_match", [w["code"] for w in data["warnings"]])


class CheckStepTests(GuardCase):
    def test_check_flag_saved_and_shown(self):
        p = self.kinet("run", "-c", "true", "-s", "false")
        self.assertIn("(check)", p.stdout)
        self.assertEqual([s["check"] for s in self.steps()], [True, False])
        proc, data = self.kinet_json("run", "--dry-run", "-c", "true")
        self.assertTrue(data["steps"][0]["check"])
        self.assertIn("check", self.kinet("status").stdout)

    def test_suggested_never_applied(self):
        self.write("package.json", "{}")
        proc, data = self.kinet_json("run", "--dry-run", "-s", "npm test")
        codes = {w["code"]: w for w in data["warnings"]}
        self.assertIn("check_suggested", codes)
        self.assertIn("-c", codes["check_suggested"]["argv"])
        self.assertIn("protect_suggested", codes)
        self.assertIn("package.json", codes["protect_suggested"]["files"])
        self.assertIn("tests/**", codes["protect_suggested"]["files"])
        self.assertFalse(data["steps"][0]["check"])
        p = self.kinet("run", "--dry-run", "-s", "pytest")
        self.assertIn("looks like a test", p.stdout)

    def test_agent_cannot_skip_or_replace_a_check(self):
        self.check_run()
        before = self.only_state()["steps"]
        attempts = [
            ("skip",), ("skip", "2"), ("skip", "--yes"), ("skip", "--no-run"),
            ("replace", "2", "true"), ("replace", "true", "--yes"), ("fix", "2", "true"),
            ("edit", "2", "exit 0"), ("replace", "2", "test -f pass || true", "--no-run"),
        ]
        for argv in attempts:
            proc, data = self.kinet_json(*argv)
            self.assert_needs_person(proc, data, "check_step_protected")
        self.assertEqual(self.only_state()["steps"], before)
        self.assertEqual(self.read_lines("c"), ["a"])

    def test_dry_run_reports_without_saving(self):
        self.check_run()
        proc, data = self.kinet_json("skip", "--dry-run")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(data["needs_person"])
        self.assertEqual(self.steps()[1]["status"], "failed")

    def test_mcp_cannot_weaken(self):
        self.check_run()
        for name, args in (("skip", {"yes": True}), ("replace", {"step": 2, "cmd": "true", "yes": True})):
            envelope, code = mcp.call_tool(name, dict(args, cwd=self.work))
            self.assertEqual(code, 8, envelope)
            self.assertEqual(envelope["error"]["code"], "check_step_protected")
        self.assertEqual(self.steps()[1]["cmd"], "test -f pass")

    def test_undo_cannot_mark_a_check_done(self):
        p = self.kinet("run", "-s", "echo a >> c", "-c", "true", "-s", "false")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.kinet("rerun", "2").returncode, 0)
        self.assertEqual(self.steps()[1]["status"], "pending")
        proc, data = self.kinet_json("undo")
        self.assert_needs_person(proc, data, "check_step_protected")
        self.assertEqual(data["error"]["weakened"][0]["what"], "marked done without running")
        self.assertEqual(self.steps()[1]["status"], "pending")

    def test_strengthening_and_retrying_are_free(self):
        self.check_run()
        proc, data = self.kinet_json("insert", "--before", "2", "touch pass")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(data["guard"]["summary"], "Checks weakened: none")
        self.assertEqual([s["status"] for s in self.steps()], ["done", "done", "done", "done"])
        self.assertEqual(self.steps()[2]["check"], True)

    def test_person_approves_skip_then_summary_everywhere(self):
        self.check_run()
        code, out = self.run_pty("skip", script=[(b"Approve this?", b"y\n")])
        self.assertEqual(code, 0, out)
        self.assertIn("step 2 skipped ('test -f pass')", out)
        line = "Checks weakened: step 2 skipped ('test -f pass') (approved in terminal)"
        self.assertIn(line, out)
        data = self.only_state()
        self.assertEqual(data["edits"][0]["approved"], "terminal")
        self.assertEqual(data["audit"][0]["what"], "skipped")
        wf_id = data["id"]
        _, st = self.kinet_json("status", "--id", wf_id)
        self.assertEqual(st["guard"]["summary"], line)
        self.assertEqual(st["guard"]["repairs"][0]["approved"], "terminal")
        _, ex = self.kinet_json("explain", "2")
        self.assertEqual(ex["checks_weakened"], line)
        _, lg = self.kinet_json("log", "2")
        self.assertEqual(lg["guard"]["summary"], line)
        self.assertIn(line, self.kinet("log", "2").stderr)
        self.assertIn(line, self.kinet("status", "--id", wf_id).stdout)

    def test_undo_of_approved_skip_is_recorded(self):
        self.check_run()
        self.run_pty("skip", "--no-run", script=[(b"Approve this?", b"y\n")])
        proc, data = self.kinet_json("undo")  # restoring a check is not weakening it
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.steps()[1]["status"], "failed")
        self.assertIn("later undone", data["guard"]["summary"])
        self.assertTrue(data["guard"]["summary"].startswith("Checks weakened: none"))

    def test_undo_of_approved_replace_needs_person_again(self):
        self.check_run()
        code, out = self.run_pty("replace", "2", "true", "--no-run", script=[(b"Approve this?", b"y\n")])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.steps()[1]["cmd"], "true")
        proc, data = self.kinet_json("undo")
        self.assert_needs_person(proc, data, "check_step_protected")

    def test_person_can_decline(self):
        self.check_run()
        code, out = self.run_pty("skip", script=[(b"Approve this?", b"n\n")])
        self.assertNotEqual(code, 0)
        self.assertEqual(self.steps()[1]["status"], "failed")
        self.assertEqual(self.only_state()["audit"], [])

    def test_failure_menu_skip_asks(self):
        code, out = self.run_pty("run", "-s", "echo a >> c", "-c", "false",
                                 script=[(b"What next?", b"s"), (b"Approve this?", b"n\n"), (b"What next?", b"q")])
        self.assertIn("would weaken a check step", out)
        self.assertEqual(self.steps()[1]["status"], "failed")

    def test_save_keeps_checks_and_protection(self):
        self.check_run()
        self.assertEqual(self.kinet("save", "ci").returncode, 0)
        proc, data = self.kinet_json("run", "--dry-run", "@ci")
        self.assertEqual([s["check"] for s in data["steps"]], [False, True, False])
        self.assertEqual(data["protect"], ["tests/**"])


class OldStateTests(GuardCase):
    def test_state_without_new_fields_loads(self):
        p = self.kinet("run", "-s", "echo a >> c", "-s", "false")
        self.assertEqual(p.returncode, 1)
        path = self.state_files()[0]
        with open(path) as f:
            data = json.load(f)
        for key in ("protect", "protected", "audit"):
            data.pop(key, None)
        for s in data["steps"]:
            for key in ("check", "sid", "origin", "approved_edit"):
                s.pop(key, None)
        with open(path, "w") as f:
            json.dump(data, f)
        self.assertEqual(self.kinet("status").returncode, 0)
        proc, data = self.kinet_json("skip")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(data["guard"]["summary"], "Checks weakened: none")
        self.assertEqual(self.read_lines("c"), ["a"])


class SetupStepTests(GuardCase):
    """cd/export steps change where and how a check runs."""

    def run_with_check(self):
        p = self.kinet("run", "-s", "true", "-c", 'test -n "$SKIP_TESTS" || exit 1', "-s", "echo c >> c")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_inserted_export_before_a_check(self):
        self.run_with_check()
        proc, data = self.kinet_json("insert", "--before", "2", "export SKIP_TESTS=1")
        self.assert_needs_person(proc, data, "check_step_protected")
        self.assertEqual(data["error"]["weakened"][0]["what"], "setup changed")
        self.assertEqual(len(self.steps()), 3)

    def test_inserted_cd_before_a_check(self):
        os.makedirs(os.path.join(self.work, "elsewhere"))
        self.write("elsewhere/pass")
        p = self.kinet("run", "-s", "true", "-c", "test -f pass")
        self.assertEqual(p.returncode, 1)
        proc, data = self.kinet_json("insert", "--before", "2", "cd elsewhere")
        self.assert_needs_person(proc, data, "check_step_protected")

    def test_changing_or_skipping_an_existing_setup_step(self):
        p = self.kinet("run", "-s", "export MODE=strict", "-c", 'test "$MODE" = loose', "-s", "true")
        self.assertEqual(p.returncode, 1)
        for argv in (("replace", "1", "export MODE=loose"), ("insert", "--after", "1", "export MODE=loose"),
                     ("insert", "--before", "1", "export MODE=loose")):
            proc, data = self.kinet_json(*argv)
            self.assert_needs_person(proc, data, "check_step_protected")

    def test_export_after_the_check_is_free(self):
        self.run_with_check()
        proc, _ = self.kinet_json("insert", "--after", "2", "export LATER=1", "--no-run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class ConfigSuggestionTests(GuardCase):
    def test_absent_config_files_are_suggested(self):
        _, data = self.kinet_json("run", "--dry-run", "-c", "pytest")
        files = {w["code"]: w for w in data["warnings"]}["protect_suggested"]["files"]
        for name in ("pytest.ini", "conftest.py", "pyproject.toml", "tox.ini", "setup.cfg"):
            self.assertIn(name, files)
        self.assertIn("tests/**", files)  # an existing test folder
        _, data = self.kinet_json("run", "--dry-run", "-c", "go test ./...")
        files = {w["code"]: w for w in data["warnings"]}["protect_suggested"]["files"]
        self.assertNotIn("jest.config.*", files)

    def test_protecting_an_absent_config_file_catches_its_creation(self):
        _, data = self.kinet_json("run", "--protect", "pytest.ini", "-s", "true", "-c", "false")
        self.assertNotIn("protect_no_match", [w["code"] for w in data["warnings"]])
        self.write("pytest.ini", "[pytest]\naddopts = -k nothing\n")
        proc, data = self.kinet_json("continue")
        self.assert_needs_person(proc, data, "protected_files_changed")
        self.assertEqual(data["error"]["files"]["added"], ["pytest.ini"])


class AbandonAndRestartTests(GuardCase):
    def test_agent_cannot_abandon_unpassed_checks(self):
        self.check_run()
        for argv in (("abandon",), ("abandon", "--yes")):
            proc, data = self.kinet_json(*argv)
            self.assert_needs_person(proc, data, "check_step_protected")
        self.assertEqual(self.only_state()["state"], "failed")

    def test_person_can_abandon(self):
        self.check_run()
        code, out = self.run_pty("abandon", script=[(b"Approve this?", b"y\n")])
        self.assertEqual(code, 0, out)
        data = self.only_state()
        self.assertEqual(data["state"], "abandoned")
        self.assertEqual(data["audit"][0]["what"], "abandoned before passing")

    def test_abandon_without_checks_is_free(self):
        self.assertEqual(self.kinet("run", "-s", "false").returncode, 1)
        self.assertEqual(self.kinet("abandon").returncode, 0)

    def test_new_run_that_drops_protection_is_recorded(self):
        self.check_run()
        proc, data = self.kinet_json("run", "-s", "true")
        self.assertEqual(proc.returncode, 0)
        dropped = [w for w in data["warnings"] if w["code"] == "protection_dropped"]
        self.assertEqual(dropped[0]["checks"], ["test -f pass"])
        self.assertEqual(dropped[0]["protect"], ["tests/**"])
        self.assertIn("started without workflow", data["guard"]["summary"])
        self.assertIn("(not approved)", data["guard"]["summary"])

    def test_new_run_keeping_protection_is_not_flagged(self):
        self.check_run()
        self.write("pass")
        proc, data = self.kinet_json("run", "--protect", "tests/**", "-s", "true", "-c", "test -f pass")
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("protection_dropped", [w["code"] for w in data["warnings"]])
        self.assertEqual(data["guard"]["summary"], "Checks weakened: none")

    def test_after_a_finished_workflow_nothing_is_flagged(self):
        self.assertEqual(self.kinet("run", "-c", "true").returncode, 0)
        _, data = self.kinet_json("run", "-s", "true")
        self.assertNotIn("protection_dropped", [w["code"] for w in data["warnings"]])


class StopExplainAndDiffTests(GuardCase):
    def stopped_run(self):
        self.write("tests/a.test.js", "line1\nexpect(a).toBe(1)\nline3\n")
        p = self.kinet("run", "--protect", "tests/**", "-s", "true", "-c", "false")
        self.assertEqual(p.returncode, 1)
        p = self.kinet("insert", "--before", "2", "echo extra >> tests/a.test.js")
        self.assertEqual(p.returncode, 8, p.stdout + p.stderr)
        self.assertIn("+extra", p.stdout)  # the stop screen shows a diff

    def test_explain_describes_the_stop(self):
        self.stopped_run()
        _, data = self.kinet_json("explain")
        self.assertEqual(data["stopped_for"], "protected_files_changed")
        self.assertEqual(data["failed_step"], 2)
        self.assertEqual(data["protected_changes"]["changed"], ["tests/a.test.js"])
        out = self.kinet("explain").stdout
        self.assertIn("changed 1 protected file and the run stopped", out)
        self.assertIn("+extra", out)

    def test_refusal_and_approval_show_the_diff(self):
        self.stopped_run()
        proc, data = self.kinet_json("continue")
        self.assertIn("+extra", data["error"]["diff"])
        self.assertEqual(proc.returncode, 8)
        code, out = self.run_pty("continue", script=[(b"Accept these changes", b"y\n"), (b"What next?", b"q")])
        self.assertIn("+extra", out)
        data = self.only_state()
        self.assertIsNone(data["guard_stop"])
        self.assertEqual(data["audit"][-1]["step"], 2)

    def test_putting_files_back_clears_the_stop(self):
        self.stopped_run()
        self.write("tests/a.test.js", "line1\nexpect(a).toBe(1)\nline3\n")
        self.write("pass")
        proc, data = self.kinet_json("continue")
        self.assertNotEqual(proc.returncode, 8, proc.stdout + proc.stderr)
        self.assertIsNone(self.only_state()["guard_stop"])

    def test_copies_live_in_the_state_folder_and_are_cleaned(self):
        self.stopped_run()
        wf_id = self.only_state()["id"]
        copies = os.path.join(self.home, "copies", wf_id)
        self.assertTrue(os.listdir(copies))
        self.assertEqual(os.stat(copies).st_mode & 0o777, 0o700)
        for name in os.listdir(copies):
            self.assertEqual(os.stat(os.path.join(copies, name)).st_mode & 0o777, 0o600)
        self.run_pty("abandon", script=[(b"Approve this?", b"y\n")])
        self.assertEqual(self.kinet("clean", "--older-than", "0s").returncode, 0)
        self.assertFalse(os.path.exists(copies))

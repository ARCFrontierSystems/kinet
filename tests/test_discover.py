"""Milestone 4: key menus, typo correction, help, completions, prompt, notify, stats."""

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import unittest

from helpers import ROOT, SRC, TempHomeCase


class FailureMenuTests(TempHomeCase):
    def test_menu_after_failure_skip_then_finish(self):
        code, out = self.run_pty("run", "echo a >> c && false && echo c >> c", script=[(b"What next?", b"s")])
        self.assertEqual(code, 0, out)
        self.assertIn("What next?  [c]ontinue  [r]eplace  [i]nsert  [s]kip  [e]xplain  [q]uit", out)
        self.assertIn("Stopped at step 2. Step 1 is saved and will not rerun.", out)
        self.assertNotIn("Next: kinet continue", out)  # the menu replaces the Next line
        self.assertEqual(self.read_lines("c"), ["a", "c"])

    def test_quit_keeps_the_failure_exit_code(self):
        code, out = self.run_pty("run", "true && exit 3", script=[(b"What next?", b"q")])
        self.assertEqual(code, 3, out)

    def test_menu_repeats_while_it_keeps_failing(self):
        code, out = self.run_pty("run", "-s", "false", script=[(b"What next?", b"c"), (b"What next?", b"q")])
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("What next?"), 2)
        self.assertEqual(self.only_state()["steps"][0]["attempts"], 2)

    def test_replace_from_menu(self):
        code, out = self.run_pty("run", "-s", "echo old; false", "-s", "echo done >> c",
                                 script=[(b"What next?", b"r"), (b"Edit step 1", b"\x15echo new\r")])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read_lines("c"), ["done"])
        self.assertEqual(self.only_state()["steps"][0]["cmd"], "echo new")

    def test_insert_from_menu(self):
        code, out = self.run_pty("run", "-s", "test -f ok", "-s", "echo done >> c",
                                 script=[(b"What next?", b"i"), (b"Insert a step before step 1", b"touch ok\r")])
        self.assertEqual(code, 0, out)
        self.assertEqual([s["cmd"] for s in self.only_state()["steps"]], ["touch ok", "test -f ok", "echo done >> c"])

    def test_no_menu_without_terminal(self):
        p = self.kinet("run", "false")
        self.assertNotIn("What next?", p.stdout)
        self.assertIn("Next: kinet continue", p.stdout)
        p, _ = self.kinet_json("continue")
        self.assertNotIn("What next?", p.stdout)


class GuidedMenuTests(TempHomeCase):
    def test_guided_menu_continue(self):
        self.kinet("run", "echo a >> c && test -f ok && echo c >> c")
        open(os.path.join(self.work, "ok"), "w").close()
        code, out = self.run_pty(script=[(b"Choose:", b"c")])
        self.assertEqual(code, 0, out)
        self.assertIn("failed at step 2 of 3", out)
        self.assertIn("c  Continue from step 2", out)
        self.assertIn("r  Replace step 2", out)
        self.assertIn("i  Insert a step before 2", out)
        self.assertIn("s  Skip step 2", out)
        self.assertIn("exit 1", out)
        self.assertEqual(self.read_lines("c"), ["a", "c"])

    def test_guided_menu_quit_and_info_keys(self):
        self.kinet("run", "-s", "false")
        code, out = self.run_pty(script=[(b"Choose:", b"h"), (b"Choose:", b"q")])
        self.assertEqual(code, 0, out)
        self.assertIn("STATE", out)  # history was shown, then the menu again
        self.assertEqual(out.count("Choose:"), 2)

    def test_nothing_waiting(self):
        code, out = self.run_pty()
        self.assertEqual(code, 0)
        self.assertIn("No workflow waiting", out)
        self.assertIn("kinet run 'npm install && npm test'", out)

    def test_bare_kinet_without_terminal_prints_status(self):
        self.kinet("run", "false")
        p = self.kinet()
        self.assertIn("Next: kinet continue", p.stdout)
        self.assertNotIn("Choose:", p.stdout)


class TypoTests(TempHomeCase):
    def test_close_misspellings(self):
        for typo, verb in [("contniue", "continue"), ("stauts", "status"), ("histroy", "history"),
                           ("repalce", "replace"), ("retyr", "retry"), ("abandn", "abandon")]:
            with self.subTest(typo=typo):
                p = self.kinet(typo)
                self.assertEqual(p.returncode, 2)
                self.assertIn(f"Kinet has no command '{typo}'. Did you mean {verb}?", p.stderr)

    def test_nonsense_gets_no_guess(self):
        for word in ("xyzzy", "banana", "q"):
            p = self.kinet(word)
            self.assertEqual(p.returncode, 2)
            self.assertNotIn("Did you mean", p.stderr)

    def test_json_suggestion(self):
        p, data = self.kinet_json("contniue")
        self.assertEqual(data["error"]["code"], "unknown_command")
        self.assertEqual(data["next"][0]["argv"], ["kinet", "continue", "--json"])

    def test_command_word_suggests_run(self):
        p = self.kinet("ls-not-a-verb")
        self.assertNotIn("kinet run", p.stderr)
        p = self.kinet("echo", "hi")
        self.assertIn("To run it as a step: kinet run 'echo hi'", p.stderr)

    def test_asks_in_terminal_and_runs_on_yes(self):
        self.kinet("run", "test -f ok")
        open(os.path.join(self.work, "ok"), "w").close()
        code, out = self.run_pty("contniue", script=[(b"[Y/n]", b"\r")])
        self.assertEqual(code, 0, out)
        self.assertIn("Did you mean continue? [Y/n]", out)
        code, out = self.run_pty("stauts", script=[(b"[Y/n]", b"n\r")])
        self.assertEqual(code, 2, out)


class HelpTests(TempHomeCase):
    def test_main_help_examples_first(self):
        for args in (("help",), ("--help",), ("-h",)):
            p = self.kinet(*args)
            self.assertEqual(p.returncode, 0)
            lines = p.stdout.splitlines()
            self.assertEqual(lines[0], "Kinet — Keep moving.")
            self.assertIn("  Pick up after a failure         kinet continue", lines)
            self.assertIn("kinet help all", lines[-1])

    def test_help_all_lists_every_command(self):
        from kinet_cli.cli import COMMANDS
        p = self.kinet("help", "all")
        for name, aliases, *_ in COMMANDS:
            self.assertIn(name, p.stdout)
            for a in aliases:
                self.assertIn(a, p.stdout)

    def test_command_help_starts_with_examples(self):
        for args in (("help", "fix"), ("help", "replace"), ("fix", "--help")):
            p = self.kinet(*args)
            lines = p.stdout.splitlines()
            self.assertTrue(lines[0].startswith("kinet replace"), lines[0])
            self.assertEqual(lines[3], "  kinet fix")
            self.assertIn("--no-run", p.stdout)

    def test_help_unknown_topic(self):
        self.assertEqual(self.kinet("help", "nope").returncode, 2)


class PromptTests(TempHomeCase):
    def test_prompt_segment(self):
        p = self.kinet("prompt")
        self.assertEqual((p.returncode, p.stdout), (0, ""))
        self.kinet("run", "true && false && true")
        self.assertEqual(self.kinet("prompt").stdout, "✗ 2/3\n")
        env = dict(self.env, PYTHONIOENCODING="ascii")
        self.assertEqual(self.kinet("prompt", env=env).stdout, "x 2/3\n")
        self.kinet("replace", "2", "true", "--no-run")
        self.assertEqual(self.kinet("prompt").stdout, "○ 2/3\n")
        self.kinet("continue")
        self.assertEqual(self.kinet("prompt").stdout, "")

    def test_prompt_never_fails(self):
        os.makedirs(os.path.join(self.home, "workflows"))
        with open(os.path.join(self.home, "workflows", "20200101-0000-bad0.json"), "w") as f:
            f.write("{broken")
        p = self.kinet("prompt")
        self.assertEqual((p.returncode, p.stderr), (0, ""))


class CompletionTests(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name in ("kinet",):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -m kinet_cli \"$@\"\n")
            os.chmod(path, 0o755)
        self.env["PATH"] = self.bin + os.pathsep + self.env["PATH"]

    def test_scripts_print(self):
        for sh in ("bash", "zsh", "fish"):
            p = self.kinet("completions", sh)
            self.assertEqual(p.returncode, 0)
            self.assertIn("__complete", p.stdout)

    def bash_complete(self, words):
        script = self.kinet("completions", "bash").stdout
        cmd = script + "\nCOMP_WORDS=(%s); COMP_CWORD=%d; _kinet; printf '%%s\\n' \"${COMPREPLY[@]}\"\n" % (
            " ".join("'%s'" % w for w in words), len(words) - 1)
        p = subprocess.run(["bash", "-c", cmd], cwd=self.work, env=self.env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(p.stderr, "")
        return p.stdout.split()

    def test_bash_verbs_and_steps(self):
        self.assertEqual(self.bash_complete(["kinet", "con"]), ["continue"])
        self.assertIn("replace", self.bash_complete(["kinet", "re"]))
        self.kinet("run", "-s", "npm install", "-s", "false", "-s", "npm test")
        self.assertEqual(self.bash_complete(["kinet", "fix", ""]), ["1", "2", "3"])
        self.assertEqual(self.bash_complete(["kinet", "insert", "--before", ""]), ["1", "2", "3"])
        self.assertIn("--no-run", self.bash_complete(["kinet", "skip", "--"]))
        self.assertEqual(self.bash_complete(["kinet", "completions", "z"]), ["zsh"])

    def test_steps_with_their_commands(self):
        self.kinet("run", "-s", "npm install", "-s", "false")
        p = self.kinet("__complete", "steps")
        self.assertEqual(p.stdout, "1\tnpm install\n2\tfalse\n")
        p = self.kinet("__complete", "verbs", "--describe")
        self.assertIn("fix\tChange a step's command, then continue", p.stdout)

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_zsh_script_parses(self):
        script = self.kinet("completions", "zsh").stdout
        p = subprocess.run(["zsh", "-n"], input=script, text=True, stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stderr), (0, ""))

    @unittest.skipUnless(shutil.which("fish"), "fish not installed")
    def test_fish_script_parses(self):
        script = self.kinet("completions", "fish").stdout
        p = subprocess.run(["fish", "-n"], input=script, text=True, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr)


class NotifyTests(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.calls = os.path.join(self.tmp, "calls")
        for name in ("osascript", "notify-send"):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\nfor a in \"$@\"; do printf '%s|' \"$a\"; done >> '{self.calls}'\n"
                        f"echo >> '{self.calls}'\n")
            os.chmod(path, 0o755)
        self.env["PATH"] = self.bin + os.pathsep + "/usr/bin:/bin"

    def notes(self):
        if not os.path.exists(self.calls):
            return ""
        with open(self.calls) as f:
            return f.read()

    def test_notify_on_failure_and_finish(self):
        self.kinet("run", "--notify", "true && exit 2")
        self.assertIn("Step 2 failed", self.notes())
        self.assertIn("exit 2", self.notes())
        self.kinet("replace", "2", "true", "--notify")
        self.assertIn("Finished 2 steps", self.notes())

    def test_no_notify_unless_asked(self):
        self.kinet("run", "false")
        self.assertEqual(self.notes(), "")

    def test_missing_notifier_is_silent(self):
        self.env["PATH"] = "/usr/bin:/bin"
        if shutil.which("osascript", path=self.env["PATH"]) or shutil.which("notify-send", path=self.env["PATH"]):
            self.skipTest("a real notifier is installed")
        p = self.kinet("run", "--notify", "true")
        self.assertEqual((p.returncode, p.stderr), (0, ""))


class StatsTests(TempHomeCase):
    def test_history_stats(self):
        self.kinet("run", "sleep 1.2 && test -f ok")
        open(os.path.join(self.work, "ok"), "w").close()
        self.kinet("insert", "--before", "2", "true")
        p = self.kinet("history", "--stats")
        self.assertIn("This month:  1 workflow · 1 repair · about 1 second not rerun", p.stdout)
        self.assertIn("All time:    1 workflow · 1 repair · about 1 second not rerun", p.stdout)
        self.assertIn("estimate", p.stdout)
        p, data = self.kinet_json("history", "--stats")
        self.assertEqual(data["stats"]["all_time"]["workflows"], 1)
        self.assertTrue(data["stats"]["estimate"])

    def test_hours_format(self):
        from kinet_cli.render import Style, stats_lines
        import io
        class Utf8(io.StringIO):
            encoding = "utf-8"
        lines = stats_lines(Style(Utf8()), {"workflows": 23, "repairs": 41, "saved_s": 3.2 * 3600},
                            {"workflows": 118, "repairs": 90, "saved_s": 14.6 * 3600})
        self.assertEqual(lines[0], "This month:   23 workflows · 41 repairs · about 3.2 hours not rerun")
        self.assertEqual(lines[1], "All time:    118 workflows · 90 repairs · about 14.6 hours not rerun")


if __name__ == "__main__":
    unittest.main()

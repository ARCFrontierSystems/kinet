"""CLI behavior: JSON contract, human output, exit codes, usage errors."""

import io
import json
import os
import unittest

from helpers import ROOT, TempHomeCase

from kinet_cli import cli, render
from kinet_cli.state import KinetError

SCHEMA_EXAMPLE = os.path.join(ROOT, "tests", "schema_example.json")
GOLDEN = os.path.join(ROOT, "tests", "golden")

TYPES = {dict: "object", list: "array", str: "string", bool: "boolean", int: "number", float: "number",
         type(None): "null"}


def _type(v):
    return TYPES[type(v)]


class Shape:
    """A tiny structural validator against tests/schema_example.json.

    Keys present in both must have the same JSON type (null is allowed for
    optional values); required keys must be present.
    """

    REQUIRED_TOP = ("kinet", "ok", "command", "warnings", "next")
    REQUIRED_STEP = ("n", "cmd", "status", "once")
    NULLABLE = ("failed_step", "exit", "duration_s", "command", "workflow")

    def __init__(self, test):
        self.t = test
        with open(SCHEMA_EXAMPLE) as f:
            self.example = json.load(f)

    def check(self, actual, example=None, path="$"):
        example = self.example if example is None else example
        if isinstance(example, dict):
            self.t.assertIsInstance(actual, dict, path)
            for k, v in actual.items():
                if k in example:
                    if v is None and k in self.NULLABLE:
                        continue
                    self.t.assertEqual(_type(v), _type(example[k]), f"{path}.{k}")
                    self.check(v, example[k], f"{path}.{k}")
        elif isinstance(example, list) and example and actual:
            for i, item in enumerate(actual):
                self.check(item, example[0], f"{path}[{i}]")

    def envelope(self, data):
        for k in self.REQUIRED_TOP:
            self.t.assertIn(k, data)
        self.t.assertEqual(data["kinet"], 1)
        self.check(data)
        if data.get("workflow"):
            for s in data["workflow"]["steps"]:
                for k in self.REQUIRED_STEP:
                    self.t.assertIn(k, s)
            for a in data["next"]:
                self.t.assertEqual(a["argv"][0], "kinet")
                self.t.assertEqual(a["argv"][-1], "--json")


class JsonContractTests(TempHomeCase):
    def test_run_failure_envelope(self):
        p, data = self.kinet_json("run", "echo hi && exit 2 && echo never")
        self.assertEqual(p.returncode, 2)
        Shape(self).envelope(data)
        self.assertFalse(data["ok"])
        self.assertEqual(data["command"], "run")
        self.assertEqual(data["failed_step"], 2)
        self.assertEqual(data["workflow"]["state"], "failed")
        self.assertEqual([a["action"] for a in data["next"]], ["continue", "replace", "insert", "skip", "status"])
        self.assertEqual(data["next"][0]["argv"], ["kinet", "continue", "--json"])
        self.assertEqual(data["next"][1]["argv"], ["kinet", "replace", "2", "<cmd>", "--json"])
        self.assertEqual(data["next"][3]["argv"], ["kinet", "skip", "2", "--json"])

    def test_continue_finished_envelope(self):
        self.kinet("run", "sleep 0.6 && test -f ok")
        open(os.path.join(self.work, "ok"), "w").close()
        p, data = self.kinet_json("continue")
        self.assertEqual(p.returncode, 0)
        Shape(self).envelope(data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "continue")
        self.assertIsNone(data["failed_step"])
        self.assertGreaterEqual(data["time_saved_s"], 0.5)
        self.assertEqual(data["next"], [])

    def test_status_envelope(self):
        self.kinet("run", "false")
        p, data = self.kinet_json("status")
        self.assertEqual(p.returncode, 0)
        Shape(self).envelope(data)
        self.assertEqual(data["command"], "status")

    def test_stdout_is_pure_json_when_steps_print_a_lot(self):
        p, data = self.kinet_json("run", "seq 1 20000 && echo done && seq 1 100 >&2")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.count("\n"), 1)
        self.assertIn("20000", p.stderr)  # step output went to stderr

    def test_error_envelopes(self):
        cases = [
            (("status",), 3, "no_workflow"),
            (("continue",), 3, "no_workflow"),
            (("run", "a || b"), 2, "unsupported_syntax"),
            (("run",), 2, "usage_error"),
            (("bogus",), 2, "unknown_command"),
            (("status", "--id", "20200101-0000-zzzz"), 3, "no_workflow"),
        ]
        for args, code, err in cases:
            with self.subTest(args=args):
                p, data = self.kinet_json(*args)
                self.assertEqual(p.returncode, code, p.stderr)
                self.assertEqual(data["kinet"], 1)
                self.assertFalse(data["ok"])
                self.assertEqual(data["error"]["code"], err)
                self.assertTrue(data["error"]["message"])

    def test_parse_error_suggestion(self):
        _, data = self.kinet_json("run", "make || true && make test")
        self.assertEqual(data["error"]["suggestion"],
                         ["kinet", "run", "-s", "make || true", "-s", "make test", "--json"])

    def test_history_json(self):
        self.kinet("run", "true")
        self.kinet("run", "false")
        p, data = self.kinet_json("history")
        self.assertEqual(p.returncode, 0)
        self.assertEqual([w["state"] for w in data["workflows"]], ["failed", "finished"])

    def test_dry_run_json(self):
        p, data = self.kinet_json("run", "--dry-run", "cd x && ls")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(data["steps"], [{"n": 1, "cmd": "cd x", "builtin": True, "once": False, "check": False},
                                         {"n": 2, "cmd": "ls", "builtin": False, "once": False, "check": False}])
        self.assertEqual(self.state_files(), [])


class HumanOutputTests(TempHomeCase):
    def test_failure_screen(self):
        p = self.kinet("run", "echo one && exit 2 && echo three")
        self.assertEqual(p.returncode, 2)
        self.assertIn("→ kinet  3 steps", p.stdout)
        self.assertIn("✗ 2/3  exit 2", p.stdout)
        self.assertIn("○ 3/3  echo three", p.stdout)
        self.assertIn("Stopped at step 2. Step 1 is saved and will not rerun.", p.stdout)
        self.assertTrue(p.stdout.rstrip().splitlines()[-1].startswith("Next: kinet continue"))

    def test_finish_screen_reports_estimate(self):
        self.kinet("run", "sleep 1.1 && test -f ok")
        open(os.path.join(self.work, "ok"), "w").close()
        p = self.kinet("continue")
        self.assertIn("✓ Finished 2 steps", p.stdout)
        self.assertIn("About 1s saved by not rerunning step 1 (based on its last run time).", p.stdout)

    def test_unsupported_syntax_screen(self):
        p = self.kinet("run", "make || true && make test")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stderr.splitlines(), [
            "✗ Kinet can't split this safely: found '||' at top level.",
            "  Supported between steps: &&",
            "  Or give each step separately:",
            "    kinet run -s 'make || true' -s 'make test'",
        ])

    def test_dry_run_runs_nothing(self):
        p = self.kinet("run", "--dry-run", "touch made && echo x")
        self.assertEqual(p.returncode, 0)
        self.assertIn("1  touch made", p.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.work, "made")))
        self.assertEqual(self.state_files(), [])

    def test_steps_with_s_are_not_split(self):
        p, data = self.kinet_json("run", "-s", "false || echo ok", "-s", "echo a; echo b")
        self.assertEqual(p.returncode, 0)
        self.assertEqual([s["cmd"] for s in data["workflow"]["steps"]], ["false || echo ok", "echo a; echo b"])

    def test_run_rejects_both_forms(self):
        self.assertEqual(self.kinet("run", "a", "-s", "b").returncode, 2)

    def test_ascii_fallback(self):
        env = dict(self.env, PYTHONIOENCODING="ascii")
        p = self.kinet("run", "true && false", env=env)
        self.assertIn("ok 1/2", p.stdout)
        self.assertIn("x  2/2", p.stdout)
        self.assertNotIn("✓", p.stdout)
        p.stdout.encode("ascii")

    def test_no_color_in_pipes(self):
        p = self.kinet("run", "true && false")
        self.assertNotIn("\033[", p.stdout + p.stderr)

    def test_bare_kinet(self):
        p = self.kinet()
        self.assertEqual(p.returncode, 0)
        self.assertIn("No workflow waiting", p.stdout)
        self.kinet("run", "false")
        p = self.kinet()
        self.assertIn("Next: kinet continue", p.stdout)

    def test_id_hint_outside_the_workflow_dir(self):
        _, data = self.kinet_json("run", "false")
        wf_id = data["workflow"]["id"]
        p = self.kinet("status", "--id", wf_id, cwd=self.tmp)
        self.assertIn(f"Next: kinet continue --id {wf_id}", p.stdout)
        p = self.kinet("continue", "--id", wf_id, cwd=self.tmp)
        self.assertEqual(p.returncode, 1)
        self.assertIn(f"kinet continue --id {wf_id}", p.stdout)

    def test_new_run_mentions_waiting_workflow(self):
        _, data = self.kinet_json("run", "false")
        p = self.kinet("run", "true")
        self.assertIn(f"kinet continue --id {data['workflow']['id']}", p.stdout)

    def test_history_screen(self):
        self.kinet("run", "true")
        p = self.kinet("history")
        lines = p.stdout.splitlines()
        self.assertEqual(lines[0].split(), ["ID", "STATE", "STEPS", "DIR", "UPDATED"])
        self.assertIn("finished", lines[1])
        self.assertIn("1/1", lines[1])


class GoldenTests(TempHomeCase):
    """`status` text with NO_COLOR=1 matches a snapshot."""

    def write_state(self, app):
        os.makedirs(os.path.join(self.home, "workflows"))
        data = {
            "kinet": 1, "id": "20241210-1432-k7q2", "state": "failed",
            "created_at": "2024-12-10T14:32:05Z", "updated_at": "2024-12-10T14:33:41Z",
            "cwd": app, "shell": "/bin/sh", "source": "npm install && npm run build && npm test",
            "env": {}, "env_unsaved": [], "context": {}, "runner": {"pid": None, "detached": False},
            "edits": [],
            "steps": [
                {"n": 1, "cmd": "npm install", "status": "done", "once": False, "exit": 0,
                 "duration_s": 41.2, "attempts": 1},
                {"n": 2, "cmd": "npm run build", "status": "failed", "once": False, "exit": 2,
                 "duration_s": 12.8, "attempts": 1},
                {"n": 3, "cmd": "npm test", "status": "pending", "once": False},
            ],
        }
        with open(os.path.join(self.home, "workflows", "20241210-1432-k7q2.json"), "w") as f:
            json.dump(data, f)

    def test_status_snapshot(self):
        app = os.path.join(self.tmp, "app")
        os.makedirs(app)
        self.write_state(app)
        env = dict(self.env, HOME=self.tmp)
        p = self.kinet("status", cwd=app, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        path = os.path.join(GOLDEN, "status_failed.txt")
        if os.environ.get("KINET_UPDATE_GOLDEN"):
            os.makedirs(GOLDEN, exist_ok=True)
            with open(path, "w") as f:
                f.write(p.stdout)
        with open(path) as f:
            self.assertEqual(p.stdout, f.read())


class UnitTests(unittest.TestCase):
    def test_confirm_refuses_without_terminal(self):
        args = type("A", (), {"json": True, "yes": False})()
        with self.assertRaises(KinetError) as cm:
            cli.confirm(args, "Retry anyway?")
        self.assertEqual(cm.exception.exit_code, 4)
        args.yes = True
        self.assertTrue(cli.confirm(args, "Retry anyway?"))

    def test_style_colors_only_on_tty_without_no_color(self):
        class Tty(io.StringIO):
            encoding = "utf-8"

            def isatty(self):
                return True

        old = os.environ.pop("NO_COLOR", None)
        try:
            self.assertTrue(render.Style(Tty()).color)
            os.environ["NO_COLOR"] = "1"
            self.assertFalse(render.Style(Tty()).color)
        finally:
            if old is None:
                os.environ.pop("NO_COLOR", None)
            else:
                os.environ["NO_COLOR"] = old
        self.assertFalse(render.Style(io.StringIO()).color)

    def test_formatters(self):
        self.assertEqual(render.fmt_duration(41.24), "41.2s")
        self.assertEqual(render.fmt_duration(252), "4m 12s")
        self.assertEqual(render.fmt_duration(3720), "1h 2m")
        self.assertEqual(render.fmt_ranges([1, 2, 3, 5]), "1–3 and 5")
        self.assertEqual(render.steps_phrase([1, 2]), "steps 1–2")
        self.assertEqual(render.fmt_rough(41.2), "41s")


if __name__ == "__main__":
    unittest.main()

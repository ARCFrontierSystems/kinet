"""End to end: the installed `kinet` command, in subprocesses.

Needs the package installed (`pip install .` or `pip install -e .`) into the
Python running the tests. Skipped otherwise.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest

from helpers import TempHomeCase


def _installed(name):
    sibling = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.exists(sibling):
        return sibling
    return None


KINET = _installed("kinet")


@unittest.skipUnless(KINET, "install the package (pip install -e .) to run end-to-end tests")
class InstalledCommandTests(TempHomeCase):
    def run_cmd(self, exe, *args, env=None):
        env = dict(env or self.env)
        env.pop("PYTHONPATH", None)  # use what is installed
        return subprocess.run([exe, *args], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)

    def test_entry_point(self):
        p = self.run_cmd(KINET, "--version")
        self.assertEqual(p.returncode, 0)
        self.assertIn("kinet", p.stdout)

    def test_exit_codes(self):
        open(os.path.join(self.work, "marker"), "w").close()
        self.assertEqual(self.run_cmd(KINET, "status").returncode, 3)               # no workflow
        self.assertEqual(self.run_cmd(KINET, "run", "a ; b").returncode, 2)         # unsupported syntax
        self.assertEqual(self.run_cmd(KINET, "frobnicate").returncode, 2)           # usage error
        self.assertEqual(self.run_cmd(KINET, "run", "true && exit 9").returncode, 9)  # the step's own code
        self.assertEqual(self.run_cmd(KINET, "continue").returncode, 9)      # still failing
        self.assertEqual(self.run_cmd(KINET, "status").returncode, 0)
        self.assertEqual(self.run_cmd(KINET, "run", "true && test -f marker").returncode, 0)

    def test_full_cycle(self):
        p = self.run_cmd(KINET, "run", "echo 1 >> c && test -f ok && echo 3 >> c", "--json")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)["failed_step"], 2)
        open(os.path.join(self.work, "ok"), "w").close()
        p = self.run_cmd(KINET, "resume", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["ok"])
        self.assertEqual(self.read_lines("c"), ["1", "3"])
        p = self.run_cmd(KINET, "ls")
        self.assertIn("finished", p.stdout)

    def test_aliases(self):
        self.assertEqual(self.run_cmd(KINET, "start", "false").returncode, 1)
        self.assertEqual(self.run_cmd(KINET, "st").returncode, 0)
        self.assertEqual(self.run_cmd(KINET, "go").returncode, 1)

    def test_python_dash_m(self):
        env = dict(self.env)
        env.pop("PYTHONPATH", None)
        p = subprocess.run([sys.executable, "-m", "kinet_cli", "--version"], env=env,
                           stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.returncode, 0)



class ZipappTests(TempHomeCase):
    """The single-file kinet.pyz built for GitHub releases."""

    def test_zipapp_builds_and_runs(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import build_zipapp

        pyz = build_zipapp.build(os.path.join(self.tmp, "kinet.pyz"))
        env = dict(self.env)
        env.pop("PYTHONPATH", None)

        def run(*args):
            return subprocess.run([sys.executable, pyz, *args], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)

        self.assertIn("kinet", run("--version").stdout)
        for shell in ("bash", "zsh", "fish"):
            p = run("completions", shell)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("__complete", p.stdout)
        p = run("run", "--json", "echo hi && exit 4")
        self.assertEqual(p.returncode, 4)
        self.assertEqual(json.loads(p.stdout)["failed_step"], 2)


if __name__ == "__main__":
    unittest.main()

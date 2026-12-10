import json
import os
import stat
import unittest

from helpers import TempHomeCase  # noqa: E402  (sets up sys.path)

from superfluid_cli import state
from superfluid_cli.state import SflError, Workflow, WorkflowLock


class StateHomeTests(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ("SUPERFLUID_HOME", "XDG_STATE_HOME")}

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_resolution_order(self):
        os.environ["SUPERFLUID_HOME"] = "/tmp/a"
        os.environ["XDG_STATE_HOME"] = "/tmp/x"
        self.assertEqual(state.state_home(), "/tmp/a")
        del os.environ["SUPERFLUID_HOME"]
        self.assertEqual(state.state_home(), "/tmp/x/superfluid")
        del os.environ["XDG_STATE_HOME"]
        self.assertEqual(state.state_home(), os.path.expanduser("~/.local/state/superfluid"))


class StateTests(TempHomeCase):
    def make(self, cmds=("echo a", "echo b")):
        wf = Workflow.new(self.work, list(cmds), " && ".join(cmds))
        wf.state = "failed"
        state.save(wf)
        return wf

    def test_id_format(self):
        wf = self.make()
        self.assertRegex(wf.id, r"^\d{8}-\d{4}-[0-9a-z]{4}$")

    def test_round_trip(self):
        wf = self.make()
        wf.steps[0].status = "done"
        wf.steps[0].exit = 0
        wf.steps[0].duration_s = 1.5
        wf.env = {"NODE_ENV": "test"}
        wf.extra["future_field"] = {"kept": True}
        state.save(wf)
        again = state.load(wf.id)
        self.assertEqual(again.to_dict(), wf.to_dict())
        self.assertEqual(again.steps[0].status, "done")
        self.assertEqual(again.extra["future_field"], {"kept": True})

    def test_schema_key_written(self):
        wf = self.make()
        with open(state.workflow_path(wf.id)) as f:
            self.assertEqual(json.load(f)["superfluid"], 1)

    def test_permissions(self):
        wf = self.make()
        state.save(wf)  # second save creates .bak
        for path in (state.workflow_path(wf.id), state.workflow_path(wf.id) + ".bak"):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600, path)
        for d in (self.home, state.workflows_dir()):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
        with WorkflowLock(wf.id):
            self.assertEqual(stat.S_IMODE(os.stat(state.lock_path(wf.id)).st_mode), 0o600)

    def test_no_tmp_left_behind(self):
        wf = self.make()
        state.save(wf)
        leftovers = [n for n in os.listdir(state.workflows_dir()) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_truncated_file_falls_back_to_backup(self):
        wf = self.make()
        wf.steps[0].status = "done"
        state.save(wf)  # .bak now holds the first version
        path = state.workflow_path(wf.id)
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "wb") as f:
            f.write(data[: len(data) // 2])
        loaded = state.load(wf.id)
        self.assertEqual([w["code"] for w in loaded.warnings], ["recovered_from_backup"])
        self.assertEqual(loaded.steps[0].status, "pending")

    def test_damaged_without_backup(self):
        wf = self.make()
        with open(state.workflow_path(wf.id), "w") as f:
            f.write("{not json")
        with self.assertRaises(SflError) as cm:
            state.load(wf.id)
        self.assertEqual(cm.exception.code, "state_damaged")

    def test_corrupt_file_not_copied_over_good_backup(self):
        wf = self.make()
        state.save(wf)
        path = state.workflow_path(wf.id)
        with open(path, "w") as f:
            f.write("garbage")
        state.save(wf)
        with open(path + ".bak") as f:
            json.load(f)  # still valid

    def test_unknown_schema_refused(self):
        wf = self.make()
        path = state.workflow_path(wf.id)
        with open(path) as f:
            data = json.load(f)
        data["superfluid"] = 99
        with open(path, "w") as f:
            json.dump(data, f)
        with self.assertRaises(SflError) as cm:
            state.load(wf.id)
        self.assertEqual(cm.exception.code, "unsupported_state_version")

    def test_missing_workflow(self):
        with self.assertRaises(SflError) as cm:
            state.load("20200101-0000-zzzz")
        self.assertEqual(cm.exception.exit_code, 3)

    def test_lock_is_exclusive(self):
        wf = self.make()
        with WorkflowLock(wf.id):
            with self.assertRaises(state.LockedError) as cm:
                WorkflowLock(wf.id).acquire()
            self.assertEqual(cm.exception.exit_code, 5)
        WorkflowLock(wf.id).acquire().release()  # free again

    def test_stale_running_step_marked_interrupted(self):
        wf = self.make()
        wf.state = "running"
        wf.steps[0].status = "running"
        wf.runner["pid"] = 999999
        state.save(wf)
        loaded = state.load(wf.id)
        self.assertEqual(loaded.steps[0].status, "interrupted")
        self.assertEqual(loaded.steps[0].note, "outcome unknown")
        self.assertEqual(loaded.state, "interrupted")
        self.assertEqual(state.load(wf.id).steps[0].status, "interrupted")  # saved

    def test_running_step_with_live_lock_left_alone(self):
        wf = self.make()
        wf.state = "running"
        wf.steps[0].status = "running"
        state.save(wf)
        with WorkflowLock(wf.id):
            self.assertEqual(state.load(wf.id).steps[0].status, "running")

    def test_find_current(self):
        a = self.make()
        b = self.make()
        b.created_at = "2999-01-01T00:00:00Z"
        state.save(b)
        self.assertEqual(state.find_current(self.work).id, b.id)
        b.state = "finished"
        state.save(b)
        self.assertEqual(state.find_current(self.work).id, a.id)
        self.assertIsNone(state.find_current(self.tmp))

    def test_stats(self):
        wf = self.make()
        state.record_finish(wf, 41.24)
        state.record_finish(wf, 1.0)
        stats = state.read_stats()
        self.assertEqual([e["saved_s"] for e in stats["finished"]], [41.2, 1.0])


if __name__ == "__main__":
    unittest.main()

"""The MCP server, driven by a scripted client over real stdin/stdout."""

import json
import os
import subprocess
import unittest

from helpers import TempHomeCase
from test_cli import Shape


class McpClient:
    def __init__(self, case):
        self.case = case
        self.proc = subprocess.Popen(case.argv("mcp"), cwd=case.work, env=case.env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.next_id = 0

    def send(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def read(self):
        line = self.proc.stdout.readline()
        self.case.assertTrue(line, "server closed stdout")
        return json.loads(line)  # every stdout line must be JSON-RPC

    def request(self, method, params=None):
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        reply = self.read()
        self.case.assertEqual(reply["id"], self.next_id)
        return reply

    def call(self, name, **arguments):
        arguments.setdefault("cwd", self.case.work)
        reply = self.request("tools/call", {"name": name, "arguments": arguments})
        result = reply["result"]
        envelope = json.loads(result["content"][0]["text"])
        self.case.assertEqual(envelope, result["structuredContent"])
        Shape(self.case).envelope(envelope) if "error" not in envelope else None
        return envelope, result["isError"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
        self.proc.stdout.close()
        self.proc.stderr.close()


class McpTests(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.client = McpClient(self)
        init = self.client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                  "clientInfo": {"name": "test", "version": "0"}})
        self.init = init["result"]
        self.client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def test_initialize_and_list(self):
        self.assertEqual(self.init["protocolVersion"], "2025-06-18")
        self.assertEqual(self.init["serverInfo"]["name"], "superfluid")
        self.assertIn("tools", self.init["capabilities"])
        tools = self.client.request("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools],
                         ["run", "status", "explain", "replace", "insert", "skip", "retry", "continue", "export"])
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])

    def test_full_repair_cycle(self):
        env, is_error = self.client.call("run", command="echo a >> c && test -f ok && echo c >> c")
        self.assertFalse(is_error)
        self.assertEqual((env["ok"], env["failed_step"], env["exit_code"]), (False, 2, 1))
        self.assertEqual(env["next"][0]["argv"], ["sfl", "continue", "--json"])

        env, _ = self.client.call("status")
        self.assertEqual(env["command"], "status")
        env, _ = self.client.call("explain")
        self.assertEqual(env["failed_step"], 2)
        self.assertEqual(env["done_steps"], [{"n": 1, "cmd": "echo a >> c"}])

        env, _ = self.client.call("insert", cmd="touch ok", no_run=True)
        self.assertEqual(env["edit"]["op"], "insert")
        env, _ = self.client.call("continue")
        self.assertTrue(env["ok"])
        self.assertEqual(self.read_lines("c"), ["a", "c"])

        env, _ = self.client.call("export", format="sh")
        self.assertIn("touch ok   # added during repair", env["script"])

    def test_steps_once_replace_skip(self):
        env, _ = self.client.call("run", steps=["echo x", "-not-an-option-but-a-command", "echo z"], once=[3])
        self.assertEqual([s["cmd"] for s in env["workflow"]["steps"]],
                         ["echo x", "-not-an-option-but-a-command", "echo z"])
        self.assertTrue(env["workflow"]["steps"][2]["once"])
        env, _ = self.client.call("replace", step=2, cmd="true", no_run=True)
        self.assertEqual(env["workflow"]["steps"][1]["cmd"], "true")
        env, _ = self.client.call("skip", step=2)
        self.assertTrue(env["ok"])

    def test_confirmation_is_an_error_not_a_prompt(self):
        self.client.call("run", steps=["echo x >> c; false # git push"])
        env, is_error = self.client.call("retry")
        self.assertTrue(is_error)
        self.assertEqual(env["error"]["code"], "needs_confirmation")
        self.assertEqual(self.read_lines("c"), ["x"])
        env, is_error = self.client.call("retry", yes=True)
        self.assertFalse(is_error)
        self.assertEqual(self.read_lines("c"), ["x", "x"])

    def test_errors(self):
        env, is_error = self.client.call("status")
        self.assertTrue(is_error)
        self.assertEqual(env["error"]["code"], "no_workflow")
        env, is_error = self.client.call("run", command="a ; b")
        self.assertEqual(env["error"]["code"], "unsupported_syntax")
        env, is_error = self.client.call("run")
        self.assertEqual(env["error"]["code"], "invalid_arguments")
        reply = self.client.request("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(reply["error"]["code"], -32602)
        reply = self.client.request("does/not/exist")
        self.assertEqual(reply["error"]["code"], -32601)
        self.client.send("a JSON string, not a request object")
        self.assertEqual(self.client.read()["error"]["code"], -32600)
        self.client.proc.stdin.write("{broken\n")
        self.client.proc.stdin.flush()
        self.assertEqual(self.client.read()["error"]["code"], -32700)

    def test_stdout_stays_protocol_only(self):
        env, _ = self.client.call("run", command="seq 1 5000 && echo done")
        self.assertTrue(env["ok"])
        self.assertEqual(self.client.request("ping")["result"], {})

    def test_cwd_is_respected(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        env, _ = self.client.call("run", command="pwd > where", cwd=other)
        with open(os.path.join(other, "where")) as f:
            self.assertEqual(os.path.realpath(f.read().strip()), os.path.realpath(other))


if __name__ == "__main__":
    unittest.main()

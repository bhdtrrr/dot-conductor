"""Use isolated dummy Python processes and fakes only. No model or login required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from conductor import orchestrator as o


def plan(*tasks):
    return json.dumps({"tasks": [{"title": name, "depends_on": deps} for name, deps in tasks]})


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.events = []
        self.cancel = threading.Event()
        self.enterContext(patch.dict(os.environ, {
            "DOT_CODEX_MODEL": "test-model", "DOT_CODEX_EFFORT": "xhigh",
            "DOT_WORKER_EFFORT": "medium", "DOT_REVIEWER": "codex"
        }))
        self.enterContext(patch.object(o.shutil, "which", side_effect=lambda exe: "/fake/" + exe))

    def emit(self, stage, text):
        self.events.append((stage, text))

    def live(self):
        return o.run_goal("目标数据", self.emit, self.cancel, mode="live", workspace=self.workspace)

    def test_demo_only_simulates(self):
        with patch.object(o, "_process", side_effect=AssertionError("unexpected CLI invocation")):
            result = o.run_goal("演示", self.emit, self.cancel)
        self.assertIn("模拟", result)
        self.assertEqual({s for s, _ in self.events}, {"plan", "work", "review"})

    def test_bound_dag_delivers_evidence_to_reviewer(self):
        barrier = threading.Barrier(2)
        started, done = [], []

        def fake(argv, prompt, workspace, check):
            self.assertEqual(workspace, self.workspace)
            self.assertNotIn("目标数据", " ".join(argv))
            self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
            self.assertEqual(argv[argv.index("--model") + 1], "test-model")
            self.assertIn("--ephemeral", argv)
            self.assertIn("--ignore-user-config", argv)
            if "--output-schema" in argv:
                path = Path(argv[argv.index("--output-schema") + 1])
                schema = json.loads(path.read_text())
                self.assertIn("model_reasoning_effort=xhigh", argv)
                if "tasks" in schema["required"]:
                    return plan(("first", []), ("second", []), ("combine", [1, 2]))
                self.assertIn("proof-combine", prompt)
                return '{"passed":true,"result":"ok"}'
            self.assertIn("model_reasoning_effort=medium", argv)
            task = json.loads(prompt[prompt.index("{"):])
            name = task["task"]
            started.append(name)
            if name != "combine":
                barrier.wait(timeout=3)  # Fails if independent jobs run sequentially.
            else:
                self.assertCountEqual(done, ["first", "second"])
                self.assertEqual(task["prior"], {"1": "proof-first", "2": "proof-second"})
            done.append(name)
            return "proof-" + name

        with patch.object(o, "_process", side_effect=fake):
            self.assertEqual(self.live(), "ok")
        self.assertEqual(started[-1], "combine")
        self.assertEqual(self.events[-1][0], "review")

    def test_reject_invalid_plans_before_delegation(self):
        for raw in ["", "null", "{}", plan(), plan(*[("a", [])] * 5), plan((" ", [])),
                    plan(("a", [2]), ("b", [1])), plan(("a", []), ("b", [True])),
                    plan(("a", []), ("b", []), ("c", [1, 1])),
                    '{"tasks":[{"title":"a","depends_on":[],"command":"x"}]}']:
            with self.subTest(raw=raw), patch.object(o, "_process", return_value=raw) as fake:
                with self.assertRaises(RuntimeError):
                    self.live()
                fake.assert_called_once()

    def test_review_cannot_silently_succeed(self):
        os.environ["DOT_REVIEWER"] = "claude"
        for verdict in ['{"passed":false,"result":"no evidence"}',
                        '{"passed":"true","result":"ok"}', 'not JSON']:
            with patch.object(o, "_process", side_effect=[plan(("one", [])), "proof", verdict]) as f:
                with self.assertRaises(RuntimeError):
                    self.live()
                argv = f.call_args.args[0]
                self.assertEqual(argv[0], "/fake/claude")
                self.assertIn("--restricted", argv)
                self.assertEqual(argv[argv.index("--tools") + 1], "")
                self.assertIn("mcp__*", argv)
                self.assertNotIn("--output-schema", argv)

    def test_worker_failure_stops_sibling_and_skips_review(self):
        ready = threading.Barrier(2)
        stopped = threading.Event()

        def fake(argv, prompt, workspace, check):
            if "--output-schema" in argv:
                return plan(("one", []), ("two", []))
            ready.wait(timeout=2)
            if '"one"' in prompt:
                raise RuntimeError("worker failed")
            try:
                for _ in range(200):
                    check()
                    time.sleep(0.01)
            except InterruptedError:
                stopped.set()
                raise

        with patch.object(o, "_process", side_effect=fake):
            with self.assertRaisesRegex(RuntimeError, "worker failed"):
                self.live()
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.cancel.is_set())
        self.assertFalse(any(stage == "review" for stage, _ in self.events))

    def test_cancel_and_invalid_workspace_before_launch(self):
        with patch.object(o, "_process") as f:
            with self.assertRaises(RuntimeError):
                o.run_goal("x", self.emit, self.cancel, mode="live", workspace=".")
            self.cancel.set()
            with self.assertRaises(InterruptedError):
                self.live()
            f.assert_not_called()


class ProcessTests(unittest.TestCase):
    def invoke(self, program, check=lambda: None):
        return o._process([sys.executable, "-I", "-c", program], "原始输入 ; $job", None, check)

    def test_subprocess_receives_stdin_but_no_tokens(self):
        program = ("import sys,os; assert not {'DOT_BRIDGE_TOKEN','OPENAI_API_KEY'} & "
                   "os.environ.keys(); sys.stdout.buffer.write(sys.stdin.buffer.read())")
        with patch.dict(os.environ, {"DOT_BRIDGE_TOKEN": "a", "OPENAI_API_KEY": "b"}):
            self.assertEqual(self.invoke(program), "原始输入 ; $job")

    def test_failure_does_not_expose_logs(self):
        with self.assertRaises(RuntimeError) as caught:
            self.invoke("import sys;print('secret');sys.exit('secret')")
        self.assertNotIn("secret", str(caught.exception))
        with self.assertRaises(RuntimeError):
            self.invoke("print('x' * 60000)")

    def test_interrupt_and_timeout_subprocess(self):
        start = time.monotonic()

        def check():
            if time.monotonic() - start > 0.2:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.invoke("import time; time.sleep(15)", check)
        with patch.object(o, "CALL_TIMEOUT", 0.2), self.assertRaisesRegex(RuntimeError, "超时"):
            self.invoke("import time; time.sleep(15)")
        self.assertLess(time.monotonic() - start, 12)

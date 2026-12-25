"""Offline tests for the single native Codex session and its process boundary."""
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


def answer(**changes):
    return json.dumps(dict(passed=True, result="已修订报告", review="逐项核实", rework=[]) | changes)


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.events = []
        self.cancel = threading.Event()
        self.enterContext(patch.dict(os.environ, {
            "CODEX_HOME": self.workspace, "DOT_CODEX_MODEL": "test-model",
            "DOT_CODEX_EFFORT": "high", "DOT_REVIEWER": "claude"
        }))
        self.enterContext(patch.object(o.shutil, "which", return_value="/fake/codex"))

    def emit(self, stage, text):
        self.events.append((stage, text))

    def live(self):
        return o.run_goal("目标数据", self.emit, self.cancel, mode="live", workspace=self.workspace)

    def test_demo_never_starts_cli(self):
        with patch.object(o, "_process", side_effect=AssertionError):
            result = o.run_goal("演示", self.emit, self.cancel)
        self.assertIn("模拟", result)
        self.assertEqual({s for s, _ in self.events}, {"plan", "work", "review"})

    def test_only_opted_in_real_tasks_use_persistent_codex_memory(self):
        for provider in ("relay", "account"):
            for enabled, probe in ((False, False), (True, False), (True, True)):
                p = o.Profile("profile", "name", provider, "model-a", "high", memory=enabled,
                              url="https://relay.invalid/v1", sealed="dummy")
                args = o._command(p.effort, profile=p, probe=probe)
                shared = enabled and not probe
                self.assertEqual("--read-memories" in args, shared)
                self.assertEqual("memories.generate_memories=true" in args, shared)
                self.assertEqual("--ephemeral" in args, not shared)
                self.assertEqual(args[args.index("memories")-1], "--enable" if shared else "--disable")
                self.assertIn("--ignore-user-config", args)
                if provider == "relay" and shared:
                    self.assertIn('cli_auth_credentials_store="ephemeral"', args)
                    self.assertIn('memories.consolidation_model="model-a"', args)
                    self.assertIn('memories.extract_model="model-a"', args)
                    self.assertIn("memories.max_rollouts_per_startup=0", args)

    def test_standard_keeps_sandbox_and_skips_owner_and_schema(self):
        with patch.object(o, "_process", return_value=b"hello\nanswer") as invoke:
            result = o.run_goal("simple", self.emit, self.cancel, mode="live",
                                workspace=self.workspace, codex_mode="standard", repo_only=True)
            self.assertEqual(result, "hello\nanswer")
            argv, prompt = invoke.call_args.args[:2]
            self.assertIn("--no-subagents", argv)
            self.assertNotIn("--subagents", argv)
            self.assertNotIn("passed", prompt)
            self.assertNotIn("主 Agent", prompt)
            self.assertIn(o.ACCESS["read"], prompt)
            self.assertIn("mcp_servers.repo", str(argv))
            self.assertFalse(invoke.call_args.kwargs["structured"])
            invoke.return_value = b" "
            with self.assertRaisesRegex(RuntimeError, "未返回正文"):
                o.run_goal("simple", self.emit, self.cancel, mode="live",
                           workspace=self.workspace, codex_mode="standard")

    def test_one_owner_can_finish_without_workers(self):
        with patch.object(o, "_process", return_value=answer()) as cli:
            self.assertEqual(self.live(), "已修订报告")
        cli.assert_called_once()
        argv, prompt, workspace, *_ = cli.call_args.args
        self.assertEqual(workspace, self.workspace)
        self.assertEqual(argv[:2], ["/fake/codex", "exec"])
        self.assertIn("目标数据", prompt)
        self.assertNotIn("目标数据", " ".join(argv))
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertEqual(argv[argv.index("--model") + 1], "test-model")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        for flag in ("--subagents", "--json", "--ephemeral", "--ignore-user-config",
                     "agents.max_depth=4", "agents.max_threads=16", "approval_policy=never"):
            self.assertIn(flag, argv)
        self.assertEqual([stage for stage, _ in self.events], ["plan", "review"])

    def test_rework_belongs_to_owner_no_python_retry_or_reviewer(self):
        with patch.object(o, "_process", return_value=answer(rework=["补查入口", "修正引用"])) as cli:
            self.live()
        cli.assert_called_once()
        self.assertEqual(self.events[1:], [("rework", "补查入口"), ("rework", "修正引用"),
                                          ("review", "逐项核实")])

    def test_permission_controls_sandbox_and_matching_instructions(self):
        for permission, sandbox, search in (("workspace","workspace-write","disabled"),
                                             ("full","danger-full-access","live")):
            with self.subTest(permission=permission), patch.object(o, "_process", return_value=answer()) as cli:
                o.run_goal("do work", self.emit, self.cancel, mode="live", workspace=self.workspace,
                           permission=permission)
                argv, prompt = cli.call_args.args[:2]
                self.assertEqual(argv[argv.index("--sandbox")+1], sandbox)
                self.assertEqual(argv[argv.index("--web-search")+1], search)
                if permission == "full":
                    self.assertIn("approval_policy=on-request", argv)
                    self.assertNotIn("approval_policy=never", argv)
                    self.assertEqual(argv[argv.index("--approvals-reviewer")+1], "auto_review")
                else:
                    self.assertIn("approval_policy=never", argv)
                    self.assertNotIn("--approvals-reviewer", argv)
                self.assertNotIn("只读当前仓库", prompt)
                self.assertIn(o.ACCESS[permission], prompt)
        for opts in (dict(permission="full", repo_only=True), dict(permission="--config")):
            with self.assertRaises(RuntimeError):
                o.run_goal("goal", self.emit, self.cancel, mode="live", workspace=self.workspace, **opts)

    def test_invalid_or_negative_verdict_never_succeeds(self):
        for raw in ("", "null", "{}", "broken", answer(passed=False), answer(passed=1),
                    answer(passed="true"), answer(result=" "), answer(review=None),
                    answer(rework=[5]), answer(rework="无"), answer(command="oops")):
            with self.subTest(raw=raw), patch.object(o, "_process", return_value=raw) as cli:
                with self.assertRaises(RuntimeError):
                    self.live()
                cli.assert_called_once()

    def test_native_events_do_not_expose_commands_worker_prompts_or_reasoning(self):
        events = o._Events(self.emit)
        for tag, attrs in [
            ("reasoning", {"text": "secret"}),
            ("command_execution", {"command": "secret", "aggregated_output": "secret"}),
            ("agent_message", {"text": "secret", "phase": "final_answer"}),
            ("agent_message", {"text": "核查入口", "phase": "commentary"}),
            ("collab_tool_call", {"tool": "spawn_agent", "prompt": "secret", "status": "completed"}),
            ("collab_tool_call", {"tool": "send_input", "prompt": "secret", "status": "completed"}),
            ("collab_tool_call", {"tool": "wait", "agents_states": {"secret": "data"},
                                  "status": "completed"}),
        ]:
            for kind in ("item.started", "item.completed"):
                events.read(json.dumps({"type": kind, "item": {"type": tag, **attrs}}))
        events.read('{"type":"turn.completed"}')
        events.finish()
        self.assertEqual((events.spawns, events.commands), (1, 1))
        self.assertIn(("work", "核查入口"), self.events)
        self.assertEqual(sum(s == "delegate" for s, _ in self.events), 3)
        self.assertNotIn("secret", str(self.events))

    def test_elapsed_time_does_not_interrupt_a_live_turn(self):
        # Advance only the orchestrator clock, leaving RPC and process clocks alone.
        session = o.Session(Path(self.workspace), "12345678-abcd-1234-abcd-123456789012")
        for mode, direct in (("orchestrated", False), ("standard", False), ("standard", True)):
            with self.subTest(mode=mode, direct=direct), patch.object(o, "time") as clock:
                clock.monotonic.return_value = 0

                def process(argv, prompt, workspace, check, emit, **options):
                    for seconds in (1799, 1800, 1801, 86400):
                        clock.monotonic.return_value = seconds
                        check()
                    return (answer() if options["structured"] else "已修订报告").encode()

                with patch.object(o, "_process", side_effect=process) as run:
                    result = o.run_goal("test", self.emit, self.cancel, mode="live", workspace=self.workspace,
                                        codex_mode=mode, direct=direct, session=session if direct else None)
                    self.assertEqual(result, "已修订报告")
                    run.assert_called_once()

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
        return o._process([sys.executable, "-I", "-c", program], "原始输入 ; $job", None,
                          check, lambda *_: None)

    def test_process_uses_stdin_final_file_and_isolated_environment(self):
        program = """
import sys, os, json, time
from pathlib import Path
assert not {'DOT_BRIDGE_TOKEN','OPENAI_API_KEY'} & os.environ.keys()
assert sys.argv[-1] == '-'
assert set(json.loads(Path(sys.argv[sys.argv.index('--output-schema')+1]).read_text())['required']) == {'passed','review','rework','result','outcome'}
Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_bytes(sys.stdin.buffer.read())
print('{"type":"turn.', end='', flush=True)
time.sleep(0.2)
print('completed"}', end='', flush=True)
"""
        with patch.dict(os.environ, {"DOT_BRIDGE_TOKEN": "a", "OPENAI_API_KEY": "b"}):
            self.assertEqual(self.invoke(program).decode(), "原始输入 ; $job")

    def test_failure_does_not_expose_logs(self):
        with self.assertRaises(RuntimeError) as caught:
            self.invoke("import sys;print('secret');sys.exit('secret')")
        self.assertNotIn("secret", str(caught.exception))

    def test_incomplete_failed_or_oversized_output_is_rejected(self):
        for program in ["pass", "print('{\"type\":\"turn.failed\"}')",
                        "print('{\"type\":\"turn.completed\"}')",
                        "import sys;open(sys.argv[-2],'w').write('x'*5_000_000)"]:
            with self.subTest(program=program), self.assertRaises(RuntimeError):
                self.invoke(program)
        with patch.object(o, "EVENT_BYTES", 20), self.assertRaisesRegex(RuntimeError, "超出"):
            self.invoke("print('x'*30)")

    def test_exec_drains_long_trace_and_large_final_answer(self):
        result = self.invoke("""
import json,sys
line=json.dumps({"type":"delta", "text":"x"*200000})
for i in range(100):
    print(line)
with open(sys.argv[-2], 'wb') as f:
    f.write(b'z'*512000)
print('{"type":"turn.completed"}')
""")
        self.assertEqual(result, b'z'*512000)

    def test_manual_cancel_stops_silent_process(self):
        start = time.monotonic()
        cancel = threading.Event()
        timer = threading.Timer(0.3, cancel.set)
        command = [sys.executable, "-I", "-c", "import time; time.sleep(15)"]
        with patch.object(o, "_command", return_value=command):
            timer.start()
            try:
                with self.assertRaises(InterruptedError):
                    o.run_goal("test", lambda *_: None, cancel, mode="live", workspace=str(Path.cwd()))
            finally:
                timer.cancel()
                timer.join()
        self.assertLess(time.monotonic() - start, 12)

    def test_nonzero_exit_overrides_completed_turn_and_valid_verdict(self):
        program = ("import sys, pathlib; "
                   f"pathlib.Path(sys.argv[-2]).write_text({answer()!r}, encoding='utf-8'); "
                   "print('{\"type\":\"turn.completed\"}'); sys.exit(9)")
        with self.assertRaisesRegex(RuntimeError, "退出码 9"):
            self.invoke(program)

"""Offline checks for the explicit, bridge-free desktop path."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from conductor import __main__ as app
from conductor import orchestrator
from conductor.engine import Engine


class LocalCodexTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = str(self.root)
        self.db = self.root / "codex.sqlite3"

    def test_only_explicit_goals_reach_the_live_runner(self):
        runner = Mock(return_value="read-only report")
        engine = Engine(self.db, mode="codex", workspace=self.workspace, runner=runner)
        self.addCleanup(engine.close)
        with self.assertRaisesRegex(ValueError, "只接受明确委派"):
            engine.submit("chat")
        runner.assert_not_called()
        self.assertEqual(engine.state()["messages"], [])
        key = engine.submit("inspect", goal=True)
        engine.pool.shutdown(wait=True)
        runner.assert_called_once()
        self.assertEqual(runner.call_args.args[0], "inspect")
        self.assertEqual(runner.call_args.kwargs, dict(mode="live", workspace=self.workspace,
                                                       profile=engine.profiles.pick("account")))
        state = engine.state()
        self.assertEqual(state["workspace"], self.workspace)
        self.assertEqual(state["mode"], "codex")
        self.assertFalse(state["share_results"])
        self.assertEqual(state["tasks"][0]["id"], key)
        self.assertEqual(state["tasks"][0]["result"], "read-only report")
        self.assertTrue(engine.outgoing.empty())
        self.assertIsNone(engine.pump)

    def test_cancellation_discards_late_result(self):
        started = threading.Event()

        def runner(goal, emit, cancel, **kwargs):
            started.set()
            cancel.wait(3)
            return "late"

        engine = Engine(self.db, mode="codex", workspace=self.workspace, runner=runner)
        self.addCleanup(engine.close)
        key = engine.submit("cancel", goal=True)
        self.assertTrue(started.wait(3))
        engine.cancel(key)
        engine.pool.shutdown(wait=True)
        task = engine.state()["tasks"][0]
        self.assertEqual(task["status"], "cancelled")
        self.assertNotIn("dot", task["result"])
        self.assertNotIn("late", task["result"])

    def test_no_implicit_fallback_or_result_sharing(self):
        for options in ({}, {"workspace": self.workspace, "bridge": Mock()},
                        {"workspace": self.workspace, "share_results": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Engine(self.db, mode="codex", **options)
        live = Engine(self.db, mode="live", workspace=self.workspace, runner=Mock())
        self.addCleanup(live.close)
        with self.assertRaisesRegex(ValueError, "dots-bridge"):
            live.submit("blocked", goal=True)
        live.runner.assert_not_called()

    def test_cli_separate_modes_and_history_per_workspace(self):
        args = ["conductor", "--web", "--local-codex", "--data-dir", str(self.root)]
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        serve = self.enterContext(patch.object(app.DesktopServer, "serve_forever"))
        for extra in ([], ["--workspace", self.workspace], ["--live"],
                      ["--share-results", "--workspace", self.workspace]):
            with self.subTest(extra=extra), patch("sys.argv", args + extra):
                with self.assertRaises(SystemExit):
                    app.main()
        serve.assert_not_called()
        for name in ("a", "b", "a"):
            repo = self.root / name
            (repo / ".git").mkdir(parents=True, exist_ok=True)
            with patch("sys.argv", args + ["--workspace", str(repo)]):
                app.main()
        self.assertEqual(serve.call_count, 3)
        self.assertEqual(len(list(self.root.glob("codex-*.sqlite3"))), 2)

    def test_windows_backend_is_allowlisted(self):
        self.enterContext(patch.dict(os.environ, CODEX_HOME=self.workspace))
        config = self.root / "config.toml"
        self.assertIsNone(orchestrator._windows_sandbox())
        for value in ("elevated", "unelevated", "disabled", "other"):
            config.write_text(f'model = "ignored"\n[windows]\nsandbox = "{value}"\n',
                              encoding="utf-8")
            expected = value if value in ("elevated", "unelevated") else None
            self.assertEqual(orchestrator._windows_sandbox(), expected)
            with patch.object(orchestrator.shutil, "which", return_value="codex.exe"), \
                    patch.dict(os.environ, DOT_CODEX_MODEL=""):
                args = orchestrator._command("medium")
            self.assertIn("--ignore-user-config", args)
            self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
            self.assertNotIn("--model", args)
            options = [arg for arg in args if arg.startswith("windows.sandbox=")]
            self.assertEqual(options, [f'windows.sandbox="{value}"']
                             if os.name == "nt" and expected else [])
        config.write_text("[broken", encoding="utf-8")
        self.assertIsNone(orchestrator._windows_sandbox())

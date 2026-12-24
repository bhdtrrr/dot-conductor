"""No real account, vendor, model call, or credential required."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

from conductor import online, orchestrator, profiles
from conductor.engine import Engine
from tests.test_online import Bridge

FAKE = "synthetic-local-only-5273"
RELAY = dict(provider="relay", name="测试渠道", url="https://vendor.invalid/v1",
             key=FAKE, model="lab/model-a", effort="high", context="128000")
ACCOUNT = dict(provider="account", name="官方开发", model="model-a", effort="low", context="64000")


class ProfileTests(TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.db = self.root / "desktop.db"
        self.runner = mock.Mock(return_value="verified")
        self.bridge = Bridge()
        self.engine = self.open()

    def open(self, binding="owner"):
        return self.enterContext(closing(Engine(
            self.db, mode="live", delegation=True, owner_binding=binding, workspace=str(self.root),
            bridge=self.bridge, runner=self.runner)))

    def change(self, action="save", **data):
        self.engine.configure_profile(dict(revision=self.engine.profiles.revision, action=action, **data))

    def test_sharing_default_denial_and_revocation(self):
        e = self.engine
        self.assertEqual([p["id"] for p in e.shared_profiles()], ["account"])
        self.change(**ACCOUNT)
        uid = e.state()["profiles"]["items"][1]["id"]
        self.change("select", id=uid)
        self.assertFalse(e.shared_profiles()[0]["default"])
        for value in ("", uid, "unknown", "https://example.com"):
            with self.assertRaises(ValueError):
                e.delegate("inspect", "test-withheld", value)
        self.assertEqual(e.state()["tasks"], [])
        self.change("expose", id=uid, exposed="1")
        self.assertEqual(e.shared_profiles()[1], dict(id=uid, name=ACCOUNT["name"],
                                                        default=True, model=ACCOUNT["model"]))
        result = e.delegate("inspect", "test-allowed", uid)
        self.assertEqual(result["profile"]["id"], uid)
        self.change("expose", id=uid, exposed="0")
        self.assertTrue(e.delegate("inspect", "test-allowed", uid)["duplicate"])
        with self.assertRaises(ValueError):
            e.delegate("inspect", "test-allowed", "account")
        with self.assertRaises(ValueError):
            e.delegate("inspect", "test-revoked", uid)
        self.change("expose", id="account", exposed="0")
        self.assertEqual(e.shared_profiles(), [])
        with self.assertRaises(ValueError):
            e.delegate("another", "test-hidden")
        e.pool.shutdown(wait=True)
        self.runner.assert_called_once()
        self.assertEqual(self.runner.call_args.kwargs["profile"].id, uid)

    def test_private_desktop_selection_queued_snapshot_and_history(self):
        e = self.engine
        self.change(**ACCOUNT)
        uid = e.state()["profiles"]["items"][1]["id"]
        self.change("select", id=uid)
        with self.assertRaises(ValueError):
            e.submit("old window", goal=True, expected_revision="initial")
        key = e.submit("check", goal=True)
        self.assertTrue(self.bridge.report.wait(3))
        self.change(id=uid, **(ACCOUNT | {"model": "model-b", "context": "96000"}))
        self.change("select", id="account")
        self.change("delete", id=uid)
        e._receive(dict(kind="reply", id="ok", text="switch models", request_id="request-goal-"+key))
        e.pool.shutdown(wait=True)
        p = self.runner.call_args.kwargs["profile"]
        self.assertEqual((p.model, p.effort, p.context), ("model-a", "low", 64000))
        self.assertEqual(e.state()["tasks"][0]["profile"]["model"], "model-a")
        self.assertFalse(e.assigned)
        self.assertNotIn("model-a", self.bridge.sent[0][1])

    def test_revision_and_validation(self):
        self.change(**ACCOUNT)
        with self.assertRaises(ValueError):
            self.engine.configure_profile({"action":"select","id":"account","revision":"initial"})
        for change in ({"name":"a","effort":"extra"}, {"name":"b","model":"--config"},
                       {"name":"c","context":"-1"}, {"name":"d","context":"3.5"},
                       {"name":"x\nbad"}, {"name":"a","provider":"unknown"}, {}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.change(**(ACCOUNT | change))
        for url in ("http://relay.example.com/v1", "https://user:pw@x", "https://example.com?a=b",
                    "https://x/v1/responses", "https://a\\@x", "https://a:bad", "file:///tmp/foo"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                profiles.validate_url(url)
        with self.assertRaises(ValueError):
            self.change("delete", id="account")
        with self.assertRaises(ValueError):
            self.change(**(RELAY | {"key": ""}))

    @skipUnless(os.name == "nt", "DPAPI")
    def test_dpapi_isolation_no_key_in_ui_cli_or_dot(self):
        e = self.engine
        self.change(**RELAY, exposed="1")
        uid = e.shared_profiles()[1]["id"]
        p = e.profiles.pick(uid)
        self.assertEqual(p.key(), FAKE)
        self.change(**(RELAY | {"id":uid,"key":"","exposed":"1","model":"new-model"}))
        self.assertEqual(e.profiles.pick(uid).key(), FAKE)
        with self.assertRaises(ValueError):
            self.change(**(RELAY | {"id":uid,"key":"","url":"https://other.invalid/v1"}))
        with mock.patch.object(orchestrator.shutil, "which", return_value="codex"):
            argv = orchestrator._command(p.effort, "full", p)
        self.assertNotIn(FAKE, str(argv))
        self.assertIn("model_context_window=128000", argv)
        self.assertIn('agents.default_subagent_model="lab/model-a"', argv)
        self.assertIn('agents.default_subagent_reasoning_effort="high"', argv)
        self.assertIn('model_provider="conductor_relay"', argv)
        self.assertIn("shell_environment_policy.exclude=" + json.dumps([profiles.KEY_ENV]),argv)
        self.assertNotIn(FAKE, repr(p))
        self.assertNotIn(FAKE, json.dumps(e.state()))
        self.assertNotIn(p.sealed, json.dumps(e.state()))
        for private in (FAKE,p.url,"context","effort","sealed"):
            self.assertNotIn(private, json.dumps(e.shared_profiles()))
        self.assertNotIn(FAKE.encode(), self.db.read_bytes())

    def test_saved_catalog_is_scoped(self):
        db = self.enterContext(closing(sqlite3.connect(self.db)))
        self.change(**ACCOUNT, exposed="1")
        data = self.engine.state()["profiles"]
        same = profiles.Catalog(db, self.engine.permission_key, True)
        self.assertEqual(same.local(), data)
        other = profiles.Catalog(db, "other", True)
        self.assertEqual(len(other.shared()), 1)
        self.assertEqual(other.shared()[0]["id"], "account")

    def test_account_probes_are_local_and_do_not_save_or_publish_draft(self):
        e = self.engine
        before = e.state()["profiles"]
        with mock.patch("conductor.engine.probe_profile", return_value={"mode":"quick"}) as probe:
            draft = dict(ACCOUNT, action="test", revision=before["revision"], exposed="1")
            self.assertEqual(e.configure_profile(draft), {"mode":"quick"})
            self.assertEqual(probe.call_args.args[0].provider, "account")
            self.assertEqual(probe.call_args.args[1], "quick")
            with e.probe_lock, self.assertRaisesRegex(ValueError, "正在进行"):
                e.configure_profile(draft)
            probe.assert_called_once()
        self.assertEqual(e.state()["profiles"], before)
        self.assertEqual(len(e.shared_profiles()), 1)
        self.assertFalse(e.state()["tasks"])
        self.assertFalse(self.bridge.sent)
        self.runner.assert_not_called()

    def test_auto_does_not_override_cli_or_subagent_defaults(self):
        self.change(**(ACCOUNT | {"effort":"auto", "model":"", "context":""}))
        profile = list(self.engine.profiles.profiles.values())[1]
        with mock.patch.object(orchestrator.shutil, "which", return_value="codex"):
            args = orchestrator._command(profile.effort, profile=profile)
        self.assertEqual(profile.effort, "auto")
        for flag in ("--model", "--effort", "default_subagent", "model_context_window"):
            self.assertNotIn(flag, str(args))

    def test_mcp_surface_and_grant_check(self):
        try:
            from fastmcp import FastMCP
            from fastmcp.exceptions import ToolError
        except ImportError:
            self.skipTest("run inside bridge virtual environment")
        async def verify():
            mcp = FastMCP("test")
            app = SimpleNamespace(state=SimpleNamespace(mcp=mcp,bridge=object()))
            with mock.patch("fastmcp.server.dependencies.get_access_token", return_value=None):
                online.attach_tools(app, self.engine, object())
                self.assertIsNone(await mcp.get_tool("list_codex_profiles"))
                self.assertIsNone(await mcp.get_tool("delegate_to_codex"))
                listing = await mcp.local_provider.get_tool("list_codex_profiles")
                delegate = await mcp.local_provider.get_tool("delegate_to_codex")
                self.assertEqual(set(delegate.parameters["properties"]),
                                 {"goal","idempotency_key","profile_id"})
                self.assertEqual(set(delegate.parameters["required"]), {"goal","idempotency_key"})
                with self.assertRaises(ToolError):
                    await listing.fn()
                with mock.patch.object(online, "authorize"), mock.patch.object(online,"subscription",return_value=1):
                    self.assertEqual((await listing.fn())["profiles"],self.engine.shared_profiles())
                    with self.assertRaises(ToolError):
                        await delegate.fn("test","mcp-check-id","hidden")
                    self.assertEqual((await delegate.fn("test","mcp-check-id","account"))["profile"]["id"],"account")
        asyncio.run(verify())

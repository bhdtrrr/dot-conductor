import asyncio
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from conductor import online
from conductor.engine import Engine
from conductor.progress import get_agent_progress, list_active_agents, stage_summary
from tests.test_history import fixture
from tests.test_online import Bridge


class ProgressTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.thread = str(uuid4())
        self.running, self.release = threading.Event(), threading.Event()
        self.owner = online.fingerprint("owner")

    def open(self, owner=None):
        def runner(goal, emit, cancel, *, control, **options):
            emit("thread", options["session"].thread or self.thread)
            emit("work", "private command " + str(self.root))
            emit("private-stage", "private log")
            control.bind(lambda _: None)
            self.running.set()
            self.release.wait(10)
            control.bind(None)
            emit("review", "private review")
            return "private result"

        return Engine(self.root / "client.sqlite3", mode="live", bridge=Bridge(),
                      delegation=True, owner_binding=owner or self.owner,
                      workspace=str(self.workspace), runner=runner)

    def engine(self):
        engine = self.enterContext(closing(self.open()))
        self.addCleanup(self.release.set)
        return engine

    def test_only_accepted_agents_and_safe_latest_activity(self):
        e = self.engine()
        ask = e.ask("chat", expected_permission=e.permission, expected_revision=e.profiles.revision)
        waiting = e.submit("waiting for approval", goal=True)
        self.assertEqual(list_active_agents(e), {"agents": []})
        for key in (ask, waiting, "", self.thread, None):
            with self.assertRaises(ValueError):
                get_agent_progress(e, key)
        with e.lock:
            job = e.delegate("private prompt", "private-nonce", context="private background")
            task = job["task_id"]
            queued, = list_active_agents(e)["agents"]
            self.assertEqual(queued["status"], "queued")
            self.assertFalse(queued["can_steer"])
        self.assertTrue(self.running.wait(3))
        running, = list_active_agents(e)["agents"]
        self.assertTrue(running["can_steer"])
        e.pause_delegation(True)
        self.assertFalse(get_agent_progress(e, task)["can_steer"])
        self.assertEqual(get_agent_progress(e, task)["stage"], "work")
        self.assertEqual(running["session_id"], job["session_id"])
        self.assertEqual(running["task_id"], task)
        self.assertEqual(running["project"], "project")
        self.assertEqual(running["status"], "running")
        self.assertGreaterEqual(datetime.fromisoformat(running["updated_at"]),
                                datetime.fromisoformat(running["started_at"]))
        self.assertGreaterEqual(running["elapsed_seconds"], 0)
        self.release.set()
        e.pool.shutdown(wait=True)
        self.assertFalse(list_active_agents(e)["agents"])
        report = get_agent_progress(e, task)
        self.assertEqual(report["status"], "reporting")
        self.assertFalse(report["can_steer"])
        for secret in ("private", self.thread, self.root.name, self.owner):
            self.assertNotIn(secret, str([queued, running, report]))

    def test_desktop_and_direct_tasks_can_be_distinguished_without_new_work(self):
        e = self.engine()
        ask = e.ask("inspect local", expected_permission=e.permission, expected_revision=e.profiles.revision)
        request = "request-ask-" + ask
        with e.changed:
            self.assertTrue(e.changed.wait_for(lambda: e.awaiting_decision(request), timeout=3))
            desktop = e.start_request(request, context="private context")
            direct = e.delegate("inspect separate", "inspect-extra")
            queued = list_active_agents(e)["agents"]
            self.assertEqual({agent["task_id"] for agent in queued}, {desktop["task_id"], direct["task_id"]})
            self.assertEqual(len({agent["session_id"] for agent in queued}), 2)
            e.cancel(direct["task_id"])
            self.assertEqual(get_agent_progress(e, direct["task_id"])["status"], "cancelled")
            self.assertEqual([a["task_id"] for a in list_active_agents(e)["agents"]], [ask])
            self.assertEqual(e.db.execute("SELECT count(*) FROM delegations").fetchone()[0], 2)

    def test_running_stage_is_allowlisted_and_not_confused_by_notifications(self):
        events = [{"stage": "system", "text": "private command"}]
        self.assertEqual(stage_summary(events)[0], "running")
        for stage in ("plan", "delegate", "work", "rework", "review"):
            events.extend([{"stage": stage, "text": "private"}, {"stage": "system"}])
            actual, summary = stage_summary(events)
            self.assertEqual(actual, stage)
            self.assertNotIn("private", summary)

    def test_permission_profile_and_configuration_must_still_match(self):
        e = self.engine()
        key = e.delegate("inspect", "inspect-p")["task_id"]
        self.assertTrue(self.running.wait(3))

        def denied():
            self.assertEqual(list_active_agents(e), {"agents": []})
            with self.assertRaises(ValueError):
                get_agent_progress(e, key)

        e.set_permission("workspace", previous="read")
        denied()
        e.set_permission("read", previous="workspace")
        self.assertEqual(get_agent_progress(e, key)["status"], "running")
        e.configure_profile(dict(action="expose", id="account", revision=e.profiles.revision, exposed="0"))
        denied()
        e.configure_profile(dict(action="save", id="account", revision=e.profiles.revision,
                                 provider="account", name="Updated", model="other", effort="low",
                                 context="64000", exposed="1"))
        denied()

    def test_unregistered_or_native_handles_are_never_returned(self):
        e = self.engine()
        with e.tx():
            task = e.delegate("inspect", "inspect-hidden")["task_id"]
            e.db.execute("UPDATE agent_turns SET session=? WHERE task=?", (self.thread, task))
            self.assertFalse(list_active_agents(e)["agents"])
            with self.assertRaises(ValueError):
                get_agent_progress(e, task)
            e.db.execute("UPDATE agent_turns SET session=task WHERE task=?", (task,))
            e.db.execute("DELETE FROM delegations WHERE task=?", (task,))
            self.assertFalse(list_active_agents(e)["agents"])
            with self.assertRaises(ValueError):
                get_agent_progress(e, task)

    def test_bound_owner_cannot_query_another_owners_task(self):
        self.release.set()
        with closing(self.open()) as e:
            key = e.delegate("inspect", "inspect-s")["task_id"]
            e.pool.shutdown(wait=True)
            self.assertEqual(get_agent_progress(e, key)["status"], "reporting")
        with closing(self.open(owner="other")) as e:
            with self.assertRaises(ValueError):
                get_agent_progress(e, key)
            self.assertEqual(list_active_agents(e), {"agents": []})

    def test_local_session_requires_live_grant_and_index(self):
        e = self.engine()
        thread = fixture(self.home, self.workspace)
        item, = e.history(dict(action="list"))["items"]
        session = e.history(dict(item, action="share", alias="shared", confirm="share",
                                 profile_id="account", revision=e.profiles.revision,
                                 permission=e.permission))["session_id"]
        key = e.delegate("inspect", "inspect-h", session_id=session)["task_id"]
        self.assertTrue(self.running.wait(3))
        visible, = list_active_agents(e)["agents"]
        self.assertEqual(visible["session_id"], session)
        self.assertNotIn(thread, str(visible))
        self.assertNotIn("private", str(visible))
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db:
            for archived in (1, 0):
                with db:
                    db.execute("UPDATE threads SET archived=?", (archived,))
                self.assertEqual(len(list_active_agents(e)["agents"]), 1 - archived)
        e.history(dict(action="revoke", session_id=session))
        with self.assertRaises(ValueError):
            get_agent_progress(e, key)

    def test_tools_enforce_owner_binding_and_read_only_contract(self):
        try:
            from fastmcp import FastMCP
            from fastmcp.exceptions import ToolError
        except ImportError:
            self.skipTest("run inside bridge virtual environment")
        e = self.engine()
        key = e.delegate("inspect", "inspect-m")["task_id"]
        self.assertTrue(self.running.wait(3))
        token = SimpleNamespace(subject="owner", client_id="id", token="test",
                                scopes=[online.SCOPE, "events:read", "messages:reply"])
        settings = SimpleNamespace(client_id="id", owner_user_id="owner", db_path=self.root / "oauth.db")
        with closing(sqlite3.connect(settings.db_path)) as db, db:
            db.execute("CREATE TABLE oauth_grants(access_hash, grant_id, access_expires_at)")
            db.execute("INSERT INTO oauth_grants VALUES(?,?,?)", (online.fingerprint("test"), "owner",
                                                                  time.time() + 60))

        async def verify():
            mcp = FastMCP("test")
            app = SimpleNamespace(state=SimpleNamespace(mcp=mcp, bridge=object()))
            online.attach_tools(app, e, settings)
            for name, args in (("list_active_agents", ()), ("get_agent_progress", (key,))):
                tool = await mcp.local_provider.get_tool(name)
                hints = tool.annotations.model_dump(by_alias=True)
                self.assertTrue(hints["readOnlyHint"])
                self.assertFalse(hints["destructiveHint"])
                self.assertEqual(set(tool.parameters["properties"]), {"task_id"} if args else set())
                for pin in ("wrong", self.owner):
                    (self.root / "owner.grant").write_text(pin)
                    if pin != self.owner:
                        with self.assertRaises(ToolError):
                            await tool.fn(*args)
                    else:
                        result = await tool.fn(*args)
                        self.assertEqual((result if args else result["agents"][0])["task_id"], key)
                token.subject = "other"
                with self.assertRaises(ToolError):
                    await tool.fn(*args)
                token.subject = "owner"
                with mock.patch.object(online, "grant", side_effect=OSError("private path")):
                    with self.assertRaises(ToolError) as failure:
                        await tool.fn(*args)
                    self.assertNotIn("private", str(failure.exception))

        with mock.patch.object(online, "BASE", self.root), mock.patch(
                "fastmcp.server.dependencies.get_access_token", return_value=token):
            asyncio.run(verify())

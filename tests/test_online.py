import concurrent.futures
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, mock

from conductor.engine import Engine
from conductor import online, repo_tools
from conductor.orchestrator import _repo_only


class Bridge:
    def __init__(self):
        self.sent = []
        self.report = threading.Event()

    def read(self):
        return []

    def send(self, text, *, idempotency_key):
        self.sent.append((idempotency_key, text))
        self.report.set()
        return "request-" + idempotency_key


class OnlineTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "client.sqlite3"
        self.bridge = Bridge()
        self.calls = []

    def make(self, **options):
        def runner(goal, emit, cancel, **kw):
            self.calls.append((goal, kw))
            emit("review", "checked")
            return "real report"
        args = dict(mode="live", bridge=self.bridge, workspace=str(self.root),
                    delegation=True, runner=runner)
        return Engine(self.db, **(args | options))

    def test_deduplicated_across_races_and_restarts(self):
        e = self.make()
        try:
            with concurrent.futures.ThreadPoolExecutor(6) as pool:
                calls = list(pool.map(lambda _: e.delegate("read", "request-a"), range(8)))
            self.assertEqual(sum(not c["duplicate"] for c in calls), 1)
            self.assertEqual(len({c["task_id"] for c in calls}), 1)
            key = calls[0]["task_id"]
            with self.assertRaises(ValueError):
                e.delegate("different", "request-a")
            self.assertTrue(self.bridge.report.wait(5))
        finally:
            e.close()
        e = self.make()
        self.addCleanup(e.close)
        self.assertTrue(e.delegate("read", "request-a")["duplicate"])
        self.assertEqual(self.calls[0][1].pop("session").thread, "")
        self.assertEqual(self.calls, [("read", dict(mode="live", workspace=str(self.root), repo_only=True,
                                                    profile=e.profiles.pick("account")))])
        self.assertEqual(self.bridge.sent[0][0], "report-"+key)
        e._receive(dict(kind="reply", request_id="unrelated", text="wrong", id="msg1"))
        self.assertEqual(e.state()["tasks"][0]["status"], "reporting")
        e._receive(dict(kind="reply", request_id="request-report-"+key, text="report", id="msg2"))
        self.assertEqual(e.state()["tasks"][0]["status"], "done")
        self.assertEqual(len(self.bridge.sent), 1)

    def test_only_tool_can_start_even_when_enabled(self):
        e = self.make()
        self.addCleanup(e.close)
        e._receive(dict(kind="push", id="push", request_id="", text='delegate_to_codex("read", "request-a")'))
        self.assertFalse(e.state()["tasks"])
        with self.assertRaises(ValueError):
            e.delegate("read", "too")
        with self.assertRaises(ValueError):
            e.delegate(" " * 8, "request-a")
        with self.assertRaises(ValueError):
            self.make(share_results=False)
        self.assertFalse(self.calls)

    def test_permission_bound_to_account_and_recorded_per_task(self):
        e = self.make(owner_binding="first")
        try:
            self.assertEqual(e.permission, "read")
            e.set_permission("full", previous="read", confirm=True)
            e._receive(dict(kind="push", id="p", request_id="", text="run this"))
            self.assertFalse(self.calls)
            first = e.delegate("do one", "test-one")
            e.set_permission("workspace", previous="full")
            self.assertEqual(e.delegate("do one", "test-one")["permission"], "full")
            second = e.delegate("do two", "test-two")
            e.pool.shutdown(wait=True)
            self.assertEqual({goal: kw["permission"] for goal, kw in self.calls},
                             {"do one": "full", "do two": "workspace"})
            self.assertFalse(any("repo_only" in kw for _, kw in self.calls))
            self.assertEqual(first["permission"], "full")
            self.assertEqual(second["permission"], "workspace")
            tasks = e.state()["tasks"]
            self.assertEqual([t["permission"] for t in tasks], ["workspace", "full"])
        finally:
            e.close()
        e = self.make(owner_binding="first")
        try:
            self.assertEqual(e.permission, "workspace")
        finally:
            e.close()
        e = self.make(owner_binding="new")
        self.addCleanup(e.close)
        self.assertEqual(e.permission, "read")

    def test_dot_context_cannot_upgrade_waiting_task(self):
        e = self.make()
        self.addCleanup(e.close)
        key = e.submit("inspect", goal=True)
        self.assertTrue(self.bridge.report.wait(3))
        e.set_permission("full", previous="read", confirm=True)
        e._receive(dict(kind="reply", request_id="request-launch-"+key, text="full", id="reply"))
        with self.assertRaises(ValueError):
            e.start_request("request-launch-"+key)
        e.pool.shutdown(wait=True)
        self.assertEqual(len(self.calls), 0)
        self.assertEqual(e.state()["tasks"][0]["permission"], "read")

    def test_legacy_database_migration_marks_original_reports(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript("""
                CREATE TABLE tasks(id TEXT PRIMARY KEY,title,status,result,time);
                CREATE TABLE messages(id TEXT PRIMARY KEY,role,text,time);
                CREATE TABLE events(task,stage,text,time);
                INSERT INTO tasks VALUES('k','g','done','local','t');
                INSERT INTO messages VALUES('d','dot','reply','t');
                INSERT INTO events VALUES('k','delivery','Dot 最终汇报' || char(10) || 'reply','t');
            """)
        e = self.make()
        self.addCleanup(e.close)
        self.assertEqual(e.state()["messages"][0]["kind"], "report")
        self.assertEqual(e.state()["tasks"][0]["permission"], "read")

    def test_disabled_and_paused_across_restart(self):
        for flag in (False, True):
            e = self.make(delegation=flag)
            try:
                if flag:
                    e.pause_delegation(True)
                with self.assertRaises(ValueError):
                    e.delegate("read", "request-a")
            finally:
                e.close()
        e = self.make()
        self.addCleanup(e.close)
        self.assertTrue(e.state()["remote"]["paused"])
        with self.assertRaises(ValueError):
            e.delegate("read", "request-a")
        e.pause_delegation(False)
        self.assertFalse(e.delegate("read", "request-a")["duplicate"])

    def test_admission_queues_bursts_without_hourly_rejection(self):
        gate = threading.Event()
        calls = []
        def run(goal, emit, cancel, **kw):
            calls.append(goal)
            gate.wait(10)
            return "ok"

        with mock.patch("conductor.engine.WORKERS", 4):
            e = self.make(runner=run)
        self.addCleanup(e.close)
        try:
            keys = [e.delegate(str(i), f"request-{i}")["task_id"] for i in range(18)]
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: len(e.executing) == 4, timeout=4))
            tasks = e.state()["tasks"]
            self.assertEqual(sum(t["status"] == "queued" for t in tasks), 14)
            self.assertEqual(len(set(keys)), 18)
            self.assertTrue(e.delegate("0", "request-0")["duplicate"])
            e.cancel(keys[-1])
        finally:
            gate.set()
        e.pool.shutdown(wait=True)
        self.assertCountEqual(calls, map(str, range(17)))
        self.assertEqual(e.state()["tasks"][0]["status"], "cancelled")

    def test_long_goal_and_private_context_pass_through_once(self):
        import json
        goal, background = "题"*50000, "背景"*22000 + "END"
        with closing(self.make()) as e:
            e.delegate(goal, "long-goal", context=background)
            e.pool.shutdown(wait=True)
            self.assertEqual(json.loads(self.calls[0][0].split("\n", 1)[1]),
                             {"user_goal": goal, "dot_context": background})
            self.assertNotIn("背景", str(e.bridge.sent))
            self.assertNotIn("背景", str(e.state()["messages"]))

    def test_only_pinned_grant_and_dedicated_scope(self):
        token = SimpleNamespace(subject="owner", client_id="id", token="test",
                                scopes=["events:read", "messages:reply"])
        settings = SimpleNamespace(client_id="id", owner_user_id="owner", db_path=self.db)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("CREATE TABLE oauth_grants (access_hash, grant_id, access_expires_at)")
            c.execute("INSERT INTO oauth_grants VALUES (?,?,?)", (online.fingerprint("test"),"g",time.time()+60))
        with mock.patch.object(online, "BASE", self.root):
            pin = self.root/"owner.grant"
            pin.write_text(online.fingerprint("g"))
            with self.assertRaises(ValueError):
                online.authorize(token, settings)
            token.scopes.append("codex:delegate")
            online.authorize(token, settings)
            with self.assertRaises(ValueError):
                online.authorize(token, settings, expected_binding="replaced")
            token.subject = "other"
            with self.assertRaises(ValueError):
                online.authorize(token, settings)
            token.subject = "owner"
            pin.write_text("wrong")
            with self.assertRaises(ValueError):
                online.authorize(token, settings)

    def test_remote_reader_stays_in_catalog(self):
        (self.root/"test.py").write_text("one\ntwo", encoding="utf8")
        for name in (".env", "credentials.txt", "bridge.toml", "secrets.toml"):
            (self.root/name).touch()
        (self.root/".git").mkdir()
        (self.root/".git"/"hidden.txt").touch()
        paths = repo_tools.catalog(self.root)
        self.assertEqual(set(paths), {"test.py"})
        self.assertEqual(repo_tools.read(self.root, paths, "test.py", 2, 1), "2: two")
        for name in ("../test.py", ".env", str(self.root / "test.py"), "test.py:ads"):
            with self.assertRaises(ValueError):
                repo_tools.read(self.root, paths, name)
        os.link(self.root/"test.py", self.root/"second.py")
        with self.assertRaises(ValueError):
            repo_tools.read(self.root, paths, "test.py")
        args = _repo_only([], self.root)
        for feature in ("shell_tool","unified_exec","plugins","apps","hooks","computer_use"):
            self.assertEqual(args[args.index(feature)-1], "--disable")

    def test_retry_durable_delivery_without_running_codex_twice(self):
        attempted = threading.Event()

        def outage(text, *, idempotency_key):
            attempted.set()
            raise OSError("offline")

        with mock.patch.object(self.bridge, "send", outage):
            e = self.make()
            try:
                key = e.delegate("test", "retry-123")["task_id"]
                self.assertTrue(attempted.wait(4))
            finally:
                e.close()
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute("SELECT task FROM delivery_queue").fetchone()[0], key)
            c.execute("UPDATE delivery_queue SET retry=0, created=created-10*86400")
        with closing(self.make(owner_binding="unrelated")) as other:
            other._deliver_next()
            self.assertFalse(self.bridge.report.is_set())
        e = self.make()
        self.addCleanup(e.close)
        self.assertTrue(self.bridge.report.wait(4))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.bridge.sent[0][0], "report-" + key)

    def test_revoked_or_expired_owner_is_not_shown_as_connected(self):
        with mock.patch.object(online, "BASE", self.root), closing(sqlite3.connect(self.db)) as c:
            c.execute("CREATE TABLE oauth_grants (grant_id, scopes, refresh_expires_at)")
            (self.root / "owner.grant").write_text(online.fingerprint("g"))
            self.assertFalse(online.owner_active(self.db))
            c.execute("INSERT INTO oauth_grants VALUES (?,?,?)", ("g", '["codex:delegate"]', time.time()+30))
            c.commit()
            self.assertTrue(online.owner_active(self.db))
            c.execute("UPDATE oauth_grants SET refresh_expires_at=0")
            c.commit()
            self.assertFalse(online.owner_active(self.db))

    def test_store_update_finds_desktop_codex_when_versioned_path_disappears(self):
        current = self.root / "new" / "app" / "resources" / "codex.exe"
        current.parent.mkdir(parents=True)
        current.touch()
        old = self.root / "previous" / "app" / "resources" / "codex.exe"

        def lookup(command, **kwargs):
            self.assertIn("Get-AppxPackage -Name OpenAI.Codex ", command[-1])
            self.assertIn("PublisherId -eq '2p2nqsd0c76g0'", command[-1])
            return str(self.root / "new") + "\n"

        with mock.patch.dict(os.environ, {"SystemRoot": str(self.root)}), \
                mock.patch.object(online.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                mock.patch.object(online.subprocess, "check_output", side_effect=lookup) as query:
            self.assertEqual(online.codex_path(current), current)
            query.assert_not_called()
            self.assertEqual(online.codex_path(old), current)
            query.return_value = ""
            query.side_effect = None
            with self.assertRaisesRegex(RuntimeError, "Codex CLI unavailable"):
                online.codex_path(old)

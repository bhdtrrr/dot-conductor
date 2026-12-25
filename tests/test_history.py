from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from conductor.engine import Engine
from conductor.history import read_index
from conductor import orchestrator as o
from tests.test_online import Bridge
from tests.test_probe import Endpoint, ThreadingHTTPServer


def fixture(home, work):
    thread = str(uuid4())
    folder = home / "sessions" / "2026" / "12" / "24"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-test-{thread}_{uuid4()}.jsonl"
    path.write_text("PRIVATE TRANSCRIPT")
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS threads(id PRIMARY KEY, rollout_path, cwd, title, name,
                   updated_at, model_provider, source, archived, thread_source, attached_thread_parent_id)""")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (thread, str(path), str(work), "private prompt", "private title", 1734900000,
                    "openai", "vscode", 0, "user", None))
    return thread


class LocalHistory(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.tid = fixture(self.home, self.root)
        self.runs = []

    def open(self, owner="owner"):
        def runner(goal, emit, cancel, **options):
            self.runs.append(options)
            emit("thread", options["session"].thread)
            return "checked"
        return Engine(self.root / "online.db", mode="live", bridge=Bridge(), runner=runner,
                      workspace=str(self.root), delegation=True, owner_binding=owner)

    def grant(self, engine):
        item = engine.history(dict(action="list"))["items"][0]
        return dict(item, action="share", alias="public label", confirm="share", profile_id="account",
                    revision=engine.profiles.revision, permission=engine.permission)

    def update(self, **changes):
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET " + ",".join(k+"=?" for k in changes), tuple(changes.values()))

    def test_direct_from_history_before_any_delegation_stays_local(self):
        with closing(self.open()) as e:
            sid = e.history(self.grant(e))["session_id"]
            local, = e.history(dict(action="list"))["items"]
            key = local["session_key"]
            public = e.sessions()
            self.assertNotIn("session_key", str(public))
            view = e.state(session_key=key)
            self.assertEqual(view["session_tasks"], [])
            self.assertTrue(view["unstarted_session"]["resumable"])
            self.assertEqual(view["unstarted_session"]["session_title"], "public label")
            data = dict(id=uuid4().hex, parent="", text="only in local history", session_key=key,
                        permission=e.permission, revision=e.profiles.revision)
            for invalid in [self.tid, sid, "invalid:s:" + sid, key + "-other"]:
                with self.assertRaises(ValueError):
                    e.direct_chat(data | dict(session_key=invalid))
            e.pause_delegation(True)
            receipt = e.direct_chat(data)
            self.assertTrue(e.direct_chat(data)["duplicate"])
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: not e.cancels, timeout=4))
            with self.assertRaises(ValueError):
                e.direct_chat(data | dict(id=uuid4().hex))
            self.assertEqual(self.runs[0]["session"].thread, self.tid)
            self.assertFalse(e.bridge.sent)
            self.assertEqual(e.sessions(), public)
            view = e.state(session_key=key)
            self.assertFalse(view["messages"])
            self.assertIsNone(view["unstarted_session"])
            self.assertEqual(view["session_tasks"][0]["id"], receipt["id"])
            e.pause_delegation(False)
            result = e.delegate("remote", "native-after-local", session_id=sid)
            self.assertEqual(result["codex_mode"], "orchestrated")
            e.pool.shutdown(wait=True)
            self.assertEqual(self.runs[-1]["session"].thread, self.tid)
            self.assertNotIn(data["text"], str(e.sessions()))

    def test_direct_chat_uses_granted_native_thread_without_exposing_the_exchange(self):
        with closing(self.open()) as e:
            sid = e.history(self.grant(e))["session_id"]
            initial = e.delegate("original", "first-task", session_id=sid)
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: not e.cancels, timeout=3))
            public = e.sessions()
            data = dict(id=uuid4().hex, session_key=e.state()["tasks"][0]["session_key"],
                        parent=initial["task_id"], text="local-only", revision=e.profiles.revision,
                        permission=e.permission)
            key = e.direct_chat(data)["id"]
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: not e.cancels, timeout=3))
            self.assertEqual(e.sessions(), public)
            self.assertEqual(self.runs[-1]["session"].thread, self.tid)
            self.assertTrue(self.runs[-1]["direct"] and self.runs[-1]["repo_only"])
            self.assertEqual(self.runs[-1]["workspace"], str(self.root))
            follow = data | dict(id=uuid4().hex, parent=key)
            self.update(archived=1)
            with self.assertRaises(ValueError):
                e.direct_chat(follow)
            self.update(archived=0)
            e.history(dict(action="revoke", session_id=sid))
            with self.assertRaises(ValueError):
                e.direct_chat(follow)
            self.assertEqual(len(self.runs), 2)

    def test_sidebar_native_first_message_is_local_only_and_cached_until_revocation(self):
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
            db.execute("ALTER TABLE threads ADD COLUMN first_user_message TEXT")
            db.execute("UPDATE threads SET first_user_message='Private first request'")
        with closing(self.open()) as e:
            sid = e.history(self.grant(e))["session_id"]
            self.assertNotIn("Private first request", str(e.history(dict(action="list"))))
            e.delegate("first delegated request", "test-original", session_id=sid)
            e.pool.shutdown(wait=True)
            row, = e.state()["tasks"]
            self.assertEqual(row["session_default_title"], "Private first request")
            key = row["session_key"]
            with mock.patch("conductor.engine.first_messages", side_effect=AssertionError("index reread")):
                self.assertEqual(e.state(session_key=key)["session_tasks"][0]["session_title"],
                                 "Private first request")
                renamed = e.set_session_title(dict(session_key=key, title="Desktop only"))
                self.assertEqual(renamed["session_title"], "Desktop only")
                self.assertEqual(e.state()["tasks"][0]["session_title"], "Desktop only")
                self.assertEqual(e.set_session_title(dict(session_key=key, title=""))["session_title"],
                                 "Private first request")
            self.assertEqual(e.sessions()["sessions"][0]["title"], "public label")
            for text in ("Private first request", "Desktop only"):
                self.assertNotIn(text, str(e.sessions()))
                self.assertNotIn(text, str(e.bridge.sent))
            e.history(dict(action="revoke", session_id=sid))
            self.assertEqual(e.state()["tasks"][0]["session_title"], "first delegated request")

    def test_sidebar_without_native_first_message_falls_back_to_initial_delegation(self):
        with closing(self.open()) as e:
            sid = e.history(self.grant(e))["session_id"]
            e.delegate("delegated here", "test-fallback", session_id=sid)
            e.pool.shutdown(wait=True)
            row, = e.state()["tasks"]
            self.assertEqual(row["session_title"], "delegated here")
            self.assertNotIn("private title", str(row))
            self.assertNotIn("PRIVATE TRANSCRIPT", str(row))

    def batch(self, e):
        rows = e.history({"action":"list"})["items"]
        items = [dict(thread=r["thread"], updated=r["updated"], workspace=r["workspace"],
                      provider=r["provider"], alias=f"公开名称 {i}", profile_id="account")
                 for i, r in enumerate(rows)]
        return dict(action="share_many", confirm="share_many", items=items,
                    permission=e.permission, revision=e.profiles.revision)

    def test_batch_grants_only_explicit_selection_and_can_revoke_one(self):
        for _ in range(2):
            fixture(self.home, self.root)
        with closing(self.open()) as e:
            batch = self.batch(e)
            other = batch["items"].pop()
            with mock.patch("conductor.engine.read_index", wraps=read_index) as index:
                self.assertEqual(e.history(batch), {"count": 2})
                index.assert_called_once_with([i["thread"] for i in batch["items"]])
            shared = e.sessions()["sessions"]
            self.assertEqual({r["title"] for r in shared}, {"公开名称 0", "公开名称 1"})
            self.assertEqual(len({r["session_id"] for r in shared}), 2)
            for value in ("private", str(self.root), *(i["thread"] for i in batch["items"])):
                self.assertNotIn(value, str(shared))
            self.assertFalse(self.runs)
            self.assertFalse(e.bridge.sent)
            with self.assertRaises(ValueError):
                e.history(batch | {"items": [other, batch["items"][0]]})
            self.assertEqual(len(e.sessions()["sessions"]), 2)
            e.history(dict(action="revoke", session_id=shared[0]["session_id"]))
            self.assertEqual(e.sessions()["sessions"], shared[1:])

    def test_batch_rejection_rolls_back_first_grant(self):
        fixture(self.home, self.root)
        with closing(self.open()) as e:
            batch = self.batch(e)
            first, second = batch["items"]
            for change in (dict(confirm="share"), dict(revision="old"), dict(permission="full"),
                           dict(items=[]), dict(items=[first, first]), dict(items=[first, "all"])):
                with self.assertRaises(ValueError):
                    e.history(batch | change)
            for invalid in (dict(alias=" "), dict(alias="a"*81), dict(updated="stale"),
                            dict(provider="other"), dict(workspace="changed"), dict(profile_id="hidden")):
                with self.assertRaisesRegex(ValueError, "第 2 项"):
                    e.history(batch | dict(items=[first, second | invalid]))
                self.assertFalse(e.sessions()["sessions"])
            with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db, db:
                db.execute("UPDATE threads SET archived=1 WHERE id=?", (second["thread"],))
            with self.assertRaisesRegex(ValueError, "归档"):
                e.history(batch)
            self.assertFalse(e.sessions()["sessions"])
            self.assertFalse(e.db.execute("SELECT 1 FROM shared_history").fetchone())

    def test_opt_in_and_revoke_on_same_native_thread(self):
        with closing(self.open()) as e:
            self.assertEqual(e.sessions()["sessions"], [])
            proposal = self.grant(e)
            self.assertEqual(proposal["title"], "private title")
            self.assertNotIn("private", str(e.state()))
            self.assertEqual(e.sessions()["sessions"], [])
            for invalid in (dict(confirm=""), dict(profile_id=""), dict(alias=""), dict(permission="full"),
                            dict(workspace="untrusted"), dict(updated="wrong"), dict(revision="stale")):
                with self.assertRaises(ValueError):
                    e.history(proposal | invalid)
            sid = e.history(proposal)["session_id"]
            with self.assertRaises(ValueError):
                e.history(proposal)
            with self.assertRaises(ValueError):
                e.delegate("bad", "no-raw-id", session_id=self.tid)
            item, = e.sessions()["sessions"]
            self.assertTrue(item["resumable"])
            self.assertEqual(item["title"], "public label")
            for text in ("private", self.tid, str(self.root), "openai"):
                self.assertNotIn(text, str(item))
        with closing(self.open("other")) as e:
            self.assertFalse(e.sessions()["sessions"])
            with self.assertRaises(ValueError):
                e.delegate("bad", "other-owner", session_id=sid)
        with closing(self.open()) as e:
            first = e.delegate("one", "history-1", session_id=sid)
            e.pool.shutdown(wait=True)
            self.assertEqual(self.runs[0]["session"].thread, self.tid)
            self.assertEqual(self.runs[0]["session"].native_provider, "openai")
            self.assertEqual(e.sessions()["sessions"][0]["task_id"], first["task_id"])
            self.assertNotIn(self.tid, json.dumps(e.sessions()))
        with closing(self.open()) as e:
            e.submit("next", goal=True, session_id=sid)
            self.assertFalse(e.sessions()["sessions"][0]["resumable"])
            with self.assertRaises(ValueError):
                e.delegate("overlap", "history-2", session_id=sid)
            e.history(dict(action="revoke", session_id=sid))
            self.assertFalse(e.sessions()["sessions"])
            self.assertEqual(e.state()["tasks"][0]["status"], "cancelled")
            self.assertFalse(any(t["resumable"] for t in e.state()["tasks"]))
            new = e.history(self.grant(e))["session_id"]
            self.assertNotEqual(sid, new)
            with self.assertRaises(ValueError):
                e.delegate("revoked", "history-3", session_id=sid)

    def test_exclusions_and_removed_index(self):
        for field, value, original in (("archived", 1, 0), ("source", "subagent", "vscode"),
                                       ("attached_thread_parent_id", "child", None),
                                       ("thread_source", "automation", "user")):
            self.update(**{field: value})
            self.assertFalse(read_index())
            self.update(**{field: original})
        with closing(self.open()) as e:
            sid = e.history(self.grant(e))["session_id"]
            self.update(rollout_path=str(self.root / "other.jsonl"))
            self.assertFalse(e.sessions()["sessions"])
            self.assertTrue(e.history(dict(action="list"))["items"][0]["reason"])
            with self.assertRaises(ValueError):
                e.delegate("bad", "wrong-file", session_id=sid)
            self.update(archived=1)
            e.history(dict(action="revoke", session_id=sid))
            self.assertFalse(e.sessions()["sessions"])
            self.assertFalse(self.runs)

    def test_cross_project_requires_full_and_pins_exact_destination(self):
        work = self.root / "elsewhere"
        work.mkdir()
        self.update(cwd=str(work))
        with closing(self.open()) as e:
            with self.assertRaises(ValueError):
                e.history(self.grant(e))
            e.set_permission("full", previous="read", confirm=True)
            sid = e.history(self.grant(e))["session_id"]
            self.update(cwd=str(self.root))
            with self.assertRaises(ValueError):
                e.delegate("bad", "replaced", session_id=sid)
            self.update(cwd=str(work))
            e.delegate("ok", "original", session_id=sid)
            e.pool.shutdown(wait=True)
            self.assertEqual(self.runs[0]["workspace"], str(work))
            e.set_permission("read", previous="full")
            self.assertFalse(e.sessions()["sessions"])
            with self.assertRaises(ValueError):
                e.delegate("bad", "new-permission", session_id=sid)

    def test_channel_mismatch_and_invalid_provider(self):
        self.update(model_provider="OpenAI")
        with closing(self.open()) as e, self.assertRaises(ValueError):
            e.history(self.grant(e))
        self.update(model_provider="x.tools")
        self.assertTrue(read_index()[self.tid]["reason"])
        with self.assertRaisesRegex(RuntimeError, "review"):
            o._verdict('{"passed":true,"result":"OK","review":"","rework":[]}', lambda *_: None)

    @skipUnless(shutil.which("codex"), "requires local Codex")
    def test_real_cli_resumes_indexed_custom_provider_only_in_fake_home(self):
        # A separate fake desktop home, provider ID and model. Never contact a real account.
        work = self.root / "project"
        work.mkdir()
        home = self.root / "fake"
        home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=str(home)))
        self.enterContext(mock.patch.object(o.Profile, "key", return_value="fake-local-only"))
        endpoint = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint))
        endpoint.full, endpoint.requests = False, []
        threading.Thread(target=endpoint.serve_forever, daemon=True).start()
        self.addCleanup(endpoint.shutdown)
        url = f"http://127.0.0.1:{endpoint.server_port}/v1"
        threads = []

        def call(model, prompt, tid=""):
            p = o.Profile("test", "test", "relay", model, "auto", url=url, sealed="fake")
            args = o._command("auto", profile=p, native_provider="OpenAI")
            session = o.Session(home, tid, "OpenAI")
            def emit(stage, text):
                if stage == "thread":
                    threads.append(text)
            o._process(args, prompt, str(work), lambda: None, emit, profile=p, structured=False, session=session)
        call("lab/a", "LOCAL_TEST_PREVIOUS_TURN")
        entry = read_index()[threads[0]]
        self.assertEqual(entry["provider"], "OpenAI")
        self.assertEqual(entry["reason"], "")
        call("lab/b", "LOCAL_TEST_NEW_TURN", threads[0])
        self.assertEqual(threads, [threads[0]] * 2)
        self.assertEqual([r["model"] for _, _, r in endpoint.requests], ["lab/a", "lab/b"])
        self.assertIn("LOCAL_TEST_PREVIOUS_TURN", str(endpoint.requests[-1][2]))
        self.assertTrue(all(auth == "Bearer fake-local-only" for _, auth, _ in endpoint.requests))

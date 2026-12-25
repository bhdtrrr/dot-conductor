"""Only a verified Conductor task can contribute a local Dot handoff."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase, mock
from uuid import uuid4

from conductor import handoffs
from conductor.engine import Engine
from tests.test_online import Bridge


class HandoffTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "home")}))
        self.thread = str(uuid4())
        self.session = uuid4().hex
        self.home = self.root / "codex-sessions"
        self.time = datetime.now(timezone.utc)
        self.goal = "对比一下"
        self.background = "对照第一版和最新的改动。"
        self.details = dict(session=self.session, thread=self.thread, title=self.goal,
                            created=self.time.timestamp(), finished=(self.time+timedelta(seconds=30)).isoformat())
        self.file = self.root / "home" / "sessions" / "2026" / f"rollout-test-{self.thread}.jsonl"
        self.file.parent.mkdir(parents=True)
        self.header = dict(type="session_meta", payload=dict(id=self.thread))

    def message(self, *, goal=None, background=None, role="user", when=None, readonly=False):
        payload = handoffs.goal_with_context(goal or self.goal, background or self.background)
        if readonly:
            payload = "这是已授权的 Dot 远程只读委派。目标是以下 JSON 中的 user_goal。\n" + json.dumps(
                dict(user_goal=payload), ensure_ascii=False)
        text = "你是这项委派的 Codex 主 Agent，…\n委派内容如下。\n" + payload
        return dict(type="response_item", timestamp=(when or self.time).isoformat(),
                    payload=dict(type="message", role=role, content=[dict(type="input_text", text=text)]))

    def write(self, *events):
        self.file.write_text("".join(json.dumps(i, ensure_ascii=False)+"\n" for i in events), encoding="utf8")

    def test_only_match_exact_thread_time_goal_and_role(self):
        for readonly in (True, False):
            self.write(self.header, self.message(role="assistant", background="unrelated"),
                       self.message(goal="different"), self.message(when=self.time-timedelta(seconds=1)),
                       self.message(when=self.time+timedelta(seconds=31)), self.message(readonly=readonly))
            self.assertEqual(handoffs.recover(self.home, self.details), self.background)
        self.write(self.header, self.message(), self.message(background="ambiguous"))
        self.assertIsNone(handoffs.recover(self.home, self.details))
        self.write(dict(type="session_meta", payload=dict(id=str(uuid4()))), self.message())
        self.assertIsNone(handoffs.recover(self.home, self.details))
        self.write(self.header, self.message())
        self.assertIsNone(handoffs.recover(self.home, self.details | {"thread": "*"}))
        self.file.write_bytes(b"not a rollout")
        self.assertIsNone(handoffs.recover(self.home, self.details))

    def test_historical_background_restored_lazily_and_retained(self):
        def run(goal, emit, cancel, **options):
            emit("thread", self.thread)
            self.write(self.header, self.message(when=self.time - timedelta(seconds=1)))
            return "ok"
        with closing(Engine(self.root / "db", mode="live", workspace=str(self.root), delegation=True,
                            bridge=Bridge(), runner=run)) as e:
            result = e.delegate(self.goal, "historical", context=self.background)
            e.pool.shutdown(wait=True)
            task = result["task_id"]
            key = e.state()["tasks"][0]["session_key"]
            request = dict(task=task, session_key=key)
            with e.tx():
                e.db.execute("UPDATE delegations SET created=? WHERE task=?", (self.time.timestamp()-2, task))
                e.db.execute("DELETE FROM dot_handoffs WHERE task=?", (task,))
            with mock.patch.object(handoffs, "recover", side_effect=AssertionError("eager read")):
                self.assertEqual(e.state(session_key=key)["session_tasks"][0]["handoff"]["background"], "history")
            self.assertEqual(e.handoff(request), dict(context=self.background, recovered=True))
            self.file.unlink()
            self.assertEqual(e.handoff(request), dict(context=self.background, recovered=True))
            poll = e.state(session_key=key)
            self.assertEqual(poll["session_tasks"][0]["handoff"]["background"], "recovered")
            self.assertNotIn(self.background, str(poll))
            with e.tx():
                data = e.db.execute("SELECT body FROM dot_handoffs WHERE task=?", (task,)).fetchone()[0]
                if os.name == "nt":
                    self.assertNotIn(self.background.encode(), data)
                e.db.execute("DELETE FROM dot_handoffs WHERE task=?", (task,))
            self.assertEqual(e.handoff(request), dict(context=None, recovered=False))

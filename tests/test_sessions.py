from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from conductor.engine import Engine
from conductor import orchestrator as o
from tests.test_online import Bridge
from tests.test_probe import Endpoint, ThreadingHTTPServer


class Sessions(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.calls = []
        self.thread = str(uuid4())

    def open(self, binding="owner"):
        def run(goal, emit, cancel, **kw):
            self.calls.append((goal, kw["session"].thread))
            emit("thread", self.thread)
            return "checked"
        return Engine(self.root / "online.db", mode="live", bridge=Bridge(), runner=run,
                      workspace=str(self.root), delegation=True, owner_binding=binding)

    def request(self, e, goal="goal", **kw):
        key = e.submit(goal, goal=True, **kw)
        request = "request-launch-" + key
        for _ in range(150):
            with e.lock:
                if e.db.execute("SELECT 1 FROM pending WHERE request=?", (request,)).fetchone():
                    return key, request
            time.sleep(.02)
        self.fail("missing launch request")

    def ask(self, e, text="How is the project?", **kw):
        key = e.ask(text, expected_permission=e.permission, expected_revision=e.profiles.revision, **kw)
        for _ in range(150):
            if e.state()["remote"]["waiting"].get(key):
                return key, "request-ask-" + key
            time.sleep(.02)
        self.fail("missing inquiry")

    def direct_target(self, e, text="private follow-up"):
        with e.changed:
            self.assertTrue(e.changed.wait_for(lambda: not e.cancels, timeout=4))
            task = e.state()["tasks"][0]
            return dict(id=uuid4().hex, text=text, session_key=task["session_key"], parent=task["id"],
                        revision=e.profiles.revision, permission=e.permission)

    def test_local_chat_is_idempotent_and_keeps_dot_history_and_mode(self):
        from conductor.progress import get_agent_progress, list_active_agents
        with closing(self.open()) as e:
            first = e.delegate("start", "direct-initial")
            data = self.direct_target(e)
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: e.db.execute(
                    "SELECT 1 FROM pending WHERE kind='report'").fetchone(), timeout=4))
            e._receive(dict(id="delivered", request_id="request-report-" + first["task_id"],
                            kind="reply", text="reported"))
            history, public = e.state()["messages"], e.sessions()
            with ThreadPoolExecutor(3) as pool:
                receipts = list(pool.map(e.direct_chat, [data]*3))
            self.assertEqual(sum(not r["duplicate"] for r in receipts), 1)
            key = receipts[0]["id"]
            target = self.direct_target(e, "another follow-up")
            self.assertEqual(target["parent"], key)
            self.assertTrue(e.direct_chat(data)["duplicate"])
            for replacement in (dict(id=uuid4().hex), dict(text="changed"), dict(parent=key)):
                with self.assertRaises(ValueError):
                    e.direct_chat(data | replacement)
            self.assertEqual(e.sessions(), public)
            self.assertEqual(list_active_agents(e)["agents"], [])
            with self.assertRaises(ValueError):
                get_agent_progress(e, key)
            self.assertEqual(e.state()["messages"], history)
            self.assertEqual(len(e.bridge.sent), 1)
            self.assertNotIn("private follow-up", str(e.bridge.sent))
            turn, original = e.state(session_key=data["session_key"])["session_tasks"]
            self.assertTrue(turn["direct"] and not original["direct"])
            self.assertEqual((turn["status"], turn["outcome"], turn["codex_mode"], turn["result"]),
                             ("done", "answered", "standard", "checked"))
            self.assertEqual(self.calls, [("start", ""), ("private follow-up", self.thread)])
        with closing(self.open("other-owner")) as e:
            with self.assertRaises(ValueError):
                e.direct_chat(target)
        with closing(self.open()) as e:
            self.assertTrue(e.direct_chat(data)["duplicate"])
            e.direct_chat(target)
            self.direct_target(e)
            self.assertEqual(e.state()["messages"], history)
            self.assertEqual(e.sessions(), public)
            self.assertFalse(e.bridge.sent)
            resume = e.delegate("continue", "next-turn", session_id=first["session_id"])
            self.assertEqual(resume["codex_mode"], "orchestrated")
            self.direct_target(e)
            self.assertEqual(self.calls[-2:], [("another follow-up", self.thread), ("continue", self.thread)])

    def test_direct_refuses_stale_or_busy_and_never_forwards_failures(self):
        from conductor.progress import list_active_agents
        with closing(self.open()) as e:
            first = e.delegate("start", "direct-initial")
            data = self.direct_target(e)
            for replacement in (dict(id="bad"), dict(text=" "), dict(text="x"*262145), dict(session_key=""),
                                dict(parent=self.thread), dict(permission="full"), dict(revision="stale"),
                                dict(thread=self.thread)):
                with self.assertRaises(ValueError):
                    e.direct_chat(data | replacement)
            e.set_permission("workspace", previous="read")
            with self.assertRaises(ValueError):
                e.direct_chat(data | dict(permission="workspace"))
            e.set_permission("read", previous="workspace")
            entered, release = threading.Event(), threading.Event()
            def slow(goal, emit, cancel, **options):
                entered.set()
                release.wait(4)
                return "late answer"
            e.runner = slow
            key = e.direct_chat(data)["id"]
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(list_active_agents(e)["agents"])
                self.assertFalse(e.sessions()["sessions"][0]["resumable"])
                with self.assertRaises(ValueError):
                    e.delegate("race", "race-turn", session_id=first["session_id"])
                follow = data | dict(id=uuid4().hex, parent=key)
                with self.assertRaises(ValueError):
                    e.direct_chat(follow)
                e.cancel(key)
                with self.assertRaises(ValueError):
                    e.direct_chat(follow)
            finally:
                release.set()
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: not e.executing, timeout=3))
            e.runner = mock.Mock(side_effect=o.ExecutionError("specific failure"))
            e.direct_chat(follow)
            self.direct_target(e)
            failed, cancelled, _ = e.state()["tasks"]
            self.assertEqual((failed["status"], failed["result"]), ("failed", "specific failure"))
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertNotIn("dot", cancelled["result"].lower())
            self.assertNotIn("specific failure", str(e.state()["messages"]))
            self.assertNotIn("specific failure", str(e.bridge.sent))
            self.assertFalse(e.db.execute("""SELECT 1 FROM direct_turns d WHERE EXISTS
                (SELECT 1 FROM delivery_queue q WHERE d.task=q.task)
                OR EXISTS (SELECT 1 FROM pending p WHERE d.task=p.task)""").fetchone())

    def test_standard_start_resume_and_explicit_mode_switch(self):
        with closing(self.open()) as e:
            key, rid = self.ask(e, "check")
            self.assertIn("codex_mode=standard", e.bridge.sent[0][1])
            with self.assertRaises(ValueError):
                e.start_request(rid, codex_mode="bogus")
            result = e.start_request(rid, codex_mode="standard", acknowledgement="checking")
            self.assertEqual(result["codex_mode"], "standard")
            self.assertTrue(e.start_request(rid)["duplicate"])
            with self.assertRaises(ValueError):
                e.start_request(rid, codex_mode="orchestrated")
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: e.db.execute(
                    "SELECT 1 FROM pending WHERE kind='report'").fetchone(), timeout=4))
            task, = e.state()["tasks"]
            self.assertEqual((task["codex_mode"], task["outcome"]), ("standard", "answered"))
            self.assertEqual(e.state()["messages"][-1]["outcome"], "answered")
            self.assertEqual(e.sessions()["sessions"][0]["codex_mode"], "standard")
            prompt = e.bridge.sent[-1][1]
            self.assertIn("checked", prompt)
            self.assertNotIn("passed=true", prompt)
            self.assertNotIn("返工记录", prompt)
            self.assertNotIn("验收通过", prompt)
            e._receive(dict(id="reply", request_id="request-report-" + key, kind="reply", text="answer"))
            self.assertEqual(e.state()["tasks"][0]["status"], "done")
        with closing(self.open()) as e:
            resume = e.delegate("continue", "second-turn", session_id=key)
            self.assertEqual(resume["codex_mode"], "standard")
            e.pool.shutdown(wait=True)
            self.assertEqual(self.calls[-1][1], self.thread)
        with closing(self.open()) as e:
            result = e.delegate("verify", "third-turn", session_id=key, codex_mode="orchestrated")
            self.assertEqual(result["codex_mode"], "orchestrated")
            with self.assertRaises(ValueError):
                e.delegate("verify", "third-turn", session_id=key, codex_mode="standard")
            e.pool.shutdown(wait=True)
            self.assertEqual([t["codex_mode"] for t in e.state()["tasks"]],
                             ["orchestrated", "standard", "standard"])
            self.assertEqual(self.calls[-1][1], self.thread)
            self.assertEqual(len(self.calls), 3)

    def test_direct_standard_access_checks_and_idempotency(self):
        with closing(self.open()) as e:
            for bad in ("", "open", 1):
                with self.assertRaises(ValueError):
                    e.delegate("x", "bad-choice", codex_mode=bad)
            e.pause_delegation(True)
            with self.assertRaises(ValueError):
                e.delegate("x", "not-allowed", codex_mode="standard")
            e.pause_delegation(False)
            first = e.delegate("check", "one-attempt", codex_mode="standard")
            same = e.delegate("check", "one-attempt")
            self.assertEqual((same["task_id"], same["codex_mode"]), (first["task_id"], "standard"))
            self.assertEqual(e.delegate("verify", "other-attempt")["codex_mode"], "orchestrated")
            e.pool.shutdown(wait=True)
            self.assertEqual(len(self.calls), 2)

    def test_sidebar_uses_original_goal_and_all_turns_across_recent_window(self):
        with closing(self.open()) as e:
            initial = e.delegate("original\n  question", "test-initial")
            e.pool.shutdown(wait=True)
            first, = e.state()["tasks"]
            self.assertEqual(first["session_title"], "original question")
            key = first["session_key"]
            self.assertEqual(first["session_count"], 1)
            self.assertEqual(first["session_custom_title"], "")
            e.set_session_title(dict(session_key=key, title="local name"))
            with e.tx():
                for i in range(70):
                    task = uuid4().hex
                    e.db.execute("INSERT INTO tasks(id,title,status) VALUES (?,?,'done')", (task, str(i)))
                    e.db.execute("""INSERT INTO agent_turns(task,session,scope,config,thread)
                                  VALUES (?,?,?,'test',?)""", (task, initial["session_id"],
                                  e.permission_key, self.thread))
                    e._event(task, "review", "checked")
            state = e.state(session_key=key)
            self.assertEqual(len(state["tasks"]), 61)  # initial report is still pending
            self.assertEqual(len(state["session_tasks"]), 71)
            self.assertEqual(state["session_tasks"][0]["title"], "69")
            self.assertEqual(state["session_tasks"][0]["events"][0]["text"], "checked")
            self.assertEqual(state["session_tasks"][-1]["id"], first["id"])
            for row in state["session_tasks"]:
                self.assertEqual(row["session_key"], key)
                self.assertEqual(row["session_count"], 71)
                self.assertEqual(row["session_default_title"], "original question")
                self.assertEqual(row["session_title"], "local name")
            self.assertNotIn("local name", str(e.sessions()))
            self.assertNotIn("local name", str(e.bridge.sent))
            with e.tx():
                e.db.execute("UPDATE tasks SET status='done'")
            reset = e.set_session_title(dict(session_key=key, title=""))
            self.assertEqual(reset["session_title"], "original question")
            self.assertEqual(len(e.state()["tasks"]), 60)
            self.assertEqual(e.state()["tasks"][0]["session_title"], "original question")
            e.set_session_title(dict(session_key=key, title="another local name"))
        with closing(self.open("another-owner")) as e:
            self.assertEqual(e.state(session_key=key)["session_tasks"], [])
            self.assertNotIn("another local name", str(e.state()))
            with self.assertRaises(ValueError):
                e.set_session_title(dict(session_key=key, title="different owner"))
        with closing(self.open()) as e:
            self.assertEqual(e.state(session_key=key)["session_tasks"][0]["session_title"], "another local name")

    def test_dot_can_answer_or_clarify_without_a_task(self):
        with closing(self.open()) as e:
            key, req = self.ask(e)
            self.assertFalse(e.state()["tasks"])
            self.assertEqual(e.state()["messages"][-1]["id"], key)
            self.assertTrue(e.bridge.sent[0][1].startswith("[Conductor 消息]\n"))
            envelope = json.loads(e.bridge.sent[0][1].split("\n", 1)[1])
            self.assertEqual(envelope["message"], "How is the project?")
            self.assertIn("优先", envelope["routing"])
            self.assertIn("reply_to_app", envelope["routing"])
            self.assertIn("acknowledgement", envelope["routing"])
            with self.assertRaises(ValueError):
                e.start_request(req, reply_open=False)
            e._receive(dict(id="progress", request_id=req, kind="progress", text="checking"))
            self.assertIn(key, e.state()["remote"]["waiting"])
            e._receive(dict(id="clarify", request_id=req, kind="reply", text="which project?"))
            self.assertFalse(e.state()["remote"]["waiting"])
            self.assertEqual(e.state()["messages"][-1]["text"], "which project?")
            with self.assertRaises(ValueError):
                e.start_request(req)
            self.assertFalse(self.calls)
            self.assertFalse(e.state()["tasks"])

    def test_receipt_and_response_timings_stay_with_their_request(self):
        with closing(self.open()) as e:
            first, a = self.ask(e)
            second, b = self.ask(e)
            sent = e.state()["remote"]["waiting"][second]
            e.note_receipt(b, sent + .4)
            e.note_receipt(b, sent + .9)
            state = e.state()["remote"]
            self.assertEqual(state["accepted"], [second])
            self.assertEqual(set(state["waiting"]), {first, second})
            self.assertNotIn("last_response", state)
            e._receive(dict(id="progress", request_id=b, kind="progress", text="checking"))
            self.assertNotIn("last_response", e.state()["remote"])
            with mock.patch("conductor.engine.time.time", return_value=sent + 1.6):
                e._receive(dict(id="end", request_id=b, kind="reply", text="ok"))
            state = e.state()["remote"]
            self.assertEqual(state["last_response"], dict(action="reply", receipt_ms=400, response_ms=1200))
            self.assertFalse(state["accepted"])
            self.assertEqual(list(state["waiting"]), [first])
            e.note_receipt(a, time.time())
            e.start_request(a)
            self.assertEqual(e.state()["remote"]["last_response"]["action"], "start")
            self.assertFalse(e.state()["remote"]["waiting"])

    def test_desktop_handoff_is_local_scoped_and_idempotent(self):
        context = "实际交给 Codex 的背景\n<img src=x>\n**仅本机**"
        with closing(self.open()) as e:
            key, req = self.ask(e, "我的原话")
            e.start_request(req, context, acknowledgement="已接单")
            self.assertTrue(e.start_request(req, "replacement")["duplicate"])
            target = self.direct_target(e)
            request = dict(task=key, session_key=target["session_key"])
            state = e.state(session_key=target["session_key"])
            first, = state["session_tasks"]
            self.assertEqual(first["title"], "我的原话")
            self.assertEqual(first["handoff"], dict(origin="desktop", background="saved"))
            self.assertEqual(e.handoff(request), dict(context=context, recovered=False))
            self.assertIn(context, json.loads(self.calls[0][0].split("\n", 1)[1])["dot_context"])
            self.assertNotIn("实际交给", str((state, e.sessions(), e.bridge.sent)))
            self.assertNotIn("replacement", str(e.handoff(request)))
        with closing(self.open("other")) as e:
            with self.assertRaises(ValueError):
                e.handoff(request)
        with closing(self.open()) as e:
            self.assertEqual(e.handoff(request)["context"], context)
            second = e.delegate("Dot 的目标", "dm-no-context")
            req = dict(task=second["task_id"], session_key=self.direct_target(e)["session_key"])
            self.assertEqual(e.handoff(req), dict(context="", recovered=False))
            with self.assertRaises(ValueError):
                e.handoff(req | dict(task=key))

    def test_acceptance_precedes_execution_and_delivery_and_is_not_a_prompt(self):
        with closing(self.open()) as e:
            key, req = self.ask(e, "compare")
            started, release = threading.Event(), threading.Event()
            runner = e.runner
            def blocked(*args, **kwargs):
                started.set()
                if not release.wait(5):
                    raise RuntimeError("timeout")
                return runner(*args, **kwargs)
            e.runner = blocked
            ack = "已交给 Codex 对比，我会核对差异。" + "附注" * 150
            try:
                with ThreadPoolExecutor(4) as pool:
                    results = list(pool.map(lambda _: e.start_request(
                        req, "private instructions", acknowledgement=ack), range(5)))
                self.assertEqual(sum(not r["duplicate"] for r in results), 1)
                self.assertTrue(started.wait(3))
                e._receive(dict(id="stale", request_id=req, kind="reply", text="duplicate"))
                state = e.state()
                self.assertEqual(state["tasks"][0]["status"], "running")
                self.assertFalse(state["remote"]["waiting"])
                self.assertEqual([(m["role"], m["kind"], m["text"]) for m in state["messages"]],
                                 [("user", "chat", "compare"), ("dot", "acknowledgement", ack)])
                self.assertEqual(len(e.bridge.sent), 1)
            finally:
                release.set()
            e.pool.shutdown(wait=True)
            self.assertIn("private instructions", self.calls[0][0])
            self.assertNotIn(ack, self.calls[0][0])
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: e.db.execute(
                    "SELECT 1 FROM pending WHERE task=? AND kind='report'", (key,)).fetchone(), 5))
            e._receive(dict(id="final", request_id="request-report-"+key, kind="reply", text="checked"))
            self.assertEqual(e.state()["tasks"][0]["status"], "done")
            self.assertEqual(len(e.bridge.sent), 2)
        with closing(self.open()) as e:
            self.assertTrue(e.start_request(req, acknowledgement="second")["duplicate"])
            self.assertEqual([(m["kind"],m["text"]) for m in e.message_page()["messages"] if m["role"]=="dot"],
                             [("acknowledgement", ack), ("report", "checked")])

    def test_rejected_launch_does_not_confirm_or_consume_request(self):
        with closing(self.open()) as e:
            key, req = self.ask(e)
            for bad in [None, "a" * 2049, "bad\x00", "\ud800"]:
                with self.assertRaises(ValueError):
                    e.start_request(req, acknowledgement=bad)
            with self.assertRaises(ValueError):
                e.start_request(req, session_id="missing", acknowledgement="invalid session")
            with mock.patch.object(e.pool, "submit", side_effect=RuntimeError("offline")):
                with self.assertRaisesRegex(ValueError, "无法接单"):
                    e.start_request(req, acknowledgement="false success")
                with self.assertRaisesRegex(ValueError, "无法接单"):
                    e.delegate("direct", "test-rejection", acknowledgement="false success")
            self.assertTrue(e.awaiting_decision(req))
            self.assertEqual([m["id"] for m in e.state()["messages"]], [key])
            self.assertFalse(e.state()["tasks"])
            self.assertFalse(e.cancels)
            self.assertFalse(e.assigned)
            e._receive(dict(id="rejection", request_id=req, kind="reply", text="未启动"))
            self.assertEqual(e.state()["messages"][-1]["text"], "未启动")
            self.assertFalse(self.calls)

    def test_private_dm_confirmation_and_old_tool_fallback(self):
        with closing(self.open()) as e:
            first = e.delegate("inspect", "dm-acknowledge", context="internal", acknowledgement="我会核对配置。")
            self.assertTrue(e.delegate("inspect", "dm-acknowledge", acknowledgement="other")["duplicate"])
            with e.changed:
                self.assertTrue(e.changed.wait_for(lambda: bool(self.calls) and
                    e.state()["tasks"][0]["status"] == "reporting", 5))
            _, req = self.ask(e, "again", session_id=first["session_id"])
            e.start_request(req, acknowledgement="  ")
            messages = e.message_page()["messages"]
            self.assertEqual([m["text"] for m in messages if m["kind"]=="acknowledgement"], ["我会核对配置。"])
            self.assertTrue(any(m["role"]=="system" and "继续原会话" in m["text"] for m in messages))
            self.assertNotIn("internal", json.dumps(messages))

    def test_automatic_new_work_and_dot_selected_session(self):
        with closing(self.open()) as e:
            first, req = self.ask(e, "remember")
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: e.start_request(req), range(5)))
            self.assertEqual(sum(not r["duplicate"] for r in results), 1)
            e.pool.shutdown(wait=True)
            self.assertFalse(e.state()["remote"]["waiting"])
            self.assertEqual(e.sessions()["sessions"][0]["session_id"], first)
            key, follow = self.ask(e, "check that marker")
        with closing(self.open("another")) as e:
            with self.assertRaises(ValueError):
                e.start_request(follow)
        with closing(self.open()) as e:
            with self.assertRaises(ValueError):
                e.start_request(follow, session_id="missing")
            self.assertEqual(len(e.state()["tasks"]), 1)
            result = e.start_request(follow, "background", session_id=first)
            self.assertEqual((result["task_id"], result["session_id"]), (key, first))
            e.pool.shutdown(wait=True)
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(self.calls[1][1], self.thread)
            self.assertIn('"user_goal": "check that marker"', self.calls[1][0])
            self.assertNotIn("reply_to_app", self.calls[1][0])
            self.assertIn('"dot_context": "background"', self.calls[1][0])
            self.assertNotIn("background", json.dumps(e.state()["messages"]))
            self.assertEqual(e.db.execute("SELECT count(*) FROM messages WHERE kind='goal'").fetchone()[0], 0)
            with self.assertRaises(ValueError):
                e.start_request(follow, session_id="changed")
            with self.assertRaises(ValueError):
                e.start_request("request-report-" + first)

    def test_automatic_pinned_session_and_revocation(self):
        with closing(self.open()) as e:
            first = e.delegate("test", "new-session")["session_id"]
            e.pool.shutdown(wait=True)
        with closing(self.open()) as e:
            _, req = self.ask(e, "continue", session_id=first)
            with self.assertRaises(ValueError):
                e.start_request(req, session_id="another")
            self.assertEqual(e.start_request(req)["session_id"], first)
            e.pool.shutdown(wait=True)
            self.assertEqual(self.calls[-1], ("continue", self.thread))

    def test_closed_or_changed_inquiries_never_launch(self):
        with closing(self.open()) as e:
            key, cancelled = self.ask(e)
            e.cancel(key)
            _, paused = self.ask(e)
            e.pause_delegation(True)
            _, during_pause = self.ask(e)
            envelope = json.loads(e.bridge.sent[-1][1].split("\n", 1)[1])
            self.assertIs(envelope["codex_enabled"], False)
            self.assertIn("已暂停", envelope["routing"])
            e.pause_delegation(False)
            _, expired = self.ask(e)
            with e.tx():
                e.db.execute("UPDATE pending SET sent=0 WHERE request=?", (expired,))
            e._expire()
            for req in (cancelled, paused, during_pause, expired):
                with self.assertRaises(ValueError):
                    e.start_request(req)
            _, stale = self.ask(e)
            e.set_permission("workspace", previous="read")
            with self.assertRaises(ValueError):
                e.start_request(stale)
            _, changed = self.ask(e)
            e.configure_profile(dict(action="expose", id="account", exposed="0", revision=e.profiles.revision))
            with self.assertRaises(ValueError):
                e.start_request(changed)
            self.assertFalse(self.calls)
            self.assertFalse(e.state()["tasks"])

    def test_routing_hint_preserves_large_escaped_messages(self):
        with closing(self.open()) as e:
            text = '"' * 79000
            self.ask(e, text)
            payload = e.bridge.sent[0][1]
            self.assertIn("routing", payload)
            self.assertEqual(json.loads(payload.split("\n", 1)[1])["message"], text)
            self.assertFalse(e.state()["tasks"])

    def test_explicit_launch_and_followup_across_restart(self):
        with closing(self.open()) as e:
            key, req = self.request(e)
            self.assertIn("start_conductor_request", e.bridge.sent[0][1])
            e._receive(dict(id="one",request_id=req,kind="reply",text="start"))
            self.assertFalse(self.calls)
            self.assertFalse(e.sessions()["sessions"])
            with ThreadPoolExecutor(4) as pool:
                calls = list(pool.map(lambda _:e.start_request(req,"background"), range(5)))
            self.assertEqual(sum(not c["duplicate"] for c in calls), 1)
            e.pool.shutdown(wait=True)
            self.assertEqual(len(self.calls),1)
            self.assertIn("background", self.calls[0][0])
            self.assertNotIn("background", json.dumps(e.state()["messages"]))
            self.assertIn('"user_goal": "goal"', self.calls[0][0])
            self.assertEqual(self.calls[0][1], "")
            self.assertTrue(e.sessions()["sessions"][0]["resumable"])
            self.assertNotIn(self.thread, json.dumps([e.sessions(), e.state()]))
        with closing(self.open("another")) as e:
            self.assertFalse(e.sessions()["sessions"])
            with self.assertRaises(ValueError):
                e.delegate("continue", "different", session_id=key)
        with closing(self.open()) as e:
            self.assertTrue(e.start_request(req)["duplicate"])
            with self.assertRaises(ValueError):
                e.delegate("continue", "reject-raw", session_id=self.thread)
            next_id, req2 = self.request(e, "continue", session_id=key)
            with self.assertRaises(ValueError):
                e.delegate("overlap", "reject-overlap", session_id=key)
            done = e.start_request(req2)
            self.assertEqual((done["task_id"],done["session_id"]), (next_id,key))
            e.pool.shutdown(wait=True)
            self.assertEqual(self.calls[1], ("continue", self.thread))
            self.assertEqual(len(e.sessions()["sessions"]), 1)
            self.assertTrue(e.state()["tasks"][0]["resumable"])
            self.assertFalse(e.state()["tasks"][1]["resumable"])
        with closing(self.open()) as e:
            res = e.delegate("direct", "direct-new", session_id=key)
            self.assertEqual(res["session_id"],key)
            e.pool.shutdown(wait=True)
            self.assertEqual(self.calls[2],("direct",self.thread))
            e.set_permission("workspace",previous="read")
            with self.assertRaises(ValueError):
                e.delegate("bad", "no-escalation", session_id=key)
            e.configure_profile(dict(action="expose",id="account",exposed="0",revision=e.profiles.revision))
            self.assertFalse(e.sessions()["sessions"])

    def test_only_live_owner_request_can_launch(self):
        with closing(self.open()) as e:
            key, req = self.request(e)
            chat = e.submit("please launch")
            for fake in ("request-chat-"+chat, key, "", "invalid"):
                with self.assertRaises(ValueError):
                    e.start_request(fake)
            e.pause_delegation(True)
            with self.assertRaises(ValueError):
                e.start_request(req)
            e.pause_delegation(False)
            e.cancel(key)
            with self.assertRaises(ValueError):
                e.start_request(req)
            key, req = self.request(e)
            with e.tx():
                e.db.execute("UPDATE pending SET sent=0 WHERE request=?", (req,))
            with self.assertRaises(ValueError):
                e.start_request(req)
            e._expire()
            self.assertFalse(self.calls)
            self.assertFalse(e.sessions()["sessions"])


@skipUnless(shutil.which("codex"), "requires local Codex")
class RealResume(TestCase):
    def test_loopback_cli_restores_same_thread(self):
        with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(("127.0.0.1",0), Endpoint) as srv:
            srv.full, srv.requests = False, []
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            profile = o.Profile("p","test","relay","lab/model-a","auto",url=f"http://127.0.0.1:{srv.server_port}/v1",
                                sealed="dummy")
            sessions = []
            def emit(stage, text):
                if stage == "thread":
                    sessions.append(text)
            def call(prompt, thread=""):
                args = o._command("auto",profile=profile) + ["--skip-git-repo-check"]
                return o._process(args,prompt,root,lambda:None,emit,profile=profile,structured=False,
                                  session=o.Session(Path(root,"home"), thread))
            try:
                with mock.patch.object(o.Profile,"key",return_value="only-fake"):
                    call("FIRST_SYNTHETIC_TURN")
                    call("SECOND_SYNTHETIC_TURN",sessions[0])
                    with self.assertRaisesRegex(RuntimeError, "不存在"):
                        call("never start",str(uuid4()))
                self.assertEqual(len(sessions), 2)
                self.assertEqual(sessions[0], sessions[1])
                self.assertEqual(len(srv.requests), 2)
                self.assertIn("FIRST_SYNTHETIC_TURN",str(srv.requests[1][2]))
                self.assertIn("SECOND_SYNTHETIC_TURN",str(srv.requests[1][2]))
            finally:
                srv.shutdown()

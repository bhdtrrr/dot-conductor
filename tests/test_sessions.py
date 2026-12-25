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
            ack = "已交给 Codex 对比，我会核对差异。"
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
            for bad in [None, "a" * 241, "bad\x00", "\ud800"]:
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
            text = '"' * 7900
            self.ask(e, text)
            payload = e.bridge.sent[0][1]
            self.assertLessEqual(len(payload), 16000)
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

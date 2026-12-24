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

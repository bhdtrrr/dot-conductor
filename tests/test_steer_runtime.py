"""Run real Codex turns through loopback only, with a disposable Codex home."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import SimpleQueue
import shutil
import sys
import tempfile
import threading
from unittest import TestCase, mock, skipUnless

from conductor import orchestrator as o, steer_runtime as runtime


class Endpoint(BaseHTTPRequestHandler):
    """Hold the first answer while the client steers the same active turn."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv.requests.append((self.path, self.headers.get("Authorization"), req))
        n = len(srv.requests)
        if n > 6:
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(tag, **attrs):
            data = json.dumps(dict(type=tag, **attrs))
            self.wfile.write(f"event: {tag}\ndata: {data}\n\n".encode())

        resp = dict(id=f"resp_{n}", object="response", model=req["model"], created_at=1)
        try:
            event("response.created", response=dict(resp, status="in_progress", output=[]))
            srv.ready.set()
            srv.release.wait(12)
            if srv.repo and not any(i.get("type") == "function_call_output" for i in req["input"]):
                item = dict(type="function_call", id="fc_test", call_id="call_1",
                            arguments='{"path":"sample.md"}', name="mcp__repo__read_source")
                if any(t.get("name") == "mcp__repo" for t in req.get("tools", [])):
                    item.update(namespace="mcp__repo", name="read_source")
            else:
                result = "steered" if "STEER-ONLY" in str(req["input"]) else "original"
                msg = json.dumps(dict(passed=True, result=result, review="Verified input", rework=[]))
                item = dict(type="message", id=f"msg_{n}", role="assistant",
                            content=[dict(type="output_text", text=msg, annotations=[])])
            event("response.output_item.done", output_index=0, item=item)
            event("response.completed", response=dict(resp, status="completed", output=[item],
                  usage=dict(input_tokens=48, output_tokens=5, total_tokens=53)))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # Cancellation or Codex interrupting a response to apply a steer.


class Control:
    send = None

    def bind(self, send):
        self.send = send


class RuntimeTests(TestCase):
    def test_confirmation_requires_exact_turn_id(self):
        for result in (None, {}, {"turnId": "another"}, {"turnId": "current"}):
            with self.subTest(result=result):
                rpc = mock.Mock()
                rpc.call.return_value = result
                if result == {"turnId": "current"}:
                    runtime._steer(rpc, "thread", "current", "extra")
                else:
                    with self.assertRaises(ValueError):
                        runtime._steer(rpc, "thread", "current", "extra")
                rpc.call.assert_called_once_with("turn/steer", dict(
                    threadId="thread", expectedTurnId="current", input=[dict(type="text", text="extra")]))

    def test_only_owner_turn_can_finish_and_child_content_is_private(self):
        log = []
        events = o._Events(lambda *args: log.append(args))
        rpc = mock.Mock(inbox=SimpleQueue())
        def push(method, thread="main", turn_id="one", **extra):
            rpc.inbox.put(dict(method=method, params=dict(threadId=thread, turnId=turn_id, **extra)))
        push("item/completed", "child", item=dict(type="agentMessage", phase="commentary", text="private"))
        push("turn/completed", "child", turn=dict(id="one", status="failed"))
        push("item/completed", item=dict(type="agentMessage", phase="commentary", text="owner"))
        push("item/completed", item=dict(type="collabAgentToolCall", tool="spawnAgent", status="completed",
                                         prompt="private"))
        push("item/completed", item=dict(type="agentMessage", phase="final_answer", text="report"))
        push("item/completed", "main", "old", item=dict(type="agentMessage", text="private"))
        push("turn/completed", turn=dict(id="one", status="completed"))
        self.assertEqual(runtime._collect(rpc, lambda: None, events, "main", "one", 1024), b"report")
        self.assertEqual(events.spawns, 1)
        self.assertIn(("work", "owner"), log)
        self.assertNotIn("private", str(log))

    def test_steer_invalidates_earlier_report(self):
        rpc = mock.Mock(inbox=SimpleQueue())
        for item in [dict(type="agentMessage", text="outdated"), dict(type="userMessage")]:
            rpc.inbox.put(dict(method="item/completed", params=dict(threadId="t", turnId="one", item=item)))
        rpc.inbox.put(dict(method="turn/completed", params=dict(
            threadId="t", turn=dict(id="one", status="completed"))))
        with self.assertRaisesRegex(RuntimeError, "缺少最终报告"):
            runtime._collect(rpc, lambda: None, o._Events(lambda *_: None), "t", "one", 1024)

    def test_thread_must_match_authorization_before_submitting(self):
        thread = "12345678-abcd-1234-abcd-123456789012"
        params = dict(cwd=str(Path.cwd()), model="test", modelProvider="selected", sandbox="read-only")
        data = dict(thread={"id": thread}, approvalPolicy="never", model="test", modelProvider="selected",
                    cwd=params["cwd"], sandbox={"type": "readOnly", "networkAccess": False})
        self.assertEqual(runtime._check_thread(data, params, thread), thread)
        for changes in (dict(approvalPolicy="on-request"), dict(modelProvider="wrong"), dict(model="wrong"),
                        dict(cwd=str(Path.cwd().parent)), dict(thread={"id": "00000000" + thread[8:]}),
                        dict(sandbox={"type": "readOnly", "networkAccess": True}),
                        dict(sandbox={"type": "dangerFullAccess"})):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                runtime._check_thread(data | changes, params, thread)

    def test_no_replay_when_turn_start_is_unconfirmed(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=home))
        self.enterContext(mock.patch.object(o.shutil, "which", return_value="codex"))
        popen = self.enterContext(mock.patch.object(runtime.subprocess, "Popen"))
        rpc = self.enterContext(mock.patch.object(runtime, "_Rpc")).return_value
        session = dict(thread={"id": "12345678-abcd-1234-abcd-123456789012"}, approvalPolicy="never",
                       modelProvider="openai", cwd=home, sandbox={"type": "readOnly", "networkAccess": False})
        rpc.call.side_effect = [dict(connected=True), session, None]
        with self.assertRaisesRegex(RuntimeError, "未自动重试"):
            o.run_goal("test", lambda *_: None, threading.Event(), mode="live",
                       workspace=home, control=Control(), profile=o.Profile("a", "a", "account", "", "auto"))
        self.assertEqual([call.args[0] for call in rpc.call.call_args_list],
                         ["initialize", "thread/start", "turn/start"])
        popen.assert_called_once()

    def test_fallback_keeps_exec_and_ignores_unsafe_user_configuration(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "config.toml").write_text('[model_providers.relay.http_headers]\nkey="other-credential"\n')
        with self.assertRaises(runtime.Unsupported):
            runtime._settings(home, home, "relay")
        log = []
        script = ("import pathlib,sys;pathlib.Path(sys.argv[-2]).write_bytes(sys.stdin.buffer.read());"
                  "print('{\"type\":\"turn.completed\"}')")
        result = o._process([sys.executable, "-I", "-c", script], "original", home, lambda: None,
                            lambda *args: log.append(args), control=Control())
        self.assertEqual(result, b"original")
        self.assertTrue(any("沿用普通" in text for _, text in log))


@skipUnless(shutil.which("codex"), "requires local Codex CLI")
class LoopbackTurns(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home, self.work = root / "home", root / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.enterContext(mock.patch.object(o.Profile, "key", return_value="fake-local-only"))
        self.srv = srv = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint))
        srv.ready, srv.release = threading.Event(), threading.Event()
        srv.requests, srv.repo = [], False
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.profile = o.Profile("p", "test", "relay", "lab/model-a", "high", context=110000,
                                 url=f"http://127.0.0.1:{srv.server_port}/v1", sealed="dummy")
        self.control = Control()
        self.cancel = threading.Event()
        self.events = []
        self.session = o.Session(root / "session")

    def invoke(self, prompt, **kwargs):
        return o.run_goal(prompt, lambda *event: self.events.append(event), self.cancel, mode="live",
                          workspace=str(self.work), session=self.session, profile=self.profile,
                          control=self.control, **kwargs)

    def test_steer_and_resume_same_thread(self):
        self.profile = replace(self.profile, memory=True)
        memory = self.home / "memories_v2"
        memory.mkdir()
        (memory / "memory_summary.md").write_text("LOCAL-FAKE-MEMORY", encoding="utf8")
        (self.home / "auth.json").write_text('{"OPENAI_API_KEY":"wrong-key"}', encoding="utf8")
        (self.home / "config.toml").write_text(
            'notify=["do-not-launch-this"]\nmodel_provider="other"\nmodel="other-model"\n'
            'model_context_window=77777\n[features]\napi_key_model_discovery=true\n'
            '[model_providers.other]\nname="other"\nbase_url="http://127.0.0.1:1/v1"\n'
            '[mcp_servers.unrelated]\ncommand="missing"\nrequired=true\n', encoding="utf8")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.invoke, "INITIAL-GOAL", permission="full")
            try:
                self.assertTrue(self.srv.ready.wait(8) or future.result())
                send = self.control.send
                self.assertIsNotNone(send, self.events)
                send("STEER-ONLY 补充")
            finally:
                self.srv.release.set()
            self.assertEqual(future.result(timeout=10), "steered", self.events)
        self.assertIsNone(self.control.send)
        with self.assertRaises(ValueError):
            send("stale")
        self.assertEqual(len(self.srv.requests), 2)
        thread, = [text for tag, text in self.events if tag == "thread"]
        self.session = replace(self.session, thread=thread)
        self.assertEqual(self.invoke("FOLLOWUP", permission="full"), "steered")
        self.assertEqual([text for tag, text in self.events if tag == "thread"], [thread, thread])
        self.assertFalse(any("沿用普通" in text for _, text in self.events))
        self.assertEqual(len(self.srv.requests), 3)
        for n, (path, auth, req) in enumerate(self.srv.requests):
            self.assertEqual((path, auth), ("/v1/responses", "Bearer fake-local-only"))
            self.assertEqual(req["model"], "lab/model-a")
            self.assertEqual(req["reasoning"]["effort"], "high")
            self.assertEqual(req["text"]["format"]["schema"], o._VERDICT)
            self.assertIn("INITIAL-GOAL", str(req["input"]))
            self.assertEqual("STEER-ONLY 补充" in str(req["input"]), n > 0)
            self.assertIn("LOCAL-FAKE-MEMORY", str(req))
            self.assertNotIn("wrong-key", str(req))
            self.assertTrue(any("agent" in t.get("name", "") for t in req["tools"]))

    def test_repo_read_is_enforced(self):
        self.srv.repo = True
        self.srv.release.set()
        (self.work / "sample.md").write_text("FAKE-FILE-CONTENT", encoding="utf8")
        self.assertEqual(self.invoke("Read sample", repo_only=True), "original")
        self.assertIn("FAKE-FILE-CONTENT", str(self.srv.requests[-1]))
        self.assertNotIn("FAKE-FILE-CONTENT", str(self.events))
        self.assertTrue(any("read_source" in text for _, text in self.events))
        self.assertFalse(any("沿用普通" in text for _, text in self.events))
        names = [t.get("name") for t in self.srv.requests[0][2]["tools"]]
        self.assertNotIn("exec_command", names)

    def test_resumes_native_exec_thread_with_custom_provider(self):
        self.srv.release.set()
        self.session = replace(self.session, native_provider="test-relay")
        o.run_goal("previous-turn", lambda *event: self.events.append(event), self.cancel, mode="live",
                   workspace=str(self.work), session=self.session, profile=self.profile)
        thread, = [text for stage, text in self.events if stage == "thread"]
        self.session = replace(self.session, thread=thread)
        self.profile = replace(self.profile, model="lab/model-b")
        self.assertEqual(self.invoke("follow-up"), "original")
        self.assertFalse(any("沿用普通" in text for _, text in self.events))
        self.assertEqual([text for stage, text in self.events if stage == "thread"], [thread, thread])
        self.assertIn("previous-turn", str(self.srv.requests[-1]))
        self.assertEqual([req["model"] for _, _, req in self.srv.requests], ["lab/model-a", "lab/model-b"])

    def test_cancel_during_silent_model(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.invoke, "STOP-THIS", permission="workspace")
            try:
                self.assertTrue(self.srv.ready.wait(8) or future.result())
                self.assertIsNotNone(self.control.send, self.events)
                self.cancel.set()
                with self.assertRaises(InterruptedError):
                    future.result(timeout=8)
                self.assertIsNone(self.control.send)
            finally:
                self.srv.release.set()

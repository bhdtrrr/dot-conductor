"""Exercise desktop profile checks without contacting a model provider."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from contextlib import closing
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
from unittest import TestCase, mock, skipUnless

from conductor import orchestrator as o
from conductor.profiles import Profile


def report(code):
    return json.dumps(dict(passed=True, result=code, review="Read 24 hex characters", rework=[]))


class ProbeTests(TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.p = Profile("local", "account", "account", "", "auto")
        self.enterContext(mock.patch.object(o.shutil, "which", return_value="codex"))

    def test_quick_is_isolated_and_requires_ok(self):
        for response in (b"OK\n", b"", b"yes", b"not OK"):
            with self.subTest(response=response), mock.patch.object(o, "_process", return_value=response) as run:
                if response.strip() == b"OK":
                    self.assertEqual(o.probe_profile(self.p, "quick", self.stop)["usage"], {})
                else:
                    with self.assertRaisesRegex(ValueError, "OK"):
                        o.probe_profile(self.p, "quick", self.stop)
                args, prompt, cwd = run.call_args.args[:3]
                self.assertFalse(cwd.exists())
                self.assertEqual(prompt, "Reply only with OK.")
                self.assertFalse(run.call_args.kwargs["structured"])
                self.assertNotIn("mcp_servers", str(args))
                self.assertIn("--no-subagents", args)
                self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
                for feature in ("shell_tool", "unified_exec", "view_image", "apps", "plugins", "hooks"):
                    self.assertEqual(args[args.index(feature)-1], "--disable")

    def test_full_requires_read_event_and_exact_structured_result(self):
        def simulate(argv, prompt, work, check, emit, *, profile, events, structured):
            self.assertTrue(structured)
            self.assertIn("mcp_servers.probe", str(argv))
            self.assertFalse(list(work.iterdir()))
            challenge = (work.parent / "challenge.txt").read_text()
            self.assertNotIn(challenge, prompt + str(argv))
            if variant != "no call":
                item = dict(type="mcp_tool_call", server="probe", tool="read_challenge",
                            status="completed", result={"isError": variant == "failed tool"})
                events.read(json.dumps({"type":"item.completed", "item":item}))
            check()
            if variant == "bad format":
                return b"invalid"
            if variant == "failed review":
                return report(challenge).replace("true", "false").encode()
            return report("wrong" if variant == "wrong code" else challenge).encode()

        for variant in ("no call", "failed tool", "bad format", "wrong code", "failed review", "success"):
            with self.subTest(variant=variant), mock.patch.object(o, "_process", side_effect=simulate) as run:
                if variant == "success":
                    self.assertEqual(o.probe_profile(self.p, "full", self.stop)["mode"], "full")
                else:
                    with self.assertRaises(ValueError):
                        o.probe_profile(self.p, "full", self.stop)
                run.assert_called_once()
                self.assertFalse(run.call_args.args[2].parent.exists())

    def test_no_raw_provider_errors_or_untrusted_usage(self):
        events = o._Events(lambda *_: None)
        events.read(json.dumps(dict(type="turn.failed", error={"message":"unexpected status 403 Forbidden: secret"})))
        with self.assertRaisesRegex(RuntimeError, "403") as caught:
            events.finish()
        self.assertNotIn("secret", str(caught.exception))
        events.read(json.dumps(dict(type="turn.completed",usage={"input_tokens":-4, "output_tokens":"secret"})))
        self.assertEqual(events.usage, {})
        for code in (401, 403, 404, 429, 502):
            self.assertIn(str(code), o._failure_hint(f"unexpected status {code}"))
        self.assertEqual(o._failure_hint("secret"), "")

    def test_timeout_does_not_launch(self):
        with mock.patch.object(o, "subprocess") as proc, mock.patch.object(o, "time") as clock:
            clock.monotonic.side_effect = [0, 61]
            with self.assertRaisesRegex(ValueError, "超时"):
                o.probe_profile(self.p, "quick", self.stop)
            proc.Popen.assert_not_called()


class Endpoint(BaseHTTPRequestHandler):
    """Local Responses fixture for a real CLI and its actual stdio tool."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, self.headers.get("Authorization"), req))
        if len(self.server.requests) > 3:
            self.send_error(403)
            return
        results = [i for i in req["input"] if i["type"] == "function_call_output"]
        if self.server.full and not results:
            item = dict(type="function_call", id="fc_test", call_id="call_1", arguments="{}",
                        name="mcp__probe__read_challenge")
            if any(t.get("name") == "mcp__probe" for t in req.get("tools", [])):
                item.update(namespace="mcp__probe", name="read_challenge")
        else:
            code = re.search(r"\b[0-9a-f]{24}\b", str(results))
            msg = report(code[0]) if code else "OK"
            item = dict(type="message", id="msg_1", role="assistant",
                        content=[dict(type="output_text", text=msg, annotations=[])])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(tag, **attrs):
            data = json.dumps(dict(type=tag, **attrs))
            self.wfile.write(f"event: {tag}\ndata: {data}\n\n".encode())

        resp = dict(id=f"resp_{len(self.server.requests)}", object="response", model=req["model"], created_at=1)
        event("response.created", response=dict(resp, status="in_progress", output=[]))
        event("response.output_item.done", output_index=0, item=item)
        event("response.completed", response=dict(resp, status="completed", output=[item],
              usage=dict(input_tokens=48, output_tokens=5, total_tokens=53)))


@skipUnless(shutil.which("codex"), "optional local Codex CLI")
class LoopbackProbeTests(TestCase):
    def test_shared_native_store_injects_summary_and_registers_thread(self):
        # Never touch the user's home or provider. Verify a real CLI with synthetic state.
        with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            home, work = Path(root, "home"), Path(root, "work")
            work.mkdir()
            store = home / "memories_v2"
            store.mkdir(parents=True)
            marker = "TEMP-MEMORY-ONLY-92460"
            (store / "memory_summary.md").write_text(marker, encoding="utf8")
            (home / "auth.json").write_text('{"OPENAI_API_KEY":"other-test-login"}', encoding="utf8")
            server.requests, server.full = [], False
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                p = Profile("t", "test", "relay", "lab/model-a", "auto", memory=True,
                            url=f"http://127.0.0.1:{server.server_port}/v1", sealed="dummy")
                with mock.patch.dict(os.environ, CODEX_HOME=str(home)), mock.patch.object(
                        Profile, "key", return_value="fake-local-only"):
                    args = o._command(p.effort, profile=p) + ["--skip-git-repo-check"]
                    raw = o._process(args, "Reply only with OK.", work, lambda:None, lambda *_:None,
                                     profile=p, structured=False)
                    self.assertEqual(raw.strip(), b"OK")
                    self.assertTrue(any(marker in str(req) and "Reply only with OK." in str(req)
                                        for _, _, req in server.requests))
                    self.assertTrue(all(auth == "Bearer fake-local-only" and req["model"] == p.model
                                        for _, auth, req in server.requests))
                    self.assertNotIn("other-test-login", str(server.requests))
                    server.requests.clear()
                    o.probe_profile(p, "quick", threading.Event())
                    self.assertNotIn(marker, str(server.requests))
                state = next(home.glob("state_*.sqlite"))
                with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
                    rows = db.execute("select model_provider, memory_mode from threads where source='exec'").fetchall()
                    self.assertEqual(rows, [("conductor_relay", "enabled")])
            finally:
                server.shutdown()

    def test_cli_to_loopback_without_credentials(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/v1"
                for mode, effort in (("quick", "high"), ("full", "auto")):
                    server.full = mode == "full"
                    p = Profile("t", "test", "relay", "lab/model-a", effort, url=url, sealed="dummy")
                    with mock.patch.object(Profile, "key", return_value="fake-local-only"):
                        result = o.probe_profile(p, mode, threading.Event())
                    self.assertEqual(result["mode"], mode)
                    self.assertEqual(result["usage"]["output_tokens"], 10 if server.full else 5)
                    self.assertGreaterEqual(result["elapsed_ms"], 0)
            finally:
                server.shutdown()
        self.assertEqual(len(server.requests), 3)
        for i, (path, auth, request) in enumerate(server.requests):
            self.assertEqual((path, auth), ("/v1/responses", "Bearer fake-local-only"))
            self.assertEqual(request["model"], "lab/model-a")
            self.assertTrue(request["stream"])
            self.assertEqual(request.get("reasoning", {}).get("effort"), None if i else "high")
            self.assertNotIn(str(Path.cwd()).replace("\\", "/"), str(request).replace("\\\\", "/"))
            self.assertNotIn("fake-local-only", str(request))

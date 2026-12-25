"""Exercise the HTTP contract without credentials or an external service."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from conductor.bridge import BridgeCapacityError, BridgeError, DotBridge


class MockBridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if status == 302:
            self.send_header("Location", "/unexpected")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        if self.headers.get("Authorization") != "Bearer test-key":
            return self.respond({"error": self.headers.get("Authorization")}, 401)
        if query.get("channel") != ["default"]:
            return self.respond({}, 400)
        if parsed.path == "/api/consumers/dot-conductor":
            return self.respond({"cursor": self.server.cursor})
        if parsed.path == "/api/received":
            rows = [r for r in self.server.rows if r["sequence"] > int(query["after"][0])]
            return self.respond({"messages": rows[:int(query["limit"][0])]})
        self.respond({}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append((self.path, body))
        if self.server.error:
            return self.respond({"error": self.headers.get("Authorization")}, self.server.error)
        if self.path == "/api/messages":
            return self.respond({"request_id": "req-123", "delivery_status": "queued"}, 202)
        if self.path == "/api/consumers/dot-conductor/ack" and body["channel"] == "default":
            self.server.cursor = max(self.server.cursor, body["sequence"])
            return self.respond({"cursor": self.server.cursor})
        self.respond({}, 404)


class DotBridgeTest(unittest.TestCase):
    def setUp(self):
        srv = self.srv = ThreadingHTTPServer(("127.0.0.1", 0), MockBridge)
        srv.cursor = 0
        srv.error = None
        srv.posts = []
        srv.rows = [
            dict(id=f"e{i}", sequence=i, channel="default", kind=kind, text=text, request_id=rid)
            for i, kind, text, rid in [
                (3, "progress", "已开始", "req-123"),
                (7, "push", "主动推送", None),
                (8, "cancel", "", "req-234"),
                (9, "reply", "执行完毕", "req-123"),
            ]
        ]
        self.url = f"http://127.0.0.1:{srv.server_port}"
        self.bridge = DotBridge(self.url, "test-key")
        thread = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    def test_send_preserves_message_and_accepts_idempotency_key(self):
        result = self.bridge.send("测试 🌲", idempotency_key="unique")
        self.assertEqual(result, "req-123")
        self.assertEqual(self.srv.posts, [
            ("/api/messages", dict(text="测试 🌲", channel="default", idempotency_key="unique"))
        ])

    def test_read_restart_and_ordered_ack(self):
        batch = self.bridge.read()
        self.assertEqual(batch[1], dict(id="e7", kind="push", request_id="", text="主动推送"))
        self.assertEqual([m["kind"] for m in batch], ["progress", "push", "cancel", "reply"])
        with self.assertRaises(BridgeError):
            self.bridge.ack(batch[1])
        self.assertEqual(self.srv.posts, [])
        self.bridge.ack(batch[0])
        self.assertEqual(self.srv.cursor, 3)
        other = DotBridge(self.url, "test-key")
        replay = other.read()
        self.assertEqual(replay, batch[1:])
        for item in replay:
            other.ack(item)
        self.assertEqual(other.read(), [])

    def test_pagination_resumes_at_last_confirmed_sequence(self):
        self.srv.rows = [dict(self.srv.rows[0], id=f"r{i}", sequence=i) for i in range(1, 18)]
        first = self.bridge.read()
        self.assertEqual(len(first), 16)
        for item in first:
            self.bridge.ack(item)
        self.assertEqual([e["id"] for e in self.bridge.read()], ["r17"])

    def test_ack_failure_does_not_skip_message(self):
        batch = self.bridge.read()
        self.srv.error = 503
        with self.assertRaisesRegex(BridgeError, "503"):
            self.bridge.ack(batch[0])
        self.srv.error = None
        self.assertEqual(self.bridge.read(), batch)
        self.bridge.ack(batch[0])
        self.assertEqual(self.bridge.read(), batch[1:])

    def test_bad_batch_does_not_advance_cursor(self):
        self.srv.rows.reverse()
        with self.assertRaises(BridgeError):
            self.bridge.read()
        self.assertEqual(self.srv.cursor, 0)

    def test_mismatched_ack_cursor_keeps_the_first_event_pending(self):
        batch = self.bridge.read()
        self.srv.cursor = 7  # Simulate an unexpected competing consumer.
        with self.assertRaisesRegex(BridgeError, "确认位置不匹配"):
            self.bridge.ack(batch[0])
        with self.assertRaisesRegex(BridgeError, "读取顺序"):
            self.bridge.ack(batch[1])
        self.srv.cursor = 0
        self.bridge.ack(batch[0])
        self.assertEqual(self.srv.cursor, 3)

    def test_reject_cleartext_remote_credentials_and_invalid_text(self):
        for url in ["http://example.org", "https://token@localhost", "https://localhost/?key=x"]:
            with self.assertRaises(BridgeError):
                DotBridge(url, "test-key")
        with self.assertRaises(BridgeError):
            self.bridge.send(" ")
        with self.assertRaises(BridgeCapacityError):
            self.bridge.send("x"*300000, idempotency_key="oversize")
        self.assertEqual(self.srv.posts, [])

    def test_no_redirects_or_secret_leaks(self):
        for code in (302, 401, 409):
            self.srv.error = code
            with self.assertRaisesRegex(BridgeError, str(code)) as caught:
                self.bridge.send("private message")
            self.assertNotIn("test-key", str(caught.exception))
            self.assertNotIn("private message", str(caught.exception))
        self.assertEqual(len(self.srv.posts), 3)

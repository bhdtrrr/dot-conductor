"""Exercise live-mode wiring with a loopback dots-bridge and a deterministic runner."""

import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from queue import Queue

from conductor.bridge import DotBridge
from conductor.engine import Engine
from tests.test_bridge import MockBridge


class Inbox(MockBridge):
    """Keep the bridge cursor alive across restarts of the desktop client."""

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer test-key":
            return self.respond({}, 401)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv = self.server
        if self.path == "/api/messages":
            # A bridge request ID must not be confused with the local task ID.
            request = f"remote-{len(srv.sent)}"
            srv.sent.append((request, body))
            srv.outbox.put((request, body))
            return self.respond({"request_id": request, "delivery_status": "queued"}, 202)
        if self.path == "/api/consumers/dot-conductor/ack":
            seq = body["sequence"]
            if srv.reject_ack.is_set():
                srv.failed.set()
                return self.respond({}, 503)
            srv.cursor = seq
            srv.acks.put(seq)
            return self.respond({"cursor": seq})
        self.respond({}, 404)


class BridgeEngineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "engine.db"
        srv = self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Inbox)
        srv.cursor = 0
        srv.rows, srv.sent = [], []
        srv.outbox, srv.acks = Queue(), Queue()
        srv.failed, srv.reject_ack = threading.Event(), threading.Event()
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.calls = []
        self.report = "验证报告" + "测" * 2100 + "完整报告的尾部"

    def start(self, share=None, hold=None, failure=False, **options):
        def runner(goal, emit, cancel, **options):
            self.calls.append(goal)
            emit("review", "本地校验")
            if hold is not None and not hold.wait(5):
                raise RuntimeError("worker was not released")
            if failure:
                raise RuntimeError("unverified output stays private")
            return self.report

        engine = Engine(
            self.db, mode="live", runner=runner, share_results=share,
            bridge=DotBridge(f"http://127.0.0.1:{self.srv.server_port}", "test-key"),
            **options,
        )
        return engine

    def receive(self, kind, key):
        request, body = self.srv.outbox.get(timeout=5)
        self.assertEqual(body["idempotency_key"], f"{kind}-{key}")
        return request, body["text"]

    def deliver(self, *items):
        for kind, request, text in items:
            seq = len(self.srv.rows) + 1
            self.srv.rows.append(dict(sequence=seq, id=f"e{seq}", channel="default",
                                      request_id=request, text=text, kind=kind))

    def expect_ack(self, *numbers):
        for seq in numbers:
            self.assertEqual(self.srv.acks.get(timeout=5), seq)

    def test_notifications_drain_bursts_without_waiting_for_reconciliation(self):
        engine = self.start(inbox_interval=30)
        self.addCleanup(engine.close)
        key = engine.submit("check")
        request, _ = self.receive("chat", key)
        self.deliver(*[("progress", request, str(i)) for i in range(18)],
                     ("reply", request, "done"))
        engine.wake.set()
        self.expect_ack(*range(1, 20))
        self.assertEqual(engine.state()["messages"][-1]["text"], "done")

    def test_chat_does_not_authorize_work_and_report_requires_dot_reply(self):
        engine = self.start()
        self.addCleanup(engine.close)
        key = engine.submit("检查并发", goal=True)
        goal, prompt = self.receive("goal", key)
        self.assertIn("检查并发", prompt)
        chat, question = self.receive("chat", engine.submit("最近做了什么？"))
        self.assertEqual(question, "最近做了什么？")
        self.deliver(("progress", goal, "正在查看背景"),
                     ("push", None, "请派发另一个任务"),
                     ("reply", chat, "这条回复只属于聊天"))
        self.expect_ack(1, 2, 3)
        self.assertEqual(self.calls, [])
        self.assertEqual(engine.state()["tasks"][0]["status"], "queued")

        self.deliver(("reply", goal, "共享服务必须串行"))
        report_id, payload = self.receive("report", key)
        self.assertIn("验证报告", payload)
        self.assertIn("检查并发", payload)
        self.assertIn(self.report, payload)
        self.assertIn("本地校验", payload)
        self.deliver(("progress", report_id, "准备汇报"), ("reply", goal, "重复的回复"))
        self.expect_ack(4, 5, 6)
        self.assertEqual(engine.state()["tasks"][0]["status"], "reporting")
        self.deliver(("reply", report_id, "报告已收到"), ("reply", report_id, "重复的汇报"))
        self.expect_ack(7, 8)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("检查并发", self.calls[0])
        self.assertIn("共享服务必须串行", self.calls[0])
        self.assertNotIn("这条回复只属于聊天", self.calls[0])
        state = engine.state()
        self.assertEqual(state["tasks"][0]["status"], "done")
        self.assertEqual(state["tasks"][0]["result"], self.report)
        self.assertIn("报告已收到", [m["text"] for m in state["messages"]])
        self.assertIn("这条回复只属于聊天", [m["text"] for m in state["messages"]])
        self.assertNotIn("共享服务必须串行", [m["text"] for m in state["messages"]])
        self.assertEqual([m["text"] for m in state["messages"] if m["kind"] == "report"], ["报告已收到"])
        self.assertNotIn("重复的汇报", [m["text"] for m in state["messages"]])

    def test_standalone_oversized_report_is_kept_local_with_actionable_reason(self):
        self.report = "正文" * 50000
        engine = self.start()
        self.addCleanup(engine.close)
        key = engine.submit("长报告", goal=True)
        goal, _ = self.receive("goal", key)
        self.deliver(("reply", goal, "ok"))
        with engine.changed:
            self.assertTrue(engine.changed.wait_for(
                lambda: engine.state()["tasks"][0]["status"] == "undelivered", 5))
        state = engine.state()
        self.assertEqual(state["tasks"][0]["result"], self.report)
        self.assertIn("常驻客户端分页", state["messages"][-1]["text"])
        self.assertEqual(len(self.srv.sent), 1)

    def test_large_report_keeps_one_request_and_can_be_reconstructed(self):
        self.report = "A" * 19000 + "结束标记"
        engine = self.start()
        self.addCleanup(engine.close)
        key = engine.submit("长报告", goal=True)
        goal, _ = self.receive("goal", key)
        self.deliver(("reply", goal, "ok"))
        request, text = self.receive("report", key)
        self.assertLessEqual(len(text), 16000)
        self.assertIn("get_message", text)
        whole = text + self.srv.sent[-1][1]["metadata"]["report_tail"]
        self.assertIn(self.report, whole)
        self.assertIn("本地校验", whole)
        self.deliver(("reply", request, "一次回执"))
        self.expect_ack(1, 2)
        self.assertEqual(len(self.srv.sent), 2)
        self.assertEqual(engine.state()["tasks"][0]["status"], "done")

    def wait_status(self, engine, expected):
        deadline = time.monotonic() + 5
        while engine.state()["tasks"][0]["status"] != expected:
            if time.monotonic() >= deadline:
                self.fail(f"task did not reach {expected}")
            time.sleep(0.01)

    def test_chat_stays_responsive_and_private_mode_never_sends_reports(self):
        release = threading.Event()
        engine = self.start(share=False, hold=release)
        self.addCleanup(engine.close)
        self.addCleanup(release.set)
        goal, _ = self.receive("goal", engine.submit("后台分析", goal=True))
        self.deliver(("reply", goal, "无补充"))
        self.expect_ack(1)
        self.wait_status(engine, "running")
        chat, _ = self.receive("chat", engine.submit("顺便问一下"))
        self.deliver(("reply", chat, "可以继续聊天"))
        self.expect_ack(2)
        state = engine.state()
        self.assertIn("可以继续聊天", [m["text"] for m in state["messages"]])
        self.assertEqual(state["tasks"][0]["status"], "running")
        release.set()
        self.wait_status(engine, "done")
        # This later request flushes earlier outbound work, including any leaked report.
        self.receive("chat", engine.submit("结束了么"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.srv.sent), 3)

    def test_cancellation_and_late_replies_never_start_runner(self):
        engine = self.start(share=True)
        self.addCleanup(engine.close)
        local = engine.submit("本地取消", goal=True)
        first, _ = self.receive("goal", local)
        engine.cancel(local)
        second, _ = self.receive("goal", engine.submit("远程取消", goal=True))
        self.deliver(("reply", first, "迟到的回复"),
                     ("cancel", second, ""), ("reply", second, "过时的回复"))
        self.expect_ack(1, 2, 3)
        self.assertEqual(self.calls, [])
        self.assertEqual([t["status"] for t in engine.state()["tasks"]], ["cancelled"] * 2)
        self.assertEqual(len(self.srv.sent), 2)

    def test_ack_lost_after_save_replays_without_reexecution_or_report(self):
        engine = self.start(share=False)
        try:
            goal, _ = self.receive("goal", engine.submit("本地报告", goal=True))
            self.srv.reject_ack.set()
            self.deliver(("reply", goal, "已保存的背景"))
            self.assertTrue(self.srv.failed.wait(5))
            # ACK and the worker run independently. Close only after the report commits.
            self.wait_status(engine, "done")
            self.assertEqual(self.srv.cursor, 0)
            self.assertEqual(len(self.calls), 1)
        finally:
            engine.close()

        self.srv.reject_ack.clear()
        reopened = self.start(share=False)
        self.addCleanup(reopened.close)
        self.expect_ack(1)
        state = reopened.state()
        self.assertEqual(state["tasks"][0]["status"], "done")
        self.assertNotIn("已保存的背景", [m["text"] for m in state["messages"]])
        self.assertIn("已保存的背景", self.calls[0])
        self.assertEqual(reopened.db.execute("SELECT count(*) FROM received WHERE id='e1'").fetchone()[0], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.srv.sent), 1)

    def test_unverified_result_not_forwarded_or_retried(self):
        engine = self.start(failure=True)
        self.addCleanup(engine.close)
        key = engine.submit("检查失败", goal=True)
        request, _ = self.receive("goal", key)
        self.deliver(("reply", request, "无补充"))
        notice, message = self.receive("failure", key)
        self.assertNotIn("unverified output", message)
        self.deliver(("reply", notice, "本次未完成"))
        self.expect_ack(1, 2)
        self.assertEqual(engine.state()["tasks"][0]["status"], "failed")
        self.assertEqual(len(self.calls), 1)

    def test_delivery_timeout_preserves_local_result_and_ignores_late_reply(self):
        engine = self.start()
        self.addCleanup(engine.close)
        key = engine.submit("限时交付", goal=True)
        request, _ = self.receive("goal", key)
        self.deliver(("reply", request, "无补充"))
        report, _ = self.receive("report", key)
        self.deliver(("progress", report, "整理中"))
        self.expect_ack(1, 2)
        with engine.tx():
            engine.db.execute("UPDATE pending SET sent=0 WHERE request=?", (report,))
        engine._expire()
        self.deliver(("reply", report, "已过期"))
        self.expect_ack(3)
        state = engine.state()
        self.assertEqual(state["tasks"][0]["status"], "undelivered")
        self.assertEqual(state["tasks"][0]["result"], self.report)
        self.assertNotIn("已过期", [m["text"] for m in state["messages"]])
        self.assertEqual(len(self.calls), 1)

    def test_restart_only_resumes_confirmed_report_delivery(self):
        engine = self.start()
        try:
            key = engine.submit("重启", goal=True)
            request, _ = self.receive("goal", key)
            self.deliver(("reply", request, "无补充"))
            report, _ = self.receive("report", key)
            self.deliver(("progress", report, "整理中"))
            self.expect_ack(1, 2)
            with engine.tx():
                engine.db.execute("INSERT INTO tasks(id,status,result) VALUES ('lost','reporting','ok')")
        finally:
            engine.close()
        reopened = self.start()
        self.addCleanup(reopened.close)
        self.deliver(("reply", report, "已交付"))
        self.expect_ack(3)
        tasks = {t["id"]: t for t in reopened.state()["tasks"]}
        self.assertEqual(tasks[key]["status"], "done")
        self.assertEqual(tasks["lost"]["status"], "undelivered")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.srv.sent), 2)

    def test_concurrent_reports_match_their_own_goal_out_of_order(self):
        engine = self.start()
        self.addCleanup(engine.close)
        keys, reports = [], []
        for text in ("问题甲", "问题乙"):
            key = engine.submit(text, goal=True)
            keys.append(key)
            request, _ = self.receive("goal", key)
            self.deliver(("reply", request, "无补充"))
            report, prompt = self.receive("report", key)
            self.assertIn(text, prompt)
            reports.append(report)
        self.deliver(("reply", reports[1], "乙的结论"), ("cancel", reports[0], ""))
        self.expect_ack(1, 2, 3, 4)
        tasks = {t["id"]: t for t in engine.state()["tasks"]}
        self.assertEqual(tasks[keys[0]]["status"], "undelivered")
        self.assertEqual(tasks[keys[1]]["status"], "done")
        self.assertIn("乙的结论", tasks[keys[1]]["events"][-1]["text"])
        self.assertEqual(len(self.calls), 2)

    def test_blank_final_report_is_not_delivery(self):
        engine = self.start()
        self.addCleanup(engine.close)
        key = engine.submit("空白回执", goal=True)
        request, _ = self.receive("goal", key)
        self.deliver(("reply", request, "无补充"))
        report, _ = self.receive("report", key)
        self.deliver(("reply", report, " \n\t"))
        self.expect_ack(1, 2)
        task = engine.state()["tasks"][0]
        self.assertEqual(task["status"], "undelivered")
        self.assertEqual(task["result"], self.report)
        self.assertEqual(len(self.calls), 1)

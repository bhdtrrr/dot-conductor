"""Final reports cross the bridge, raw execution telemetry stays local."""
import asyncio
from contextlib import closing
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
from unittest import TestCase, skipUnless

from conductor import orchestrator as o
from conductor.bridge import DotBridge
from conductor.engine import Engine
from conductor.progress import get_agent_progress
from conductor.reports import ExecutionError, redact
from tests.test_online import Bridge


class ReportTests(TestCase):
    def start(self, answer, **opts):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        def runner(goal, emit, cancel, **kw):
            emit("work", "internal-output-must-stay-local")
            if isinstance(answer, Exception):
                raise answer
            return o._verdict(answer, emit)
        self.bridge = Bridge()
        self.engine = self.enterContext(closing(Engine(
            folder / "test.db", mode="live", runner=runner, workspace=str(folder),
            bridge=self.bridge, delegation=True, **opts)))
        self.key = self.engine.delegate("verify", "case-request", context="private-dot-context")["task_id"]
        self.engine.pool.shutdown(wait=True)
        with self.engine.changed:
            self.assertTrue(self.engine.changed.wait_for(lambda: self.engine.db.execute(
                "SELECT 1 FROM pending WHERE task=?", (self.key,)).fetchone(), timeout=4))
        self.req, self.body = self.bridge.sent[0]
        self.assertNotIn("internal-output", self.body)
        self.assertNotIn("private-dot-context", self.body)
        return self.engine

    def receive(self, kind, text, ident):
        self.engine._receive(dict(kind=kind, request_id="request-"+self.req, text=text, id=ident))

    def test_all_fields_including_long_negative_result_are_shared_once(self):
        result = "部分完成" + "i" * 3000 + "SSH 退出码 255，远端未知"
        review = "v" * 6800 + "review-end"
        rework = ["first-fix", "x" * 6400 + "second-fix"]
        e = self.start(json.dumps(dict(passed=False, outcome="partial", result=result,
                                       review=review, rework=rework)))
        self.assertEqual(self.req, "failure-" + self.key)
        for field in (result, review, *rework, "未通过完整验收", "reply_to_app"):
            self.assertIn(field, self.body)
        self.assertNotIn("已取消", self.body)
        self.assertIn("部分完成", get_agent_progress(e, self.key)["summary"])
        local = e.message_page()["messages"][-1]
        self.assertEqual((local["outcome"], local["text"]), ("partial", result))
        self.receive("progress", "正在汇报", "first")
        self.assertTrue(e.state()["tasks"][0]["awaiting_report"])
        self.receive("reply", "远端未验证", "final")
        self.receive("reply", "重复答复", "dupe")
        t, = e.state()["tasks"]
        self.assertEqual((t["status"], t["outcome"], t["result"]), ("failed", "partial", result))
        self.assertFalse(t["awaiting_report"])
        self.assertEqual(e.state()["messages"][-1]["text"], "远端未验证")
        self.assertEqual(t["events"][-1]["text"], "Dot 最终汇报\n远端未验证")
        self.assertEqual(len(self.bridge.sent), 1)

    def test_blocked_and_expired_does_not_lose_diagnosis(self):
        e = self.start(json.dumps(dict(passed=False, outcome="blocked", result="缺少授权",
                                       review="login denied", rework=[])))
        self.assertIn("受阻", self.body)
        self.assertIn("缺少授权", self.body)
        with e.tx():
            e.db.execute("UPDATE pending SET sent=0")
        e._expire()
        task, = e.state()["tasks"]
        self.assertEqual((task["outcome"], task["result"]), ("blocked", "缺少授权"))
        self.assertIn("超时", task["events"][-1]["text"])
        self.assertFalse(task["awaiting_report"])

    def test_legacy_negative_and_blank_reply(self):
        e = self.start(json.dumps(dict(passed=False, result="test failure", review="1 of 5", rework=[])))
        self.assertIn("test failure", self.body)
        self.receive("reply", " ", "blank")
        t, = e.state()["tasks"]
        self.assertEqual((t["status"], t["outcome"]), ("failed", "failed"))
        self.assertIn("空白汇报", t["events"][-1]["text"])

    def test_invalid_answer_does_not_become_success(self):
        e = self.start('{"passed":true,"result":"still here","review":"","rework":[]}')
        self.assertIn("still here", self.body)
        self.assertIn("未经验证", self.body)
        self.assertEqual(e.state()["tasks"][0]["outcome"], "invalid")

    def test_safe_runtime_reason_without_raw_logs(self):
        e = self.start(ExecutionError("Codex 运行连接已断开，未确认交付。"))
        self.assertIn("运行连接已断开", self.body)
        self.assertNotIn("已取消", self.body)
        self.assertEqual(e.state()["tasks"][0]["outcome"], "error")

    def test_redaction_is_applied_to_report_fields_before_queueing(self):
        e = self.start(json.dumps(dict(passed=True, outcome="completed", result="OK sk-abcdefghijklmnop",
            review="Authorization: Bearer test-value", rework=["password=do-not-copy"])))
        self.assertEqual(e.state()["tasks"][0]["status"], "reporting")
        for word in ("abcdefghijklmnop", "test-value", "do-not-copy"):
            self.assertNotIn(word, self.body)
        self.assertIn("OK", self.body)
        self.assertNotIn("sensitive", redact("-----BEGIN OPENSSH PRIVATE KEY-----\nsensitive\n"
                                             "-----END OPENSSH PRIVATE KEY-----"))

    def test_interrupted_delegation_reports_without_replay(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "db"
        options = dict(mode="live", workspace=str(root), delegation=True, owner_binding="owner")
        key = "b" * 32
        with closing(Engine(path, bridge=Bridge(), **options)) as e:
            with e.tx():
                e.db.execute("INSERT INTO tasks(id,title,status) VALUES (?,?,'running')", (key, "verify"))
                e.db.execute("INSERT INTO delegations VALUES ('nonce',?,0)", (key,))
                e.db.execute("INSERT INTO agent_turns(task,session,scope,config) VALUES (?,?,?,'c')",
                             (key, key, e.permission_key))
        bridge = Bridge()
        for _ in range(2):
            with closing(Engine(path, bridge=bridge, **options)) as e:
                self.assertTrue(bridge.report.wait(3))
                self.assertEqual(e.state()["tasks"][0]["status"], "failed")
        self.assertEqual(len(bridge.sent), 1)
        self.assertIn("中断", bridge.sent[0][1])

    def test_missing_read_evidence_keeps_completed_answer_but_cannot_pass(self):
        events = o._Events(lambda *args: None)
        events.accept({"type": "turn.completed"})
        with self.assertRaises(o.RejectedReport) as error:
            events.finish(True, b"could not open the file")
        self.assertIn("could not open the file", str(error.exception))
        self.assertEqual(error.exception.outcome, "unverified")

    def test_cancellation_has_its_own_delivery(self):
        from threading import Event
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        active = Event()
        def runner(goal, emit, cancel, **kwargs):
            active.set()
            cancel.wait(4)
            return "obsolete result"
        e = self.enterContext(closing(Engine(root / "c.db", mode="live", workspace=str(root),
                                             bridge=Bridge(), runner=runner, delegation=True)))
        key = e.delegate("cancel", "cancel-example")["task_id"]
        self.assertTrue(active.wait(3))
        e.cancel(key)
        self.assertTrue(e.bridge.report.wait(3))
        e.pool.shutdown(wait=True)
        (_, text), = e.bridge.sent
        self.assertIn("已取消", text)
        self.assertNotIn("未通过", text)
        self.assertNotIn("obsolete result", text)
        self.assertEqual(e.state()["tasks"][0]["outcome"], "cancelled")


@skipUnless(shutil.which("codex") and importlib.util.find_spec("dots_bridge"), "requires CLI and dots-bridge")
class LoopbackDelivery(TestCase):
    def test_real_cli_and_bridge_send_one_complete_failure_and_match_reply(self):
        from tests import live_codex, test_steer_runtime

        fixture = test_steer_runtime.LoopbackTurns()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.srv.release.set()
        result = "已完成本机核对，远端访问受阻。\n" + "0123456789" * 8000 + "报告末尾"
        fixture.srv.verdict = dict(passed=False, outcome="partial", result=result,
                                   review="SSH 255，无法确认远端状态", rework=["重新检查了本机状态"])

        async def exercise(service, settings, origin, root):
            # Real loopback HTTP, fresh DB, no webhook worker or outside account.
            e = Engine(root / "new.db", mode="live", workspace=str(fixture.work),
                       bridge=DotBridge(origin, settings.api_key), delegation=True,
                       owner_binding="fixture", inbox_interval=.1)
            try:
                e.profiles.profiles["p"] = replace(fixture.profile, exposed=True)
                e.profiles.current = "p"
                e.set_permission("full", previous="read", confirm=True)
                task_id = e.delegate("本机模拟，验证汇报", "loopback-case")["task_id"]
                async with asyncio.timeout(35):
                    while not (row := await service.store.by_idempotency_key("failure-"+task_id)):
                        await asyncio.sleep(.1)
                msg = await service.get_message(row["request_id"])
                whole = msg["text"] + msg["metadata"]["report_tail"]
                for field in (result, "SSH 255", "重新检查了本机状态", "部分完成"):
                    self.assertIn(field, whole)
                self.assertIsNone(await service.store.by_idempotency_key("report-"+task_id))
                await service.reply_to_app(msg["request_id"], "本机已完成，SSH 255，远端待确认。")
                async with asyncio.timeout(8):
                    while e.state()["tasks"][0]["awaiting_report"]:
                        await asyncio.sleep(.1)
                task, = e.state()["tasks"]
                self.assertEqual((task["status"], task["outcome"]), ("failed", "partial"))
                self.assertEqual(task["events"][-1]["text"], "Dot 最终汇报\n本机已完成，SSH 255，远端待确认。")
                self.assertEqual(e.state()["messages"][-1]["kind"], "failure")
            finally:
                await asyncio.to_thread(e.close)

        asyncio.run(live_codex.main(exercise))

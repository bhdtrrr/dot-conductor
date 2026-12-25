import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import tempfile
import shutil
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from conductor import online, steering
from conductor.engine import Engine
from tests.test_online import Bridge
from tests import test_steer_runtime as runtime_tests


@skipUnless(shutil.which("codex"), "requires local Codex CLI")
class NativeSteering(TestCase):
    def test_one_real_cli_turn_from_desktop_to_local_report(self):
        fixture = runtime_tests.LoopbackTurns()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        e = self.enterContext(closing(Engine(fixture.work.parent / "test.db", mode="live",
            bridge=Bridge(), delegation=True, workspace=str(fixture.work), owner_binding="fixture")))
        self.addCleanup(fixture.srv.release.set)
        e.profiles.profiles["p"] = replace(fixture.profile, exposed=True, memory=True)
        e.profiles.current = "p"
        e.set_permission("full", previous="read", confirm=True)

        def ask(text):
            key = e.ask(text, expected_permission=e.permission, expected_revision=e.profiles.revision)
            req = "request-ask-" + key
            for _ in range(150):
                if e.awaiting_decision(req):
                    return req
                time.sleep(.02)
            self.fail("missing request")

        key = e.start_request(ask("INITIAL-GOAL"))["task_id"]
        self.assertTrue(fixture.srv.ready.wait(12))
        self.assertTrue(e.can_steer(key))
        result = steering.from_dot(e, ask("STEER-ONLY"), key, reply_open=True)
        self.assertEqual(result["status"], "accepted")
        fixture.srv.release.set()
        for _ in range(150):
            task, = e.state()["tasks"]
            if task["status"] != "running":
                break
            time.sleep(.1)
        self.assertEqual((task["status"], task["result"]), ("reporting", "steered"))
        self.assertFalse(task["can_steer"])
        self.assertEqual(e.message_page()["messages"][-1]["text"], "steered")


class SteeringTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.seen = []
        self.started = threading.Event()
        self.release = threading.Event()

        def runner(goal, emit, cancel, *, control, **options):
            emit("thread", str(uuid4()))
            emit("work", "正在核对")
            control.bind(self.seen.append)
            self.started.set()
            while not cancel.is_set() and not self.release.wait(.02):
                pass
            control.bind(None)
            emit("review", "验收通过")
            return "本地验收全文"

        self.e = e = self.enterContext(closing(Engine(
            root / "test.db", mode="live", bridge=Bridge(), delegation=True,
            workspace=str(root), owner_binding="fixture", runner=runner)))
        self.addCleanup(self.release.set)
        self.task = e.delegate("第一轮", "initial-task")["task_id"]
        self.assertTrue(self.started.wait(3))
        self.body = dict(task_id=self.task, id=uuid4().hex, text="补充要求",
                         revision=e.profiles.revision, permission=e.permission)

    def ask(self):
        e = self.e
        key = e.ask("再核实这条数据", expected_permission=e.permission,
                    expected_revision=e.profiles.revision)
        request = "request-ask-" + key
        for _ in range(150):
            if e.awaiting_decision(request):
                return request
            time.sleep(.02)
        self.fail("missing inquiry")

    def test_desktop_stays_in_one_turn_and_report_does_not_wait_for_dot(self):
        e = self.e
        state = e.state()
        task, = state["tasks"]
        self.assertTrue(task["can_steer"])
        self.assertEqual(task["stage"], "work")
        self.assertEqual(task["project"], Path(e.workspace).name)
        self.assertNotIn(e.workspace, task["project_id"])
        reply = steering.from_desktop(e, self.body)
        self.assertEqual(reply["status"], "accepted")
        self.assertTrue(steering.from_desktop(e, self.body)["duplicate"])
        self.assertEqual(self.seen, ["补充要求"])
        self.assertFalse(e.bridge.sent)
        self.release.set()
        self.assertTrue(e.bridge.report.wait(3))
        task, = e.state()["tasks"]
        self.assertEqual(task["status"], "reporting")
        self.assertFalse(task["can_steer"])
        local = e.message_page()["messages"][-1]
        self.assertEqual((local["kind"], local["text"], local["task_id"]),
                         ("local_report", "本地验收全文", self.task))
        with self.assertRaises(ValueError):
            steering.from_desktop(e, self.body | dict(id=uuid4().hex))
        e._receive(dict(kind="reply", request_id="request-report-" + self.task,
                        id="delivered", text="Dot 的汇报"))
        self.assertEqual(e.message_page()["messages"][-1]["kind"], "report")
        self.assertEqual(e.message_page()["messages"][-2], local)

    def test_long_steer_is_not_truncated(self):
        text = "追加说明"*20000 + "END"
        result = steering.from_desktop(self.e, self.body | dict(text=text))
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.seen, [text])

    def test_no_retarget_no_expansion_and_no_auto_retry(self):
        e = self.e
        for diff in [dict(task_id="anything"), dict(revision="bad"), dict(permission="full"),
                     dict(text=""), dict(text="x"*262145), dict(id="")]:
            with self.assertRaises(ValueError):
                steering.from_desktop(e, self.body | diff)
        e.pause_delegation(True)
        self.assertFalse(e.can_steer(self.task))
        with self.assertRaises(ValueError):
            steering.from_desktop(e, self.body)
        e.pause_delegation(False)
        sender = mock.Mock(side_effect=ValueError("PRIVATE"))
        with e.lock:
            e.steers[self.task] = sender
        result = steering.from_desktop(e, self.body)
        self.assertEqual(result["status"], "unconfirmed")
        self.assertTrue(steering.from_desktop(e, self.body)["duplicate"])
        with self.assertRaises(ValueError):
            steering.from_desktop(e, self.body | dict(text="different"))
        self.assertNotIn("PRIVATE", str(e.state()))
        sender.assert_called_once()
        self.assertFalse(self.seen)
        e.cancel(self.task)
        self.assertFalse(e.can_steer(self.task))

    def test_request_cannot_race_a_new_task_or_another_steer(self):
        e = self.e
        req = self.ask()
        arrived = threading.Event()
        release = threading.Event()

        def wait(text):
            self.seen.append(text)
            arrived.set()
            release.wait(4)

        with e.lock:
            e.steers[self.task] = wait
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(steering.from_dot, e, req, self.task, reply_open=True,
                                 acknowledgement="已经转交。")
            try:
                self.assertTrue(arrived.wait(2))
                self.assertFalse(e.state()["tasks"][0]["can_steer"])
                self.assertEqual(steering.from_dot(e, req, self.task, reply_open=False)["status"], "sending")
                with self.assertRaises(ValueError):
                    e.start_request(req)
                self.assertNotIn("已经转交。", str(e.message_page()))
                self.assertFalse(future.done())
            finally:
                release.set()
            self.assertEqual(future.result()["status"], "accepted")
        self.assertTrue(steering.from_dot(e, req, self.task, reply_open=False)["duplicate"])
        self.assertEqual(self.seen, ["再核实这条数据"])
        self.assertEqual(e.message_page()["messages"][-1]["text"], "已经转交。")
        self.assertEqual(len(e.state()["tasks"]), 1)
        self.assertEqual(e.db.execute("SELECT count(*) FROM delegations").fetchone()[0], 1)

    def test_only_owner_pending_original_text(self):
        e = self.e
        req = self.ask()
        with self.assertRaises(ValueError):
            steering.from_dot(e, req, self.task, reply_open=False)
        with e.tx():
            e.db.execute("UPDATE inquiries SET session='pinned-elsewhere'")
        with self.assertRaises(ValueError):
            steering.from_dot(e, req, self.task, reply_open=True)
        e._receive(dict(kind="reply", request_id=req, text="已回复", id="reply"))
        with self.assertRaises(ValueError):
            steering.from_dot(e, req, self.task, reply_open=True)
        req = self.ask()
        with e.tx():
            e.db.execute("UPDATE pending SET sent=0")
        with self.assertRaises(ValueError):
            steering.from_dot(e, req, self.task, reply_open=True)
        self.assertFalse(self.seen)

    def test_mcp_tool_validates_subscription_and_bridge_reply(self):
        try:
            from fastmcp import FastMCP
            from fastmcp.exceptions import ToolError
        except ImportError:
            self.skipTest("requires dots-bridge")
        req = self.ask()
        bridge = SimpleNamespace(get_message=mock.AsyncMock(return_value=dict(reply_status="pending")))

        async def exercise():
            mcp = FastMCP("test")
            app = SimpleNamespace(state=SimpleNamespace(mcp=mcp, bridge=bridge))
            online.attach_tools(app, self.e, object())
            tool = await mcp.local_provider.get_tool("send_agent_message")
            self.assertEqual(set(tool.parameters["properties"]), {"request_id", "task_id", "acknowledgement"})
            with mock.patch.object(online, "authorize") as auth, mock.patch.object(online, "subscription") as expiry:
                expiry.return_value = 0
                with self.assertRaises(ToolError):
                    await tool.fn(req, self.task)
                expiry.return_value = time.time() + 60
                bridge.get_message.return_value = dict(reply_status="replied")
                with self.assertRaises(ToolError):
                    await tool.fn(req, self.task)
                bridge.get_message.return_value = dict(reply_status="pending")
                result = await tool.fn(req, self.task)
                self.assertEqual(result["status"], "accepted")
                self.assertEqual(auth.call_args.kwargs["expected_binding"], "fixture")
        with mock.patch("fastmcp.server.dependencies.get_access_token", return_value=object()):
            asyncio.run(exercise())
        self.assertEqual(self.seen, ["再核实这条数据"])

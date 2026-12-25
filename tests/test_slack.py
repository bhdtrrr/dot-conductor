"""No Slack account, model or public bridge is used in these tests."""
from contextlib import closing
import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
from unittest import mock, TestCase, skipUnless
from uuid import uuid4

from conductor.engine import Engine
from conductor import online
from conductor.slack import Destination, SlackError, slack_api
from tests.test_online import Bridge


TEAM, DM, ME, DOT = "T0000001", "D0000002", "U0000003", "U0000004"
LINK = f"https://app.slack.com/client/{TEAM}/{DM}"
TOKEN = "xoxp-" + uuid4().hex
ROOT = "1800000000.000001"


def entry(ts, text, user=DOT, **kw):
    return dict(type="message", user=user, text=text, ts=ts, thread_ts=ROOT) | kw


class SlackAPI(TestCase):
    @mock.patch("conductor.slack.slack_api")
    def test_explicit_mention_only_allows_pinned_peer(self, api):
        dest = Destination(TEAM, DM, ME, DOT, TOKEN)
        api.return_value = dict(channel=DM, ts=ROOT, message={"user": ME})
        dest.post("@Dot hello <@other> <!channel>", "")
        self.assertEqual(api.call_args.kwargs["text"], f"<@{DOT}> hello &lt;@other&gt; &lt;!channel&gt;")
        self.assertTrue(api.call_args.kwargs["mrkdwn"])
        dest.post("test @Dot later", "")
        self.assertFalse(api.call_args.kwargs["mrkdwn"])
        self.assertEqual(api.call_args.kwargs["text"], "test @Dot later")

    def test_fixed_origin_and_redacted_errors(self):
        with mock.patch("conductor.slack.HTTPSConnection") as conn:
            res = conn.return_value.getresponse.return_value
            res.status = 429
            res.getheader.return_value = "31"
            with self.assertRaises(SlackError) as caught:
                slack_api(TOKEN, "conversations.replies", channel=DM)
            self.assertEqual(caught.exception.delay, 31)
            conn.assert_called_with("slack.com", timeout=7)
            self.assertNotIn(TOKEN, conn.return_value.request.call_args.args[1])
            res.status = 302
            with self.assertRaisesRegex(SlackError, "302"):
                slack_api(TOKEN, "auth.test")
            res.status = 200
            res.read.return_value = json.dumps({"ok": False, "error": TOKEN}).encode()
            with self.assertRaises(SlackError) as caught:
                slack_api(TOKEN, "auth.test")
            self.assertNotIn(TOKEN, str(caught.exception))

    @mock.patch("conductor.slack.slack_api")
    def test_restrict_recipient_before_posts(self, api):
        for link, token in [(LINK.replace("/D", "/C"), TOKEN), (LINK, TOKEN.replace("xoxp", "xoxb")),
                            (LINK.replace(".com/", ".com.evil/"), TOKEN)]:
            with self.assertRaises(SlackError):
                Destination.verify(link, token)
        api.assert_not_called()
        for team, meta in [("T0000009", {}), (TEAM, dict(is_im=False, id=DM, user=DOT)),
                           (TEAM, dict(is_im=True, id=DM, user=ME)),
                           (TEAM, dict(is_im=True, id=DM, user=DOT, is_ext_shared=True))]:
            api.side_effect = [dict(team_id=team, user_id=ME), dict(channel=meta)]
            with self.assertRaises(SlackError):
                Destination.verify(LINK, TOKEN)
        self.assertNotIn("chat.postMessage", [c.args[1] for c in api.call_args_list])

    @skipUnless(os.name == "nt", "Windows credential store")
    def test_windows_protection(self):
        from conductor.profiles import _dpapi
        dest = Destination(TEAM, DM, ME, DOT, TOKEN)
        sealed = _dpapi(TOKEN.encode(), dest.binding("a"))
        self.assertNotIn(TOKEN.encode(), sealed)
        self.assertEqual(_dpapi(sealed, dest.binding("a"), decrypt=True), TOKEN.encode())
        with self.assertRaises(ValueError):
            _dpapi(sealed, dest.binding("b"), decrypt=True)


class SlackChannel(TestCase):
    def setUp(self):
        self.worker_errors = self.enterContext(mock.patch.object(threading, "excepthook"))
        self.addCleanup(self.worker_errors.assert_not_called)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "online.sqlite"
        self.calls, self.messages, self.posts = [], [], []
        self.error = None
        self.api = self.enterContext(mock.patch("conductor.slack.slack_api", side_effect=self.call))
        self.enterContext(mock.patch("conductor.slack._dpapi", side_effect=lambda raw, *_a, **_k: raw[::-1]))

    def call(self, token, method, **data):
        self.assertEqual(token, TOKEN)
        if method == "auth.test":
            return dict(team_id=TEAM, user_id=ME)
        self.assertEqual(data["channel"], DM)
        if method == "conversations.info":
            return dict(channel=dict(id=DM, user=DOT, is_im=True))
        if method == "conversations.history":
            return dict(messages=[])
        if method == "chat.postMessage":
            self.posts.append(data)
            if self.error:
                raise self.error
            ts = ROOT if len(self.posts) == 1 else "1800000001.000002"
            return dict(channel=DM, ts=ts, message=dict(user=ME, thread_ts=data.get("thread_ts")))
        self.assertEqual(method, "conversations.replies")
        self.assertEqual(data["ts"], ROOT)
        return dict(messages=list(self.messages))

    def engine(self, owner="mine"):
        def run(goal, emit, cancel, **kw):
            self.calls.append(goal)
            emit("thread", str(uuid4()))
            return "checked"
        return Engine(self.path, mode="live", delegation=True, bridge=Bridge(), runner=run,
                      workspace=str(self.path.parent), owner_binding=owner)

    def connect(self, e):
        e.configure_slack(dict(action="connect", revision="bridge", link=LINK, token=TOKEN))
        self.assertTrue(e.state()["remote"]["slack"]["active"])
        self.assertNotIn(TOKEN, json.dumps(e.state()))
        self.assertNotIn(TOKEN, repr(e.slack.dest))
        self.assertNotIn(TOKEN.encode(), self.path.read_bytes())
        self.assertFalse(self.posts)

    def ask(self, e, text="hello", **kw):
        return e.ask(text, expected_permission=e.permission, expected_revision=e.profiles.revision,
                     channel_revision=e.slack.revision, **kw)

    def wait_for(self, e, predicate):
        with e.changed:
            self.assertTrue(e.changed.wait_for(predicate, timeout=6))

    def test_continuous_input_only_pinned_replies_once(self):
        with closing(self.engine()) as e:
            self.connect(e)
            with self.assertRaisesRegex(ValueError, "消息通道已变更"):
                e.ask("stale", expected_permission="read", expected_revision=e.profiles.revision)
            a, b = self.ask(e, "<@someone> &"), self.ask(e, "more")
            self.wait_for(e, lambda: e.slack.public()["sent"] == [a, b])
            self.assertNotIn("thread_ts", self.posts[0])
            self.assertFalse(self.posts[0]["unfurl_links"])
            self.assertIn("&lt;@someone&gt; &amp;", self.posts[0]["text"])
            self.assertEqual(self.posts[1]["thread_ts"], ROOT)
            req = e.slack.posts(True)[0]["request"]
            e._receive(dict(kind="reply", request_id=req, id="fake", text="not a Slack reply"))
            self.assertTrue(e.awaiting_decision(req))
            self.messages.extend([entry(ROOT, "root", ME), entry("1800000001.000002", "more", ME),
                entry("1800000002.000003", "foreign", "U0000009"),
                entry("1800000003.000003", "other", thread_ts="1800000001.000000"),
                entry("1800000004.000004", "delegate_to_codex &amp; &lt;test&gt;"),
                entry("1800000004.000004", "dupe"), entry("1800000005.000008", "second")])
            self.wait_for(e, lambda: not e.state()["remote"]["waiting"])
            self.assertEqual([r["text"] for r in e.state()["messages"] if r["role"] == "dot"],
                             ["delegate_to_codex & <test>", "second"])
            self.assertEqual(e.slack.public()["timing"]["slack_ms"], 4000)
            self.assertFalse(e.bridge.sent)
            self.assertFalse(self.calls)
            with self.assertRaises(ValueError):
                e.start_request(req)

    def test_posted_id_only_owner_mcp_can_start_report_uses_bridge(self):
        with closing(self.engine()) as e:
            self.connect(e)
            key = self.ask(e, "original goal")
            self.wait_for(e, lambda: e.slack.public()["sent"] == [key])
            req = e.slack.posts(True)[0]["request"]
            self.assertIn(req, self.posts[0]["text"])
            with self.assertRaises(ValueError):
                e.delegate("different goal", req)
            self.assertTrue(e.slack_request(req))
            self.assertFalse(e.start_request(req)["duplicate"])
            self.assertTrue(e.start_request(req)["duplicate"])
            self.assertTrue(e.bridge.report.wait(5))
            self.assertFalse(e.slack_request(req))
            self.assertEqual(self.calls, ["original goal"])
            self.assertEqual([i for i, _ in e.bridge.sent], ["report-" + key])
            self.assertEqual(len(self.posts), 1)
            e._receive(dict(id="final", kind="reply", request_id="request-report-" + key, text="finished"))
            self.assertEqual(e.state()["tasks"][0]["status"], "done")

    def test_real_tool_checks_owner_and_uses_slack_pending_not_bridge_event(self):
        try:
            from fastmcp import FastMCP
            from fastmcp.exceptions import ToolError
        except ImportError:
            self.skipTest("run inside bridge virtual environment")

        async def verify(e, req):
            mcp = FastMCP("slack-test")
            app = SimpleNamespace(state=SimpleNamespace(mcp=mcp, bridge=object()))
            with mock.patch("fastmcp.server.dependencies.get_access_token", return_value=None):
                online.attach_tools(app, e, object())
                tool = await mcp.local_provider.get_tool("start_conductor_request")
                with self.assertRaises(ToolError):
                    await tool.fn(req)
                with mock.patch.object(online, "authorize"), mock.patch.object(
                        online, "subscription", return_value=4_000_000_000):
                    with self.assertRaises(ToolError):
                        await tool.fn("slack-" + uuid4().hex)
                    self.assertFalse((await tool.fn(req))["duplicate"])
                    self.assertTrue((await tool.fn(req))["duplicate"])

        with closing(self.engine()) as e:
            self.connect(e)
            key = self.ask(e, "use this message only")
            self.wait_for(e, lambda: e.slack.public()["sent"] == [key])
            asyncio.run(verify(e, e.slack.posts(True)[0]["request"]))
            self.assertTrue(e.bridge.report.wait(5))
            self.assertEqual(self.calls, ["use this message only"])

    def test_paused_send_omits_request_and_cannot_be_redeemed(self):
        with closing(self.engine()) as e:
            self.connect(e)
            e.pause_delegation(True)
            key = self.ask(e)
            self.wait_for(e, lambda: e.slack.public()["sent"] == [key])
            req = e.slack.posts(True)[0]["request"]
            self.assertNotIn(req, self.posts[0]["text"])
            e.pause_delegation(False)
            with self.assertRaises(ValueError):
                e.start_request(req)
            self.assertFalse(self.calls)

    def test_restart_cancel_pause_and_fallback(self):
        with closing(self.engine()) as e:
            self.connect(e)
            key = self.ask(e)
            self.wait_for(e, lambda: e.slack.public()["sent"] == [key])
            req = e.slack.posts(True)[0]["request"]
        with closing(self.engine()) as e:
            self.assertTrue(e.slack_request(req))
            with self.assertRaises(ValueError):
                e.configure_slack(dict(action="bridge", revision=e.slack.revision))
            e.pause_delegation(True)
            with self.assertRaises(ValueError):
                e.start_request(req)
            e.cancel(key)
            with self.assertRaises(ValueError):
                e.start_request(req)
            e.configure_slack(dict(action="reset", revision=e.slack.revision))
            self.assertFalse(e.slack.public()["threaded"])
            e.configure_slack(dict(action="bridge", revision=e.slack.revision))
            self.ask(e)
            self.assertTrue(e.bridge.report.wait(3))
            self.assertTrue(e.bridge.sent[0][0].startswith("ask-"))
            self.assertEqual(len(self.posts), 1)
            e.configure_slack(dict(action="forget", revision=e.slack.revision))
            self.assertIsNone(e.slack.channel())

    def test_post_failure_no_resend_or_cross_channel_fallback(self):
        with closing(self.engine()) as e:
            self.connect(e)
            self.error = SlackError("timeout", 1)
            self.ask(e)
            self.wait_for(e, lambda: not e.state()["remote"]["waiting"])
            self.assertIn("未自动重发", e.state()["messages"][-1]["text"])
            self.assertFalse(e.bridge.sent)
            self.assertEqual(len(self.posts), 1)
        with closing(self.engine("other")) as e:
            self.assertFalse(e.slack.public()["active"])
            self.assertFalse(e.slack.public()["configured"])

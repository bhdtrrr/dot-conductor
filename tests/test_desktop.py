"""Exercise the desktop HTTP contract without a GUI, accounts or external traffic."""
from http.client import HTTPConnection
from pathlib import Path
import base64
import json
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zlib

from conductor.engine import Engine
from conductor.server import DesktopServer
from conductor.__main__ import one_instance


class DesktopTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(home, 'test.sqlite')
        self.engine = Engine(self.path)
        self.addCleanup(self.engine.close)
        self.srv = self.enterContext(DesktopServer(self.engine))
        thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.srv.shutdown)
        self.path_once = self.srv.start_path
        status, headers, _ = self.call(self.path_once, cookie='')
        self.assertEqual(status, 303)
        self.cookie = headers["Set-Cookie"].split(";")[0]

    def call(self, path, payload=None, **headers):
        conn = HTTPConnection('127.0.0.1', self.srv.server_port, timeout=3)
        try:
            body = json.dumps(payload) if payload is not None else None
            base = {'X-Conductor': '1', 'Content-Type': 'application/json',
                    'cookie': getattr(self, 'cookie', '')}
            conn.request("POST" if body else "GET", path, body, base | headers)
            res = conn.getresponse()
            raw = res.read()
            return res.status, res.headers, json.loads(raw) if raw and 'json' in res.headers['Content-Type'] else raw
        finally:
            conn.close()

    def test_window_entry_and_assets(self):
        self.assertEqual(self.call(self.path_once, cookie='')[0], 403)
        for path in ('/', '/app.js', '/display.js', '/profiles.js', '/direct.js', '/history.js', '/style.css', '/icon.svg',
                     '/appearance.js', '/appearance.css', '/motion.css'):
            code, headers, data = self.call(path)
            self.assertEqual(code, 200)
            self.assertTrue(data)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.call('/../engine.py')[0], 404)

    def test_only_batch_history_accepts_a_list_of_string_records(self):
        batch = dict(action="share_many", confirm="share_many", items=[{"thread":"1"}, {"thread":"2"}])
        with patch.object(self.engine, "history", return_value={"count": 2}) as history:
            self.assertEqual(self.call("/api/history", batch)[2], {"count": 2})
            for change in (dict(action="share"), dict(items=[["1"]]), dict(items=[{"key":1}]),
                           dict(items=[{"key":{}}]), dict(another=[])):
                self.assertEqual(self.call("/api/history", batch | change)[0], 400)
            self.assertEqual(self.call("/api/chat", batch)[0], 400)
            self.assertEqual(self.call("/api/history", batch, Origin="https://other.test")[0], 403)
            history.assert_called_once_with(batch)

    def test_denies_other_origins_and_invalid_messages(self):
        for params in [{'cookie': ''}, {'Host': 'other.test'}, {'Origin': 'https://other.test'},
                       {'X-Conductor': '0'}]:
            self.assertEqual(self.call('/api/goals', {'text': 'unwanted'}, **params)[0], 403)
            self.assertEqual(self.call('/api/direct', {'text': 'unwanted'}, **params)[0], 403)
            self.assertEqual(self.call('/api/steer', {'text': 'unwanted'}, **params)[0], 403)
            self.assertEqual(self.call('/api/session-title', {'session_key': 'bad', 'title': 'x'}, **params)[0], 403)
            self.assertEqual(self.call('/api/history', {'action': 'list'}, **params)[0], 403)
            self.assertEqual(self.call('/api/messages', {'before': 'id'}, **params)[0], 403)
            self.assertEqual(self.call('/api/display', {'scale':'125', 'width':'440', 'height':'90'}, **params)[0], 403)
            self.assertEqual(self.call('/api/appearance', {'theme':'cute', 'avatar':''}, **params)[0], 403)
        self.assertEqual(self.call('/api/history', {'action': 'list'})[0], 400)
        for bad in ([], {}, {'text': ' '}, {'text': 'x'*262145}, {'text': None}, {'text': '\ud800'}):
            self.assertEqual(self.call('/api/chat', bad)[0], 400)
        self.assertFalse(self.engine.state()['tasks'])
        self.assertFalse(self.engine.state()['messages'])

    def test_session_title_is_local_persistent_and_resettable_for_legacy_tasks(self):
        with self.engine.tx():
            self.engine.db.executemany("INSERT INTO tasks(id,title,status) VALUES (?,?,'done')",
                                       [("a", "first"), ("旧任务 2", "second")])
        before = self.call("/api/state")[2]
        first, second = before["tasks"]
        self.assertNotEqual(first["session_key"], second["session_key"])
        self.assertEqual(before["session_key"], "")
        self.assertEqual(before["session_tasks"], [])
        key = first["session_key"]
        self.assertTrue(key.isascii())
        headers = {"X-Conductor-Session": key}
        self.assertEqual(self.call("/api/state", **headers)[2]["session_tasks"], [first])
        invalid = self.call("/api/state", **{"X-Conductor-Session": "unknown"})[2]
        self.assertEqual(invalid["session_key"], "")
        self.assertEqual(invalid["session_tasks"], [])
        body = dict(session_key=key, title="  自定义名称  ")
        for item in [{}, dict(title="bad"), dict(session_key=key), body | dict(session_key="unknown"),
                     body | dict(title="x" * 81), body | dict(title="a\nb"), body | dict(title="bad\x00"),
                     body | dict(title=None), body | dict(scope="bad")]:
            self.assertEqual(self.call("/api/session-title", item)[0], 400)
        code, _, result = self.call("/api/session-title", body)
        self.assertEqual(code, 200)
        self.assertEqual(result["session_custom_title"], "自定义名称")
        state = self.call("/api/state", **headers)[2]
        self.assertGreater(state["state_revision"], before["state_revision"])
        self.assertEqual(state["session_key"], key)
        self.assertEqual(state["session_tasks"][0]["session_title"], "自定义名称")
        self.assertEqual(state["tasks"][1], second)
        self.assertEqual(state["tasks"][0]["title"], "second")
        other = Engine(self.path)
        try:
            self.assertEqual(other.state(session_key=key)["session_tasks"], state["session_tasks"])
        finally:
            other.close()
        self.assertEqual(self.call("/api/session-title", body | dict(title=""))[0], 200)
        self.assertEqual(self.call("/api/state", **headers)[2]["session_tasks"], [first])

    def test_appearance_persists_without_polling_the_whole_image(self):
        def chunk(name, content):
            return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(bytes(128 * 513))) + chunk(b"IEND", b""))
        image = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        old = self.call("/api/state")[2]
        self.assertEqual(old["appearance"], dict(theme="fresh", avatar=""))
        settings = dict(theme="cute", avatar=image)
        self.assertEqual(self.call("/api/appearance", settings)[0], 200)

        def poll(state):
            return self.call("/api/state", **{"X-Appearance-Revision":state["appearance_revision"]})[2]
        updated = poll(old)
        self.assertEqual(updated["appearance"], settings)
        self.assertIsNone(poll(updated)["appearance"])
        self.assertEqual(updated["display"], old["display"])
        self.assertFalse(updated["messages"])
        again = Engine(self.path)
        try:
            self.assertEqual(again.state()["appearance"], settings)
        finally:
            again.close()
        self.assertEqual(self.call("/api/appearance", old["appearance"])[0], 200)
        self.assertEqual(poll(updated)["appearance"], old["appearance"])

    def test_appearance_rejects_external_and_invalid_images(self):
        values = dict(theme="fresh", avatar="")
        for avatar in ("https://example.com/avatar.png", "file:///a.png", "data:image/svg+xml;base64,abc",
                       "data:image/png;base64,broken", "data:image/png;base64,aGVsbG8=", "A"*160000):
            self.assertEqual(self.call("/api/appearance", values | {"avatar": avatar})[0], 400)
        for data in ({"theme": "cute"}, values | {"theme": "unknown"}, values | {"permission": "full"}):
            self.assertEqual(self.call("/api/appearance", data)[0], 400)
        self.assertEqual(self.call("/api/state")[2]["appearance"], values)

    def test_display_preferences_persist_separately_from_task_state(self):
        defaults = dict(scale=100, width=0, height=100)
        self.assertEqual(self.call('/api/state')[2]['display'], defaults)
        values = dict(scale=125, width=489, height=80)
        self.assertEqual(self.call('/api/display', {k:str(v) for k,v in values.items()})[0], 200)
        again = Engine(self.path)
        try:
            self.assertEqual(again.state()['display'], values)
            self.assertEqual(again.state()['permission'], 'read')
            self.assertFalse(again.state()['tasks'])
        finally:
            again.close()
        self.assertEqual(self.call('/api/display', {k:str(v) for k,v in defaults.items()})[0], 200)
        self.assertEqual(self.call('/api/state')[2]['display'], defaults)

    def test_display_rejects_bad_ranges_and_other_settings(self):
        values = dict(scale='100', width='0', height='100')
        for invalid in [dict(scale='79'), dict(scale='155'), dict(scale='101'), dict(width='279'),
                        dict(width='1201'), dict(height='101'), dict(height='0'), dict(height='abc'),
                        dict(permission='full')]:
            self.assertEqual(self.call('/api/display', values | invalid)[0], 400)
        self.assertEqual(self.call('/api/state')[2]['display'], dict(scale=100, width=0, height=100))

    def test_message_history_keeps_all_roles_and_stable_pages(self):
        with self.engine.tx():
            for n in range(605):
                self.engine._msg(("user", "system", "dot")[n % 3], str(n))
        latest = self.call("/api/state")[2]
        self.assertEqual(len(latest["messages"]), 300)
        self.assertTrue(latest["has_older"])
        with self.engine.tx():
            self.engine._msg("dot", "new arrival", "report")
        def earlier(page):
            return self.call("/api/messages", {"before": page["messages"][0]["id"]})[2]
        middle = earlier(latest)
        oldest = earlier(middle)
        self.assertTrue(middle["has_older"])
        self.assertFalse(oldest["has_older"])
        history = oldest["messages"] + middle["messages"] + latest["messages"]
        self.assertEqual([item["text"] for item in history], [str(n) for n in range(605)])
        self.assertEqual({item["role"] for item in history}, {"user", "dot", "system"})
        self.assertEqual(self.call("/api/messages", {})[0], 400)

    def test_historical_codex_context_is_excluded_before_paging(self):
        with self.engine.tx():
            self.engine._msg("dot", "same words", "goal")
            self.engine._msg("dot", "same words", "chat")
            for n in range(300):
                self.engine._msg("user", str(n))
                self.engine._msg("dot", "instructions for Codex", "goal")
        latest = self.call("/api/state")[2]
        self.assertEqual([m["text"] for m in latest["messages"]], [str(n) for n in range(300)])
        self.assertTrue(latest["has_older"])
        first = latest["messages"][0]["id"]
        older = self.call("/api/messages", {"before": first})[2]
        self.assertEqual([(m["kind"], m["text"]) for m in older["messages"]], [("chat", "same words")])
        self.assertFalse(older["has_older"])
        self.assertEqual(self.engine.db.execute("SELECT count(*) FROM messages WHERE kind='goal'").fetchone()[0], 301)

    def test_slack_setup_is_loopback_authenticated_and_never_echoes_secrets(self):
        from tests.test_online import Bridge
        from tests.test_slack import LINK, TOKEN, TEAM, DM, ME, DOT
        from conductor.slack import Destination
        config = dict(action="connect", link=LINK, token=TOKEN, revision="bridge")
        self.assertEqual(self.call("/api/slack", config)[0], 400)
        e = Engine(self.path.with_suffix(".live"), mode="live", workspace=str(self.path.parent),
                   bridge=Bridge(), delegation=True, runner=Mock(return_value="verified"))
        self.srv.engine = e
        self.addCleanup(e.close)
        with patch.object(Destination, "verify", return_value=Destination(TEAM, DM, ME, DOT, TOKEN)) as verify, \
                patch("conductor.slack._dpapi", return_value=b"protected"):
            for headers in ({"cookie": ""}, {"X-Conductor": "0"}, {"Origin": "https://other.test"}):
                self.assertEqual(self.call("/api/slack", config, **headers)[0], 403)
            verify.assert_not_called()
            self.assertEqual(self.call("/api/slack", config)[2], {"ok": True})
            state = self.call("/api/state")[2]
            self.assertTrue(state["remote"]["slack"]["active"])
            self.assertNotIn(TOKEN, json.dumps(state))
            self.assertEqual(self.call("/api/ask", dict(text="stale", permission="read",
                                                       revision="initial"))[0], 400)
            self.assertFalse(e.bridge.sent)

    def test_desktop_only_direct_chat(self):
        from tests.test_online import Bridge
        from uuid import uuid4
        thread = str(uuid4())
        def runner(goal, emit, cancel, **options):
            emit("thread", thread)
            return "reply to " + ("first" if "dot_context" in goal else goal)
        e = Engine(self.path.with_suffix(".live"), mode="live", workspace=str(self.path.parent),
                   bridge=Bridge(), delegation=True, runner=runner)
        self.srv.engine = e
        self.addCleanup(e.close)
        e.delegate("first", "seed-task", context="private Dot instructions")
        with e.changed:
            self.assertTrue(e.changed.wait_for(lambda: not e.cancels, timeout=4))
        task, = self.call("/api/state")[2]["tasks"]
        request = dict(task=task["id"], session_key=task["session_key"])
        self.assertEqual(self.call("/api/handoff", request, cookie="")[0], 403)
        self.assertEqual(self.call("/api/handoff", request | {"session_key": "wrong"})[0], 400)
        self.assertEqual(self.call("/api/handoff", request)[2],
                         {"context": "private Dot instructions", "recovered": False})
        data = dict(id=uuid4().hex, session_key=task["session_key"], parent=task["id"],
                    text="chat", permission="read", revision="initial")
        self.assertEqual(self.call("/api/direct", data, cookie="")[0], 403)
        self.assertEqual(self.call("/api/direct", data | dict(parent=""))[0], 400)
        status, _, receipt = self.call("/api/direct", data)
        self.assertEqual(status, 202)
        self.assertTrue(self.call("/api/direct", data)[2]["duplicate"])
        e.pool.shutdown(wait=True)
        messages = self.call("/api/state", **{"X-Conductor-Session":task["session_key"]})[2]
        latest, first = messages["session_tasks"]
        self.assertEqual((latest["id"], latest["result"]), (receipt["id"], "reply to chat"))
        self.assertEqual(first["id"], task["id"])
        self.assertEqual(first["handoff"], {"origin": "dot", "background": "saved"})
        self.assertNotIn("private Dot instructions", str(messages))
        self.assertNotIn("handoff", latest)
        self.assertEqual(self.call("/api/handoff", request | {"task": receipt["id"]})[0], 400)
        self.assertNotIn("reply to chat", str(messages["messages"]))

    def test_authenticated_unified_composer(self):
        from tests.test_online import Bridge
        data = dict(text="长消息"*30000, permission="read", revision="initial")
        self.assertEqual(self.call("/api/ask", data)[0], 400)
        e = Engine(self.path.with_suffix(".live"), mode="live", workspace=str(self.path.parent),
                   bridge=Bridge(), delegation=True, runner=Mock(return_value="verified"))
        self.srv.engine = e
        self.addCleanup(e.close)
        self.assertEqual(self.call("/api/ask", data, cookie="")[0], 403)
        self.assertEqual(self.call("/api/ask", data | {"revision": "old"})[0], 400)
        self.assertEqual(self.call("/api/ask", data | {"permission": "full"})[0], 400)
        status, _, result = self.call("/api/ask", data)
        self.assertEqual(status, 202)
        state = self.call("/api/state")[2]
        self.assertIn(result["id"], state["remote"]["waiting"])
        self.assertFalse(state["tasks"])
        self.assertEqual(self.call("/api/cancel", result)[0], 200)
        self.assertFalse(self.call("/api/state")[2]["remote"]["waiting"])

    def test_demo_cancel_and_chat(self):
        code, _, result = self.call('/api/goals', {'text': '检查资源冲突'})
        self.assertEqual(code, 202)
        self.assertEqual(self.call('/api/chat', {'text': '还在跑吗？'})[0], 202)
        state = self.call('/api/state')[2]
        self.assertEqual(state['mode'], 'demo')
        self.assertIn('1 项', state['messages'][-1]['text'])
        self.assertEqual(self.call('/api/cancel', result)[0], 200)
        self.assertEqual(self.call('/api/cancel', result)[0], 400)
        self.assertEqual(self.call('/api/state')[2]['tasks'][0]['status'], 'cancelled')

    def test_local_hint_is_empty_and_authenticated(self):
        self.engine.prepare_link = Mock()
        for headers in ({"cookie": ""}, {"X-Conductor": "0"}, {"Origin": "https://other.test"}):
            self.assertEqual(self.call("/api/prepare", {}, **headers)[0], 403)
        self.assertNotEqual(self.call("/api/prepare", {"text": "draft"})[0], 200)
        self.engine.prepare_link.assert_not_called()
        self.assertEqual(self.call("/api/prepare", {})[0], 200)
        self.engine.prepare_link.assert_called_once_with()
        self.assertFalse(self.engine.state()["messages"])

    def test_state_wait_releases_lock_and_wakes_all_windows_after_commit(self):
        from concurrent.futures import ThreadPoolExecutor
        state = self.call("/api/state")[2]
        headers = {"X-Wait-Revision": str(state["state_revision"])}
        self.assertEqual(self.call("/api/state", cookie="", **headers)[0], 403)
        with ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(self.call, "/api/state", **headers) for _ in range(2)]
            time.sleep(.08)
            self.assertFalse(any(f.done() for f in requests))
            with self.engine.tx():
                self.engine._msg("dot", "arrival")
            for request in requests:
                latest = request.result(timeout=2)[2]
                self.assertGreater(latest["state_revision"], state["state_revision"])
                self.assertEqual(latest["messages"][-1]["text"], "arrival")
        # A change in the gap between requests must not cost another timeout.
        self.assertEqual(self.call("/api/state", **headers)[2]["state_revision"], latest["state_revision"])

    def test_profile_settings_are_local_and_stale_goals_are_rejected(self):
        e = Engine(self.path.with_suffix(".local"), mode="codex", workspace=str(self.path.parent),
                   runner=Mock(return_value="verified"))
        self.srv.engine = e
        self.addCleanup(e.close)
        data = dict(action="save", revision="initial", provider="account", name="自选",
                    model="test-model", effort="high", context="65536")
        for headers in ({"cookie": ""}, {"Origin": "https://other.test"}, {"X-Conductor": "0"}):
            self.assertEqual(self.call("/api/profiles", data, **headers)[0], 403)
        self.assertEqual(self.call("/api/profiles", data)[0], 200)
        catalog = self.call("/api/state")[2]["profiles"]
        selected = catalog["items"][1]["id"]
        self.assertEqual(self.call("/api/profiles", {"action":"select", "id":selected,
                         "revision":catalog["revision"]})[0],200)
        self.assertEqual(self.call("/api/goals", {"text":"old","revision":catalog["revision"]})[0],400)
        current = self.call("/api/state")[2]["profiles"]
        self.assertEqual(self.call("/api/goals", {"text":"new","revision":current["revision"]})[0],202)
        e.pool.shutdown(wait=True)
        self.assertEqual(e.runner.call_args.kwargs["profile"].id,selected)
        self.assertEqual(self.call("/api/state")[2]["tasks"][0]["profile"]["context"],65536)

    def test_local_probe_metrics_and_mode_validation(self):
        from unittest.mock import patch
        e = Engine(self.path.with_suffix(".local"), mode="codex", workspace=str(self.path.parent))
        self.srv.engine = e
        self.addCleanup(e.close)
        data = dict(action="test", revision="initial", provider="account", name="本机", test_mode="full")
        with patch("conductor.orchestrator._process") as process:
            self.assertEqual(self.call("/api/profiles", data, cookie="")[0], 403)
            self.assertEqual(self.call("/api/profiles", data | {"test_mode":"other"})[0], 400)
            process.assert_not_called()
        metrics = dict(mode="full", elapsed_ms=1800, usage=dict(input_tokens=200,output_tokens=12))
        with patch("conductor.engine.probe_profile", return_value=metrics) as probe:
            status, _, result = self.call("/api/profiles", data)
            self.assertEqual(status, 200)
            self.assertEqual(result, {"ok":True, "test":metrics})
            self.assertEqual(probe.call_args.args[1], "full")

    def test_permissions_require_authenticated_local_window_and_explicit_choice(self):
        path = "/api/permissions"
        data = dict(level="full", previous="read", confirm="full")
        self.assertEqual(self.call(path, data)[0], 400)
        e = Engine(self.path.with_suffix(".local"), mode="codex", workspace=str(self.path.parent),
                   runner=Mock(return_value="verified"))
        self.srv.engine = e
        self.addCleanup(e.close)
        for headers in ({"cookie": ""}, {"Origin": "https://other.test"}, {"X-Conductor": "0"}):
            self.assertEqual(self.call(path, data, **headers)[0], 403)
        for changes in ({"level": "other"}, {"previous":"workspace"}, {"confirm":""}):
            self.assertEqual(self.call(path, data | changes)[0], 400)
        self.assertEqual(self.call("/api/state")[2]["permission"], "read")
        self.assertEqual(self.call(path, data)[0], 200)
        self.assertEqual(self.call("/api/state")[2]["permission"], "full")
        self.assertEqual(self.call("/api/goals", {"text": "stale", "permission": "read"})[0], 400)
        self.assertEqual(self.call("/api/goals", {"text": "goal", "permission": "full"})[0], 202)
        e.pool.shutdown(wait=True)
        self.assertEqual(e.runner.call_args.kwargs["permission"], "full")
        self.assertEqual(self.call(path, {"level":"read","previous":"full"})[0], 200)

    def test_demo_run_and_readback(self):
        self.call('/api/goals', {'text': '检查依赖'})
        end = time.monotonic() + 6
        while time.monotonic() < end:
            task = self.call('/api/state')[2]['tasks'][0]
            if task['status'] == 'done':
                break
            time.sleep(0.1)
        self.assertEqual(task['status'], 'done')
        self.assertIn('模拟', task['result'])
        self.assertEqual(set(e['stage'] for e in task['events']), {'plan','work','review','system'})
        other = Engine(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.state()['tasks'][0], task)

    def test_expired_response_does_not_launch_new_work(self):
        with self.engine.tx():
            self.engine.cancels['k'] = threading.Event()
            self.engine.db.execute("INSERT INTO tasks(id,title,status) VALUES ('k','g','queued')")
            self.engine.db.execute("INSERT INTO pending VALUES ('req','k',0,'goal')")
        with patch.object(self.engine.pool, "submit") as submit:
            self.engine._receive(dict(id='e1', kind='reply', request_id='req', text='late'))
            submit.assert_not_called()
        self.assertEqual(self.engine.state()['tasks'][0]['status'], 'failed')

    def test_single_instance_guard(self):
        lock = self.path.with_suffix(".lock")
        with one_instance(lock):
            with self.assertRaises(SystemExit):
                with one_instance(lock):
                    self.fail('lock bypassed')
        with one_instance(lock):
            pass

    def test_restart_never_replays_interrupted_goals(self):
        path = self.path.with_suffix(".db")
        one = Engine(path)
        with one.tx():
            one.db.execute("INSERT INTO tasks(id,title,status) VALUES ('k','g','running')")
        one.close()
        runner = Mock()
        two = Engine(path, runner=runner)
        self.addCleanup(two.close)
        self.assertEqual(two.state()['tasks'][0]['status'], 'failed')
        runner.assert_not_called()

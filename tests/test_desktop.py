"""Exercise the desktop HTTP contract without a GUI, accounts or external traffic."""
from http.client import HTTPConnection
from pathlib import Path
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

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
        for path in ('/', '/app.js', '/profiles.js', '/style.css', '/icon.svg'):
            code, headers, data = self.call(path)
            self.assertEqual(code, 200)
            self.assertTrue(data)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.call('/../engine.py')[0], 404)

    def test_denies_other_origins_and_invalid_messages(self):
        for params in [{'cookie': ''}, {'Host': 'other.test'}, {'Origin': 'https://other.test'},
                       {'X-Conductor': '0'}]:
            self.assertEqual(self.call('/api/goals', {'text': 'unwanted'}, **params)[0], 403)
        for bad in ([], {}, {'text': ' '}, {'text': 'x'*8001}, {'text': None}, {'text': '\ud800'}):
            self.assertEqual(self.call('/api/chat', bad)[0], 400)
        self.assertFalse(self.engine.state()['tasks'])
        self.assertFalse(self.engine.state()['messages'])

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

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
        for path in ('/', '/app.js', '/style.css', '/icon.svg'):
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

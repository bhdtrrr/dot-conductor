import asyncio
import json
from unittest import IsolatedAsyncioTestCase, mock, skipUnless

from conductor import health, online

try:
    import httpx
except ImportError:
    httpx = None


URL = "https://example.ngrok-free.app"
METADATA = json.dumps({"issuer": URL, "token_endpoint": URL + "/token"}).encode()


class HealthTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.status = {"bound": True, "expires": 123}
        self.log = mock.Mock()
        self.monitor = health.HttpsHealth(URL, self.status, self.log)

    async def test_transient_failure_outage_and_recovery_without_start_event(self):
        self.monitor.probe = mock.AsyncMock(side_effect=[True, False, True, False, False, True])
        self.assertIsNone(self.status["https"])
        self.assertEqual(await self.monitor.check(), health.INTERVAL)
        self.monitor.notify()
        self.assertTrue(self.status["https"])
        self.assertEqual(await self.monitor.check(), 10)
        self.assertTrue(self.status["https"])
        self.assertEqual(self.status["https_failures"], 1)
        await self.monitor.check()
        self.assertEqual(self.status["https_failures"], 0)
        await self.monitor.check()
        await self.monitor.check()
        self.assertFalse(self.status["https"])
        self.monitor.notify(connected=True)
        self.assertFalse(self.status["https"])
        await self.monitor.check()
        self.assertTrue(self.status["https"])
        self.assertGreater(self.status["https_checked_at"], 0)
        self.assertEqual((self.status["bound"], self.status["expires"]), (True, 123))
        self.assertEqual(self.log.call_count, 3)

    async def test_silent_reconnect_recovers_and_error_bursts_are_coalesced(self):
        outcomes = iter([False, False, True])
        recovered = asyncio.Event()

        async def probe():
            result = next(outcomes)
            if result:
                self.assertFalse(self.status["https"])
                recovered.set()
            return result

        self.monitor.probe = mock.AsyncMock(side_effect=probe)
        for _ in range(50):
            self.monitor.notify()
        with mock.patch.object(health, "RETRY_DELAYS", (0.01, 0.02)):
            worker = asyncio.create_task(self.monitor.watch())
            try:
                await asyncio.wait_for(recovered.wait(), 2)
                self.assertTrue(self.status["https"])
                self.assertEqual(self.monitor.probe.await_count, 3)
            finally:
                worker.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await worker

    @skipUnless(httpx, "requires the bridge environment")
    async def test_only_public_ingress_with_current_probe_and_valid_metadata_counts(self):
        seen = set()

        async def check(*, endpoint=online.INGRESS, code=200, body=METADATA, corrupt=False):
            async def respond(scope, receive, send):
                await send({"type": "http.response.start", "status": code, "headers": []})
                await send({"type": "http.response.body", "body": body})

            ingress = online.filtered(respond, "example.ngrok-free.app", self.monitor)

            async def route(scope, receive, send):
                self.assertEqual(scope["path"], health.METADATA)
                self.assertEqual(scope["method"], "GET")
                self.assertEqual(scope["query_string"], b"")
                headers = dict(scope["headers"])
                self.assertFalse({b"authorization", b"cookie"} & headers.keys())
                nonce = headers[health.PROBE_HEADER]
                self.assertNotIn(nonce, seen)
                seen.add(nonce)
                if corrupt:
                    headers[health.PROBE_HEADER] = b"old-request"
                await ingress(dict(scope, server=endpoint, headers=list(headers.items())), receive, send)

            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=route))
            with mock.patch.object(httpx, "AsyncClient", return_value=client) as factory:
                result = await self.monitor.probe()
                self.assertFalse(factory.call_args.kwargs["follow_redirects"])
                self.assertIsNone(self.monitor.pending)
                return result

        with mock.patch.object(online, "log"):
            self.assertTrue(await check())
            self.assertFalse(await check(endpoint=online.LOCAL))
            self.assertFalse(await check(corrupt=True))
            for code in (302, 403, 502):
                self.assertFalse(await check(code=code))
            for body in (b"<html>offline</html>", b"[]", b" " * 32768 + METADATA,
                         METADATA.replace(b"example", b"other"), METADATA.replace(b"/token", b"/fake")):
                self.assertFalse(await check(body=body))

    @skipUnless(httpx, "requires the bridge environment")
    async def test_network_timeout_does_not_end_monitor_or_swallow_shutdown(self):
        self.monitor._request = mock.AsyncMock(side_effect=[
            httpx.ConnectError("network"), TimeoutError(), asyncio.CancelledError()])
        self.assertFalse(await self.monitor.probe())
        self.assertFalse(await self.monitor.probe())
        with self.assertRaises(asyncio.CancelledError):
            await self.monitor.probe()

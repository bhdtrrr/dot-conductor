"""Offline checks for the official-only webhook pool, DNS warmup and inbox signal."""
import asyncio
import json
import time
from unittest import IsolatedAsyncioTestCase, mock, skipUnless

from conductor import online
from conductor.delivery import CALLBACK, OfficialDelivery

try:
    import httpx
    from dots_bridge import webhooks
except ImportError:
    httpx = None


class InboxTests(IsolatedAsyncioTestCase):
    async def test_inbox_wakes_after_public_mcp_completes_even_if_client_disconnects(self):
        order = []

        async def app(scope, receive, send):
            order.append("stored")
            raise ConnectionResetError

        endpoint = online.filtered(app, "test.ngrok-free.app", mock.Mock(),
                                   lambda: order.append("wake"))
        scope = dict(type="http", server=online.INGRESS, method="POST",
                     path="/mcp", raw_path=b"/mcp", headers=[])
        with self.assertRaises(ConnectionResetError):
            await endpoint(scope, None, None)
        self.assertEqual(order, ["stored", "wake"])
        with self.assertRaises(ConnectionResetError):
            await endpoint(dict(scope, path="/token", raw_path=b"/token"), None, None)
        self.assertEqual(order, ["stored", "wake", "stored"])


@skipUnless(httpx, "requires the bridge environment")
class DeliveryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.link = OfficialDelivery()
        self.addAsyncCleanup(self.link.close)
        self.url = "https://" + CALLBACK + "/callback?test=1"
        self.body = json.dumps(dict(name="app.message.created", data=dict(request_id="r1"))).encode()
        self.link.on_receipt = mock.Mock()
        self.dns = self.enterContext(mock.patch.object(asyncio.get_running_loop(), "getaddrinfo",
                                     return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]))

    async def test_one_pool_fresh_validation_and_no_cookie_or_redirect(self):
        calls = []

        def handler(req):
            calls.append(req)
            return httpx.Response(200 if len(calls) == 1 else 307,
                                  headers={"location": "https://elsewhere.invalid", "set-cookie": "id=bad"},
                                  json={"challenge": "echo"})

        await self.link.client.aclose()
        self.link.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.assertFalse(self.link.client.follow_redirects)
        for code in (200, 307):
            r = await self.link.post(self.url, self.body, {"webhook-id": "signed-id"})
            self.assertEqual(r.status_code, code)
            self.assertEqual(r.json(), {"challenge": "echo"})
        await asyncio.sleep(0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.dns.await_count, 2)
        for req in calls:
            self.assertEqual(req.url.host, "8.8.8.8")
            self.assertEqual(req.url.raw_path, b"/callback?test=1")
            self.assertEqual(req.extensions["sni_hostname"], CALLBACK)
            self.assertEqual(req.headers["host"], CALLBACK)
            self.assertEqual(req.headers["webhook-id"], "signed-id")
            self.assertNotIn("cookie", req.headers)
            self.assertEqual(req.content, self.body)
        self.link.on_receipt.assert_called_once_with("r1", mock.ANY)

    async def test_denies_other_origins_private_and_mixed_dns_and_oversized_data(self):
        with mock.patch.object(self.link.client, "send") as send:
            for bad in ("http://" + CALLBACK, "https://bad@" + CALLBACK,
                        "https://" + CALLBACK + ":8080", "https://" + CALLBACK + ".invalid/"):
                with self.assertRaises(ValueError):
                    await self.link.post(bad, self.body, {})
            with self.assertRaises(ValueError):
                await self.link.post(self.url, b"x" * (webhooks.MAX_BODY_BYTES + 1), {})
            for hosts in ([], ["127.0.0.1"], ["8.8.8.8", "::1"], ["198.18.0.2", "1.1.1.1"]):
                self.dns.return_value = [(0, 0, 0, "", (ip, 443)) for ip in hosts]
                with self.assertRaises(ValueError):
                    await self.link.post(self.url, self.body, {})
            send.assert_not_called()
            self.dns.return_value = [(0, 0, 0, "", ("8.8.8.8", 443))]
            send.return_value = httpx.Response(200, content=b"x" * (webhooks.MAX_RESPONSE_BYTES + 1))
            with self.assertRaises(ValueError):
                await self.link.post(self.url, self.body, {})
            self.assertTrue(send.return_value.is_closed)
            self.link.on_receipt.assert_not_called()

    async def test_warmup_no_event_respects_shortest_ttl_and_rechecks_addresses(self):
        self.dns.return_value = [(0, 0, 0, "", ("198.18.0.1", 443))]
        response = mock.Mock()
        response.json.return_value = {"Answer": [{"type": 5, "TTL": 10},
                                                {"type": 1, "TTL": 300, "data": "1.1.1.1"}]}
        with mock.patch.object(httpx.AsyncClient, "get", return_value=response) as query, \
                mock.patch.object(self.link.client, "send") as send:
            self.link.prepare()
            self.link.prepare()
            await self.link._warm
            send.assert_not_called()
            self.assertLessEqual(self.link._expires, time.monotonic() + 10)
            self.assertEqual(await self.link._resolve(), "1.1.1.1")
            query.assert_awaited_once()
            self.assertEqual(query.call_args.kwargs["params"], {"name": CALLBACK, "type": "A"})
            self.link._expires = 0
            response.json.return_value["Answer"][1]["data"] = "10.1.1.1"
            with self.assertRaises(OSError):
                await self.link._resolve()
            send.assert_not_called()

    async def test_transport_failure_is_not_replayed_and_verification_is_not_a_receipt(self):
        with mock.patch.object(self.link.client, "send", side_effect=httpx.ConnectError("gone")) as send:
            with self.assertRaises(httpx.ConnectError):
                await self.link.post(self.url, self.body, {})
            send.assert_awaited_once()
        with mock.patch.object(self.link.client, "send", return_value=httpx.Response(200, json={})):
            await self.link.post(self.url, b'{"type":"verification"}', {})
        await asyncio.sleep(0)
        self.link.on_receipt.assert_not_called()

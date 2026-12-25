"""Single-origin delivery for the online bridge. No message or key is used to warm DNS."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time

CALLBACK = "connectors.api.openai.com"
_SYNTHETIC = ipaddress.ip_network("198.18.0.0/15")


class OfficialDelivery:
    def __init__(self):
        import httpx
        self.client = httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=10,
            limits=httpx.Limits(max_keepalive_connections=2, keepalive_expiry=45))
        self.on_receipt = None
        self._lookup = asyncio.Lock()
        self._addresses = ()
        self._expires = 0
        self._warm = None
        self._next_warm = 0

    async def close(self):
        if self._warm is not None:
            self._warm.cancel()
            await asyncio.gather(self._warm, return_exceptions=True)
        await self.client.aclose()

    def prepare(self):
        """Called on the bridge loop. Coalesce typing notifications across windows."""
        if time.monotonic() < self._next_warm or (self._warm and not self._warm.done()):
            return
        self._next_warm = time.monotonic() + 15
        self._warm = asyncio.create_task(self._prepare())

    async def _prepare(self):
        import httpx
        try:
            async with asyncio.timeout(3):
                await self._resolve()
        except (OSError, ValueError, httpx.HTTPError):
            pass  # Optional hint. The real delivery still resolves and validates.

    async def _resolve(self):
        # Check the OS on every send, even if there is an existing TLS connection.
        rows = await asyncio.get_running_loop().getaddrinfo(CALLBACK, 443, type=socket.SOCK_STREAM)
        ips = [ipaddress.ip_address(row[4][0]) for row in rows]
        if ips and all(ip in _SYNTHETIC for ip in ips):
            ips = await self._public_dns()
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError("Expected public callback addresses")
        return str(ips[0])

    async def _public_dns(self):
        # Only the existing synthetic-DNS fallback is cached. Respect CNAME TTLs too.
        async with self._lookup:
            if self._expires > time.monotonic():
                return self._addresses
            import httpx
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5) as client:
                response = await client.get("https://cloudflare-dns.com/dns-query",
                                            params={"name": CALLBACK, "type": "A"},
                                            headers={"accept": "application/dns-json"})
                response.raise_for_status()
            try:
                answers = response.json().get("Answer", [])
                ips = tuple(ipaddress.IPv4Address(rr["data"]) for rr in answers if rr["type"] == 1)
                ttl = min((int(rr.get("TTL", 0)) for rr in answers), default=0)
            except (TypeError, KeyError, AttributeError, ValueError, OverflowError) as exc:
                raise OSError("Invalid DNS response") from exc
            if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
                raise OSError("Expected public DNS results")
            self._addresses = ips
            self._expires = time.monotonic() + min(ttl, 60)
            return ips

    async def post(self, url, body, headers):
        """Reuse TLS only for a validated public IP at the single approved origin."""
        import httpx
        from dots_bridge.webhooks import DELIVERY_TIMEOUT, MAX_BODY_BYTES, MAX_RESPONSE_BYTES, validate_url
        if validate_url(url).hostname != CALLBACK or len(body) > MAX_BODY_BYTES:
            raise ValueError("Unsupported webhook destination or payload")
        original = httpx.URL(url)
        if original.host != CALLBACK:
            raise ValueError("Unexpected callback host")
        async with asyncio.timeout(DELIVERY_TIMEOUT):
            ip = await self._resolve()
            # Construct explicitly so the pool cannot add cookies to signed requests.
            request = httpx.Request("POST", original.copy_with(host=ip), content=body,
                                    headers={**headers, "Host": CALLBACK, "Accept-Encoding": "identity"},
                                    extensions={"sni_hostname": CALLBACK})
            try:
                response = await self.client.send(request, stream=True)
                try:
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=MAX_RESPONSE_BYTES + 1):
                        data.extend(chunk)
                        if len(data) > MAX_RESPONSE_BYTES:
                            raise ValueError("Webhook response exceeds limit")
                finally:
                    await response.aclose()
            except (httpx.HTTPError, OSError):
                self._expires = 0
                raise  # Only dots-bridge may retry with the original event ID.
        if response.is_success and self.on_receipt:
            event = json.loads(body)
            if event.get("name") == "app.message.created":
                request_id = event["data"]["request_id"]
                asyncio.get_running_loop().call_soon(self.on_receipt, request_id, time.time())
        return httpx.Response(response.status_code, content=bytes(data), request=request, headers={
            k: v for k, v in response.headers.items() if k not in ("content-encoding", "content-length")
        })

"""Check the public HTTPS route without sending a token or invoking an MCP tool."""
from __future__ import annotations

import asyncio
import json
import secrets
import time


METADATA = "/.well-known/oauth-authorization-server"
PROBE_HEADER = b"x-conductor-probe"
INTERVAL = 300
RETRY_DELAYS = (10, 30, 60, 120, INTERVAL)


class HttpsHealth:
    def __init__(self, url, status, log):
        self.url = url.rstrip("/")
        self.status = status
        self.log = log
        self.wake = asyncio.Event()
        self.pending = None
        status.update(https=None, https_checked_at=0, https_failures=0)

    def notify(self, *, connected=False):
        # ngrok can resume an existing session without another "started tunnel".
        # Its logs schedule a check, but never determine reachability.
        if connected or not self.status["https_failures"]:
            self.wake.set()

    def observe(self, scope):
        """Only an arrival at this worker's public ingress can satisfy a probe."""
        if (self.pending is not None and scope["method"] == "GET" and scope["path"] == METADATA
                and (PROBE_HEADER, self.pending) in scope["headers"]):
            self.pending = None
            return True
        return False

    async def _request(self, client):
        self.pending = secrets.token_hex(16).encode("ascii")
        headers = {PROBE_HEADER: self.pending, b"accept": b"application/json",
                   b"cache-control": b"no-cache", b"ngrok-skip-browser-warning": b"1"}
        try:
            async with client.stream("GET", self.url + METADATA, headers=headers) as response:
                if response.status_code != 200 or self.pending is not None:
                    return False
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > 32768:
                        return False
                    data.extend(chunk)
                metadata = json.loads(data)
                return (isinstance(metadata, dict)
                        and metadata.get("issuer") in (self.url, self.url + "/")
                        and metadata.get("token_endpoint") == self.url + "/token")
        finally:
            self.pending = None

    async def probe(self):
        import httpx  # Installed in the bridge environment only.
        try:
            async with asyncio.timeout(8), httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=6
            ) as client:
                return await self._request(client)
        except (TimeoutError, OSError, httpx.HTTPError, ValueError, RecursionError):
            return False

    async def check(self):
        ok = await self.probe()
        previous = self.status["https"]
        failures = 0 if ok else self.status["https_failures"] + 1
        online = True if ok else (False if failures >= 2 else previous)
        self.status.update(https=online, https_checked_at=time.time(), https_failures=failures)
        if online != previous:
            self.log("HTTPS check passed" if online else "HTTPS check failed twice")
        return INTERVAL if ok else RETRY_DELAYS[min(failures, len(RETRY_DELAYS)) - 1]

    async def watch(self):
        # Wait briefly for startup, then keep checking even when ngrok stays silent.
        delay = RETRY_DELAYS[0]
        while True:
            if delay > 0:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=delay)
                except TimeoutError:
                    pass
            self.wake.clear()
            delay = await self.check()
            # Coalesce bursts of errors and reconnect messages into a single retry.
            await asyncio.sleep(RETRY_DELAYS[0])
            delay -= RETRY_DELAYS[0]

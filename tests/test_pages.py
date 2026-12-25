"""Exercise real dots-bridge storage and reply correlation without a public webhook."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest

from conductor.bridge import DotBridge
from conductor.limits import BRIDGE_WAIT
from conductor.pages import MessagePages, create_service


class PageTests(unittest.TestCase):
    def test_only_the_original_owner_can_read_saved_pages_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            pages = MessagePages(db, "scope")
            meta = pages.save("key", "Q"*20000 + "END")
            ref = meta["conductor_ref"]
            self.assertEqual(meta, pages.save("key", "Q"*20000 + "END"))
            self.assertEqual(meta["pages"], 2)
            self.assertIsNone(MessagePages(db, "another").read(ref, 2))
            self.assertTrue(MessagePages(db, "scope").read(ref, 2).endswith("END"))

    @unittest.skipUnless(importlib.util.find_spec("dots_bridge"), "requires real local bridge")
    def test_large_message_one_signed_event_and_paged_readback(self):
        from tests.live_codex import main
        from dots_bridge.errors import BridgeError

        def factory(settings, root):
            settings.reply_timeout_seconds = BRIDGE_WAIT
            return create_service(settings, MessagePages(root / "pages.db", "owner"))

        async def exercise(service, settings, origin, root):
            bridge = DotBridge(origin, settings.api_key, pages=MessagePages(root / "pages.db", "owner"))
            for kind in ("ask", "report", "failure"):
                key = kind + "-test"
                raw = '开始\n' + '长消息😃"\\\n'*39000 + '末尾'
                rid = await asyncio.to_thread(bridge.send, raw, idempotency_key=key)
                self.assertEqual(await asyncio.to_thread(bridge.send, raw, idempotency_key=key), rid)
                saved = await service.store.by_idempotency_key(key)
                self.assertLess(len(saved["event"].encode()), 256*1024)
                self.assertGreater(saved["expires_at"] - time.time(), 6*86400)
                event = json.loads(saved["event"])["data"]
                self.assertIn("get_message", event["text"])
                self.assertLessEqual(len(event["text"]), 16_000)
                self.assertEqual(event["request_id"], rid)
                request = rid
                parts = []
                while request:
                    reply = await service.get_message(request)
                    self.assertEqual(reply["request_id"], rid)
                    self.assertEqual(reply["metadata"]["page"], len(parts)+1)
                    parts.append(reply["text"])
                    request = reply["metadata"]["next_page"]
                self.assertEqual(''.join(parts), raw)
                self.assertGreater(len(parts), 1)
                with self.assertRaises(BridgeError):
                    await service.get_message(rid + ".p99999")
                with self.assertRaises(BridgeError):
                    await service.reply_to_app(rid + ".p2", "invalid")
                await service.reply_to_app(rid, "ok")
                self.assertEqual((await service.get_message(rid))["reply_status"], "replied")
                with self.assertRaises(BridgeError):
                    await service.get_message(rid + ".p2")
            raw = "说明" * 14000 + "END"
            rid = await asyncio.to_thread(bridge.send, raw, idempotency_key="ask-mid")
            msg = await service.get_message(rid)
            self.assertTrue((msg["text"] + msg["metadata"]["message_tail"]).endswith(raw))
            with self.assertRaises(BridgeError):
                await service.get_message(rid + ".p1")

        asyncio.run(main(exercise, service_factory=factory))

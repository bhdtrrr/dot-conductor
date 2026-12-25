"""Large, owner-scoped outbound messages over a single dots-bridge event."""
from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import re
import sqlite3
import time

from .limits import BRIDGE_WAIT


PAGE_CHARS = 12_000


class MessagePages:
    """Only the exact outbound body is stored, never a task log, raw result or draft."""

    def __init__(self, db_path, scope):
        self.db_path = db_path
        self.scope = scope
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS outbound_pages(
                ref TEXT NOT NULL, scope TEXT NOT NULL, page INTEGER NOT NULL,
                body TEXT NOT NULL, expires REAL NOT NULL, PRIMARY KEY(scope,ref,page))""")
            db.execute("DELETE FROM outbound_pages WHERE expires<=?", (time.time(),))

    def save(self, key, text):
        ref = hashlib.sha256((key + "\0" + text).encode()).hexdigest()
        count = (len(text) + PAGE_CHARS - 1) // PAGE_CHARS
        # A retried submission keeps its original metadata and idempotency key.
        expires = time.time() + BRIDGE_WAIT + 3600
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("DELETE FROM outbound_pages WHERE expires<=?", (time.time(),))
            db.executemany("INSERT OR REPLACE INTO outbound_pages VALUES (?,?,?,?,?)", (
                (ref, self.scope, n+1, text[i:i+PAGE_CHARS], expires)
                for n, i in enumerate(range(0, len(text), PAGE_CHARS))))
        return {"conductor_ref": ref, "pages": count}

    def read(self, ref, page):
        with closing(sqlite3.connect(self.db_path)) as db:
            row = db.execute("""SELECT body FROM outbound_pages WHERE scope=? AND ref=?
                AND page=? AND expires>?""", (self.scope, ref, page, time.time())).fetchone()
        return row[0] if row else None


def create_service(settings, pages, **kwargs):
    """Keep the existing MCP schema and one canonical request for all mutations."""
    from dots_bridge.bridge import DotsBridge
    from dots_bridge.errors import BridgeError

    class PagedBridge(DotsBridge):
        async def get_message(self, request_id):
            # Resolve the canonical event through the bridge first. A caller can't
            # select a local file, a task ID, a page digest or a different owner.
            part = re.fullmatch(r"(req_[0-9a-f]{32})\.p([1-9][0-9]{0,5})", request_id)
            root, number = (part[1], int(part[2])) if part else (request_id, 1)
            message = await super().get_message(root)
            meta = message.get("metadata") or {}
            ref, count = meta.get("conductor_ref"), meta.get("pages")
            if not part and not ref:
                return message
            if (not isinstance(ref, str) or type(count) is not int or number > count
                    or message["reply_status"] != "pending"):
                if not part:
                    return message
                raise BridgeError("invalid_page", "Page unavailable.", 404)
            try:
                body = await asyncio.to_thread(pages.read, ref, number)
            except sqlite3.Error:
                raise BridgeError("page_unavailable", "Cannot read message page.", 503) from None
            if body is None:
                raise BridgeError("page_unavailable", "Message page unavailable.", 404)
            next_page = f"{root}.p{number+1}" if number < count else None
            return dict(message, text=body, metadata={
                "page": number, "pages": count, "next_page": next_page,
                "instructions": "按顺序拼接各页 text。若有 next_page，用它作为 get_message 的 request_id。"
                                "分页编号仅供读取。其他操作只用最初的 request_id。"
            })

    return PagedBridge(settings, **kwargs)

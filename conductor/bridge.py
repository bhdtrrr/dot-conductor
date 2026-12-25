"""Synchronous adapter for the owner-facing HTTP API of uezo/dots-bridge 0.6."""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from threading import Lock
from urllib.parse import urlsplit

from .pages import PAGE_CHARS


class BridgeError(RuntimeError):
    """Safe to display. Never include credentials, message text or response bodies."""


class BridgeCapacityError(BridgeError):
    """The standalone bridge cannot store this body. Retrying will not help."""


_CONSUMER = "/api/consumers/dot-conductor"
_CHANNEL = "default"
_MAX_BYTES = 8 * 1024 * 1024


class DotBridge:
    """One ordered inbox consumer per bridge. Sending is independent of receiving."""

    def __init__(self, base_url: str, token: str, *, pages=None):
        self._pages = pages
        try:
            url = urlsplit(base_url)
            self._host, self._port = url.hostname, url.port
        except ValueError:
            raise BridgeError("桥接服务地址无效") from None
        if (
            not self._host
            or url.username is not None
            or url.query or url.fragment or url.path not in ("", "/")
            or url.scheme not in ("http", "https")
            or (url.scheme == "http" and self._host not in ("localhost", "127.0.0.1", "::1"))
        ):
            raise BridgeError("请使用本机 HTTP 或 HTTPS 桥接服务根地址，勿附带凭据")
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            raise BridgeError("桥接服务需要有效的 api_key")
        self._connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self._token = token
        self._pending: deque[tuple[str, int]] = deque()
        self._lock = Lock()

    def _request(self, path: str, payload: dict | None = None) -> dict:
        # No system proxy or redirect following. The key goes only to this origin.
        conn = self._connection(self._host, self._port, timeout=5)
        headers = {"Authorization": "Bearer " + self._token}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request("POST" if payload is not None else "GET", path, body, headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                hint = {
                    401: "，请检查 api_key",
                    403: "，请检查访问权限",
                    409: "，请检查订阅和消费者状态",
                }.get(response.status, "")
                raise BridgeError(f"桥接服务返回 HTTP {response.status}{hint}")
            raw = response.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise BridgeError("桥接响应超出大小限制")
            data = json.loads(raw)
        except (OSError, HTTPException):
            raise BridgeError("桥接连接中断或超时，请核对送达状态") from None
        except (ValueError, RecursionError):
            raise BridgeError("桥接服务返回无效的 JSON") from None
        finally:
            conn.close()
        if not isinstance(data, dict):
            raise BridgeError("桥接响应格式错误")
        return data

    def send(self, text: str, *, idempotency_key: str | None = None) -> str:
        """A returned ID confirms storage by the bridge, not delivery to the dot."""
        if not isinstance(text, str) or not text.strip():
            raise BridgeError("消息须为非空文本")
        payload = {"text": text, "channel": _CHANNEL}
        if len(text) > 16_000:
            report = (idempotency_key or "").startswith(("report-", "failure-"))
            field = "report_tail" if report else "message_tail"
            note = (f"长{'报告' if report else '消息'}。正文末尾请接上 metadata.{field}，读完再处理。"
                    "如未显示，请用本事件的 request_id 调用 get_message 读取。\n")
            split = 16_000 - len(note)
            payload.update(text=note + text[:split], metadata={field: text[split:]})
        # Leave room for the bridge's event envelope within its 256 KiB wire limit.
        # Check serialized UTF-8, including escaped content, not a character count.
        if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > 240 * 1024:
            if self._pages is None or not idempotency_key:
                raise BridgeCapacityError("消息超出单条桥接事件容量。请用常驻客户端分页传输。")
            try:
                meta = self._pages.save(idempotency_key, text)
            except sqlite3.Error:
                raise BridgeError("无法保存消息分页，未发送。") from None
            note = (f"长消息共 {meta['pages']} 页，下方仅为预览。用本事件的 request_id 调用 get_message，"
                    "按 metadata.next_page 继续读取，拼接所有 text 后再处理。"
                    "仅使用原始事件编号回复或处理请求，交付报告不得启动任务。\n")
            payload.update(text=note + text[:PAGE_CHARS], metadata=meta)
        if idempotency_key is not None:
            payload["idempotency_key"] = idempotency_key
        request_id = self._request("/api/messages", payload).get("request_id")
        if not isinstance(request_id, str) or not request_id:
            raise BridgeError("桥接服务未返回请求编号")
        return request_id

    def read(self) -> list[dict]:
        """Read one ordered page. Unacknowledged events reappear on the next read."""
        with self._lock:
            cursor = self._request(f"{_CONSUMER}?channel={_CHANNEL}").get("cursor")
            if type(cursor) is not int or cursor < 0:
                raise BridgeError("桥接服务返回无效的消息位置")
            batch = self._request(
                f"/api/received?after={cursor}&limit=16&channel={_CHANNEL}"
            ).get("messages")
            if not isinstance(batch, list):
                raise BridgeError("桥接服务未返回消息列表")
            events = []
            pending = {}
            for entry in batch:
                if not isinstance(entry, dict):
                    raise BridgeError("桥接服务返回无效的消息")
                seq, uid = entry.get("sequence"), entry.get("id")
                kind, rid, text = entry.get("kind"), entry.get("request_id"), entry.get("text")
                valid_request_id = isinstance(rid, str) and bool(rid)
                if (
                    type(seq) is not int or seq <= cursor
                    or not isinstance(uid, str) or not uid or uid in pending
                    or entry.get("channel") != _CHANNEL
                    or kind not in ("progress", "reply", "push", "cancel")
                    or not isinstance(text, str)
                    or (not valid_request_id and not (kind == "push" and rid is None))
                ):
                    raise BridgeError("桥接消息无效或乱序，未确认本批消息")
                events.append({"id": uid, "request_id": rid or "", "kind": kind, "text": text})
                pending[uid] = seq
                cursor = seq
            self._pending = deque(pending.items())
            return events

    def ack(self, event: dict) -> None:
        """Call in read order only after durable persistence, including deduplication."""
        with self._lock:
            if not self._pending or event.get("id") != self._pending[0][0]:
                raise BridgeError("请按读取顺序确认已保存的消息")
            sequence = self._pending[0][1]
            cursor = self._request(
                _CONSUMER + "/ack", {"channel": _CHANNEL, "sequence": sequence}
            ).get("cursor")
            if type(cursor) is not int or cursor != sequence:
                raise BridgeError("消息确认位置不匹配，请检查是否有其他客户端同时运行")
            self._pending.popleft()

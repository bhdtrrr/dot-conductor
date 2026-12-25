"""An ephemeral loopback origin for the desktop window. Never expose this server."""
from __future__ import annotations

from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading

from .limits import MESSAGE_CHARS

_UI = Path(__file__).with_name("ui")
_ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
           "/profiles.js": ("profiles.js", "text/javascript"),
           "/direct.js": ("direct.js", "text/javascript"),
           "/history.js": ("history.js", "text/javascript"),
           "/display.js": ("display.js", "text/javascript"),
           "/appearance.js": ("appearance.js", "text/javascript"),
           "/appearance.css": ("appearance.css", "text/css"),
           "/motion.css": ("motion.css", "text/css"),
           "/app.js": ("app.js", "text/javascript"), "/icon.svg": ("icon.svg", "image/svg+xml")}


class DesktopServer(ThreadingHTTPServer):
    def __init__(self, engine):
        super().__init__(("127.0.0.1", 0), Handler)
        self.engine = engine
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.key = secrets.token_urlsafe(32)
        self.cookie = "conductor_" + secrets.token_hex(6)
        self.start_path = "/open/" + secrets.token_urlsafe(32)
        self.start_url = self.origin + self.start_path
        self.claim = threading.Lock()

    def issue_entry(self):
        with self.claim:
            self.start_path = "/open/" + secrets.token_urlsafe(32)
            self.start_url = self.origin + self.start_path


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass  # The one-use entry URL must not reach logs.

    def _reply(self, status, payload, mime="application/json", headers=()):
        data = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                         "style-src 'self'; script-src 'self'; img-src 'self' data: blob:; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _origin_ok(self):
        return (self.headers.get("Host") == self.server.origin.removeprefix("http://")
                and self.headers.get("Origin", self.server.origin) == self.server.origin)

    def _allowed(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        key = jar.get(self.server.cookie)
        return bool(self._origin_ok() and key and key.value.isascii()
                    and secrets.compare_digest(key.value, self.server.key))

    def do_GET(self):
        with self.server.claim:
            if self._origin_ok() and self.path == self.server.start_path:
                self.server.start_path = None
                return self._reply(303, b"", headers=[
                    ("Location", "/"), ("Set-Cookie", f"{self.server.cookie}={self.server.key}; "
                                         "HttpOnly; SameSite=Strict; Path=/")])
        if not self._allowed():
            return self._reply(403, {"error": "请从桌面程序重新打开。"})
        if self.path in _ASSETS:
            filename, mime = _ASSETS[self.path]
            return self._reply(200, (_UI / filename).read_bytes(), mime)
        if self.path == "/api/state" and self.headers.get("X-Conductor") == "1":
            state = self.server.engine.state(
                wait_revision=self.headers.get("X-Wait-Revision"),
                session_key=self.headers.get("X-Conductor-Session"),
                appearance_revision=self.headers.get("X-Appearance-Revision"))
            try:
                return self._reply(200, state)
            except ConnectionError:
                # A foreground refresh supersedes an older, outstanding watch.
                return
        self._reply(404, {"error": "未知请求"})

    def do_POST(self):
        if not self._allowed() or self.headers.get("X-Conductor") != "1":
            return self._reply(403, {"error": "请求未授权"})
        if self.headers.get_content_type() != "application/json":
            return self._reply(415, {"error": "仅支持 JSON"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if self.path in ("/api/direct", "/api/steer", "/api/ask", "/api/chat", "/api/goals"):
                max_size = 12 * MESSAGE_CHARS + 4096  # JSON surrogate pairs plus request metadata
            else:
                max_size = {"/api/appearance": 160_000, "/api/history": 2_000_000}.get(self.path, 100_000)
            if not 0 < n <= max_size or self.headers.get("Transfer-Encoding"):
                raise ValueError
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError
            for key, value in payload.items():
                if self.path == "/api/history" and payload.get("action") == "share_many" and key == "items":
                    if not isinstance(value, list):
                        raise ValueError
                    for item in value:
                        if not isinstance(item, dict):
                            raise ValueError
                        for field in item.values():
                            if not isinstance(field, str):
                                raise ValueError
                            field.encode("utf-8")
                    continue
                if not isinstance(value, str):
                    raise ValueError
                value.encode("utf-8")
        except (ValueError, RecursionError):
            return self._reply(400, {"error": "消息格式或长度不正确。"})
        try:
            if self.path == "/api/prepare" and not payload:
                prepare = self.server.engine.prepare_link
                if prepare:
                    prepare()
                return self._reply(200, {"ok": True})
            if self.path == "/api/cancel":
                self.server.engine.cancel(payload.get("id"))
                return self._reply(200, {"ok": True})
            if self.path == "/api/delegation" and payload.get("action") in ("pause", "resume"):
                self.server.engine.pause_delegation(payload["action"] == "pause")
                return self._reply(200, {"ok": True})
            if self.path == "/api/permissions":
                self.server.engine.set_permission(payload.get("level"), previous=payload.get("previous"),
                                                  confirm=payload.get("confirm") == "full")
                return self._reply(200, {"ok": True})
            if self.path == "/api/display":
                self.server.engine.set_display(payload)
                return self._reply(200, {"ok": True})
            if self.path == "/api/appearance":
                self.server.engine.set_appearance(payload)
                return self._reply(200, {"ok": True})
            if self.path == "/api/profiles":
                result = self.server.engine.configure_profile(payload)
                return self._reply(200, {"ok": True, "test": result})
            if self.path == "/api/history":
                return self._reply(200, self.server.engine.history(payload))
            if self.path == "/api/session-title":
                return self._reply(200, self.server.engine.set_session_title(payload))
            if self.path == "/api/messages":
                return self._reply(200, self.server.engine.message_page(payload.get("before", "")))
            if self.path == "/api/slack":
                self.server.engine.configure_slack(payload)
                return self._reply(200, {"ok": True})
            if self.path == "/api/steer":
                from .steering import from_desktop
                return self._reply(200, from_desktop(self.server.engine, payload))
            if self.path == "/api/handoff":
                return self._reply(200, self.server.engine.handoff(payload))
            if self.path == "/api/direct":
                return self._reply(202, self.server.engine.direct_chat(payload))
            if self.path == "/api/ask":
                key = self.server.engine.ask(payload.get("text"), session_id=payload.get("session_id", ""),
                                             channel_revision=payload.get("channel_revision"),
                                             expected_permission=payload.get("permission"),
                                             expected_revision=payload.get("revision"))
                return self._reply(202, {"id": key})
            if self.path in ("/api/chat", "/api/goals"):
                key = self.server.engine.submit(payload.get("text"), goal=self.path == "/api/goals",
                                                session_id=payload.get("session_id", ""),
                                                expected_permission=payload.get("permission", "read"),
                                                expected_revision=payload.get("revision", "initial"))
                return self._reply(202, {"id": key})
            self._reply(404, {"error": "未知请求"})
        except ValueError as exc:
            self._reply(400, {"error": str(exc)})

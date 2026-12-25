"""Slack user-to-Dot transport. No inbound Slack text is ever executed."""
from __future__ import annotations

from dataclasses import dataclass, field
from http.client import HTTPSConnection, HTTPException
import json
import re
import threading
import time
from urllib.parse import urlencode
from uuid import uuid4

from .profiles import _dpapi

_DM = re.compile(r"https://app\.slack\.com/client/(T[A-Z0-9]{5,30})/(D[A-Z0-9]{5,30})/?")
_TS = re.compile(r"\d{10,12}\.\d{6}")
_USER = re.compile(r"[UW][A-Z0-9]{5,30}")
_MAX = 4 * 1024 * 1024
_reader_tls = threading.local()


class SlackError(ValueError):
    """Safe to display. Never include raw errors, request bodies or credentials."""

    def __init__(self, message, delay=0):
        super().__init__(message)
        self.delay = delay


def slack_api(token, method, **params):
    # Fixed TLS origin, no redirects, proxy credentials or ambient cookies.
    # Reuse TLS for consecutive reads only. Writes never retry on a stale socket.
    reading = method == "conversations.replies"
    conn = getattr(_reader_tls, "conn", None) if reading else None
    if conn is None:
        conn = HTTPSConnection("slack.com", timeout=7)
    keep = False
    headers = {"Authorization": "Bearer " + token}
    path = "/api/" + method
    try:
        if method == "chat.postMessage":
            headers["Content-Type"] = "application/json; charset=utf-8"
            conn.request("POST", path, json.dumps(params, ensure_ascii=False).encode(), headers)
        else:
            conn.request("GET", path + "?" + urlencode(params), headers=headers)
        response = conn.getresponse()
        if response.status == 429:
            raw = response.getheader("Retry-After", "")
            delay = int(raw) if re.fullmatch(r"\d{1,7}", raw) else 60
            raise SlackError("Slack 请求受限，请稍后再试。", max(delay, 1))
        if response.status != 200:
            raise SlackError(f"Slack 返回 HTTP {response.status}。")
        raw = response.read(_MAX + 1)
        if len(raw) > _MAX:
            raise SlackError("Slack 响应过大。")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise SlackError("Slack 响应格式无效。")
        if data.get("ok") is not True:
            code = data.get("error")
            if code in ("invalid_auth", "token_revoked", "token_expired", "account_inactive"):
                raise SlackError("Slack 授权已失效，请重新配置。", 60)
            if code in ("missing_scope", "not_allowed_token_type"):
                raise SlackError("请检查 Slack 用户令牌及三个用户权限。", 60)
            if code in ("channel_not_found", "not_in_channel", "thread_not_found", "is_archived"):
                raise SlackError("Slack 私信或消息列不可用，请核对地址或新建消息列。", 30)
            if code in ("ratelimited", "rate_limited"):
                raise SlackError("Slack 请求受限，请稍后再试。", 60)
            raise SlackError("Slack 拒绝了请求，请检查授权和私信设置。")
        keep = reading and not response.will_close
        return data
    except SlackError:
        raise
    except (OSError, HTTPException, ValueError, RecursionError):
        raise SlackError("无法确认 Slack 响应，请检查网络与私信记录。") from None
    finally:
        if reading:
            _reader_tls.conn = conn if keep else None
        if not keep:
            conn.close()


@dataclass(frozen=True)
class Destination:
    team: str
    dm: str
    owner: str
    peer: str
    token: str = field(repr=False)

    @property
    def link(self):
        return f"https://app.slack.com/client/{self.team}/{self.dm}"

    def binding(self, scope):
        return "/".join(("slack", scope, self.team, self.dm, self.owner, self.peer))

    @classmethod
    def verify(cls, link, token):
        match = _DM.fullmatch(link.strip().split("?", 1)[0])
        if not match or not re.fullmatch(r"xoxp-[A-Za-z0-9_-]{16,1024}", token):
            raise SlackError("请填写 Slack 网页版一对一私信地址和 xoxp- 用户令牌。")
        team, dm = match.groups()
        auth = slack_api(token, "auth.test")
        owner = auth.get("user_id")
        if auth.get("team_id") != team or not _USER.fullmatch(str(owner)) or auth.get("bot_id"):
            raise SlackError("令牌与工作区不符，或不是当前用户授权。")
        meta = slack_api(token, "conversations.info", channel=dm).get("channel")
        if (not isinstance(meta, dict) or meta.get("id") != dm or meta.get("is_im") is not True
                or meta.get("is_mpim") or meta.get("is_ext_shared") or meta.get("user") == owner
                or not _USER.fullmatch(str(meta.get("user")))):
            raise SlackError("请只选择当前工作区内与个人 Dot 的一对一私信。")
        # Read one message from this DM only. Verify history access without posting.
        slack_api(token, "conversations.history", channel=dm, limit=1)
        return cls(team, dm, owner, meta["user"], token)

    def post(self, text, root):
        # Treat literal Slack syntax as text, including mentions and links.
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        # An explicit @Dot at the start can only address this pinned DM peer.
        mention = re.match(r"^@Dot(?=\s)", text, re.I)
        if mention:
            text = f"<@{self.peer}>" + text[mention.end():]
        params = dict(channel=self.dm, text=text, unfurl_links=False, unfurl_media=False,
                      mrkdwn=bool(mention), parse="none")
        if root:
            params["thread_ts"] = root
        result = slack_api(self.token, "chat.postMessage", **params)
        message = result.get("message")
        ts = result.get("ts")
        if (result.get("channel") != self.dm or not _TS.fullmatch(str(ts))
                or not isinstance(message, dict) or message.get("user") != self.owner
                or (root and message.get("thread_ts") != root)):
            raise SlackError("无法确认消息身份或消息列，请核对 Slack 私信。")
        return ts

    def read(self, root, after):
        page = slack_api(self.token, "conversations.replies", channel=self.dm,
                         ts=root, oldest=after, limit=100)
        rows = page.get("messages")
        if not isinstance(rows, list):
            raise SlackError("Slack 未返回消息列表。")
        for row in rows:
            if not isinstance(row, dict) or not _TS.fullmatch(str(row.get("ts"))):
                raise SlackError("Slack 消息格式无效。")
            ts = row["ts"]
            if ts <= after or ts == root:
                continue
            if row.get("thread_ts") != root or row.get("channel", self.dm) != self.dm:
                continue
            text = row.get("text")
            valid = (row.get("user") == self.peer and row.get("type") == "message"
                     and row.get("subtype") in (None, "bot_message", "thread_broadcast")
                     and isinstance(text, str) and text.strip())
            # Advance over our own posts too. Never interpret text as an event.
            if valid:
                try:
                    text.encode("utf-8")
                except UnicodeError:
                    raise SlackError("Slack 消息不是有效的 UTF-8 文本。") from None
                text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
            yield ts, text if valid else ""


def outgoing_text(text, request, session, enabled):
    if not enabled:
        return text + "\n\n（Conductor 已暂停委派。请仅在本消息列回答，不启动 Codex。）"
    target = "已指定原会话，不要更换。" if session else ""
    return (text + "\n\n（来自本人 Conductor。请直接在本消息列回复或追问。仅在需要本机执行、"
            "核实原会话或明确要求时，经 MCP 调用 start_conductor_request，request_id="
            + request + "。" + target + "遵守不委派要求，不用 delegate_to_codex 代替。）")


class SlackChat:
    """One persistent DM thread per owner binding. All DB access uses the Engine lock."""

    def __init__(self, engine):
        self.engine = engine
        self.db, self.scope = engine.db, engine.permission_key
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS slack_channel (
                scope TEXT PRIMARY KEY, revision TEXT, enabled INTEGER,
                team TEXT, dm TEXT, owner TEXT, peer TEXT, sealed BLOB, root TEXT, cursor TEXT);
            CREATE TABLE IF NOT EXISTS slack_posts (
                id TEXT PRIMARY KEY, request TEXT UNIQUE, ts TEXT, created REAL);
            CREATE TRIGGER IF NOT EXISTS remove_slack_post AFTER DELETE ON inquiries
                BEGIN DELETE FROM slack_posts WHERE id=old.id; END;
        """)
        self.dest = None
        self.active = False
        self.revision = "bridge"
        self.problem = ""
        self.timing = None
        self.last_activity = float("-inf")
        self.workers = []
        self.changing = threading.Lock()
        row = self.channel()
        if row:
            self.revision = row["revision"]
            self.active = bool(row["enabled"])
            try:
                info = [row[k] for k in ("team", "dm", "owner", "peer")]
                binding = Destination(*info, "").binding(self.scope)
                self.dest = Destination(*info, _dpapi(row["sealed"], binding, decrypt=True).decode("ascii"))
            except (ValueError, TypeError):
                self.problem = "无法解密 Slack 令牌，请重新配置或切回 MCP。"

    def channel(self):
        with self.engine.lock:
            return self.db.execute("SELECT * FROM slack_channel WHERE scope=?", (self.scope,)).fetchone()

    def start(self):
        for target in (self._sender, self._reader):
            worker = threading.Thread(target=target, name="slack-" + target.__name__, daemon=True)
            self.workers.append(worker)
            worker.start()

    def close(self):
        for worker in self.workers:
            worker.join()

    def posts(self, sent):
        with self.engine.lock:
            return self.db.execute("""SELECT s.*,i.session,i.enabled,m.text FROM slack_posts s
                JOIN inquiries i ON i.id=s.id JOIN messages m ON m.id=s.id
                WHERE i.scope=? AND (s.ts!='')=? ORDER BY s.rowid""", (self.scope, sent)).fetchall()

    def public(self):
        with self.engine.lock:
            row = self.channel()
            return dict(active=self.active, configured=bool(self.dest), revision=self.revision,
                        link=self.dest.link if self.dest else "", threaded=bool(row and row["root"]),
                        problem=self.problem, timing=self.timing,
                        sent=[r["id"] for r in self.posts(True)] if self.active else [])

    def configure(self, data):
        if not self.changing.acquire(blocking=False):
            raise ValueError("正在配置 Slack，请稍后再试。")
        try:
            action = data.get("action")
            if action not in ("connect", "bridge", "slack", "reset", "forget"):
                raise ValueError("未知的消息通道操作。")
            with self.engine.lock:
                if data.get("revision") != self.revision:
                    raise ValueError("消息通道已变更，请刷新后重试。")
                dest = self.dest
            if action == "connect":
                dest = Destination.verify(data.get("link", ""), data.get("token", "").strip())
                sealed = _dpapi(dest.token.encode("ascii"), dest.binding(self.scope))
            elif action in ("slack", "reset") and not dest:
                raise ValueError("请先配置 Slack。")
            with self.engine.tx():
                if self.posts(True) or self.posts(False):
                    raise ValueError("请先等 Slack 回复或取消等待，再更换通道。")
                revision = uuid4().hex
                if action == "connect":
                    self.db.execute("INSERT OR REPLACE INTO slack_channel VALUES (?,?,1,?,?,?,?,?,'','')",
                                    (self.scope, revision, dest.team, dest.dm, dest.owner, dest.peer, sealed))
                elif action == "forget":
                    self.db.execute("DELETE FROM slack_channel WHERE scope=?", (self.scope,))
                    dest, revision = None, "bridge"
                else:
                    if not self.channel():
                        raise ValueError("尚未配置 Slack。")
                    if action == "reset":
                        self.db.execute("UPDATE slack_channel SET root='',cursor='' WHERE scope=?", (self.scope,))
                    self.db.execute("UPDATE slack_channel SET enabled=?,revision=? WHERE scope=?",
                                    (action != "bridge", revision, self.scope))
                self.dest, self.active = dest, action not in ("bridge", "forget")
                self.revision, self.problem, self.timing = revision, "", None
                self.last_activity = float("-inf")
        finally:
            self.changing.release()

    def submit(self, key):
        if not self.dest:
            raise ValueError("Slack 未就绪，请重新配置或切回 MCP。")
        if len(self.posts(False)) >= 48:
            raise ValueError("待发消息较多，请稍后再试。")
        self.db.execute("INSERT INTO slack_posts VALUES (?,?,'',?)",
                        (key, "slack-" + uuid4().hex, time.time()))

    def _sender(self):
        # The durable state never replays a post after a crash or ambiguous failure.
        next_send = 0
        e = self.engine
        while not e.stop.is_set():
            with e.changed:
                e.changed.wait_for(lambda: e.stop.is_set() or (self.active and self.dest and self.posts(False)))
                if e.stop.is_set():
                    return
                delay = next_send - time.monotonic()
                if delay > 0:
                    e.changed.wait(timeout=delay)
                    continue
                batch = self.posts(False)
                if not self.active or not batch or not self.dest:
                    continue
                post, dest, rev = batch[0], self.dest, self.revision
                root = self.channel()["root"]
                text = outgoing_text(post["text"], post["request"], post["session"], post["enabled"])
            next_send = time.monotonic() + 1.05
            try:
                ts = dest.post(text, root)
            except SlackError as exc:
                next_send = max(next_send, time.monotonic() + exc.delay)
                with e.tx():
                    if rev == self.revision and self.db.execute(
                            "DELETE FROM inquiries WHERE id=?", (post["id"],)).rowcount:
                        self.problem = str(exc)
                        e._msg("system", f"{exc} 未自动重发或切换通道。请先核对 Slack 私信。")
                continue
            with e.tx():
                if rev != self.revision or not self.db.execute(
                        "SELECT 1 FROM inquiries WHERE id=?", (post["id"],)).fetchone():
                    continue
                if not root:
                    self.db.execute("UPDATE slack_channel SET root=?,cursor=? WHERE scope=?", (ts, ts, self.scope))
                self.problem = ""
                self.db.execute("UPDATE slack_posts SET ts=? WHERE id=?", (ts, post["id"]))
                self.db.execute("INSERT INTO pending VALUES (?,?,?,'ask')",
                                (post["request"], post["id"], time.time()))
                self.last_activity = time.monotonic()

    def _receive(self, root, messages):
        # One Slack thread has no per-reply correlation ID. Match visible replies
        # in send order only to earlier posts, never to a newer message or MCP.
        e = self.engine
        for ts, text in messages:
            if ts <= self.channel()["cursor"]:
                continue
            self.db.execute("UPDATE slack_channel SET cursor=? WHERE scope=?", (ts, self.scope))
            if not text:
                continue
            uid = f"slack/{self.dest.team}/{self.dest.dm}/{root}/{ts}"
            if not self.db.execute("INSERT OR IGNORE INTO received VALUES (?)", (uid,)).rowcount:
                continue
            e._msg("dot", text, "slack")
            self.last_activity = time.monotonic()
            posts = self.posts(True)
            if posts and posts[0]["ts"] < ts:
                post = posts[0]
                self.db.execute("DELETE FROM pending WHERE request=?", (post["request"],))
                self.db.execute("DELETE FROM inquiries WHERE id=?", (post["id"],))
                self.timing = dict(slack_ms=round(1000 * (float(ts) - float(post["ts"]))),
                                   total_ms=max(0, round(1000 * (time.time() - post["created"]))))

    def _reader(self):
        try:
            self._read_loop()
        finally:
            self._drop_connection()

    @staticmethod
    def _drop_connection():
        if getattr(_reader_tls, "conn", None) is not None:
            _reader_tls.conn.close()
            _reader_tls.conn = None

    def _read_loop(self):
        e = self.engine
        earliest = last_read = float("-inf")
        failures = 0
        while not e.stop.is_set():
            with e.changed:
                if e.stop.is_set():
                    return
                row = self.channel() if self.active and self.dest else None
                idle = time.monotonic() - self.last_activity
                busy = bool(row and self.posts(True))
                if not row or not row["root"] or (idle > 90 and not busy):
                    self._drop_connection()
                    e.changed.wait()
                    continue
                # Follow new replies even when Dot sends more than one per turn.
                interval = 1.4 if busy or idle < 15 else 8
                delay = max(earliest, last_read + interval) - time.monotonic()
                if delay > 0:
                    e.changed.wait(timeout=delay)
                    continue
                rev, dest, root, cursor = self.revision, self.dest, row["root"], row["cursor"]
            last_read = time.monotonic()
            try:
                page = list(dest.read(root, cursor))
                error, failures = "", 0
            except SlackError as exc:
                error, page = str(exc), []
                failures = min(5, failures + 1)
                earliest = time.monotonic() + max(exc.delay, 2 ** failures)
            with e.tx():
                if rev != self.revision:
                    continue
                if error != self.problem:
                    self.problem = error
                    e._changed()
                self._receive(root, page)

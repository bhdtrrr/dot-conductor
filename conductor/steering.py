"""Deliver owner input to one already-running native Codex turn, at most once."""
from __future__ import annotations

import re
import time

from .limits import MESSAGE_CHARS
from .progress import require_access


class TurnControl:
    """The worker publishes a sender only while its exact native turn is open."""

    def __init__(self, engine, key):
        self.engine, self.key = engine, key

    def bind(self, send):
        e = self.engine
        with e.changed:
            if send is None:
                e.steers.pop(self.key, None)
            elif self.key in e.cancels and not e.stop.is_set():
                e.steers[self.key] = send
            e._changed()


def can_steer(engine, key):
    if (key not in engine.steers or engine.paused or engine.stop.is_set()
            or key not in engine.cancels or engine.cancels[key].is_set()):
        return False
    turn = engine._turn(key)
    if not turn or turn["direct"] or turn["status"] != "running" or turn["permission"] != engine.permission:
        return False
    if turn["session"].startswith("local-") and not engine._grant(turn["session"]):
        return False
    profile = engine.profiles.profiles.get(turn["profile_id"])
    return bool(profile and profile.exposed and engine._config(profile) == turn["config"]
                and not engine.db.execute(
                    "SELECT 1 FROM steer_deliveries WHERE task=? AND status='sending'", (key,)).fetchone())


def from_desktop(engine, data):
    nonce = data.get("id", "")
    text = data.get("text", "")
    if not re.fullmatch(r"[a-f0-9-]{32,36}", nonce):
        raise ValueError("补充指令编号无效。")
    if not text.strip() or len(text) > MESSAGE_CHARS or "\x00" in text:
        raise ValueError(f"请输入 1 到 {MESSAGE_CHARS:,} 个字符。")
    return _deliver(engine, data.get("task_id"), "local/" + nonce, text=text.strip(),
                    permission=data.get("permission"), revision=data.get("revision"))


def from_dot(engine, request_id, task_id, *, reply_open, acknowledgement=""):
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 256:
        raise ValueError("无效的请求编号。")
    return _deliver(engine, task_id, "dot/" + request_id, request_id=request_id,
                    reply_open=reply_open, acknowledgement=engine._acknowledgement(acknowledgement))


def _deliver(e, key, receipt, *, request_id=None, text=None, permission=None,
             revision=None, reply_open=False, acknowledgement=""):
    with e.tx():
        turn = require_access(e, key)
        old = e.db.execute("""SELECT d.task,d.status,m.text FROM steer_deliveries d
            JOIN messages m ON m.id=d.message WHERE d.request=? AND d.scope=?""",
                           (receipt, e.permission_key)).fetchone()
        if old:
            if old["task"] != key or (text is not None and text != old["text"]):
                raise ValueError("同一条指令不能更换目标或内容。")
            return dict(task_id=key, status=old["status"], duplicate=True)
        if not can_steer(e, key):
            raise ValueError("该任务现在不能追加指令，请核对运行状态和授权。未启动新任务。")
        if request_id is not None:
            pending = e.db.execute("""SELECT p.*,i.session,i.permission,i.revision,m.text FROM pending p
                JOIN inquiries i ON i.id=p.task JOIN messages m ON m.id=i.id
                WHERE p.request=? AND p.kind='ask' AND i.scope=? AND i.enabled=1 AND m.role='user'""",
                                   (request_id, e.permission_key)).fetchone()
            if (not reply_open or not pending or time.time() - pending["sent"] >= e.timeout
                    or e.slack_request(request_id)):
                raise ValueError("只能追加尚未处理的本人 Conductor 消息。")
            if pending["session"] and pending["session"] != turn["session"]:
                raise ValueError("不能替换用户指定的会话。")
            permission, revision, text = pending["permission"], pending["revision"], pending["text"]
        if permission != e.permission or revision != e.profiles.revision:
            raise ValueError("权限或模型配置已变更，请核对后重新发送。")
        if request_id is not None:
            message = pending["task"]
            e.db.execute("DELETE FROM pending WHERE request=?", (request_id,))
            e.db.execute("DELETE FROM inquiries WHERE id=?", (message,))
            e._record_response(pending, "steer")
        else:
            message = e._msg("user", text, "steer")
        # Reserve before releasing the lock. A crash or RPC timeout cannot turn
        # the same user message into either a second steer or a new delegation.
        e.db.execute("INSERT INTO steer_deliveries VALUES (?,?,?,?,'sending')",
                     (receipt, key, e.permission_key, message))
        send = e.steers[key]

    # The RPC reader can emit progress or unbind while we await the turn ID.
    try:
        send(text)
        status = "accepted"
    except Exception:
        status = "unconfirmed"
    with e.tx():
        e.db.execute("UPDATE steer_deliveries SET status=? WHERE request=?", (status, receipt))
        if status == "accepted":
            e._event(key, "steer", "当前轮次已接收一条补充指令。")
            if acknowledgement:
                e._msg("dot", acknowledgement, "acknowledgement")
            else:
                e._msg("system", f"Codex 已接收补充指令 · 任务 {key[:8]}")
        else:
            e._event(key, "steer", "补充指令未确认送达。")
            e._msg("system", f"任务 {key[:8]} 未确认收到补充指令。未重发或新建任务，请核对进度。")
    return dict(task_id=key, status=status, duplicate=False)

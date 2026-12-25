"""Read the local Codex index without loading transcripts or changing Codex state."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3

THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def local_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _path(value):
    # Desktop and CLI store a mix of Win32 and extended-length paths.
    if os.name == "nt":
        value = value.removeprefix("\\\\?\\")
        if value.startswith(("\\", "UNC\\")):
            raise ValueError
    path = Path(value)
    if not path.is_absolute():
        raise ValueError
    return path.resolve()


def channel(provider):
    if provider == "openai":
        return "account"
    if (re.fullmatch(r"[A-Za-z0-9_-]{1,80}", provider)
            and provider not in ("ollama", "lmstudio", "openai-chat", "amazon-bedrock")):
        return "relay"
    return ""


def _entry(row, base):
    thread = row["id"]
    if not isinstance(thread, str) or not THREAD_ID.fullmatch(thread):
        return None
    name = row["label"] or "未命名会话"
    provider = row["model_provider"] or ""
    item = dict(thread=thread, provider=provider, channel=channel(provider),
                title=" ".join(name.split())[:180], workspace="", project="", updated="",
                reason="项目路径或会话索引不可用")
    try:
        stamp = datetime.fromtimestamp(row["updated_at"], timezone.utc)
        item["updated"] = stamp.isoformat(timespec="milliseconds")
        cwd = _path(row["cwd"])
        item.update(workspace=str(cwd), project=cwd.name or "本机项目")
        file = _path(row["rollout_path"])
        # Desktop may append a second UUID to the file name.
        if (not file.is_relative_to(base) or not file.name.startswith("rollout-")
                or not re.search(rf"-{thread}(?:_{THREAD_ID.pattern})?\.jsonl$", file.name)
                or not file.is_file()):
            item["reason"] = "本机会话文件不可用"
        elif not cwd.is_dir():
            item["reason"] = "原项目目录不存在"
        elif not item["channel"]:
            item["reason"] = "暂不支持原模型渠道"
        elif thread == os.environ.get("CODEX_THREAD_ID"):
            item["reason"] = "当前 Codex 会话正在使用"
        else:
            item["reason"] = ""
    except (OSError, TypeError, ValueError, OverflowError, RuntimeError):
        pass
    return item


def _index_rows(thread, *, first_messages=False):
    """Only interactive top-level threads. Never read a rollout for a sidebar title."""
    try:
        home = local_home()
        versions = [(int(m[1]), path) for path in home.glob("state_*.sqlite")
                    if (m := re.fullmatch(r"state_(\d+)\.sqlite", path.name))]
        if not versions:
            raise ValueError("没有找到本机 Codex 会话索引。")
        uri = max(versions)[1].resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            columns = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            if first_messages:
                if "first_user_message" not in columns:
                    return []
                fields = "id,substr(first_user_message,1,240) first_message"
            else:
                label = "coalesce(nullif(name,''),title)" if "name" in columns else "title"
                fields = f"id,substr({label},1,240) label,cwd,updated_at,model_provider,rollout_path"
            query = f"SELECT {fields} FROM threads WHERE archived=0 AND source IN ('vscode','cli','exec')"
            if "thread_source" in columns:
                query += " AND coalesce(thread_source,'user')='user'"
            for column in ("agent_role", "attached_thread_parent_id"):
                if column in columns:
                    query += f" AND {column} IS NULL"
            args = ()
            if isinstance(thread, list):
                if not thread:
                    return []
                query += " AND id IN (" + ",".join("?" for _ in thread) + ")"
                args = tuple(thread)
            elif thread is not None:
                query += " AND id=?"
                args = (thread,)
            return db.execute(query + " ORDER BY updated_at DESC,id", args).fetchall()
    except (OSError, RuntimeError, sqlite3.Error):
        raise ValueError("无法读取 Codex 本机会话索引。请检查版本或稍后重试。") from None


def first_messages(threads):
    """Opt-in local metadata for specific shared threads, never MCP session listings."""
    if not threads:
        return {}
    rows = _index_rows(list(threads), first_messages=True)
    return {row["id"]: row["first_message"] for row in rows if isinstance(row["first_message"], str)}


def read_index(thread=None):
    """Read the ordinary searchable index without fetching first messages."""
    rows = _index_rows(thread)
    try:
        base = (local_home() / "sessions").resolve()
        return {item["thread"]: item for r in rows if (item := _entry(r, base))}
    except (OSError, RuntimeError, sqlite3.Error):
        raise ValueError("无法读取 Codex 本机会话索引。请检查版本或稍后重试。") from None

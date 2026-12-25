"""Owner-scoped, read-only progress. Never pass CLI output or prompts to MCP."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re

from .history import read_index
from .reports import OUTCOMES


_STAGES = {
    "plan": "Codex 主 Agent 已接手，正在安排执行。",
    "work": "Codex 正在执行任务。",
    "approval": "Codex 正在自动审核操作。",
    "delegate": "主 Agent 正在协调子代理。",
    "review": "主 Agent 正在验收。",
    "rework": "主 Agent 正在处理返工。",
}
_STATUS = {
    "queued": "已接单，等待 Codex 执行。",
    "running": "Codex 主 Agent 正在执行任务。",
    "reporting": "Codex 已通过验收，等待 Dot 完成汇报。",
    "done": "Codex 已通过验收，Dot 已汇报。",
    "undelivered": "Codex 已通过验收，未收到 Dot 最终汇报。",
    "failed": "任务未完成，可在本机查看详情。",
    "cancelled": "任务已取消。",
}
_UNAVAILABLE = "找不到该委派或当前未开放访问。"


def stage_summary(events):
    """Summarize running work from chronological event records, ignoring free text."""
    for event in reversed(events):
        stage = event["stage"]
        if stage in _STAGES:
            return stage, _STAGES[stage]
    return "running", _STATUS["running"]


def require_access(engine, task_id):
    """Return a delegated turn only while still shared. Caller holds engine.lock."""
    if not (engine.delegation and isinstance(task_id, str) and re.fullmatch("[0-9a-f]{32}", task_id)):
        raise ValueError(_UNAVAILABLE)
    turn = engine.db.execute("""SELECT a.*, t.profile_id, t.permission, t.status, t.outcome, d.created
        FROM agent_turns a JOIN tasks t ON t.id=a.task JOIN delegations d ON d.task=a.task
        WHERE a.task=? AND a.scope=?""", (task_id, engine.permission_key)).fetchone()
    # Only Conductor-generated handles may be returned. An underlying CLI
    # thread identifier, even if present in a legacy row, is never a handle.
    if (not turn or turn["status"] not in _STATUS
            or not re.fullmatch("(?:local-)?[0-9a-f]{32}", turn["session"])):
        raise ValueError(_UNAVAILABLE)
    profile = engine.profiles.profiles.get(turn["profile_id"])
    if (not profile or not profile.exposed or engine._config(profile) != turn["config"]
            or turn["permission"] != engine.permission):
        raise ValueError(_UNAVAILABLE)
    if turn["session"].startswith("local-"):
        grant = engine._grant(turn["session"])
        if not grant or grant["thread"] != turn["thread"] or grant["config"] != turn["config"]:
            raise ValueError(_UNAVAILABLE)
        try:
            entry = read_index(grant["thread"]).get(grant["thread"])
        except ValueError:
            raise ValueError(_UNAVAILABLE) from None
        if engine._history_reason(entry, grant):
            raise ValueError(_UNAVAILABLE)
    return turn


def _snapshot(engine, turn):
    key, status = turn["task"], turn["status"]
    events = engine.db.execute("SELECT stage,time FROM events WHERE task=? ORDER BY rowid",
                               (key,)).fetchall()
    stage, summary = stage_summary(events) if status == "running" else (status, _STATUS[status])
    if turn["codex_mode"] == "standard":
        summary = {"running": "普通 Codex 正在执行。", "reporting": "普通 Codex 已回复，等待 Dot 汇报。",
                   "done": "普通 Codex 已回复，Dot 已汇报。",
                   "undelivered": "普通 Codex 已回复，未收到 Dot 最终汇报。"}.get(status, summary)
    if status == "failed" and turn["outcome"] in OUTCOMES:
        summary = OUTCOMES[turn["outcome"]]
    # A desktop request may have waited before Dot accepted it.
    start = datetime.fromtimestamp(turn["created"], timezone.utc)
    updated = max(start, datetime.fromisoformat(events[-1]["time"])) if events else start
    end = datetime.now(timezone.utc) if status in ("queued", "running") else updated
    grant = engine._grant(turn["session"])
    workspace = grant["workspace"] if grant else engine.workspace
    return dict(task_id=key, session_id=turn["session"], project=Path(workspace).name or "本机项目",
                status=status, stage=stage, summary=summary, codex_mode=turn["codex_mode"],
                started_at=start.isoformat(timespec="milliseconds"),
                updated_at=updated.isoformat(timespec="milliseconds"),
                elapsed_seconds=max(0, int((end - start).total_seconds())),
                can_steer=status == "running" and engine.can_steer(key))


def list_active_agents(engine):
    """List accepted, queued or running main agents. A pending message is not an agent."""
    with engine.lock:
        rows = engine.db.execute("""SELECT a.task FROM agent_turns a JOIN tasks t ON t.id=a.task
            JOIN delegations d ON d.task=a.task WHERE a.scope=? AND t.status IN ('queued','running')
            ORDER BY d.created DESC""", (engine.permission_key,)).fetchall()
        agents = []
        for row in rows:
            try:
                turn = require_access(engine, row["task"])
            except ValueError:
                continue
            agents.append(_snapshot(engine, turn))
        return {"agents": agents}


def get_agent_progress(engine, task_id):
    """A single delegated turn remains queryable if it finished after listing."""
    with engine.lock:
        return _snapshot(engine, require_access(engine, task_id))

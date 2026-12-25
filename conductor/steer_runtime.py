"""One private Codex app-server over stdio per steerable task."""
from __future__ import annotations

from concurrent.futures import Future
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import subprocess
from threading import Lock, Thread
import time
import tomllib

from .history import THREAD_ID, local_home

_ITEMS = {"agentMessage": "agent_message", "commandExecution": "command_execution",
          "mcpToolCall": "mcp_tool_call", "collabAgentToolCall": "collab_tool_call"}


class Unsupported(Exception):
    """Safe to use ordinary exec. No prompt has been submitted."""


def _settings(home, cwd, provider):
    # app-server lacks exec's --ignore-user-config. Never merge an existing
    # provider's credentials/headers into a relay or start user MCP commands.
    try:
        for root in (cwd, *cwd.parents):
            if root == Path.home():
                break
            if (root / ".codex/config.toml").exists():
                raise Unsupported
            if (root / ".git").exists():
                break
        config = home / "config.toml"
        if not config.exists():
            return []
        with config.open("rb") as source:
            user = tomllib.load(source)
        if (user.keys() & {"openai_base_url", "chatgpt_base_url", "model_catalog_json",
                           "model_instructions_file", "developer_instructions", "permissions",
                           "experimental_realtime_ws_base_url", "profile", "profiles"}
                or user.get("sandbox_workspace_write", {}).get("writable_roots")
                or user.get("shell_environment_policy", {}).get("set")):
            raise Unsupported
        existing = user.get("model_providers", {}).get(provider, {})
        if existing.keys() - {"name", "base_url", "wire_api", "env_key", "requires_openai_auth"}:
            raise Unsupported
        disabled = ["-c", "notify=[]", "-c", "features.api_key_model_discovery=false"]
        for server in user.get("mcp_servers", {}):
            if server == "repo" or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", server):
                raise Unsupported
            disabled.extend(["-c", f"mcp_servers.{server}.enabled=false"])
        return disabled
    except (AttributeError, OSError, TypeError, ValueError):
        raise Unsupported from None


def _command(argv, env, cwd):
    """Translate exec-only switches. Reuse validated provider, tool and policy flags."""
    if argv[1:2] != ["exec"]:
        raise Unsupported
    args = [argv[0], "app-server", "--stdio", "--enable", "multi_agent"]
    params = {"cwd": str(cwd), "approvalPolicy": "never", "modelProvider": "openai"}
    flags = iter(argv[2:])
    for flag in flags:
        if flag in ("-c", "--enable", "--disable"):
            value = next(flags)
            if flag == "-c" and value.startswith("model_provider="):
                params["modelProvider"] = json.loads(value.split("=", 1)[1])
            args.extend([flag, value])
        elif flag in ("--web-search", "--effort"):
            key = "web_search" if flag == "--web-search" else "model_reasoning_effort"
            args.extend(["-c", f"{key}={next(flags)}"])
        elif flag in ("--sandbox", "--model"):
            params[flag[2:]] = next(flags)
        elif flag == "--read-memories":
            args.extend(["-c", "memories.use_memories=true"])
        elif flag == "--ephemeral":
            params["ephemeral"] = True
        elif flag not in ("--ignore-user-config", "--subagents", "--json", "--skip-git-repo-check"):
            raise Unsupported
    if params["modelProvider"] == "openai":
        args.extend(["-c", 'model_provider="openai"'])
    elif not any(flag.startswith("cli_auth_credentials_store=") for flag in args):
        args.extend(["-c", 'cli_auth_credentials_store="ephemeral"'])
    for feature in ("hooks", "apps", "plugins"):
        if feature not in args:
            args.extend(["--disable", feature])
    home = Path(env["CODEX_HOME"]) if "CODEX_HOME" in env else local_home()
    args.extend(_settings(home, Path(cwd), params["modelProvider"]))
    return args, params


class _Rpc:
    """Keep pipe reads and writes off the cancellation and HTTP request threads."""

    def __init__(self, proc, limit):
        self.proc = proc
        self.limit = limit
        self.inbox, self.outbox = SimpleQueue(), SimpleQueue()
        self.lock = Lock()
        self.pending = {}
        self.closed = False
        self.serial = 0
        self.writer = Thread(target=self._write, daemon=True)
        self.reader = Thread(target=self._read, daemon=True)
        self.writer.start()
        self.reader.start()

    def _write(self):
        try:
            with self.proc.stdin as pipe:
                while (message := self.outbox.get()) is not None:
                    pipe.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                    pipe.flush()
        except (OSError, ValueError):
            self.close()

    def _read(self):
        remaining = self.limit
        try:
            with self.proc.stdout as pipe:
                while line := pipe.readline(remaining + 1):
                    remaining -= len(line)
                    if remaining < 0:
                        self.inbox.put(RuntimeError("CLI 事件流超出限制"))
                        break
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        raise ValueError
                    if "method" in msg:
                        if "id" in msg:
                            # No interactive approvals, tool execution or credential callbacks.
                            self.outbox.put({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported"}})
                        else:
                            self.inbox.put(msg)
                    else:
                        with self.lock:
                            if future := self.pending.pop(msg.get("id"), None):
                                future.set_result(None if msg.get("error") else msg.get("result"))
        except (OSError, ValueError, TypeError, RecursionError):
            self.inbox.put(RuntimeError("Codex 事件流无效，请检查 CLI 版本。"))
        finally:
            self.close()

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                for future in self.pending.values():
                    future.set_result(None)
                self.pending.clear()
                self.inbox.put(RuntimeError("Codex 运行连接已断开，未确认交付。"))
                self.outbox.put(None)

    def call(self, method, params, check=None, timeout=8):
        with self.lock:
            if self.closed:
                return None
            self.serial += 1
            key = self.serial
            future = self.pending[key] = Future()
            self.outbox.put({"id": key, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                if check:
                    check()
                try:
                    result = future.result(timeout=0.1)
                    return result if isinstance(result, dict) else None
                except TimeoutError:
                    pass
            return None
        finally:
            with self.lock:
                self.pending.pop(key, None)


def _input(text):
    return [{"type": "text", "text": text}]


def _steer(rpc, thread, turn, text):
    if not isinstance(text, str) or not text.strip() or len(text) > 8000 or "\x00" in text:
        raise ValueError("补充指令应为 1 至 8000 个字符。")
    result = rpc.call("turn/steer", {"threadId": thread, "expectedTurnId": turn, "input": _input(text)})
    if not result or result.get("turnId") != turn:
        raise ValueError("未确认 Codex 接收补充，任务可能已结束。请核对进度，不会自动重发。")


def _check_thread(data, params, resume):
    thread = data.get("thread", {}).get("id")
    if not isinstance(thread, str) or not THREAD_ID.fullmatch(thread) or (resume and thread != resume):
        raise RuntimeError("Codex 返回了不匹配的会话编号，已停止。")
    sandbox = data.get("sandbox") or {}
    expected = {"read-only": "readOnly", "workspace-write": "workspaceWrite",
                "danger-full-access": "dangerFullAccess"}[params["sandbox"]]
    # Windows can restrict workspace-write to read-only without an installed
    # sandbox backend. Keep this stricter boundary and tell the owner.
    if (data.get("approvalPolicy") != "never"
            or sandbox.get("type") != expected and not (
                expected == "workspaceWrite" and sandbox.get("type") == "readOnly")
            or expected != "dangerFullAccess" and sandbox.get("networkAccess") is not False
            or data.get("modelProvider") != params["modelProvider"]
            or "model" in params and data.get("model") != params["model"]
            or Path(data.get("cwd", "")).resolve() != Path(params["cwd"]).resolve()):
        raise RuntimeError("Codex 会话的权限、渠道、模型或目录与本次授权不匹配，未提交任务。")
    return thread


def _collect(rpc, check, events, thread, turn, max_output):
    reply = b""
    while True:
        check()
        try:
            msg = rpc.inbox.get(timeout=0.1)
        except Empty:
            continue
        if isinstance(msg, RuntimeError):
            raise msg
        kind, body = msg["method"], msg.get("params") or {}
        if body.get("threadId") != thread:
            continue
        if kind == "turn/completed":
            final = body.get("turn", {})
            if final.get("id") != turn:
                continue
            if final.get("status") != "completed" or final.get("error"):
                events.accept({"type": "turn.failed", "error": final.get("error")})
                raise RuntimeError(events.hint or "Codex 会话未正常完成，未确认交付。")
            if not reply.strip():
                raise RuntimeError("Codex 缺少最终报告。")
            events.accept({"type": "turn.completed"})
            return reply
        if body.get("turnId") != turn:
            continue
        if kind == "error":
            events.accept({"type": "error", "error": body.get("error")})
        if kind != "item/completed":
            continue
        item = body.get("item") or {}
        tag = item.get("type")
        if tag == "userMessage":
            # A steer may follow an already streamed answer. It needs a fresh report.
            reply = b""
        elif tag == "agentMessage" and item.get("phase") in (None, "final_answer"):
            reply = item["text"].encode()
            if len(reply) > max_output:
                raise RuntimeError("CLI 回复超出限制")
        elif tag in _ITEMS:
            item["type"] = _ITEMS[tag]
            if tag == "collabAgentToolCall":
                item["tool"] = re.sub(r"([A-Z])", r"_\1", item.get("tool", "")).lower()
            events.accept({"type": "item.completed", "item": item})


def run_turn(argv, prompt, cwd, env, check, events, control, resume, schema, kill_tree, max_stream, max_output):
    args, params = _command(argv, env, cwd)
    check()
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                start_new_session=os.name != "nt")
    except OSError:
        raise Unsupported from None
    rpc = _Rpc(proc, max_stream)
    complete = False
    try:
        client = {"name": "dot_conductor", "version": "1.0"}
        if not rpc.call("initialize", {"clientInfo": client}, check):
            raise Unsupported
        rpc.outbox.put({"method": "initialized"})
        if resume:
            params.update(threadId=resume, excludeTurns=True)
        data = rpc.call("thread/resume" if resume else "thread/start", params, check, timeout=60)
        if not data:
            raise Unsupported
        thread = _check_thread(data, params, resume)
        if params["sandbox"] == "workspace-write" and data["sandbox"]["type"] == "readOnly":
            events.emit("work", "Codex 沙箱将本次仓库开发限制为只读，未授予写权限。")
        events.accept({"type": "thread.started", "thread_id": thread})
        check()
        # From this point onwards a lost acknowledgement must never cause a replay.
        started = rpc.call("turn/start", {"threadId": thread, "input": _input(prompt),
                                          "outputSchema": schema}, check, timeout=60)
        turn = (started or {}).get("turn", {}).get("id")
        if not isinstance(turn, str) or not turn:
            raise RuntimeError("无法确认 Codex 已启动本轮任务，未自动重试。")
        control.bind(lambda text: _steer(rpc, thread, turn, text))
        reply = _collect(rpc, check, events, thread, turn, max_output)
        complete = True
        return reply
    finally:
        rpc.close()
        try:
            control.bind(None)
        finally:
            if complete:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                kill_tree(proc)
            rpc.writer.join(timeout=1)
            rpc.reader.join(timeout=1)

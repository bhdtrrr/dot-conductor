"""Manual paid smoke test. Real Codex and dots-bridge, simulated Dot subscription only."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import socket
import tempfile
import time

from conductor.bridge import DotBridge
from conductor.engine import Engine


async def exercise(service, settings, origin, root):
    engine = Engine(root / "desktop.db", mode="live", workspace=str(Path.cwd()),
                    bridge=DotBridge(origin, settings.api_key))
    try:
        goal = ("请审查这份待交付草稿并在本次会话内返工修正。草稿写着「本项目要求 Python 3.8，"
                "命令入口是 app.py」。以仓库 pyproject.toml 为准，逐项核查，给出修订结论和行号，"
                "并复核修订结果。用中文回答。")
        key = engine.submit(goal, goal=True)
        seen = 0

        async def until(predicate):
            nonlocal seen
            async with asyncio.timeout(300):
                while True:
                    task = engine.state()["tasks"][0]
                    for item in task["events"][seen:]:
                        print(item["time"], item["stage"], item["text"], flush=True)
                    seen = len(task["events"])
                    if task["status"] in ("failed", "undelivered", "cancelled"):
                        raise RuntimeError(task["result"])
                    if predicate(task):
                        return task
                    await asyncio.sleep(0.15)

        async def sent(kind):
            async with asyncio.timeout(15):
                while True:
                    row = await service.store.by_idempotency_key(f"{kind}-{key}")
                    if row:
                        return row
                    await asyncio.sleep(0.1)

        request = await sent("goal")
        assert goal in request["text"]
        await service.reply_to_app(request["request_id"], "测试订阅端提供的背景：按项目声明核对。")
        task = await until(lambda t: t["status"] == "reporting")
        report = await sent("report")
        assert request["request_id"] != report["request_id"]
        assert task["result"] in report["text"] and goal in report["text"]
        assert "3.11" in task["result"] and "conductor.__main__:main" in task["result"]
        assert any(e["stage"] == "rework" for e in task["events"])
        await service.report_progress(report["request_id"], "测试订阅端整理中", idempotency_key="step1")
        await until(lambda t: t["events"][-1]["text"] == "Dot 正在整理汇报。")
        assert engine.state()["tasks"][0]["status"] == "reporting"
        reply = "测试订阅端回执（非官方 Dot）\n" + task["result"]
        await service.reply_to_app(report["request_id"], reply)
        task = await until(lambda t: t["status"] == "done")
        assert engine.state()["messages"][-1]["text"] == reply
        assert len(engine.state()["tasks"]) == 1
        async with asyncio.timeout(10):
            while await service.get_consumer_cursor("dot-conductor", "default") != 3:
                await asyncio.sleep(0.1)
        print(json.dumps(task, ensure_ascii=False))
        print("PASS: real Codex and dots-bridge, fixture replies, 3 events acknowledged")
    finally:
        await asyncio.to_thread(engine.close)


async def main(exercise_fn=exercise, *, service_factory=None):
    import uvicorn
    from dots_bridge import DotsBridge, Settings, create_app
    from dots_bridge.config import write_config

    with tempfile.TemporaryDirectory() as tmp, closing(socket.socket()) as sock:
        root = Path(tmp)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        settings = Settings.from_file(write_config(root / "bridge.toml", origin))
        settings.port = port
        service = service_factory(settings, root) if service_factory else DotsBridge(settings)
        # Use a fresh store and keep outbound webhooks off. Only the subscriber
        # side is simulated. Engine sends and consumes via the real HTTP API.
        app = create_app(settings, bridge=service, start_worker=False)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                              log_level="error", access_log=False))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    await asyncio.sleep(0.1)
            await service.store.save_subscription({
                "id": "sub_local", "owner": settings.owner_user_id, "channel": "default",
                "destination": {"url": "https://unused.invalid", "secret": "unused"},
                "expires_at": time.time() + 3600, "verified_at": time.time(),
            })
            await exercise_fn(service, settings, origin, root)
        finally:
            server.should_exit = True
            await serving


if __name__ == "__main__":
    asyncio.run(main())

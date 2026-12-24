"""python -m conductor launches a desktop window; --web is for diagnostics."""
import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sys
import threading

from .bridge import DotBridge, BridgeError
from .engine import Engine
from .server import DesktopServer


@contextmanager
def one_instance(path):
    # An OS-held file lock is released on crash. Sharing an inbox cursor would
    # otherwise allow a second instance to acknowledge the first one's replies.
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("当前模式已有一个桌面实例在运行。") from None
        yield


def main():
    p = argparse.ArgumentParser(description="Dot Conductor · 默认运行离线演示")
    p.add_argument("--web", action="store_true", help="仅输出一次性本机网址，供调试")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="连接 Dot，Codex 主 Agent 执行，Dot 汇报结果")
    modes.add_argument("--local-codex", action="store_true",
                       help="仅委派，直接调用登录的 Codex CLI，不连接 dot")
    p.add_argument("--workspace", type=Path, help="已授权分析的本地 Git 仓库")
    delivery = p.add_mutually_exclusive_group()
    delivery.add_argument("--share-results", action="store_true",
                          help="向 Dot 发送验收报告前 2000 字符，由 Dot 汇报（--live 默认）")
    delivery.add_argument("--private-results", action="store_true",
                          help="仅保存在本地，不向 Dot 发送报告")
    p.add_argument("--data-dir", type=Path, default=Path.home() / ".dot-conductor")
    args = p.parse_args()
    mode = "live" if args.live else "codex" if args.local_codex else "demo"
    workspace, bridge, name = None, None, "demo"
    if (args.share_results or args.private_results) and not args.live:
        p.error("仅 --live 支持 --share-results 或 --private-results。")
    if args.live or args.local_codex:
        if not args.workspace or not (args.workspace / ".git").exists():
            p.error("请用 --workspace 指定已获授权的本地 Git 仓库根目录。")
        workspace = str(args.workspace.resolve())
    elif args.workspace:
        p.error("请用 --live 或 --local-codex 指定执行模式。")
    if args.live:
        url = os.environ.get("DOT_BRIDGE_URL", "http://127.0.0.1:8765")
        token = os.environ.get("DOT_BRIDGE_TOKEN", "")
        if not token:
            p.error("请先配置 DOT_BRIDGE_TOKEN，详见 docs/bridge.md。")
        try:
            bridge = DotBridge(url, token)
        except BridgeError as exc:
            p.error(str(exc))
        name = "live-" + hashlib.sha256((url + "\n" + workspace).encode()).hexdigest()[:16]
    elif args.local_codex:
        name = "codex-" + hashlib.sha256(workspace.encode()).hexdigest()[:16]
    if not args.web:
        try:
            import webview
        except ImportError:
            p.error('请先安装桌面依赖 python -m pip install ".[desktop]"，或用 --web 本地测试。')
    args.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with one_instance(args.data_dir / f"{mode}.lock"):
        engine = Engine(args.data_dir / f"{name}.sqlite3", mode=mode, bridge=bridge,
                        workspace=workspace, share_results=args.live and not args.private_results)
        try:
            with DesktopServer(engine) as server:
                if args.web:
                    print("一次性入口，仅本机使用。请勿分享。", flush=True)
                    print(server.start_url, flush=True)
                    try:
                        server.serve_forever()
                    except KeyboardInterrupt:
                        pass
                else:
                    service = threading.Thread(target=server.serve_forever, daemon=True)
                    service.start()
                    try:
                        webview.create_window("Dot Conductor", server.start_url, width=1180,
                                              height=790, min_size=(440, 560))
                        webview.start(gui="edgechromium" if sys.platform == "win32" else None,
                                      private_mode=True)
                    finally:
                        server.shutdown()
                        service.join()
        finally:
            engine.close()


if __name__ == "__main__":
    main()

"""Local-only administration for the per-user Dot Conductor service."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import tomllib
from urllib.parse import urlsplit

from .online import BASE, HOME, SCOPE, fingerprint


def bind():
    settings = tomllib.loads((BASE / "online.toml").read_text(encoding="utf8"))
    db = (BASE / settings["db_path"]).resolve()
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        grants = conn.execute("""SELECT grant_id, scopes FROM oauth_grants
            WHERE resource=? AND subject=? AND client_id=? AND access_expires_at>?""",
            (settings["public_base_url"] + "/mcp", settings["owner_user_id"],
             settings["client_id"], time.time())).fetchall()
    if len(grants) != 1 or set(json.loads(grants[0][1])) != {"messages:reply", "events:read", SCOPE}:
        raise SystemExit("需要唯一有效的 Dot Conductor Live 完整授权。")
    if urlsplit(settings["redirect_uri"]).hostname != "chatgpt.com":
        raise SystemExit("回调地址必须属于 ChatGPT。")
    with (BASE / "owner.grant").open("x", encoding="ascii") as f:
        f.write(fingerprint(grants[0][0]))
    print("已绑定当前 OAuth 授权。")


def install():
    from win32com.client import Dispatch
    shell = Dispatch("WScript.Shell")
    python = BASE / ".venv/Scripts/pythonw.exe"
    for dep in [python, BASE / "online.toml", BASE / "client.toml", BASE / "owner.grant",
                BASE / "bin/ngrok/ngrok.exe", BASE / "ngrok.dpapi", BASE / "agent.yml"]:
        if not dep.is_file():
            raise SystemExit(f"缺少部署文件 {dep.name}")
    source = Path(__file__).resolve().parent
    dest = HOME / "app/conductor"
    for file in [*source.glob("*.py"), *source.joinpath("ui").glob("*")]:
        if file.is_file():
            target = dest / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.resolve() != file:
                shutil.copy2(file, target)
    link = shell.CreateShortcut(str(Path(shell.SpecialFolders("Startup")) / "Dot Conductor Live.lnk"))
    link.TargetPath = str(python)
    link.Arguments = "-I app/conductor/service.py"
    link.WorkingDirectory = str(HOME)
    link.IconLocation = str(dest / "ui/icon.ico") + ",0"
    link.Description = "Dot Conductor Live"
    link.Save()
    print("当前 Windows 用户登录后将启动 Dot Conductor Live。")


def start():
    (HOME / "offline").unlink(missing_ok=True)
    subprocess.Popen([str(BASE / ".venv/Scripts/pythonw.exe"), "-I", "app/conductor/service.py"],
                     cwd=HOME, creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("bind", "install", "start", "open", "stop", "restart", "status"))
    action = parser.parse_args().action
    if action == "bind":
        bind()
    elif action == "install":
        install()
    elif action == "start":
        start()
    elif action == "open":
        (HOME / "open").touch()
        start()
    elif action == "stop":
        (HOME / "offline").touch()
    elif action == "restart":
        (HOME / "restart").touch()
        start()
    else:
        path = HOME / "status.json"
        status = json.loads(path.read_text(encoding="utf8")) if path.is_file() else {}
        if (HOME / "offline").exists() or time.time()-status.get("updated", 0) > 20:
            print("离线")
        else:
            print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()

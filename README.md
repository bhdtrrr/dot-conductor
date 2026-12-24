# Dot Conductor

把现有的 dot 放进独立的 Windows 窗口。左边聊需求，右边看规划、执行和验收。**对话**可以随时继续，**委派**才会授权本地编排者分析项目。

这是第一个可运行的原型。演示模式不调用外部模型。真实模式的桥接、调度、取消和验收已通过模拟服务测试，尚未用真实 dot、Windows 桌面和付费模型联合验收。

## 先运行演示

Windows 10/11 安装 Python 3.11 或更高版本（包含 Python Launcher）和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 后，解压项目，双击 **Start-Demo.cmd**。首次启动会联网安装桌面依赖到本项目的虚拟环境。也可以在项目目录手工运行。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[desktop]"
.\.venv\Scripts\python.exe -m conductor
```

1. 点击「梳理项目结构」，确认内容后按 Enter。右侧会显示两项并行检查和一次汇总。
2. 窗口会切回「对话」。任务运行时可以继续发消息，或展开任务点「取消任务」。
3. 重启后查看已保存的记录。演示报告会明确标注模拟结果。

可选的无桌面调试入口为 `python -m conductor --web`。从源代码目录运行只需要 Python 标准库，打开终端输出的一次性本机链接。链接仅用于本次启动，勿分享。

## 接入自己的 dot

按 [桥接配置](docs/bridge.md) 在独立环境部署 dots-bridge，连接自己的 dot 并确认事件订阅。配置好环境变量和 Codex CLI 登录，在项目目录运行以下命令。把示例路径换成允许模型读取的 Git 仓库。

```powershell
$env:DOT_CODEX_EFFORT = "xhigh"
$env:DOT_WORKER_EFFORT = "medium"
.\.venv\Scripts\python.exe -m conductor --live --workspace "D:\Projects\your-repo"
```

用 `DOT_CODEX_MODEL` 选择账号可用的模型。默认由独立 Codex 会话负责规划与验收。设置 `DOT_REVIEWER=claude` 可用已登录的 Claude Code 复核。模型配置、配额及超时见 [只读编排](docs/orchestration.md)。

### 一次委派如何完成

1. 你选择「委派」，桌面程序保存原话，将目标发给 dot，请它补充相关背景。普通聊天、主动推送、进度消息均不能直接启动本地执行。
2. 收到与本次请求匹配的最终回复后，程序将原始目标与背景分开传入规划模型。等待背景超过 180 秒会结束本次委派，迟到的回复不会启动工作。
3. 强模型输出依赖关系。程序校验后，每项委派最多拆为 4 个子任务，同时运行至多 2 个。整个应用允许 2 项委派同时运行。独立会话验收后，结果显示在任务详情。
4. 默认报告保存在本地。启动时加 `--share-results`，会把通过验收的报告前 2000 个字符原样发给 dot。内容不会自动脱敏。这个选项不会使所有聊天历史或模型记忆互相同步。

### 数据与限制

- 「桥接在线」只表明本机能读取桥接服务。真正连通要以收到 dot 的匹配回复为准。异步事件不保证首句延迟，消息可能合并或乱序到达。
- 首版支持只读分析，暂不修改项目、推送代码、自动重规划或远程部署。只有在桌面程序运行期间才执行本地任务，关闭窗口会取消未完成任务，异常退出后不会自动重放。
- 历史保存在用户目录的 `.dot-conductor` 中，SQLite 数据未加密。演示和真实数据分开，真实记录按桥接地址和项目路径区分。一个桥接服务仅配一个消费者，切换账户请分开使用桥接服务和数据目录。删除本机记录前先退出程序，删除本机记录不影响上游存储。
- 请先在不含私密内容的测试仓库验证。即使不回传报告，目标仍会交给 dot，相关项目内容仍可能被 CLI 发给模型供应商。不要将本程序的本机 HTTP 端口对公网开放。

## 开发

```sh
python -m unittest discover -v
node --check conductor/ui/app.js
```

测试使用临时目录、回环 HTTP 服务、模拟回复和本地测试子进程。无需登录。查看[调研和选型](docs/reuse.md)及[真实环境验收清单](docs/acceptance.md)。

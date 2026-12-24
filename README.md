# Dot Conductor

可在官方 Dot 私聊或 Windows 桌面提出需求，由 Codex 主 Agent 自主执行、分工、验收和返工，再由 Dot 汇报结果。普通聊天和推送不会启动 Codex。

## 直接在官方 Dot 中委派

已安装常驻服务时，直接对 Dot 说「帮我核对本机 dot-conductor 仓库的命令行入口，给出源码行号」。Dot 通过专用 OAuth 工具提交目标。双击 **Start-Online.cmd**，在输入框上方点「权限」选择只读、仓库开发或完全访问。新安装默认只读。在线客户端的档位同时适用于本机和已绑定 Dot 的新委派，关闭窗口后继续生效。

点「Dot 回复」查看桥接回传的内容。展开后台任务，可分别查看「Dot 最终汇报」和「本地执行报告」。官方私聊中未回传的消息不会同步。点右上角「桥接在线」可以查看订阅状态或暂停新委派。

点输入框上方的 **模型** 管理当前 ChatGPT 账号和自定义 Responses API。快速测试、完整测试和正式委派均使用本机 Codex CLI。完整测试会核对一次只读工具调用和结构化验收报告。测试会消耗额度，不会保存或开放草稿。主 Agent 和子 Agent 共用配置，初始默认沿用当前账号。新增配置默认仅本机可见，勾选「向 Dot 开放」后可在私聊中按名称指定。详见[模型与渠道](docs/online.md#模型与渠道)。

个人部署需要独立的 HTTPS 域名、已登录的 Codex CLI 和官方 Dot 的 MCP Events 权限。详见[常驻客户端与权限边界](docs/online.md)。下述普通 `--live` 模式与常驻客户端共用端口和收件箱锁，不能同时运行。

默认演示模式不消耗模型额度。只想在 Windows 上验证真实 Agent 时，可以直接委派给 Codex。要使用官方 dot 的对话和背景信息，还需单独配置桥接和事件订阅。

## 先运行演示

Windows 10/11 安装 Python 3.11 或更高版本（包含 Python Launcher）和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 后，解压项目，双击 **Start-Demo.cmd**。首次启动会联网安装桌面依赖到本项目的虚拟环境。也可以在项目目录手工运行。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[desktop]"
.\.venv\Scripts\python.exe -m conductor
```

1. 点击「梳理项目结构」，确认内容后按 Enter。右侧会显示模拟的接手、执行和验收记录。
2. 窗口会切回「对话」。任务运行时可以继续发消息，或展开任务点「取消任务」。
3. 重启后查看已保存的记录。演示报告会明确标注模拟结果。

可选的无桌面调试入口为 `python -m conductor --web`。从源代码目录运行只需要 Python 标准库，打开终端输出的一次性本机链接。链接仅用于本次启动，勿分享。

## 本地直接调用 Codex

确认已登录 Codex，双击 **Start-Codex.cmd**，默认分析本仓库。启动器会先在 PATH 中查找 Codex CLI，在 Windows 上也会尝试使用已安装的 Codex 桌面版。启动本身不会发起模型请求。

1. 确认右上角显示「本地 Codex」，核对输入框上方的权限和起始仓库。此模式的权限单独保存。
2. 输入目标并按 Enter 委派。每次委派启动一个 Codex 主会话，主 Agent 自己决定是否分派子代理。模型调用会使用已登录账号的额度。目标和相关项目内容可能发送给模型提供商。只选择允许分析的仓库。
3. 在「后台任务」中展开委派，可查看进度、取消或阅读验收报告。此模式没有 dot 对话和报告回传，历史按仓库隔离。

已有虚拟环境且终端可以运行 `codex` 时，也可以手动指定目标仓库。

```powershell
.\.venv\Scripts\python.exe -m conductor --local-codex --workspace "D:\Projects\your-repo"
```

## 接入自己的 dot

按 [桥接配置](docs/bridge.md) 在独立环境部署 dots-bridge，连接自己的 dot 并确认事件订阅。配置好环境变量和 Codex CLI 登录，在项目目录运行以下命令。把示例路径换成允许模型读取的 Git 仓库。

**回传默认值已变更。** 现在 `--live` 会将原始目标和通过验收的报告前 2000 个字符发送给 Dot，内容不会自动脱敏。只需 Dot 补充背景时请加 `--private-results`。原有的 `--share-results` 参数仍可用。

```powershell
$env:DOT_CODEX_EFFORT = "xhigh"
.\.venv\Scripts\python.exe -m conductor --live --workspace "D:\Projects\your-repo"
```

首次初始化可用 `DOT_CODEX_MODEL` 指定内置账号的模型。保存过模型配置后，以面板为准。请使用支持 `codex exec --subagents --json` 的 CLI。配置、权限和超时见 [Codex 编排](docs/orchestration.md)。

### 一次委派如何完成

1. 你选择「委派」，桌面程序保存原话，将目标发给 dot，请它补充相关背景。普通聊天、主动推送、进度消息均不能直接启动本地执行。
2. 收到与本次请求匹配的最终回复后，程序将原始目标与背景分开传入 Codex。等待背景超过 180 秒会结束本次委派，迟到的回复不会启动工作。
3. 主 Agent 可以独立完成，也可以动态分派原生子代理、补查证据、修改结果并自行验收。桌面展示 CLI 的公开进度、分派事件和主 Agent 的返工与验收记录。
4. 验收通过后，本机先保存报告，随后进入「等待 Dot 汇报」。收到与交付请求匹配的最终回复，任务才显示「已完成」。发送失败、超时或取消汇报时显示「未收到汇报」，本地报告仍可查看。执行失败时仅通知 Dot 未完成，原始错误和未验收结果留在本机。

### 数据与限制

- 「桥接在线」只表明本机能读取桥接服务。真正连通要以收到 dot 的匹配回复为准。异步事件不保证首句延迟，消息可能合并或乱序到达。
- 完全访问允许以当前系统用户身份执行命令、联网和读写仓库外的文件，有误删、泄密风险。前台模式关闭窗口会取消仍在执行的任务。常驻客户端的窗口可以独立关闭。重启不会自动重新派发。已保存请求编号的 Dot 汇报可继续接收。
- 历史保存在用户目录的 `.dot-conductor` 中，SQLite 数据未加密。演示、本地 Codex 和 dot 桥接三种模式分别存储，桥接记录按服务地址和项目路径区分。一个桥接服务仅配一个消费者，切换账户请分开使用桥接服务和数据目录。删除本机记录前先退出程序，删除本机记录不影响上游存储。
- 请先在不含私密内容的测试仓库验证。即使不回传报告，目标仍会交给 dot，相关项目内容仍可能被 CLI 发给模型供应商。不要将本程序的本机 HTTP 端口对公网开放。

## 开发

```sh
python -m unittest discover -v
node --check conductor/ui/app.js
```

测试使用临时目录、回环 HTTP 服务、模拟回复和本地测试子进程。无需登录。查看[调研和选型](docs/reuse.md)及[真实环境验收清单](docs/acceptance.md)。

<p align="center">
  <img src="conductor/ui/icon.svg" width="72" height="72" alt="">
</p>

<h1 align="center">Dot Conductor</h1>

<p align="center">
  <strong>把需求交给 Dot，让本机 Codex 在原会话里执行、验收，再由 Dot 汇报。</strong><br>
  Dot Conductor 是连接官方 Dot 与本机 Codex CLI 的 Windows 工作台。<br>
  任务在后台运行时，你可以继续对话、追加要求，也可以直接向执行任务的 Codex 提问。
</p>

<p align="center">
  <a href="#核心优势">核心优势</a> ·
  <a href="#在线委派如何工作">委派流程</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/online.md#新机器部署清单">常驻部署</a> ·
  <a href="docs/orchestration.md">执行与验收</a> ·
  <a href="#权限与数据">权限与数据</a> ·
  <a href="docs/acceptance.md">验收清单</a>
</p>

![Dot Conductor 工作台，左侧为 Dot 对话，右侧为后台任务、执行记录与验收报告](docs/images/workspace.png)

<p align="center"><em>工作台示例使用模拟数据。左侧与 Dot 沟通，右侧按项目和会话跟踪执行结果。</em></p>

## 核心优势

| 场景 | Dot Conductor 如何处理 |
| --- | --- |
| **[把任务交给合适的 Codex](docs/online.md#普通-codex-与编排-codex)** | 简单查询由普通 Codex 直接回答。多步骤任务由编排 Codex 决定是否分派子代理，核对交付、按需返工。你也可以点名使用哪种模式。 |
| **[让长任务在后台运行](docs/limits.md)** | 关闭常驻客户端窗口后，任务继续执行。Conductor 不因运行时间、静默时间或累计日志量终止任务。不同会话并行执行，超过本机并发数时自动排队。 |
| **[减少人工审批](docs/orchestration.md#完全访问与自动审核)** | 完全访问下，普通操作直接执行，需要审批且符合条件的操作由 Codex 自动审核。审核结果与任务验收分开记录。 |
| **[执行中补充要求](docs/online.md#查询进度和补充指令)** | 让 Dot 查询进度、转交补充消息，或在任务详情直接追加。原任务继续执行，客户端显示接收状态。 |
| **[在原会话里继续](#与-codex-直聊)** | 同一会话的多轮任务合并显示，支持自定义名称。可核对用户原话、Dot 的委派背景和 Codex 的原始回复，也可直接追问。 |
| **[自己选模型和渠道](#会话与模型)** | 使用当前 ChatGPT 账号或兼容 Responses API 的中转服务。按配置预设模型、推理强度和上下文窗口，分别决定哪些模型和本机会话向 Dot 开放。 |

## 在线委派如何工作

在常驻客户端或已绑定的官方 Dot 私聊中直接说明需求。Dot 可以自己回答、追问细节，或通过 MCP 调用本机 Codex。普通问答和进度查询不会创建新的 Codex 任务。

> 继续昨天的登录超时排查。修复重复弹窗，补齐回归用例，跑完测试把结果告诉我。

1. **Dot 确认任务。** 在已开放的会话中匹配上次的工作，必要时向你澄清。客户端核对任务来源、会话、模型和本机权限，接单后显示确认消息。
2. **Codex 执行。** 这类需要修复和测试的任务可以交给编排 Codex。它自行决定分工，检查测试证据，必要时返工。此时仍可向 Dot 提问，或追加一句“再测一下第三次重试成功的情况”。
3. **Dot 汇报。** 本机先保存结果，再将目标、答复及可用的验收和返工记录交给 Dot。受阻或部分完成的任务保留原状态。即使最终汇报尚未送达，也能在本机查看执行结果。

| 接下来想做什么 | 如何操作 | 会话和任务 |
| --- | --- | --- |
| 查看进度 | 问 Dot “现在跑到哪一步了？” | 只查询已有任务 |
| 修改当前要求 | 在运行中的任务点「补充指令」，或请 Dot 转交 | 同一会话、同一轮任务 |
| 继续之前的工作 | 打开会话后点「通过 Dot 继续」 | 原会话开启新一轮 |
| 直接追问执行者 | 点「与 Codex 直聊」 | 普通 Codex 在原会话直接回复 |

同一会话依次执行各轮任务。需要尽快追加时，本机「补充指令」可以省去 Dot 的事件调度等待。若 CLI 或模型渠道不支持同轮追加，工作台会隐藏按钮。[验证同轮追加](docs/acceptance.md#验证运行中追加指令) · [查看消息延迟](docs/online.md#消息送达与延迟)

### 与 Codex 直聊

在右栏选中会话，点击「与 Codex 直聊」。展开 Dot 卡片可以核对委派时补充的背景和指令。通过官方私聊发起的任务只显示 Dot 提交的目标，官方私聊原文不会完整同步。

<p align="center">
  <a href="docs/images/direct-chat.png"><img src="docs/images/direct-chat.png" width="700" alt="直聊示例，展开 Dot 委派详情后，核对背景、Codex 原始回复和后续追问"></a>
</p>

<p align="center"><em>模拟会话。上半部分是经 Dot 委派的修复任务，下半部分是在原线程直接追问 Codex。</em></p>

直聊沿用原模型、记忆和权限，消耗模型额度。消息和回复不会由 Conductor 转发给 Dot。后续委派仍可使用这个线程中的上下文。[查看直聊与历史恢复规则](docs/online.md#与-codex-直聊)

## 快速开始

**桌面环境**　Windows 10 或 11、Python 3.11 及以上版本（含 Python Launcher）、[WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。常驻服务的独立 Python 环境见[部署清单](docs/online.md#新机器部署清单)。

```powershell
git clone https://github.com/bhdtrrr/dot-conductor.git
cd dot-conductor
.\Start-Demo.cmd
```

首次启动会在项目的 `.venv` 中安装桌面依赖。点击「梳理项目结构」，按 Enter 提交示例，在右侧展开任务即可查看模拟执行和验收记录。演示无需登录，不消耗模型额度。

| 使用场景 | 启动入口 | 运行条件与行为 |
| --- | --- | --- |
| 体验桌面界面 | [`Start-Demo.cmd`](Start-Demo.cmd) | 使用模拟回复和任务记录，无需配置外部服务 |
| 在本机执行任务 | [`Start-Codex.cmd`](Start-Codex.cmd) | 需要已登录的 Codex CLI，默认操作当前仓库，结果保存在本机 |
| 通过 Dot 远程委派 | [`Start-Online.cmd`](Start-Online.cmd) | 打开已部署的常驻服务，支持官方私聊、客户端消息和原会话续聊 |

**首次接入 Dot**　`Start-Online.cmd` 用于打开已部署的服务。首次使用请按[常驻部署指南](docs/online.md#新机器部署清单)准备固定 HTTPS 入口、dots-bridge 和支持自定义 MCP Events 的账号，完成 OAuth 绑定、工具刷新和默认频道订阅。当前方案使用 ngrok 固定域名。部署后可随 Windows 登录启动，关闭面板后继续接单。

<details>
<summary><strong>手动安装、指定其他仓库或在浏览器中体验</strong></summary>

在仓库根目录执行以下命令安装桌面依赖。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[desktop]"
.\.venv\Scripts\python.exe -m conductor
```

要直接委派给本机 Codex，请先登录并[确认 CLI 支持所需参数](docs/orchestration.md#配置和权限)。将示例路径替换为已授权的 Git 仓库根目录。

```powershell
.\.venv\Scripts\python.exe -m conductor --local-codex --workspace "D:\Projects\your-repo"
```

启动本身不会发起模型请求，提交任务会消耗额度。历史按仓库隔离。关闭前台程序会取消仍在执行的任务。

仅体验浏览器界面时，从源码目录运行 `py -3 -m conductor --web` 即可。该入口只依赖 Python 标准库，请勿转发终端输出的一次性本机链接。

</details>

<details>
<summary><strong>独立调试 dots-bridge 与 Dot 回传</strong></summary>

按[桥接配置](docs/bridge.md)准备环境变量。`--live` 与常驻服务共用端口和收件箱锁，不能同时运行。

```powershell
$env:DOT_CODEX_EFFORT = "xhigh"
.\.venv\Scripts\python.exe -m conductor --live --workspace "D:\Projects\your-repo"
```

独立桥接模式需要手动选择「委派」。Dot 先补充背景，本机只在收到匹配的最终回复后启动 Codex。客户端默认等待背景最多 7 天，独立桥接服务可设置更短的有效期。

默认回传目标和 Codex 的完整最终报告，包括未通过验收的答复。`--private-results` 可关闭报告回传，目标仍会交给 Dot。`--share-results` 保持兼容。首次初始化可用 `DOT_CODEX_MODEL` 指定内置账号模型，保存配置后以本机面板为准。

</details>

## 会话与模型

| 本机 Codex 会话 | 模型与渠道 |
| :--- | :--- |
| [![按项目、标题或日期搜索会话，逐条开放、继续或撤销](docs/images/sessions.png)](docs/images/sessions.png) | [![选择默认模型，并按配置决定是否向 Dot 开放](docs/images/models.png)](docs/images/models.png) |
| 按项目、标题或日期搜索，勾选多条会话或全选当前搜索结果，再点「批量开放」。也可以单独开放、继续或撤销。 | 如图，为「代码审查」勾选「向 Dot 开放」后，可以在私聊中说「请用『代码审查』配置检查这次提交」。 |

**会话恢复与记忆共享相互独立。** 恢复会话会在原线程追加一轮，相关历史可能发送至所选模型服务。列表工具仅返回已开放会话的摘要信息。若无法恢复，客户端会说明原因，避免在新会话中丢失上下文。

**自定义渠道需兼容 Responses API。** 新增模型配置默认仅本机可见，主 Agent 与子代理共用所选配置。这里切换的是 Codex 执行模型，官方 Dot 的对话模型保持不变。快速测试和完整测试均调用真实 Codex CLI 并消耗模型额度，后者还会验证只读工具调用与结构化报告。

[会话开放与撤销](docs/online.md#继续已有会话) · [模型兼容性与测试](docs/online.md#模型与渠道) · [共享本机 Codex 记忆](docs/online.md#共享本机-codex-记忆)

## 权限与数据

新安装默认使用**只读**权限。权限由本机设置，Dot 的委派工具无法提高权限。已接任务沿用接单时的权限。切换权限后，原任务的追加和续聊需重新核对授权。取消任务无法撤销已经执行的操作。

| 本机权限档位 | 适用场景 | 执行范围 |
| --- | --- | --- |
| **只读** | 审查代码、定位入口 | 远程委派使用受限的源码读取工具，禁止通用命令 |
| **仓库开发** | 修改代码、运行本地测试 | 启用工作区写入沙箱，禁用网络和网页搜索。系统临时目录也可能可写 |
| **完全访问** | 联网、跨目录操作、无人值守 | 以当前 Windows 用户身份运行命令，可联网并读写仓库外文件。启用 Codex 自动审核，存在误删与数据外泄风险 |

**完全访问下的自动审核**　新建和恢复会话时，客户端使用 `approval_policy=on-request` 与 `approvals_reviewer=auto_review`。普通委派、编排任务和直聊均适用。[Codex 审核器](https://learn.chatgpt.com/docs/sandboxing/auto-review)会收到待执行的操作和相关上下文，可能额外计费。明确禁止的操作仍会被拦截，审核失败或超时也不会放行。审核通过只代表可以尝试执行，任务是否完成取决于实际结果。

- **本机存储**　历史保存在用户目录的 `.dot-conductor` 中。Windows 上的自定义 API Key 和单独保存的 Dot 补充背景使用 DPAPI 按当前用户加密。SQLite 数据库整体未加密，任务目标、结果和原生会话文件仍可能包含敏感内容。请勿公开本机管理端口。
- **模型服务**　任务目标、项目内容和恢复的会话上下文可能发送给所选服务商。记忆共享默认关闭，开启后还可能发送跨项目的记忆摘要。
- **Dot 回传**　在线交付包含原始目标和最终报告全文，包括未通过验收的答复。客户端会尝试遮盖常见凭据格式，无法识别所有敏感信息，请勿在委派中放入密码、密钥等机密。客户端仅展示本机记录及桥接回传的内容，官方私聊历史不会完整同步。

### 运行边界

当前版本面向单机、单用户。常驻服务需要电脑保持唤醒、用户已登录且网络可用。本机并发数随逻辑处理器数调整，范围为 4 至 16 项。本机不设每小时接单上限。常驻服务会在桥接未确认收件时保留交付队列，重连后按原任务编号重试交付。详见[运行限制与交付机制](docs/limits.md)。平台事件额度另行计算，桥接在线也可能出现回复延迟。

验收结论由 Codex 主 Agent 给出。涉及生产变更时，请结合独立测试和人工审查核对结果。升级前等待正在执行的任务结束，再[更新常驻安装副本](docs/online.md#日常使用)。重启不会自动重新执行任务。

## 桌面操作

点击右上角的 **Aa**，可在冷色主题和暖色主题之间切换，也可更换 Dot 头像或调整字号。拖动任务侧栏的左边缘、底边或左下角调整大小，双击对应边缘恢复默认。

[查看暖色主题下的显示设置与等待回复提示](docs/images/appearance.png)

| 操作 | 快捷键 |
| --- | --- |
| 发送消息或换行 | `Enter` 发送，`Shift + Enter` 换行 |
| 缩放整个页面 | `Ctrl` + 滚轮，或 `Ctrl` 配合 `+`、`=`、`-` |
| 恢复整页比例 | `Ctrl + 0`，保留单独设置的字号和侧栏尺寸 |

## 开发与测试

在仓库根目录执行自动化测试和前端语法检查。测试使用临时目录、回环 HTTP 服务与模拟回复，无需登录 Dot 或 Codex。完整覆盖需要本机安装 Codex CLI，并在装有 dots-bridge 的环境中运行。缺少相关依赖时，部分集成测试会跳过。

```powershell
python -m unittest discover -s tests -t . -q
Get-ChildItem conductor/ui/*.js | ForEach-Object { node --check $_.FullName }
```

[架构与选型](docs/reuse.md) · [编排与报告格式](docs/orchestration.md) · [桥接配置](docs/bridge.md) · [服务管理与恢复](docs/online.md#系统和恢复) · [真实环境验收](docs/acceptance.md)

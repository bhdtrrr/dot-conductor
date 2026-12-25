<p align="center">
  <img src="conductor/ui/icon.svg" width="72" height="72" alt="">
</p>

<h1 align="center">Dot Conductor</h1>

<p align="center">
  <strong>Dot Conductor 让你自由选择gpt dots的 Codex 模型，随时为新任务切换配置，可视化管理后台任务与会话。</strong><br>
  在同一个 Windows 窗口里，左侧和官方 Dot 对话，右侧跟踪本机 Codex 的执行进度、核对结果。
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="docs/online.md#新机器部署清单">常驻部署</a> ·
  <a href="docs/orchestration.md">执行与验收</a> ·
  <a href="#权限与数据">权限与数据</a> ·
  <a href="docs/acceptance.md">验收清单</a>
</p>

## 核心优势

- **[自定义 Codex 模型](docs/online.md#模型与渠道)**　使用当前 ChatGPT 账号，或接入兼容 Responses API 的渠道。模型、推理强度和上下文窗口都可单独设置，官方 Dot 的对话模型保持不变。
- **在客户端切换模型**　点击输入框下方的配置名，即可更改新委派的默认模型。已接任务保留原配置，续聊沿用会话绑定的配置。
- **任务进度可视化**　在「后台任务」按状态筛选，展开任务查看执行和验收时间线。等待 Dot 汇报时，就能先看本地执行报告。
- **异步委派，随时插话**　Codex 在后台跑测试时，你可以继续向 Dot 提问。每条消息独立显示发送和等待回复的状态。
- **[原会话续聊](#会话与模型)**　点「继续此会话」即可沿用上次的上下文。你可以选择向 Dot 开放哪些会话和模型，并在本机设置 [Codex 执行权限](#权限与数据)。

![Dot Conductor 工作台。左侧在原会话中补充登录超时测试，右侧对照 Dot 汇报、本地测试结果与执行记录。](docs/images/workspace.png)

<p align="center"><em>左下角切换模型配置和执行权限，右侧对照 Dot 汇报、本地测试结果与执行记录。截图均使用模拟数据。</em></p>

## 在线委派如何工作

> 继续昨天的登录超时排查。补齐重试用例，跑完登录模块的测试，告诉我改了哪些文件。

把这条需求发给已绑定的 Dot，或在常驻客户端中提交。要接续本机已有的 Codex 会话，先在「本机会话」中[向 Dot 开放该会话](docs/online.md#继续已有会话)。

1. **Dot 确认意图。** 普通问题可以直接回答。需要执行时，Dot 可查找已开放的会话，目标不明确时先追问，再通过 MCP 工具发起委派。
2. **Conductor 校验授权。** 本机检查请求编号、模型配置、会话和执行权限。重复提交同一请求会返回已有任务，避免重复执行。
3. **Codex 编排并验收。** 主 Agent 决定独立完成或分派子代理，检查变更与测试结果，必要时返工。客户端保存执行记录和结构化报告。
4. **Dot 汇报结果。** 本机先保存完整报告，再发起交付。收到匹配的最终回传后，任务显示为「已完成」。即使汇报超时，也能在任务详情中查看本地结果。

右侧「后台任务」展示最近 60 轮委派，可按状态筛选、展开详情或取消执行。每次续聊新增一轮，普通问答和任务内的子代理不单独计数。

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

**首次接入 Dot**　按[常驻部署指南](docs/online.md#新机器部署清单)准备固定 HTTPS 入口、dots-bridge 和支持自定义 MCP Events 的账号，完成 OAuth 绑定、工具刷新和默认频道订阅。当前方案使用 ngrok 固定域名。部署后可随 Windows 登录启动，关闭面板后继续接单。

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

独立桥接模式需要手动选择「委派」。Dot 先补充背景，本机只在收到匹配的最终回复后启动 Codex。等待背景超过 180 秒时结束本次委派。

默认回传目标和验收稿前 2,000 个字符。`--private-results` 可关闭报告回传，目标仍会交给 Dot。`--share-results` 保持兼容。首次初始化可用 `DOT_CODEX_MODEL` 指定内置账号模型，保存配置后以本机面板为准。

</details>

## 会话与模型

| 本机 Codex 会话 | 模型与渠道 |
| :--- | :--- |
| [![按项目、标题或日期搜索会话，逐条开放、继续或撤销](docs/images/sessions.png)](docs/images/sessions.png) | [![选择默认模型，并按配置决定是否向 Dot 开放](docs/images/models.png)](docs/images/models.png) |
| 按项目、标题或日期搜索。逐条开放会话，让 Dot 匹配目标，或直接指定要继续的会话。 | 如图，为「代码审查」勾选「向 Dot 开放」后，可以在私聊中说「请用『代码审查』配置检查这次提交」。 |

**会话恢复与记忆共享相互独立。** 恢复会话会在原线程追加一轮，相关历史可能发送至所选模型服务。列表工具仅返回已开放会话的摘要信息。若无法恢复，客户端会说明原因，避免在新会话中丢失上下文。

**自定义渠道需兼容 Responses API。** 新增模型配置默认仅本机可见，主 Agent 与子代理共用所选配置。快速测试和完整测试均调用真实 Codex CLI 并消耗模型额度，后者还会验证只读工具调用与结构化报告。

[会话开放与撤销](docs/online.md#继续已有会话) · [模型兼容性与测试](docs/online.md#模型与渠道) · [共享本机 Codex 记忆](docs/online.md#共享本机-codex-记忆)

## 权限与数据

新安装默认使用**只读**权限。权限由本机设置，Dot 的委派工具无法提高权限。变更仅影响新任务，取消任务无法撤销已经执行的操作。

| 本机权限档位 | 适用场景 | 执行范围 |
| --- | --- | --- |
| **只读** | 审查代码、定位入口 | 远程委派使用受限的源码读取工具，禁止通用命令 |
| **仓库开发** | 修改代码、运行本地测试 | 启用工作区写入沙箱，禁用网络和网页搜索。系统临时目录也可能可写 |
| **完全访问** | 联网、跨目录操作 | 以当前 Windows 用户身份运行命令，可联网并读写仓库外文件，存在误删与数据外泄风险 |

- **本机存储**　历史保存在用户目录的 `.dot-conductor` 中。SQLite 记录未加密，自定义 API Key 使用 Windows DPAPI 按当前用户加密。请勿公开本机管理端口。
- **模型服务**　任务目标、项目内容和恢复的会话上下文可能发送给所选服务商。记忆共享默认关闭，开启后还可能发送跨项目的记忆摘要。
- **Dot 回传**　在线交付包含原始目标和通过验收的报告前 2,000 个字符，不会自动脱敏。客户端仅展示本机记录及桥接回传的内容，官方私聊历史不会完整同步。

### 运行边界

当前版本面向单机、单用户。常驻服务需要电脑保持唤醒、用户已登录且网络可用。本机同时执行与排队的任务合计最多 2 项，每小时最多接收 12 项远程委派。平台事件额度另行计算，桥接在线也可能出现回复延迟。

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

在仓库根目录执行自动化测试和前端语法检查。测试使用临时目录、回环 HTTP 服务与模拟回复，无需登录 Dot 或 Codex。

```powershell
python -m unittest discover -s tests -t . -q
Get-ChildItem conductor/ui/*.js | ForEach-Object { node --check $_.FullName }
```

[架构与选型](docs/reuse.md) · [编排与报告格式](docs/orchestration.md) · [桥接配置](docs/bridge.md) · [服务管理与恢复](docs/online.md#系统和恢复) · [真实环境验收](docs/acceptance.md)

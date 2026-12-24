# <img src="conductor/ui/icon.svg" width="36" height="36" align="absmiddle" alt=""> Dot Conductor

**和 Dot 说需求，让本机 Codex 接着做。** Dot Conductor 是一款个人使用的 Windows 桌面客户端。你可以在官方 Dot 私聊或常驻客户端里提问、安排工作、追问进度。Dot 负责沟通和汇报，Codex 在你授权的环境里执行、验收和返工。

[快速开始](#快速开始) · [常驻部署](docs/online.md#新机器部署清单) · [模型与渠道](docs/online.md#模型与渠道) · [会话续聊](docs/online.md#继续已有会话) · [验收清单](docs/acceptance.md)

## 能做什么

> 帮我查一下昨天的登录故障排查到哪了。找到原来的 Codex 会话，复查一下修复有没有覆盖超时情况。

在线模式下，Dot 可以查找你已开放的会话。若有多个候选项，它可以先问你指的是哪一个。确认后，Codex 在原会话里继续工作。你可以在右侧查看执行进度，结束后既能读到 Dot 的汇报，也能展开本地报告核对验收依据。

| 功能 | 对你有什么用 |
| --- | --- |
| 一个输入框 | 普通问题由 Dot 直接回答，需要更多信息时它可以追问，需要执行时再调用 Codex。无需切换模式或记住工具名。 |
| 继续已有工作 | 按项目、标题或日期搜索本机 Codex 会话，逐条向 Dot 开放。也可以点「继续此会话」指定目标，省去重新交代背景的步骤。 |
| Codex 自主编排 | 主 Agent 决定独立完成还是拆分给子代理，核查结果，必要时返工。任务详情保留执行进度和验收报告。 |
| 后台执行与汇报 | 常驻服务可随 Windows 登录启动。关闭面板后仍能接单。即使 Dot 回传超时，已保存的本地报告仍可查阅。 |
| 多套模型配置 | 可用当前账号或兼容 Responses API 的自定义渠道，分别设置模型、推理强度和上下文。主 Agent 和子代理共用配置。 |
| 本机控制权限 | 在客户端选择只读、仓库开发或完全访问。可暂停新委派、取消任务、撤销会话开放，或只向 Dot 开放部分模型。 |

## 快速开始

在 Windows 10/11 上安装 Python 3.11 或更高版本（含 Python Launcher）和 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。从 Git 仓库根目录选择一个入口。演示和本地启动器首次运行会联网安装桌面依赖到项目的 `.venv`。

| 想先做什么 | 入口 | 前提 |
| --- | --- | --- |
| 体验界面和任务流程 | 双击 `Start-Demo.cmd` | 使用本地模拟数据，无需账号，不消耗模型额度 |
| 直接交给本机 Codex | 双击 `Start-Codex.cmd` | 已登录 Codex CLI，默认工作目录为本仓库，无需 Dot |
| 日常使用 Dot 和 Codex | 双击 `Start-Online.cmd` | 已完成[常驻服务部署](docs/online.md#新机器部署清单)、授权和事件订阅 |
| 单独调试桥接 | `python -m conductor --live --workspace "D:\Projects\your-repo"` | 已按[桥接配置](docs/bridge.md)准备独立环境 |

### 先运行演示

打开演示后，点「梳理项目结构」，确认示例内容后按 Enter。展开右侧任务查看模拟执行和验收记录。也可以手动启动桌面版。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[desktop]"
.\.venv\Scripts\python.exe -m conductor
```

只想用浏览器体验时，在源码目录运行 `py -3 -m conductor --web`，打开终端输出的一次性本机链接。这个入口只需 Python 标准库，请勿转发链接。

### 本地直接调用 Codex

启动器先在 PATH 查找 Codex CLI，也会尝试已安装的 Windows Codex 桌面版。选择支持 `codex exec --subagents --json` 的 CLI。在标题栏核对工作目录，在输入框旁核对权限。首次可以用只读方式问「程序从哪里启动？请给出文件名和行号」。

要分析其他本机 Git 仓库，可以在已登录 Codex 的终端指定目录。

```powershell
.\.venv\Scripts\python.exe -m conductor --local-codex --workspace "D:\Projects\your-repo"
```

启动本身不会发起模型请求。提交任务会消耗模型额度。此模式按仓库保存历史，结果留在本地客户端，不回传 Dot。关闭前台程序会取消仍在执行的任务。

### 接入官方 Dot

常驻部署需要已登录的 Codex CLI、固定 HTTPS 入口、dots-bridge 和支持自定义 MCP Events 的账号。当前常驻方案使用 ngrok 固定域名。请按[新机器部署清单](docs/online.md#新机器部署清单)配置服务、绑定 OAuth 授权、刷新插件工具并完成默认频道订阅。`Start-Online.cmd` 用于打开已安装的服务。

1. **提出需求**　在已绑定的 Dot 私聊中直接描述目标，或从客户端发消息。客户端会登记原文和当前选择，通过事件送达 Dot。
2. **决定是否执行**　Dot 可以回复、追问或查找已开放会话。需要执行时，Dot 使用专用 MCP 工具提交委派。客户端发出的请求由本机按编号和原文校验。
3. **执行和验收**　本机校验授权与权限，启动 Codex CLI。主 Agent 自行编排，提交结果、验收依据和返工记录。每轮委派对应一条后台任务，普通问答和子代理不单独计数。
4. **查看交付**　本机先保存报告，再请 Dot 汇报。收到匹配的最终回传后，客户端显示「已完成」。右侧可以分别查看「Dot 最终汇报」和「本地执行报告」。

**消息范围**　客户端显示本机记录和通过桥接回传的消息。官方私聊与本机没有完整的双向历史同步。「桥接在线」表示服务可用，平台的异步调度、订阅状态和网络仍会影响到达时间。点击连接状态可检查订阅到期时间或暂停新委派。

## 日常操作

| 操作 | 方法 |
| --- | --- |
| 发送或换行 | Enter 发送，Shift + Enter 换行 |
| 缩放整页 | Ctrl + 滚轮，或 Ctrl 配合 `+`、`=`、`-` 键。Ctrl + 0 恢复 100% |
| 只调文字 | 右上角「Aa」可将字号设为 80% 至 150%，整页复位会保留此设置 |
| 调整聊天空间 | 拖动任务栏左边缘、底边或左下角，双击对应边缘复位。消息和输入框随可用宽度伸展 |
| 个性化 | 在「Aa」切换清新或可爱主题，上传本机 Dot 头像。头像和跳动圆点提示正在等待回复或汇报 |
| 查看历史 | 向上滚动加载更早的消息。右侧列出最近 60 轮委派，可按状态筛选并展开详情 |

详见[显示设置](docs/online.md#显示设置)和[常驻服务管理](docs/online.md#日常使用)。更新仓库后，需要按文档更新常驻安装副本。

## 模型、权限和数据

- **模型与记忆**　点击输入框旁的模型名称。新增配置默认仅本机可见，勾选「向 Dot 开放」后可按名称委派。自定义渠道需要支持 Responses API。快速测试和带只读工具调用的完整测试都使用真实 Codex CLI，会消耗额度。API Key 由 Windows DPAPI 加密保存。[共享本机 Codex 记忆](docs/online.md#共享本机-codex-记忆)默认关闭，开启后服务商可能收到记忆摘要，正式会话可参与记忆生成。
- **执行权限**　新安装默认只读。仓库开发允许修改项目并执行本地命令。完全访问允许以当前 Windows 用户身份联网和读写仓库外文件，存在误删和泄露风险。修改权限只影响新委派，取消无法撤销已执行的操作。详见[权限边界](docs/online.md#选择执行范围)。
- **数据流向**　任务和相关项目内容可能发送给所选模型服务商，恢复会话还可能携带历史。在线交付会向 Dot 发送目标和通过验收的报告前 2000 个字符，内容不会自动脱敏。历史存放在用户目录下的 `.dot-conductor`，SQLite 记录未加密。请勿公开本机管理端口、密钥或数据库。
- **接单条件**　当前版本面向单机、单用户。电脑需要保持唤醒、登录且联网。本机最多同时排队或执行 2 项，每小时最多接收 12 项远程委派。平台事件额度独立计算。重启不会自动重跑模型。

## 独立桥接调试

`--live` 适合单独验证桥接流程，与常驻服务共用端口和收件箱锁，不能同时运行。按[桥接文档](docs/bridge.md)配置环境变量后启动。

```powershell
$env:DOT_CODEX_EFFORT = "xhigh"
.\.venv\Scripts\python.exe -m conductor --live --workspace "D:\Projects\your-repo"
```

在此模式中选择「委派」，Dot 先补充背景，本机收到匹配的回复后再启动 Codex。等待背景超过 180 秒即结束该次委派。默认回传目标和通过验收的报告前 2000 个字符。加 `--private-results` 可关闭报告回传，目标仍会交给 Dot。`--share-results` 保持兼容。首次初始化可用 `DOT_CODEX_MODEL` 指定内置账号的模型，保存后以面板为准。详见 [Codex 编排](docs/orchestration.md)。

## 开发与测试

```powershell
python -m unittest discover -s tests -t . -q
Get-ChildItem conductor/ui/*.js | ForEach-Object { node --check $_.FullName }
```

自动化测试使用临时目录、回环 HTTP 服务、模拟回复和本地测试子进程，无需登录。进一步阅读[调研和选型](docs/reuse.md)与[真实环境验收清单](docs/acceptance.md)。

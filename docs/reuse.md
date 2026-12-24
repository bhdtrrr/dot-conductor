# 复用评估

本项目要同时保留用户已有的 dot、可独立控制的强模型和自己的 Windows 界面。选型先看能否接到原来的 dot，再看能否将规划交给独立模型，最后看安装和维护成本。

| 候选 | 可用能力和限制 | 本版决定 |
| --- | --- | --- |
| [OpenAI MCP Events](https://developers.openai.com/plugins/build/mcp-events) | 允许 dot 订阅应用事件。事件异步送达，有可能重复、乱序或合并。没有承诺提供逐字回复或全部官方历史。 | 由外部桥处理订阅和投递，桌面端按请求编号关联回复 |
| [uezo/dots-bridge 0.6.0](https://github.com/uezo/dots-bridge/tree/46010a7bd840ae673cccf432d321e53732243152) · MIT，Alpha | HTTP 接口支持独立收发、进度、推送、游标与确认。需要可达的 HTTPS 服务和账号的 MCP Events 权限。 | 直接复用独立服务，固定已核对的源码版本。仅实现标准库客户端，不复制上游代码 |
| [pywebview](https://github.com/r0x0r/pywebview) · BSD-3-Clause | 用 WebView2 提供独立窗口，可加载回环地址，与 Python 进程共同退出。 | 作为可选运行依赖；自行实现中文界面和本机协议 |
| [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode) | 原生子代理、JSONL 事件、结构化输出和可选沙箱 | 每项委派由一个主会话负责分工、执行、验收和返工 |
| [5dive](https://github.com/5dive-ai/5dive) · MIT | [goal add](https://5dive.ai/docs/5dive-cli) 能指定 planner，支持任务图和审批；[5dive-mcp](https://github.com/5dive-ai/5dive-mcp) 公开的任务工具未覆盖全部 CLI，部署整套常驻服务需要 Linux 环境。 | 当前使用 Codex 自主管理任务。要让任务在电脑离线后继续时再评估服务器后端 |
| [5dive-ui](https://github.com/5dive-ai/5dive-ui) | 以组织和任务看板为主，不能直接提供与原有 dot 的消息往返。 | 仅参考看板分工 |
| [dot-pet](https://github.com/itsyennie/dot-pet) | 界面依赖网页结构，改版有维护成本，嵌入和重新分发也有限制。 | 不集成，不复制界面或素材 |

## 保留清晰的控制权

Dot 处理对话、背景补充和交付汇报。只有用户明确登记的委派可以启动 Codex 主会话。Codex 负责动态分工和验收，桌面程序提供权限、进程管理、事件记录和消息关联。普通推送和报告回执均不能启动本地模型。

[官方记忆说明](https://help.openai.com/en/articles/20001529-dots-privacy-security-and-safety-faqs)提到 dot 对话可能为 ChatGPT 记忆提供信息。当前没有依据承诺每条外部事件都会沉淀，或能读到本地 Codex 的全部历史。首版不复制账号会话，不读浏览器登录信息。

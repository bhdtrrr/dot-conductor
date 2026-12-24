# 只读编排

默认的 `demo` 不需要登录。它同时模拟两个独立任务，等待两项完成后模拟汇总，不处理真实仓库。要观察真实模型，使用桌面端的 `live` 模式并指定已授权的本地 Git 仓库绝对路径。

## 分工

1. 桌面端在用户明确委派后才启动编排，将用户目标和 dot 返回的背景分开传入。普通聊天不会触发执行。
2. Codex CLI 通过 `exec --output-schema` 输出 1 至 4 个有序子任务。每项只能依赖排在它之前的任务，程序先校验整个计划，再并发执行最多两项。编号从 1 开始。
3. 每个 Worker 以独立的 Codex 会话读取目标、当前任务和直接依赖的结果。依赖项失败时中止其余工作。
4. 全部完成后，新的 Codex 会话或可选的 Claude Code 收到目标、任务清单和各项结果。只有返回有效的 JSON 且 `passed` 为布尔值 `true` 才交付。验收不通过会给出理由，不自动重跑。模型验收不能替代真实的测试或人工审查。

该设计参考 [5dive goal](https://github.com/5dive-ai/5dive/blob/main/src/cmd_goal.sh) 的有界任务图和验收机制，不需要安装 5dive 或运行 Linux 服务。首版只做分析，不改文件、不提交代码，也不部署服务。

## 在启动应用前配置

先完成 `codex login`。使用支持 `--ignore-user-config`、`--ephemeral` 和 `--output-schema` 的 [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode)。可用 `codex exec --help` 检查版本支持。规划和验收阶段的推理档位由本机配置决定，dot 不能修改。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `DOT_CODEX_MODEL` | CLI 内置默认模型 | 全部 Codex 会话的模型 ID，使用账号有权访问的模型 |
| `DOT_CODEX_EFFORT` | `xhigh` | 规划和 Codex 验收 |
| `DOT_WORKER_EFFORT` | `medium` | Codex 子任务 |
| `DOT_REVIEWER` | `codex` | 可选 `claude`，会将目标、dot 背景及全部分析结果交给 Claude |
| `DOT_CLAUDE_MODEL` | CLI 默认模型 | 仅对 Claude 验收有效 |

推理档位支持 `low`、`medium`、`high`、`xhigh`，实际可选项由模型决定。Claude 复核要求已登录的 [Claude Code](https://code.claude.com/docs/en/cli-reference) 2.1.248 或更新版本，使用 `--restricted` 并关闭工具，只评阅传入的材料。

## 运行边界

- 一项成功委派会发起 3 至 6 次 CLI 调用，按对应账号计费或消耗额度。单次限 10 分钟，整次编排限 30 分钟，每次回复限 48 KiB。取消会尝试终止本地进程树，已提交的请求可能仍会计费。
- CLI 使用本机登录状态。子进程仅继承选定的系统环境和 CLI 配置目录变量，不转发应用令牌或模型 API 密钥。Codex 忽略用户配置文件，依赖自定义模型网关的设置不会自动生效。
- 只读限制用于防止写入。对本机已登录的 CLI 而言，读取权限仍可能超过项目目录。仅在可信、不含敏感资料且允许交给相应供应商的工作环境中启用真实执行。只读模式也会将分析所需的上下文发送给模型服务。
- 离线回归使用 `python -m unittest tests.test_orchestrator`。测试覆盖依赖、并发、失败、超时、取消、验收和子进程环境隔离，不访问外部模型。

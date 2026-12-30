# R-01 工具级审批策略（`approvals.tools`）设计稿

> **日期**：2026-12-30
> **状态**：设计完成，待裁决；本次只设计，不实现
> **来源**：Hermes Agent `approvals.tools`（2026-12-20，提交 `5a39e847e56`、`ce2d2b54f93`）
> **目标仓库**：`intellect-agent` main `b346fc9`
> **关联**：`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md` 的 R-01

## 1. 背景与范围

Intellect 当前审批分两层：Rust 危险模式检测 + `tools/approval.py` 的终端命令级审批状态机（会话/永久 allowlist、smart approve、denial breaker）。`model_tools.handle_function_call` 的注释仍写着 `(single-user: no tool RBAC)`；`pre_tool_call` 插件钩子能阻塞工具，但不是用户配置的策略。

Hermes 在 2026-12-20 引入 `approvals.tools`：按工具（含 MCP、插件、内置工具）声明 `allow` / `ask` / `deny`，可按参数 glob 收窄；最严格规则优先；配置非法时 fail-closed；`ask` 即使 yolo/off/cron/subagent 也不自动放行。R-01 设计的目标是在**永久单用户**的产品边界内引入同一核心能力。

**新增能力**：用户可在 `config.yaml` 声明“哪些工具调用必须先问、哪些永不允许”。**不做**：成员/共享聊天相关行为（approvers、shared_chat_always、`/usage`、`/billing` 隐私视图）、多租户 RBAC、对已有终端命令级规则的替换。

## 2. 配置模型

```yaml
approvals:
  tools:
    send_message: ask
    "mcp__gmail__*send*": ask
    "mcp__gmail__*draft*": allow
    "send_message(target=discord:*)": deny
    browser_navigate: deny
```

- 键：工具名或 `fnmatch` glob（大小写不敏感）；可带 `(argument=glob)` 限定参数值。参数匹配参考 Hermes：参数可为字符串、列表、嵌套对象；文本值按逗号/分号拆项，`Name <addr>` 取地址本体；数字/布尔转文本；缺失参数按工具默认值或空串。
- 值：只接受字符串 `allow` / `ask` / `deny`（大小写不敏感，落盘等价小写）。
- 默认 `approvals.tools: {}`，完全不改变现有行为；未命中任何规则为 `allow`。
- 多条命中：**最严格优先**（`deny` > `ask` > `allow`），与具体度和顺序无关。规则语法非法、未知值、非 mapping 配置视为策略读取失败。

## 3. 判定语义

```
verdict = evaluate(tool_name, final_args):
    rules = parse(approvals.tools)             # 失败 -> UNAVAILABLE
    matches = [r for r in rules if r.matches(tool_name, final_args)]
    return min(matches, key=strictness, default=ALLOW)
```

- **执行时点**：在参数 coercion、Tool Search 解包、plugin `pre_tool_call` hook 与 `tool_execution` 中间件之后，真正调用 handler 之前。这样判定用的是最终参数，且 Tool Search 的 `tool_call` 桥接以**真实底层工具名**判定（Intellect 的 `handle_function_call` 已在桥接分支递归到真实工具名）。
- **覆盖路径**：`model_tools.handle_function_call` 是所有注册表工具（内置、MCP、插件、Tool Search）的共同入口；`agent/tool_executor.py` 与 `agent/agent_runtime_helpers.py` 中的 agent-level 工具（如 `send_message`、`clarify`、`delegate_task`）必须在各自分支前复用同一 `evaluate()`，不能在循环外判定一次后复用到不同参数。
- **与命令审批叠加**：`terminal`/`execute_code` 等仍走原有 `check_all_command_guards`。若策略判定为 `ask` 或 `deny`，与命令级结果取更严者（`deny` 最高），不因为已有会话 allowlist 而放宽工具级 `deny`/`ask`。
- **yolo / off / cron / subagent**：
  - `deny`：任何模式都拒绝；错误信息通用且不提示可绕过。
  - `ask`：走与危险命令相同的审批交互（CLI prompt、原生按钮、`/approve` 等）；如果上下文无人可答（cron、子代理自动批准、`approvals.mode: off`、非交互 `-q`），拒绝而不是跳过。是否允许某类无头运行显式配置“预批准”需要产品裁决；初始版本建议不提供自动放行，只有 `allow` 规则可放行。
  - `allow`：不额外提示，但不会绕过命令级危险检测（命令审批仍然生效）。
- **会话/永久授权的范围**：工具级 `ask` 的 `session`/`always` 回答只能覆盖**精确调用**（tool_name + 规范化参数摘要），不能像命令 allowlist 那样按通配符扩大；审批卡显示命中规则与工具参数预览（密钥脱敏）。`deny` 不可保存为一次性授权。

## 4. 配置读取与 fail-closed

- 新增 `approvals.tools` 到 `intellect_cli/config.py::DEFAULT_CONFIG`；不 bump `_config_version`（新键在已有 section，深合并即可）。
- 策略读取失败/格式坏/值是未知字符串时，相关工具调用**阻塞**（返回通用“审批策略无法评估”错误），日志记录具体原因但模型只见通用信息。可先不做 “last-known-good 副本”；若要实现，需在 config 加载层保留最近成功解析的策略快照并标注来源，不能静默回退到空策略。
- 未配置 `approvals.tools` 且配置可正常读取时，判定为 `allow`，保持现状。
- 优先级：单个 `deny` 不可被 `always`/yolo/off 覆盖；`ask` 不可被 `mode: off` 或 cron 模式跳过；`allow` 规则不会绕过命令级危险命令检测。

## 5. 审批交互复用

- 现有 `prompt_dangerous_approval(...)`/会话批准接口是按“命令 + description”设计的。R-01 需要一个新的通用入口（名称暂定 `prompt_tool_approval(tool_name, args, rule, ...)`）：
  - CLI：用现有 `approval_callback` 面；无回调时 fail-closed（沿用 #15216 的防死锁守卫）。
  - gateway/消息平台：复用现有审批通知 + `/approve` / `/deny` 流程；必须让审批卡可识别为“工具审批”，显示工具名、脱敏参数、命中规则；点击前先确认活动会话/精确调用指纹。
  - 审批结果 `once` 只放行本次；`session` 绑定精确调用指纹（可加 TTL/会话清空）；`always` 仅当规则是 `ask`（不是 `deny`）且不与 deny 规则冲突时可用；任何更改都要重新评估，不能缓存“结论”跨不同参数。
- 与 denial breaker 的关系：若 `approvals.mode: smart` 且策略 verdict 是 `ask`，**不**把判定交给 guardian LLM；用户必须明确批准（或直接拒绝）。`deny` 永不调用 guardian。只把“终端危险命令的 smart 审批”保留原状。

## 6. 预览/诊断

新增只读命令，例如 `intellect approvals test --tool <name> --args '<json>'`（或挂在 `intellect approvals` 子命令下）：

- 打印脱敏后的调用、verdict、命中的全部规则及决定规则；退出码：0 allow、2 ask、3 deny、1 评估失败。`--json` 供脚本使用。
- 不执行工具、不弹审批、不写 allowlist。
- 用于用户配置前自检，也用于测试/排障。

## 7. 实现落点与分阶段

1. **规则模块**（新 `tools/tool_policy.py` 或 `agent/tool_policy.py`）：规则解析、参数匹配、严格度合并、配置读取/缓存、`evaluate()`；不依赖终端模块。单元测试独立。
2. **中央调度接线**：在 `model_tools.handle_function_call` 的最终参数确定处调用；对于 agent-level 工具（`agent/tool_executor.py` 顺序路径、`agent/agent_runtime_helpers.py` 并发路径），在各自分支前调用同一个 helper。保证 Tool Search 解包/`execute_code` 直接调用不会绕过。
3. **审批交互适配**：在 `tools/approval.py` 外新增通用工具审批入口（或扩展现有 callback 签名并保持兼容）；CLI/gateway 各接一处；新增精确调用指纹与预览文本。
4. **CLI 预览命令**与配置文档。最后再考虑 `preapproved-only` / 过期规则保存等 Hermes 的附加 UX；它们不是 R-01 核心依赖。

**前置评估点**：先做失败测试复现三条绕过链：① Tool Search `tool_call` 解包；② `execute_code` 直接调用；③ 子代理/ cron 自动批准路径。R-01 分阶段提交可按“只读预览 → 策略判定 → 接入 dispatch → 各模式边界”拆分，避免一次改动全部审批语义。

## 8. 测试矩阵（计划）

- 解析/判定：allow 默认、ask、deny；glob 大小写；参数 glob（列表/嵌套/逗号/`Name <addr>`/缺失参数）；最严格优先（allow+ask、ask+deny、allow+deny）；未知值/非 mapping/读取失败 fail-closed。
- 路径：`handle_function_call` 普通工具、Tool Search 解包、`execute_code` 内直接调用、agent-level 工具（顺序+并发）、MCP/插件工具。
- 模式：manual（CLI/gateway 批准/拒绝）、smart（ask 不走 guardian）、off/yolo（ask/deny 仍拦截）、cron deny/无头、subagent auto-approve 不可覆盖 ask/deny。
- 授权：once 仅本调用；不同参数不复用；session/always 不可绕过 deny；审批卡参数脱敏；denial breaker 不被工具规则误触发。
- 预览命令：退出码、JSON、无副作用。
- 回归：现有命令审批/智能审批/cron/子代理/工具搜索测试全绿。

## 9. 待裁决问题

1. `ask` 在 cron/无头上下文的默认策略：完全拒绝（本稿建议），还是允许显式 opt-in“预批准”？
2. 是否需要 last-known-good 策略快照？首版可以先 fail-closed。
3. 工具级 `ask` 是否显示“always”选项？建议只对 `ask` 规则开放，且保存到配置的规则需可撤销/可预览。
4. 规则语法是否直接对齐 Hermes（`(argument=glob)`）还是采用更简单的 YAML 嵌套（`match_args`）？对齐 Hermes 利于互操作，但参数提取边界要完整测试。

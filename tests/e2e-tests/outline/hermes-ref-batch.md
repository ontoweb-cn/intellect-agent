# hermes-ref-batch 测试大纲

> 日期：2026-12-30；关联手册：`docs/hermes-ref-batch-manual.md`；调研：`hermes-ref-batch-research.md`
> 隔离声明（R3/R5）：所有数据使用 `tmp_path` / 临时 `INTELLECT_HOME`；不读写真实 `~/.intellect`；不触发真实网络/真实 OAuth 登录。
> R6 口径：本批是后端/CLI/gateway 协议改动，无独立浏览器 UI；以下用例以源码真实路径的单元/集成测试为验收证据，不提供 UI 截图。原生弹窗、浏览器自动化不适用。

## 组 A — R-02 MCP OAuth 绑定（`tests/tools/test_mcp_oauth_resource_binding.py`）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-A1 | URL 绑定写入/读取 | 临时 token 目录；伪造 OAuthToken；`intellectTokenStorage("srv", server_url=...)` | 写入 token 后 JSON 记录 URL；同 URL 读取成功 | 断言 token 字段与文件 |
| TC-HRB-A2 | URL 改变失效 | 同上，写入 URL1 后用 URL2 读取 | 返回 None，文件仍存在，日志 warning；重新写入后可读 | 断言 + caplog |
| TC-HRB-A3 | 旧文件 adopt | 构造无 resource 字段的旧 token JSON | 首次用 URL3 读取成功，文件补写 URL3，过期字段保留；之后 URL4 读取失败 | 断言文件内容/返回值 |
| TC-HRB-A4 | 规范化与向后兼容 | 大小写/默认端口/尾斜杠/fragment；无 `server_url` 构造 | 规范化后等价；无 URL 构造仍按旧行为读取 | 断言 |
| TC-HRB-A5 | 构造点接线 | `build_oauth_auth` / `_build_provider` mock | 传出的 storage 带 server_url；不真实联网 | 断言调用参数 |

## 组 B — R-03 memory 去重/版本（`tests/agent/test_memory_write_bridge.py`、相关既有测试）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-B1 | 单操作重复 add | `MemoryStore` 临时 home；provider mock | 第一次 add 通知；第二次重复 add 返回 `success=True, unchanged=True` 且不通知 | 断言 provider 调用次数/JSON |
| TC-HRB-B2 | 批量 mixed | batch 含重复 add + 新 add + replace | 整批 success；`unchanged_operations` 列出重复项；bridge 仅通知新 add/replace | 断言 JSON/bridge |
| TC-HRB-B3 | 失败/拒绝不通知 | 超限 add、非法 content、失败 batch | 不通知 provider | 断言调用次数 |
| TC-HRB-B4 | scope_version | 同内容不同对象/进程；不同内容 | 同内容版本相同（16 位 sha256），不同内容不同；metadata 保留 task/tool 字段 | 断言 metadata |
| TC-HRB-B5 | 并发路径 | `_invoke_tool_body` 内存 branch | 成功 add 带 scope_version 通知；重复/失败不通知 | 断言 |

## 组 C — R-04 工具尝试/重试安全（`tests/agent/test_tool_attempts.py`，必要时 gateway 测试）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-C1 | attempt 生命周期 | 临时 SessionDB | 记录→未解决查询→完成→未解决清空；重复完成幂等 | 断言表/方法 |
| TC-HRB-C2 | 会话隔离与通知一次性 | 两个 session；多条未完成 attempt | 只查本会话；resume note 含工具名/“outcome unknown/check”；通知后不再重复 | 断言 note/查询 |
| TC-HRB-C3 | 执行边界 | 顺序/并发执行路径；blocked/probe 分支 | 正常工具记录并完成；被 hook/guardrail/探针拦截不记录 | 断言 DB/测试替身 |
| TC-HRB-C4 | 无持久化降级 | agent 无 `_session_db` | 不抛异常、不写 DB、旧执行结果不变 | 断言 |
| TC-HRB-C5 | 恢复提示 | 复用 `build_resume_tool_attempt_note`；现有 resume_pending 测试 | 有未完成 attempt 时提示追加，无 attempt 时原提示不变 | 断言/回归 |

## 组 D — R-05 Cron jitter/spread（`tests/cron/test_cron_jitter.py`）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-D1 | 无 jitter 不变 | job jitter 0/缺失 | 到点即到期，不延迟 | 断言 due/调度 |
| TC-HRB-D2 | offset 前/后 | job jitter N；固定时间、job id | offset 前不到期/不启动；offset 后到期 | 断言 |
| TC-HRB-D3 | 确定性/跨重启 | 同一 job/slot，重建对象/进程 | offset 相同；不因重启改变 | 断言相同调度时间 |
| TC-HRB-D4 | catch-up 不误判 | 带 jitter 的 overdue 场景 | offset 范围内不判 missed；超出 grace 仍按既有逻辑 | 断言 |
| TC-HRB-D5 | 手动/校验 | 手动触发、非法 jitter 输入 | 手动不延迟；0..3600 通过、越界/非整数拒绝或归一化 | 断言 |

## 组 E — R-06 control socket drain/status（`tests/gateway/test_control_socket_drain.py`）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-E1 | status 兼容 | control socket 临时 home | identify/status 旧字段仍在；新增 draining 字段 | 断言 JSON |
| TC-HRB-E2 | drain-request | 临时 marker/home | 写 marker/置状态；重复请求幂等；新 turn 被拒或明确 blocked；in-flight 继续 | 断言 marker/函数 |
| TC-HRB-E3 | drain-cancel | 先 drain 后 cancel | marker 清除、恢复接受；重复 cancel 幂等 | 断言 |
| TC-HRB-E4 | 跨进程/重启与过期 | 预置 marker，重新构造服务；过期 marker | 新实例看到 draining；过期/损坏 marker 不永久锁死 | 断言 |
| TC-HRB-E5 | 参数错误 | 缺参/非法 params/未知 op | 返回错误 JSON，不影响状态 | 断言 |

## 组 F — R-07 session 游标/消息身份（session API + WebUI 测试）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-F1 | 消息稳定身份 | 临时 SessionDB，插入多条消息 | 读取结果 `message_uid` 与 row id 稳定对应；重复读取一致 | 断言 |
| TC-HRB-F2 | 消息游标分页 | 多条消息；limit/cursor 组合 | 逐页无重复/无遗漏，顺序稳定；末页 next_cursor 空 | 断言 |
| TC-HRB-F3 | 兼容全量读取 | 不带 limit/cursor | 返回全部消息且旧字段保持 | 断言 |
| TC-HRB-F4 | 会话列表游标 | 多条 session；排序键/limit；API server 与 WebUI | cursor 翻页无重复/遗漏；旧 limit/offset 或默认全量仍可用 | 断言 |
| TC-HRB-F5 | 错误输入 | 非法 cursor/不存在 session/无 DB | 400/404/503 明确错误 | 断言 |

## 组 G — R-08 context engine 契约（`tests/agent/test_context_engine_contract.py`）

| 编号 | 目的 | 前置/数据 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRB-G1 | 默认引擎无变化 | 内置/默认 ContextEngine | 无 hook 覆盖时 turn/压缩行为不变；无输出差异 | 既有压缩测试 + 回归 |
| TC-HRB-G2 | 快照钩子 | 自定义子类记录 | 每 turn 调用快照（turn/session/token 摘要等），不含密钥/完整原文 | 断言 |
| TC-HRB-G3 | 压缩结果成功/失败 | 自定义子类；压缩成功与抛错替身 | 两者都收到 outcome；含 performed/before/after/原因/来源等 | 断言 |
| TC-HRB-G4 | 钩子异常隔离 | 子类钩子抛异常 | 主流程正常，不写提示上下文/不改内容 | 断言 |

## 组 H — R-01 设计评审（不执行代码）

| 编号 | 目的 | 产物 | 结果 |
|---|---|---|---|
| TC-HRB-H1 | 设计完整性 | `docs/plans/2026-12-30-r01-tool-approval-policy-design.md` | 覆盖配置/判定/路径/模式/预览/测试/待裁决；按文档评审，无实现用例 |

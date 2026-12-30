# hermes-ref-batch Spec（调研/缺陷/修复方案）

> **日期**：2026-12-30
> **范围**：R-02、R-03、R-04、R-05、R-06、R-07、R-08 实施；R-01 仅设计
> **基线**：intellect-agent main `b346fc9`（v0.7.4，2026-12-14）
> **批准规则**：用户在本轮直接指示“调用九步交付技能实施……”，属于预先授权；本 spec 记录已按指示实施的范围与取舍，未另设人工审批等待点。
> **关联**：`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md`、`docs/plans/2026-12-30-r01-tool-approval-policy-design.md`、手册 `docs/hermes-ref-batch-manual.md`、用例 `tests/e2e-tests/outline/hermes-ref-batch.md`

## 1. 缺陷/差距清单

| 编号 | 功能 | 现状（修复前） | 根因/影响 | 修复方案 |
|---|---|---|---|---|
| F-01 | R-02 | `intellectTokenStorage` 仅按 server name 存 token，`get_tokens` 不检查 server URL | 同名 MCP server 改 URL 后旧 access token 被复用 | token JSON 写 `intellect_resource`（规范化 URL）；不一致返回 None 并 warning；旧文件首次读取 adopt；构造点传 URL；`has_cached_tokens` 绑定感知 |
| F-02 | R-03 | 重复 add（单/批）与部分失败写入仍向 memory provider 发 `on_memory_write`；batch 重复 add 会让整批失败 | 外部 provider 重复工作/把“已存在”当新写入；批量语义不一致 | `unchanged` 标记；重复 add 作为成功无变更；`committed_version`；统一 `notify_memory_provider_writes` 只通知 committed add/replace，metadata 加目标 `scope_version` |
| F-03 | R-04 | 没有 tool dispatch attempt；崩溃/中断后无法区分“未开始”和“开始但无结果” | 可能在写文件/发消息/提交任务后给出盲目重试建议 | 新增 `tool_attempts` 表与 `agent/tool_attempts.py`；handler 前记录、返回后完成；recover note 列未完成 attempt 并一次性提示结果未知；blocked/probe 分支不记录 |
| F-04 | R-05 | 同 schedule 的 cron job 同一 tick 启动；无 per-job 延迟 | 上游限流/惊群；Hermes 已有 opt-in jitter/spread | `jitter_seconds`（0..3600）；profile salt + job id + nominal slot 的确定性 late-only offset；due scan hold；手动/interval/one-shot/catch_up 不延迟；hold 不越过 grace |
| F-05 | R-06 | control socket 只有 identify/status；不能从本地控制面请求 drain | 更新/运维无法从外部让 gateway 优雅停止接单而不中断 in-flight | 新 `gateway/drain_control.py` marker 协议；`drain-request`/`drain-cancel` 动词；runner watcher + supervisor fan-out；status 增量字段；拒收新 turn/新工作命令但不中断 in-flight |
| F-06 | R-07 | API server session 列表是 limit/offset；消息无稳定对外 identity 且全量返回 | 长会话翻页/重放容易出现重复、遗漏或溢出 | SessionDB 稳定 `message_uid`（row id）；`get_messages_page`/`list_sessions_page` keyset cursor；API server messages/session 列表新增 `cursor`/`next_cursor`/`has_more`；旧全量/limit/offset 兼容 |
| F-07 | R-08 | ContextEngine 无每轮只读快照，也无压缩成功/失败结果回调 | 自定义/第三方引擎无法在不碰上下文的前提下观测 turn/压缩结果 | 新增 frozen `TurnSnapshot`/`MessageSummary`/`CompactionOutcome` 与 no-op 钩子；在 preflight 后首 API 前与压缩结束/失败处通知；默认引擎走快速跳过，钩子异常隔离 |
| F-08 | R-01 | 无用户可配置的工具级 allow/ask/deny（只有终端命令级审批） | 非终端工具（消息/文件/浏览器/MCP/插件）缺少统一策略门 | **本轮只设计**：见 `docs/plans/2026-12-30-r01-tool-approval-policy-design.md`（规则模型、严格度、fail-closed、路径、模式、预览、测试矩阵、待裁决） |

## 2. 方案取舍

- **R-02**：不改 `.client.json`/`.meta.json` 的存储键（先解决 token 外泄主风险）；旧 token 文件 adopt 保持兼容并保留 mtime 语义。
- **R-03**：重复 add 由“单操作成功、批操作失败”统一为“成功且 unchanged”；不改变 provider ABC/回调签名；`scope_version` 在通知时计算（并发写同一 target 的极窄竞争窗口见 §4）。
- **R-04**：attempt 记在持久化 SessionDB 而非独立文件；无持久化会话时降级为不记录（不改变既有执行）；不实现自动重放/自动恢复。
- **R-05**：只对 cron 表达式槽位分散（offset 是 late-only 且受 catch-up 窗口约束）；`every` interval 与 one-shot 保持精确；jitter 只在 due-scan hold，不在 claim 后 sleep。
- **R-06**：drain 是可逆“拒收新工作”状态，不是停止/重启；marker 跨进程/重启，epoch（Linux）+ max-age 防遗留；仅门禁聊天 turn 与显式新工作命令，in-gateway cron ticker 不在范围。
- **R-07**：稳定身份绑定现有 row id（不引入新 UID 列/不改 persistence）；API server 列表游标是 keyset（含压缩链根的有效 last_active 与真实 root id），不改变旧 offset/limit；WebUI 列表新增可选 `limit`/`cursor`（在 scoped/dedupe 后的稳定排序键上翻页），原有 `msg_before`/`msg_limit` 与默认全量响应不变。
- **R-08**：观测是单向的，宿主不读取快照内容改上下文，保持 prompt-cache 不变量；默认内置引擎不承担额外构造成本。

## 3. 验证与结果（本批最后一次复跑）

| 验证 | 命令（脚本均为 `scripts/run_tests.sh`，参数在 `--` 后） | 结果 |
|---|---|---|
| 8 个新增测试文件 | `tests/agent/test_tool_attempts.py tests/tools/test_mcp_oauth_resource_binding.py tests/agent/test_memory_write_bridge.py tests/agent/test_context_engine_contract.py tests/cron/test_cron_jitter.py tests/gateway/test_control_socket_drain.py tests/plugins/platforms/test_api_server_session_pagination.py tests/webui/test_sessions_cursor_pagination.py -- -q` | **141 passed, 0 failed**（8 files，约 12.5s） |
| 新增 + WebUI 相关回归 | 上一行 8 文件 + `tests/webui/test_agents_api_alias.py tests/webui/test_session_navigation_contract.py tests/webui/test_transcript_virtual_window.py tests/webui/test_w11_single_user_hygiene.py` | **166 passed, 0 failed**（12 files，12.5s） |
| R-04 + 邻近回归 | `tests/agent/test_tool_attempts.py tests/gateway/test_restart_resume_pending.py tests/run_agent/test_tool_call_guardrail_runtime.py tests/run_agent/test_tool_executor_contextvar_propagation.py -- -q` | **87 passed, 0 failed** |
| 跨功能既有回归 | `tests/test_intellect_state.py tests/tools/test_mcp_oauth*.py tests/tools/test_memory_tool.py tests/tools/test_memory_tool_schema.py tests/agent/test_memory_provider.py tests/agent/test_context_engine.py tests/agent/test_context_compressor.py tests/agent/test_context_engine_host_contract.py tests/gateway/test_control_socket.py tests/gateway/test_restart_drain.py tests/gateway/test_supervisor.py -- -q` | **652 passed, 0 failed**（15 files，28.3s） |
| 队友补充复跑 | cron 目录+timezone 451 passed；gateway 相关 106 passed；OAuth 相关 125 passed；memory 13 文件 248 passed；context 直接相关 135 passed | 见各自报告；个别 context 环境超时/磁盘事件已记入报告 §4 |

> 本表只列最终 HEAD 工作区可复现的 targeted 结果；未运行全量测试套件（见 §4）。

## 4. 已知限制/风险（R6）

1. **R-07 WebUI**：WebUI `/api/sessions` 已支持新 `limit`/`cursor`；WebUI 前端目前没有调用方消费 `next_cursor`，默认仍取全量（兼容行为）。旧 `msg_before`/`msg_limit` 未受影响。API server 与 SessionDB 分页已实现并测试。
2. **R-05 CLI**：`intellect cron create/edit --jitter-seconds` 未加；通过 cronjob 工具/`cron.jobs` API 设置。interval schedule 不 jitter（语义决定）。
3. **R-06 范围**：未接 CLI/`intellect update` 到新 control socket 动词；in-gateway cron ticker/已运行后台任务不暂停；drain 前已排队在同一 in-flight 链上的 pending 消息可能继续完成；旧版子 gateway 未实现 watcher 时只写 marker、升级后生效；macOS 无 `/proc` epoch，仅 1h max-age 防遗留锁死。
4. **R-04**：attempt 记录为 best-effort（无持久化会话/写失败只 warning，不阻塞工具）；执行器只覆盖顺序与并发调度路径中的非 blocked 调用，不覆盖绕过 executor 的低层直接调用；不自动重跑；没有独立的新增“blocked 分支不写 attempt”集成用例（该点由执行器分支位置代码审阅 + 既有 executor 回归支撑）。
5. **R-03 并发**：bridge 在工具返回后计算 `committed_version`，并发写同一 target 落在提交与通知之间时可能拿到更晚版本；batch 内同 target 多 op 共享最终版；不影响去重/unchanged 正确性。
6. **R-02**：`.client.json`/`.meta.json` 未绑定 URL（agent 报告）；`intellect_cli/mcp_config.py` 的 `auth: oauth` 写配置时点与 `_oauth_tokens_present` 仍用未绑定 storage；后续可单独评估。
7. **R-08**：快照每轮一次（preflight 后、首个 API 前），不覆盖同轮工具循环内每次 API 调用；第三方 engine 的 outcome `summary` 依赖其暴露 `_last_summary_text`，否则只给长度/空摘要；compression feasibility 检查异常不作为 outcome 上报。
8. **R-01**：仅设计稿；规则引擎/审批接线/CLI 预览未实现。
9. **验证环境（R6）**：本次是后端/CLI/gateway 协议改动，没有独立浏览器 UI，故无 UI 截图；未跑全量测试；测试 runner 自动改写的 `test_durations.json` 已还原；context 队友报告两个文件首次因环境 `No space left on device` 失败、单独重跑通过；`test_context_token_tracking.py::test_anthropic_cache_read_and_creation_added` 为无关 localhost 探测 30s 超时（其余 4 passed）。
10. **未覆盖**：真实 MCP OAuth 授权/真实上游服务/真实 update 流程、真实 gateway 多进程长跑；均以离线 mock/单元集成覆盖。
11. **后续批次更新（hermes-ref-residuals）**：上方 §4 的第 1–4、6–7 条残留已由 `tests/e2e-tests/spec/hermes-ref-residuals-spec.md` / `REPORT-hermes-ref-residuals-2026-12-30.md` 补齐（R-07 WebUI 消息游标/前端/importable rows；R-02 client/meta 与 mcp add/login；R-04 fail-closed 与 blocked 集成测试；R-05 CLI `--jitter-seconds`；R-06 CLI/update drain 与 cron ticker 暂停；R-08 每 API 快照/第三方 summary/feasibility_error）。仍保留的边界：R-03 条件并发优化未改；R-06 已运行后台任务不强制中断、真实 update 长跑未 E2E；R-02 `mcp_catalog.install_entry` 仍为旧写配置时点。

## 5. 裁决

- 本批按用户预先授权实施；R-01 按要求只设计。限制项不阻塞，登记于报告 §受限注记。

# REPORT-hermes-ref-batch-2026-12-30

> 模块：hermes-ref-batch（R-01..R-08）
> 基线：intellect-agent main `b346fc9`（2026-12-14）上的未提交工作区
> 日期：2026-12-30
> 关联：手册 `docs/hermes-ref-batch-manual.md`；调研 `tests/e2e-tests/outline/hermes-ref-batch-research.md`；用例 `tests/e2e-tests/outline/hermes-ref-batch.md` + `tests/e2e-tests/cases/hermes-ref-batch/`；spec `tests/e2e-tests/spec/hermes-ref-batch-spec.md`
>
> **后续批次**：本报告 §4 登记的 R-02–R-08 残留/后续已由 `hermes-ref-residuals` 批次补齐，见 [`REPORT-hermes-ref-residuals-2026-12-30.md`](</Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-hermes-ref-residuals-2026-12-30.md>)、`tests/e2e-tests/spec/hermes-ref-residuals-spec.md` 与 `docs/hermes-ref-residuals-manual.md`。R-03 并发优化仍为条件项，未改行为。

## 1. 结论摘要

| 范围 | 交付 | 验收证据 | 结果 |
|---|---|---|---|
| R-02 MCP OAuth URL 绑定 | `tools/mcp_oauth.py`、`tools/mcp_oauth_manager.py` + 35 新测试 | 新测试 + 既有 OAuth 回归（67+7+9+5+2） | 通过 |
| R-03 memory 去重/版本 | `tools/memory_tool.py`、顺序/并发 bridge + 23 新测试 | 新测试 + memory/memory_provider 回归（74+76+3 等） | 通过 |
| R-04 工具 attempt/重试安全 | `state/schema.py`、`intellect_state.py`、`agent/tool_attempts.py`、`agent/tool_executor.py`、`gateway/agent_runner.py` + 5 新测试 | 新测试 + executor/resume/guardrail 回归 87 | 通过（窄范围，见 §4） |
| R-05 cron jitter/spread | `cron/jobs.py`、`scheduler.py`、`jobs_time.py`、`occurrences.py`、`tools/cronjob_tools.py` + 29 新测试 | 新测试 + cron 回归 451（agent 记录） | 通过（CLI 未接，见 §4） |
| R-06 control socket drain/status | `gateway/drain_control.py`、`control_socket.py`、`run.py`、`supervisor.py`、`infrastructure_handlers.py` + 15 新测试 | 新测试 + gateway 回归 106（agent 记录） | 通过（范围限制见 §4） |
| R-07 session cursor/message UID | `intellect_state.py`、`plugins/platforms/api_server/adapter.py`、`webui/api/routes.py` + 8 新测试 | 新测试 + WebUI 回归 25 + `test_intellect_state.py` 234 等 | 通过 |
| R-08 context engine 快照/压缩结果契约 | `agent/context_engine.py` + 接线 + 26 新测试 | 新测试 + context 回归 135（agent 记录） | 通过 |
| R-01 工具级审批设计 | `docs/plans/2026-12-30-r01-tool-approval-policy-design.md` | 设计评审 | 设计完成，未实现 |

**最终本机复跑（我当前工作区）：**

- 8 个新增测试文件：**141 passed, 0 failed**；连同 4 个 WebUI 回归文件共 12 文件 **166 passed, 0 failed**，12.5s。
- R-04 邻近回归 4 文件：**87 passed, 0 failed**。
- 跨功能既有回归 15 文件：**652 passed, 0 failed**。
- 未跑全量测试套件。

## 2. 用例执行结果

| 组 | 用例/文件 | 结果 | 说明 |
|---|---|---|---|
| A R-02 | `tests/tools/test_mcp_oauth_resource_binding.py` | 35 passed | URL 绑定/不匹配/旧文件 adopt/规范化/接线 |
| B R-03 | `tests/agent/test_memory_write_bridge.py` | 23 passed | 重复、batch、失败、版本、双路径 |
| C R-04 | `tests/agent/test_tool_attempts.py` | 5 passed | 生命周期、会话隔离、一次性 note、helper |
| D R-05 | `tests/cron/test_cron_jitter.py` | 29 passed | jitter/spread/catch-up/手动/校验 |
| E R-06 | `tests/gateway/test_control_socket_drain.py` | 15 passed | 动词/状态/拒收/恢复/过期/错误 |
| F R-07 | `tests/plugins/platforms/test_api_server_session_pagination.py`、`tests/webui/test_sessions_cursor_pagination.py` | 4 + 4 passed | UID、消息游标、API server/WebUI 会话列表游标、默认全量、错误 |
| G R-08 | `tests/agent/test_context_engine_contract.py` | 26 passed | 默认引擎、快照、成功/失败 outcome、异常隔离 |
| H R-01 | 设计稿评审 | 完成 | 不涉及实现用例 |

## 3. 交付物清单

**代码（工作区，未提交 git）：**
- 新增：`agent/tool_attempts.py`、`cron/jobs_time.py`、`cron/occurrences.py`、`gateway/drain_control.py`
- 修改：`tools/mcp_oauth.py`、`tools/mcp_oauth_manager.py`、`tools/memory_tool.py`、`tools/cronjob_tools.py`、`agent/tool_executor.py`、`agent/agent_runtime_helpers.py`、`agent/context_engine.py`、`agent/context_compressor.py`、`agent/conversation_loop.py`、`agent/conversation_compression.py`、`run_agent.py`、`gateway/agent_runner.py`、`gateway/control_socket.py`、`gateway/run.py`、`gateway/supervisor.py`、`gateway/infrastructure_handlers.py`、`intellect_state.py`、`state/schema.py`、`plugins/platforms/api_server/adapter.py`
- 说明：`test_durations.json` 的测试 runner 自动改写已还原；`webui/api/routes.py` 的临时无关 import 已还原；未改动原有未跟踪 `packaging/` 文件。

**测试/交付文档：**
- 新增测试：7 个文件（见 §2）。
- 手册：`docs/hermes-ref-batch-manual.md`
- 设计：`docs/plans/2026-12-30-r01-tool-approval-policy-design.md`、`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md`
- 调研/大纲/用例：`tests/e2e-tests/outline/hermes-ref-batch-research.md`、`tests/e2e-tests/outline/hermes-ref-batch.md`、`tests/e2e-tests/cases/hermes-ref-batch/TC-HRB-*.md`
- spec：`tests/e2e-tests/spec/hermes-ref-batch-spec.md`

## 4. 受限注记（R6）

1. **无 UI 截图**：本批是后端/CLI/gateway 协议改动，没有独立浏览器页面；按 R6 以真实代码路径的离线单元/集成测试作为验收证据，不伪造 UI 验收。
2. **R-07 范围**：API server 的 `/api/sessions`、`/api/sessions/{id}/messages` 与 WebUI `/api/sessions` 均已支持游标、`next_cursor`、`has_more`（消息另带 `message_uid`）；WebUI 前端已在后续 Phase A/B 中默认分页并消费 `next_cursor`，见 [WebUI session pagination report](</Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-webui-session-pagination-2026-12-30.md>)；旧 `msg_before`/`msg_limit` 行为未变。
3. **R-05 范围**：jitter 通过 cronjob 工具与 `cron.jobs` API 设置；`intellect cron` CLI 未加 `--jitter-seconds`（不在队友写入范围）；interval/one-shot 不延迟（设计选择）。
4. **R-06 范围**：未接 CLI/`intellect update` 到 control socket 新动词；in-gateway cron ticker 与已运行后台任务不暂停；drain 前已排队在同一 in-flight 链上的 pending 消息可能随链完成；旧版子 gateway 未实现 watcher 时只写 marker、升级后生效；macOS 无 `/proc` epoch，用 1h max-age 防遗留。Supervisor 对未就绪子进程写 marker 回退。
5. **R-04 范围**：attempt 记录为 best-effort（无持久化/写失败只 warning，不阻塞）；不自动重跑；未增加“blocked 分支不写 attempt”的独立新增集成测试，由执行器分支位置代码审阅与既有 executor 回归支撑。
6. **R-03 并发**：bridge 在工具返回后计算 `scope_version`，极端并发下可能取到更晚提交；batch 同 target 多 op 共享最终版；不影响去重与 unchanged 的正确性。
7. **R-02 范围**：`.client.json`/`.meta.json` 仍未按 URL 绑定；`intellect_cli/mcp_config.py` 的 `auth: oauth` 写配置时点与 `_oauth_tokens_present` 仍用未绑定 storage。
8. **R-08 范围**：快照每轮一次（preflight 后、首个 API 前），不覆盖同轮工具循环内每次 API 调用；第三方 engine 的 `summary` 依赖 `_last_summary_text`；compression feasibility 检查异常不上报 outcome。
9. **环境事件**：context 队友运行回归时两个文件首次因 `No space left on device` 失败、单独重跑通过；`tests/agent/test_context_token_tracking.py::test_anthropic_cache_read_and_creation_added` 为无关 localhost 上下文探测 30s 超时（其余 4 passed）；当前磁盘已恢复可用（检查时 33 GiB）。测试 runner 自动更新 `test_durations.json`，已在最终工作区还原。
10. **未覆盖**：真实 MCP OAuth 授权、真实上游服务、真实 update/gateway 多进程长跑、全量测试套件；均为离线 mock/单元集成或 targeted 回归。

## 5. 遗留建议（不阻塞）

- R-01 按设计稿另立实现任务；优先做只读预览与规则判定，再接中央调度与各模式边界。
- R-07 后续让 WebUI 前端消费 cursor（R-05 补 CLI flag；R-06 把 CLI/更新器接入 drain 并可考虑暂停 cron ticker；R-02 继续绑定 client/meta 与统一 `auth: oauth` 时点）。
- 运行 `scripts/run_tests.sh tests/` 的全量回归（受环境/时间限制未执行）；合并前建议 CI 跑全量。

## 6. 九步闭环声明

1. 调研：`outline/hermes-ref-batch-research.md`
2. 手册：`docs/hermes-ref-batch-manual.md`
3. 手册↔代码检视：差异与限制记入上文 §4、spec §4
4. 大纲/用例：`outline/hermes-ref-batch.md`、`cases/hermes-ref-batch/`
5. 执行与缺陷：`spec/hermes-ref-batch-spec.md`（F-01..F-08）
6. 修复：工作区源码 + 新增测试（用户预先授权，未另设等待点）
7. 审查/构建/部署：`py_compile` 通过、代码审阅与相关回归通过；本批为本地库代码，未部署到运行实例（部署限制已记 R6）
8. 回归：新增 8 文件 141 + 邻近 4 文件 87 + 既有 15 文件 652 + WebUI 回归组 166（含新增）全绿（其余由队友复跑并记录）
9. 终检/报告/归档/记忆：本报告 + spec + 手册 + 用例；项目记忆见下

### 项目记忆更新

- 新回归口令：`scripts/run_tests.sh tests/agent/test_tool_attempts.py tests/tools/test_mcp_oauth_resource_binding.py tests/agent/test_memory_write_bridge.py tests/agent/test_context_engine_contract.py tests/cron/test_cron_jitter.py tests/gateway/test_control_socket_drain.py tests/plugins/platforms/test_api_server_session_pagination.py -- -q`。
- 无持久化会话的 agent 不写 tool attempt；R-04 恢复提示只在 `resume_pending` + 有未通知的 started attempt 时追加一次。
- R-06 drain marker 在 `{INTELLECT_HOME}/.drain_request.json`；只拒新工作、不中断 in-flight；1h max-age。
- R-05 spread salt 在 `CRON_DIR/spread_salt`（0600）；jitter 只作用于 cron 表达式槽位。
- R-02 token JSON 字段 `intellect_resource`；旧文件首次读取 adopt；`.client.json`/`.meta.json` 仍未绑定。
- 测试 runner 会改写受跟踪的 `test_durations.json`，提交前需还原/确认是否纳入。

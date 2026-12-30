# REPORT-hermes-ref-residuals-2026-12-30

> 模块：hermes-ref-residuals（R-02–R-08 已实现项的残留/后续，非阻塞）
> 基线：intellect-agent main `b346fc9`（2026-12-14）上的未提交工作区（含 R-01–R-08 及 WebUI 分页批次改动）
> 日期：2026-12-30
> 关联：手册 `docs/hermes-ref-residuals-manual.md`；调研 `tests/e2e-tests/outline/hermes-ref-residuals-research.md`；大纲 `tests/e2e-tests/outline/hermes-ref-residuals.md`；用例 `tests/e2e-tests/cases/hermes-ref-residuals/`；spec `tests/e2e-tests/spec/hermes-ref-residuals-spec.md`；证据 `tests/e2e-tests/results/hermes-ref-residuals/README.md`；前序报告 `tests/e2e-tests/reports/REPORT-hermes-ref-batch-2026-12-30.md`
>
> **后续加固**：本报告 §4 的 5 组受限项已由 [`REPORT-hermes-ref-hardening-2026-12-30.md`](</Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-hermes-ref-hardening-2026-12-30.md>) 处理（真实多进程 E2E、loopback OAuth、attempt 前移/直接调用、位置型 UID、retry/fallback 快照等）；残留边界以新报告 §4 为准。

## 1. 结论摘要

| 范围 | 交付 | 验收证据 | 结果 |
|---|---|---|---|
| R-02 client/meta 绑定 + mcp_config 接线 | `.client.json`/`.meta.json` 写/读 `intellect_resource`、adopt/忽略；`_oauth_tokens_present(name,url)` 绑定感知；`mcp add/login` 以匹配 token 作为成功/保存 `auth: oauth` 条件 | 3 文件 **112 passed**；MCP 邻近 **33 文件 641 passed** | 通过 |
| R-04 attempt fail-closed + blocked 测试 | `ToolAttemptWriteError`：有持久化且写失败则不启动 handler（顺序/并发均返回“tool not started”）；无持久化保持旧行为；plugin/guardrail/Tool Search probe 不写 attempt，补独立集成测试 | **5 文件 106 passed**（新增 6 单测 + 13 集成）；邻近 91 + 27 passed | 通过 |
| R-05 cron CLI jitter | `intellect cron create/add/edit --jitter-seconds` 透传、展示（list/create/edit）与校验；lead 在 `intellect_cli/main.py` 增加 parser flags | 新增 **18 passed**；既有 cron+jitter **32 passed**；联合 83 passed | 通过 |
| R-06 CLI/update drain + cron ticker | `intellect gateway drain`/`drain-cancel`（socket 优先、marker 回退）、status 展示；`intellect update` 重启前 drain 并在 finally 清理（已有 drain 不误取消、gateway_mode 跳过）；cron ticker drain 期间跳过 tick | drain 专项 **25 passed**；control socket drain **19 passed**；update 回归 **157 passed**；gateway 邻近 366 passed / 2 既有环境失败 | 通过（见 §4） |
| R-07 WebUI 消息游标 + importable rows | `/api/session` 消息带稳定 `message_uid`、新增 `msg_before_uid`（400 校验/旧参数兼容）、`_oldest/_newest_message_uid`；前端主路径 UID 游标+去重+回退；importable rows 循环 keyset 分页不截断 | 新增 **21 passed**（+API 分页共 25）；WebUI/SessionDB/update **41 文件 647 passed**；浏览器 E2E 30→60→75 | 通过 |
| R-08 每 API 快照/第三方 summary/feasibility | 快照覆盖每 API 调用（turn_start/api_call + api_call_number）；`ContextEngine.get_last_compaction_summary()`；`CompactionOutcome.feasibility_error` 脱敏上报 | 契约/邻近 **5 文件 178 passed**；压缩回归 64 passed | 通过 |
| R-03 条件并发优化 | 维持现状（无合并型 provider 竞争场景）；不新增 `CommittedScopeVersions` | 记录边界 | 不适用/未改 |
| 合并后定向总回归 | 本批新增/修改 + 邻近 25 文件 | **25 files / 576 passed, 0 failed** | 通过 |

## 2. 用例执行结果

| 组 | 文件/命令 | 结果 |
|---|---|---|
| A R-02 | `tests/tools/test_mcp_oauth_resource_binding.py`（35）、`tests/tools/test_mcp_oauth_client_meta_binding.py`（27，新）、`tests/intellect_cli/test_mcp_config.py`（50，+16） | **112 passed** |
| A 邻近 | `tests/tools/test_mcp_*.py tests/intellect_cli/test_mcp_*.py` | **33 files / 641 passed** |
| B R-04 | `tests/agent/test_tool_attempts.py`、新 `tests/agent/test_tool_attempt_fail_closed.py`、`tests/run_agent/test_tool_call_guardrail_runtime.py`、`tests/run_agent/test_tool_executor_contextvar_propagation.py`、`tests/gateway/test_restart_resume_pending.py` | **5 files / 106 passed** |
| B 邻近 | interrupt/guardrail/memory/run_agent 定向回归 | 91 passed + 27 passed |
| C R-05 | 新 `tests/intellect_cli/test_cron_jitter_cli.py`（15 函数/18 用例）；`tests/intellect_cli/test_cron.py` + `tests/cron/test_cron_jitter.py` | **18 passed**；**32 passed** |
| D R-06 | `tests/gateway/test_control_socket_drain.py`（19，含新 4）；新 `tests/intellect_cli/test_gateway_drain_cli.py`（25） | **44 passed** |
| D update | `tests/intellect_cli/test_cmd_update*.py tests/intellect_cli/test_update_*.py tests/intellect_cli/test_uv_tool_update.py tests/gateway/test_update_streaming.py` | **157 passed** |
| D 邻近 | `tests/gateway/test_control_socket_drain.py tests/intellect_cli/test_gateway*.py tests/gateway/test_restart_drain.py tests/gateway/test_control_socket.py` | **366 passed, 2 failed**（2 条=macOS 无 systemctl 的既有 WSL 环境测试） |
| E R-07 | 新 `tests/webui/test_session_message_cursor.py`（10）、新 `test_session_message_frontend_contract.py`（6）、新 `test_importable_agent_session_rows_pagination.py`（5）、`tests/plugins/platforms/test_api_server_session_pagination.py`（4） | **4 files / 25 passed** |
| E 回归 | `tests/webui/` + `tests/test_intellect_state.py` + API server 分页 + update 测试批次（实际 41 文件） | **41 files / 647 passed** |
| F R-08 | `tests/agent/test_context_engine_contract.py`（40）、`test_context_engine.py`、`test_context_engine_host_contract.py`、`tests/run_agent/test_compression_feasibility.py`（19）、`tests/agent/test_context_compressor.py`（91） | **5 files / 178 passed** |
| F 邻近 | 压缩/手动压缩 14 文件；loop 敏感 6 文件 | 64 passed；全部通过 |
| G 总回归 | 本批新增/修改 + 邻近 25 文件合并跑（R-02–R-08） | **25 files / 576 passed** |
| G 语法 | `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js`；修改 Python 文件 `py_compile` | 通过 |

### 2.1 真实浏览器验收（R-07）

- 环境：macOS，headless Chrome 159（CDP 9226），隔离 WebUI `127.0.0.1:9129`，fixture `/tmp/intellect-hrr-state-20261230`（合成会话 `hrr000000001`，75 条 `HRR message 00..74`）；不读真实用户会话。
- 真实 UI 流程：侧栏鼠标点击打开会话 → 点击 `#loadOlderIndicator` 两次：
  - 首屏 30 条（HRR 45..74，唯一 UID 30，truncated=true，oldestIdx=45，按钮存在，顶栏 30 messages）；
  - 第一次加载：请求带 `msg_before_uid=<首条 UID>&msg_limit=30` → 60 条（HRR 15..74，唯一 UID 60，oldestIdx=15，顶栏 60 messages）；
  - 第二次加载：请求带新首条 UID → 75 条（HRR 00..74，唯一 UID 75，truncated=false，oldestIdx=0，按钮消失，顶栏 75 messages）。
- 断言：`initial30/firstOlder/all75/initialRequestUsesTailWindow/firstOlderRequestUsesUidCursor/secondOlderRequestUsesUidCursor` 全部 `true`。
- 附带修复：`_loadOlderMessages` / `_ensureAllMessagesLoaded` 更新消息后调用 `syncTopbar()`，修复加载更旧消息后顶栏消息数停留在 30 的问题（R-07 用户可见一致性）。
- 证据：`tests/e2e-tests/results/hermes-ref-residuals/01-messages-initial-30.png`、`02-messages-after-60.png`、`03-messages-all-75.png`、`browser-e2e/e2e-result.json`、`browser-e2e/run-e2e.mjs`、`browser-e2e/fixture-setup.py`。

### 2.2 真实 CLI 冒烟（R-05/R-06）

证据：`tests/e2e-tests/results/hermes-ref-residuals/cli-smoke.txt`（隔离 `/tmp/hrr-cli-home2`）：

- `intellect cron create '0 9 * * *' 'nightly digest' --jitter-seconds 300` → 创建成功并输出 `Jitter: 300s`；`intellect cron list` 显示 `Jitter: 300s`。
- `intellect gateway drain --reason 'hrr smoke maintenance' --principal cli --json` → 无 live socket 时回退写 marker（`via=marker-fallback`），`draining=true`、principal/reason/expires 正确。
- `intellect gateway status` → 输出 `External drain:`（source=drain marker、Principal/Reason/Requested/Expires）。
- `intellect gateway drain-cancel --json` → `marker_removed=true`、`was_draining=true`、`draining=false`。

## 3. 交付物清单

**代码（工作区未提交）：**
- R-02：`tools/mcp_oauth.py`、`intellect_cli/mcp_config.py`
- R-04：`agent/tool_attempts.py`、`agent/tool_executor.py`
- R-05：`intellect_cli/cron.py`、`intellect_cli/main.py`（cron parser flags）
- R-06：`intellect_cli/gateway.py`、`intellect_cli/main.py`（gateway parser + update 接线）、`gateway/run.py`
- R-07：`webui/api/routes.py`、`webui/api/models.py`、`webui/api/agent_sessions.py`、`webui/static/sessions.js`
- R-08：`agent/context_engine.py`、`agent/conversation_loop.py`、`agent/conversation_compression.py`

**测试：**
- 新增：`tests/tools/test_mcp_oauth_client_meta_binding.py`、`tests/agent/test_tool_attempt_fail_closed.py`、`tests/intellect_cli/test_cron_jitter_cli.py`、`tests/intellect_cli/test_gateway_drain_cli.py`、`tests/webui/test_session_message_cursor.py`、`tests/webui/test_session_message_frontend_contract.py`、`tests/webui/test_importable_agent_session_rows_pagination.py`
- 扩展：`tests/tools/test_mcp_oauth_resource_binding.py`、`tests/intellect_cli/test_mcp_config.py`、`tests/agent/test_tool_attempts.py`、`tests/gateway/test_control_socket_drain.py`、`tests/agent/test_context_engine_contract.py`、`tests/run_agent/test_compression_feasibility.py`

**文档/证据：**
- 手册 `docs/hermes-ref-residuals-manual.md`
- 九步：`outline/hermes-ref-residuals-research.md`、`outline/hermes-ref-residuals.md`、`cases/hermes-ref-residuals/`、`spec/hermes-ref-residuals-spec.md`、本报告
- 证据：`results/hermes-ref-residuals/`（README、3 张截图、browser-e2e 结果与脚本、CLI smoke 输出）

## 4. 受限注记（R6）

1. **R-07 sidecar UID 边界**：state.db 行 UID 持久稳定；sidecar/legacy UID 由合并后消息身份/内容确定性派生，原地修改已有 sidecar 消息内容会改变其 UID（追加新消息不影响旧 UID/cursor）；`messages=0` 元数据请求不校验 `msg_before_uid`；importable rows `for_profile` 仍不计算 `actual_user_message_count`（既有）。
2. **R-06 验收范围**：未做真实 gateway 多进程/真实 update 重启 E2E；update 以 mocked helpers + fake subprocess 测试。若 updater 在重启窗口被 SIGKILL/断电，finally 无法执行，marker 由既有 1h max-age 兜底或手动 `gateway drain-cancel`；已运行中的 cron/agent 任务不强制中断（只阻止新 turn/新 tick）；multiplex 下无 PID 文件的子 profile 不会预 drain；CLI 走 supervisor 既有 fan-out。
3. **R-02 范围**：`mcp_catalog.install_entry` 仍按原有设计在探测前写 `auth: oauth`（首次连接才取 token；未在 task-9 写范围，后续可选接线）；`_oauth_tokens_present` 遇意外内部异常仍保留 fail-open=True 防御；无真实 OAuth/网络验收。
4. **R-04 范围**：顺序路径的 `tool.started` 回调和 checkpoint 仍在 attempt 写入前（沿用原位置），写失败时它们可能已发生但 handler 未启动；finish 失败仍 best-effort warning；低层绕过 executor 的直接调用不在覆盖范围；新 `ToolAttemptWriteError` 仅 executor 当前调用。
5. **R-05 范围**：`--jitter-seconds` 仅 create/add/edit；`cron list` 只对已设置 jitter 的 job 显示 Jitter；`cron edit` 无其他更新时既有“No updates provided”仍生效。
6. **R-08 范围**：快照覆盖主对话循环每个外层 iteration 首次真实 API 请求；同一调用内部 retry/fallback 不重复；压缩摘要/max-iterations/MoA 内部调用不发快照；`feasibility_error` 仅诊断、不影响 `success`；`ValueError` 硬拒绝仍抛出且不发 outcome。
7. **环境/既有失败**：`tests/intellect_cli/test_gateway_wsl.py` 2 条在 macOS 因无 `systemctl` 失败（相关函数未改）；`tests/ci/test_updater_surface.py` 的 support-window fixture 过期（v0.7.4 进入窗口）；`tests/run_agent/test_run_agent.py` 整文件约 10 分钟未结束被中止（无 R-08 断言）；context 回归中 `test_anthropic_cache_read_and_creation_added` 为既有 localhost 探测 30s 超时。
8. **验证范围**：未跑全仓库测试套件；真实 MCP OAuth、真实 gateway/update 长跑未覆盖；`test_durations.json` 已还原。R-03 条件并发优化未实现（无合并型 provider 竞争场景）。
9. **既有 UI 问题附带修复**：加载更旧消息/全量历史后顶栏消息数原本不刷新（显示首屏 30）；本批随 R-07 在两条加载路径补 `syncTopbar()`，已在浏览器截图验证 30→60→75。

## 5. 遗留建议（不阻塞）

- R-06 后续可评估：`intellect mcp catalog` 安装路径的 OAuth 写配置时点对齐、真实 update/gateway 多进程 E2E、更新窗口被强杀后的自动清理体验。
- R-04 后续可把 `tool.started` 回调/checkpoint 移到 attempt 写入之后，使写失败时零前置副作用；为直接调用/非 executor 路径补守护。
- R-07 后续可把 importable rows 的 rich 路径补齐 `actual_user_message_count`，并评估 WebUI 整段合并仍全量读取的性能（本次仅补稳定游标与分页正确性）。
- R-08 后续可按需覆盖辅助 LLM 调用快照，或为 `feasibility_error` 增加专门告警展示。
- 若未来引入合并型 memory provider，再落实 R-03 的 `CommittedScopeVersions`。
- 合并前建议 CI 跑全量测试；本地已清理临时服务/fixture。

## 6. 九步闭环声明

1. 调研：`outline/hermes-ref-residuals-research.md`（代码地图、残留清单、R-03 边界）
2. 手册：`docs/hermes-ref-residuals-manual.md`（含 R-02–R-08 入口/行为/错误路径）
3. 手册↔代码检视：逐项核对实现与手册，差异/限制记入 spec §4 与本报告 §4；旧 `hermes-ref-batch` 手册/报告/spec 已补后续批次说明
4. 大纲/用例：`outline/hermes-ref-residuals.md`、`cases/hermes-ref-residuals/TC-HRR-*.md`
5. 执行与缺陷：`spec/hermes-ref-residuals-spec.md` F-01..F-09
6. 修复：六块任务并行落地（R-02/R-04/R-05/R-06/R-07/R-08）+ 附带 topbar 同步修复；R-03 不改行为
7. 审查/构建：review 各 diff；`node --check`、`py_compile` 通过；离线单测/集成 + 真实 CLI 冒烟 + 真实浏览器 E2E 通过（未部署真实运行库，按本地库代码/R6）
8. 回归：合并后 25 文件 576 passed；WebUI/SessionDB/update 41 文件 647 passed；MCP 33 文件 641 passed；R-08 5 文件 178 passed；浏览器 E2E 6 项检查全 true
9. 终检/报告/归档/记忆：本报告 + spec + 手册 + 用例 + 证据；临时服务/Chrome/fixture 清理与 `test_durations.json` 还原见 §4/§6；项目记忆见下

### 项目记忆更新

- 回归口令：`scripts/run_tests.sh tests/tools/test_mcp_oauth_resource_binding.py tests/tools/test_mcp_oauth_client_meta_binding.py tests/intellect_cli/test_mcp_config.py tests/agent/test_tool_attempts.py tests/agent/test_tool_attempt_fail_closed.py tests/intellect_cli/test_cron_jitter_cli.py tests/intellect_cli/test_gateway_drain_cli.py tests/gateway/test_control_socket_drain.py tests/webui/test_session_message_cursor.py tests/webui/test_session_message_frontend_contract.py tests/webui/test_importable_agent_session_rows_pagination.py tests/agent/test_context_engine_contract.py -- -q`。
- R-02：client/meta 文件新增 `intellect_resource` 绑定；`mcp add --auth oauth` 需匹配 token 才保存 auth；`mcp_catalog.install_entry` 仍是旧时点。
- R-04：有持久化时 attempt 写失败抛 `ToolAttemptWriteError` 并阻断 handler（无持久化仍继续）；blocked/probe 不写 attempt。
- R-05：`intellect cron create/edit --jitter-seconds`；parser 在 `intellect_cli/main.py`。
- R-06：`intellect gateway drain|drain-cancel`、`gateway status` 展示 External drain；update 在重启阶段 begin/end drain（owned 才清理，gateway_mode 跳过）；cron ticker `_CronTickerDrainGate` 在 drain 时暂停新 tick。
- R-07：`/api/session` 返回 `message_uid`、支持 `msg_before_uid`；前端 `_loadOlderMessages` 主路径用 UID 游标；`read_importable_agent_session_rows*` 用 keyset 循环分页；加载更旧消息后调用 `syncTopbar()`。
- R-08：快照每 API 调用一次（`turn_start` 首次 / `api_call` 后续，`api_call_number`）；第三方 engine 提供 `get_last_compaction_summary()`；`CompactionOutcome.feasibility_error` 记录脱敏 feasibility 异常。
- 浏览器 E2E 脚本归档：`tests/e2e-tests/results/hermes-ref-residuals/browser-e2e/`（隔离 fixture + Chrome CDP 9226 + WebUI 9129）；CLI smoke：`results/hermes-ref-residuals/cli-smoke.txt`。
- 测试 runner 会改写 `test_durations.json`，收尾需还原。

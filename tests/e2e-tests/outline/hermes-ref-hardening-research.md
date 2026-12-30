# hermes-ref-hardening 调研笔记（第二轮受限项处理）

> 日期：2026-12-30；模块：hermes-ref-hardening（处理 `REPORT-hermes-ref-residuals-2026-12-30.md` §4 的 5 组受限项）
> 基线：intellect-agent main `b346fc9` 上的未提交工作区（含 R-01–R-08 及两轮 WebUI/分页改动）
> 关联：`tests/e2e-tests/reports/REPORT-hermes-ref-residuals-2026-12-30.md` §4、`docs/hermes-ref-residuals-manual.md`、`tests/e2e-tests/spec/hermes-ref-residuals-spec.md` §4

## 1. 本轮要处理的受限项

| 编号 | 来源限制 | 目标 |
|---|---|---|
| H-01 | R-06：未做真实 update/gateway 多进程重启 E2E（仅 mocked）；已运行后台任务不强制中断、仅阻止新 turn/tick；updater 被 SIGKILL 时 marker 靠 1h max-age 兜底 | 真实隔离多进程 gateway/CLI/update 重启 E2E；后台工作任务跟踪+新任务阻止+优雅等待；owner 进程死亡时 drain marker 自动失效 |
| H-02 | R-02：`mcp_catalog.install_entry` 仍在探测前写 `auth: oauth`；无真实 OAuth 网络验收 | catalog 安装按 token 校验持久化 `auth: oauth`；修复 `mcp login` 对无 auth 标记 URL server 的闭环；本地 loopback 真实 OAuth HTTP 验收 |
| H-03 | R-04：顺序路径 `tool.started`/checkpoint 在 attempt 写入前；低层绕过 executor 的直接调用未覆盖 | attempt 前移到所有回调/checkpoint/activity 之前（顺序+并发）；中央覆盖有 agent/session 上下文的直接 `handle_function_call`（含 execute_code 内嵌） |
| H-04 | R-07：sidecar/legacy UID 由内容哈希派生，原地改内容会改变 UID | sidecar/legacy 改用对原地内容修改稳定的位置/序号型身份（或持久化方案）；保留 state.db row id、显式 id、追加稳定与 UID 游标 |
| H-05 | R-08：快照只覆盖外层首次 API 请求（内部 retry/fallback 不重复）；`feasibility_error` 仅诊断不影响 success；ValueError 硬拒绝直接抛出无 outcome | 每次实际 API 请求尝试都发快照（attempt_number）；feasibility_error 使 success=false；ValueError 先发失败 outcome 再 re-raise |

## 2. 代码地图（基线）

| 项 | 关键文件/位置 | 现状 |
|---|---|---|
| R-06 drain 控制 | `gateway/drain_control.py`（marker、`DrainControl`、`parse_*`）、`gateway/control_socket.py`（`query_control_socket`/`_handle_drain_request`）、`gateway/supervisor.py`（fan-out）、`intellect_cli/gateway.py`（`request_gateway_drain`/`begin_update_gateway_drain`/`end_update_gateway_drain`/CLI）、`intellect_cli/main.py`（gateway parser、`_cmd_update_impl` restart block） | marker 有 principal/reason/epoch/max_age，无 owner PID；update 请求在 finally 清理，但 SIGKILL 无法清理；marker 只在 max-age 1h 后过期 |
| R-06 后台任务 | `gateway/command_handlers.py`（`_handle_background_command`、`_handle_review_command`）、`gateway/agent_runner.py`（`_run_background_task`、`_run_review_task`、`_drain_active_agents`）、`gateway/run.py`（`_stop_impl`、`_background_tasks` 取消）、`gateway/infrastructure_handlers.py`（`_EXTERNAL_DRAIN_BLOCKED_COMMANDS`） | background/review 任务仅加入 `_background_tasks`；drain 状态不计入/不等待；external drain 已阻止 queue/steer/background，未阻止 review；shutdown 在 drain 后直接 cancel `_background_tasks` |
| R-06 真实运行环境 | `gateway/run.py::main`（`python -m gateway.run --config`）、control socket `gateway.control.sock`、CLI `intellect gateway drain/status/drain-cancel` | 既有测试主要 in-process/fake socket；需验证真实 gateway 子进程 + CLI 子进程 + 模拟重启 |
| R-02 catalog | `intellect_cli/mcp_catalog.py` `_build_server_config`（写 `auth: oauth`）、`install_entry`（先 save 配置再 `_apply_tool_selection`）、`_probe_tools`（读已保存配置） | 探测前已持久化 `auth: oauth`；无 token 校验；`cmd_mcp_login` 要求 auth==oauth，与“无 token 时剥离 auth”不闭环 |
| R-02 OAuth | `tools/mcp_oauth.py`、`tools/mcp_oauth_manager.py`、`intellect_cli/mcp_config.py` | 已有 token/client/meta URL 绑定；本地依赖 `uvicorn`/`aiohttp`/`mcp 2.x`/`OAuthClientProvider` 可用于 loopback 真实 HTTP 验收；无外网 |
| R-04 执行器 | `agent/tool_executor.py`：sequential 约 700–1130 行（blocked→callbacks/checkpoint→attempt→dispatch）；concurrent 约 230–460 行（parse+checkpoint→callbacks→worker attempt） | attempt 写入仍晚于回调/checkpoint；`agent/tool_attempts.py` 有 `ToolAttemptWriteError`/`start/finish` |
| R-04 直接调用 | `model_tools.py::handle_function_call`（840–1000 行：Tool Search bridge、hooks、审批、dispatch）；`tools/code_execution_tool.py`（554/822 行 RPC/remote 直接调用）；`agent/transports/intellect_tools_mcp_server.py`（169 行无 agent 上下文）；`tools/thread_context.py`（ContextVar 线程传播） | 直接调用绕过 executor，未写 attempt；`handle_function_call` 是 registry 工具共同入口；`execute_code` 内部调用在 executor 工具执行期间、可传播 ContextVar |
| R-07 UID | `webui/api/routes.py` `_stable_sidecar_message_uid_base`/`_assign_stable_message_uids`（约 2280 行）；`tests/webui/test_session_message_cursor.py` | 无显式 id 的 sidecar 消息 UID = `local-<sha256(content fields)[:24]>` + occurrence；内容修改即变 UID；测试断言了该行为 |
| R-08 快照 | `agent/conversation_loop.py`（`_api_call_snapshot_pending` 约 614/1107 行；retry loop 约 963–1387 行；API 调用约 1124+）；`agent/context_engine.py`；`agent/conversation_compression.py` | 快照仅每外层 iteration 首请求发送；feasibility 检查在 outcome 观测构造之前；`build_compaction_outcome` success 不看 feasibility_error；ValueError 直接 raise 无 outcome |

## 3. 隔离与验证口径

- 所有改动继续在同一工作区（未提交 git）；子任务按写范围并行，不执行 git commit/reset/checkout/stash。
- 单测/集成测试用 `scripts/run_tests.sh <paths> -- -q`；离线 `tmp_path`/临时 `INTELLECT_HOME`，不写真实 `~/.intellect`、不访问公网、不启动/停止真实系统服务。
- 真实多进程 E2E（H-01）与 loopback OAuth E2E（H-02）在隔离 `/tmp` 环境运行，证据归档 `tests/e2e-tests/results/hermes-ref-hardening/`；报告明确区分“真实进程/真实 HTTP 协议”与“仅替换的步骤（如 update 的 git/pip 或浏览器 UI）”。
- R-07 浏览器回归可复用 `results/hermes-ref-residuals/browser-e2e/` 的 75 消息 fixture/脚本（改动 UID 方案后需重跑断言）。
- 测试 runner 会改写 `test_durations.json`，每轮结束还原；`packaging/` 原有未跟踪文件保持不动。

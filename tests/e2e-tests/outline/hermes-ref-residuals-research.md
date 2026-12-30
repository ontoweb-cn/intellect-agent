# hermes-ref-residuals 调研笔记

> 日期：2026-12-30；模块：hermes-ref-residuals（R-02–R-08 已实现项的残留/后续）
> 基线：intellect-agent main `b346fc9`（2026-12-14）上的未提交工作区（含 R-01–R-08 批次改动）
> 关联：`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md`、`tests/e2e-tests/reports/REPORT-hermes-ref-batch-2026-12-30.md`、`tests/e2e-tests/spec/hermes-ref-batch-spec.md` §4、`docs/hermes-ref-batch-manual.md`

## 1. 范围与输入

本批不是新增 R 项，而是关闭 R-02–R-08 上一轮报告 §4/§5 登记的**残留/后续（非阻塞）**：

| 项 | 上一轮残留 | 本批目标 |
|---|---|---|
| R-02 | `.client.json`/`.meta.json` 未按 URL 绑定；`intellect_cli/mcp_config.py` 的 `auth: oauth` 写配置时点与 `_oauth_tokens_present` 仍用未绑定 storage | client/meta 资源绑定；mcp add/login 用绑定 storage 与 token 校验后再持久化 `auth: oauth` |
| R-04 | attempt 写失败 best-effort；无 blocked 分支独立集成测试 | 写失败 fail-closed（不启动 handler）；补 blocked/probe/guardrail 不写 attempt 的集成测试 |
| R-05 | `intellect cron create/edit --jitter-seconds` 未加 | CLI 参数透传、展示与测试 |
| R-06 | CLI/`intellect update` 未接 control socket drain 动词；in-gateway cron ticker 未暂停 | `intellect gateway drain`/`drain-cancel`、status 展示、update 临时 drain+清理、cron ticker drain 期间暂停 |
| R-07 | WebUI 消息窗口仍用 `msg_before`/`msg_limit` 数字索引；`read_importable_agent_session_rows*` 仍 limit 候选截断 | WebUI 消息 `message_uid` + `msg_before_uid` 游标与前端消费；importable rows 循环分页不截断 |
| R-08 | 快照每轮一次不覆盖每 API；第三方 outcome summary 依赖 `_last_summary_text`；feasibility 异常未上报 | 每 API 调用快照；公开 summary 获取契约；feasibility 异常进入 outcome |
| R-03 | 仅极端并发 `scope_version` 优化（条件触发，非任务） | 不改变行为；本批记录为设计边界/后续观察项 |

## 2. 代码地图（基线）

| 区域 | 文件/入口 | 现状关键点 |
|---|---|---|
| R-02 token storage | `tools/mcp_oauth.py` `intellectTokenStorage`（约 279 行起）、`_maybe_preregister_client`（约 880 行） | token JSON 已写/校验 `intellect_resource`；`.client.json`（`get_client_info`/`set_client_info`）与 `.meta.json`（`load_oauth_metadata`/`save_oauth_metadata`）未绑定；模型会忽略额外字段，需 raw dict 读 resource |
| R-02 CLI | `intellect_cli/mcp_config.py` `_oauth_tokens_present`（约 251 行）、`cmd_mcp_add`（约 280 行）、`cmd_mcp_login`（约 650 行） | `_oauth_tokens_present(name)` 未传 URL；`cmd_mcp_add` 在 provider 构建后即写 `auth: oauth`，probe 失败“仍保存”或 false-success 时可能持久化未授权状态 |
| R-04 | `agent/tool_attempts.py`、`agent/tool_executor.py`（并发 `_run_tool` 约 379 行、顺序约 818 行） | `start_tool_attempt` 写失败返回 None 并 warning，调用方继续执行 handler；`_execution_blocked`（plugin/guardrail/Tool Search probe）分支不写 attempt（缺独立测试） |
| R-05 | `intellect_cli/cron.py`、`intellect_cli/main.py` cron parser（约 12556 行）、`tools/cronjob_tools.py`、`cron/jobs.py` | cronjob 工具/API 已支持 `jitter_seconds`；CLI parser/透传/输出未加 |
| R-06 | `gateway/drain_control.py`、`gateway/control_socket.py`、`gateway/run.py`（`_run_drain_control_watcher`、`_start_cron_ticker`、`start_control_socket`）、`gateway/supervisor.py`、`intellect_cli/gateway.py`、`intellect_cli/main.py`（gateway parser、`_cmd_update_impl`） | marker + control socket 动词 + runner/supervisor 已完成；CLI 无 drain 命令，status 未展示外部 drain，update 未接外部 drain，cron ticker 仍照常 tick |
| R-07 WebUI messages | `intellect_state.py` `get_messages_page`、`webui/api/models.py::_state_messages_via_session_db`/`merge_session_messages_append_only`、`webui/api/routes.py` `/api/session`（约 6060–6320）、`webui/static/sessions.js` `_loadOlderMessages`（约 1527）、`webui/static/ui.js` `#loadOlderIndicator` | SessionDB 已有 `message_uid`/keyset；WebUI 路由仍先全量合并再按数字 `msg_before`/`msg_limit` 切片，响应无 UID；前端主路径按累计 `msg_limit` 重取，回退用数字 `msg_before` |
| R-07 importable rows | `webui/api/agent_sessions.py::read_importable_agent_session_rows`（约 379）、`read_importable_agent_session_rows_for_profile`（约 539）、调用方 `webui/api/models.py:3076`、`webui/api/gateway_watcher.py:54` | 用 `candidate_limit=max(limit*8, limit)` 取候选后投影/过滤，可见行不足时被截断；SessionDB 已有 `list_sessions_page` keyset |
| R-08 | `agent/context_engine.py`（TurnSnapshot/CompactionOutcome/build/notify）、`agent/conversation_loop.py`（约 490 现有 snapshot 调用）、`agent/conversation_compression.py`（`check_compression_model_feasibility` 约 187、`compress_context` 约 420）、`agent/context_compressor.py` | snapshot 每轮 preflight 后仅一次；`compress_context` 从 `_last_summary_text` 取摘要；可行性检查非 ValueError 异常被吞，无 outcome 字段 |

## 3. 关键环境与隔离口径

- 仓库：`/Users/simon/workspace/intellect-agent`；`.venv` Python 3.12；Node v24.12.0；Chrome 位于 `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`（可用于 R-07 WebUI 浏览器验收）。
- 测试一律 `scripts/run_tests.sh <paths> -- -q`；测试隔离 `tmp_path` / 临时 `INTELLECT_HOME`，不写真实 `~/.intellect`；测试 runner 会改写 `test_durations.json`，最终需还原。
- 工作区已有 R-01–R-08 等大量未提交改动；本批只做增量，不 git commit/reset/checkout/stash 掉既有改动。
- 真实浏览器验收针对 R-07 WebUI 消息加载：使用隔离 `/tmp` state dir + 合成会话（>30 条消息），不读真实用户数据；后端/CLI/gateway 项按既有约定用离线单测/集成测试作为证据（R6 注记）。
- R-03 并发优化为条件项（合并型 provider 竞争才需要 `CommittedScopeVersions`）；本批保持现状并在报告限制注记说明，不混入行为改动。

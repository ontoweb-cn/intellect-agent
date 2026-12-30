# hermes-ref-batch 调研笔记（R-01..R-08）

> 日期：2026-12-30；基线：intellect-agent main `b346fc9`（v0.7.4，2026-12-14）
> 上游参考：`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md`、`2026-12-30-r01-tool-approval-policy-design.md`
> 范围：R-02、R-03、R-04、R-05、R-06、R-07、R-08 的实现与验证，R-01 仅设计

## 1. 环境与测试口径

- 仓库根：`/Users/simon/workspace/intellect-agent`；虚拟环境 `.venv`（Python 3.12）。
- 测试入口：`scripts/run_tests.sh <path> -- <pytest args>`；测试夹具使用 `tmp_path` / 临时 `INTELLECT_HOME`，离线，不得写真实 `~/.intellect`。
- 本批是 **Python 后端 / CLI / gateway 协议**改动，没有可供浏览器自动化的独立页面。按九步技能 R6 记录：以真实代码路径的单元/集成测试作为验收证据；不做 UI 截图，不伪造页面验收。
- 不执行真实 `intellect update`、真实 MCP OAuth 授权、真实外部服务调用；需要网络/密钥的路径用本地 mock / 临时目录覆盖。

## 2. 模块与代码地图

| 编号 | 功能 | 主要落点 | 数据/接口 | 现有测试 |
|---|---|---|---|---|
| R-01 | 工具级审批（仅设计） | `tools/approval.py`、`model_tools.py`、`agent/tool_executor.py`、`agent/agent_runtime_helpers.py` | `approvals` 配置、工具 dispatch | 设计稿 §8 计划；本次不写实现 |
| R-02 | MCP OAuth server URL 绑定 | `tools/mcp_oauth.py`（`intellectTokenStorage`、`build_oauth_auth`）、`tools/mcp_oauth_manager.py`（`_build_provider`） | `INTELLECT_HOME/mcp-tokens/<name>.json` 增加 resource 字段 | `tests/tools/test_mcp_oauth*`（新增 resource binding） |
| R-03 | memory 写入去重/版本 | `tools/memory_tool.py`（`MemoryStore.add`/`apply_batch`）、`agent/tool_executor.py` 与 `agent/agent_runtime_helpers.py` 的 memory bridge | `on_memory_write` metadata 增加 `scope_version`；`unchanged` 标记 | `tests/agent/test_memory_provider.py`、新增 bridge 测试 |
| R-04 | 工具执行尝试与重试安全 | `state/schema.py`、`intellect_state.py`、`agent/tool_attempts.py`、`agent/tool_executor.py`、`agent/agent_runtime_helpers.py`、`gateway/agent_runner.py` | `tool_attempts` 表；resume system note | 新增 `tests/agent/test_tool_attempts.py` |
| R-05 | cron jitter/spread | `cron/jobs.py`、`cron/scheduler.py`、`tools/cronjob_tools.py`（必要时 `cron/jobs_time.py`/`cron/occurrences.py`） | job 字段 `jitter_seconds`（0..3600） | 新增 `tests/cron/test_cron_jitter.py` |
| R-06 | control socket drain/status | `gateway/control_socket.py`、新增 `gateway/drain_control.py`、`gateway/run.py`／`gateway/supervisor.py` 接线 | control socket JSON 动词；drain marker/状态 | 新增 `tests/gateway/test_control_socket_drain.py` |
| R-07 | session 游标分页与消息稳定身份 | `intellect_state.py`、`plugins/platforms/api_server/adapter.py`（必要时 webui 会话读取面） | `message_uid`、`cursor`/`next_cursor`、`has_more` | 新增/扩展 API 与 SessionDB 测试 |
| R-08 | context engine 快照/压缩结果契约 | `agent/context_engine.py`，`agent/context_compressor.py`/`conversation_loop.py`/`conversation_compression.py` 接线 | 新增只读快照/结果类型与可选 no-op 钩子 | 新增 `tests/agent/test_context_engine_contract.py` |

## 3. 每项调研结论（开工时）

### R-02
- `intellectTokenStorage(server_name)` 仅按 server name 定位 `mcp-tokens/<name>.json`；`get_tokens` 不校验 server URL，`set_tokens` 只写 SDK token + `expires_at`。
- MCP server 的 `_ProviderEntry.server_url` 已用于内存 provider 缓存失效，但持久 token 文件没有绑定；同名 server 改 URL 会复用旧 token。
- 方案：token JSON 记录规范化 server URL；读取不匹配→None（不删文件）；旧文件首次读取就地 adopt；所有构造 storage 的路径传 URL；无 URL 的旧调用保持原行为。

### R-03
- `MemoryStore.add` 重复项返回 `success=True`（`Entry already exists`），但没有 `unchanged` 标记；batch 的重复 add 目前整体失败。
- memory bridge 在 `agent/tool_executor.py`（顺序）和 `agent/agent_runtime_helpers.py`（并发）各有一处：顺序批路径按 `success` 给所有 add/replace 通知，单路径不检查 success；并发单路径也不检查 success。
- 方案：add/batch 产 unchanged；新增 `committed_version(target)`；bridge 只对成功且改变的 add/replace 通知，metadata 增加目标 scope_version，保持原 metadata 字段和 provider 签名。

### R-04
- `gateway/session.py` 有 `resume_pending`，`gateway/agent_runner.py` 生成恢复 system note；SessionDB 没有 per-call dispatch attempt，工具失败/中断/重启后无法判断某个 handler 是否已开始。
- 方案：`tool_attempts` 表（attempt_id/session_id/tool_call_id/tool_name/status/outcome/started_at/finished_at/notified_at）；dispatch 前后记录；查询未完成 attempt；恢复 note 一次性提示“结果未知，先检查再重试”；不记录被 hook/guardrail/参数校验拦截的调用。
- 已知限制：无持久化会话（`_session_db` 为空）时无 attempt，保持旧行为并记录降级说明。

### R-05
- `cron/jobs.py` 无 jitter 字段；`scheduler.py` 按 due jobs 直接执行；已有 `catch_up`/grace 与 `wrap_response`。
- 方案：每 job 可选 `jitter_seconds`；确定性 offset 按 profile salt + job id + nominal slot 计算（late-only、跨重启稳定）；手动触发不延迟；不把 offset 后的运行判为 missed；无 jitter 时行为完全不变。

### R-06
- `gateway/control_socket.py` 目前仅 `identify`/`status` 两个 op；gateway 内部有 drain/restart/stop 流程。
- 方案：新增 `drain-request`/`drain-cancel`（幂等、可查询），marker 持久化、跨进程生效；drain 时拒绝新 turn，in-flight 继续；取消后恢复；status 增加 draining 字段；保持旧响应字段兼容。

### R-07
- SessionDB messages 有自增 row id，`get_messages` 已返回完整行；API server `/api/sessions` 用 limit/offset，`/api/sessions/{id}/messages` 全量返回；WebUI 消息窗口基于下标 `msg_before`/`msg_limit`，会话列表无分页参数。
- 方案/落地：SessionDB 消息 `message_uid` 绑定稳定 row id，支持 `limit` + 游标（after id）；API server session 列表与消息接口支持 `cursor`/`next_cursor`/`has_more`；WebUI `/api/sessions` 新增可选 `limit`/`cursor`，在 scoped/dedupe 后的稳定排序键上翻页，默认全量不变。

### R-08
- `agent/context_engine.py` 已有 `should_compress`/`compress`/`get_status` 等；暂无 turn 快照/压缩结果回调；压缩入口在 `conversation_loop.py`/`context_compressor.py`/`conversation_compression.py`。
- 方案：新增只读快照/结果 dataclass 与默认 no-op 钩子；在 turn 开始/API 调用前与压缩完成/失败处调用；钩子异常只记日志，不影响主流程；不改变 prompt/压缩内容。

## 4. 当前状态与风险登记

- 各功能由独立写入边界并行实施；共享文件（`agent/tool_executor.py`、`intellect_state.py`）按依赖顺序串行合并。
- 需在每个 PR/批次验证：旧测试无回归、无新增 `~/.intellect` 写入、离线可跑、存量配置/旧 token 文件/旧会话兼容。
- 详见实施后的 `spec/hermes-ref-batch-spec.md` 与 `reports/REPORT-hermes-ref-batch-2026-12-30.md`。

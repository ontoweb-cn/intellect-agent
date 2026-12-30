# Hermes 参考批次（hermes-ref-batch）用户手册

> 日期：2026-12-30。覆盖 R-02、R-03、R-04、R-05、R-06、R-07、R-08；R-01 为设计稿（见 `docs/plans/2026-12-30-r01-tool-approval-policy-design.md`），本手册不描述为已生效行为。
>
> **后续批次更新（hermes-ref-residuals）**：本手册原有若干“本轮范围/限制”已由 `docs/hermes-ref-residuals-manual.md` 补齐——R-02 client/meta URL 绑定与 `mcp add/login` token 校验；R-04 attempt 写失败 fail-closed 与 blocked 分支测试；R-05 `intellect cron create/edit --jitter-seconds`；R-06 `gateway drain`/`drain-cancel`/status/update 接线与 cron ticker 暂停；R-07 WebUI `message_uid`/`msg_before_uid` 与 importable rows 循环分页；R-08 每 API 快照、`get_last_compaction_summary()` 与 `feasibility_error`。若正文与本注冲突，以后续批次手册与报告为准（`tests/e2e-tests/reports/REPORT-hermes-ref-residuals-2026-12-30.md`）。
>
> **后续评审修复（code-review-fixes，2026-12-30）**：本手册中“OAuth 旧无绑定文件首次读取 adopt”“R-04 工具返回即标记完成”“Cron jitter 任意槽位延迟”“R-08 仅 feasibility_error 影响 success”“API 游标不绑定 scope/session”等表述已被修复替代；P1/P2 与多数 P3 的修复、迁移提示与保留项见 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md) 与 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)。若正文与本注冲突，以后者为准。

## 1. R-02 MCP OAuth 令牌与服务器 URL 绑定

**入口**：`intellect mcp login <server_name>` / 运行时 MCP OAuth 初始化（`tools/mcp_oauth.py`、`tools/mcp_oauth_manager.py`）。没有新增命令。

**行为**

- 当 MCP server 的 OAuth 令牌被保存时，令牌文件（`<INTELLECT_HOME>/mcp-tokens/<server_name>.json`）同时记录该令牌对应的 server URL。
- 再次读取时，若当前配置的 server URL 与令牌记录不一致，视为没有可用令牌：需要重新执行 OAuth 登录；旧文件保留不删，不会把旧令牌发往新 URL。
- 旧版本留下的、没有 URL 标记的令牌文件**不再自动 adopt**：文件保留但视为无凭据，需重新执行 `intellect mcp login`（见 code-review-fixes-manual §1/§2）；传了 `server_url` 的 bound storage 只接受严格匹配的绑定文件。
- 未传 server URL 的旧调用保持旧行为（仅按 server name），以兼容测试与旧代码路径。
- 同一 server 正常 URL 下行为不变；URL 仅做大小写、默认端口、尾斜杠与 fragment 的规范化比较。

**错误路径**：令牌损坏/过期仍按原逻辑返回无令牌；URL 不匹配会记录 warning 并返回无令牌；adopt 写入失败只告警，已读出的旧令牌仍可使用本次。后续批次已将 `.client.json`/`.meta.json` 同样绑定 URL，并让 `mcp login`/`mcp add --auth oauth` 以匹配 token 作为成功/保存条件（详见 `docs/hermes-ref-residuals-manual.md` §1）。

## 2. R-03 记忆写入去重与版本

**入口**：`memory` 工具（`action=add/replace/remove` 或 `operations` 批量）。外部 memory provider 通过 `on_memory_write` 接收通知。

**行为**

- 重复 add（内容已存在）视为成功但不改变内容：单操作结果带 `unchanged=true`；批量中重复 add 不再让整批失败，结果项带 `unchanged=true`，顶层带 `unchanged_operations`（1-based 索引）。
- memory provider 只在写入**成功且确实改变内容**的 add/replace 后收到通知；重复 add、被拒绝/失败的操作、batch 中 unchanged 的 op 都不通知。
- 每次通知的 `metadata` 保留原有 `task_id`/`tool_call_id` 等字段，并增加目标（`memory` 或 `user`）的 `scope_version`：对已提交条目内容计算的稳定哈希（sha256 前 16 位）。相同内容跨进程同版本，不同内容版本不同。
- provider 回调签名不变；失败仅记录 debug 日志。
- 同内容 `replace` 也视为 unchanged：返回 `unchanged=true`，batch 记入 `unchanged_operations`，不落盘、不通知 provider（见 code-review-fixes-manual §4）。

## 3. R-04 工具执行尝试与重试安全

**入口**：agent 工具循环（顺序与并发路径）；gateway 恢复提示（`gateway/agent_runner.py`）。

**行为**

- 工具 handler 真正开始前，若会话有持久化，写入一条 attempt 记录（`tool_attempts` 表：session、tool call id、tool name、时间、attempt id）。
- 工具返回后先标记 finished（`result_committed_at` 为空），等工具结果消息成功 flush 到 state.db 后才提交为已落库；被 provider hook、guardrail、Tool Search 参数校验拦截而**未执行**的调用不记录；未启动即被取消的并发调用标 `not_started`（见 code-review-fixes-manual §5）。
- 进程崩溃/被中断后，仍处于 started 的 attempt 表示“工具可能已执行，结果未知”。gateway 的 resume system note 会一次性加入提示：指出可能已开始的工具，并提醒“先检查它改了什么，再决定是否重复操作”；提示后标记已告知，避免每次重复。
- 无持久化会话（`_session_db` 为空）保持旧工具执行行为；**有持久化但 attempt 写入失败时不再执行 handler**（fail-closed，返回“工具未启动”结果；后续批次 `hermes-ref-residuals` 补齐，见新手册 §2）。
- 本功能不自动重新执行任何工具。

**错误路径**：有持久化会话时 attempt 写失败为 fail-closed（handler 不启动）；无持久化会话降级为不记录并正常执行；finish/查询失败仅记录 warning；已完成的 attempt 重复完成是幂等 no-op；resume 提示中没有未完成 attempt 时原提示文本不变。

## 4. R-05 Cron 每任务 jitter 与确定性槽位分散

**入口**：cronjob 工具 schema、`cron/jobs.py` 的 `create_job`/`update_job` 与 job 字段。新字段 `jitter_seconds`（0–3600，默认 0；0/未设置不延迟）。后续批次已增加 `intellect cron create/edit --jitter-seconds`（见 `docs/hermes-ref-residuals-manual.md` §3）。

**行为**

- 带 jitter 的定时 job 在名义触发时刻后，等待由 profile 盐、job id、名义 slot 共同决定的**确定性**偏移（≤ jitter_seconds）再启动。同一时刻到期的任务因此分散启动，跨重启结果一致。
- 偏移是 late-only，不提前触发，并受该 slot 到下一 occurrence 的确定性 interval 安全约束；间隔 ≤60s 的 cron（如 `* * * * *`）不延迟，避免跳过后续槽位；手动运行（不经过 due-scan）不延迟；不带 jitter 的 job 行为与原先完全一致（见 code-review-fixes-manual §6）。
- 偏移期间 job 仍属该 nominal slot，不被当作 missed；catch-up/grace 判断针对实际分散后的启动时刻。
- 字段校验：整数，0..3600；非法输入由创建/编辑路径拒绝或归一化（以实现测试为准）。

**错误路径**：jitter 配置非法时按既有参数校验风格报错；无 jitter 时现有 catch_up、grace、并发行为不变。

## 5. R-06 Gateway control socket 的 drain/status 动词

**入口**：本地 Unix control socket（`gateway.control.sock`，协议 v1；`gateway/control_socket.py`）。新增 JSON 动词 `drain-request`、`drain-cancel`；`status` 增加 drain 状态字段（JSON 增量，旧字段不变）。后续批次增加 CLI `intellect gateway drain`/`drain-cancel`、`gateway status` 外部 drain 展示、`intellect update` 临时 drain+清理、cron ticker drain 期间暂停（见 `docs/hermes-ref-residuals-manual.md` §4）。

**行为**

- `drain-request`：进入外部 drain 状态并持久化 marker（跨进程/重启有效），拒绝启动新 turn/新消息；已在执行的 turn 不被打断，继续完成。可重复调用（幂等，重复请求刷新 TTL 并返回 `already_draining`）。
- `drain-cancel`：清除 marker、退出 drain，重新接受新工作；可重复调用。
- 查询：`status` 响应新增 `draining`、`drain_requested` 与 `drain` 子对象；旧字段（含 `runtime_status`）保留，旧客户端可忽略新增字段。
- drain 不是停止/重启：gateway 进程保持运行；marker 具有过期/上界保护，不会永久锁死。

**错误路径**：参数缺失/未知 op 返回错误 JSON；marker 写失败返回明确错误；过期 marker 视为不存在。

## 6. R-07 Session 游标分页与消息稳定身份

**入口**：`plugins/platforms/api_server` 的 session API（`GET /api/sessions`、`GET /api/sessions/{session_id}/messages`）与 WebUI `GET /api/sessions`、`GET /api/session`、`read_importable_agent_session_rows*`。WebUI 现有 `msg_before`/`msg_limit` 保持兼容；后续批次新增消息 `message_uid`/`msg_before_uid` 游标与前端消费、importable rows 循环分页（见 `docs/hermes-ref-residuals-manual.md` §5）；WebUI 会话列表默认分页/i18n 见 `docs/webui-session-pagination-manual.md`。

**行为**

- 消息响应增加稳定的 `message_uid`（以消息持久化的 row id 为身份；Intellect 以压缩链而非原地重写保留消息，row id 在会话内稳定）。
- 消息历史接口支持 `limit`、`cursor`（或整数 `after_id`）分页：返回按稳定 `id` 顺序排列的窗口、`has_more`、`next_cursor`；不传分页参数时仍返回全部消息，兼容旧调用。
- 会话列表接口支持 `cursor` 分页（增量字段 `next_cursor`/`has_more`），原有 `limit`/`offset` 继续可用（`cursor` 不可与非零 `offset` 同用）；游标基于稳定排序键 `(effective_last_active, started_at, id)`（未按 last_active 排序时为 `(started_at, id)`），翻页不重复/不遗漏。
- 游标为不透明字符串；非法/损坏游标返回 400，不默默从头返回。
- WebUI `GET /api/sessions` 新增可选 `limit`（1..500）与 `cursor`：默认（不带两者）仍返回全量；带分页时按 **`(pinned, last_message_timestamp, session_id)`** 的稳定降序键翻页（旧置顶会话首屏可见），响应含 `limit`、`has_more`、`next_cursor`。原有 profile 过滤、messaging dedupe、CLI cap 在分页前生效，`next_cursor` 基于过滤后的最终列表。API server 游标绑定过滤/排序 scope 与消息 session（跨 scope/session 或旧无绑定游标返回 400）；`limit=0` 返回空页（见 code-review-fixes-manual §7）。

**错误路径**：不存在的 session 仍返回 404；数据库不可用返回 503；参数非法返回 400；无更多数据时 `next_cursor=null`。

## 7. R-08 Context engine turn 快照与压缩结果契约

**入口**：`agent/context_engine.py` 的 `ContextEngine` 子类（内置压缩器/第三方 context engine 插件）。新增可选钩子（默认 no-op）与只读数据类型。

**行为**

- 每个 API 调用前（首调用 `phase="turn_start"`，工具循环后续调用 `phase="api_call"`，带 `api_call_number`），宿主将只读摘要（turn 序号、session id、当前消息/上下文 token 摘要等，不含密钥或完整 prompt 原文）交给引擎的 `on_turn_snapshot(TurnSnapshot)`；后续批次 `hermes-ref-residuals` 已由“每轮一次”扩展为“每 API 调用一次”。
- 压缩完成（成功或失败）后，宿主将结果交给 `on_compaction_outcome`：是否执行、触发来源、压缩前后 token 数、摘要/失败原因、`feasibility_error` 等。`success` 同时要求 `not aborted`、无 `failure_reason`、无 `feasibility_error`、`not fallback_used`；snapshot 在被 guard 拒绝时不发送；tool id/name 与 focus_topic 均脱敏；成功/abort 路径在调用 outcome hook 前释放压缩锁（见 code-review-fixes-manual §8）。
- 内置 `ContextCompressor`（未覆写钩子）没有任何行为变化；第三方/自定义 engine 的钩子抛异常仅记录日志，不影响 turn/压缩主流程。
- 不改写模型上下文、不改变压缩策略、不破坏 prompt cache（快照/结果只是观察）。

**错误路径**：引擎没有对应方法/方法为旧签名时安全跳过；钩子异常被吞并记录。

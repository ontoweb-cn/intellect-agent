# code-review-fixes Spec（评审意见修复方案与矩阵）

> 日期：2026-12-30
> 来源：[REVIEW-code-quality-security-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-code-quality-security-2026-12-30.md)
> 结果报告：[REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)
> 用户手册：[code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md)
> 范围：P1（5/5）、P2（16/16）全部修复；P3 共 31 个主题项：24 项修复、3 项部分修复、4 项保留决策（见 §3/§4）。

## 1. 总体方案与设计原则

1. **安全优先、失败安全（fail-safe）**：OAuth 绑定/回调、drain marker、工具 attempt、压缩锁等安全相关状态在损坏/异常/并发下倾向“保持拒绝/保守未知”，不再静默放行。
2. **不掩盖问题**：移除/修正超出实际覆盖的验收与文档声明（loopback 真实回调/iss、guard 不发快照、校验失败不记录、R-06 E2E 全链路等）。
3. **兼容性显式化**：影响既有用户/客户端的迁移点写入手册 §1（OAuth 旧凭据重授权、API 游标重新分页、旧 sidecar UID 替换、attempt 两阶段）；内部旧调用尽量保留缺省兼容。
4. **并发/所有权用锁+条件操作闭环**：drain marker 跨进程锁 + runner 锁/代际，update drain 条件创建/条件删除；R-04 pending commit 线程安全；MemoryStore state RLock。
5. **不改变既有核心不变量**：prompt-cache 不变量、默认 ContextEngine 零构造成本、工具执行 fail-closed 语义、控制 socket 旧协议兼容、WebUI 访问控制/过滤/计数、cron 无 jitter 行为等均保持。

## 2. P1/P2 修复矩阵

| ID | 问题 | 修复方案（关键文件） | 回归测试 | 状态 |
|---|---|---|---|---|
| P1-1 | OAuth 旧无绑定凭据自动绑定新 URL | bound storage 严格校验 `intellect_resource`，旧无绑定文件保留但拒绝使用/adopt；`has_cached_tokens` 严格；`_oauth_tokens_present` fail-closed、auth 归一化（`tools/mcp_oauth.py`、`intellect_cli/mcp_config.py`、`intellect_cli/mcp_catalog.py`） | test_mcp_oauth_resource_binding / client_meta / integration / test_mcp_config / test_mcp_catalog（含 legacy+URL 变更） | 已修复 |
| P1-2 | 回调/paste 丢 `iss`；loopback 掩盖 | 回调/paste 解析并回传 `iss`；仅 `/callback`、HTML 转义、循环处理、区分 bind error；harness 使用生产 `_wait_for_callback`/`_make_callback_handler` 与独立回调端口，仅程序化 browser 替代点击；补缺失 iss 负向用例；更新 README/log/transcript（`tools/mcp_oauth.py`、`tests/tools/_loopback_oauth_harness.py`、`test_mcp_oauth_loopback_e2e.py`） | 5 loopback tests + 独立验收脚本 + MCP 707 tests | 已修复 |
| P1-3 | 队列/中断/steer 续跑绕过 external drain | `agent_runner.py` 在 pending/interrupt/steer 统一 choke point 拦截 external 与正常 draining，并清理该 session pending/queue overflow；补多路径测试 | tests/gateway/test_pending_drain_no_recursion.py、test_pending_drain_race.py、test_drain_runner_fixes.py | 已修复 |
| P1-4 | Cron 每分钟 jitter 静默丢槽位 | 以 slot 推导确定性 interval/grace，offset 受 `interval-61` 与 `grace-60` 双重约束，超短周期 offset=0；stale grace 用 slot 推导值；多槽位仿真测试（`cron/occurrences.py`、`cron/jobs.py`） | tests/cron/test_cron_jitter.py（`* * * * *` 10 槽全触发、`*/2`、`*/5`、daily、irregular 等 45 tests） | 已修复 |
| P1-5 | 旧导入会话刷新被 `message_uid` 破坏 | 比较规范化剔除 `message_uid`；prefix/tool enrichment/import refresh 兼容旧 sidecar（`webui/api/routes.py`） | tests/webui/test_import_refresh_uid_compat.py + session cursor 测试 | 已修复 |
| P2-1 | Kanban dispatcher / `/kanban` 绕过 drain | dispatcher drain gate 跳过 auto-decompose/dispatch（保留 zombie reaper）；`/kanban` 写/派发命令拒绝、只读保留（handler 内闸门覆盖 busy 绕过）；补测试；运行中 worker 跟踪保留为边界 | tests/gateway/test_kanban_drain.py（57 tests） | 已修复（运行中 worker 未等待，见 §4） |
| P2-2 | marker 读取/过期不健壮、status fail-open | 读取永不抛异常，损坏/非 UTF-8/超大/symlink/OSError fail-safe active + `marker_error`；未来时间钳制；`drain_requested`/control status/cron gate 异常倾向保持 drain；无条件覆盖/取消可清理损坏；CLI status 容错（`gateway/drain_control.py`、`control_socket.py`、`run.py`、`intellect_cli/gateway.py`） | tests/gateway/test_drain_marker_hardening.py（25）+ test_control_socket_hardening.py + test_gateway_drain_cli.py | 已修复 |
| P2-3 | marker 写入跟随 symlink/权限不严 | 专用原子写：拒绝 symlink/非普通路径、mkstemp 0600、目录 0700、fsync/replace、不保留旧宽权限；读取 O_NOFOLLOW（`gateway/drain_control.py`） | test_drain_marker_hardening.py（symlink/权限/残留） | 已修复 |
| P2-4 | stale 清理 TOCTOU + watcher 旧快照覆盖 | marker 跨进程锁 + stale 清理锁内重读校验；runner RLock + generation，watcher 通过 `_reconcile_external_drain_from_marker` 锁内重读，on_change 同 reconciler（`drain_control.py`、`infrastructure_handlers.py`、`run.py`） | test_drain_runner_fixes.py、test_control_socket_drain.py（锁/交错） | 已修复（外部的非协作写入仍不受锁约束，见 §4） |
| P2-5 | update drain 所有权检查—操作非原子 | 条件创建 `only_if_inactive`；条件删除 `expected_requested_at/expected_owner_pid`；`removed/superseded` 语义；begin 不预检直接条件创建；end/异常只条件清理；旧 gateway 回退 marker 条件 API；gateway_mode 排除当前 home 后仍 drain 其他 profile（`intellect_cli/gateway.py`、`main.py`、core API） | test_gateway_drain_cli.py（63 tests，含用户抢占、异常、双 updater、旧 socket fallback、gateway_mode） | 已修复 |
| P2-6 | 后台超时仅取消 asyncio 包装 | 保存可中断 agent/cancel_event/线程 handle；超时调用 `agent.interrupt(reason)`、有界等待（2s）、尽力通知、保留可见跟踪直到线程结束；drain 等待纳入 lingering handles（`gateway/agent_runner.py`、`infrastructure_handlers.py`） | test_drain_runner_fixes.py、test_background_work_drain.py | 已修复（同步线程不可强杀边界保留） |
| P2-7 | catalog 临时 `auth: oauth` 落盘 | 探针使用内存 `server_cfg`，不再先写 config；finally 一次原子写最终一致状态；保留 tool selection/失败保存语义；补探针期间磁盘断言/单写/异常测试（`intellect_cli/mcp_catalog.py`） | test_mcp_catalog.py（47 tests） | 已修复 |
| P2-8 | mcp login marker 不复核 URL/headers；URL 凭据 | 守卫拒绝 userinfo/敏感 query 凭据；`_ensure_oauth_auth_marker(name, expected_url)` 写入前复核 URL/headers/auth；URL 日志/提示脱敏（`intellect_cli/mcp_config.py`、`tools/mcp_oauth.py`） | test_mcp_config.py（82 tests，含并发修改/脱敏） | 已修复 |
| P2-9 | 多 OAuth provider 共享 `_oauth_port`（既有） | `_bind_provider_handlers(port)` 以 partial 绑定每 provider 的 redirect/callback；`build_oauth_auth` 与 manager 均使用；旧全局仅 legacy/测试 | test_mcp_oauth_manager / test_mcp_oauth / loopback 多 provider | 已修复 |
| P2-10 | R-03 同内容 replace 仍通知 provider | `replace`/`_simulate_replace` 检测 no-op → `unchanged=True`；batch 记录 unchanged；不通知 provider；补单/批测试（`tools/memory_tool.py`） | test_memory_tool.py、test_memory_write_bridge.py | 已修复 |
| P2-11 | `tool_attempts` 无清理/级联 | schema v27 新增 `result_committed_at`（迁列/回填）；delete/clear/prune 清理 attempts；`prune_tool_attempts` 保留策略；prune_sessions 调用（`state/schema.py`、`intellect_state.py`） | tests/state/test_tool_attempts_state_db.py（15） | 已修复 |
| P2-12 | attempt 在结果落库前标 finished | 两阶段：finished + `result_committed_at=NULL` → pending store → flush 成功后 `commit_pending_tool_attempts`；恢复查询含 finished-uncommitted；注意 note；commit 失败保留重试（`agent/tool_attempts.py`、`agent/tool_executor.py`、`model_tools.py`、`run_agent.py`） | test_tool_attempts（27）、test_tool_attempt_fail_closed（30）、test_tool_attempt_direct_calls（10）、test_restart_resume_pending（66） | 已修复 |
| P2-13 | `message_uid` 破坏消息合并/reorder | 合并相等判断剥离 UID；仅按 timestamp 稳定排序，cli 优先；fork 继承一致（`webui/api/routes.py`） | test_session_message_merge_review.py、session cursor tests | 已修复 |
| P2-14 | importable 前缀闭合漏 `cli_close` | `_normalized_end_reason`/`_CONTINUATION_END_REASONS` 同时覆盖 compression/cli_close；缺失父仅续链才开放；非续链父不阻塞；缓存 parent lookup；legacy parent lookup 补列（`webui/api/agent_sessions.py`） | test_importable_session_prefix_closure.py、importable pagination tests | 已修复 |
| P2-15 | 置顶会话不再保证首屏 | 游标键 `(pinned, timestamp, sid)`；encode/decode 含 pinned（旧游标缺省 False）；dedupe/cap 后统一重排；补 pinned >1 页与同时间戳分页测试（`webui/api/routes.py`） | test_sessions_cursor_pagination.py + 新增 pinned 测试 | 已修复 |
| P2-16 | snapshot 在 pre-request guard 前发出 | 循环层先调用共享 `_check_pre_request_guards`（stale giveup/interrupt），异常走原错误路径；helpers 保留纵深检查；guard 拒绝零 snapshot/零 attempt 递增；补 stale/interrupt/fallback 测试（`agent/conversation_loop.py`、`agent/chat_completion_helpers.py`） | test_context_engine_contract.py（65 tests） | 已修复（循环与 helper 间并发改写微小窗口见 §4） |

## 3. P3 处理矩阵（按评审 §5 主题）

| 评审 §5 项 | 处理 | 说明/测试 |
|---|---|---|
| Gateway: gateway_mode 跳过所有 gateway | 修复 | 排除当前 home/PID，其余仍条件 drain/清理 |
| Gateway: CLI ok=true/draining=false 假成功 | 修复 | 成功要求 ok && draining=True（JSON 同步） |
| Gateway: status marker 输出 ANSI 注入 | 修复 | principal/reason/时间/profile/error 清洗截断 |
| Gateway: control socket 加固 | 修复 | 总 deadline 2s、父目录 0700、拒绝 symlink socket、平台 UID peer 校验 |
| Gateway: E2E 驱动护栏 | 修复 | driver 隔离 home 硬防线；编排器白名单 env、PID start_time/cmdline 校验；重跑 E2E 通过 |
| Gateway: E2E 覆盖边界 | 保留/文档化 | R-06 多进程 E2E 覆盖 socket/CLI/marker/update helper；queued/kanban/background 由单测覆盖；无聊天平台/LLM 实跑 |
| OAuth: `_oauth_tokens_present` fail-open / auth 大小写 | 修复 | fail-closed + 归一化 |
| OAuth: 回调 XSS/任意 path/单请求/绑定误报 | 修复 | HTML 转义、仅 `/callback`、循环处理、`OAuthCallbackBindError` |
| OAuth: uninstall 不清理凭据 | 修复 | manager 安全清理 + 冲突/绑定保护 |
| OAuth: 文件名碰撞/破坏性 remove | 部分修复 | 删除侧冲突保护已加；token 文件名整体 hash 迁移保留为后续独立任务 |
| OAuth: URL 尾斜杠归一化 | 保留决策 | 明确记录 cosmetic 归一化；严格 path 区分需迁移方案 |
| OAuth: provider-mediated 假设 | 保留决策 | 当前无此类 manifest；维持既有行为 |
| OAuth: URL 日志/`intellect_resource` 泄露面 | 部分修复 | 日志/CLI 全量脱敏；绑定文件仍保存完整 URL（0600/0700 保护） |
| R-04: resume note 时机/仅 gateway/limit=20 | 部分修复 | 增加 finished-uncommitted 文案、截断 has_more/limit=21 查询、未展示行不标 notified；mark 时机与仅 gateway 路径保留（§4） |
| R-04: 校验失败写 attempt | 修复 | 畸形 `tool_call` bridge/未知工具不记录；`valid_tool_names` 保守例外记录 |
| R-04: 批次取消留 started | 修复 | 未启动 future 标 finished/not_started/committed |
| R-04: `_run_async` ContextVar 缺口 | 修复 | running-loop 临时线程 `contextvars.copy_context()` 命名包装传播 |
| R-08: fallback_used success | 修复 | success 增加 `not fallback_used` |
| R-08: 压缩锁/异常安全 | 修复 | 幂等锁 + 外层 finally；outcome hook 在锁外；engine 元数据安全读取 |
| R-08: 脱敏白名单遗漏 | 修复 | tool_call_id/names `_redacted_identifier`；focus_topic `_redacted_reason` |
| R-08: SDK/stream 内部重试计一次 | 保留设计 | 文档明确边界 |
| R-03: batch 原子性/`scope_version` 中间态 | 修复 | 文件备份回滚 + MemoryStore `_state_lock` |
| R-05: salt 首建竞态 | 修复 | 临时文件 fsync + 原子发布 + 空/损坏自愈 |
| R-07: messaging 去重重排 vs 游标 | 修复 | 游标键含 pinned/sid，dedupe/cap 后显式重排 |
| R-07: 伪造/超大游标 500 | 修复 | `_cursor_float` 捕获 OverflowError；after_id/limit 上界；adapter 400 |
| R-07: 游标未绑定 session/scope | 修复 | message 绑定 session；session 绑定 scope 指纹；页 API 400 |
| R-07: limit=0 契约 | 修复 | 空页 + has_more=False + next_cursor=None |
| R-07: 前端刷新循环护栏 | 修复 | generation/scope 检查 + seenCursors + 128 兜底 |
| R-07: msg_before_uid 400 死循环 | 修复 | 回退累计/数字 msg_before 一次；失败清空截断 + toast |
| R-07: sidecar 已有 UID 安全化/重复 | 修复 | 哈希化不安全 UID；确定性唯一后缀；≤128 |
| R-07: importable 非续链父过度抓页 | 修复 | 仅续链父阻塞闭合 + parent lookup 缓存 |

## 4. 保留项/边界与理由

1. **运行中的 kanban worker**：Popen 独立进程；drain 阻止新 dispatch/auto-decompose，不等待/强杀已运行 worker；跟踪/等待需独立任务。
2. **同步 `/background`、`/review` 线程**：Python 线程不可强杀；已实现 interrupt + 有界等待 + 通知 + handle 可见跟踪直到自然退出。
3. **R-04 resume note**：仍仅在 gateway `resume_pending` 路径构建时一次性标 notified；若恢复 turn 在模型看到前失败，提示不会重发；CLI/WebUI/ACP 未接线；>20 条仅提示“还有更多”。后续可拆 peek/mark 并在成功送达后确认。
4. **R-08 snapshot 预检竞态**：循环层预检后、helper 纵深检查前若被其他线程并发改写 stale streak/中断，仍可能多发 1 个 snapshot 后被 helper 拒绝；消除需改造 helper 接口回调。
5. **SDK/stream 内部重试**：计为一次 attempt，属既定边界。
6. **OAuth 保留决策**：URL 尾斜杠归一化、token 文件名 hash 迁移、provider-mediated catalog 假设、`intellect_resource` 保存完整 URL。
7. **跨进程锁边界**：drain 锁只约束协作进程；不遵守锁的恶意同用户进程在 re-read 与 unlink 间替换 marker 的微窗口理论上仍存在。
8. **R-04 极端路径**：尾部空响应回滚可能使 pending 在随后 flush 提交（工具已执行但 transcript 回滚）；commit 返回数不足时 pending 保守保留并重复 warning。
9. **E2E 覆盖**：R-06 多进程 E2E 未真实运行 `_cmd_update_impl`/git/pip/消息平台/kanban worker；R-02 loopback 受保护资源为最小 401/200 端点而非完整 MCP JSON-RPC；交互式 paste 由单测覆盖。

## 5. 验收口径

- 评审报告 P1/P2 条目均有对应回归测试且通过（见修复报告 §3）。
- 集成回归两批均 0 failed；静态检查通过；R-02 loopback、R-06 真实多进程 E2E 复跑通过。
- 旧行为兼容性由既有回归覆盖；迁移性变化在手册 §1 明示。
- 不提交 git；既有未提交改动与 `packaging/` 原有未跟踪文件不动；临时进程/端口/目录与测试 runner 副作用清理。

# 评审意见修复手册（code-review-fixes）

> 日期：2026-12-30
> 对应评审：[REVIEW-code-quality-security-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-code-quality-security-2026-12-30.md)
> 修复报告：[REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)
> 设计/修复矩阵：[code-review-fixes-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/code-review-fixes-spec.md)
> 范围：修复评审报告的全部 P1、P2 与大部分 P3；本手册与早期 `hermes-ref-*` 手册冲突处，以本手册为准。

## 1. 兼容性与迁移提示（先读）

- **OAuth 旧凭据**：由 `server_url` 构造的 bound storage 不再自动接管无 `intellect_resource` 的旧 token/client/meta 文件。旧文件原样保留，但视为无凭据，升级后需执行一次 `intellect mcp login <server>`（或重新 `mcp add --auth oauth`）重新授权。`server_url=None` 的旧内部调用行为不变。
- **OAuth `iss`**：生产回调与粘贴路径现在解析并回传 `iss`；AS 声明 `authorization_response_iss_parameter_supported=true` 时缺失/错误 `iss` 会被 SDK 拒绝。
- **会话/消息游标**：API server 的新会话游标绑定过滤/排序 scope，消息游标绑定 session；跨 session、跨过滤或旧的无 scope/无 session 游标会返回 `400`，客户端需从第一页重新开始。WebUI 游标继续校验 scope，并新增 `pinned` 排序位（旧 WebUI 游标缺省 `pinned=false` 仍兼容）。
- **旧 sidecar UID**：旧版 sidecar 中已有但不安全（含敏感模式/超长/不安全字符）或重复的 `message_uid` 会被哈希化/加确定性后缀；若旧客户端持有原 UID 游标，服务端返回 400，前端会回退一次数字 `msg_before`/清空截断并提示，必要时刷新会话。
- **R-04 attempt 状态**：工具返回后先标 `finished` 但 `result_committed_at=NULL`，等会话消息成功落库后才提交；崩溃窗口中的 finished-uncommitted 行仍会被恢复提示视为“结果未知”。

## 2. R-02 OAuth / MCP

**入口**：`intellect mcp add/login/remove/install/uninstall`、运行中 OAuth provider、`GET /api/session` 无关。

**行为**

- **严格 URL 绑定**：bound storage 读取 token/client/meta 时要求 `intellect_resource` 存在且与当前配置 URL 归一化后相等；缺失（旧无绑定文件）或不同都拒绝使用，文件保留不删并记录脱敏后的 warning。`has_cached_tokens` 同样只认 URL 匹配的绑定文件。
- **`iss` 回传与回调加固**：`_make_callback_handler` 只处理 `GET /callback`，解析 `code/state/iss/error`，错误文本 HTML 转义，迟到重复回调不覆盖首个结果，访问日志不记录 code/state/iss；`_paste_callback_reader` 同样解析 `iss`；`_wait_for_callback` 循环处理请求直至结果/超时，并区分 `OAuthCallbackBindError`（端口绑定失败）与超时；返回值经 `mcp_compat.authorization_code_result(code, state, iss)` 交给 SDK。
- **每 provider 独立回调端口**：`build_oauth_auth` 与 `MCPOAuthManager._build_provider` 均通过 `_bind_provider_handlers(port)` 为 redirect/callback handler 绑定 `functools.partial`；构建第二个 OAuth server 不再覆盖第一个的回调端口。旧模块级 `_oauth_port` 仅保留 legacy/直接测试兼容。
- **catalog 安装**：探针直接使用内存中的 `server_cfg`（原生 OAuth 可带 `auth: oauth`），不再把临时标记写入 `config.yaml`；探测与工具选择完成后仅在 `finally` 中原子写一次最终配置。有匹配 token 才保留 `auth: oauth`，否则剥离并提示 `intellect mcp login`；异常/失败路径同样只写最终一致状态，不产生临时 pending marker。重装时磁盘上原有旧 entry 在探针期间仍可见，但不会被新增临时标记覆盖。
- **`mcp login` / `mcp add --auth oauth` 守卫**：拒绝 URL userinfo 或含敏感 query 凭据（`access_token`、`api_key`、`client_secret`、`token`、`password` 等）的配置；`_ensure_oauth_auth_marker(name, expected_url)` 写入前重载配置并复核 entry 存在、当前 URL 与探测 URL 归一化相等、无 headers、auth 仍允许 oauth，否则不写。失败提示/日志中的 URL 经 `redact_server_url` 脱敏。
- **卸载清理**：catalog `uninstall` 与 `mcp remove` 通过安全模式清理绑定的 token/client/meta 并驱逐缓存；sanitize 后同名的其他 server 共享文件、绑定到其他 URL 的文件保留，不误删。
- **loopback 验收**：harness 不再覆盖 `callback_handler`；仅用程序化 browser 驱动授权跳转，生产 `_wait_for_callback`/`_make_callback_handler` 真实监听独立回调端口并接收含 `iss` 的回调；新增“AS 声明支持但缺失 iss → SDK 拒绝、无 token 请求”负向用例。真实/替代边界见 [r02_loopback_oauth_README.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md)。

**保留决策**：URL 尾斜杠仍按 cosmetic 归一化；token 文件名不整体 hash 化（只保护 destructive delete 的碰撞）；provider-mediated catalog 条目仍写 `auth: oauth` 且不走 MCP token 检查（当前无此类 manifest）；持久化 `intellect_resource` 保留完整 URL 作为绑定身份（日志均已脱敏）。

## 3. R-06 Gateway drain / update / 后台任务

**入口**：`intellect gateway drain/drain-cancel/status`、`intellect update`、gateway `/background`、`/review`、`/kanban`、control socket。

**行为**

- **新工作路径阻断**：external drain（以及正常 shutdown drain）期间，`/background`、`/review`、`/queue`、`/steer`、`/retry` 被拒；已排队/中断/steer 产生的 pending follow-up 在回合结束处统一丢弃（并清理该 session 的 adapter pending 与 `/queue` overflow），不会续跑；`/kanban` 写/派发命令被拒，只读命令（list/show/context/tail/stats/log/runs/assignees/help 等）保留；内嵌 kanban dispatcher 在 external drain 或 shutdown draining 时跳过 auto-decompose 与新 dispatch，zombie reaper 继续。**边界**：已派生的 kanban worker 是独立子进程，drain 不等待/不强杀它们。
- **drain marker 健壮性**：读取永不抛异常；非 UTF-8、超大（>16KB）、symlink/FIFO/目录、OSError、坏 JSON/非对象、非法 epoch 等按“存在但损坏”fail-safe：按 mtime + max-age 上限视为 active并暴露 `marker_error`；未来 `requested_at`/mtime 钳制到 now，不能绕过 max-age；`drain_requested` 异常时保持 drain；control socket 状态异常 fail-safe 为 draining；cron ticker 在检查异常时保持跳过 tick。
- **安全写入**：marker 写入使用同目录 mkstemp（0600）+ fsync + `os.replace` + 目录 fsync；拒绝覆盖 symlink/非普通路径，不保留旧宽权限，父目录收紧 0700。读取使用 `O_NOFOLLOW`（可用平台）。`drain-cancel`/无条件覆盖可清理 symlink/FIFO/空目录/损坏 marker。
- **并发与所有权**：marker 读/写/清理/取消通过跨进程锁（POSIX `flock`，Windows `msvcrt` 回退；进程内 RLock 可重入）串行化；stale-owner 清理在锁内重读并比对 `requested_at/owner_pid/owner_start_time` 后才 unlink，仅实际删除才报告 cleared。runner 的 external drain 状态迁移加 RLock + 代际号，watcher 通过 `_reconcile_external_drain_from_marker` 在锁内重读并应用，control socket `on_change` 走同一 reconciler，旧快照不会覆盖新状态。
- **条件 API**：`request_drain`/`DrainControl.request`/`SupervisorDrainControl.request` 支持 `only_if_inactive: bool=False`（锁内若已有 active marker：不写、不刷新 TTL，返回 `already_draining=True, not_modified=True` 及原 marker 字段）；`clear_drain_request` 支持可选 `expected_requested_at`/`expected_owner_pid`（不匹配/损坏不删）；`cancel_drain` 同参数并返回 `removed`/`superseded`；control socket 的 `drain-request` 接受 `only_if_inactive`（严格 bool），`drain-cancel` 接受 `expected_requested_at`（≤64 printable str）与 `expected_owner_pid`（正整数 ≤2^31-1）。旧客户端缺省行为不变。
- **update 接线**：`begin_update_gateway_drain` 对每目标直接条件创建（不再先预检），已有 active drain 保留并归类 `already`、不纳入 owned；`end_update_gateway_drain` 仅按本次 `requested_at`/`owner_pid` 条件删除，被用户新 drain 取代时记 `superseded` 并保留；异常路径只重试条件删除，不再无条件 cancel；兼容旧 gateway 拒绝新参数时自动回退新 marker 条件 API。`gateway_mode=True`（`/update`）不再跳过全部：排除当前 home/当前 gateway PID，其余运行中 profile gateway 仍条件 drain/清理；无法安全识别当前 home 时记录 warning 并保守跳过。
- **CLI/status**：`intellect gateway drain` 成功要求 `ok=True` 且 `draining=True`（JSON 退出码同步），避免 dead-owner 等 `ok=true/draining=false` 假成功；`gateway status` 对 marker 字段做控制字符清洗与长度截断（principal≤128、reason≤256、requested_at/expires_at≤64），损坏 marker 以 fail-safe active/error 结构展示不崩溃。
- **后台任务取消**：`/background`、`/review` 保存可中断 agent、cancel_event 与线程生命周期；drain 超时后 `_cancel_background_work_tasks` 调用 `agent.interrupt(reason)`、有界等待（默认 2s）、尽力发送“cancelled after drain timeout”通知，并在线程真正结束前保留 handle/status 可见跟踪；`_drain_active_agents` 纳入 lingering handles。同步线程不可强杀仍是设计边界，但已有 interrupt/通知/日志。
- **control socket 加固**：单连接总 deadline 2.0s；启动时父目录 0700、拒绝 symlink socket 路径；可用平台校验同 UID peer（Linux `SO_PEERCRED`、macOS `getpeereid`，无法判定时允许）；请求上限/参数校验/旧协议兼容保留。

## 4. R-03 Memory

**入口**：`memory` 工具单操作/批量。

- **同内容 replace**：若替换后条目文本与当前完全相同，返回 `success=True, unchanged=True`，不落盘、不进入 changed_targets；batch 记录 1-based `unchanged_operations`、`item.unchanged=True`，不通知外部 memory provider。
- **批量回滚**：多 target batch 写入前备份各 changed target 原始字节/不存在状态；任一保存失败时恢复内存与已尝试 target 文件（原本不存在则删除），恢复失败仅 warning 并继续；最终重抛原异常。
- **版本一致性**：`MemoryStore._state_lock`（RLock）覆盖 `_commit_target`、batch set+save+rollback、`committed_version` 及条目读写；锁顺序为文件锁→state 锁，`committed_version` 只取 state 锁。bridge 读到的 `scope_version` 不会来自未提交中间态，失败回滚后与磁盘一致。

## 5. R-04 工具执行尝试

**入口**：顺序/并发工具执行、`execute_code` 内嵌、活跃上下文直接 `handle_function_call`、gateway resume。

- **两阶段落库语义**：`record_tool_attempt` 写 `started`；handler 返回后 `complete_tool_attempt(..., committed=False)` 写 `status='finished'`、`outcome`、`finished_at`，但 `result_committed_at=NULL`，并把 attempt id 记入 agent 级线程安全 pending store（记录原 DB 对象）；`run_agent._flush_messages_to_session_db` 成功写入工具结果后调用 `commit_pending_tool_attempts`，按 DB 分组 `commit_tool_attempts(ids)` 把行标为已提交。commit 失败/返回数不足时保留 pending 并 warning，下次 flush 重试；无 pending 零 DB 访问。
- **恢复提示**：`list_unresolved_tool_attempts` 返回 `started` 或 `finished && result_committed_at IS NULL` 且未通知的行；note 对 finished-uncommitted 追加 “Some tool results may not have been saved.”；查询 `limit=21` 检测截断，展示/标记前 20 条，如有更多追加 “Additional unresolved tool calls remain...”，其余留待后续 resume；旧 DB facade 不接受 `limit` 时回退兼容。
- **并发取消/超时**：`f.cancel()` 确认未启动的 future 标记 `finished, outcome='not_started'` 并立即 committed（不进入误报）；真正运行中的调用保持保守语义；worker BaseException 未产出结果时保持 started。顶层 executor 与 `model_tools` 直接/嵌套调用均传 `committed=False`；`_run_async` 的临时线程传播 attempt ContextVar。
- **校验失败不记录**：executor 在预写前判断是否可记录 attempt：未展开的畸形 `tool_call` bridge 与已知工具集合之外的未知工具不写 attempt（原始错误返回路径不变）；合法 `tool_search`/`tool_describe` 及已声明工具仍记录。判定含 `agent.valid_tool_names`，因此陈旧声明名可能仍被记录（保守取舍）。
- **清理与保留**：`tool_attempts` 增加 `result_committed_at`（schema v27 + 旧表迁列/一次性回填 legacy finished 行）；`delete_session`、`clear_messages`、`prune_empty_ghost_sessions`、`prune_sessions` 同步删除对应 attempts；`prune_tool_attempts(older_than_days=30)` 清理旧已提交 finished，未通知 unresolved 永久保留，已通知 unresolved 用 2× 阈值；`prune_sessions` 即使无会话删除也执行保留清理。
- **保留项**：resume note 仍在构建时标 notified、且仅 gateway `resume_pending` 注入；>20 条仅提示“还有更多”，不显示精确数量；极端 transcript 回滚与 commit 返回数不足的保守残留见修复报告 §5。

## 6. R-05 Cron jitter

- **安全偏移上界**：`cron/occurrences.py` 以 slot 为基准用 croniter 计算到下一 occurrence 的确定性 interval，并令 `grace = max(120, min(interval//2, 7200))`，`bound = min(max_jitter, max(0, grace-60), max(0, interval-60-1))`；`bound<=0` 时 offset=0。`* * * * *` 等间隔 ≤60s 的 cron 不再延迟，避免吞掉后续槽位；`*/2`、`*/5`、daily、irregular 等均按下一 occurrence 安全约束；无 croniter/异常返回 0。
- **stale 判断**：jittered cron 的 grace 使用 `max(原 grace, slot 推导 grace)`，避免不规则表达式（如 10:50 后接约 22h）在 hold 期间被 fast-forward；手动、once、interval、`catch_up=True` 语义不变。
- **salt 原子创建**：同目录临时文件写完 fsync 后原子发布（hard-link 无覆盖创建，失败回退 `os.replace`），0600；空/损坏/空白文件自愈重写；进程内加锁并二次检查。
- **限制**：安全余量按 60s ticker 设计（`interval-61`）；若 ticker 实际停顿超过一个 tick/interval，仍走既有 missed-run/grace 语义。

## 7. R-07 Session/消息游标与 WebUI

**入口**：API server `/api/sessions`、`/api/sessions/{id}/messages`；WebUI `/api/sessions`、`/api/session`、fork、import refresh、importable rows、前端会话说。

- **旧导入刷新**：`_normalize_message_for_import_refresh` 剔除 `message_uid`；旧 sidecar（无 UID）与新 state 消息（带 UID）的 prefix/tool enrichment 判断恢复正常，import refresh 不再因 UID 失败。
- **消息合并**：`_merged_session_messages_for_display` 比较时剥离 `message_uid`；相等判断与转录选择不受 UID 影响；合并仅按 timestamp 稳定排序（cli 在前、sidecar 在后），去掉 role/content 兜底键，同时间戳消息与 fork 继承顺序不再被重排。
- **importable 前缀闭合**：`_normalized_end_reason` 统一 `compression`/`cli_close`（大小写/空白归一）；闭合判断对续链根同时覆盖两类，缺失父仅当父子为 `_is_continuation_session` 且未被 exclude 才保持开放；非续链父不阻塞；parent_lookup 按 id 缓存；legacy SQLite parent lookup 补齐所需列。
- **置顶与游标排序**：WebUI 游标键为 `(pinned, timestamp, session_id)` 降序，encode/decode 含 `pinned`（缺省 False 兼容旧游标，scope 仍校验）；在 messaging 去重与 CLI cap 之后显式按游标键重排；`_keep_latest_messaging_session_per_source` 内部排序也含 pinned/sid，等时间戳边界不再漏行；旧置顶会话在首屏可见。
- **API 游标与边界**：`_cursor_float` 捕获 OverflowError 等转 ValueError；消息/会话 limit/offset 做 64 位上界保护；`after_id` 限制 `0..2^63-1`；消息游标绑定 session（`encode/decode_message_cursor(..., session_id/ expected_session_id)`，页 API 自动绑定，跨会话/未绑定旧游标 400）；会话游标绑定 scope（source、排序去重后的 exclude_sources、include_children、project_compression_tips、order_by_last_active、member_id 的 sha256[:32] 指纹，跨过滤/排序/member 复用 400）；`limit=0` 返回空页、`has_more=False, next_cursor=None`；API server 两个端点将 ValueError/OverflowError/TypeError 转 400。
- **WebUI 保护**：`_decode_webui_session_cursor` 超大数值转 ValueError（400 非 500）；`msg_before_uid` 查询参数限长 128，未知/超长错误回显限长/清洗；`_assign_stable_message_uids` 对已有 UID 做安全字符/长度/敏感模式校验并哈希化，重复 UID 生成确定性唯一后缀且全部 ≤128；响应脱敏不再改写 UID。
- **前端**：`_fetchSessionListForRefresh` 循环内校验 render generation/scope 并记录 `seenCursors`，重复游标/筛选切换立即停止（保留 128 次兜底）；`_loadOlderMessages` 遇未知 UID 400 不再无限重试，回退累计/数字 `msg_before` 一次，仍无可加载则清空截断并 toast；i18n 新增 `session_load_older_failed` 同步 12 locale。
- **兼容边界**：API server 无 scope/无 session 的旧游标返回 400（需从首页重新翻页）；WebUI 旧游标缺 `pinned` 仍可解析；旧不安全/重复 sidecar UID 会被替换（见 §1）。

## 8. R-08 Context engine 契约

- **snapshot 前置 guard**：`agent/conversation_loop.py` 在计数器递增与 `notify_turn_snapshot` 之前调用共享 `_check_pre_request_guards`（stale-streak giveup → RuntimeError；pending interrupt → InterruptedError），异常走原重试/错误处理；`interruptible_api_call`/`interruptible_streaming_api_call` 入口保留同一守卫作纵深防御。被 guard 拒绝、未触网的尝试不发 snapshot，也不消耗 attempt/api_call 编号；正常 retry/fallback/工具后续调用仍逐次发快照并正确编号。
- **脱敏**：`MessageSummary.tool_call_names`（≤80）与 `tool_call_id`（≤160）经 `_redacted_identifier`（共享密钥脱敏，失败 fail-closed，含 `_` 分隔嵌入 token 分段处理）；`CompactionOutcome.focus_topic` 经 `_redacted_reason`（≤500）。普通名称/ID/文本不变；snapshot/outcome 构造对第三方 engine property 抛错使用 `_safe_getattr` fail-open。
- **success 语义**：`CompactionOutcome.success = performed and not aborted and failure_reason is None and feasibility_error is None and not fallback_used`。
- **压缩锁与异常安全**：`_release_lock` 幂等并加 `_lock_released`；锁获取后的整个后轮转逻辑（memory/context 通知、compress、轮转、warning、outcome 构造/发送等）包入 `try/finally`；success/abort 路径在调用 outcome hook 前释放锁，慢/异常 hook 不延长锁占用；compress 异常仍先释放再发失败 outcome 并重抛；`_resolve_compaction_summary` 的 getattr 与 engine 元数据读取经安全 helper，property/`__getattr__` 抛错回退不崩溃。
- **保留设计**：SDK/stream 内部重试计为一次 attempt；源码循环层预检与 helper 纵深检查之间若被其他线程并发改写 stale streak/中断，仍可能多发 1 个 snapshot 后被 helper 拒绝（微小竞态窗口，见修复报告 §5）。

## 9. 验证摘要

- 两批集成回归（含重叠）：Batch 1 **65 files / 1607 tests passed**；Batch 2 **103 files / 2136 tests passed**；均 0 failed。
- R-02 loopback 复跑：**PASSED**（pytest 5 passed；生产回调 + iss；standalone 2.977s）。
- R-06 真实多进程 E2E 复跑：**47 assertions passed, 0 failed**（4 个真实 gateway 进程、真实 CLI/control socket/marker/update helper/SIGUSR1/SIGKILL；SIGKILL 自动释放 0.409s）。
- `git diff --check`、所有修改 Python `py_compile`、`node --check webui/static/sessions.js webui/static/i18n.js` 通过。
- 完整结果、未解项与证据见 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)。

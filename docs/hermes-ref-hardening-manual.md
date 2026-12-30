# Hermes 参考批次二轮加固（hermes-ref-hardening）用户手册

> 日期：2026-12-30。覆盖 `hermes-ref-residuals` 报告 §4 的 5 组受限项；R-01 仍为设计稿，R-03 行为不变。
>
> **后续评审修复（code-review-fixes，2026-12-30）**：本手册中“catalog 探测前临时写 auth marker”“loopback 由程序化 GET 跟随 302 替代（未明确生产回调/iss）”“R-04 工具返回即完成”“R-08 仅 feasibility_error 影响 success”“sidecar 已有 UID 原样保留”等表述已由 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md) 与 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md) 更新；若正文与本注冲突，以后者为准。

## 1. R-06 Gateway drain 加固（owner 失效、后台任务、真实重启）

**入口**：`intellect gateway drain`/`drain-cancel`/`status`、`intellect update`、gateway `/background`、`/review`、gateway 进程（`python -m gateway.run`）。

**行为**

- **updater 失联自动释放**：由 `intellect update` 发起的 drain marker 记录 owner 进程信息（PID/启动身份）。若 updater 在重启窗口被强杀导致未执行 finally 清理，gateway/status/update 在读取时发现 owner 已不存在（同 epoch）即将该 marker 视为不活跃（必要时自动清理 stale marker），新 gateway 不会卡在 drain 直到 1h max-age；`max_age` 仍作为最终兜底。旧版无 owner 字段的 marker 行为不变（继续按请求时间/epoch/max-age 判断）。
- **后台工作任务**：`/background` 与 `/review` 启动的后台 agent 任务被单独跟踪。外部 drain 期间拒绝新的 `/background`、`/review` 等新工作命令；已经运行中的后台任务不被强制中断，继续完成。gateway 优雅关闭/更新重启时，drain 等待窗口同时等待正在执行的 agent turn 与后台工作任务完成；只有超过 drain timeout 才中断/取消剩余任务（可能产生结果未知/恢复提示），不再在等待前直接 cancel。control socket `status`/drain 状态附带当前活跃后台任务计数（增量字段，旧客户端可忽略）。
- **真实多进程验收**：在隔离 `/tmp` home 下真实启动 gateway 子进程、真实运行 `intellect gateway drain/status/drain-cancel` 与 update 重启路径（代码更新中的 git/pip 拉取步骤可用等价替代，但 gateway 进程、control socket、marker、CLI 均为真实跨进程/跨进程重启；详见证据 README）。
- drain 语义仍是可逆“拒收新工作”，不是停止/重启；手动运行/正在执行的 turn 不会被外部 drain 强制打断。

**错误路径**：control socket 不可用回退 marker 并提示；非法/缺失 owner 信息按旧 marker 处理；owner 已死 marker 视为不活跃；drain 超时后后台任务取消并记录；无法启动 gateway 子进程时按 R6 记录环境障碍，不伪造通过。

## 2. R-02 Mcp catalog/ OAuth 接线与真实 loopback 验收

**入口**：`intellect mcp install <catalog-entry>`、`intellect mcp add --auth oauth`、`intellect mcp login <server>`、`intellect mcp catalog/picker`。

**行为**

- `intellect mcp install` 安装原生 OAuth catalog 条目时，**探针只使用内存 `server_cfg`（可带 `auth: oauth`），不把临时标记写入 `config.yaml`**；探测与工具选择结束后仅在 finally 中原子写一次最终配置，并按匹配 token 校验 `auth: oauth`（失败/无 token/false-success 剥离并提示 `mcp login`）。因此 SIGKILL/异常不会留下无 token 的临时 auth 标记或半写状态（见 code-review-fixes-manual §2）。
- `intellect mcp login <name>` 支持“URL server 但当前未写 `auth: oauth`”的 OAuth 启动场景：执行 OAuth 流程，只有取得与当前 URL 匹配的 token 后才成功并补写 `auth: oauth`；失败不写；非 URL 或确实不适用 OAuth 的场景仍按原错误路径拒绝。这样 `mcp add`/catalog 剥离未授权标记后仍可用 login 完成闭环。
- 真实 OAuth 流程验收：本地 loopback HTTP OAuth AS + 受保护资源端点；**生产回调服务器/`_wait_for_callback`/`_make_callback_handler` 真实监听独立回调端口并解析 `code/state/iss`**，仅用程序化 browser 替代用户点击/跳转；验证 token/client/meta 写入与 URL 绑定、URL 变更后旧 token 不复用、刷新轮换，以及 AS 声明支持但缺失 `iss` 时 SDK 拒绝；受保护资源为最小 401/200 端点而非完整 MCP JSON-RPC 服务器；不访问公网/不使用真实凭据（边界见 [r02_loopback_oauth_README.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md)）。
- OAuth 成功、正常 URL 同值刷新、已有 token 的常规流程保持不变；`auth: oauth` 的 provider-managed/api_key/none 路径不受影响。

**错误路径**：探测失败/无 token 时保存无 auth 标记（如保存禁用项）并提示；login 失败不写 auth；token URL 不匹配沿用上一轮“忽略旧 token、保留文件”语义；loopback 服务端口冲突/超时记录为 R6 环境项。

## 3. R-04 tool attempt 前移与直接调用覆盖

**入口**：agent 顺序/并发工具执行、`execute_code` 内嵌直接工具调用、任何在活跃 agent/session 上下文中的 `handle_function_call` 直接调用。

**行为**

- **attempt 记录前移**：在有持久化会话时，attempt 行在所有工具执行前置动作（`tool_progress_callback`/`tool_start_callback`、checkpoint 创建、activity/`_current_tool` 标记）**之前**写入；顺序与并发路径均先完成 attempt 记录再做 checkpoint/回调，写失败时不触发回调/checkpoint/activity、不执行 handler，返回“tool not started / attempt record failed”通用错误。并发批次中失败的调用不进入 checkpoint/回调/worker，其余正常调用不受影响。
- blocked/probe（plugin pre_tool_call、guardrail、Tool Search 参数校验）仍不写 attempt、不执行 handler；无持久化会话保持旧行为（正常执行不记录）。
- **直接调用覆盖**：带活跃 agent/session 上下文的直接 `handle_function_call`（含 `execute_code` 内嵌的每次嵌套工具调用）现在也会在真实 dispatch 前记录 attempt 并在结束时完成；写失败时该直接调用不执行并返回错误。顶层 executor 管理的调用不重复记录（one-shot 跳过标志）。本地 UDS RPC 线程已真实测试，远程 file-RPC 未起远程后端验收；无 agent/session 上下文的外部调用（如独立 MCP transport）无法持久化，保持旧行为并作为边界。
- finish 仍 best-effort，但改为两阶段：handler 返回先标 finished（`result_committed_at=NULL`），会话消息成功 flush 后才提交为已落库；恢复查询同时覆盖 started 与 finished-uncommitted，提示“结果可能未保存”并报告 >20 条截断；未启动即取消的并发调用标 `not_started`；未知/畸形调用不写 attempt；不自动重跑任何工具（见 code-review-fixes-manual §5）。

**错误路径**：attempt 写失败 → 无回调/checkpoint、handler 不执行、返回通用错误；无持久化/无上下文 → 保持旧执行；blocked/probe/校验失败 → 不记录不执行；嵌套直接调用写失败 → 该嵌套调用不执行，外层工具按错误返回。

## 4. R-07 Sidecar 消息 UID 稳定性

**入口**：WebUI `GET /api/session`、`msg_before_uid` 向上加载、`#loadOlderIndicator`。

**行为**

- state.db 消息继续用持久化 row id 作为 `message_uid`；显式 `id`/`message_id` 的 sidecar 消息保留现有身份策略（安全/脱敏处理不变）。
- **无显式 identity 的 sidecar/legacy 消息** 改用不依赖可变内容的稳定顺序身份（按原始 sidecar 位置/序号及 session 前缀派生），因此：
  - 原地修改某条旧 sidecar 消息的 content/timestamp/工具字段后，该消息 UID 不变，旧 `msg_before_uid` 仍能定位并继续向上分页；
  - 追加新消息不改变已有消息 UID/cursor；
  - 重复请求稳定、不同消息不冲突；不原地改写 sidecar 文件/数据库。
- 混合 state.db+sidecar、messaging cli+sidecar 合并、tool 消息尾部窗口等场景下 UID 与窗口元数据仍一致；前端行为不变（UID 游标、去重、回退、顶栏计数）。
- 实际 UID 形式：无 identity 的 sidecar 消息为 `local-sidecar-<session token>-<原始 sidecar 下标>`；其他回退行为 `local-pos-<session token>-<下标>`；state.db 行仍为 row id，显式 id 仍为 `local-id-...`。
- 边界：若在消息列表中间/头部插入、删除或重排导致位置变化，后续消息的顺序身份可能改变（尾部截断后再次追加可能复用被释放的末尾位置）；显式 id/state row id 不受位置变化影响。

**错误路径**：未知/非法 UID 仍 400；旧数字 `msg_before`/全量响应兼容；无显式 id 且位置变化后的旧 cursor 可能失效（按边界记录）。

## 5. R-08 Context engine 二轮契约

**入口**：`ContextEngine` 子类（`on_turn_snapshot`、`on_compaction_outcome`、`get_last_compaction_summary`）；宿主 `conversation_loop`、`compress_context`。

**行为**

- **每次实际 API 请求尝试**（包括同一 API 调用内的 retry 与 provider fallback）在真正发起 streaming/non-streaming 请求前发送一次 `on_turn_snapshot`；被 guard 拦截、未真正发请求的尝试不发，SDK 级内部重试计为一次 attempt。`api_call_number` 继续表示外层 API 调用序号（首次 turn_start，后续 api_call），新增增量字段 `attempt_number`（1-based，同一 API 调用内每次实际请求递增；默认 0 兼容旧构造）；压缩/长度重启进入新外层迭代时 `api_call_number` 递增、`attempt_number` 重置为 1。快照仍只读/脱敏、hook 异常不影响重试/回退、默认内置引擎零成本。
- `CompactionOutcome.success` 现在要求 `performed and not aborted and failure_reason is None and feasibility_error is None and not fallback_used`；非致命 feasibility 异常时压缩仍继续执行（`performed` 可为 true），但 `success=false` 且 `feasibility_error` 记录脱敏/限长原因；快照在 pre-request guard 拒绝时不发送，tool id/name 与 focus_topic 脱敏，压缩锁在 outcome hook 前释放（见 code-review-fixes-manual §8）。
- feasibility 检查的 `ValueError` 硬拒绝仍向上抛出（会话不能继续），但在抛出前宿主会向 engine 发送一条失败 outcome（`performed=False`、`success=False`、`aborted=True`、`failure_reason`/`feasibility_error` 脱敏限长、前后 token/message 数不变）；outcome hook 异常被隔离，不会掩盖原 `ValueError`。非 `compress_context` 上下文的直接 `check_compression_model_feasibility` 调用仍只记录/抛出。

**错误路径**：retry/fallback 中间失败仍按原逻辑重试/回退，快照 hook 异常被记录忽略；feasibility 非致命异常不阻断压缩但 outcome.success=false；`ValueError` 仍 raise 且附带失败 outcome；hook 异常不掩盖原异常。

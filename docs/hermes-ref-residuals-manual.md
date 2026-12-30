# Hermes 参考批次残留补齐（hermes-ref-residuals）用户手册

> 日期：2026-12-30。覆盖 R-02–R-08 上一轮报告 §4 登记的残留/后续；R-01 仍为设计稿，不在本手册范围。基线为工作区未提交改动。
>
> **后续加固（hermes-ref-hardening）**：本手册中“mcp_catalog 旧时点、真实 OAuth 网络、后台任务仅阻止新工作、updater 被强杀 1h 兜底、顺序路径 attempt 前置副作用、低层直接调用未覆盖、sidecar UID 内容依赖、retry/fallback 快照、feasibility_error 不影响 success、ValueError 无 outcome”等边界已由 `docs/hermes-ref-hardening-manual.md` 与 `REPORT-hermes-ref-hardening-2026-12-30.md` 更新；若正文与加固手册冲突，以后者为准。
>
> **后续评审修复（code-review-fixes，2026-12-30）**：P1/P2 及多数 P3 已修复——旧无绑定 OAuth 文件不再 adopt；loopback 走生产回调/iss；catalog 探针不落临时 auth 标记；R-04 两阶段 commit/清理；R-06 条件 drain/锁/kanban/pending/后台取消；R-07 pinned/merge/cli_close/游标绑定；R-08 snapshot guard/success 公式/锁与脱敏。若正文与 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md) 冲突，以后者为准。

## 1. R-02 MCP OAuth 元数据绑定与 mcp add/login 校验

**入口**：`intellect mcp add ... --auth oauth`、`intellect mcp login <server>`、运行时 MCP OAuth 初始化（`tools/mcp_oauth.py`、`intellect_cli/mcp_config.py`）。

**行为**

- 除 token 文件外，OAuth 客户端注册信息（`<server>.client.json`）与 OAuth 服务器元数据（`<server>.meta.json`）也绑定到配置的 server URL：
  - 写入时记录规范化后的 `intellect_resource`；
  - 读取时若记录的 URL 与当前配置 URL 不一致，则忽略该文件（返回无客户端信息/无元数据，触发重新注册/发现），旧文件保留不删并记录 warning；
  - 旧版本无 URL 字段的 `.client.json`/`.meta.json` **不再自动 adopt**：文件保留但视为无凭据，需重新授权；仅 `server_url=None` 的 unbound 旧调用保持旧行为（见 code-review-fixes-manual §1/§2）；
  - 无 `server_url` 的旧构造调用保持旧行为（不写绑定字段、可读取旧/绑定文件、不 adopt）。
- `intellect mcp login` 在探测结束后用**当前配置 URL 绑定**的存储检查是否真的拿到 token：URL 不匹配的旧 token 不算成功。
- `intellect mcp add --auth oauth` 只有在 OAuth 真正取得与当前 URL 匹配的 token 后才保存 `auth: oauth`；若探测成功但无 token（部分服务器允许未认证 tools/list 的 false-success）或用户选择“探测失败仍保存”且 token 未落地，则不写入 `auth: oauth`（保存为不含 OAuth 的配置并提示重新授权），避免后续启动反复因无 token 报错。
- 正常同 URL 的 OAuth 授权、登录、刷新行为不变；`mcp remove` 仍清理全部三个文件。

**错误路径**：URL 不匹配 → warning + 视为无 token/无 client/meta（文件保留）；旧文件损坏 → 按原逻辑忽略；adopt 写入失败 → warning，已读取的旧内容仍可用；未获取 token → 不持久化 `auth: oauth`，命令输出提示而非假成功。

## 2. R-04 工具执行尝试 fail-closed 与 blocked 分支

**入口**：agent 顺序/并发工具执行路径（`agent/tool_executor.py` + `agent/tool_attempts.py`）。

**行为**

- 有持久化会话时，工具 handler 启动前先写 attempt 行；**若 attempt 写入失败，则不启动 handler**，返回明确错误结果（工具未启动 / 无法记录执行尝试），不再按旧行为继续执行可能产生副作用的工具。
- 无持久化会话（没有 `_session_db` 或 `session_id`）仍保持旧行为：正常执行工具、不记录 attempt（不视为失败）。
- 被 plugin pre_tool_call、tool guardrail、Tool Search 参数校验（blind-call probe）等拦截、实际未执行的调用**不写** attempt。
- 正常执行仍按原逻辑在结束时标记完成；finish 失败仅记录 warning，不影响已返回结果；恢复提示的一次性查询失败仍 fail-open 记录日志。
- 不自动重跑任何工具；尝试记录只用于恢复提示“结果未知，先检查再重试”。

**错误路径**：attempt 写入失败 → 工具不执行并返回错误结果；无持久化 → 降级为不记录并正常执行；blocked/probe → 不执行、不记录。

## 3. R-05 `intellect cron` CLI 的 `--jitter-seconds`

**入口**：`intellect cron create|add ... --jitter-seconds N`、`intellect cron edit <job> --jitter-seconds N`、`intellect cron list`。

**行为**

- `create` 支持 `--jitter-seconds`（整数，0–3600；0/未设置不延迟），值透传到 cron job 的 `jitter_seconds` 字段；
- `edit` 支持设置新值、`0` 清除该字段、省略则保持不变；
- 非法值（非整数/越界）由既有校验拒绝，不落盘；
- 成功创建/编辑/列表输出会展示 Jitter（设置了显示秒数，未设置显示 none/不显示，具体以 CLI 输出为准）；
- 既有 cron 工具/API 的 jitter 语义不变：仅 cron 表达式槽位延迟，手动运行与 interval/one-shot 不延迟。

**错误路径**：非整数由 argparse 报错；0–3600 之外的整数由 cronjob 校验返回失败并保持原 job 不变。

## 4. R-06 Gateway drain CLI / update 接线 / cron ticker 暂停

**入口**：`intellect gateway drain [--reason TEXT] [--principal TEXT] [--json]`、`intellect gateway drain-cancel [--principal TEXT] [--json]`、`intellect gateway status`、`intellect update`；gateway 内 cron ticker。

**行为**

- `intellect gateway drain`（alias `drain-request`）：优先通过 control socket 发送 `drain-request`，请求正在运行的 gateway 拒收新 turn/新工作并写持久 marker；socket 不可用时回退直接写 marker（并提示是否检测到运行中的 gateway）。成功输出 principal/reason/expires 等状态。
- `intellect gateway drain-cancel`（alias `cancel-drain`）：优先通过 control socket 发送 `drain-cancel`，清除 marker 并恢复接受新工作；socket 不可用时回退删除 marker。可重复调用（幂等）。
- `intellect gateway status` 会展示当前外部 drain 状态（进行中时显示 principal/reason/过期时间）；正常状态输出保持兼容。
- `intellect update` 在重启 gateway 前对外部 drain 进行接线：对实际运行的 gateway **条件创建** `drain-request`（principal=updater，`only_if_inactive=True`，不覆盖已有 active drain），重启流程结束后在 finally 中按本次 `requested_at/owner_pid` **条件取消**；被用户新 drain 取代时保留并记 superseded；`gateway_mode` 不再全部跳过：排除当前 home/PID，其余运行中 profile gateway 仍条件 drain/清理（见 code-review-fixes-manual §3）。
- gateway 内 cron ticker 在外部 drain 活跃期间暂停新的 cron tick（日志提示一次），drain 取消后恢复；channel 目录/缓存维护与 stop_event 退出不受影响。已经运行中的后台任务不强制中断（既有边界）。
- drain 仍是可逆的“拒收新工作”状态，不是停止/重启；marker 保留跨进程/重启语义与 1h/max-age 上界。

**错误路径**：control socket 不存在/不可用 → marker 回退并提示；响应错误/参数非法 → 打印错误并返回非零；gateway 未运行时的 status/drain 输出明确提示；drain 过期视为未激活。

## 5. R-07 WebUI 消息稳定 UID/游标与 importable rows 分页

**入口**：`GET /api/session`（WebUI 会话消息接口）、WebUI 会话页“Load earlier messages”按钮/向上滚动（`#loadOlderIndicator`）、WebUI 会话侧栏/网关 watcher 使用的 `read_importable_agent_session_rows*`。

**行为**

- `/api/session` 返回的每条消息带稳定 `message_uid`：
  - 来自 state.db 的消息使用持久化 row id 派生的 UID；
  - sidecar/legacy 消息使用确定性内容/身份派生 UID（重复请求一致，不改写会话文件/数据库）。
- 新增可选 `msg_before_uid` 查询参数：返回该 UID 之前最多 `msg_limit` 条消息（用于向上加载历史），响应继续带 `_messages_offset`、`_messages_truncated`，并带窗口最旧/最新 UID（`_oldest_message_uid`/`_newest_message_uid`）。`msg_before_uid` 与旧数字 `msg_before` 互斥；未知/损坏 UID 返回 400。旧的 `msg_limit` 尾部窗口、`msg_before` 数字索引、无参数全量响应保持兼容。
- WebUI 前端加载更旧消息时优先使用最早消息的 `message_uid` + `msg_before_uid`；按 UID 去重、保留并发/会话切换守卫、更新已截断状态与滚动位置；没有 UID 的旧响应回退旧累计 `msg_limit` 路径（必要时再退化数字 `msg_before`）。
- 加载更旧消息或全量历史后，聊天顶栏的已加载消息数会同步刷新（此前停留在首屏窗口数量），便于用户确认历史已展开。
- 消息窗口中的追加/新消息不改变既有消息 UID，旧 cursor 在追加后仍能定位到同一位置，不重复、不遗漏。
- `read_importable_agent_session_rows_for_profile`（以及旧 raw SQLite `read_importable_agent_session_rows`）改为按稳定 keyset 循环分页直到取满可见 `limit` 或没有更多数据，不再因 `limit*8` 候选上限被截断；压缩链仍按既有规则投影为一条对话；`limit=None` 返回全部可导入行；返回字段/排序/过滤不变。

**错误路径**：同时给 `msg_before` 与 `msg_before_uid` → 400；未知 UID → 400；数据库不可用 → 既有降级/503 语义不变；无更多历史 → `_messages_truncated=false`，按钮消失。

## 6. R-08 Context engine 契约补齐

**入口**：`agent/context_engine.py` `ContextEngine` 子类；宿主 `agent/conversation_loop.py` 每 API 调用处、`agent/conversation_compression.py`。

**行为**

- 快照覆盖同轮内每次 API 调用：工具调用后的下一次 API 调用前也会收到 `on_turn_snapshot`；首次 `phase="turn_start"`，后续 `phase="api_call"`，并带 `api_call_number`（1-based，默认 0 兼容旧构造）；`TurnSnapshot` 仍为 frozen、只读、密钥脱敏，宿主不读取快照改上下文（prompt-cache 不变量不变）。
- 新增公开可选接口 `ContextEngine.get_last_compaction_summary()`（默认返回 `_last_summary_text` 兼容内置/旧实现）；`compress_context` 构造 `CompactionOutcome` 时优先调用它获取摘要，异常/非字符串回退旧属性；第三方 engine 不再必须暴露私有 `_last_summary_text`。
- `CompactionOutcome` 新增增量字段 `feasibility_error`（默认 None，脱敏、长度有界）：lazy compression feasibility 检查的非致命异常会记录并在 outcome 中上报；检查成功时清除；`ValueError` 硬拒绝仍按既有语义抛出。
- 默认内置 `ContextCompressor` 不覆写观察钩子时仍零额外构造成本；钩子异常继续隔离；既有 outcome 字段/失败类型不变（新增字段向后兼容）。

**错误路径**：快照/结果钩子异常 → 记录并忽略，不影响 turn/压缩；feasibility 非致命异常 → 不阻断压缩，仅在 outcome 的 `feasibility_error` 中体现；第三方 summary 接口异常/非法返回 → 回退旧属性/空串；feasibility `ValueError` → 仍抛出。

## 7. R-03 说明（无新增行为）

R-03 的 `scope_version` 并发竞争只在“合并型 provider 读到旧版本再提交”的窄窗口出现；当前未引入该形态 provider，本批不增加 `CommittedScopeVersions`，行为与上一轮一致（见报告限制注记）。

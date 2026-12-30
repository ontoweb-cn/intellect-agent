# 代码质量与安全评审报告（未提交改动，基线 b346fc9）

> 评审日期：2026-12-30
> 评审对象：`git diff` 覆盖的 39 个生产文件（约 +6945/-540）及 4 个未跟踪生产文件（[tool_attempts.py](/Users/simon/workspace/intellect-agent/agent/tool_attempts.py)、[jobs_time.py](/Users/simon/workspace/intellect-agent/cron/jobs_time.py)、[occurrences.py](/Users/simon/workspace/intellect-agent/cron/occurrences.py)、[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py)），以及相关测试、脚本、文档改动。
> 评审性质：只读评审。未修改生产代码、未提交 git、未触碰真实 `~/.intellect`、真实系统服务或公网。
>
> **修复进展（2026-12-30）**：本报告的 **P1 5/5、P2 16/16 已全部修复**；P3 共 31 个主题项中 24 项修复、3 项部分修复、4 项保留决策（见修复方案矩阵 [code-review-fixes-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/code-review-fixes-spec.md) §3/§4）。修复结果、集成回归与 E2E 复跑见 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)；修复后的行为与迁移说明见 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md)。本报告保留为评审基线记录。

## 1. 结论摘要

**P0：0 项。** 未发现可直接利用的认证绕过、越权读取、SQL 注入、远程代码执行或不可逆数据破坏。

| 级别 | 数量 | 概述 |
|---|---|---|
| P1 | 5 | OAuth 旧凭据跨 URL 自动绑定；OAuth 回调丢 `iss` 且 loopback 验收掩盖；外部 drain 可被队列续跑绕过；cron 每分钟 jitter 静默丢槽位；旧导入会话刷新回归 |
| P2 | 16 | drain 的 kanban/标记健壮性/符号链接/竞态/所有权/后台线程取消；OAuth catalog 临时标记与 login 回写；R-03 同内容 replace 通知；R-04 attempt 清理与结果落库先后；R-07 UID 合并/前缀闭合/置顶；R-08 快照 guard 语义 |
| P3 | 分组列于 §5 | 低危加固、边界兼容、性能与测试资产问题 |

**总体判断**：这批改动在安全基线上方向正确——control socket 以 0600 权限创建并限制请求规模/并发、OAuth token 文件 0600 + URL 绑定、工具 attempt fail-closed、快照/outcome 冻结并隔离 hook 异常——且有大量真实进程/真实 HTTP 验收。主要风险集中在**三类边界**：
1. **兼容/迁移边界**被当成安全等价处理（OAuth 旧文件无条件 adopt；旧 sidecar 刷新比较）；
2. **并发/所有权边界**未闭环（drain 标记清理、watcher 与 socket、update drain 检查—取消、后台线程取消）；
3. **验收声明超出实际覆盖**（loopback 回调被替换却宣称真实；R-06 多进程 E2E 未覆盖消息拒收/队列/kanban；文档称“校验失败不记录”“guard 不发快照”与实现不符）。

---

## 2. 评审范围与方法

- **并行评审**：5 条只读线（OAuth/MCP、Gateway/drain、Agent/工具/Context、WebUI/API、数据层/Cron/Memory）独立阅读 diff 与完整调用链；每条发现由主评审再核对代码，并对关键项用隔离临时目录脚本复现。
- **已执行验证**：
  - 评审子代理定向回归：OAuth 相关 5 文件 / 164 tests 通过；R-04/R-08 相关 4 文件 / 87 tests 通过。
  - 主评审隔离复现：OAuth 旧 token adopt 后绑定新 URL；SDK `iss=None` + 元数据声明支持时抛 `OAuthFlowError`；cron `* * * * *` jitter 10 槽仅触发 7 次；`message_uid` 使 import refresh 前缀/工具元数据判断均变为 `False`；带 UID 的合并消息顺序由 `['user','assistant']` 变为 `['assistant','user']`；`_importable_session_raw_prefix_is_closed([cli_close根])` 返回 `True`；超大游标整数抛 `OverflowError`；非 UTF-8/未来时间 marker 抛异常；drain marker 符号链接跟随覆盖目标文件；memory 同内容 replace 仍产生通知事件；`focus_topic`/`tool_call_id` 原样保留。
- **未执行**：全仓库测试；真实第三方 OAuth provider；真实 `intellect update` 的 git/pip 更新；真实消息平台/kanban worker；PostgreSQL 后端；多进程高并发压测；Windows/launchd/systemd 实机路径。既有 E2E 报告与证据仅审阅，未重跑。
- **说明**：子代理实验若未由主评审重复，下文标注“评审实验复现”。

---

## 3. P1 发现

### P1-1 旧版无 URL 绑定 OAuth 凭据被无条件绑定到新 URL，URL 绑定隔离可被绕过

- **位置**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L436-L536)（`get_tokens` 的 `adopt_resource`）、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L375-L416)、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L562-L588)、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L612-L636)、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L645-L666)；调用链：[mcp_oauth_manager.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth_manager.py#L428-L452)、[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L251-L268)、[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py#L488-L535)。
- **问题**：无 `intellect_resource` 的旧 token/client/meta 文件在首次读取时被“就地收养”，直接写入**当前配置 URL** 并返回旧凭据；不校验原 issuer/URL。`has_cached_tokens` 也把无绑定旧文件视为匹配任意 URL。设计上为兼容旧版本而 adopt（[residuals 手册](/Users/simon/workspace/intellect-agent/docs/hermes-ref-residuals-manual.md#L16-L22)），但这与 R-02 的“URL 变更后不复用旧 token”安全目标冲突。
- **触发/影响**：升级后先把 MCP server URL 从 A 改为 B（或恢复旧 token 文件），首次连接/探针会将 A 的 `access_token` 作为 B 的 Bearer 发送；旧 client_secret/meta 也可能被复用。`_oauth_tokens_present(..., B)` 返回 `True`，catalog/`mcp add` 误判已取得匹配 token 并保留 `auth: oauth`。
- **证据（主评审隔离复现）**：临时 `INTELLECT_HOME` 下预置无绑定 token（`LEGACY_TOKEN_FOR_URL_A`），以 `server_url=https://b.example.com/mcp` 读取：`has_cached_tokens()` 与 `_oauth_tokens_present(B)` 均为 `True`；`get_tokens()` 返回旧 token；文件被写为 `intellect_resource=https://b.example.com/mcp`。
- **修复建议**：无绑定旧凭据不要自动收养；优先采用“升级后强制重授权”，或至少要求旧 `.meta.json` 的 issuer origin 与当前 URL 同源才可迁移。`_oauth_tokens_present` 必须是严格绑定检查（legacy 无绑定不计为当前 URL 的 token）。补“legacy token + URL 变更”回归测试，并同步修正固化 adopt 行为的旧测试。
- **来源/分类**：本 diff 引入（R-02 绑定/adopt 设计）；安全 + 兼容。

### P1-2 生产 OAuth 回调与粘贴路径丢弃 `iss`，RFC 9207 校验失效或导致登录失败；loopback 验收替换了回调却宣称真实

- **位置**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L682-L693)（回调只取 code/state/error）、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L857)（`authorization_code_result(code, state)`）、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L922-L939)（paste 同样无 `iss`）；对照 [mcp_compat.py](/Users/simon/workspace/intellect-agent/tools/mcp_compat.py#L167-L181)；验收替换点 [_loopback_oauth_harness.py](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L119-L131)、[_loopback_oauth_harness.py](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L235-L250)、[_loopback_oauth_harness.py](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L539-L557)；声明见 [r02_loopback_oauth_README.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md#L43-L58)。
- **问题**：生产 callback handler 与 paste reader 完全不解析 `iss`，传给 SDK 的 `AuthorizationCodeResult.iss` 恒为 `None`。已安装 `mcp 2.3.0` 的 `_perform_authorization_code_grant` 会调用 `validate_authorization_response_iss(result.iss, oauth_metadata)`。
- **触发/影响**：
  - 当 AS metadata 声明 `authorization_response_iss_parameter_supported=true`（loopback 自己的 mock AS 即如此，[harness](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L248)）时，生产登录必然抛出 `OAuthFlowError: Authorization response missing iss parameter advertised by the authorization server`；
  - 未声明支持时，RFC 9207 issuer 混淆防护完全不生效；
  - loopback 测试用 `ProgrammaticBrowser` 同时覆盖 `redirect_handler` 和 `callback_handler`（[harness](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L552-L556)），且 `redirect_port` 直接用 mock AS 端口（[harness](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py#L548-L550)），生产回调服务器/`_wait_for_callback` 从未执行；README 仍宣称“真实 loopback 回调”“SDK 仍校验 state/iss/code”“仅替换人工浏览器 UI”。这直接掩盖了上述缺陷。
- **证据**：主评审用已安装 SDK 验证：`validate_authorization_response_iss(None, metadata(supported=True))` 抛出 `OAuthFlowError`；metadata `supported=False` 时直接放行。生产 `_make_callback_handler().result` 键仅为 `auth_code/state/error`；paste 路径同。评审子代理还验证 harness 的 mock AS 自己提供 `/callback` 并回传 `iss`。
- **修复建议**：HTTP 回调与 paste 解析提取 `iss`，传入 `authorization_code_result(code, state, iss)`；补生产 callback/paste 单测（含 supported true/false、iss 错误值）；loopback harness 改为走生产 `_wait_for_callback`/真实本地回调端口，仅替换浏览器 GET；更新 README 的“真实/替代”边界表述。
- **来源/分类**：`iss` 缺陷为既有（基线已存在）；本 diff 新增的验收与文档将其掩盖。安全 + 功能 + 证据可信度。

### P1-3 队列/中断/steer 后续消息在外部 drain 期间仍会启动新回合

- **位置**：[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py#L3899-L3915)（丢弃待处理后续仅判断 `self._draining`）、[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py#L4044)（直接递归 `_run_agent`）。全文件无 `_external_drain_active` 引用。
- **问题**：`_handle_message` 中已实现外部 drain 拒绝新工作（[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L4728)、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L5146)），但已排队并等待本轮结束的 pending follow-up 直接走 `_run_agent` 续跑，绕过了所有 drain 守卫。
- **触发/影响**：用户先 `/queue` 或发出会被 interrupt 吸收的后续消息，再执行 `intellect gateway drain` 或触发 update；当前回合结束后，排队消息仍启动新回合。手工 drain 无法得到静默窗口，update 在发送 SIGUSR1 前也可能启动新回合并拖长 drain 预算。
- **证据**：代码路径明确；`agent_runner.py` 全文无 `_external_drain_active`。既有 drain 测试只覆盖 `_handle_message`/busy 分支，未覆盖 pending 续跑。
- **修复建议**：在 3905 行条件中加入 `or getattr(self, "_external_drain_active", False)`（或将 pending 重新注入统一守卫路径）；补“drain 激活时 pending follow-up 不启动”的测试。
- **来源/分类**：本 diff 引入（R-06 二轮硬化）；功能 + 安全（更新静默保证）。

### P1-4 Cron `jitter_seconds` 在每分钟 cron 上静默跳过槽位

- **位置**：[occurrences.py](/Users/simon/workspace/intellect-agent/cron/occurrences.py#L124-L136)（`bound = min(max_jitter, grace - 60)`）、[occurrences.py](/Users/simon/workspace/intellect-agent/cron/occurrences.py#L159-L176)（`elapsed < offset` 则 hold）、[jobs.py](/Users/simon/workspace/intellect-agent/cron/jobs.py#L1122-L1131)（hold 期间 `next_run_at` 保持旧槽位）、[scheduler.py](/Users/simon/workspace/intellect-agent/cron/scheduler.py#L1933-L1943)（执行后 `advance_next_run` 从当前 now 算下一次）。
- **问题**：offset 上限只按 `grace - 60` 截断，未考虑相邻 occurrence 间隔。`* * * * *` 的 grace 为 120s（`_compute_grace_seconds` 下限），因此 bound=60s，而槽位间隔也是 60s。若被 hold 到下一分钟才执行，`advance_next_run` 从当前时间计算下一个 cron 时刻，直接跳过下一槽位。
- **触发/影响**：任何 `* * * * *` 且开启 `jitter_seconds>0` 的任务都会以约 1/3 概率丢槽位（延迟槽位吞掉下一槽位）；调度器无错误日志，显示 `next_run_at` 正常推进。
- **证据（主评审用实际函数仿真）**：固定 salt，槽位 09:00，ticker 每分钟 +30s，`jitter_seconds=3600`（被截为 60），10 个槽位实际仅在 09:01:30、09:03:30、09:04:30、09:06:30、09:07:30、09:08:30、09:09:30 触发，共 **7 次**，跳过 09:01/09:03/09:06 等槽位。现有测试只验证单槽位 +61s 不丢，不覆盖连续槽位。
- **修复建议**：offset 上限同时受“到下一 occurrence 间隔 - 安全余量”约束；对周期 ≤ tick 的 cron 禁用或拒绝 jitter；按槽位而非依赖当前 `now` 的 grace 计算确定性上限；补“连续多槽位不丢”的仿真测试。
- **来源/分类**：本 diff 引入（R-05）；功能。

### P1-5 state 消息注入 `message_uid` 后，旧版已导入 CLI 会话的刷新与工具元数据补齐失效

- **位置**：[models.py](/Users/simon/workspace/intellect-agent/webui/api/models.py#L2337-L2342)（`_state_messages_via_session_db` 现在给每条 state 消息加 `message_uid`）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L15486-L15499)（`_normalize_message_for_import_refresh` 只 pop `timestamp/_ts`）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L15523-L15560)、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L15597-L15615)（import refresh 逻辑）。
- **问题**：升级前导入的 sidecar 消息没有 `message_uid`，而 `get_cli_session_messages()` 现在返回的 fresh 消息带 UID；逐条 dict 比较永不相等。`_is_messages_refresh_prefix_match` 与 `_is_cli_tool_metadata_enrichment` 均返回 False，import handler 不更新旧 sidecar。
- **触发/影响**：升级前已导入的 CLI 会话在 state.db 新增消息或补充 tool 元数据后，WebUI 点击导入/刷新不更新；用户长期看到陈旧转录。新导入的会话因 sidecar 也保存了 UID 不受影响，因此是跨版本迁移回归；无底层数据丢失。
- **证据（主评审隔离复现）**：`existing` 无 UID、`fresh` 仅多 `message_uid` 时，`_is_messages_refresh_prefix_match` 由 True 变 False；旧的 assistant/tool 行无 UID、fresh 带 UID 时 `_is_cli_tool_metadata_enrichment` 同样 False。
- **修复建议**：`_normalize_message_for_import_refresh` 显式 `pop("message_uid", None)`（或比较双方统一字段白名单）；审计其他基于消息 dict 相等的比较点（见 P2-13）；补“旧 sidecar + 带 UID 的 state 消息”回归测试。
- **来源/分类**：本 diff 引入（R-07）；功能回归。

---

## 4. P2 发现

### P2-1 Kanban dispatcher 与 `/kanban` 未接入外部 drain，worker 也不在 drain 跟踪范围

- **位置**：[infrastructure_handlers.py](/Users/simon/workspace/intellect-agent/gateway/infrastructure_handlers.py#L44-L46)（阻断命令集合仅含 queue/steer/background/review/retry）、[infrastructure_handlers.py](/Users/simon/workspace/intellect-agent/gateway/infrastructure_handlers.py#L2245)（`_kanban_dispatcher_watcher`）、[infrastructure_handlers.py](/Users/simon/workspace/intellect-agent/gateway/infrastructure_handlers.py#L2688-L2700)（每 tick 调 `_auto_decompose_tick`/`_tick_once`）、[command_handlers.py](/Users/simon/workspace/intellect-agent/gateway/command_handlers.py#L435)（`/kanban` handler）、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L4613)（命令分发）。
- **问题**：外部 drain / update 期间 `/kanban` 仍可执行，内嵌 dispatcher 仍每 tick 派生 kanban worker（`Popen` 独立进程）并运行 auto-decompose 辅助 LLM；这些 worker 不在 `_running_agents` 或 `_background_work_tasks`，shutdown/update drain 不会等待。
- **触发/影响**：启用 kanban（`dispatch_in_gateway` 默认 true）的用户执行 drain/update 时，仍有新 agent worker 启动并在后台运行；与 cron ticker 已接入 drain gate 的行为不一致。
- **证据**：drain 相关代码无 kanban 检查；dispatcher watcher 与 `/kanban` handler 均未读取 `_external_drain_active`。
- **修复建议**：dispatcher 循环与 `/kanban` 写/派发操作接入统一 drain gate（可复用 `_CronTickerDrainGate` 思路）；明确并跟踪在跑 kanban worker 的等待/中断策略。
- **来源/分类**：本 diff 引入（R-06 覆盖缺口）；功能 + 安全。

### P2-2 drain marker 读取/过期计算不健壮，状态接口 fail-open 且 CLI 可能无法 drain/cancel

- **位置**：[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py#L239-L251)（`read_text` 只捕获 OSError，未捕获 `UnicodeDecodeError`）、[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py#L296-L305)（极端 `requested_at` 在 `datetime.fromtimestamp`/ISO 计算抛 `ValueError`/`OverflowError`）、[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L102-L114)（`_safe_drain_state` 异常返回 `draining=False`，实为对 drain 的 fail-open）、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L9223-L9231)（watcher 异常保留旧状态）、[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5343-L5350)（status 直接调 `drain_status`，无异常保护）。
- **问题与影响**：
  1. marker 为非 UTF-8 字节：`read_drain_request`/`drain_status`/`drain_requested` 全部抛 `UnicodeDecodeError`；control socket 捕获后返回 `draining=false`，status 可能报错；CLI `drain`/`drain-cancel` 在内部先读 marker，正常命令无法覆盖/清理，只能手工删文件。
  2. `requested_at` 为极端未来时间（时钟回拨/手工/同步文件）：`drain_status` 抛 `ValueError: year 10000 is out of range`；即使不抛，未来时间使 `age` 为负，可绕过 max-age（1h 上限）。
  3. readonly/权限 OSError 在 `read_drain_request` 被视为“无 marker”，也是 fail-open。
- **证据（主评审隔离复现）**：写入 `b'\xff\xfe{"action":"drain"}'` 后三个读取函数均抛 `UnicodeDecodeError`；写入 `requested_at="9999-12-31T23:59:59+00:00"` 后 `drain_status` 抛 `ValueError: year 10000 is out of range`。
- **修复建议**：读取/解析/时间计算统一捕获 `UnicodeDecodeError/ValueError/OverflowError/OSError`；限制文件大小与字段长度；拒绝/钳制未来时间；损坏或不可读但存在的 marker 应在 status 明确报异常并按 mtime/存在性 fail-safe，同时允许 `drain-cancel`/`drain-request` 无条件覆盖或清理。watcher/cron drain 检查异常时倾向保持 drain，而非放行。
- **来源/分类**：本 diff 引入（R-06）；功能 + 安全。

### P2-3 drain marker 写入跟随符号链接，可覆盖任意同用户文件；权限未显式收紧

- **位置**：[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py#L471)（`atomic_json_write`）、[utils.py](/Users/simon/workspace/intellect-agent/utils.py#L61-L82)（`atomic_replace` 有意解析并保留符号链接）。
- **问题**：`.drain_request.json` 若为符号链接，`write_drain_request` 会跟随链接覆盖目标文件，marker 本身仍是链接；现有 marker 的权限由 `_preserve_file_mode` 保留（可能 0644），新建父目录默认 0755。
- **触发/影响**：被同步/备份恢复的 profile、本地同用户攻击者在任一被 fan-out 的 home 放置 `marker -> 目标文件`，一次 drain/update 预 drain 即把目标文件覆盖为 drain JSON；marker 权限过宽可泄露 principal/reason 等运行信息。
- **证据（主评审隔离复现）**：创建 `victim.txt` 与 `marker -> victim.txt` 后调用 `write_drain_request`，`victim.txt` 内容变为 drain JSON，`marker.is_symlink()` 仍为 True。评审子代理另验证预置 0644 marker 会保持 0644，fresh marker 为 0600。
- **修复建议**：运行态 marker 不使用“保留 symlink”的写策略：拒绝 `is_symlink()`/非普通文件，使用不跟随符号链接的原子替换并显式 `mode=0o600`，父目录 0700；补 symlink 攻击测试。
- **来源/分类**：本 diff 引入（R-06）；安全。

### P2-4 drain 状态竞态：stale owner 清理 TOCTOU 与 watcher 旧快照覆盖新状态

- **位置**：[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py#L362-L390)（重读比对 `requested_at`/`owner_pid` 后 `unlink`）、[drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py#L411-L413)（每次 `drain_status` 默认触发清理）、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L9223-L9241)（先读 marker 再读 runner 标志，两步无锁，随后 `_apply_external_drain_state(active)`）、[infrastructure_handlers.py](/Users/simon/workspace/intellect-agent/gateway/infrastructure_handlers.py#L186-L225)（on_change 同步改状态）。
- **问题/影响**：
  1. `_clear_stale_owner_marker` 的比较与 `path.unlink()` 之间可被另一个进程原子替换为新 active marker，随后被误删；新 drain 请求看似成功却未生效；重读遇 `FileNotFoundError` 返回 True 还会误报 `stale_owner_marker_cleared=true`。
  2. watcher 读到旧 `active=False` 后，socket `drain-request` 通过 on_change 将 runner 置为 True，watcher 读取到 `current_active=True` 后仍以旧 `active=False` 覆盖，短暂解除刚生效的 drain；反向 cancel 也会被旧 `active=True` 重新置位。
- **证据**：代码路径明确；评审子代理以确定性交错复现 watcher 应用序列 `[True, False]`、最终 flag=False（marker 仍激活）。TOCTOU 为代码级证明，未做真实多进程压测。
- **修复建议**：drain 状态迁移加锁/世代号；清理使用文件锁+锁内校验，或先 rename 到临时文件再校验内容，被替换则恢复；仅在实际 unlink 成功时报告 cleared；watcher 必须以锁内最新 marker/版本为准，on_change 携带目标代际，过期快照不得覆盖新状态。
- **来源/分类**：本 diff 引入（R-06）；功能 + 安全。

### P2-5 update drain 所有权“检查—写入/取消”非原子，可覆盖或误删用户 drain

- **位置**：[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5672-L5694)（先 `drain_status` 判断，再 `request_gateway_drain`）、[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5770-L5797)（先读 marker 比对 `requested_at`，再无条件取消；异常分支未经校验直接 `cancel_drain`）。
- **触发/影响**：
  - begin 阶段两步之间插入的用户 drain 会被 updater 覆盖；返回 `already_draining=True` 后被归入 `already`、不纳入 `owned` 清理，输出“leaving existing drain untouched”与实际不符，用户 drain 最终因 updater owner 退出而自动释放；
  - end 阶段比对通过后、取消前插入的新用户 drain 会被删除；异常清理分支无条件取消，可能删除别人 marker；
  - 并发两个 updater 也会互相覆盖/丢失 drain。
- **证据**：评审子代理以确定性交错在临时目录复现 begin 覆盖用户 marker（最终 `owned=[]` 且输出“untouched”）与 end 删除新用户 marker。
- **修复建议**：为取消增加条件参数（`expected_requested_at`/`expected_owner`），在锁内校验后删除；begin 使用条件创建或写后回读确认归属；异常清理仅清理已验证归属的 marker；补并发竞态测试。
- **来源/分类**：本 diff 引入（R-06）；功能 + 安全。

### P2-6 gateway 后台任务超时取消只取消 asyncio 包装，同步 agent 线程继续运行且无取消通知

- **位置**：[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py#L332-L374)（`_cancel_background_work_tasks` 只 `task.cancel()`/等待）、[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py#L528-L566)（`run_sync` 在 executor 线程运行同步 `AIAgent.run_conversation`）、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py#L3300-L3325)（shutdown drain 超时后调度取消）。
- **问题/影响**：`task.cancel()` 只终止等待 Future 的协程，不停止线程内 AIAgent/工具；`except Exception` 不捕获 `CancelledError`，用户收不到取消通知，任务表 `_on_done` 却立即移除，后续 `_active_background_work_tasks` 看不到它。drain 超时后 gateway 进入 adapter 断开/DB 关闭流程时，线程仍可能调用 LLM/工具并访问已关闭资源，或进程退出等待非 daemon 线程。
- **证据**：代码路径明确；评审复现代码阅读确认 `run_in_executor` 取消语义不终止 `run_sync`。
- **修复建议**：保存可中断的 agent/取消事件，取消时调用 `agent.interrupt()`/工具取消并给用户明确“drain 超时取消”消息；评估改用可终止子进程或 daemon 执行器；补取消后线程终止/资源释放测试。文档已承认线程不可强杀，但当前无中断与通知仍不安全。
- **来源/分类**：本 diff 引入（R-06 二轮后台任务跟踪）；功能 + 安全。

### P2-7 catalog 安装把临时 `auth: oauth` 持久化到磁盘整个探针期间，崩溃/并发会留下半成品

- **位置**：[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py#L792-L808)（先 `save_config` 写含 `auth: oauth` 的配置，`finally` 才清理）、[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py#L554-L575)（探针从磁盘 `installed_servers()` 重读）。
- **问题/影响**：OAuth 浏览器授权可等待约 300s；期间其他 gateway/会话读到无 token 的 `auth: oauth`，可能触发额外 OAuth/挂起；SIGHUP/SIGKILL/断电时 `finally` 不执行，永久残留；安装过程多次全量读改写 config，跨进程无锁，可能覆盖并发配置修改。
- **证据**：现有测试 `_capture_probe` 读取磁盘并断言探针期间 `seen["auth"] == "oauth"`；异常测试只覆盖 Python 异常，不覆盖信号终止。
- **修复建议**：探针直接使用内存中的 `server_cfg`（传含 `auth=oauth` 的副本给 `_probe_single_server`），不先落盘临时标记；如必须落盘，使用独立 pending 标记并在启动时清理 stale marker，最终状态一次原子写入；补 SIGTERM/SIGHUP 与并发读取测试。
- **来源/分类**：本 diff 保留/部分修复（R-02）；功能 + 安全。

### P2-8 `mcp login` 回写 marker 不复核 URL/headers；URL 内嵌凭据可进入 OAuth 并回显

- **位置**：[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L758-L766)（仅用初始 `auth`/headers 做守卫）、[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L295-L319)（`_ensure_oauth_auth_marker` 重新加载后无条件写 `auth="oauth"`）、[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L798-L818)（失败提示打印完整 `url`）。
- **问题/影响**：
  1. 探针等待可达 300s；期间配置被并发修改（新增 headers、`auth: header` 或改 URL）时，`_ensure_oauth_auth_marker` 仍会给当前条目写 `auth: oauth`，绕过“非 OAuth/header 服务器不可改写”的限制；也可能给新 URL 打上无 token 的 OAuth 标记。
  2. 静态凭据放在 URL userinfo 或 query（无 `auth`/`headers`）时守卫放行；OAuth 探索后失败提示把含明文凭据的完整 URL 打印到终端/日志。
- **证据**：代码路径；评审子代理实验确认 `mcp login` 对 userinfo URL 进入 OAuth 探针，失败提示包含完整 URL。
- **修复建议**：`_ensure_oauth_auth_marker(name, expected_url)` 写入前重新校验当前 entry 的 URL 与探针 URL 一致、无 headers、无其他 auth；守卫拒绝 userinfo/query 携带静态凭据（或显式 `--force`）并对所有 URL 输出脱敏（隐藏 userinfo 与敏感 query）。
- **来源/分类**：本 diff 引入（R-02 二轮 login 放宽）；安全 + 功能。

### P2-9 多个 OAuth server 共享模块级 `_oauth_port`，后构建 provider 覆盖前一个回调端口（既有）

- **位置**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L94-L96)、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L965-L983)（每次 `_configure_callback_port` 改写全局）、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L793-L812)（`_wait_for_callback` 只绑定全局端口）、[mcp_oauth_manager.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth_manager.py#L438-L452)（每个 server 独立构建 provider）。
- **触发/影响**：配置 ≥2 个 OAuth server 时，A 的 redirect_uri 用端口 PA，构建 B 后全局 `_oauth_port=PB`；A 发起授权时浏览器回 PA，而 `_wait_for_callback` 监听 PB，A 授权超时失败或与 B 回调互相干扰。
- **证据**：评审子代理依次构建 `alpha`/`beta`，观察到 alpha redirect_uri 端口 58649、beta 58650，而全局端口为 58650；代码注释本身也标注 #5344 根因未解。
- **修复建议**：将回调端口放入 provider/context 或 `ContextVar`，不共享模块全局；`_wait_for_callback` 从当前 provider 读取；补多 provider 并发授权测试。
- **来源/分类**：既有（HEAD 已存在），非本 diff 引入，但与 R-02 强相关，建议一并修复。

### P2-10 R-03：同内容 `replace` 仍被判为 changed 并通知外部 memory provider

- **位置**：[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L410-L466)（`replace` 未检测 no-op）、[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L536-L575)（`_simulate_replace` 同样）、[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L990-L1022)（`committed_memory_write_events`）。
- **问题/影响**：`replace(old_text, new_content)` 在新内容与条目前后完全相同时仍返回 `success=True` 且无 `unchanged`，batch 中也不写入 `unchanged_operations`；bridge 因此向外部 provider 发送 `on_memory_write("replace", ...)`，违反 [batch 手册](/Users/simon/workspace/intellect-agent/docs/hermes-ref-batch-manual.md#L28)“确实改变内容的 add/replace 才通知、unchanged 不通知”的契约，合并型 provider 可能重复写入/刷新版本。
- **证据（主评审隔离复现）**：`store.add('memory','Fact A')` 后 `store.replace('memory','Fact A','Fact A')` 返回 `{'success': True}` 无 `unchanged`；`committed_memory_write_events` 返回 `[{'action':'replace','target':'memory','content':'Fact A'}]`。
- **修复建议**：在 `replace` 与 `_simulate_replace` 中，若替换后文本与 `entries[idx]` 完全相同，返回 `unchanged=True`，不加入 `changed_targets`，batch 写入 1-based `unchanged_operations`；补单/批同内容 replace 测试。
- **来源/分类**：本 diff 引入/未补齐（R-03）；功能契约。

### P2-11 R-04：`tool_attempts` 无清理/级联，长期无界增长且会话删除后残留

- **位置**：[schema.py](/Users/simon/workspace/intellect-agent/state/schema.py#L471-L484)（新表无 FK/保留策略）、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L2517-L2617)（只 insert/update/list/mark）、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L3673-L3683)（clear_messages）、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L3712-L3800)（delete_session/prune_sessions 只删 messages/sessions）。
- **触发/影响**：每次持久化工具调用（含只读工具及嵌套直接调用）新增一行，finished 行永不清理；用户删除会话、自动 prune、清空消息后仍保留 `session_id/tool_name/tool_call_id` 与时间；长期 gateway/CLI 的 state.db 无界增长，每次工具调用增加同步 SQLite 写事务。
- **证据**：主评审与评审子代理的临时 DB 实验均确认 `delete_session`/`prune_sessions`/`clear_messages` 后 attempts 行仍在；全仓 `tool_attempts` 仅上述读写与 resumenote 查询，无清理路径。
- **修复建议**：`delete_session`/`prune_sessions`/`clear_messages` 同步删除对应 attempts（或加 FK + 开启外键并 `ON DELETE CASCADE`）；增加按年龄/status 的保留清理；评估是否仅对可能有副作用的工具记录，或异步批量写入以降低开销。
- **来源/分类**：本 diff 引入（R-04）；质量 + 隐私 + 性能。

### P2-12 R-04：attempt 在工具结果落库前标记 `finished`，崩溃窗口丢失“结果未知”保护

- **位置**：[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L487)（并发 `_run_tool` finally 中 finish）、[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L1178-L1183)（顺序路径 handler 返回后立即 finish）、[run_agent.py](/Users/simon/workspace/intellect-agent/run_agent.py#L1482-L1494)、[run_agent.py](/Users/simon/workspace/intellect-agent/run_agent.py#L1566-L1570)（结果消息真正落库在 turn 结束 `_persist_session` → `_flush_messages_to_session_db`）、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L2571-L2598)（恢复查询只查 `status='started'`）。
- **问题/影响**：handler 已产生副作用并返回，attempt 立刻标 `finished`，但工具结果 message 尚在内存，需到 turn 结束才持久化；若进程在两者之间崩溃，attempt 不是 `started`，恢复提示不会警告“结果未知”；模型/用户可能重新执行已生效的写文件/发消息等操作。
- **证据**：代码执行顺序明确；`list_unresolved_tool_attempts` 仅筛选 `status='started'`；评审子代理核对 `_persist_session` 仅在 turn 结束/异常路径调用。
- **修复建议**：将 attempt 完成绑定到工具结果消息持久化之后，或引入 `handler_returned`/`result_committed` 两阶段状态，未 committed 的行在恢复提示中同样视为结果未知；补“handler 返回后、结果落库前崩溃”的测试。
- **来源/分类**：本 diff 引入（R-04）；安全语义 + 功能。

### P2-13 R-07：给 state 消息加 `message_uid` 破坏消息合并相等判定，等时间戳消息被重排（含 fork）

- **位置**：[models.py](/Users/simon/workspace/intellect-agent/webui/api/models.py#L2337-L2342)、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L2493-L2513)（`raw_sidecar_messages != cli_messages` 后按 `(timestamp, role, content)` 排序合并）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L6345-L6389)（GET `/api/session` 使用）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L8231-L8233)（fork 使用）。
- **问题/影响**：`get_cli_session_messages()` 现在返回带 `message_uid` 的消息，而 sidecar 原文通常没有（或仅在应用 UID 后传给合并的副本），导致原本“原文相等”的快捷分支失效，进入排序合并分支；只有时间戳相等时，排序键回退到 role/content，会改变原始顺序；fork 走同一合并并持久化结果。文档注释“tagging never changes which transcript wins”已不成立。
- **证据（主评审隔离复现）**：sidecar `[user@100, assistant@100]` 与无 UID 的 cli 合并得到 `['user','assistant']`；cli 仅多 UID 时合并得到 `['assistant','user']`。
- **修复建议**：比较前剥离 `message_uid`（或使用统一规范化副本）；合并排序增加原始序号/稳定偏置，仅在确有重复时去重排序；补 messaging 会话同时间戳消息与 fork 顺序测试。
- **来源/分类**：本 diff 引入（R-07）；功能。

### P2-14 R-07：importable 前缀闭合判断漏掉 `cli_close` 续链，边界页可能提前收敛

- **位置**：[agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py#L286-L337)（第 333 行只判断 `end_reason == "compression"`）、[agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py#L396)（投影却同时处理 `{'compression','cli_close'}`）、调用处 [agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py#L612-L627)、[agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py#L760-L766)。
- **问题/影响**：`_is_continuation_session` 与投影都将 `cli_close` 视为续链，但闭合判断只检查 compression 根是否有续子。若 `cli_close` 根位于已抓取前缀、其续子位于后续页（例如旧库 `ended_at` 为空或时间戳/边界异常时），前缀被误判“已闭合”，在 `limit` 达标时提前 break，返回旧根行（旧 id/旧 message_count/旧 last_activity）而非合并后的 tip；用户导入只得到旧段，丢失后续内容。
- **证据（主评审直接调用复现）**：`_importable_session_raw_prefix_is_closed([cli_close_root])` 返回 `True`，而 `_project_agent_session_rows([cli_close_root, child])` 会把根折叠为 child；评审子代理在临时 DB 中复现了 profile/legacy 两条路径的错误结果。
- **修复建议**：闭合判断把 `cli_close` 与 `compression` 一并纳入（或直接复用 `_is_continuation_session` 判定续子）；补 `cli_close` 跨页边界测试。
- **来源/分类**：本 diff 引入（R-07）；功能（边界页数据正确性）。

### P2-15 R-07：置顶会话不再保证首屏可见，服务端游标排序不含 pinned

- **位置**：[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L6765)（合并后按 `_webui_session_cursor_key` 排序，覆盖 pinned-first）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L6876-L6883)（分页切片）、[models.py](/Users/simon/workspace/intellect-agent/webui/api/models.py#L2463)、[models.py](/Users/simon/workspace/intellect-agent/webui/api/models.py#L2509)（原 `all_sessions` pinned-first 排序）、[sessions.js](/Users/simon/workspace/intellect-agent/webui/static/sessions.js#L4065-L4078)（前端只在已加载 `sessions` 上分 Pinned 组）。
- **问题/影响**：会话数 > 默认分页（50）时，较早的置顶会话不在首屏，前端只对已加载行分组，用户需多次 Load more 才能看到置顶会话，可能误以为置顶丢失；`focus_session` 只补当前活动会话，不补置顶。
- **证据**：代码路径；`_webui_session_cursor_key` 仅返回 `(_session_sort_timestamp, sid)`；无服务端或前端额外拉取 pinned 的路径。
- **修复建议**：服务端排序键纳入 `pinned`（游标 scope/键同步），或像 focus 一样在首屏额外补回 pinned 行并由客户端去重；补 >50 会话 + 旧置顶会话回归测试。
- **来源/分类**：本 diff 引入（WebUI 分页）；产品质量/UX 回归。

### P2-16 R-08：snapshot 在 pre-request guard 之前发出，违反“未真正发请求不 emit”的契约

- **位置**：[conversation_loop.py](/Users/simon/workspace/intellect-agent/agent/conversation_loop.py#L1130-L1162)（在调用 API helper 前发出 snapshot）、[chat_completion_helpers.py](/Users/simon/workspace/intellect-agent/agent/chat_completion_helpers.py#L177-L193)（`_check_stale_giveup` 在发请求前抛 RuntimeError）、[chat_completion_helpers.py](/Users/simon/workspace/intellect-agent/agent/chat_completion_helpers.py#L1719-L1722)（streaming 入口同样先检查 give-up 与 `_interrupt_requested`）。
- **问题/影响**：连续 stale 达到上限时，helper 入口直接抛出、完全不触网，但循环已发出 snapshot 并递增 attempt；中断请求在入口拒绝时同样如此。observability/成本统计把 guard 拒绝计为真实请求尝试，`attempt_number` 语义失真；与 [hardening 手册](/Users/simon/workspace/intellect-agent/docs/hermes-ref-hardening-manual.md#L67) 及类 docstring“被 guard 拦截、未真正发请求的尝试不发”不符。
- **证据**：评审子代理实验设置 `_consecutive_stale_streams=5`，3 次尝试均在发请求前被 guard 拒绝，但 RecordingEngine 收到 3 个 snapshot（`attempt=1,2,3`）。
- **修复建议**：把 snapshot 延后到 helper 内所有 pre-request guard 之后、真正创建客户端/发起请求之前（helper 接受 on_before_request 回调）；或循环层显式排除已知 guard；补“guard 拒绝零 snapshot”测试。
- **来源/分类**：本 diff 引入（R-08 二轮）；功能契约 + 可观测性。

---

## 5. P3 与加固建议（分组）

### 5.1 Gateway / drain

- **`gateway_mode` 跳过所有 gateway 的外部 drain**：[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5635-L5644)、[main.py](/Users/simon/workspace/intellect-agent/intellect_cli/main.py#L10037-L10041)。`/update` 触发时其它 profile gateway 在 git/更新阶段仍接新回合；已文档化，但多 profile 场景存在静默窗口。建议仅排除当前 home/PID，其余 gateway 仍写 marker（owner 失效自动释放已可缓解残留）。
- **CLI 仅按 `ok` 判 drain 成功**：[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5482-L5493)。owner 已死时 `request_drain` 可返回 `ok=true, draining=false`；CLI 打印成功并返回 0。建议要求 `draining is True` 或写前校验 owner 存活。
- **`gateway status` 输出 marker 字段未清洗**：[gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py#L5385-L5409)。损坏/同步来的 marker 中 `principal`/`reason` 可含 ANSI 转义或换行；建议显示前重新校验/截断/去控制字符，写入入口也做校验。
- **control socket 加固空间**：[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L315-L356)、[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L250-L277)。0600、64KB、8 并发与请求校验均落实（见 §6）；但无 peer UID 校验、父目录默认 0755、单连接 recv timeout 每次重置可被慢客户端占满 8 槽位。建议创建 home 时 0700，必要时加 `SO_PEERCRED` 与总 deadline。
- **E2E 驱动脚本护栏**：[r06-updater-driver.py](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-updater-driver.py#L310-L327) 无“必须隔离 home”硬断言，手工指向真实 `INTELLECT_HOME` 会对真实 gateway 写 marker；[r06-multiprocess-e2e.py](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py#L342-L366) 的 `_stop_pid` 只查存活不校验 cmdline/start_time，PID 复用可能误杀。建议加隔离断言与进程身份校验；环境清洗采用白名单而非仅后缀删除。
- **E2E 覆盖边界**：R-06 多进程脚本证明了 socket/CLI/state 层（47 assertions 已核实），但未覆盖真实消息拒收、queued follow-up、kanban、background 实际任务、`_cmd_update_impl` 与 git/pip 步骤；对“R-06 全链路通过”的宣传需限定范围（README 已部分说明）。

### 5.2 OAuth / MCP

- **`_oauth_tokens_present` fail-open**：[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L262-L268) 任意异常返回 `True`，使 marker 保留/回写、catalog 误判；应 fail-closed 或区分“异常未知”。`_drop_oauth_auth_without_token` 对 `auth` 精确比较 `"oauth"`（[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py#L287)），与运行时 `.lower()` 不一致。
- **回调端点既有加固项**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L684-L705) 将 `error` 未转义写入 HTML（反射型 XSS）；不校验 path；`handle_request` 只处理一个任意请求即结束（favicon/探测可令真实回调失败并等待 300s）；绑定失败被报为 timed out。建议 `html.escape`、仅接受 `/callback`、循环处理直至超时/完成、区分绑定错误。
- **catalog 卸载不清理 OAuth 凭据**：[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py#L833-L854) 只删配置/目录，token/client/meta 残留；建议调用 manager/token storage 清理。
- **文件名碰撞/破坏性 remove**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L128-L130) 将 `a.b`/`a_b` 等映射同一文件；`mcp remove`/`login` 删除不校验绑定，可能清掉另一 server 的凭据；建议 key 加短 hash 或记录 owner。
- **URL 绑定归一化边界**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L180-L185) 将 `/mcp` 与 `/mcp/` 视为同一绑定，若同源不同 path 路由到不同租户/服务则与“path 区分端点”的注释相矛盾；建议明确评估并保留尾斜杠差异或文档化。
- **provider-mediated OAuth 假设**：[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py#L478-L485) 假定 `auth.provider` 条目不需要 MCP token，但 `_build_server_config` 仍写 `auth: oauth`，运行时只有原生 OAuth 分支；当前无此类 manifest，属潜在不一致。
- **URL 凭据/日志残余**：[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L358-L370)、[mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py#L447-L455) 等把归一化 URL（含 userinfo/query）写日志；`intellect_resource` 也持久化完整 URL。现有全局脱敏不覆盖所有 userinfo/query key；建议日志只打印 scheme+host+path，显式脱敏。

### 5.3 R-04 工具尝试

- **resume note 时机与范围**：[tool_attempts.py](/Users/simon/workspace/intellect-agent/agent/tool_attempts.py#L244-L256) 在返回提示前即 `mark_tool_attempts_notified`；若本轮在模型看到提示前失败，下次不再提示；仅 gateway `resume_pending` 注入（[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py#L3123-L3136)），`limit=20` 且截断数量未提示。建议通知后移到消息确认送达/模型成功读取后，或记录 turn 可重试；报告截断数量。
- **顶层 executor 为“校验失败”调用写 attempt**：[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L301-L323)、[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L819-L835) 在 registry/dispatch 校验前写行；未知工具或畸形 Tool Search bridge 会留下 `finished/error` attempt，与 [hardening 手册](/Users/simon/workspace/intellect-agent/docs/hermes-ref-hardening-manual.md#L42)“校验失败 → 不记录不执行”不一致；建议先校验可 dispatch 再写。
- **并发批次取消/超时留下 `started` attempt**：[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L301-L323)、[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py#L545-L569)。未运行 future 被 cancel 后不会执行 finish，后续恢复提示把这些确定未启动调用描述为“可能已启动”；建议取消时标记 `cancelled/not_started` 或删除行；文档已将保守 started 列为边界，但可进一步收敛。
- **`_run_async` 线程 ContextVar 传播缺口**：[model_tools.py](/Users/simon/workspace/intellect-agent/model_tools.py#L109-L161) 在已有 event loop 时另起 ThreadPoolExecutor 执行 async 工具，未显式传播 attempt ContextVar；当前内置 async handler 未发现嵌套直接调用，插件 async 工具可能受影响。

### 5.4 R-08 Context 契约

- **`fallback_used=True` 时 `success` 仍可为 True**：[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py#L174-L176) 声明 fallback 应 `success=False`，但公式（[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py#L524-L529)）未包含 `not fallback_used`；内置 compressor 通常同时设 failure_reason，第三方/直接构造会误报成功。建议将 `not fallback_used` 纳入 success 或强制 fallback 必须伴随 failure_reason。
- **后压缩阶段异常/慢 hook 持锁风险**：[conversation_compression.py](/Users/simon/workspace/intellect-agent/agent/conversation_compression.py#L995-L1019) 在 `_release_lock()` 前执行 outcome 实参求值与 hook；[conversation_compression.py](/Users/simon/workspace/intellect-agent/agent/conversation_compression.py#L81-L103) 的 `getattr(engine, "get_last_compaction_summary", None)` 在 try 外，第三方 engine 用 property/`__getattr__` 抛错即可让异常逃出并泄漏压缩锁；慢 hook 延长锁占用。建议整段后轮转逻辑加 finally 释放锁，outcome 构造/hook 全量 try/except 并尽量移出锁。
- **脱敏字段白名单不完整**：[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py#L379-L386) 的 `tool_call_id`/`tool_call_names`、[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py#L553) 的 `focus_topic` 未经 `_redacted_*`；与 TurnSnapshot “secret-free”（[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py#L101-L104)）及 R-08 安全预期不完全一致。建议统一脱敏/限长，或明确这些字段不属于 secret-free 承诺。
- **SDK/stream 内部重试计一次 attempt**：属设计边界（文档已说明）；若后续需要精确成本审计，应在更底层打点。

### 5.5 R-03 / R-05

- **Memory 多 target batch 原子性限制**：[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L348-L356)、[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L717-L726)：先 `_set_entries` 全部 target，再逐个 `save_to_disk`；前一个已落盘、后一个失败时，回滚只恢复内存，磁盘二者不一致。`committed_version`（[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L321-L329)、[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py#L1049-L1056)）直接读可变内存 entries 且未持锁，并发下可能读到未提交中间版本。建议两阶段临时文件/备份恢复，或锁内基于已提交快照计算版本。
- **Cron spread salt 首建竞态**：[occurrences.py](/Users/simon/workspace/intellect-agent/cron/occurrences.py#L51-L66) 用 `O_EXCL` 创建空文件后写入，并发读者见文件存在立即读取可能得到空 salt；若创建者在写入前崩溃会永久为空。建议临时文件+原子 rename，或空 salt 重试/自愈。

### 5.6 R-07 / WebUI

- **messaging 去重重排与游标键不一致**：[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L2869-L2914) 最终只按 `_session_sort_timestamp` 稳定排序，会把 messaging 行排到同时间戳非 messaging 行之后，破坏 `(_session_sort_timestamp, sid)` keyset 顺序；等时间戳边界可能永久漏会话。建议去重后再按 `_webui_session_cursor_key` 排序，或排序键包含 sid。
- **伪造/超大游标触发未捕获 `OverflowError`（500 而非 400）**：[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L356-L364)（`float(value)` 未捕获 OverflowError）、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L371-L377)（after_id 无上限）、[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L2715-L2720)、[adapter.py](/Users/simon/workspace/intellect-agent/plugins/platforms/api_server/adapter.py#L1567-L1577)、[adapter.py](/Users/simon/workspace/intellect-agent/plugins/platforms/api_server/adapter.py#L1719-L1766)。建议 `_cursor_float` 捕获 OverflowError→ValueError，after_id 限制 0..2**63-1，adapter 捕获 ValueError/OverflowError/TypeError 返回 400。
- **游标未绑定 session/scope**：[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L2657-L2725)、[adapter.py](/Users/simon/workspace/intellect-agent/plugins/platforms/api_server/adapter.py#L1543-L1566)。message cursor 无 session_id、session cursor 无 source/include_children 过滤指纹；跨会话/跨过滤复用会静默返回空/跳数据（非越权，SQL 仍过滤）。建议绑定指纹并返回 400。
- **`limit=0` 游标契约不一致**：[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L1861-L1866)、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L2055)、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py#L2153-L2170)、[adapter.py](/Users/simon/workspace/intellect-agent/plugins/platforms/api_server/adapter.py#L1541)。`limit=0` 允许且返回 `has_more=true, next_cursor=null`；建议拒绝 limit<1 或强制 has_more=false。
- **前端刷新循环缺 generation/seenCursors**：[sessions.js](/Users/simon/workspace/intellect-agent/webui/static/sessions.js#L2700-L2729) 最多 128 次串行请求且不检查 `_gen`/scopeKey/重复游标；切换筛选后旧请求可能继续放大，服务端异常重复游标会打 128 次。建议循环内校验代际/scope 并记录 seenCursors。
- **`msg_before_uid` 锚点失效后前端只 warn**：[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L2439-L2442) 返回 400；[sessions.js](/Users/simon/workspace/intellect-agent/webui/static/sessions.js#L1738-L1745) catch 仅 console.warn，`_messagesTruncated` 保持 true、`_oldestIdx` 不变，下次触顶重复失败。建议捕获 400 后回退数字 `msg_before`/重置或提示刷新。
- **sidecar 已有 `message_uid` 未校验唯一/脱敏安全**：[routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py#L2358-L2372) 原样保留已有 UID，不检查重复；响应脱敏会遍历并可能改写含敏感模式的 UID（[helpers.py](/Users/simon/workspace/intellect-agent/webui/api/helpers.py#L427-L463)），客户端回传后可能无法定位。建议对已有 UID 做唯一性冲突处理与安全字符校验/不脱敏保留策略。
- **importable 前缀闭合对非续链父过保守**：[agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py#L317-L332) 对任何缺失父、父 source 非空且未排除的行返回“未闭合”，不验证父子是否为续链；每行触发一次 `_lookup_parent`（无缓存），可能迫使循环抓完所有页并产生大量点查。建议缓存父查询并只在 `_is_continuation_session(parent,row)` 时视为开放。

---

## 6. 已核对无问题 / 良好实践

- **WebUI 访问控制**：`/api/sessions` 在 profile/member scope、messaging 去重、CLI cap 之后才应用 q/source/project/archive 过滤、计数与 `focus_session_id` 查找；`focus_session` 仅匹配 `scoped` 内行，未发现跨 profile/member 泄露；`all_profiles` 在 profile 管理禁用时强制 false；过滤后计数一致。`msg_before_uid` 仅在当前会话消息内查找，未知 UID 不泄露其他会话。
- **SQL/注入/XSS**：新增 SQL（attempt 表、keyset 分页、message 分页、游标谓词）均参数化；WebUI 分页过滤在内存完成；未发现 SQL 注入；新增 i18n/动态文案走 `textContent` 或经 `esc()` 的 `showToast`，未发现新增 `innerHTML` 动态拼接；`node --check` 通过。
- **Control socket 基础安全**：`umask(0o177)` 下 bind，实测 mode=0600，无 bind-then-chmod 窗口；64KB 请求上限、8 并发槽位、每连接 recv timeout；`drain-request`/`drain-cancel` 参数白名单与未知参数拒绝；owner_pid 正整数、owner_start_time 需配 owner_pid、bool 拒绝；`identify` 剔除 argv；supervisor fan-out 跳过自身/端口冲突/未启用目标，owner 字段透传。
- **owner 存活判定**：同 epoch 检查、PID 复用（start time 不一致）、僵尸进程判死、legacy 无 owner 语义、max-age ceiling 不可抬高；SIGKILL updater 后运行中 gateway ~0.6s 自动清理的 E2E 结果与报告一致（评审子代理已核对报告与脚本隔离）。
- **drain 主路径与命令阻断**：`/background`、`/review`、`/queue`、`/steer`、`/retry` 及别名经 `resolve_command` 归一后命中阻断；`/approve`、`/deny`、`/status`、`/stop`、`/new` 等控制命令保持可用；idle/busy 主路径拒绝新文本；drain 不打断在途 turn；cron ticker 接入 drain gate；supervisor/CLI status 双源聚合。§4 的绕过项是未覆盖路径，不否定上述主路径。
- **R-04 fail-closed 与直接调用**：持久化会话下 attempt 写失败阻断 handler、跳过回调/checkpoint/activity，返回不含 DB 细节的通用 `tool not started`；blocked/guardrail/Tool Search probe 不写 attempt；顶层 executor 不重复记录；嵌套/直接调用（本地 execute_code RPC 线程）通过 ContextVar + one-shot managed 正确记录；无持久化/无上下文保持旧行为；恢复提示只含最多 5 个工具名、不含参数/结果。
- **R-08 隔离与不可变**：TurnSnapshot/CompactionOutcome 为 frozen slots，消息摘要不含原始内容/参数；快照/outcome hook 普通异常被捕获；ValueError 硬拒绝先发失败 outcome 再原样重抛，hook 异常不掩盖；默认内置引擎不覆写 hook 时零构造成本；prompt-cache 无改动。
- **R-07 基础分页**：state.db 行 id 作为 UID 稳定；显式 id 身份哈希策略安全（安全字符/敏感模式哈希）；位置型 UID 在追加、原地编辑、尾部截断下稳定；消息窗口无参数全量兼容、数字 `msg_before` 语义保持；keyset 会话分页在普通/压缩链/branched/隐藏 subagent/同时间戳等静态样例下与全量结果一致；message cursor 对 base64/版本/kind/类型校验较严格。
- **R-03/R-05 基础语义**：重复 add 返回 `unchanged` 且不通知；失败/refused/staged 不通知；batch 重复 add 不再中断整批；单 target 写失败回滚内存；metadata 带 `scope_version`；memory 扫描/长度限制保持。cron jitter 校验拒绝 bool/负数/非整/超 3600，0/空清除字段，手动、once、interval、`catch_up=True` 不延迟，salt 0600，固定 salt 重启稳定。
- **OAuth 文件/协议基础**：token/client/meta 0600 + 父目录 0700，`O_EXCL` 临时文件 + `os.replace`；已绑定 URL 不匹配时返回 None 且保留文件；`mcp add` 在内存中保留 `auth: oauth` 直到验证 token；loopback 测试真实跑了 HTTP metadata/DCR/PKCE/token/refresh 与 URL 切换（仅回调/iss 路径被替换并夸大）。
- **隔离与清理**：既有 R-06/loopback/browser 验收脚本使用临时目录/端口/隔离 HOME，未发现写入真实 `~/.intellect` 或公网；README 对 git/pip、`_cmd_update_impl` 等替代项有说明。评审后临时目录已清理。

---

## 7. 建议修复顺序

1. **先修 P1**：OAuth 旧凭据 adopt 策略 + `iss` 回传与真实回调测试；drain pending 续跑与 kanban gate；cron jitter 上限；import refresh UID 归一化。
2. **再修 P2 安全/并发**：drain marker 读取/符号链接/权限；stale 清理与 watcher 锁/代际；update drain 条件删除；后台线程取消与通知；catalog 临时标记与 `mcp login` 复核；R-04 attempt 清理与结果落库两阶段；R-03 no-op replace。
3. **WebUI/R-08 契约**：UID 合并比较与稳定排序；`cli_close` 闭合；pinned 首屏；snapshot 移至 guard 后；脱敏字段补齐；游标边界与前端失败恢复。
4. **补测试与文档**：上述每项加回归；修正 README/手册中超出实际覆盖的声明（loopback 回调/iss、R-06 全链路、guard 不发快照、校验失败不记录）；把 `tool_attempts` 清理/保留策略写入维护说明。

---

## 8. 未覆盖与残余风险

- 未跑全仓库测试；评审子代理仅跑 OAuth 164 与 R-04/R-08 87 项定向测试，主评审以隔离脚本复现关键缺陷。全量回归、性能基准（attempt 表写入/增长、importable 多页投影、keyset CTE 大库）未执行。
- 未验证真实第三方 OAuth provider 的 `iss` 行为、TLS/公网、多 provider 并发授权；P2-9 的端口冲突实验为本地构建 provider 的确定性结果。
- 未验证 PostgreSQL 下的分页/游标；未验证 Windows/macOS 服务、真实 systemd/launchd 重启、真实消息平台、真实 kanban worker、真实 `intellect update` 的 git/pip 流程。
- P2-4/P2-5 的竞态基于确定性交错实验与代码路径，真实调度下概率未量化；P2-2 的未来时间/坏 marker 场景需手工或同步文件才能触发，但一旦发生会阻断正常 drain/cancel。
- 既有 E2E 证据（R-06 47 assertions、loopback 4 tests、browser 6 assertions）已审阅报告与脚本，未重新执行；其覆盖范围以脚本实际断言为准，不应外推到未覆盖路径。

---

**评审结论**：P0 无；存在 5 项 P1 和 16 项 P2 需在合入前处理或明确降级/接受，其余 P3 建议随相关模块一并收敛。核心安全机制设计方向正确，但多处“已验证/已保证”的表述超出实际实现与测试覆盖，建议以本报告 §3–§5 的复现实验和修复建议为验收补充。

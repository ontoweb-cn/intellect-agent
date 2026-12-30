# REPORT-code-review-fixes-2026-12-30

> 模块：code-review-fixes（按安全/质量评审报告修复并完善方案）
> 对应评审：[REVIEW-code-quality-security-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-code-quality-security-2026-12-30.md)
> 修复手册：[code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md)
> 方案/矩阵：[code-review-fixes-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/code-review-fixes-spec.md)
> 基线：intellect-agent main `b346fc9` 上的未提交工作区（含 R-01–R-08、WebUI 分页、两轮加固改动）
> 日期：2026-12-30

## 1. 结论摘要

| 项目 | 结果 |
|---|---|
| P0 | 0 |
| P1 | **5/5 已修复**（OAuth 旧凭据绑定、`iss`/生产回调、drain 续跑绕过、cron jitter 丢槽、旧导入刷新） |
| P2 | **16/16 已修复**（drain/kanban/marker/竞态/所有权/后台任务；OAuth catalog/login/global port；R-03 no-op replace；R-04 两阶段与清理；R-07 合并/闭合/置顶；R-08 snapshot guard） |
| P3 | 24 项修复 + 3 项部分修复 + 4 项保留决策（详见 spec §3/§4） |
| 集成回归 | Batch 1：**65 files / 1607 tests passed, 0 failed**；Batch 2：**103 files / 2136 tests passed, 0 failed** |
| 真实 E2E | R-02 loopback **PASSED**（生产回调 + iss；pytest 5 passed）；R-06 多进程 **47 assertions passed, 0 failed**（SIGKILL 自动释放 0.409s） |
| 静态检查 | `git diff --check`、修改 Python `py_compile`、`node --check sessions.js/i18n.js` 全部通过 |
| 工作区 | 未提交 git；未修改 `packaging/` 既有未跟踪文件；`test_durations.json` 已还原；临时进程/端口/目录已清理 |

**总体判断**：评审报告的全部 P1 与 P2 均已落到代码与回归测试；关键迁移点（OAuth 旧凭据重授权、API 游标 scope/session 绑定、旧 sidecar 不安全 UID 替换、R-04 两阶段提交）已写入手册 §1。剩余项均为边界/设计权衡（见 §5），不阻塞合入。

## 2. 修复实施摘要（按工作线）

| 工作线 | 核心变更 | 主要文件 |
|---|---|---|
| OAuth/MCP | 严格 URL 绑定（不 adopt legacy）；生产回调/paste `iss`；回调路径/转义/循环/绑定错误；per-provider 回调端口；catalog 探针仅内存 + 最终单写；login/add URL 凭据守卫 + marker 复核 + URL 脱敏；目录卸载安全清理；loopback harness 改走生产回调 | [mcp_oauth.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth.py)、[mcp_oauth_manager.py](/Users/simon/workspace/intellect-agent/tools/mcp_oauth_manager.py)、[mcp_config.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_config.py)、[mcp_catalog.py](/Users/simon/workspace/intellect-agent/intellect_cli/mcp_catalog.py)、[_loopback_oauth_harness.py](/Users/simon/workspace/intellect-agent/tests/tools/_loopback_oauth_harness.py) |
| Gateway 核心 | pending/steer/external drain 统一闸门；kanban 读写分流 + dispatcher gate；marker 损坏/未来时间 fail-safe、无符号链接原子写 0600/0700、跨进程锁、stale 清理锁内校验、runner RLock/代际 reconcile；后台 cancel/interrupt/通知/handle；control socket deadline/peer/父目录；条件 API | [drain_control.py](/Users/simon/workspace/intellect-agent/gateway/drain_control.py)、[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py)、[run.py](/Users/simon/workspace/intellect-agent/gateway/run.py)、[agent_runner.py](/Users/simon/workspace/intellect-agent/gateway/agent_runner.py)、[infrastructure_handlers.py](/Users/simon/workspace/intellect-agent/gateway/infrastructure_handlers.py)、[command_handlers.py](/Users/simon/workspace/intellect-agent/gateway/command_handlers.py)、[supervisor.py](/Users/simon/workspace/intellect-agent/gateway/supervisor.py) |
| Gateway CLI/update | 条件 begin/end（only_if_inactive / expected_*）；gateway_mode 排除当前后仍 drain 其他 profile；CLI 需 draining=true；status 清洗/容错；E2E 驱动隔离/PID/环境加固 | [gateway.py](/Users/simon/workspace/intellect-agent/intellect_cli/gateway.py)、[main.py](/Users/simon/workspace/intellect-agent/intellect_cli/main.py)、[r06-updater-driver.py](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-updater-driver.py)、[r06-multiprocess-e2e.py](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py) |
| R-04 工具尝试 | finished + `result_committed_at` 两阶段；pending store + flush 后 commit；恢复查询含 finished-uncommitted；截断 has_more；取消未启动 `not_started`；未知/畸形调用不记录；`_run_async` ContextVar；Schema v27/迁列/回填/清理/保留 | [tool_attempts.py](/Users/simon/workspace/intellect-agent/agent/tool_attempts.py)、[tool_executor.py](/Users/simon/workspace/intellect-agent/agent/tool_executor.py)、[model_tools.py](/Users/simon/workspace/intellect-agent/model_tools.py)、[run_agent.py](/Users/simon/workspace/intellect-agent/run_agent.py)、[intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py)、[schema.py](/Users/simon/workspace/intellect-agent/state/schema.py) |
| R-08 Context | snapshot 前 guard 预检；tool id/name/focus_topic 脱敏；fallback→success=false；幂等锁释放/外层 finally/hook 锁外/engine 元数据安全读取 | [conversation_loop.py](/Users/simon/workspace/intellect-agent/agent/conversation_loop.py)、[chat_completion_helpers.py](/Users/simon/workspace/intellect-agent/agent/chat_completion_helpers.py)、[context_engine.py](/Users/simon/workspace/intellect-agent/agent/context_engine.py)、[conversation_compression.py](/Users/simon/workspace/intellect-agent/agent/conversation_compression.py) |
| State/API 游标 | overflow/after_id 上界；message cursor 绑定 session；session cursor 绑定 scope 指纹；limit=0 空页；adapter 400 处理；`SessionDB.close` 释放 backend | [intellect_state.py](/Users/simon/workspace/intellect-agent/intellect_state.py)、[adapter.py](/Users/simon/workspace/intellect-agent/plugins/platforms/api_server/adapter.py) |
| Cron/Memory | jitter 以 slot interval 安全约束（超短周期 0）；irregular grace；salt 原子自愈；同内容 replace unchanged 不通知；batch 文件/内存回滚；MemoryStore `_state_lock` | [occurrences.py](/Users/simon/workspace/intellect-agent/cron/occurrences.py)、[jobs.py](/Users/simon/workspace/intellect-agent/cron/jobs.py)、[scheduler.py](/Users/simon/workspace/intellect-agent/cron/scheduler.py)、[memory_tool.py](/Users/simon/workspace/intellect-agent/tools/memory_tool.py) |
| WebUI/R-07 | import 比较剔除 UID；合并剥离 UID + 稳定 timestamp 排序；`cli_close` 闭合 + 续链父判断/缓存；pinned 游标键与 final sort；WebUI cursor overflow/异常回显限长/已有 UID 安全化去重；前端 refresh 护栏与 UID 400 回退 | [routes.py](/Users/simon/workspace/intellect-agent/webui/api/routes.py)、[agent_sessions.py](/Users/simon/workspace/intellect-agent/webui/api/agent_sessions.py)、[sessions.js](/Users/simon/workspace/intellect-agent/webui/static/sessions.js)、[i18n.js](/Users/simon/workspace/intellect-agent/webui/static/i18n.js) |

## 3. 验证结果

### 3.1 集成回归（lead 复核）

- **Batch 1**：`scripts/run_tests.sh` 覆盖 R-04/R-08/R-03/R-05/State/API/WebUI/Gateway 核心/MCP 定向（65 files）→ **1607 passed, 0 failed**（64.1s）；日志 [regression-batch1.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/regression-batch1.log)。
- **Batch 2**：`scripts/run_tests.sh` 覆盖 Gateway 相关 20 文件 + CLI/update 17 文件 + cron 全目录 + memory 邻近 + MCP 全量 34 文件 + 工具/中断邻近（103 files）→ **2136 passed, 0 failed**（85.6s）；日志 [regression-batch2.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/regression-batch2.log)。
- **评测线定向回归**（各代理执行，供对照）：
  - R-02：MCP 全量 **34 files / 707 tests passed**；扩展定向 **8 files / 291 passed**；loopback pytest 5 passed。
  - R-06：gateway 定向 11 files **243 passed**；相关回归 8 files **138 passed**；gateway 全目录两轮仅非本任务环境失败（matrix proxy / 高负载时序），单跑通过。
  - R-04：3 files **67 passed**（27/30/10）；邻近 145 passed；gateway resume 66 passed。
  - R-08：contract **65 passed**；压缩/流式邻近 **175 + 100 + 55 passed**。
  - State/DB：综合 18 files **468 passed**。
  - WebUI：`tests/webui/` **32 files / 315 passed**。
  - Cron/Memory：cron+memory+bridge 定向 **4 files / 178 passed**；邻近 **26 files / 742 passed**。
  - Gateway CLI：`test_gateway_drain_cli.py` **63 passed**；CLI/update 回归 **195 + 278 passed**（排除已知 macOS WSL 环境项与过期 updater fixture）。

### 3.2 真实网络/多进程 E2E 复跑（修复后）

- **R-02 loopback**：`bash tests/e2e-tests/results/hermes-ref-hardening/run_r02_loopback_e2e.sh` → exit 0；pytest **5 passed**（4.4s）；独立验收 **2.977s PASSED**。日志时间 `2026-12-30T05:11:30Z → 05:11:40Z`；实际生产回调端口与 AS 端口独立（initial：AS 63814 / callback 63815；refresh：63889/63890；url-switch：63901、回调 63902/63909），回调 query 含 `iss`，SDK state/iss 校验通过，缺失 iss 负向由 pytest 覆盖。证据已更新：[README](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md)、[log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_e2e.log)、[transcript](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_transcript.json)。
- **R-06 多进程**：`.venv/bin/python tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py` → exit 0；**47 assertions passed, 0 failed**（`2026-12-30T05:11:43Z → 05:11:59Z`）。4 个真实 gateway 进程（A/B/C/D）、真实 CLI drain/status/cancel、真实 update drain/restart helpers、真实 SIGUSR1/重启、真实 SIGKILL updater；SIGKILL 自动释放 **0.409s**；新 gateway 不被 dead-owner marker 卡住；临时目录自动清理。证据与报告已刷新：[report](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e-report.json)、[README](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/README.md)。

### 3.3 静态检查

- `git diff --check` → exit 0。
- 全部修改 Python 文件 `py_compile` 通过。
- `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js` 通过。
- 各代理报告 ruff（新增/改动范围）/py_compile 通过；`test_durations.json` 每轮还原。

### 3.4 已知环境失败（与本轮改动无关）

- `tests/intellect_cli/test_gateway_wsl.py` 2 项：macOS 无 `systemctl`（既有）。
- `tests/ci/test_updater_surface.py` 1 项：support-window fixture 未覆盖 `v0.7.4`（既有，代理观察到）。
- `tests/run_agent/test_context_token_tracking.py::test_anthropic_cache_read_and_creation_added`：本机系统代理把 `localhost:1234` 转发导致 24s 探测超时（`NO_PROXY` 后 0.3s）；未改动的元数据探测路径。
- `tests/run_agent/test_run_agent.py` 整文件超过 runner 单文件 600s 上限（既有慢套件）；R-08 定向 `-k` 63 passed。

## 4. 关键迁移与兼容性说明（同步到手册 §1）

1. **OAuth**：bound storage 不再 adopt 无绑定旧文件 → 升级后需一次 `mcp login`；旧文件保留。`iss` 校验按 RFC 9207；回调仅 `/callback`。多 provider 回调端口各自绑定。
2. **API 游标**：会话游标绑定过滤/排序 scope、消息游标绑定 session；跨 scope/跨 session 或旧无绑定游标返回 400，客户端需从首页重新分页。WebUI 旧游标缺 `pinned` 兼容。
3. **旧 sidecar UID**：不安全/重复已有 UID 会被哈希/加确定性后缀；旧客户端原 UID 游标可能 400，前端已回退并提示。
4. **R-04 attempt**：`result_committed_at` 新列 + 两阶段；旧库自动迁列并一次性回填；正常 flush 后提交，崩溃窗口保持“结果未知”。Schema 版本升至 27。
5. **Cron jitter**：间隔 ≤60s 的 cron 不再延迟（避免丢槽）；其余按 slot interval 安全约束。
6. **Drain marker**：新增 `.drain_request.lock` 与 0600/0700 约束；`drain-request`/`drain-cancel` 新增可选增量参数；旧调用/旧 gateway 兼容（旧 socket 拒绝新参数时回退条件 marker API）。
7. **默认不变量**：无 jitter cron、无分页全量响应、旧 tool_attempts 默认提交、默认 ContextEngine、WebUI 访问控制/过滤/计数保持不变。

## 5. 保留项、残余风险与未覆盖

1. **运行中 kanban worker**：drain 阻止新 dispatch/auto-decompose 并继续 zombie reaper，但不等待/强杀已启动的独立 worker 进程；R-06 E2E 未覆盖 kanban/消息实际拒收/后台真实 LLM 任务（由单测覆盖）。
2. **同步后台线程**：`/background`、`/review` 超时后已 `interrupt` + 有界等待 + 通知 + 保留 handle 可见跟踪；Python 同步线程无法强杀，进程退出仍受线程等待约束。
3. **R-04 resume note**：仍仅在 gateway `resume_pending` 路径注入并在构建时标 notified（恢复 turn 在模型看到前失败则不重发）；>20 条仅提示还有更多；CLI/WebUI/ACP 未接线。
4. **R-08 snapshot 预检竞态**：循环层预检与 helper 纵深检查之间的并发状态变化仍可能多发 1 个 snapshot 后被 helper 拒绝（微小窗口）。
5. **OAuth 保留决策**：URL 尾斜杠 cosmetic 归一化；token 文件名不整体 hash（只做 destructive delete 碰撞保护）；provider-mediated catalog 假设；绑定文件仍保存完整 URL（日志脱敏）。
6. **Drain 锁边界**：跨进程锁约束协作进程；不遵守锁的外部写入在 re-read/unlink 间替换 marker 的理论微窗口仍存在。
7. **R-04 极端路径**：尾部空响应回滚可能使 pending 在随后 flush 提交；commit 返回数不足时 pending 保守保留并重复 warning。
8. **OAuth loopback 边界**：受保护资源为最小 401/200 端点非完整 MCP JSON-RPC；交互式 paste 仅单测；缺 iss 负向仅在 pytest 不写入独立 transcript。
9. **未跑全仓库**；未验证真实第三方 OAuth provider、真实 `intellect update` git/pip、真实消息平台、PostgreSQL 后端、Windows 服务路径。

## 6. 工作区与证据卫生

- 未提交 git；未触碰 `packaging/` 原有未跟踪内容；仅新增/更新本任务范围内的源代码、测试、手册、spec、报告与 E2E 证据。
- 每轮测试后 `test_durations.json` 已还原；`r06` 临时目录 `/tmp/ia-r06-e2e-a1ymhn0j` 已自动清理；loopback 临时目录已清理；结果目录无 `__pycache__`。
- 更新后的证据：
  - [code-review-fixes 证据索引](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/README.md)、[regression-batch1.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/regression-batch1.log)、[regression-batch2.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/regression-batch2.log)、[r06-lead-rerun.out](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/code-review-fixes/r06-lead-rerun.out)
  - [r02_loopback_oauth_README.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md)、[r02_loopback_e2e.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_e2e.log)、[r02_loopback_oauth_transcript.json](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_transcript.json)
  - [r06-multiprocess-e2e-report.json](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e-report.json)、[r06-multiprocess-e2e.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.log)、[results README](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/README.md)
- 新增方案/手册：[code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md)、[code-review-fixes-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/code-review-fixes-spec.md)、本报告。

## 7. 建议后续（非阻塞）

1. R-04 resume note：拆分 peek/mark 并接入 CLI/WebUI/ACP，确认送达后再标记；报告剩余数量。
2. 跟踪/等待 kanban 在跑 worker（或明确 update 前需用户等待 worker）；将 `/update` 其余 profile 的 SIGUSR1/条件 drain 纳入真实 E2E。
3. OAuth token 文件名 hash 迁移（兼容双读）与 URL path 尾斜杠严格化评估；provider-mediated catalog OAuth 语义确认。
4. 运行完整仓库测试与真实第三方/平台验收；对 `SessionDB.close` 析构改动做长时间连接/并发回归观察。

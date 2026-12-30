# hermes-ref-hardening Spec（第二轮受限项修复方案）

> **日期**：2026-12-30
> **范围**：处理 `REPORT-hermes-ref-residuals-2026-12-30.md` §4 的 5 组受限项（H-01..H-05）。
> **基线**：intellect-agent main `b346fc9` 上的未提交工作区（含 R-01–R-08 两轮改动）
> **批准规则**：用户直接提交受限项清单并指示“处理”，视为预先授权，按九步连续执行，不另设审批等待点。
> **关联**：手册 `docs/hermes-ref-hardening-manual.md`、调研 `tests/e2e-tests/outline/hermes-ref-hardening-research.md`、大纲 `tests/e2e-tests/outline/hermes-ref-hardening.md`、用例 `tests/e2e-tests/cases/hermes-ref-hardening/`、前序报告 `tests/e2e-tests/reports/REPORT-hermes-ref-residuals-2026-12-30.md`。

## 1. 差距/修复方案

| 编号 | 原限制（修复前） | 影响 | 修复方案 |
|---|---|---|---|
| H-01a | R-06 update 发起的 drain marker 无 owner 身份；updater 被 SIGKILL 后要等 1h max-age | 新 gateway 可能长时间拒绝新工作 | marker 记录 owner PID（可选启动时间）；读取时若同 epoch owner 已死亡则视为不活跃（可清理 stale updater marker）；legacy marker 行为不变；update 传递 owner；死 owner 不阻塞新 update drain |
| H-01b | R-06 仅阻止新 turn/tick；后台任务（`/background`、`/review`）未跟踪、external drain 未阻止 `/review`、shutdown 直接 cancel `_background_tasks` | 后台工作可能被突然取消或误启动 | 跟踪后台 agent 工作任务；external drain 阻止新 background/review；已运行任务继续；drain 等待窗口包含活跃后台任务，超时才取消；status 增量暴露活跃数 |
| H-01c | R-06 真实 update/gateway 多进程重启 E2E 未做（仅 mocked） | 真实进程/socket/marker/重启时序未验证 | 隔离 `/tmp` 真实 gateway 子进程 + 真实 CLI drain/status/cancel + 真实两代 gateway 重启/update drain helper + updater SIGKILL 场景；归档脚本/日志，明确替代步骤 |
| H-02a | `mcp_catalog.install_entry` 探测前持久化 `auth: oauth`，未校验 token；`mcp login` 与“剥离 auth”不闭环 | 未授权/失败安装留下错误 auth；用户无法按提示 login 修复 | catalog 探测后仅在匹配 token 存在时保留 `auth: oauth`；无条件剥离并提示；`mcp login` 支持 URL server 无 auth 标记时授权成功补写 `auth: oauth` |
| H-02b | 无真实 OAuth 网络验收（仅 mocks） | 真实 HTTP metadata/DCR/authorize/token/refresh 与 URL 绑定未验证 | 本地 loopback 真实 HTTP OAuth 服务 + 真实 provider/httpx 流程（程序化 GET 代替人工浏览器）；验证 token/URL 绑定与改 URL 失效 |
| H-03a | attempt 写入晚于 sequential 的回调/checkpoint/activity；并发路径 parse 阶段先 checkpoint/回调 | 写失败时前置副作用已发生 | 顺序+并发路径在 block/probe 判定后、任何回调/checkpoint/activity/handler 前记录 attempt；写失败零前置副作用、不执行、返回 tool not started |
| H-03b | 绕过 executor 的直接 `handle_function_call`（execute_code 内嵌等）未记录 attempt | 嵌套副作用工具无 attempt/恢复提示 | executor 设置 ContextVar（agent/session/one-shot managed 标志）；`handle_function_call` 在真实 dispatch 前记录并完成嵌套直接调用，写失败 fail-closed；顶层托管调用不重复；无上下文保持旧行为 |
| H-04 | sidecar/legacy UID 由内容哈希派生，原地改内容 UID 变化 | 旧 cursor 失效/可能重复 | 无显式 identity 的 sidecar/legacy 改用位置/序号型稳定身份（session 前缀+原始顺序）；state.db row id/显式 id 保留；追加/编辑稳定；边界（插入/删除/重排）文档化 |
| H-05a | TurnSnapshot 仅外层首次 API 请求发送，retry/fallback 不重复 | 同一 API 内部重试/回退不可观测 | 每次实际 API 请求尝试前发送快照；新增 `attempt_number`（1-based，同 api_call_number 内递增）；api_call_number 保持外层序号；未实际请求的 guard 不发 |
| H-05b | `feasibility_error` 仅诊断、不影响 success | 消费者可能把降级当成功 | `CompactionOutcome.success` 要求 `performed and not aborted and failure_reason is None and feasibility_error is None`；压缩仍继续执行 |
| H-05c | feasibility ValueError 直接抛出、不发 outcome | 观察者看不到硬拒绝结果 | 仍 raise ValueError；抛出前向 engine 发送失败 outcome（performed=False/success=False/aborted=True，tokens/messages 不变，脱敏有界）；hook 异常不掩盖 ValueError |

## 2. 方案取舍

- **H-01**：保留 drain 可逆、不强制打断 in-flight 的语义；owner 失效仅影响“updater 创建的 marker”，不改变普通 CLI/维护 drain 的持久语义；后台任务等待受 drain timeout 约束，超时才取消。真实 E2E 中 update 的代码拉取/安装步骤用隔离替代，但 gateway 进程/control socket/marker/CLI/重启时序为真实多进程。
- **H-02**：以“配置中 `auth: oauth` 只在真实拿到匹配 token 后持久化，login 负责补写”为统一闭环；provider-managed/api_key/none 不变。真实网络验收仅 loopback，不引入外网/真实凭据。
- **H-03**：attempt 记录在 block/probe 之后、副作用之前；用 ContextVar + one-shot 跳过避免顶层重复与嵌套遗漏；无 agent 上下文的外部 transport 保持旧行为（无法持久化）。
- **H-04**：优先纯读取的位置型身份，不改写 sidecar；保留显式 id/state row id。位置变化边界在手册/报告明示。
- **H-05**：新增字段全部增量、默认兼容；feasibility_error 影响 success 但不阻断压缩；ValueError 仍硬拒绝且附带失败 outcome；hook 保持 fail-open。

## 3. 验证与结果

### 3.1 自动化测试与回归

| 验证 | 命令（`scripts/run_tests.sh`，参数在 `--` 后） | 结果 |
|---|---|---|
| 合并后定向总回归（本批 25 文件） | 见报告 §2（R-02/R-04/R-06/R-07/R-08 新增/修改与邻近） | **25 files / 603 passed, 0 failed** |
| R-02 专项（含 loopback） | `tests/intellect_cli/test_mcp_catalog.py tests/intellect_cli/test_mcp_config.py tests/tools/test_mcp_oauth_resource_binding.py tests/tools/test_mcp_oauth_client_meta_binding.py tests/tools/test_mcp_oauth_loopback_e2e.py -- -q` | **5 files / 164 passed**（catalog 42、mcp_config 56、resource 35、client/meta 27、loopback 4） |
| R-02 MCP 邻近 | `tests/tools/test_mcp_*.py tests/intellect_cli/test_mcp_*.py -- -q` | **34 files / 659 passed** |
| R-04 专项 | `tests/agent/test_tool_attempts.py tests/agent/test_tool_attempt_fail_closed.py tests/tools/test_tool_attempt_direct_calls.py tests/run_agent/test_tool_call_guardrail_runtime.py tests/run_agent/test_tool_executor_contextvar_propagation.py tests/gateway/test_restart_resume_pending.py -- -q` | **6 files / 123 passed**（含新增 5+9 用例） |
| R-04 邻近 | interrupt/guardrail/memory/execute_code 9 文件；run_agent/model_tools/MCP/tool_search 5 文件 | **220 passed**；**146 passed** |
| R-06 专项 | `tests/gateway/test_control_socket_drain.py tests/gateway/test_background_work_drain.py tests/intellect_cli/test_gateway_drain_cli.py` | **33 + 8 + 32 passed** |
| R-06 回归集 | control_socket_drain、background_command、background_work_drain、gateway_drain_cli、gateway_shutdown、restart_resume_pending、clean_shutdown_marker、shutdown_cache_cleanup、restart_drain、control_socket、supervisor | **11 files / 239 passed** |
| R-06 更广回归 | `tests/intellect_cli/test_gateway*.py`（排除 WSL）；update 回归；广域 gateway 命令/agent 33 文件 | **310 passed**；**157 passed**；**525 passed** |
| R-07 专项 | `tests/webui/test_session_message_cursor.py tests/webui/test_session_message_frontend_contract.py tests/webui/test_importable_agent_session_rows_pagination.py tests/plugins/platforms/test_api_server_session_pagination.py -- -q` | **4 files / 31 passed**（cursor 16 项） |
| R-07 WebUI/SessionDB | `tests/webui/ tests/test_intellect_state.py tests/plugins/platforms/test_api_server_session_pagination.py -- -q` | **31 files / 524 passed** |
| R-08 契约 | `tests/agent/test_context_engine_contract.py tests/agent/test_context_engine.py tests/agent/test_context_engine_host_contract.py tests/run_agent/test_compression_feasibility.py tests/agent/test_context_compressor.py -- -q` | **5 files / 185 passed**（contract 46、feasibility 19、engine 19、host 10、compressor 91） |
| R-08 邻近 | 压缩/手动压缩/fallback/loop 敏感 19 文件 | 143 passed；1 例既有 env_probe `pip --version` 超时，单独重跑 **3 passed** |
| 语法 | `node --check webui/static/sessions.js`；修改 Python 文件 `py_compile` | 全部通过 |

### 3.2 真实 E2E 与浏览器证据

- **R-06 真实多进程 E2E**（`tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py` → `r06-multiprocess-e2e-report.json`/`.log`，**47 assertions passed, 0 failed**）：
  - 真实 `python -m gateway.run` gateway 进程 A + 真实 `.venv/bin/intellect gateway drain/status/drain-cancel`（`via=control-socket`、真实 socket/marker、A 存活、cancel 后运行态恢复）。
  - 真实 update 重启语义 A→B：独立 updater 进程调用真实 `begin_update_gateway_drain()` → 真实 `launch_detached_profile_gateway_restart` watcher → 真实 `_graceful_restart_via_sigusr1()`（旧 gateway 退出码 75）→ 新 gateway B 以 draining 启动 → 真实 `end_update_gateway_drain()` 后转 running、marker 删除。
  - 真实 updater `SIGKILL`：运行中 gateway C 在 **0.616s** 内因 owner 死亡自动清理 marker 回到 running；新 gateway D 启动即清理 dead-owner marker，并可再次真实 drain/cancel。
  - 真实：4 个 gateway 进程、真实 control socket、真实 marker、真实 CLI 子进程、真实 update drain/restart helpers、真实 SIGUSR1/重启、真实 SIGKILL。替代：update 的 git/pip 代码更新步骤未执行，`_cmd_update_impl` 本体未在 E2E 调用（由 mocked update 测试覆盖）；`launchctl`/`systemctl` 用 PATH stub 屏蔽；`sitecustomize` 将临时 HOME 隔离，未触碰真实 `~/.intellect`/系统服务。
- **R-02 loopback 真实 OAuth 网络验收**（`run_r02_loopback_e2e.sh` → `r02_loopback_e2e.log`/`r02_loopback_oauth_transcript.json`，**PASSED**）：真实 loopback HTTP OAuth AS/资源服务器 + 真实 provider/manager/storage 驱动：
  - initial：PRM → ASM → DCR → authorize(PKCE S256/state/resource) → 302 跟随 callback → token(authorization_code) → 资源先 401 后 Bearer 200；token/client/meta 三文件写 `intellect_resource`；
  - refresh：token 过期冷加载 → 真实 `grant_type=refresh_token` 轮换 at-2/rt-2 落盘，resource 保持；
  - URL switch：同名 server 改 `/mcp-b` 后旧 token/client/meta 被忽略且不删、旧 bearer 未发往新 URL，重新 DCR/authorize/token 后重绑 `/mcp-b`。
  - 边界：受保护资源为最小 401/200 HTTP 端点而非完整 MCP JSON-RPC 服务器；无 TLS/公网/真实第三方认证；浏览器 UI 用程序化 GET 跟随 302 替代。
- **R-07 浏览器回归**（`browser-e2e/`，headless Chrome 159 + CDP 9226，隔离 WebUI 9129，75 条合成消息）：首屏 30 条（UID `local-sidecar-<token>-45..74`）→ 点击 `#loadOlderIndicator` 发 `msg_before_uid=local-sidecar-...-45` → 60 条 → 再点击发 `...-15` → 75 条；唯一 UID 30/60/75、无重复、按钮消失、顶栏 30→60→75；6 项断言全 `true`。证据：`01-messages-initial-30.png`、`02-messages-after-60.png`、`03-messages-all-75.png`、`browser-e2e/e2e-result.json`。

## 4. 已知限制/风险（R6）

1. **R-06 update 范围**：真实多进程 E2E 使用真实 gateway 进程/control socket/marker/CLI/update drain+restart helpers 与真实 SIGUSR1 重启，但未执行 `intellect update` 的 git/pip 取代码步骤，也未端到端调用 `_cmd_update_impl` 本体（其 begin/finally 接线由 mocked update 测试覆盖）；`launchctl`/`systemctl` 以 PATH stub 屏蔽，临时 HOME 通过 `sitecustomize` 隔离。真实聊天平台/LLM 后台任务未实跑（阻断、跟踪、等待/超时取消由真实 asyncio task 单测覆盖）；被取消的后台同步 agent 线程无法强杀（同既有 interrupt 边界）。dead-owner marker 在无读取方时文件可能留盘但仍判不活跃；PID 复用保护依赖 `owner_start_time`（macOS/Linux 已验证）；multiplex supervisor 的 owner 透传/聚合由单测覆盖，未做真实 supervisor E2E；supervisor 未聚合 `active_background_tasks`。现有 runtime 健康行外部 drain 时仍可能显示既有 `Gateway draining for shutdown` 文案，CLI `External drain`/`Active background tasks` 为权威外部 drain 信息。
2. **R-02 范围**：catalog 探测期间仍会临时把 `auth: oauth` 写入配置（探测/交互选择期间短暂存在，正常/异常返回由 finally 协调）；若进程在探测中被 SIGKILL 仍可能留下无 token 标记（可重跑 install 或 login 修复）。loopback 验收覆盖真实 OAuth HTTP 协议/provider/storage/URL 绑定，但受保护资源不是完整 MCP JSON-RPC 服务器，未运行交互式 `mcp install/login` CLI 或真实第三方 MCP；首次 MCP 全量回归曾有一个既有 startup 时序断言在并行负载下抖动，单跑/复跑通过。
3. **R-04 范围**：远程 `execute_code` file-RPC 路径未起真实远程后端（本地 UDS RPC 顺序+并发已真实测试，二者共用 `propagate_context_to_thread`）；并发批次若在 worker 启动前被取消，预录 attempt 可能留 `started` 行并触发保守的“可能已执行”恢复提示（符合 R-04 保守语义）；executor 管理的顶层调用在 ACP 编辑审批前已记录 attempt，若 ACP 审批拒绝可能留下 error attempt（未调整 ACP 审批相对顺序）；独立 MCP transport 等无 agent 上下文调用保持旧行为不记录。
4. **R-07 范围**：位置型 UID 对原地改内容/追加/尾部截断稳定；中间/头部插入、删除或重排会移动后续位置并改变其 UID；尾部截断后再追加可能复用被释放的位置（无 tombstone）；更改显式 `id` 会改变身份 UID；state.db row id 与显式 id 策略不变。
5. **R-08 范围**：快照覆盖主循环每次实际 API 请求尝试（含内部 retry/fallback）；SDK 级内部重试计为一次 attempt；MoA fan-out、压缩摘要、max-iterations 汇总等辅助调用不单独发快照；被 guard/请求构建拦截且未实际请求的尝试不发；压缩/长度重启进入新外层迭代时 `api_call_number` 递增、`attempt_number` 重置为 1。ValueError 失败 outcome 仅在 lazy `compress_context` 且 engine 覆写 `on_compaction_outcome` 时发送；直接调用 check 仍只 raise。ValueError 的 outcome 同时填 `failure_reason` 与 `feasibility_error`（脱敏限长）。
6. **环境/既有失败**：`tests/intellect_cli/test_gateway_wsl.py` 2 条在 macOS 因无 `systemctl` 失败（既有环境）；`tests/run_agent/test_run_agent.py` 整文件仍避免运行（上一轮已知挂起）；R-08 邻近回归 1 例 `env_probe` 在并行负载下 `pip --version` 超时，单独重跑通过；未跑全仓库测试套件。`test_durations.json` 已还原，临时 gateway/Chrome/HTTP 服务与 `/tmp` fixture 已清理。

## 5. 裁决

- 按用户指示实施；未能完整真实化的步骤与残留限制登记于报告 R6，不阻塞交付。

# REPORT-hermes-ref-hardening-2026-12-30

> 模块：hermes-ref-hardening（第二轮：处理 `REPORT-hermes-ref-residuals-2026-12-30.md` §4 的 5 组受限项）
> 基线：intellect-agent main `b346fc9`（2026-12-14）上的未提交工作区（含 R-01–R-08 两轮改动）
> 日期：2026-12-30
> 关联：手册 `docs/hermes-ref-hardening-manual.md`；调研 `tests/e2e-tests/outline/hermes-ref-hardening-research.md`；大纲 `tests/e2e-tests/outline/hermes-ref-hardening.md`；用例 `tests/e2e-tests/cases/hermes-ref-hardening/`；spec `tests/e2e-tests/spec/hermes-ref-hardening-spec.md`；证据 `tests/e2e-tests/results/hermes-ref-hardening/`；前序 `REPORT-hermes-ref-residuals-2026-12-30.md`
>
> **后续评审修复（2026-12-30）**：本报告的部分实现细节/测试数量已被 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)（P1/P2/P3 修复、R-02/R-06 E2E 复跑）更新；行为与迁移以 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md) 为准。

## 1. 结论摘要

| 范围 | 交付 | 验收证据 | 结果 |
|---|---|---|---|
| H-01 R-06：owner 失效 / 后台任务 / 真实多进程 | marker 记录 owner_pid+owner_start_time，owner 死亡自动失效并清理；后台工作任务跟踪；external drain 阻止 `/background`/`/review`/`/retry`；shutdown/update drain 等待后台任务超时才取消；status 暴露 `active_background_tasks`；watcher 竞态修复 | **真实多进程 E2E：47 assertions passed**（4 个真实 gateway 进程 + 真实 CLI/control socket/marker/update helpers/SIGUSR1/重启/SIGKILL）；单测 33+8+32，回归 239/310/157/525 | 通过（真实 E2E 边界见 §4） |
| H-02 R-02：catalog auth 时点 + login 闭环 + loopback OAuth | catalog 探测后按匹配 token 保留/剥离 `auth: oauth`（finally 兜底）；`mcp login` 支持无 auth 标记 URL server 成功后补写；loopback 真实 HTTP OAuth 验收 | catalog 42 + mcp_config 56 + binding 35/27 + loopback 4 = **164 passed**；MCP 邻近 **34 文件 659 passed**；loopback **PASSED**（initial/refresh/url-switch） | 通过 |
| H-03 R-04：attempt 前移 + 直接调用覆盖 | 顺序/并发 attempt 写入前移到全部回调/checkpoint/activity 前；ContextVar+one-shot central gate 覆盖 execute_code 内嵌/直接 `handle_function_call`；无上下文保持旧行为 | **6 文件 123 passed**（含新增 5+9 用例）；邻近 220 + 146 passed | 通过 |
| H-04 R-07：sidecar UID 编辑稳定 | 无显式 identity 的 sidecar/legacy 改用位置型 UID（`local-sidecar-<token>-<index>` / `local-pos-...`）；state.db row id、显式 id 与追加稳定保留 | **4 文件 31 passed**（cursor 16 项）；WebUI+SessionDB **31 文件 524 passed**；浏览器 75 消息 30→60→75 回归通过 | 通过 |
| H-05 R-08：retry/fallback 快照 + success 语义 + ValueError outcome | 每次实际 API 请求尝试发快照（`attempt_number` 递增，`api_call_number` 外层不变）；`success` 要求无 `feasibility_error`；`ValueError` 先发失败 outcome 再抛出 | **5 文件 185 passed**（contract 46、feasibility 19 等）；邻近 143 passed（1 例 env 超时单跑通过） | 通过 |
| 合并后定向总回归 | 本批 25 文件（新增/修改 + 邻近） | **25 files / 603 passed, 0 failed** | 通过 |

## 2. 用例执行结果

| 组 | 命令/文件 | 结果 |
|---|---|---|
| A R-06 专项 | `tests/gateway/test_control_socket_drain.py`（33）、新 `test_background_work_drain.py`（8）、`tests/intellect_cli/test_gateway_drain_cli.py`（32） | **73 passed** |
| A R-06 回归集 | control_socket_drain、background_command、background_work_drain、gateway_drain_cli、gateway_shutdown、restart_resume_pending、clean_shutdown_marker、shutdown_cache_cleanup、restart_drain、control_socket、supervisor | **11 files / 239 passed** |
| A R-06 更广回归 | `tests/intellect_cli/test_gateway*.py`（排除 WSL）；update 回归集；广域 gateway 命令/agent 33 文件 | **310 passed**；**157 passed**；**525 passed** |
| B R-02 专项 | `test_mcp_catalog.py`（42）、`test_mcp_config.py`（56）、`test_mcp_oauth_resource_binding.py`（35）、`test_mcp_oauth_client_meta_binding.py`（27）、新 `test_mcp_oauth_loopback_e2e.py`（4） | **5 files / 164 passed** |
| B R-02 邻近 | `tests/tools/test_mcp_*.py tests/intellect_cli/test_mcp_*.py` | **34 files / 659 passed** |
| C R-04 专项 | `test_tool_attempts.py`（14）、`test_tool_attempt_fail_closed.py`（18）、新 `test_tool_attempt_direct_calls.py`（9）、`test_tool_call_guardrail_runtime.py`（11）、`test_tool_executor_contextvar_propagation.py`（5）、`test_restart_resume_pending.py`（66） | **6 files / 123 passed** |
| C R-04 邻近 | interrupt/guardrail/memory/execute_code 9 文件；run_agent/model_tools/MCP/tool_search 5 文件 | **220 passed**；**146 passed** |
| D R-07 | `test_session_message_cursor.py`（16）、`test_session_message_frontend_contract.py`（6）、`test_importable_agent_session_rows_pagination.py`（5）、`test_api_server_session_pagination.py`（4） | **4 files / 31 passed** |
| D WebUI/SessionDB | `tests/webui/ tests/test_intellect_state.py tests/plugins/platforms/test_api_server_session_pagination.py` | **31 files / 524 passed** |
| E R-08 | `test_context_engine_contract.py`（46）、`test_context_engine.py`（19）、`test_context_engine_host_contract.py`（10）、`test_compression_feasibility.py`（19）、`test_context_compressor.py`（91） | **5 files / 185 passed** |
| E R-08 邻近 | 压缩/手动压缩/fallback/loop 敏感 19 文件 | **143 passed**；1 例既有 `env_probe`（`pip --version`）在并行负载下超时，单跑 `test_compression_concurrent_fork.py` **3 passed** |
| F 总回归 | 本批新增/修改 + 邻近 25 文件 | **25 files / 603 passed** |
| 语法 | `node --check webui/static/sessions.js`；所有修改 Python 文件 `py_compile` | 通过 |

### 2.1 R-06 真实多进程 E2E（47 assertions passed）

证据：`results/hermes-ref-hardening/r06-multiprocess-e2e.py`、`r06-updater-driver.py`、`r06-multiprocess-e2e-report.json`、`r06-multiprocess-e2e.log`、`r06-gateway-*.log`、`r06-cli-*` 等。

- **Scenario 1**：隔离 `/tmp` home 启动真实 `python -m gateway.run` gateway A → 真实 `.venv/bin/intellect gateway drain --json` 返回 `via=control-socket`、`socket_available=true`、真实 marker、A 存活 → 真实 `gateway status` 显示 `External drain:`/principal/reason/`Active background tasks: 0` → 真实 `drain-cancel --json` 返回 `was_draining=true`、runtime 回到 running、marker 删除。
- **Scenario 2（update 重启语义 A→B）**：独立 updater 进程调用真实 `begin_update_gateway_drain()`（记录 owner、真实 socket drain）→ 真实 `launch_detached_profile_gateway_restart()` watcher → 真实 `_graceful_restart_via_sigusr1()`（旧 gateway 退出码 **75**）→ 新 gateway B 通过真实 `intellect_cli.main gateway run --replace` 启动并以 draining 运行 → 真实 `end_update_gateway_drain()` 后 B 转 running、marker 删除。
- **Scenario 3a（SIGKILL updater，运行中 gateway）**：updater 持 owner marker 后被 `SIGKILL`；gateway C 在 **0.616s** 内自动清理 stale marker、runtime 回到 running，进程存活（不再等 1h）。
- **Scenario 3b（SIGKILL updater，新 gateway 启动前）**：dead-owner marker 留盘后启动新 gateway D → D 启动即清理 stale marker，状态 running/drain_requested=false，并可再次真实 drain/cancel。
- **真实 vs 替代**：真实=4 个 gateway 进程（A/B/C/D）、真实 control socket、真实 marker、真实 CLI 子进程、真实 update drain/restart helpers、真实 SIGUSR1 exit 75、真实 detached `gateway run --replace` 重启、真实 SIGKILL updater。替代=update 的 git fetch/pull 与 pip/uv install 未执行、`_cmd_update_impl` 本体未在 E2E 中调用（begin/finally 接线由 mocked update 测试覆盖）；`launchctl`/`systemctl` PATH stub 屏蔽；`sitecustomize` 将 `pwd.getpwuid().pw_dir` 指向临时 HOME，避免触碰真实 `~/.intellect`/launchd plist。

### 2.2 R-02 真实 loopback OAuth 网络验收（PASSED）

证据：`run_r02_loopback_e2e.sh`、`r02_loopback_e2e.log`、`r02_loopback_oauth_transcript.json`、`r02_loopback_oauth_README.md`、`tests/tools/_loopback_oauth_harness.py`、`tests/tools/test_mcp_oauth_loopback_e2e.py`。

- **initial_flow**：真实 `GET /.well-known/oauth-protected-resource/mcp-a` → `GET /.well-known/oauth-authorization-server` → `POST /register`（DCR）→ `GET /authorize`（PKCE S256/resource/state）→ 302 真实跟随 `/callback` → `POST /token`（authorization_code，PKCE 校验通过）→ `/mcp-a` 先 401 后 Bearer 200；token/client/meta 三文件均写 `intellect_resource=http://127.0.0.1:<port>/mcp-a`；对 `/mcp-b` 检查返回无 token/client/meta 且文件保留。
- **refresh_flow**：将落盘 token `expires_at` 回写为过去 → 冷加载 → 真实 `POST /token grant_type=refresh_token`（`rt-1`）→ 轮换 at-2/rt-2 落盘、resource 保持、无重新 PRM/ASM/DCR/authorize，资源请求带新 bearer 200。
- **url_switch_flow**：同名 server 改 `/mcp-b` 后旧 token/client/meta 被忽略且不删；首个 `/mcp-b` 请求 `had_authorization=false`（旧 bearer 未复用）→ 401 → 全新 DCR/authorize/token（resource=`/mcp-b`）→ 200，三文件重绑。
- 覆盖边界：受保护资源是最小 401/200 HTTP 端点，不是完整 MCP JSON-RPC 服务器；无 TLS/公网/真实第三方认证；浏览器 UI 用程序化 GET 跟随 302 替代。

### 2.3 R-07 浏览器回归

证据：`results/hermes-ref-hardening/browser-e2e/`（`fixture-setup.py`、`run-e2e.mjs`、`e2e-result.json`）与 `01-messages-initial-30.png`、`02-messages-after-60.png`、`03-messages-all-75.png`。

- 隔离 WebUI 9129 + headless Chrome 159 CDP 9226 + 75 条合成消息：首屏 30 条（UID `local-sidecar-2bf797a8f47f-45..74`）→ 点击 `#loadOlderIndicator` 发 `msg_before_uid=local-sidecar-2bf797a8f47f-45&msg_limit=30` → 60 条 → 再点击发 `...-15` → 75 条；唯一 UID 30/60/75、无重复、按钮消失、顶栏 30→60→75；6 项断言全 `true`。

## 3. 交付物清单

**代码（工作区未提交）：**
- R-06：`gateway/drain_control.py`、`gateway/control_socket.py`、`gateway/run.py`、`gateway/command_handlers.py`、`gateway/agent_runner.py`、`gateway/infrastructure_handlers.py`、`gateway/supervisor.py`、`intellect_cli/gateway.py`（+ 前轮 `intellect_cli/main.py` update 接线）
- R-02：`intellect_cli/mcp_catalog.py`、`intellect_cli/mcp_config.py`
- R-04：`agent/tool_attempts.py`、`agent/tool_executor.py`、`model_tools.py`、`agent/agent_runtime_helpers.py`、`tools/code_execution_tool.py`（注释）
- R-07：`webui/api/routes.py`
- R-08：`agent/context_engine.py`、`agent/conversation_loop.py`、`agent/conversation_compression.py`

**测试：**
- 新增：`tests/tools/_loopback_oauth_harness.py`、`tests/tools/test_mcp_oauth_loopback_e2e.py`、`tests/tools/test_tool_attempt_direct_calls.py`、`tests/gateway/test_background_work_drain.py`
- 扩展：`tests/intellect_cli/test_mcp_catalog.py`（+8）、`tests/intellect_cli/test_mcp_config.py`（+10）、`tests/agent/test_tool_attempts.py`、`tests/agent/test_tool_attempt_fail_closed.py`（+5）、`tests/gateway/test_control_socket_drain.py`（+14）、`tests/intellect_cli/test_gateway_drain_cli.py`（+7）、`tests/webui/test_session_message_cursor.py`（10→16）、`tests/agent/test_context_engine_contract.py`（40→46）、`tests/gateway/restart_test_helpers.py`
- 真实 E2E 脚本/产物：`results/hermes-ref-hardening/`（R-06 多进程脚本与日志、R-02 loopback harness/脚本/转录、R-07 browser-e2e/截图）

**文档：**
- 手册 `docs/hermes-ref-hardening-manual.md`；调研 `outline/hermes-ref-hardening-research.md`；大纲 `outline/hermes-ref-hardening.md`；用例 `cases/hermes-ref-hardening/`；spec `spec/hermes-ref-hardening-spec.md`；本报告。

## 4. 受限注记（R6）

1. **R-06 update 范围**：真实多进程 E2E 使用真实 gateway 进程/control socket/marker/CLI/update drain+restart helpers 与真实 SIGUSR1 重启，但未执行 git/pip 取代码步骤，也未端到端调用 `_cmd_update_impl` 本体（接线由 mocked update 测试覆盖）；`launchctl`/`systemctl` 用 stub 屏蔽；真实聊天平台/LLM 后台任务未实跑（阻断/跟踪/等待/超时取消由真实 asyncio task 单测覆盖）；被取消的后台同步 agent 线程无法强杀（既有 interrupt 边界）。dead-owner marker 无读取方时可能留盘但判不活跃；PID 复用保护依赖 `owner_start_time`（macOS/Linux 已验证）；multiplex supervisor owner 透传/聚合仅单测，未真实 E2E；supervisor 未聚合 `active_background_tasks`；现有 runtime 健康行外部 drain 时仍可能显示既有 `Gateway draining for shutdown` 文案，CLI `External drain`/`Active background tasks` 为权威信息。
2. **R-02 范围**：catalog 探测期间仍会临时把 `auth: oauth` 写入配置（正常/异常由 finally 剥离）；若探测中被 SIGKILL 仍可能留下无 token 标记（重跑 install 或 login 可修复）。loopback 覆盖真实 HTTP OAuth/provider/storage/URL 绑定，但不是完整 MCP JSON-RPC 服务器，未运行交互式 `mcp install/login` CLI 或真实第三方 MCP；首次 MCP 全量回归有一例既有 startup 时序断言在并行负载下抖动，单跑/复跑通过。
3. **R-04 范围**：远程 `execute_code` file-RPC 路径未起真实远程后端（本地 UDS RPC 顺序+并发已真实测试，二者共用 `propagate_context_to_thread`）；并发批次在 worker 启动前取消会留下保守的 started attempt（可能提示结果未知）；executor 管理的顶层调用在 ACP 编辑审批前已记录 attempt，ACP 拒绝时可能留 error attempt；独立 MCP transport 等无 agent 上下文调用保持旧行为不记录。
4. **R-07 范围**：位置型 UID 对原地改内容/追加/尾部截断稳定；中间/头部插入、删除或重排会移动后续位置并改变 UID；尾部截断后再追加可能复用被释放的位置（无 tombstone）；更改显式 `id` 会改变身份 UID；state.db row id/显式 id 行为不变。
5. **R-08 范围**：快照覆盖主循环每次实际 API 请求尝试（含内部 retry/fallback）；SDK 内部重试计为一次 attempt；MoA fan-out、压缩摘要、max-iterations 汇总等辅助调用不单独发快照；未实际请求的 guard/kwargs 失败不发；压缩/长度重启进入新外层迭代时 api_call_number 递增、attempt_number 重置 1。ValueError 失败 outcome 仅在 lazy `compress_context` 且 engine 覆写 `on_compaction_outcome` 时发送；直接调用 check 仍只 raise；outcome 同时填 failure_reason 与 feasibility_error。
6. **环境/既有失败**：`tests/intellect_cli/test_gateway_wsl.py` 2 条在 macOS 因无 `systemctl` 失败；`tests/run_agent/test_run_agent.py` 整文件仍避免（上一轮已知挂起）；R-08 邻近回归 1 例既有 env_probe `pip --version` 超时单跑通过；未跑全仓库测试套件。`test_durations.json` 已还原；临时 gateway/Chrome/HTTP 服务、`/tmp` fixture 与结果目录 `__pycache__` 已清理。

## 5. 遗留建议（不阻塞）

- 若需把 update 本身纳入真实 E2E：可在隔离 checkout/venv 上用本地 git remote 运行完整 `intellect update`（当前避免触碰真实工作区/安装）。
- R-02：可把 catalog 探测期间临时 `auth: oauth` 改为完全内存/临时配置覆盖，消除探测被 SIGKILL 的瞬时标记窗口；并可把 loopback 资源升级为真实 MCP JSON-RPC 服务器。
- R-04：远程 file-RPC 后端可加入真实集成测试；ACP 编辑审批可移到 attempt 记录前；取消前预录 attempt 可考虑在确认未启动时清理。
- R-07：如需覆盖中间插入/删除/重排稳定，需持久化 UID/tombstone（会引入 sidecar 写入/迁移设计）。
- R-08：可按需覆盖 MoA/辅助调用快照，或将 `feasibility_error` 接入 UI 告警展示。
- 合并前建议 CI 跑全量测试。

## 6. 九步闭环声明

1. 调研：`outline/hermes-ref-hardening-research.md`（H-01..H-05 代码地图与环境）
2. 手册：`docs/hermes-ref-hardening-manual.md`（更新后的入口/行为/错误路径/边界）
3. 手册↔代码检视：逐项核对实现与手册，差异/限制记入 spec §4 与报告 §4
4. 大纲/用例：`outline/hermes-ref-hardening.md`、`cases/hermes-ref-hardening/TC-HRH-*.md`
5. 执行与缺陷：`spec/hermes-ref-hardening-spec.md` H-01..H-05
6. 修复：五块任务并行落地（R-06/R-02/R-04/R-07/R-08 二轮）
7. 审查/构建：review 全部 diff；`node --check`、`py_compile` 通过；真实多进程 E2E、loopback OAuth E2E、浏览器回归、离线回归全部通过（本地库代码，未部署真实运行库，R6）
8. 回归：25 文件 603 passed；WebUI/SessionDB 31 文件 524 passed；MCP 34 文件 659 passed；R-06 回归 239/310/157/525；R-08 5 文件 185；真实 E2E 47 assertions；浏览器 6 项全 true
9. 终检/报告/归档/记忆：本报告 + spec + 手册 + 用例 + 证据；清理/还原见 §4/§6；项目记忆见下

### 项目记忆更新

- 回归口令：`scripts/run_tests.sh` 针对 R-02/R-04/R-06/R-07/R-08 新增测试文件集合（见 §2）；真实 E2E 脚本：`run_r02_loopback_e2e.sh`（R-02）、`r06-multiprocess-e2e.py`（R-06）、`browser-e2e/run-e2e.mjs`（R-07，需隔离 WebUI 9129 + Chrome CDP 9226）。
- R-06：drain marker 增 `owner_pid`/`owner_start_time`；owner 死亡自动失效并清理；`begin_update_gateway_drain` 自动带 owner；后台工作任务 `_background_work_tasks`，external drain 阻止 queue/steer/background/review/retry；`_drain_active_agents` 等待 active agents + 后台工作，超时 `_cancel_background_work_tasks`；control socket status 增量 `active_background_tasks`。
- R-02：catalog 探测后 `_drop_unbacked_catalog_oauth_auth` 按匹配 token 保留/剥离 auth；`cmd_mcp_login` 支持无 auth 标记 URL server 并在成功取得匹配 token 后 `_ensure_oauth_auth_marker`；loopback OAuth harness 覆写 PRM/ASM/DCR/authorize/token/refresh 真实链路。
- R-04：`tool_attempt_context`/`managed_tool_attempt_call`/`consume_managed_tool_attempt_call` ContextVar；顺序/并发 executor 在回调/checkpoint 前预录 attempt；`handle_function_call` 中央 gate 覆盖直接/嵌套调用（execute_code 本地 RPC 已验证），无上下文保持旧行为。
- R-07：无显式 id 的 sidecar UID 改用 `local-sidecar-<session token>-<raw index>`（回退 `local-pos-...`）；原地改内容/追加/尾截断稳定，中间插入/删除/重排边界已记录；state row id/显式 id 不变。
- R-08：快照按每次实际 API 请求尝试发送（`api_call_number` 外层、`attempt_number` attempt，首次 phase=turn_start 其余 api_call）；`CompactionOutcome.success` 需 `feasibility_error is None`；ValueError 先发失败 outcome 再 raise。
- 测试 runner 会改写 `test_durations.json`，每轮收尾需还原；真实 E2E 临时脚本/日志归档 `tests/e2e-tests/results/hermes-ref-hardening/`。

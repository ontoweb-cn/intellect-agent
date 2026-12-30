# hermes-ref-residuals Spec（调研/缺陷/修复方案）

> **日期**：2026-12-30
> **范围**：R-02–R-08 已实现项的残留/后续（非阻塞）；R-01 不在本批；R-03 仅记录设计边界。
> **基线**：intellect-agent main `b346fc9`（v0.7.4）上的未提交工作区（含 R-01–R-08 批次改动）
> **批准规则**：用户直接指示“调用九步交付技能实施：R-02–R-08 已实现项的残留/后续（非阻塞）”，视为预先授权，按九步连续执行，不另设审批等待点。
> **关联**：`docs/plans/2026-12-30-hermes-updates-reference-for-intellect-agent.md`、`tests/e2e-tests/reports/REPORT-hermes-ref-batch-2026-12-30.md` §4、`tests/e2e-tests/spec/hermes-ref-batch-spec.md` §4、手册 `docs/hermes-ref-residuals-manual.md`、调研 `tests/e2e-tests/outline/hermes-ref-residuals-research.md`、用例 `tests/e2e-tests/outline/hermes-ref-residuals.md`。

## 1. 缺陷/差距清单（修复前状态）

| 编号 | 功能 | 现状（修复前） | 根因/影响 | 修复方案 |
|---|---|---|---|---|
| F-01 | R-02 client/meta 绑定 | token 文件已绑定 server URL，但 `.client.json`/`.meta.json` 只按 server name 存取 | 同名 server 改 URL 后可能复用旧客户端注册/旧授权服务器元数据，把新服务器指向旧 token endpoint | 两文件写入 `intellect_resource`；读取不匹配则 warning+返回 None、文件保留；旧文件 adopt；unbound 保持旧行为；`_maybe_preregister_client` 同步绑定 |
| F-02 | R-02 mcp_config 接线 | `_oauth_tokens_present(name)` 使用未绑定 storage；`cmd_mcp_add` 在 provider 构建/探测成功但未拿 token 时可能持久化 `auth: oauth` | 绑定 URL 变化后误报已认证；未授权配置导致后续启动反复无 token 失败 | 传配置 URL 给绑定 storage；login/add 在确认匹配 token 后才认成功/保存 `auth: oauth`；失败“仍保存”无 token 时剥离该字段并提示 |
| F-03 | R-04 attempt fail-closed | attempt 写入失败只 warning 后继续执行 handler | 无法保证“未记录→不执行”，可能产生无法追溯的副作用 | 有持久化时写失败抛专用错误/返回可区分结果，顺序与并发路径跳过 handler 并返回明确“工具未启动”结果；无持久化保持旧行为；blocked/probe 不写 attempt；补独立测试 |
| F-04 | R-05 CLI jitter | `cronjob` 工具/API 支持 `jitter_seconds`，但 `intellect cron create/edit` 无参数 | CLI 用户无法设置/清除 jitter | parser 增 `--jitter-seconds`（int），cron.py 透传 create/update，输出/list 展示，补测试 |
| F-05 | R-06 CLI/update drain | control socket 已有 drain 动词，但 CLI 无入口、update 未接、cron ticker 不感知 drain | 运维/更新无法从 CLI 使用 drain；gateway 内 cron ticker 在 drain 期间仍触发新任务 | 新增 `gateway drain`/`drain-cancel`（socket 优先、marker 回退）、status 展示、update 重启前请求并在 finally 清理（已有 drain 不误取消、gateway_mode 跳过）、cron ticker drain 期间跳过 tick |
| F-06 | R-07 WebUI 消息游标 | `/api/session` 仍用数字 `msg_before`/`msg_limit`，响应无 `message_uid`；前端 `_loadOlderMessages` 主路径累计 `msg_limit`、回退数字索引 | 追加新消息/并发刷新时数字索引可能漂移；外部无法按稳定身份取更旧历史 | 响应消息带稳定 `message_uid`（state.db row id / sidecar 确定性 UID）；新增 `msg_before_uid`（互斥/未知 400/旧参数兼容）与 `_oldest/_newest_message_uid`；前端主路径 UID 游标+去重+回退；补后端/静态/浏览器测试 |
| F-07 | R-07 importable rows 截断 | `read_importable_agent_session_rows*` 仅取 `max(limit*8, limit)` 候选后投影/过滤 | 过滤/空消息/压缩段候选占满时可见行不足 N，侧栏/网关 watcher 少显示会话 | 使用 keyset 分页循环累积并重新投影/过滤直到取满或耗尽；`limit=None` 取尽；legacy raw SQLite 同样循环；补测试 |
| F-08 | R-08 每 API 快照与第三方摘要 | 快照每轮仅一次；outcome summary 读私有 `_last_summary_text`；feasibility 非致命异常被吞 | 同轮工具循环后续 API 调用不可观测；第三方 engine summary 为空；可行性异常不可见 | 每 API 调用发 snapshot（首次 turn_start、后续 api_call，新增 api_call_number）；新增 `ContextEngine.get_last_compaction_summary()` 并优先使用；`CompactionOutcome.feasibility_error` 记录脱敏异常并纳入 build/to_dict |
| F-09 | R-03 条件优化 | 极端并发下 `scope_version` 可能取更晚提交（上一轮明示为条件项） | 只在合并型 provider 竞争窗口有影响 | 本批不改行为，作为设计边界记录；若未来引入合并型 provider 再评估 `CommittedScopeVersions` |

## 2. 方案取舍

- **R-02**：不改变 token JSON 绑定字段/旧文件 adopt 语义；client/meta 沿用同一 `intellect_resource` 字段与规范化函数；模型反序列化前用 raw dict 校验，避免 pydantic 忽略额外字段导致漏检。
- **R-04**：保留“无持久化会话不记录但继续执行”的降级（避免破坏非 DB agent）；仅对“有持久化但写入失败”实行 fail-closed；finish/notice 查询仍 fail-open（不影响主流程）。不引入自动重跑。
- **R-05**：`--jitter-seconds` 为整数参数，0 清除、省略不修改；不改变 jitter 调度语义，CLI 仅透传到既有 cronjob 工具/API。
- **R-06**：drain 仍是可逆外部 marker，不强制中断已运行 turn/后台任务；CLI/update 优先 control socket，缺失时 marker 回退；update 只清理自己新建的 drain；cron ticker 在 drain 期间跳过新 tick（不阻断维护/退出）。
- **R-07**：WebUI 消息 UID 对 state.db 行使用持久化 row id；sidecar/legacy 使用确定性内容/身份哈希（不改写持久化文件）；`msg_before_uid` 仅增量、旧数字参数保留；importable rows 循环分页并保持压缩链投影语义。
- **R-08**：新增字段/方法全部增量、默认兼容；每 API 快照不改变 prompt/messages/缓存；feasibility 异常脱敏有界；`ValueError` 仍按硬拒绝抛出。

## 3. 验证与结果

### 3.1 测试与回归

| 验证 | 命令（`scripts/run_tests.sh`，参数在 `--` 后） | 结果 |
|---|---|---|
| R-02 专项 | `tests/tools/test_mcp_oauth_resource_binding.py tests/tools/test_mcp_oauth_client_meta_binding.py tests/intellect_cli/test_mcp_config.py -- -q` | **3 files / 112 passed**（原 35 + 新 27 + mcp_config 50） |
| R-02 邻近 MCP 回归 | `tests/tools/test_mcp_*.py tests/intellect_cli/test_mcp_*.py -- -q` | **33 files / 641 passed** |
| R-04 专项 | `tests/agent/test_tool_attempts.py tests/agent/test_tool_attempt_fail_closed.py tests/run_agent/test_tool_call_guardrail_runtime.py tests/run_agent/test_tool_executor_contextvar_propagation.py tests/gateway/test_restart_resume_pending.py -- -q` | **5 files / 106 passed**（含新增 6 单测 + 13 集成） |
| R-04 邻近 | interrupt/guardrail/memory/run_agent 定向回归 | 91 passed + 27 passed |
| R-05 专项 | `tests/intellect_cli/test_cron_jitter_cli.py -- -q`；`tests/intellect_cli/test_cron.py tests/cron/test_cron_jitter.py -- -q` | **18 passed**；**32 passed** |
| R-06 专项 | `tests/gateway/test_control_socket_drain.py -- -q`；`tests/intellect_cli/test_gateway_drain_cli.py -- -q` | **19 passed**（原 15 + 新 4）；**25 passed** |
| R-06 update 回归 | `tests/intellect_cli/test_cmd_update*.py tests/intellect_cli/test_update_*.py tests/intellect_cli/test_uv_tool_update.py tests/gateway/test_update_streaming.py -- -q` | **157 passed** |
| R-06 gateway 邻近 | `tests/gateway/test_control_socket_drain.py tests/intellect_cli/test_gateway*.py tests/gateway/test_restart_drain.py tests/gateway/test_control_socket.py -- -q` | **366 passed, 2 failed**；2 条为 macOS 无 `systemctl` 的既有 WSL 环境测试失败（未改相关代码） |
| R-07 新增专项 | `tests/webui/test_session_message_cursor.py tests/webui/test_session_message_frontend_contract.py tests/webui/test_importable_agent_session_rows_pagination.py tests/plugins/platforms/test_api_server_session_pagination.py -- -q` | **4 files / 25 passed** |
| R-07 WebUI / SessionDB / update | `tests/webui/ tests/test_intellect_state.py tests/plugins/platforms/test_api_server_session_pagination.py tests/intellect_cli/test_cmd_update.py tests/intellect_cli/test_update_*.py tests/intellect_cli/test_uv_tool_update.py -- -q`（实际按文件展开） | **41 files / 647 passed** |
| R-08 契约 | `tests/agent/test_context_engine_contract.py tests/agent/test_context_engine.py tests/agent/test_context_engine_host_contract.py tests/run_agent/test_compression_feasibility.py tests/agent/test_context_compressor.py -- -q` | **5 files / 178 passed**（contract 40、feasibility 19） |
| R-08 邻近 | 压缩/手动压缩 14 文件 + loop 敏感测试 | 64 passed + 全部通过（见报告 §2） |
| 合并后定向总回归 | R-02–R-08 新增/修改 + 邻近 25 文件（见报告 §2） | **25 files / 576 passed, 0 failed** |
| 语法 | `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js`；修改 Python 文件 `py_compile` | 全部通过 |

### 3.2 真实浏览器与 CLI 验收

- **R-07 浏览器 E2E**（headless Chrome 159 + CDP 9226，隔离 WebUI 9129，合成会话 75 条消息）：侧栏真实鼠标点击打开会话 → 首屏 30 条（唯一 UID 30、truncated=true、oldestIdx=45）→ 点击 `#loadOlderIndicator` 发 `msg_before_uid=<首条UID>&msg_limit=30` → 60 条（唯一 UID 60、oldestIdx=15）→ 再次点击 → 75 条（唯一 UID 75、truncated=false、按钮消失、oldestIdx=0、首条 HRR message 00、末条 HRR message 74）；顶栏消息数 30→60→75。6 项检查全部 `true`。证据：`results/hermes-ref-residuals/`（3 张截图 + `browser-e2e/e2e-result.json` + `browser-e2e/run-e2e.mjs` + `fixture-setup.py`）。
- **R-05 / R-06 CLI 冒烟**（隔离 INTELLECT_HOME）：`cron create --jitter-seconds 300` 创建并输出 `Jitter: 300s`，`cron list` 展示；`gateway drain --json` 无 live socket 时回退 marker，`gateway status` 展示 `External drain`，`gateway drain-cancel --json` 清除 marker。证据：`results/hermes-ref-residuals/cli-smoke.txt`。
- 附带修复：`_loadOlderMessages` / `_ensureAllMessagesLoaded` 更新消息后调用 `syncTopbar()`，避免顶栏消息数停留在首屏 30；修复后浏览器截图显示 60/75。

## 4. 已知限制/风险（R6）

1. **R-07 消息身份**：state.db 行 UID 持久稳定；sidecar/legacy UID 由合并后消息身份/内容确定性派生，若原地修改已有 sidecar 消息内容会改变其 UID（追加新消息不影响旧 UID/cursor）。`messages=0` 元数据请求不校验 `msg_before_uid`。importable rows 的 `for_profile` 仍不计算 `actual_user_message_count`（既有行为）。
2. **R-06 update/CLI 验收范围**：未做真实 gateway 多进程/真实 update 重启 E2E；update 接线以 mocked helpers + fake subprocess 测试。若 updater 在重启窗口被 SIGKILL/断电，try/finally 无法执行，marker 由既有 1h max-age 兜底，也可 `intellect gateway drain-cancel` 手动清除。已运行中的 cron/agent 任务不强制中断（只阻止新 turn/新 tick）；multiplex 下无 PID 文件的子 profile 不会被预 drain；CLI drain/status 走 supervisor 既有 fan-out/聚合。
3. **R-02 范围**：`intellect_cli/mcp_catalog.py::install_entry` 仍按原有设计在探测前写 `auth: oauth`（首次连接才取 token，不在本批写范围，作为后续可选接线）；`_oauth_tokens_present` 遇意外内部异常仍保留原 fail-open=True 防御语义；未做真实 OAuth/网络授权验收。
4. **R-04 范围**：顺序路径的 `tool.started` 回调与 checkpoint 仍位于 attempt 写入之前（沿用原位置）；写失败时它们可能已发生，但 handler 确定未启动。finish 失败仍 best-effort warning；不走 executor 的低层直接工具调用不在覆盖范围。新增 `ToolAttemptWriteError` 目前仅 executor 调用，后续新调用方需处理。
5. **R-05 范围**：`--jitter-seconds` 仅 `cron create/add` 与 `cron edit`；`cron list` 仅对已设置 jitter 的 job 展示 Jitter 行；`intellect cron edit` 无任何其他更新时既有“No updates provided”仍生效。
6. **R-08 范围**：快照覆盖主对话循环每个外层 iteration 的首次真实 API 请求；同一调用的内部 retry/fallback 不重复发送；压缩摘要/ max-iterations 汇总/MoA fan-out 等辅助调用不单独发快照。`feasibility_error` 仅诊断，不影响 `success`；`ValueError` 硬拒绝仍抛出且不发 outcome（沿用既有测试契约）。
7. **环境/既有失败**：`tests/intellect_cli/test_gateway_wsl.py` 2 条在 macOS 因无 `systemctl` 失败（`supports_systemd_services()` 未改，测试 monkeypatch 未覆盖 `shutil.which`）；`tests/ci/test_updater_surface.py` 的 support-window fixture 过期（v0.7.4 进入窗口）；`tests/run_agent/test_run_agent.py` 整文件运行约 10 分钟未结束被中止（无 R-08 相关断言）；context 回归中 `test_anthropic_cache_read_and_creation_added` 为既有 localhost 探测 30s 超时。
8. **验证范围**：未跑全仓库测试套件；R-03 条件并发优化未实现（无对应合并型 provider 竞争验证场景）；真实 MCP OAuth、真实 gateway/update 长跑未覆盖。`test_durations.json` 已还原。

## 5. 裁决

- 按用户预先授权实施；限制项登记于报告受限注记，不阻塞交付。

> **后续加固（hermes-ref-hardening）**：本 spec §4 的 5 组受限项已由 `tests/e2e-tests/spec/hermes-ref-hardening-spec.md` / `REPORT-hermes-ref-hardening-2026-12-30.md` 处理：R-06 owner 失效/后台任务/真实多进程 E2E、R-02 catalog auth 时点+login 闭环+loopback OAuth、R-04 attempt 前移+直接调用覆盖、R-07 位置型 UID 编辑稳定、R-08 retry/fallback 快照+success 语义+ValueError outcome。残留边界以新报告 §4 为准。

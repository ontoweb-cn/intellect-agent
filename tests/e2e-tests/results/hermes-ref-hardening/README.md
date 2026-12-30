# hermes-ref-hardening 验收证据

> 日期：2026-12-30；模块：hermes-ref-hardening（第二轮：处理 residuals 报告 §4 的 5 组受限项）
> 全程隔离：临时 `/tmp` HOME/INTELLECT_HOME、临时端口、`launchctl`/`systemctl` PATH stub；未触碰真实 `~/.intellect`、真实系统服务、真实 MCP 网络/凭据或真实用户会话。
>
> **评审修复后复跑（2026-12-30）**：本目录下的 R-06 与 R-02 证据已按 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md) 复跑刷新；R-07 浏览器证据为加固轮结果（UID 方案未变，仍适用）。

## 1. R-06 真实多进程 gateway / update 重启 / updater SIGKILL

- 编排器：`r06-multiprocess-e2e.py`；独立 updater 驱动：`r06-updater-driver.py`。
- 结果：`r06-multiprocess-e2e-report.json`（**status=passed，47 assertions passed, 0 failed**，评审修复后复跑 `2026-12-30T05:11:43Z → 05:11:59Z`）、`r06-multiprocess-e2e.log` 及各 `r06-gateway-*.log`、`r06-cli-*`、`r06-updater-*`。
- 场景：
  1. 真实 `python -m gateway.run` 子进程 A + 真实 `.venv/bin/intellect gateway drain/status/drain-cancel`（`via=control-socket`、真实 marker、A 存活、cancel 恢复）。
  2. 真实 update 重启语义 A→B：独立 updater 进程调用真实 `begin_update_gateway_drain()` → 真实 detached restart watcher → 真实 `_graceful_restart_via_sigusr1()`（退出码 75）→ 新 gateway B（`gateway run --replace`）以 draining 启动 → 真实 `end_update_gateway_drain()` 后 B 转 running、marker 删除。
  3. 真实 updater 持 owner marker 后被 `SIGKILL`：运行中 gateway C 在 0.409s 内自动清理 stale marker 并回到 running；新 gateway D 启动前留 dead-owner marker 也能启动即清理并恢复接受工作。
- **真实**：4 个真实 gateway 进程（A/B/C/D）、真实 control socket、真实 marker、真实 CLI 子进程、真实 update drain/restart helpers、真实 SIGUSR1/exit 75、真实 `gateway run --replace` 重启、真实 SIGKILL updater。
- **替代/未执行**：update 的 `git fetch/pull` 与 `pip/uv install` 代码更新步骤未执行；`_cmd_update_impl` 本体未在 E2E 调用（其 begin/finally 接线由 mocked update 测试覆盖）；`launchctl`/`systemctl` 用 PATH stub 屏蔽；`sitecustomize` 把 `pwd.getpwuid().pw_dir` 指向临时 HOME；无聊天平台/LLM 后台任务实跑（后台任务阻断/跟踪/等待/超时取消由真实 asyncio task 单测覆盖）。

## 2. R-02 真实 loopback OAuth 网络验收

- 驱动：`run_r02_loopback_e2e.sh`（调用 `tests/tools/test_mcp_oauth_loopback_e2e.py` 与 `r02_loopback_oauth_acceptance.py`）；harness：`tests/tools/_loopback_oauth_harness.py`。
- 结果：`r02_loopback_e2e.log`（**PASSED**，pytest 5 passed，standalone 2.977s，评审修复后复跑 `2026-12-30T05:11:30Z → 05:11:40Z`）、`r02_loopback_oauth_transcript.json`、`r02_loopback_oauth_README.md`。
- 覆盖：真实 loopback HTTP `127.0.0.1` 临时端口上的 PRM → ASM → DCR → authorize(PKCE/state/resource) → 302 到**生产回调服务器**（独立端口）→ token(authorization_code) → 资源 401→Bearer 200；过期后真实 `grant_type=refresh_token` 轮换；同名 server 改 URL 后旧 token/client/meta 忽略且不删、旧 bearer 未发往新 URL、重新 DCR/authorize/token 并重绑。token/client/meta 三文件均带 `intellect_resource`；回调解析并回传 `iss`，AS 声明支持但缺失 `iss` 时 SDK 拒绝（pytest 负向用例）。
- 边界：受保护资源为最小 401/200 HTTP 端点，**不是完整 MCP JSON-RPC 服务器**；无 TLS/公网/真实第三方认证；仅“人工浏览器点击”用程序化 browser 驱动替代，回调服务器/handler 为生产路径；交互式 paste 由单测覆盖；CLI `mcp install/login` 交互流程由 mock probe 单测覆盖。

## 3. R-07 浏览器回归（新位置型 UID）

- 脚本/夹具：`browser-e2e/fixture-setup.py`（合成会话 `hrr000000001`，75 条消息）、`browser-e2e/run-e2e.mjs`；结果 `browser-e2e/e2e-result.json`。
- 环境：隔离 WebUI `127.0.0.1:9129`（`INTELLECT_WEBUI_STATE_DIR=/tmp/intellect-hrr-state-20261230`）+ headless Chrome 159 CDP 9226。
- 流程：真实鼠标点击侧栏会话 → 首屏 30 条（UID `local-sidecar-2bf797a8f47f-45..74`）→ 点击 `#loadOlderIndicator` 发 `msg_before_uid=local-sidecar-2bf797a8f47f-45&msg_limit=30` → 60 条 → 再点击发 `...-15` → 75 条；唯一 UID 30/60/75、无重复、按钮消失、顶栏 30→60→75；6 项断言全 `true`。
- 截图：`01-messages-initial-30.png`、`02-messages-after-60.png`、`03-messages-all-75.png`。

## 4. 复现提示

- R-06：`python tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py`（隔离脚本，运行后清理 `/tmp/ia-r06-e2e-*`；若中断请检查并清理残留 gateway 子进程/临时 home）。
- R-02：`bash tests/e2e-tests/results/hermes-ref-hardening/run_r02_loopback_e2e.sh`（loopback 端口随机；脚本自行清理）。
- R-07：按 `browser-e2e/fixture-setup.py` 生成隔离 fixture、启动 WebUI 9129 与 headless Chrome 9226 后运行 `node browser-e2e/run-e2e.mjs`；跑完清理 `/tmp/intellect-hrr-*`、`/tmp/chrome-hrr-profile` 并关闭服务。
- 其余自动化验证结果见 `REPORT-hermes-ref-hardening-2026-12-30.md` §2；测试 runner 会改写 `test_durations.json`，收尾需还原。

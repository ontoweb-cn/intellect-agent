# hermes-ref-residuals 验收证据

> 日期：2026-12-30；模块：R-02–R-08 已实现项的残留/后续；隔离数据：仅 `/tmp` 合成 fixture，不使用真实用户会话/真实 gateway 服务/真实 MCP 网络。

## 1. R-07 真实浏览器 E2E（headless Chrome 159 + CDP）

环境：macOS，headless Chrome 159（CDP 9226），隔离 WebUI `http://127.0.0.1:9129/`，fixture `/tmp/intellect-hrr-state-20261230`（1 个合成会话 `hrr000000001`，75 条 `HRR message 00..74`，profile default）。

| 步骤 | 用户操作 | 结果 | 截图/证据 |
|---|---|---|---|
| 1 | 打开 WebUI，真实鼠标点击侧栏 `E2E Residual Messages` | 首屏尾部窗口 30 条（HRR 45..74），30 个唯一 UID，`_messages_truncated=true`、`_oldestIdx=45`，顶部出现 `#loadOlderIndicator`；顶栏显示 30 messages | `01-messages-initial-30.png` |
| 2 | 点击 `#loadOlderIndicator` | 发出 `msg_before_uid=<首条 UID>&msg_limit=30`；加载 60 条（HRR 15..74），60 个唯一 UID、无重复，`_oldestIdx=15`、仍 truncated；顶栏 60 messages | `02-messages-after-60.png` |
| 3 | 再次点击 `#loadOlderIndicator` | 发出 `msg_before_uid=<新首条 UID>&msg_limit=30`；加载 75 条（HRR 00..74），75 个唯一 UID、无重复，`_messages_truncated=false`、`_oldestIdx=0`，按钮消失；顶栏 75 messages | `03-messages-all-75.png` |

- 断言结果（`browser-e2e/e2e-result.json`）：`initial30=true`、`firstOlder=true`、`all75=true`、`initialRequestUsesTailWindow=true`、`firstOlderRequestUsesUidCursor=true`、`secondOlderRequestUsesUidCursor=true`。
- 附带的 R-07 体验修复：`_loadOlderMessages` 与 `_ensureAllMessagesLoaded` 在消息窗口扩大后调用 `syncTopbar()`，使顶栏已加载消息数与实际列表一致（修复前 75 条仍显示 30 messages）。
- 复现步骤见 `browser-e2e/run-e2e.mjs` 与 `browser-e2e/fixture-setup.py`（默认本机端口 9129/9226；可用 `HRR_BASE`/`HRR_CDP` 覆盖）。

## 2. R-05 / R-06 真实 CLI 冒烟（临时 INTELLECT_HOME）

见 `cli-smoke.txt`（隔离 `/tmp/hrr-cli-home2`，未接触真实 `~/.intellect` / 真实 gateway 服务）：

- `intellect cron create '0 9 * * *' 'nightly digest' --jitter-seconds 300`：成功创建 job，输出 `Jitter: 300s` 与 next run；`cron list` 展示 `Jitter: 300s`。
- `intellect gateway drain --reason 'hrr smoke maintenance' --principal cli --json`：无 live control socket 时回退写 home marker（`via=marker-fallback`），返回 `draining=true`、`principal=cli`、reason/expires。
- `intellect gateway status`：展示 `External drain:` 区块（source=drain marker、Principal、Reason、Requested、Expires）。
- `intellect gateway drain-cancel --json`：清除 marker（`marker_removed=true`、`was_draining=true`、`draining=false`）。

## 3. 其他验收证据

- 后端/CLI/gateway/context 测试为离线单元/集成测试（`tmp_path` / 假 SessionDB / 假 engine）；结果见交付报告 §2。
- 已知环境性失败（与本批无关）：`tests/intellect_cli/test_gateway_wsl.py` 2 条在 macOS 上因 `systemctl` 不存在失败（`supports_systemd_services()` 既有实现未改）；`tests/ci/test_updater_surface.py` 的 support-window fixture 过期（v0.7.4 进入窗口）；`tests/run_agent/test_run_agent.py` 整文件曾挂起约 10 分钟被中止（无 R-08 相关断言）。
- R-03 为条件触发的并发优化（合并型 provider 竞争才需要 `CommittedScopeVersions`），本批未改行为，仅记录边界。

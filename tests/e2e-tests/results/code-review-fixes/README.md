# code-review-fixes 验收证据

> 日期：2026-12-30
> 对应：[REVIEW-code-quality-security-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-code-quality-security-2026-12-30.md)、[REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)、[code-review-fixes-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/code-review-fixes-spec.md)、[code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md)
> 隔离声明：全部测试/E2E 使用隔离 tmp `INTELLECT_HOME`/临时 DB/本地 loopback 端口/PATH stub；未触碰真实 `~/.intellect`、真实系统服务、真实 OAuth provider 或公网。

## 1. 集成回归（lead 复跑）

- `regression-batch1.log`：65 files / **1607 tests passed, 0 failed**（R-04、R-08、R-03、R-05、State/API、WebUI、Gateway 核心、MCP 定向；64.1s）。
- `regression-batch2.log`：103 files / **2136 tests passed, 0 failed**（Gateway 20 文件、CLI/update 17 文件、cron 全目录、memory 邻近、MCP 全量 34 文件、工具/中断邻近；85.6s）。
- 两批均通过 `scripts/run_tests.sh ... -- -q` 执行，日志含 per-file 结果与 Summary；每轮后 `test_durations.json` 已还原。

## 2. 真实 E2E 复跑（修复后）

- **R-02 loopback OAuth**：`r02` 生产回调 + `iss` + 独立回调端口 + 缺失 iss 负向。
  - 最新证据位于 `tests/e2e-tests/results/hermes-ref-hardening/`：[r02_loopback_e2e.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_e2e.log)、[r02_loopback_oauth_transcript.json](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_transcript.json)、[r02_loopback_oauth_README.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_README.md)。
  - 结果：pytest 5 passed（4.4s）；standalone 2.977s PASSED；`2026-12-30T05:11:30Z → 05:11:40Z`。
- **R-06 真实多进程 gateway / update restart / updater SIGKILL**：
  - `r06-lead-rerun.out` 为 lead 复跑控制台摘要；结构化结果/日志位于 `tests/e2e-tests/results/hermes-ref-hardening/`：[r06-multiprocess-e2e-report.json](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e-report.json)、[r06-multiprocess-e2e.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.log)。
  - 结果：**47 assertions passed, 0 failed**；4 个真实 gateway 进程；SIGKILL 自动释放 0.409s；`2026-12-30T05:11:43Z → 05:11:59Z`；临时目录已清理。

## 3. 静态检查

- `git diff --check` → exit 0。
- 全部修改 Python 文件 `py_compile` 通过。
- `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js` 通过。

## 4. 复跑命令

```bash
# 集成回归（按需拆分）
scripts/run_tests.sh <batch files...> -- -q
# R-02 loopback
bash tests/e2e-tests/results/hermes-ref-hardening/run_r02_loopback_e2e.sh
# R-06 真实多进程 E2E（隔离 /tmp，自动清理）
.venv/bin/python tests/e2e-tests/results/hermes-ref-hardening/r06-multiprocess-e2e.py
```

> 注意：R-06 脚本拒绝真实 `~/.intellect`/非临时 HOME；R-02 脚本使用临时端口；执行测试 runner 后请还原 `test_durations.json`。

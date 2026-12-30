# TC-PRCG-B：Windows 跨平台隐患排查（Lint / F-02）

> 证据目录：`tests/e2e-tests/results/post-release-ci-gates/`（本组无浏览器 UI，证据为命令输出与 diff，R6-1）
> 前置依赖：本地 `main` = `3095fc0`；`.venv` 可用；`gateway/control_socket.py:376` 基线命中
> 隔离声明（R3/R5）：只修改 `gateway/control_socket.py` 与 `tests/gateway/test_control_socket_hardening.py`；socket 测试使用 `tmp_path` 临时目录；`test_durations.json` 每轮还原
> 原生弹窗约定：无弹出窗口
> R6 现状口径：无 UI；以真实 CLI 静态检查 + 单测 + 远端 Lint run 为证据

## 组头说明

- 测试对象：`scripts/check-windows-footguns.py`、`gateway/control_socket.py`、`tests/gateway/test_control_socket_hardening.py`、`tests/test_lint_config.py`
- 关联手册：§4.1、§4.2、§4.3
- 基线命令：`.venv/bin/python scripts/check-windows-footguns.py --all`
- 证据命名：`baseline-B*.log`、`post-B*.log`、`post-B2-footguns-diff.diff`

## TC-PRCG-B1：基线复现——全仓 Windows footgun 命中

| 项 | 内容 |
|---|---|
| 目的 | 确认 Lint 红灯的唯一命中与位置 |
| 前置条件 | HEAD=`3095fc0` |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §4.1、§4.3 |
| 证据文件 | `baseline-B1-footguns.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `.venv/bin/python scripts/check-windows-footguns.py --all > results/.../baseline-B1-footguns.log 2>&1; echo EXIT:$? >> ...` | 退出码 1；`✗ 1 Windows footgun(s) found across 744 file(s) scanned.`；`gateway/control_socket.py:376: [bare os.getuid / os.geteuid / os.getgid]` | `baseline-B1-footguns.log` |
| 2 | `sed -n '368,384p' gateway/control_socket.py` | 可见第 376 行 `expected = os.getuid()` 位于 `try/except Exception` 中 | 终端记录 / `baseline-B1-context.log` |

## TC-PRCG-B2：修复——全仓扫描 0 命中，且未用违规掩码

| 项 | 内容 |
|---|---|
| 目的 | 验证 `gateway/control_socket.py` 改为平台安全写法，门禁转绿 |
| 前置条件 | TC-PRCG-B1 已复现；完成源码修复 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §4.2、§4.3 |
| 证据文件 | `post-B2-footguns.log`、`post-B2-footguns-diff.diff` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `.venv/bin/python scripts/check-windows-footguns.py --all > results/.../post-B2-footguns.log 2>&1; echo EXIT:$? >> ...` | 退出码 0；无 footgun 命中 | `post-B2-footguns.log` |
| 2 | `git diff -- gateway/control_socket.py > results/.../post-B2-footguns-diff.diff` | diff 仅将裸 `os.getuid()` 改为 `getattr(os, "getuid", None)` 平台门控 + 缺失时 fail-open；未添加 `# windows-footgun: ok` 等豁免注释，未改无关逻辑 | `post-B2-footguns-diff.diff` |
| 3 | `.github/workflows/lint.yml` 保持 `python scripts/check-windows-footguns.py --all` 无 `|| true` / `--exit-zero` | 与基线一致，未被本轮修改 | `git diff --stat` |

## TC-PRCG-B3：新增回归——`os.getuid` 缺失时 `_peer_allowed` 安全放行

| 项 | 内容 |
|---|---|
| 目的 | 覆盖 Windows/无 `os.getuid` 环境下 `_peer_allowed` 的行为，防止修复引入异常或误拒绝 |
| 前置条件 | TC-PRCG-B2 修复完成；新增测试 `test_peer_allowed_when_getuid_unavailable_is_fail_open` |
| 测试数据 | 无文件夹具；测试用 `monkeypatch` 模拟 `os.getuid` 属性不存在、`_peer_uid` 返回非 `None` |
| 优先级 | P0 |
| 关联手册章节 | §4.2、§4.3 |
| 证据文件 | `post-B3-new-test.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/gateway/test_control_socket_hardening.py -- -q -k getuid_unavailable > results/.../post-B3-new-test.log 2>&1; echo EXIT:$? >> ...` | `1 passed`，退出码 0；`os.getuid` 缺失时不抛异常且返回 `True`（无法验证即放行） | `post-B3-new-test.log` |
| 2 | `git checkout -- test_durations.json` | 缓存还原 | `git status --short` |

## TC-PRCG-B4：既有 peer 校验行为回归

| 项 | 内容 |
|---|---|
| 目的 | 确认同 UID 放行、异 UID 拒绝、peer UID 不可用放行等既有行为未被破坏 |
| 前置条件 | TC-PRCG-B2 完成 |
| 测试数据 | 无；测试使用 `tmp_path` socket |
| 优先级 | P0 |
| 关联手册章节 | §4.3 |
| 证据文件 | `post-B4-control-socket-tests.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/gateway/test_control_socket_hardening.py tests/gateway/test_control_socket.py tests/gateway/test_control_socket_drain.py -- -q > results/.../post-B4-control-socket-tests.log 2>&1; echo EXIT:$? >> ...` | 三个文件全部通过、退出码 0；hardening 文件测试数由 5 增至 6 | `post-B4-control-socket-tests.log` |
| 2 | `git checkout -- test_durations.json` | 缓存还原 | `git status --short` |

## TC-PRCG-B5：Lint 门禁接线与配置回归

| 项 | 内容 |
|---|---|
| 目的 | 确认 Windows footgun 检查仍是 blocking、未被掩码 |
| 前置条件 | 无 |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §4.2 |
| 证据文件 | `post-B5-lint-config.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/test_lint_config.py -- -q > results/.../post-B5-lint-config.log 2>&1; echo EXIT:$? >> ...` | 全部通过、退出码 0（含 `test_workflow_has_blocking_windows_footgun_step`） | `post-B5-lint-config.log` |
| 2 | `grep -n 'check-windows-footguns.py --all' .github/workflows/lint.yml` | 命中且无 `|| true` / `--exit-zero` | `post-B5-lint-config.log` |
| 3 | `git checkout -- test_durations.json` | 缓存还原 | `git status --short` |

> 回归修订日期：2026-12-30：`scripts/run_tests.sh` 以文件为粒度调度，pytest node-id（`文件::用例`）不会被发现；B3 改为文件 + `-- -q -k getuid_unavailable` 过滤。另：修复时清理了本测试文件既有的未使用 `import json`，使改动文件 ruff 干净（不影响断言）。

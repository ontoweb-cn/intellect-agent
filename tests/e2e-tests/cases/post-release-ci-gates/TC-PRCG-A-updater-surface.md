# TC-PRCG-A：更新器懒加载面冻结（Tests / F-01）

> 证据目录：`tests/e2e-tests/results/post-release-ci-gates/`（本组无浏览器 UI，证据为命令输出与 diff，R6-1）
> 前置依赖：本地 `main` = `3095fc0`；本地已 fetch tag `v0.7.5`；`.venv` 可用；远端 `Tests` 红灯 run `52695592188` 作为背景证据
> 隔离声明（R3/R5）：只重写 `tests/fixtures/updater_surface.json`；`scripts/run_tests.sh` 产生的 `test_durations.json` 缓存每轮 `git checkout -- test_durations.json` 还原；不写业务数据
> 原生弹窗约定：无弹出窗口，全部命令非交互执行
> R6 现状口径：本模块无 UI 页签/弹窗，以真实 CLI 命令 + 真实 CI run 作为等价证据；截图要求不适用，证据文件为 `.log` / `.diff`

## 组头说明

- 测试对象：`scripts/audit_updater_surface.py`、`tests/fixtures/updater_surface.json`、`tests/ci/test_updater_surface.py`、`tests/scripts/test_version_carriers.py`
- 关联手册：§3.1、§3.2、§3.3、§3.4
- 基线命令（与 CI 对齐）：`scripts/run_tests.sh tests/ci/test_updater_surface.py`
- 证据命名：`baseline-A*.log`、`post-A*.log`、`post-A2-fixture.diff`

## TC-PRCG-A1：基线复现——新 tag 进入支持窗口但 fixture 未覆盖

| 项 | 内容 |
|---|---|
| 目的 | 在修复前确认 Tests 红灯的根因就是 fixture 缺少 `v0.7.5` |
| 前置条件 | HEAD=`3095fc0`；`tests/fixtures/updater_surface.json` tags 不含 `v0.7.5`；本地存在 tag `v0.7.5` |
| 测试数据 | 无外部夹具；使用仓库真实 tag 与 fixture |
| 优先级 | P0 |
| 关联手册章节 | §3.1、§3.3 |
| 证据文件 | `baseline-A1-updater-surface.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `git rev-parse --short HEAD && git tag -l v0.7.5` | 输出 `3095fc0` 与 `v0.7.5` | 终端记录 |
| 2 | `.venv/bin/python - <<'PY' ... print(fixture tags, rule) ... PY` | tags 为 10 个（至 `v0.7.4`），rule 为 12 个月/最少 3 tag | `baseline-A1-fixture-before.log` |
| 3 | `scripts/run_tests.sh tests/ci/test_updater_surface.py -- -q > results/.../baseline-A1-updater-surface.log 2>&1; echo EXIT:$? >> ...` | 退出码非 0；`FAILED ...::test_fixture_covers_the_support_window`；断言 `['v0.7.5']` | `baseline-A1-updater-surface.log` |
| 4 | `git checkout -- test_durations.json` | 无缓存副作用残留 | `git status --short` |

## TC-PRCG-A2：修复——重新生成 fixture，窗口覆盖、规则不变、diff 可解释

| 项 | 内容 |
|---|---|
| 目的 | 用官方工具重建冻结面，确认只做预期变化 |
| 前置条件 | TC-PRCG-A1 已复现；`v0.7.5` 已在本地 tag 中 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §3.2、§3.4 |
| 证据文件 | `post-A2-audit-write.log`、`post-A2-fixture.diff` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `.venv/bin/python scripts/audit_updater_surface.py --write > results/.../post-A2-audit-write.log 2>&1` | 输出 `support window ... v0.7.5`；`✓ wrote tests/fixtures/updater_surface.json`；`current-tree check: all frozen names import cleanly` | `post-A2-audit-write.log` |
| 2 | `.venv/bin/python - <<'PY' ... 检查 tags/rule/entries ... PY` | tags 11 个且含 `v0.7.5`；rule 保持 `window_months=12, min_tags=3`；entries 由 67 增至 69 | `post-A2-fixture-check.log` |
| 3 | `git diff -- tests/fixtures/updater_surface.json > results/.../post-A2-fixture.diff` | diff 仅增补 `v0.7.5` 相关 tag 列表与新冻结条目；无删除旧 tag/旧条目 | `post-A2-fixture.diff` |
| 4 | `git status --short` | 仅预期修改文件出现 | 终端记录 |

## TC-PRCG-A3：冻结名当前树可导入 + fixture 行为契约

| 项 | 内容 |
|---|---|
| 目的 | 验证 fixture 覆盖支持窗口且所有冻结名在当前树可导入 |
| 前置条件 | TC-PRCG-A2 完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §3.2、§3.3 |
| 证据文件 | `post-A3-updater-surface.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/ci/test_updater_surface.py -- -q > results/.../post-A3-updater-surface.log 2>&1; echo EXIT:$? >> ...` | `7 passed`，退出码 0（含 `test_fixture_covers_the_support_window` 与 `test_frozen_names_import_on_the_current_tree`） | `post-A3-updater-surface.log` |
| 2 | `git checkout -- test_durations.json` | 缓存还原 | `git status --short` |

## TC-PRCG-A4：版本载体 discovery 无未知文件（跨文件联动）

| 项 | 内容 |
|---|---|
| 目的 | 确认新增九步资产与手册未触发版本载体 discovery 误报 |
| 前置条件 | 步骤 1–4 的 `docs/` 与 `tests/e2e-tests/` 资产已写入 |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §3.4 |
| 证据文件 | `post-A4-version-carriers.log`、`post-A4-unknown-carriers.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `.venv/bin/python - <<'PY' ... print(vc.discover_unknown_carriers(Path('.'))) ... PY > results/.../post-A4-unknown-carriers.log 2>&1` | 输出 `unknown: []` | `post-A4-unknown-carriers.log` |
| 2 | `scripts/run_tests.sh tests/scripts/test_version_carriers.py -- -q > results/.../post-A4-version-carriers.log 2>&1; echo EXIT:$? >> ...` | 全部通过，退出码 0 | `post-A4-version-carriers.log` |
| 3 | `git checkout -- test_durations.json` | 缓存还原 | `git status --short` |

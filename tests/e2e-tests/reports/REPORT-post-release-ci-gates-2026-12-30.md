# REPORT-post-release-ci-gates-2026-12-30

> 模块：post-release-ci-gates（v0.7.5 发布后 main 三条 CI 门禁回绿）
> 基线：`main` = `3095fc0`（已发布 tag `v0.7.5`）
> 日期：2026-12-30
> 用户手册：[post-release-ci-gates-manual.md](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)
> 方案/批准门：[post-release-ci-gates-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/post-release-ci-gates-spec.md)
> 大纲：[post-release-ci-gates.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates.md)
> 调研：[post-release-ci-gates-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-research.md)
> 项目记忆：[post-release-ci-gates-memory.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-memory.md)
> 证据目录：[results/post-release-ci-gates](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates)
> 评审整改（2026-12-30）：本报告的统计计数（23→20）与 D4 证据已在整改中修正/补充，处置见 [REPORT-post-release-ci-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-review-fixes-2026-12-30.md)。

## 1. 结论摘要

| 缺陷 | 基线（修复前） | 修复提交 | 本地验收（修复后） | 远端门禁验收 |
|---|---|---|---|---|
| **F-01** Tests：updater 冻结面缺 `v0.7.5` | `test_updater_surface.py`：1 failed / 6 passed；`missing ['v0.7.5']` | `f663d0f` | `test_updater_surface.py` **7 passed**；`test_version_carriers.py` **15 passed**；`unknown []` | Tests run [52751007186](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007186) **success**（6m43s，6 shards + 辅助 jobs） |
| **F-02** Lint：`control_socket.py:376` 裸 `os.getuid()` | `Windows footguns`：1 hit / 744 files，exit 1 | `8205065` | `--all` **0 hits / 744 files**，exit 0；控制 socket 测试 **49 passed**（hardening 5→6）；`test_lint_config.py` **6 passed**；ruff 改动文件通过 | Lint run [52751007155](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007155) **success**（34s，5/5 jobs） |
| **F-03** Rust CI：`serde_json 1.0.150` 命中 3 个 RustSec 漏洞 | `cargo deny check advisories` FAILED（RUSTSEC-2026-0649/0650/0659）；`cargo audit`：`3 vulnerabilities found!` | `bd42565` | `cargo deny check` **advisories/bans/licenses/sources 全 ok**；`cargo audit` **exit 0**（仅 1 条既有 allowed warning）；`cargo test --no-default-features` **202 passed**（≥84） | Rust CI run [52751007215](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007215) **success**（3m21s，5/5 jobs 含 `rust-full`、`rust-python-verify`） |

- **总体判断**：三项门禁缺陷全部修复并在远端 `main` 转绿；改动范围严格限定为 1 个 fixture、1 处 Python 守卫（+1 回归测试）、1 个 lockfile 包版本升级，以及九步交付文档/证据；未触碰版本号、tag、Release、stable、Docker/Gitee 产物。
- **最终仓库状态**：本地 `main` = `github/main` = `origin/main`；工作区干净；`v0.7.5` tag 对象（`15aadac` → `a9c7355`）未变。
- **提交链**（自 `3095fc0` 起）：`f663d0f` → `8205065` → `bd42565` → `0dbad38` → `785463d` → `2b989c5` → 最终收尾提交（仅 `.md`：报告/记忆/用例回填；由 `git log -1` 查看）。

### 1.1 关键数据（修复前后对比）

| 指标 | 修复前 | 修复后 |
|---|---|---|
| updater fixture tags / entries | 10 / 67 | 11（含 `v0.7.5`）/ 69（+2，无移除；rule 不变） |
| updater surface 测试 | 1 failed, 6 passed | 7 passed |
| 全仓 Windows footguns | 1（`gateway/control_socket.py:376`） | 0（744 files 扫描） |
| control socket 相关测试 | 54 passed（hardening 5 + control_socket 10 + drain 33 + lint_config 6） | 55 passed（hardening 6；其余不变） |
| `serde_json` 锁定版本 | 1.0.150 | 1.0.157（`Cargo.lock` 仅 version+checksum 两行变化） |
| `cargo deny check` | advisories FAILED | advisories/bans/licenses/sources 全 ok |
| `cargo audit` | 3 vulnerabilities found | exit 0；仅 1 条既有 allowed warning（RUSTSEC-2024-0449 unmaintained） |
| Rust 单元测试 | —（基线未跑；依赖升级前 CI 失败于 audit） | 202 passed，0 failed |

## 2. 用例执行结果

| 组 | 用例 | 结果 | 说明 / 关键证据 |
|---|---|---|---|
| A（F-01） | TC-PRCG-A1 基线复现 | **FAIL（预期）** | `test_fixture_covers_the_support_window` 缺 `v0.7.5`；[baseline-A1-updater-surface.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-A1-updater-surface.log) |
| A | TC-PRCG-A2 重新生成 fixture | **PASS** | `--write` 输出窗口含 `v0.7.5`、current-tree 全可导入；tags 10→11、entries 67→69、rule 不变；[post-A2-fixture-check.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-A2-fixture-check.log)、[post-A2-fixture.diff](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-A2-fixture.diff) |
| A | TC-PRCG-A3 冻结名导入/行为契约 | **PASS** | 7 passed；[post-A3-updater-surface.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-A3-updater-surface.log) |
| A | TC-PRCG-A4 版本载体 discovery | **PASS** | `unknown: []`；15 passed；[post-A4-unknown-carriers.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-A4-unknown-carriers.log)、[post-A4-version-carriers.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-A4-version-carriers.log) |
| B（F-02） | TC-PRCG-B1 基线复现 | **FAIL（预期）** | 1 hit / 744 files，`gateway/control_socket.py:376`；[baseline-B1-footguns.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-B1-footguns.log) |
| B | TC-PRCG-B2 修复后全仓扫描 | **PASS** | `✓ No Windows footguns found (744 file(s) scanned).`；未加豁免注释；[post-B2-footguns.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-B2-footguns.log)、[post-B2-footguns-diff.diff](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-B2-footguns-diff.diff) |
| B | TC-PRCG-B3 新增 `getuid` 缺失边界 | **PASS** | 1 passed（`-k getuid_unavailable`）；[post-B3-new-test.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-B3-new-test.log) |
| B | TC-PRCG-B4 既有 peer 校验回归 | **PASS** | 49 passed（hardening 6、control_socket 10、drain 33）；[post-B4-control-socket-tests.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-B4-control-socket-tests.log) |
| B | TC-PRCG-B5 Lint 门禁接线回归 | **PASS** | `test_lint_config.py` 6 passed；`lint.yml` 检查步骤未被掩码；[post-B5-lint-config.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-B5-lint-config.log) |
| C（F-03） | TC-PRCG-C1 基线复现 | **FAIL（预期）** | deny：`advisories FAILED`（3 个 ID）；audit：`3 vulnerabilities found!`，exit 1；[baseline-C1-cargo-deny.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-C1-cargo-deny.log)、[baseline-C1-cargo-audit.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-C1-cargo-audit.log) |
| C | TC-PRCG-C2 精确升级 1.0.157 | **PASS** | dry-run 与实跑均为 `1.0.150 -> 1.0.157`（仅 1 包）；`Cargo.lock` diff 仅 version+checksum；[post-C2-Cargo.lock.diff](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C2-Cargo.lock.diff)、[post-C2-version-check.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C2-version-check.log) |
| C | TC-PRCG-C3 `cargo deny check` | **PASS** | `advisories ok, bans ok, licenses ok, sources ok`，exit 0；[post-C3-cargo-deny.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C3-cargo-deny.log) |
| C | TC-PRCG-C4 `cargo audit` | **PASS** | exit 0；仅 RUSTSEC-2024-0449（unmaintained，既有白名单）1 条 allowed warning；[post-C4-cargo-audit.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C4-cargo-audit.log) |
| C | TC-PRCG-C5 Rust 单元测试 | **PASS** | 202 passed / 0 failed；测试数 COUNT=202（≥84）；[post-C5-cargo-test.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C5-cargo-test.log)、[post-C5-test-count.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C5-test-count.log) |
| C | TC-PRCG-C6 扩展构建/Python 级验证 | **PASS（远端）** | 本地 maturin 可用但 `.venv` 扩展为 0.7.4 旧构建（R6-3）；远端 `rust-full` + `rust-python-verify` 均 success；[post-C6-local-env.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C6-local-env.log) |
| D（远端） | TC-PRCG-D1 Tests | **PASS** | run 52751007186 success；6 shards + rust/build-rust-ext/e2e/save-durations 全 success；[post-D1-tests.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D1-tests.log) |
| D | TC-PRCG-D2 Lint | **PASS** | run 52751007155 success；5/5 jobs（含 Windows footguns）；[post-D2-lint.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D2-lint.log) |
| D | TC-PRCG-D3 Rust CI | **PASS** | run 52751007215 success；5/5 jobs；[post-D3-rust-ci.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D3-rust-ci.log) |
| D | TC-PRCG-D4 仓库状态 | **PASS** | 本地/双远端 main 一致；`v0.7.5` tag 未变；历史快照 `post-D4-git-state.log`（`0dbad38` 时点）+ 评审整改后的最终干净快照 [post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-final-git-state.md)（`20487e7` 时点） |
| D | TC-PRCG-D5 其它 workflow 观察 | **记录（非 DoD）** | `Security Scan` success、`Docker Build and Publish` success；`Nix` 与 `CodeQL` 采样时未完成（见 §5 R6-7）；[post-D5-other-workflows.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D5-other-workflows.log) |
| 补充 | 证据日志提交（`785463d`）重跑 | **PASS** | `Tests` run [52752578722](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578722) success（6m32s，6 shards + 辅助 jobs）；`Lint` run [52752578675](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578675) success（35s）；不含 `rust-core/**` 变更故不触发 Rust CI |
| 补充 | 报告/记忆收尾提交（`2b989c5`）重跑 | **PASS** | `Tests` run [52753831329](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52753831329) success（6m40s，6 shards + 辅助 jobs）；`Lint` run [52753831336](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52753831336) success（35s） |

**统计**：共 20 条用例/检查项（A 4、B 5、C 6、D 5）+ 2 组补充重跑记录（`785463d`、`2b989c5`，均因新增 `.log` 文件触发 Tests/Lint 并全绿）；最终 md-only 收尾不触发三门禁。基线预期失败 3 条（A1/B1/C1），修复后目标项全部通过；无未解释失败。

## 3. 交付物清单

### 3.1 代码修复（提交级 diff）

| 文件 | 变更 | 提交 |
|---|---|---|
| [tests/fixtures/updater_surface.json](/Users/simon/workspace/intellect-agent/tests/fixtures/updater_surface.json) | 重生成：tags 10→11（+`v0.7.5`）、entries 67→69（+`intellect_cli.gateway:begin_update_gateway_drain`、`end_update_gateway_drain`），无移除，rule 不变 | `f663d0f` |
| [gateway/control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L370-L387) | `_peer_allowed` 用 `getattr(os, "getuid", None)` 平台门控；缺失时保持 fail-open；POSIX 行为不变 | `8205065` |
| [tests/gateway/test_control_socket_hardening.py](/Users/simon/workspace/intellect-agent/tests/gateway/test_control_socket_hardening.py#L136-L140) | 新增 `test_peer_allowed_when_getuid_unavailable_is_fail_open`；顺手移除本文件既有未使用 `import json` | `8205065` |
| [rust-core/Cargo.lock](/Users/simon/workspace/intellect-agent/rust-core/Cargo.lock#L511-L513) | `serde_json 1.0.150 → 1.0.157`（仅 version+checksum 两行变化） | `bd42565` |

未改动：`rust-core/Cargo.toml`、`rust-core/deny.toml`、`.github/workflows/*`、版本载体、`v0.7.5` tag/Release/`stable`。

### 3.2 文档、方案与证据

- 手册：[docs/post-release-ci-gates-manual.md](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)（含三条门禁口径、操作、错误路径、SOP、判定标准）
- 调研/大纲：[post-release-ci-gates-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-research.md)、[post-release-ci-gates.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates.md)
- 用例：[TC-PRCG-A](/Users/simon/workspace/intellect-agent/tests/e2e-tests/cases/post-release-ci-gates/TC-PRCG-A-updater-surface.md)、[TC-PRCG-B](/Users/simon/workspace/intellect-agent/tests/e2e-tests/cases/post-release-ci-gates/TC-PRCG-B-windows-footguns.md)、[TC-PRCG-C](/Users/simon/workspace/intellect-agent/tests/e2e-tests/cases/post-release-ci-gates/TC-PRCG-C-rust-audit.md)、[TC-PRCG-D](/Users/simon/workspace/intellect-agent/tests/e2e-tests/cases/post-release-ci-gates/TC-PRCG-D-remote-ci.md)
- 方案：[post-release-ci-gates-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/post-release-ci-gates-spec.md)
- 证据日志：`tests/e2e-tests/results/post-release-ci-gates/`（基线/修复后 30+ 份 `.log`、3 份 `.diff`、远端内容反查 `post-D6-remote-content-check.log`；已 `git add -f` 跟踪，见 `785463d`）
- 记忆更新：[post-release-ci-gates-memory.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-memory.md)；[release-chain-memory.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/release-chain-memory.md) 增补「晋级后置步骤」条目

### 3.3 提交与远端（双侧路径）

| 提交 | 说明 | 本地 / 远端 |
|---|---|---|
| `f663d0f` | fix(ci): refresh updater surface fixture for v0.7.5 | `main`；已推 github + origin |
| `8205065` | fix(lint): guard os.getuid in control socket peer check | 同上 |
| `bd42565` | fix(rust): bump serde_json to 1.0.157 for RustSec advisories | 同上 |
| `0dbad38` | docs(delivery): add post-release CI gate nine-step artifacts | 同上；**三项门禁验收 HEAD** |
| `785463d` | test(delivery): track post-release CI gate evidence logs | 同上 |
| `2b989c5` | docs(delivery): finalize post-release CI gate report and memory | 同上；含 `.log` 证据回填，触发 Tests/Lint 并全绿 |
| 最终收尾 | docs(delivery): finalize report and memory（仅 `.md`） | 同上；不触发 Tests/Lint/Rust CI |

- 远端 run（`0dbad38`）：Tests `52751007186`、Lint `52751007155`、Rust CI `52751007215`（均 `completed/success`）。
- 远端 run（`785463d`，证据日志提交）：Tests `52752578722`、Lint `52752578675`（均 `completed/success`；无 `rust-core/**` 变更故不触发 Rust CI；其代码树与 `0dbad38` 相同）。
- 远端 run（`2b989c5`，报告/记忆/日志回填）：Tests `52753831329` success（6m40s）、Lint `52753831336` success（35s）；无 `rust-core/**` 变更未触发 Rust CI。
- 远端内容反查（`785463d`）：`gh api` 拉取远端 `gateway/control_socket.py` 含 `getattr(os, "getuid", None)`；`updater_surface.json` 含 `v0.7.5`；`Cargo.lock` `serde_json 1.0.157`；见 [post-D6-remote-content-check.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D6-remote-content-check.log)。

## 4. 步骤 7：审查、构建与部署记录

### 4.1 代码审查

- 审查范围：`git diff 3095fc0..bd42565`（代码 3 提交）及 `0dbad38` 文档资产。
- 结论：
  - F-01 fixture：仅增补 `v0.7.5` 标签与新冻结条目；旧 tag/旧条目零移除；`rule` 逐字段相等；新增条目的模块/属性在当前树存在。
  - F-02 `_peer_allowed`：语义保持「无法验证 UID 即放行」；POSIX 路径走 `getuid()` 原逻辑；Windows/缺属性走显式 `None` 分支；调用点未变；新增测试独立覆盖缺失属性场景；未用豁免注释；改动文件 ruff 通过、`py_compile` 通过。
  - F-03 `Cargo.lock`：仅 `serde_json` 版本与 checksum 两行；`Cargo.toml`/`deny.toml` 未改；锁定版本 1.0.157 覆盖三个公告的 Patched 下限（0649/0650 `>=1.0.157`，0659 `>=1.0.156`）。
  - 未发现 P0/P1 审查问题。
- 静态检查：`git diff --check` 通过；改动 Python `py_compile` 通过；`.venv/bin/ruff check gateway/control_socket.py tests/gateway/test_control_socket_hardening.py` → `All checks passed!`；footgun 全仓扫描 0 命中。
- 说明：`cargo fmt --check` 报既有 `rust-core/src/backend.rs` 漂移（本轮未改 Rust 源码，CI 无 fmt 门禁）；记入 R6-3，不纳入本轮。

### 4.2 构建与本地验证

- Python：`tests/ci/test_updater_surface.py` 7 passed；`tests/scripts/test_version_carriers.py` 15 passed；控制 socket 三文件 49 passed；`tests/test_lint_config.py` 6 passed。
- Rust：`cargo test --no-default-features -- --test-threads=1` → 202 passed / 0 failed；测试数 202 ≥ 84；`cargo deny check` → 全 ok；`cargo audit` → exit 0（缓存快照，见 R6-4）。
- 远端构建：Rust CI 的 `rust-full`（maturin wheel）与 `rust-python-verify`（绑定握手、parity、sandbox、AST、token）均 success（run 52751007215）。

### 4.3 部署与生效确认

- 部署通道：`git push github main`（SSH）与 `git push origin main`（Gitee HTTPS）。
- 生效真源：GitHub Actions 在 `main` 推送后真实触发并运行；以 `0dbad38` 上三个 workflow 的完整 job 状态为准（非仅本地）。
- 部署后反查：从 GitHub API 读取 `785463d` 的远端文件内容，确认三处修复均已落到远端（见 [post-D6-remote-content-check.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D6-remote-content-check.log)）。
- Git 状态：本地 `main` 跟踪 `github/main`；双远端 main 与本地一致；`v0.7.5` tag 对象未变；工作区最终干净（评审整改后在 `20487e7` 重采：[post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-final-git-state.md)）。

## 5. 受限注记专节（R6）

| 编号 | 现状/限制 | 处置与影响 |
|---|---|---|
| **R6-1** | 本模块无浏览器 UI、无上传/原生弹窗，因此无截图；九步模板中的 UI 页签/弹窗/截图要求不适用 | 以真实 CLI 命令输出、退出码、diff、GitHub Actions run 状态/日志作为等价证据，全部归档于 `results/post-release-ci-gates/` |
| **R6-2** | 本机无 `nix`，无法本地运行 `nix flake check` | 本轮未改 Nix/npm 依赖；已核实 Nix 构建不引用 `rust-core`/`cargo`（Cargo.lock 变更不影响 Nix hash）；远端 Nix 仅作非阻塞观察（R6-7） |
| **R6-3** | 本地 `.venv` 的已编译 Rust 扩展仍为 0.7.4（与 0.7.5 包装有版本不匹配 warning）；未在本地重建扩展；`cargo fmt --check` 存在既有 `backend.rs` 漂移 | 本地 `cargo test` 202 passed 作为单元测试证据；`rust-full`/`rust-python-verify` 由远端 Rust CI 验证 success；fmt 非 CI 门禁且本轮未改 Rust 源码，不处理 |
| **R6-4** | 本地 `cargo audit` 直连 GitHub 拉取 advisory-db 180s 超时（`~/.cargo/advisory-db` 空克隆） | 改用 cargo-deny 当日上午缓存的同一 RustSec 快照（`--db ~/.cargo/advisory-dbs/advisory-db-3157b0e258782691 --no-fetch --stale`，装载 1711 条公告）复现基线与验证修复；远端 `cargo-audit` job 在独立环境联网拉取最新库并 success（run 52751007215） |
| **R6-5** | 手册初稿 §9 写入当前版本字面量触发版本载体 discovery；`--write` 的 current-tree 检查在写模式不改变退出码 | 已按步骤 3 差异 D-01/D-02 修订手册；`unknown: []`、`test_version_carriers.py` 通过；冻结面导入拦截由测试承担 |
| **R6-6** | 推送 GitHub 首次出现 `Connection closed by 20.205.243.160 port 443`；`gh` API 偶发 EOF | 重试后成功；未重写历史、未强推；远端最终以 `git ls-remote` 核对一致 |
| **R6-7** | 非门禁 workflow：采样时 `Nix` queued、`CodeQL` in_progress；`Security Scan`、`Docker Build and Publish` success | 不纳入本轮 DoD；测试/审查范围外，未据此调整结论 |
| **R6-8** | 路径过滤：`Tests`/`Lint` 忽略 `**/*.md` 与 `docs/**`；`Rust CI` 仅 `rust-core/**` 或 workflow 触发 | 代码+证据日志提交 `0dbad38`、`785463d`、`2b989c5` 均触发 Tests/Lint 并全绿；最终收尾提交仅改 `.md`，不再触发三门禁；Rust CI 验收点固定在包含 `Cargo.lock` 的 `0dbad38`（其后的提交均未改 `rust-core/**`） |
| **R6-9** | 证据 `.log` 被仓库 `.gitignore` 的 `*.log` 忽略 | 按先例 `git add -f` 强制跟踪（`785463d`）；`.diff` 正常跟踪 |

## 6. 遗留建议（不阻塞本轮）

1. **发布流程自动化**：晋级后自动刷新 `tests/fixtures/updater_surface.json`（如 promote 后 bot 提交或 gate 后置步骤）；本轮按手册手工刷新，未擅自加入自动 bot。
2. **既有 rustfmt 漂移**：`rust-core/src/backend.rs` 等文件 `cargo fmt --check` 不干净；如未来纳入 CI，建议单列格式化提交，避免与依赖安全升级混在一起。
3. **本地 Rust 验证环境**：可考虑把 `.venv` 扩展升级到当前版本或提供脚本重建，减少本地运行 Python 测试的 version mismatch warning（本轮不影响 CI）。
4. **与三条门禁无关的既有发布遗留项**（见上一轮发布清单，状态未变）：Docker 镜像 `v0.7.5` 补发（需 Docker Hub secrets + GitHub App/手动入口）、Gitee Release 产物核验、post-release smoke 修复（`3095fc0`）实跑验证、GitHub App 凭据配置。

## 7. 九步闭环声明与三方一致检查

### 7.1 九步完成清单

| 步骤 | 状态 | 产物 |
|---|---|---|
| 1 调研 | 完成 | 调研笔记（源码路径、基线复现、环境、风险） |
| 2 手册 | 完成 | `docs/post-release-ci-gates-manual.md` |
| 3 双向检视 | 完成 | 大纲 §2 检视表 + D-01..D-04 差异清单 |
| 4 大纲/用例/夹具 | 完成 | 大纲 + 4 组用例（无文件夹具，R2 不适用） |
| 5 执行 + 缺陷编号 | 完成 | 基线日志；F-01/F-02/F-03 缺陷清单 |
| Spec 批准门 | 通过 | 用户预先授权「先修 1、2，再处理 3」；spec §1 记录 |
| 6 修复 | 完成 | `f663d0f`、`8205065`、`bd42565` |
| 7 审查+构建+部署 | 完成 | §4 审查/构建/推送/远端反查 |
| 8 回归至全通 | 完成 | A1–D5 回归；远端三门禁 success；补充日志提交重跑记录见 §2 |
| 9 终检+报告+归档+记忆 | 完成 | 本报告 + 证据日志 + 记忆文件 + 手册更新 |

### 7.2 手册 ↔ 用例 ↔ 实测 三方一致

| 手册口径 | 对应用例 | 实测证据 |
|---|---|---|
| §3.1/§3.3 新 tag 进入窗口导致失败、重生成命令 | A1/A2 | baseline 失败；`post-A2-audit-write.log`、fixture diff |
| §3.2/§3.4 fixture 契约与 `--write` 细节 | A2/A3/A4 | 7 passed、69 entries、rule 不变、unknown [] |
| §4.1/§4.2 `--all` 扫描、首选取 `getattr`、不掩码 | B1/B2/B5 | 基线 1 hit → 0 hit；`test_lint_config.py` 6 passed |
| §4.3 缺失 UID 验证时安全放行、既有 peer 行为 | B3/B4 | 新增测试 1 passed；控制 socket 49 passed |
| §5.1/§5.2 升级命令与最小 lockfile diff | C1/C2 | dry-run/实跑 1.0.157；`Cargo.lock` 仅 2 行变化 |
| §5.3 漏洞必须升级、两审计均须通过 | C3/C4 | deny 四项全 ok；audit exit 0（仅既有 unmaintained warning） |
| §6/§7 SOP 与完成标准（远端真源） | D1–D4 | Tests/Lint/Rust CI 三 run 全 success；双远端一致 |
| §8 Nix 不受 Rust lockfile 影响 | D5/R6-2 | `nix/` 无 Rust 构建引用；Nix 仅观察 |

**九步闭环声明**：步骤 0–9 全部完成；三项缺陷 F-01/F-02/F-03 均已落到提交级 diff 并在远端门禁转绿；未执行项（R6-1..R6-9）已如实编号说明，无伪造通过；本地与双远端最终一致，无范围外改动。

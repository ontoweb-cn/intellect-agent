# REPORT-post-release-ci-review-fixes-2026-12-30

> 模块：post-release-ci-review-fixes（按质量与安全评审意见整改）
> 日期：2026-12-30
> 评审输入：[REVIEW-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-post-release-ci-gates-2026-12-30.md)
> 基线：`main` = `8d5c4d5`（评审报告提交）；整改主体提交 `20487e7`；收尾文档提交仅含 `.md`
> 关联：[门禁手册](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)、[发布链手册](/Users/simon/workspace/intellect-agent/docs/release-chain-manual.md)、[项目记忆](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-review-fixes-memory.md)、[最终状态快照](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-final-git-state.md)

## 1. 结论摘要

评审提出的 **P0 0 / P1 0 / P2 3 / P3 6** 已逐项处置：**P2-1、P2-2、P3-1、P3-2、P3-3、P3-4、P3-5 已修复**；**P2-3 已完成文档与代码注释加固（运行语义不变，Windows 实机 ACL 验证仍待平台环境）**；**P3-6（unsafe-libyaml unmaintained）记录为既有接受风险，迁移不在本批实施**。

| 项目 | 结果 |
|---|---|
| 整改提交 | `20487e7`（代码/CI/测试/Cargo/文档/脱敏证据，29 文件 +497/-29） |
| Python 本地回归 | **107 passed, 0 failed**（7 文件：updater 7、version_carriers 15、release_gate 29、control_socket_hardening 7、control_socket 10、control_socket_drain 33、lint_config 6） |
| Rust 本地验证 | `cargo test --no-default-features` **202 passed**；`cargo deny check` 全 ok；`cargo audit` exit 0（仅既有 RUSTSEC-2024-0449 allowed warning）；`cargo metadata --locked` OK |
| 静态检查 | ruff「All checks passed」；`py_compile` OK；footgun 0/744；YAML 解析 OK；release-gate 新 shell 脚本 `bash -n` 通过 |
| release-gate 刷新逻辑模拟 | 临时仓库模拟 final tag `v9.9.9`：首次成功生成并推送仅含 fixture 的提交，二次运行幂等（详见 §3.2） |
| 远端门禁（`20487e7`） | Tests [52760160508](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52760160508) **success**（6m38s）；Lint [52760160575](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52760160575) **success**（41s）；Rust CI [52760160578](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52760160578) **success**（3m30s，5/5 jobs） |

## 2. 评审意见逐项处置

| 编号 | 评审意见 | 处置 | 验证/证据 |
|---|---|---|---|
| **P2-1** | 晋级后 fixture 仍靠人工刷新、runbook 未记录 | **已修复**：`release-gate.yml` Promote job 在推送 final tag/stable 后新增「Refresh updater surface fixture for the final tag」步骤：切到 `origin/main` → 运行 `python3 scripts/audit_updater_surface.py --write` → 校验只改 `tests/fixtures/updater_surface.json` → 以 bot 身份提交并带重试推送 main（App 未配置时给出 notice；失败会 fail 该步）。同步更新 `AGENTS.md` 命令流/Invariant、`docs/release-chain-manual.md` §4/§6、`docs/post-release-ci-gates-manual.md` §3；`tests/scripts/test_release_gate.py` 新增静态回归。 | `tests/scripts/test_release_gate.py` 29 passed；`bash -n` 通过；本地临时仓库模拟成功且幂等（§3.2）。**真实 rc 晋级路径将在下一次发布时线上验证**（R6-1）。 |
| **P2-2** | Tests CI 未显式抓 tags，支持窗口门禁依赖隐式环境 | **已修复**：`tests.yml` 的 `test` job checkout 显式 `fetch-tags: true`；`tests/ci/test_updater_surface.py` 增加「support window 不得为空」与「最近 `min_tags` 个 tag 必须在窗口内」断言，无 tag 时响亮失败而非空通过；`test_release_gate.py` 新增静态测试锁定 `fetch-tags: true`/`fetch-depth: 0`。 | 本地 7 passed；`fetch-tags: true` 等价实验（浅拉 + tags refspec）显示 tags 18 个且 `git show <tag>:<file>` 可用；无 tags 时新断言会失败（逻辑推演）。远端 Tests 成功。 |
| **P2-3** | Windows/不可验证 peer 的 control socket 为 fail-open，POSIX 权限不等价 ACL（既有） | **部分处置/已文档化**：更新 `gateway/control_socket.py` `_peer_uid`/`_peer_allowed` docstring，明确 Windows 无 peer-UID 原语、无法验证即放行、安全边界依赖目录 ACL；`docs/post-release-ci-gates-manual.md` 新增 §4.4 安全边界说明。**未改运行语义**（避免在无 Windows 实机验证的情况下改变安全行为）。 | `git diff` 仅 docstring 变更；控制 socket 测试 50 passed（7+10+33）；ruff/footgun 通过。**Windows ACL 实测与可能的命名管道/DACL 强化留作后续**（R6-2）。 |
| **P3-1** | 修复报告统计 23 vs 实际 20 | **已修复**：`REPORT-post-release-ci-gates-2026-12-30.md` 统计改为「共 20 条（A 4、B 5、C 6、D 5）」。 | `grep` 核对行文与用例数。 |
| **P3-2** | D4 证据日志与「工作区干净」不一致，无最终 HEAD 快照 | **已修复**：新增 `post-D4-final-git-state.md`（`20487e7`，`git status --porcelain` 为空、双远端一致、tag 对象未变、三门禁 run 全绿）；旧 `post-D4-git-state.log` 保留为 `0dbad38` 历史快照并在用例与报告中标注；报告 §2/§4.3 与 TC-PRCG-D 同步更新。 | [post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-final-git-state.md) 与采集命令输出一致。 |
| **P3-3** | 证据 `.log` 强制入库、含本地绝对路径、触发额外 CI | **已修复（核心）+ 说明**：① 全部 41 份 `.log` 脱敏（12 份既有 + 6 份新增，`/Users/<user>` → `<HOME>`、Homebrew 路径 → 占位符），扫描 0 残留本地绝对路径；② `.gitignore` 增加显式例外 `!tests/e2e-tests/results/post-release-ci-gates/*.log` 替代 `git add -f`；③ 新增 `results/.../README.md` 记录脱敏/跟踪/CI 影响约定。**未改 CI 触发策略**：`.log` 提交仍会触发 Tests/Lint，需合并提交（已在 README/报告说明）。 | `git check-ignore -v` 确认例外匹配；`grep '/Users/simon'` 在 results 下仅命中文档说明；`review-fix-*.log` 等 6 份新日志入库。 |
| **P3-4** | 新测试未覆盖 `getuid()` 异常分支/真实 Windows | **已修复（异常分支）**：`tests/gateway/test_control_socket_hardening.py` 新增 `test_peer_allowed_when_getuid_raises_is_fail_open`（`os.getuid` 抛 `OSError` 时返回 `True`）。真实 Windows 路径仍见 P2-3/R6-2。 | hardening 7 passed（原 6 → 7）；控制 socket 三文件 50 passed。 |
| **P3-5** | `serde_json` 仅锁 lockfile，`Cargo.toml` 无最低版本 | **已修复**：`rust-core/Cargo.toml` 改为 `serde_json = "1.0.157"`（Cargo caret 语义 `>=1.0.157,<2`）；`Cargo.lock` 保持 1.0.157 不变。 | `cargo metadata --locked` OK；`cargo test` 202 passed；`cargo deny` 全 ok；`cargo audit` exit 0；远端 Rust CI 5/5 success。 |
| **P3-6** | `unsafe-libyaml` unmaintained 白名单（既有） | **记录/暂留**：`deny.toml` 保留带原因注释的 `RUSTSEC-2024-0449` 白名单；手册 §5.3 明确当前白名单项与迁移后移除；迁移 `serde_yaml` → 纯 Rust 解析器不在本批范围。 | `cargo audit` 仅 1 条 allowed warning；远端 cargo-audit success。 |

## 3. 变更与验证明细

### 3.1 代码/CI/配置变更（`20487e7`）

| 文件 | 变更 |
|---|---|
| `.github/workflows/release-gate.yml` | Promote job 新增晋级后 fixture 自动刷新步骤（33 行 shell，仅提交 `tests/fixtures/updater_surface.json`，3 次 push 重试，App 未配置 notice） |
| `.github/workflows/tests.yml` | `test` job checkout 增加 `fetch-tags: true`（显式抓取发布 tag，避免支持窗口检查空通过） |
| `tests/ci/test_updater_surface.py` | 新增窗口非空与最近 `min_tags` tag 覆盖断言（仍为 7 个测试） |
| `tests/scripts/test_release_gate.py` | 新增 2 个 workflow 静态回归测试（tag 抓取、promote 自动刷新）；29 passed |
| `gateway/control_socket.py` | 仅 docstring：`_peer_uid`/`_peer_allowed` 说明 Windows fail-open 与 ACL 边界 |
| `tests/gateway/test_control_socket_hardening.py` | 新增 `getuid()` 抛异常 fail-open 测试（7 tests） |
| `rust-core/Cargo.toml` | `serde_json = "1.0.157"` |
| `.gitignore` | 显式例外跟踪脱敏证据日志（替代 `git add -f`） |
| `AGENTS.md`、`docs/release-chain-manual.md`、`docs/post-release-ci-gates-manual.md` | 同步发布链/门禁手册：自动刷新、tags 抓取、测试断言、控制 socket 安全边界、Rust 下限/白名单说明 |
| `tests/e2e-tests/results/post-release-ci-gates/**` | 41 份日志脱敏、6 份新验证日志、README、D4 最终快照（独立 md 收尾） |
| `tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md`、`TC-PRCG-D-remote-ci.md` | 修正计数、补充最终 D4 证据与修订注记 |

### 3.2 release-gate 晋级后刷新步骤的临时仓库模拟

- 方法：克隆本仓库到 `/tmp/relsim/work`，创建模拟 final tag `v9.9.9` 并推到本地 bare remote `/tmp/relsim/origin.git`；从 workflow 提取新步骤脚本（替换 `${RC_TAG##*-v}` 为 `9.9.9`）并注入 `RC_TAG=rc.1-v9.9.9`、`GITHUB_SHA=8d5c4d5...` 执行。
- 结果：
  - 首次执行：生成含 `v9.9.9` 的 fixture，输出 `✓ wrote tests/fixtures/updater_surface.json`，提交 `fix(ci): refresh updater surface fixture for v9.9.9` 并推送成功；bare remote main 前进且仅 `tests/fixtures/updater_surface.json` 变更；App 未配置时输出 notice。
  - 第二次执行（幂等）：输出 `✓ updater surface fixture already covers v9.9.9`，无新提交、退出码 0。
  - 发现并确认：脚本依赖 Actions 注入的 `GITHUB_SHA`（本地首次未设置时 commit 失败；Actions 环境始终提供）。
- 未覆盖：真实 Promote job 内的 tag/stable 推送与 App token 权限组合；首次真实 rc 晋级时线上验证。

### 3.3 本地/远端验证汇总

- 本地 Python：`scripts/run_tests.sh`（7 文件）→ **107 passed**；证据 [review-fix-python-tests.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/review-fix-python-tests.log)。
- 本地 Rust：`cargo test --no-default-features -- --test-threads=1` → **202 passed**，COUNT=202；`cargo deny check` → advisories/bans/licenses/sources 全 ok；`cargo audit -d <cached> --no-fetch --stale` → exit 0（仅 RUSTSEC-2024-0449 allowed warning）；证据 [review-fix-cargo-test.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/review-fix-cargo-test.log)、[review-fix-cargo-deny.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/review-fix-cargo-deny.log)、[review-fix-cargo-audit.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/review-fix-cargo-audit.log)。
- 静态检查：YAML 解析、`bash -n`、ruff、py_compile、footgun、`cargo metadata --locked`、`git diff --check` 全通过；证据 [review-fix-static.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/review-fix-static.log)。
- 远端（`20487e7`）：
  - Tests `52760160508` success（6m38s）：6 shards、rust、build-rust-ext、e2e、save-durations 全 success；`coverage` skipped；
  - Lint `52760160575` success（41s）：5/5 jobs；
  - Rust CI `52760160578` success（3m30s）：5/5 jobs（`rust-unit`、`rust-full`、`rust-python-verify`、`cargo-audit`、`cargo-deny`）。

## 4. 受限注记（R6）

| 编号 | 现状/限制 | 影响与后续 |
|---|---|---|
| **R6-1** | release-gate 晋级后自动刷新步骤只在 `rc.*-v*` 触发时实际执行；本次是普通 main push，未真实运行 Promote job。已做静态测试 + 临时仓库模拟（含幂等）。 | 首次下一次正式发布时需观察 Promote 日志与自动提交；若失败按手册 §3.2 手工刷新。 |
| **R6-2** | 无 Windows 实机；P2-3 的 ACL/命名管道行为未实测，运行语义未改动。 | 保留为安全债务；需 Windows host 验证 `%INTELLECT_HOME%` ACL 或改用命名管道 DACL。 |
| **R6-3** | 本地 `cargo audit` 使用 cargo-deny 当日缓存快照（`--no-fetch --stale`，RUSTSEC-2024-0449 allowed warning）；远端 `cargo-audit` 联网拉取最新库并 success。 | 本地结果与远端结果一致；新公告需以远端/更新库为准。 |
| **R6-4** | 证据日志 `.log` 仍会触发 Tests/Lint；本次合并为一次提交（`20487e7`）以减少重复运行；未修改 CI `paths-ignore`。 | 不通过放宽路径过滤掩盖测试；后续可评估把证据日志放 artifact 或 `.md` 摘要。 |
| **R6-5** | 本地未重跑完整测试套件；使用 7 文件定向 107 passed + 远端 Tests 全量 6 shards 结果。 | 远端 CI 已覆盖全量；本地定向覆盖所有改动面。 |
| **R6-6** | 日志脱敏为事后替换（`/Users/<user>` → `<HOME>`、Homebrew 路径 → 占位符）；原始未脱敏日志未保留在仓库；`.diff` 未涉及本地路径。 | 不影响断言内容；README 已记录脱敏映射。 |
| **R6-7** | `post-D4-final-git-state.md` 采集于 `20487e7`（含代码与证据的提交）推送后；其后的收尾提交仅改 `.md`，不改代码树。 | 最终 HEAD 会比快照多一个 md-only 提交；门禁提交点以 `20487e7` 为准。 |

## 5. 遗留建议（不阻塞）

1. **Windows 控制 socket 访问控制**：按 P2-3/R6-2 在 Windows 实机验证目录 ACL；若不足，改为带显式用户 DACL 的命名管道或等价方案，并补 Windows lane 测试。
2. **`unsafe-libyaml` 迁移**：规划 `serde_yaml` → 纯 Rust YAML 解析器，迁移完成后从 `deny.toml` 移除 `RUSTSEC-2024-0449` 白名单。
3. **证据提交流程**：可考虑将 `tests/e2e-tests/results/**` 日志改为阶段性 artifact 或只提交 `.md` 摘要，进一步降低证据提交触发全量门禁的成本；若调整 `paths-ignore` 需评估安全影响（避免用结果目录隐藏代码）。
4. **首次真实晋级演练**：下一次 rc 晋级时验证 release-gate 的 fixture 自动刷新提交与日志（包括 App 未配置时的 notice 行为）。

## 6. 九步/评审闭环声明

- 评审输入与整改输出一一对应（§2 表）；所有 P2/P3 条目均有处置结论（修复/文档化/记录），无静默忽略。
- 代码、CI 配置、测试、Cargo 约束与文档同步更新；本地定向回归 + 远端三门禁全绿；最终仓库状态见 `post-D4-final-git-state.md`。
- 本批不改变 `v0.7.5` tag/Release/`stable`，不改变 `_peer_allowed` 运行语义，不改变 `deny.toml` 白名单。

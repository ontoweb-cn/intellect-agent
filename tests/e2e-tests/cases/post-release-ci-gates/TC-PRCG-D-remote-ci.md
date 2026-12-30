# TC-PRCG-D：远端 CI 验收与仓库状态（GitHub Actions 真源）

> 证据目录：`tests/e2e-tests/results/post-release-ci-gates/`（远端 run 状态与作业列表日志）
> 前置依赖：F-01/F-02/F-03 三个提交已推送到 `github`（GitHub）与 `origin`（Gitee）
> 隔离声明（R3/R5）：不修改 tag/Release/stable；不改仓库外配置；只读查询 GitHub Actions
> 原生弹窗约定：无
> R6 现状口径：远端 CI 为最终验收真源；本地通过仅作预检。非门禁 workflow（Nix/CodeQL/Security Scan/Deploy 等）只观察、不计入本轮 DoD

## 组头说明

- 测试对象：推送后的 `main` HEAD 触发的 `Tests`、`Lint (ruff + ty)`、`Rust CI` 三个 workflow
- 关联手册：§6、§7
- 实际 run id 与提交 sha 在执行时回填到结果报告与下方记录中
- 证据命名：`post-D*.log`

## 执行记录（回填，2026-12-30 20:43 CST）

- **代码+资产提交（被验收 HEAD）**：`0dbad38c5b8a164cb1af8f95b4f56cffbf43b43f`（`docs(delivery): add post-release CI gate nine-step artifacts`，其父提交依次为 `bd42565`/`8205065`/`f663d0f`）
- **TC-PRCG-D1 Tests**：run [52751007186](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007186) — `completed / success`，6m43s；`rust`、`build-rust-ext`、`e2e`、`test (1)`–`test (6)`、`save-durations` 全部 success；`coverage` skipped。证据 `post-D1-tests.log`。
- **TC-PRCG-D2 Lint**：run [52751007155](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007155) — `completed / success`，34s；`Windows footguns (blocking)`、`ruff enforcement (blocking)`、`credential raw-read gate (MP-01)`、`uv lock freshness`、`ruff + ty diff` 全部 success。证据 `post-D2-lint.log`。
- **TC-PRCG-D3 Rust CI**：run [52751007215](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52751007215) — `completed / success`，3m21s；`rust-unit`、`rust-full`、`rust-python-verify`、`cargo-audit`、`cargo-deny` 全部 success。证据 `post-D3-rust-ci.log`。
- **TC-PRCG-D4 仓库状态**：本地 HEAD、`github/main`、`origin/main` 均为 `0dbad38`；`v0.7.5` tag 对象 `15aadac` 指向 `a9c7355` 未变（双远端一致）。证据 `post-D4-git-state.log`（历史快照）。
- **D4 最终干净状态（评审整改补充）**：在 `20487e7` 上重采，工作区 `git status --porcelain` 为空、双远端 main 一致、`v0.7.5` tag 未变；见 [post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-final-git-state.md)。
- **TC-PRCG-D5 其它 workflow（观察）**：`Security Scan` success（58s）、`Docker Build and Publish` success（7m7s）；`Nix` 采样时 queued、`CodeQL` in_progress（非本轮 DoD，后续如实记录）。证据 `post-D5-other-workflows.log`。
- **证据日志提交 `785463d` 重跑（补充）**：`Tests` run [52752578722](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578722) — `completed / success`（6m32s，6 shards + 辅助 jobs 全 success）；`Lint` run [52752578675](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578675) — `completed / success`（35s）；无 `rust-core/**` 变更未触发 Rust CI。见 `post-D7-evidence-commit-ci.md`。
- **报告/记忆回填提交 `2b989c5` 重跑（补充）**：`Tests` run [52753831329](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52753831329) — `completed / success`（6m40s，6 shards + 辅助 jobs 全 success）；`Lint` run [52753831336](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52753831336) — `completed / success`（35s）；无 `rust-core/**` 变更未触发 Rust CI。见 `post-D8-finalization-commit-ci.md`。
- **备注**：日志证据提交（仅 `tests/e2e-tests/results/**` 与 `.md`）推送后会因 `.log` 未命中 `paths-ignore` 再触发一次 `Tests`/`Lint`；该提交不改代码，已实跑并记录为全绿。`Rust CI` 仅在 `rust-core/**` 变化时触发，故其验收点固定为包含 `Cargo.lock` 的 `0dbad38`。最终收尾提交仅改 `.md`（报告/记忆/用例回填），不再触发三门禁。

## TC-PRCG-D1：远端 Tests 全绿

| 项 | 内容 |
|---|---|
| 目的 | 确认推送后的 main HEAD 上 Tests 6 个 shard 及辅助 jobs 全部成功 |
| 前置条件 | 修复提交已推送到 GitHub main |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §6、§7 |
| 证据文件 | `post-D1-tests.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh run list --workflow Tests --commit <HEAD_SHA> --limit 2` | 存在该 HEAD 的 Tests run | `post-D1-tests.log` |
| 2 | `gh run view <RUN_ID> --json status,conclusion,jobs` | `status=completed conclusion=success`；`rust`、`build-rust-ext`、`e2e`、`test (1)`–`test (6)`、`save-durations` 全部 success；`coverage` skipped | `post-D1-tests.log` |

## TC-PRCG-D2：远端 Lint 全绿

| 项 | 内容 |
|---|---|
| 目的 | 确认 `Windows footguns (blocking)` 及其余 Lint 子项全部成功 |
| 前置条件 | 修复提交已推送到 GitHub main |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §6、§7 |
| 证据文件 | `post-D2-lint.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh run list --workflow "Lint (ruff + ty)" --commit <HEAD_SHA> --limit 2` | 存在该 HEAD 的 Lint run | `post-D2-lint.log` |
| 2 | `gh run view <RUN_ID> --json status,conclusion,jobs` | `completed/success`；`Windows footguns (blocking)`、`ruff enforcement (blocking)`、`credential raw-read gate (MP-01)`、`uv lock freshness`、`ruff + ty diff` 均 success | `post-D2-lint.log` |

## TC-PRCG-D3：远端 Rust CI 全绿

| 项 | 内容 |
|---|---|
| 目的 | 确认依赖升级后 Rust 全链路通过（含 cargo-audit 与 cargo-deny） |
| 前置条件 | `rust-core/Cargo.lock` 修复提交已推送到 GitHub main |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §6、§7 |
| 证据文件 | `post-D3-rust-ci.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh run list --workflow "Rust CI" --commit <HEAD_SHA> --limit 2` | 存在该 HEAD 的 Rust CI run | `post-D3-rust-ci.log` |
| 2 | `gh run view <RUN_ID> --json status,conclusion,jobs` | `completed/success`；`rust-unit`、`rust-full`、`rust-python-verify`、`cargo-audit`、`cargo-deny` 全部 success | `post-D3-rust-ci.log` |

## TC-PRCG-D4：双远端同步、工作区干净、范围未越界

| 项 | 内容 |
|---|---|
| 目的 | 确认变更已落到两个远端，且没有夹带无关改动 |
| 前置条件 | 推送完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §6、§7 |
| 证据文件 | `post-D4-git-state.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `git status -sb` | `## main...github/main`，无未提交修改 | `post-D4-git-state.log` |
| 2 | `git rev-parse HEAD`、`git ls-remote github refs/heads/main`、`git ls-remote origin refs/heads/main` | 三者一致（同一 HEAD sha） | `post-D4-git-state.log` |
| 3 | `git diff --stat 3095fc0..HEAD` | 仅 F-01/F-02/F-03 代码修复与九步资产；无 Docker/Gitee/Release 等范围外改动 | `post-D4-git-state.log` |
| 4 | `git ls-remote github refs/tags/v0.7.5 'refs/tags/v0.7.5^{}'`、`git ls-remote origin refs/tags/v0.7.5` | tag 对象与指向提交保持不变 | `post-D4-git-state.log` |

## TC-PRCG-D5：非门禁 workflow 状态观察

| 项 | 内容 |
|---|---|
| 目的 | 如实记录同一次推送触发的其它 workflow 状态，供后续跟进（不阻塞本轮 DoD） |
| 前置条件 | 推送完成 |
| 测试数据 | 无 |
| 优先级 | P2 |
| 关联手册章节 | §6 |
| 证据文件 | `post-D5-other-workflows.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh run list --commit <HEAD_SHA> --limit 20` | 记录 Nix、CodeQL、Security Scan、OSV-Scanner、Deploy Site 等状态；不将其结果混入 D1–D3 结论 | `post-D5-other-workflows.log` |

> 回归修订日期：2026-12-30（评审整改）：D4 的「最终干净状态」证据改用 `post-D4-final-git-state.md`；`post-D4-git-state.log` 保留为 `0dbad38` 时点的历史快照（当时尚有未提交的交付文档），避免快照与“工作区干净”结论不一致。

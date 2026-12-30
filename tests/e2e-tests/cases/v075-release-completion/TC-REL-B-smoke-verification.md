# TC-REL-B：post-release smoke 实跑验证（第 5 项）

> 证据目录：`tests/e2e-tests/results/v075-release-completion/`
> 前置依赖：`main` = `030290a`（含 `3095fc0` GH_REPO 修复 + tag-preserving publish 修复）；`v0.7.5` tag `15aadac` → `a9c7355`
> 隔离声明：重新 dispatch 会更新 GitHub Release 资产（原地 --clobber），不删除/移动 tag；前后核对 tag 对象
> R6：无 UI；以真实 GitHub Actions run/job 日志与 git refs 为证据

## TC-REL-B1：基线——旧 run 仅 smoke 失败

| 项 | 内容 |
|---|---|
| 目的 | 记录旧 run 的失败范围与根因背景 |
| 前置条件 | 无 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §3 |
| 证据文件 | `baseline-docker-secrets-release.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh run view 52691003642 --json status,conclusion,jobs` | run failure；唯一 failure job 为 `Smoke test from GitHub Release`；其余构建/publish 成功 | 已记录于基线日志/前批报告 |
| 2 | 检查 `gitee-release.yml` smoke job | `GH_REPO: ${{ github.repository }}` 已在 main（3095fc0） | 源码 |

## TC-REL-B2：publish 步骤安全修复（tag-preserving）

| 项 | 内容 |
|---|---|
| 目的 | 防止重跑把已发布 tag 移动到当前 main HEAD |
| 前置条件 | `030290a` 已推送 |
| 测试数据 | 无；静态测试 + diff 检查 |
| 优先级 | P0 |
| 关联手册章节 | §3 |
| 证据文件 | `review-docker-workflow-tests.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `tests/scripts/test_release_gate.py::test_gitee_release_publish_updates_in_place_without_moving_tag` | 通过；`--cleanup-tag`/`gh release delete` 不存在；`gh release upload --clobber` 与 `--verify-tag` 存在 | `review-docker-workflow-tests.log` |
| 2 | 检查 workflow YAML 与 shell `bash -n` | 解析与语法通过 | `post-workflow-validation.log` |

## TC-REL-B3：重新 dispatch 并等待全 job 成功

| 项 | 内容 |
|---|---|
| 目的 | 在包含 GH_REPO 修复与新 publish 逻辑的 workflow 上真实验证 smoke |
| 前置条件 | `030290a` 已推送；旧 run 不改写，使用新 dispatch |
| 测试数据 | 无；`-f tag=v0.7.5` |
| 优先级 | P0 |
| 关联手册章节 | §3 |
| 证据文件 | `post-dispatch-run.log`、`post-dispatch-jobs.log`、`post-release-assets.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | dispatch 前记录 `git ls-remote github refs/tags/v0.7.5 'refs/tags/v0.7.5^{}'` | `15aadac` / `a9c7355` | `baseline-git-refs.log` |
| 2 | `gh workflow run gitee-release.yml --ref main -f tag=v0.7.5` | 新 run `52769779161` 启动 | `post-dispatch-run.log` |
| 3 | 等待全部 jobs 完成 | build-python、4 platform、4 installer、3 wheel smoke、publish、smoke-test-release 全 success | `post-dispatch-jobs.log` |
| 4 | 检查 `smoke-test-release` 日志 | 含 `Post-release smoke test PASSED`、`intellect-agent version: 0.7.5` | `post-dispatch-smoke.log` |
| 5 | 检查 GitHub Release | 正式发布、资产 ≥40，wheel/SHA256SUMS 存在 | `post-release-assets.log` |

## TC-REL-B4：tag 与 release 完整性复核

| 项 | 内容 |
|---|---|
| 目的 | 确认重跑未移动 v0.7.5 tag、未置 draft/prerelease |
| 前置条件 | TC-REL-B3 完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §3 |
| 证据文件 | `post-dispatch-refs.log`、`post-release-assets.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | dispatch 后 `git ls-remote github refs/tags/v0.7.5 'refs/tags/v0.7.5^{}'` | tag 对象 `15aadac`、指向 `a9c7355`，与 dispatch 前一致 | `post-dispatch-refs.log` |
| 2 | `gh release view v0.7.5 --json isDraft,isPrerelease,publishedAt,assets` | draft=false、prerelease=false、资产数量正常 | `post-release-assets.log` |
| 3 | 核对 `v0.7.5^{}` == `a9c7355` 且 stable 仍指向 `a9c7355` | 不变 | `post-dispatch-refs.log` |

## 执行记录（2026-12-30 回填）

- **全量构建尝试（3 次，均被 macOS runner 容量取消）**：
  - `52769779161`：Linux/Windows/Python 成功；`Platform darwin-universal2` 排队 15m 后取消（`The job was not acquired by Runner of type hosted even after multiple attempts`）；下游 skipped。证据 `post-dispatch-attempt1.log`。
  - `52772950036`：同上（macOS 取消）；证据 `post-dispatch-attempt2.log`。
  - `gh run rerun 52772950036 --failed`：仅重试 darwin 及下游，darwin 再次取消；未到 publish。
  - 三次期间 tag 对象始终 `15aadac` → `a9c7355`，Release 未变。
- **smoke-only 实跑（新增 `smoke_only=true` 模式，`037f166`）**：
  - 第一次 run `52778752720`：资产列表成功（`GH_REPO` 生效），但暴露 Rust wheel 正则 bug（arch 在 linux 前才匹配）→ `ERROR: Could not find wheels in release assets`；证据 `post-smoke-only-attempt1.log`。
  - 修复正则（`c88957e`）后 run [52779377201](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779377201) **success**（33s）：`Smoke test from GitHub Release` success；日志含 `GH_REPO: ontoweb-cn/intellect-agent`、40 assets、两个 wheel 校验 `OK`、`Rust extension: OK`、`intellect-agent version: 0.7.5`、`=== Post-release smoke test PASSED ===`；证据 `post-smoke-only-success.log`。
- **Dispatch 后核对**：tag `15aadac` → `a9c7355`（未变）；GitHub Release `v0.7.5` 非 draft/pre、assets=40、published `2026-12-30T06:28:34Z`；证据 `post-smoke-only-success.log`。
- **受限**：全量 build→publish 路径因 macOS runner 容量未实跑完成；publish 原地更新逻辑由 `test_gitee_release_publish_updates_in_place_without_moving_tag` 静态覆盖，待下一次全量运行验证（R6-4）。

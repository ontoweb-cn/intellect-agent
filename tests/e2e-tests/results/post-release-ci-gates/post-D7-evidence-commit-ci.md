# 证据日志提交 `785463d` 的远端 CI 记录

> 日期：2026-12-30（Asia/Shanghai）
> 提交：`785463d` — `test(delivery): track post-release CI gate evidence logs`
> 说明：该提交仅新增被 `.gitignore` 忽略的 `.log` 证据并回填 TC-PRCG-D；代码树与 `0dbad38` 相同。因为 `.log` 未命中 `paths-ignore: '**/*.md'`，`Tests` 与 `Lint` 重新触发；`Rust CI` 的 path filter 仅含 `rust-core/**`，故不触发。

| Workflow | Run | 状态 | 时长 | 关键 job |
|---|---|---|---|---|
| Tests | [52752578722](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578722) | completed / success | 6m+ | `rust`、`build-rust-ext`、`e2e`、`test (1)`–`test (6)`、`save-durations` 全 success；`coverage` skipped |
| Lint (ruff + ty) | [52752578675](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52752578675) | completed / success | 34s 级 | 5/5 jobs（含 `Windows footguns (blocking)`） |

补充：`0dbad38` 的三项门禁 run 为 Tests `52751007186`（success，6m43s）、Lint `52751007155`（success，34s）、Rust CI `52751007215`（success，3m21s，5/5 jobs）；远端内容反查见 `post-D6-remote-content-check.log`。最终收尾提交仅改 `.md`，不再触发 Tests/Lint/Rust CI。

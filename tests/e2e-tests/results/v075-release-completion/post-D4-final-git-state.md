# post-D4 最终仓库状态快照（发布收尾批次）

> 采集时间：2026-12-30 23:39 CST（Asia/Shanghai）
> 采集时 HEAD：`a9729540c96e97642c0df418cd5d90241fcfad15`（`docs(release): record v0.7.5 release-completion verification and blockers`，含代码/工作流修复、文档、报告与全部脱敏证据日志）
> 说明：快照后的最终收尾提交仅更新 `.md` 文档（本快照、报告回填、记忆），不改变代码树；门禁验收点为代码提交 `c88957e`（含工作流修复）与证据提交 `a972954`。

## git status --porcelain

（空 — 工作区干净）

```
$ git status --porcelain
```

## HEAD 与双远端

| 引用 | SHA |
|---|---|
| 本地 `HEAD` | `a9729540c96e97642c0df418cd5d90241fcfad15` |
| `github/main` | `a9729540c96e97642c0df418cd5d90241fcfad15` |
| `origin/main`（Gitee） | `a9729540c96e97642c0df418cd5d90241fcfad15` |
| `github/stable` | `a9c735526d38f45173aabf85e2498a62ffba83f1`（未变） |
| `v0.7.5` tag 对象（双远端） | `15aadac5a3327ff589be4a3375e55089c303a24c` |
| `v0.7.5^{}` 指向提交 | `a9c735526d38f45173aabf85e2498a62ffba83f1` |

## 最近提交

```
a972954 docs(release): record v0.7.5 release-completion verification and blockers
c88957e fix(ci): match real Linux Rust wheel name in post-release smoke
037f166 fix(ci): add smoke-only dispatch mode for post-release smoke verification
030290a fix(release): preserve release tags on Gitee asset re-publish and add Docker backfill dispatch
36b43cd docs(review): record review-fix outcomes and final state
20487e7 fix(ci): automate post-release updater surface refresh and harden gates
8d5c4d5 docs(review): add post-release CI gate quality and security review
```

## 远端门禁与验证

| 项 | Run | 结果 | 说明 |
|---|---|---|---|
| `c88957e` Tests | [52779353757](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779353757) | completed / success | 7m55s；6 shards + rust/build-rust-ext/e2e/save-durations 全 success |
| `c88957e` Lint | [52779353679](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779353679) | completed / success | 37s；5/5 jobs |
| `c88957e` Security Scan | [52779353861](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779353861) | completed / success | 58s |
| `a972954` Tests | [52781380689](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52781380689) | completed / success | 7m50s；6 shards + 辅助 jobs 全 success |
| `a972954` Lint | [52781380587](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52781380587) | completed / success | 35s；5/5 jobs |
| `a972954` Security Scan | [52781380592](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52781380592) | completed / success | 非门禁 |
| smoke-only run | [52779377201](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779377201) | completed / success | 33s；`Smoke test from GitHub Release` success；`Post-release smoke test PASSED` |
| 全量 gitee-release 3 次尝试 | `52769779161` / `52772950036` / `rerun --failed` | cancelled at darwin | GitHub hosted macOS arm64 runner 容量不足（未到 publish）；tag 未变 |

- 非门禁：`a972954` 的 CodeQL in_progress、Nix queued（采集时），不纳入 DoD。
- GitHub Release：`v0.7.5` / `Intellect Agent v0.7.5`，`draft=false`、`prerelease=false`、`assets=40`、`published=2026-12-30T06:28:34Z`。
- 阻塞项：Docker Hub `v0.7.5` 未发布（无 Docker Hub secrets）；GitHub App secrets 未配置；Gitee Go `not_open`（无 Gitee Release）。
- 后续仅 `.md` 收尾提交（本快照/报告/记忆）不会触发 Tests/Lint/Rust CI。

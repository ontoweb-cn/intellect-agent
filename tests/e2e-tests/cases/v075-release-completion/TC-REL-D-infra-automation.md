# TC-REL-D：基础设施/凭据与 fixture 自动化（第 7/8/9 项）

> 证据目录：`tests/e2e-tests/results/v075-release-completion/`
> 前置依赖：无
> 隔离声明：只读检查 secrets 名称/权限；不读取或写入 secret 值；不创建 App/Gitee Go
> R6：无 UI；凭据缺失作为阻塞项记录

## TC-REL-D1：GitHub App / Docker Hub 凭据清单

| 项 | 内容 |
|---|---|
| 目的 | 确认第 7/8 项缺口的准确范围 |
| 前置条件 | `gh` 已登录 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5、§6 |
| 证据文件 | `baseline-docker-secrets-release.log`、`baseline-credentials.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh secret list` | 仅 `GPG_KEY_ID`、`GPG_PRIVATE_KEY`；无 `APP_ID`/`APP_PRIVATE_KEY`/`DOCKERHUB_*` | `baseline-docker-secrets-release.log` |
| 2 | `gh api repos/ontoweb-cn/intellect-agent --jq .permissions` | admin=true（当前 gh 账号有仓库管理权限，但无凭据值可配置） | `baseline-credentials.log` |
| 3 | `~/.docker/config.json` keys + `docker-credential-osxkeychain list`（仅服务器名） | 仅 Aliyun/hub.wust.edu.cn；无 Docker Hub | `baseline-credentials.log` |
| 4 | 环境变量名扫描 | 无 `APP_ID`/`APP_PRIVATE_KEY`/`DOCKERHUB_*` | `baseline-credentials.log` |

## TC-REL-D2：手动 dispatch 兜底与操作手册

| 项 | 内容 |
|---|---|
| 目的 | 未配置 App 时仍可手动补齐 gitee-release/Docker；配置步骤可执行 |
| 前置条件 | `030290a` 已推送；手册写入 |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §2–§7 |
| 证据文件 | `post-workflow-validation.log`、链接检查日志 |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh workflow view gitee-release.yml` 与 `gh workflow view docker-publish.yml`（或 YAML 解析） | 二者均可识别 workflow_dispatch 输入 | `post-workflow-validation.log` |
| 2 | 检查手册中配置命令、验证命令、错误路径 | 覆盖 App/Docker Hub secrets、Docker 补发、gitee-release 实跑、Gitee 开通 | 手册/链接检查 |
| 3 | Markdown 链接检查 | 0 缺失 | `post-doc-validation.log` |

## TC-REL-D3：第 9 项 fixture 自动刷新复核

| 项 | 内容 |
|---|---|
| 目的 | 确认前批判定项已闭环，无回归 |
| 前置条件 | 当前 main 包含 `20487e7` |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §7 |
| 证据文件 | `post-workflow-validation.log`、前批报告 |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | 检查 `.github/workflows/release-gate.yml` Promote 步骤 | 存在 `audit_updater_surface.py --write`、`tests/fixtures/updater_surface.json`、`git push origin HEAD:main` | `release-gate.yml` |
| 2 | 运行 `tests/scripts/test_release_gate.py::test_release_gate_promote_refreshes_updater_surface_fixture` | 通过 | `review-docker-workflow-tests.log` |
| 3 | 引用前批临时仓库模拟证据 | `v9.9.9` 首次刷新+推送成功、二次幂等 | 前批报告 §3.2 |

## TC-REL-D4：最终仓库状态与门禁

| 项 | 内容 |
|---|---|
| 目的 | 收尾状态可追溯 |
| 前置条件 | 文档/证据提交完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §1 |
| 证据文件 | `post-D4-final-git-state.md`、`post-ci-runs.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `git status --porcelain`、本地与双远端 main refs、tag refs | 一致、干净、tag 未变 | `post-D4-final-git-state.md` |
| 2 | GitHub Actions 本批代码提交门禁（Tests/Lint；如有 Rust 变更则 Rust CI） | 全 green | `post-ci-runs.log` |
| 3 | 第 5 项 dispatch run | 全 job success，smoke 通过 | `post-dispatch-jobs.log` |

## 执行记录（2026-12-30 回填）

- 最终代码提交 `c88957e`：Tests `52779353757` success（7m55s）、Lint `52779353679` success（37s）、Security Scan `52779353861` success。
- 文档/证据提交 `a972954`：Tests `52781380689` success（7m50s）、Lint `52781380587` success（35s）、Security Scan `52781380592` success；工作区干净、本地/GitHub/Gitee main 均为 `a972954`、`v0.7.5` tag 未变。
- 证据快照：[post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/post-D4-final-git-state.md)。
- 第 5 项实际结果：全量构建 3 次因 GitHub hosted macOS arm64 runner 容量被取消；改以 `smoke_only=true` run `52779377201` 验证 smoke 成功（详见 TC-REL-B 与报告 R6-4）。

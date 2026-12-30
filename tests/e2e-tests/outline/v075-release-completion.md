# v075-release-completion 测试大纲（步骤 4，含步骤 3 双向检视）

> 日期：2026-12-30
> 模块：v075-release-completion（发布收尾：Docker 补发、post-release smoke 实跑、Gitee 核验、App/Docker Hub 凭据、fixture 自动刷新）
> 调研：[v075-release-completion-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion-research.md)
> 手册：[v075-release-completion-manual.md](/Users/simon/workspace/intellect-agent/docs/v075-release-completion-manual.md)
> Spec：[v075-release-completion-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/v075-release-completion-spec.md)
> 报告：[REPORT-v075-release-completion-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-v075-release-completion-2026-12-30.md)
> 基线：`main` = `030290a`；目标发布 `v0.7.5`；证据目录 `tests/e2e-tests/results/v075-release-completion/`

## 1. 范围与验收目标

| 项 | 目标 | 本批可达成 |
|---|---|---|
| 4/8 Docker 镜像 | 补发 v0.7.5 多架构镜像到 Docker Hub | 代码/工作流/文档/回归就绪；**实际推送被 Docker Hub secrets 缺失阻塞** |
| 5 post-release smoke | 在新 workflow 定义上实跑验证 smoke 通过 | 重新 dispatch run `52769779161` 并验证（Step 7/8） |
| 6 Gitee 产物 | 核验 Gitee Release/pipeline 状态 | **已核验：Gitee Release 不存在；根因 Gitee Go `not_open`**；开通需维护者网页操作 |
| 7 GitHub App 凭据 | 配置 APP_ID/APP_PRIVATE_KEY | 无凭据值，无法配置；文档+手动 dispatch 兜底 |
| 8 Docker Hub 凭据 | 配置 DOCKERHUB_USERNAME/TOKEN | 无凭据值，无法配置；fail-fast+文档 |
| 9 fixture 自动刷新 | 晋级后自动刷新 | 已在前批 `20487e7` 完成，本批复核确认 |

## 2. 步骤 3：手册 ↔ 代码/工作流双向检视

### 2.1 手册 → 实现依据

| 手册口径 | 实现/配置依据 |
|---|---|
| §2 手动补发入口 `workflow_dispatch(tag)` | `.github/workflows/docker-publish.yml` `on.workflow_dispatch.inputs.tag`（required=true, type=string） |
| §2 缺少 Docker Hub 凭据对 release/dispatch fail-fast；main push 仅 notice | 两个 build job 的 `Check Docker Hub credentials` step：`workflow_dispatch` tag 正则校验、`DOCKERHUB_*` 缺失时 release/dispatch `exit 1`、`should_push` 输出 |
| §2 构建目标 tag 内容且版本一致 | checkout `ref: ${{ inputs.tag || github.sha }}`；`Read project version` 校验 `v${VERSION} == DISPATCH_TAG` 并输出 `git_sha`；build-args/revision 使用 `steps.meta.outputs.git_sha` |
| §2 补发只打 `:<tag>`/`:<semver>`，不动 main/latest | `merge.if` 包含 `workflow_dispatch`；merge 脚本增加 `elif [ "$EVENT" = "workflow_dispatch" ]` 分支，校验 tag 与版本后 `imagetools create` 两个版本 tag |
| §3 重新 dispatch `gitee-release.yml`；旧 run 重跑无效 | `gitee-release.yml` `workflow_dispatch.inputs.tag`；GitHub run 定义固定，需新 dispatch |
| §3 发布步骤原地更新、不删除 tag | `publish-github-release` step：已存在 release → `gh release upload --clobber`；不存在 → `gh release create --verify-tag`；无 `--cleanup-tag` |
| §3 smoke 使用 `GH_REPO` 修复 | `smoke-test-release` step `env.GH_REPO: ${{ github.repository }}`（`3095fc0`） |
| §4 Gitee 核验 API/状态判定 | Gitee API：`/api/v5/repos/.../releases`、`.../releases/tags/<tag>`；Gitee Go：`go-api.gitee.com/.../gitee-go/ipipe/rest/v1/billing/gitee-go-service/status`、`/rest/v5/pipelines`、`builds/history` |
| §5 GitHub App 配置/兜底 | `release-gate.yml` Promote `actions/create-github-app-token` + 手动 dispatch 入口（gitee-release/docker-publish） |
| §6 Docker Hub 凭据验证 | workflow 凭据检查 + Docker Hub tags API |
| §7 fixture 自动刷新 | `release-gate.yml` Promote 新步骤（`20487e7`）+ `tests/scripts/test_release_gate.py` 静态测试 |

### 2.2 检视发现的差异与处置

| # | 发现 | 处置 |
|---|---|---|
| D-01 | `gitee-release.yml` 发布步骤 `gh release delete --cleanup-tag` + `gh release create`，在 main 前进后重跑可能删除/移动正式 tag | 已改 `030290a` 为原地 `release upload --clobber` / `create --verify-tag`；新增静态测试；dispatch 前后核对 tag |
| D-02 | `docker-publish.yml` 无 `workflow_dispatch`；缺凭据静默跳过；dispatch 若直接使用 `github.sha`/`github.ref_name` 会拿错代码/SHA | 已改 `030290a`：dispatch(tag)、fail-fast、`git_sha` 输出、版本校验、merge dispatch 分支；新增静态测试 |
| D-03 | Docker 新输入描述里写了当前版本字面量 → `test_version_carriers.py` discovery 报 `.github/workflows/docker-publish.yml` 未知载体 | 改为 `vX.Y.Z` 占位；复跑 63 tests 全过、discovery `[]` |
| D-04 | 手册是新 `docs/` 文件，若写当前版本字面量会触发 carrier discovery | 手册统一用 `vX.Y.Z`，具体版本以 pyproject/tag 为准；`discover_unknown_carriers` 检查通过 |
| D-05 | Gitee 状态此前只知“403/404 无法核验”；本轮发现 token + Gitee Go API 可读出明确根因 | 调研/手册/报告更新为“Release 不存在；Gitee Go 未开通”；不再把“无法确认”当结论 |
| D-06 | 无法配置 App/Docker Hub secrets（无任何可用值），Docker 发布无法真实完成 | 文档化阻塞与精确配置命令；workflow 增加 fail-fast 与手动入口；不伪造 secret、不使用不相关仓库凭据 |

## 3. 测试策略与口径（R1–R6）

- **R1（真实 UI）**：不适用（纯发布/CI/API 运维）；使用真实 `gh`、Docker Hub API、Gitee API、GitHub Actions 作为等价操作。Gitee Go 开通需网页，未自动操作（R6-2）。
- **R2（夹具直传）**：不适用，无文件上传/弹窗。
- **R3（隔离）**：不修改 `v0.7.5` tag/Release/stable 的预期指向；重跑前后核对 tag 对象；不读取/输出 secret 值；Gitee token 仅内存读取；不推送镜像（凭据缺失）。
- **R4（目标页断言）**：在目标系统断言——Docker Hub tags API、GitHub Actions smoke job、Gitee API/Gitee Go API、Git refs。
- **R5（e2e 前缀）**：本轮为真实发布补发，不使用 e2e 业务数据；证据落到 `results/v075-release-completion/`。
- **R6（如实记录）**：无 UI 截图；阻塞项（Docker Hub/App secrets、Gitee Go 开通）逐条编号；Gitee 403 曾被误判为“无法核验”，本轮用 token+API 纠正为“Release 确实不存在 + Gitee Go 未开通”。

## 4. 用例矩阵

| 用例 | 主题 | 类型 | 优先级 | 预期/结果 |
|---|---|---|---|---|
| TC-REL-A1 | Docker Hub v0.7.5 现状基线 | 基线 | P0 | `v0.7.5` 404；仅 0.1.1/latest 旧 tag |
| TC-REL-A2 | Docker dispatch 工作流静态回归 | 正常 | P0 | dispatch 输入/凭据 fail-fast/ref/版本校验/merge 分支/测试通过 |
| TC-REL-A3 | Docker secrets 缺口确认 | 阻塞 | P0 | `gh secret list` 无 DOCKERHUB_*；keychain 无 Docker Hub；本地无法发布 |
| TC-REL-A4 | 真实 Docker 补发与镜像验收 | 正常 | P0 | **未执行/阻塞**（需维护者提供 secrets 后按手册 §2 执行） |
| TC-REL-B1 | 旧 post-release smoke 失败基线 | 基线 | P0 | run 52691003642 仅 Smoke test from GitHub Release 失败 |
| TC-REL-B2 | publish 步骤 tag-preserving 修复 | 错误→正常 | P0 | 静态测试确认无 delete/cleanup-tag，有 upload --clobber / create --verify-tag |
| TC-REL-B3 | 重新 dispatch 实跑 | 正常 | P0 | run 52769779161 全 job 成功（含 smoke）；资产更新；tag 对象不变 |
| TC-REL-B4 | tag/Release 完整性 | 安全 | P0 | dispatch 前后 `v0.7.5` tag 对象 `15aadac` → `a9c7355` 不变；Release 正式、非 draft |
| TC-REL-C1 | Gitee main/tag 同步 | 正常 | P1 | Gitee main = GitHub main；tag 对象一致 |
| TC-REL-C2 | Gitee Release 是否存在 | 错误/现状 | P0 | API releases `[]`；v0.7.5/v0.7.4 `null`；页面暂无 |
| TC-REL-C3 | Gitee Go 服务/pipeline/构建历史 | 现状 | P0 | `giteeGoStatus=not_open`；仅默认模板 pipeline；release-linux/sync 历史为 0 |
| TC-REL-C4 | 开通 Gitee Go + secrets + 触发同步 | 正常 | P1 | **未执行/阻塞**（需维护者网页开通+配置 secrets） |
| TC-REL-D1 | GitHub App / Docker Hub 凭据清单 | 基线 | P0 | secrets 仅 GPG_*；无 App/DockerHub；repo admin 权限可用但无值 |
| TC-REL-D2 | 操作手册/runbook 与阻塞命令 | 正常 | P1 | 手册覆盖 Docker 补发、smoke、Gitee、secrets 配置；链接检查通过 |
| TC-REL-D3 | 第 9 项 fixture 自动刷新复核 | 正常 | P1 | `release-gate.yml` 步骤 + 静态测试存在；前批模拟证据 |
| TC-REL-D4 | 最终仓库状态与门禁 | 正常 | P0 | 本地/双远端一致、工作区干净；本批远端门禁结果记录 |

## 5. 执行顺序

1. 基线证据（A1、B1、C1–C3、D1）已采集。
2. Spec 批准门（用户指令「调用九步交付技能，继续处理」= 预先授权；阻塞项按 R6 记录）。
3. 修复 workflow（D-01/D-02）与静态测试（A2、B2）→ 推送 → 启动 `gitee-release` dispatch（B3）。
4. 等待 B3/B4 完成；期间完成手册/大纲/用例/Spec 与文档校验。
5. 本地验证 Docker 凭据 fail-fast 逻辑（bash 模拟）、YAML/测试；不触发无凭据的 Docker run。
6. 终检、报告、记忆、提交推送。

## 6. 完成判定

- 第 5 项：新 run 全 job 成功、smoke 通过、Release/tag 完整 → 完成。
- 第 6 项：状态与根因有证据、操作步骤文档化 → 核验完成；实际创建 Gitee Release 阻塞于维护者开通 Gitee Go。
- 第 4/8 项：workflow/文档/回归完成；实际镜像发布阻塞于维护者提供 Docker Hub secrets（R6）。
- 第 7 项：阻塞于维护者提供 App 凭据；手动 dispatch 兜底已具备。
- 第 9 项：复核确认已完成。

# v075-release-completion 调研笔记（步骤 1）

> 日期：2026-12-30
> 仓库：`/Users/simon/workspace/intellect-agent`
> 基线：`main` = `030290a`（`fix(release): preserve release tags on Gitee asset re-publish and add Docker backfill dispatch`）；目标发布 `v0.7.5`（tag 对象 `15aadac` → 提交 `a9c7355`）
> 关联：[门禁手册](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)、[本次操作手册](/Users/simon/workspace/intellect-agent/docs/v075-release-completion-manual.md)、[Spec](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/v075-release-completion-spec.md)、[报告](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-v075-release-completion-2026-12-30.md)

## 1. 范围

继续处理发布清单中的第 4–9 项：

| # | 项 | 当前已知状态 | 本轮目标 |
|---|---|---|---|
| 4 | Docker 镜像 `v0.7.5` 未发布 | 无 release 事件 Docker 运行；Docker Hub 无 v0.7.5；Docker Hub/App secrets 均未配置 | 增加安全可重试的手动补发入口与凭据前置检查；实际补发受凭据阻塞则如实记录 |
| 5 | post-release smoke 修复未实跑验证 | 旧 run `52691003642` 仅 `Smoke test from GitHub Release` 失败；修复 `3095fc0` 已推但旧 run 用旧定义 | 重新 dispatch `gitee-release.yml` 并在新 run 上验证 smoke 通过 |
| 6 | Gitee Release 产物未核验 | 之前 Gitee API 403/404、页面“暂无” | 使用本机只读 Gitee token 核查 release、Gitee Go 服务与 pipeline 状态，定位根因 |
| 7 | 未配置 GitHub App 凭据 | `gh secret list` 仅 `GPG_KEY_ID`/`GPG_PRIVATE_KEY`；无 `APP_ID`/`APP_PRIVATE_KEY` | 无凭据值无法配置；补操作说明与手动 dispatch 兜底 |
| 8 | 未配置 Docker Hub 凭据 | `gh secret list` 无 `DOCKERHUB_*`；本机 Docker keychain 无 Docker Hub 凭据 | 同上；增加缺失凭据 fail-fast 与手动 dispatch 入口 |
| 9 | 晋级后自动刷新 updater fixture | **已在前批实现**：`20487e7` 在 release-gate Promote 中加入自动刷新；静态测试与本地临时仓库模拟已验证 | 本批复核并记录为已完成 |

## 2. 凭据与权限基线（仅记录名称/权限，不记录任何秘密值）

- `gh auth status`：`simongu`，token scopes `admin:public_key, gist, read:org, repo`；`GET /repos/ontoweb-cn/intellect-agent` → `private=false`, `permissions.admin=true`。
- GitHub repo secrets（`gh secret list`）：仅 `GPG_KEY_ID`、`GPG_PRIVATE_KEY`；**无** `APP_ID`、`APP_PRIVATE_KEY`、`DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`。
- 进程环境：无 `APP_ID` / `APP_PRIVATE_KEY` / `DOCKERHUB_*` / `GITEE_*` / `GH_TOKEN` / `GITHUB_TOKEN` 变量。
- 本机 Docker：Docker 29.10.2（OrbStack，aarch64），`~/.docker/config.json` 的 `credsStore=osxkeychain`；keychain 仅有阿里云个人镜像仓库与 `hub.wust.edu.cn` 两条记录，**无 Docker Hub 凭据**。
- Gitee：`~/.config/gitee/token`（0600，simongu，32 字节）存在，仅用于只读核验；`GET /api/v5/repos/ontoweb/intellect-agent` 返回 `permission.admin=true`。未发现其它 Gitee/Docker 凭据。
- 未尝试读取或外传任何 secret 值；未修改 GitHub/Gitee/Docker Hub 凭据与仓库 secrets。

## 3. 各任务现状与证据

### 3.1 第 4/8 项：Docker 镜像

- Docker Hub 公共 API（`/v2/repositories/ontoweb/intellect-agent/tags`）当前仅有：`0.1.1`、`0.1.1-amd64`、`0.1.1-arm64`、`latest`（最后更新 2026-05-30）；`/tags/v0.7.5` 返回 404。证据：[baseline-docker-secrets-release.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/baseline-docker-secrets-release.log)。
- 近期 `Docker Build and Publish`：`main` push 运行（如 `52760160506`）在缺少 secrets 时仍构建/测试镜像但跳过所有推送步骤（日志 `Docker Hub credentials are not configured; image push steps will be skipped`）；没有 `v0.7.5` 的 release 事件运行。
- workflow 现状（修改前）：
  - 无 `workflow_dispatch`，无法手动触发；
  - push 步骤条件只覆盖 `push main` 与 `release` 事件，且缺 credentials 时静默跳过；
  - 3 个 checkout 步骤不带 ref，build-arg 的 `INTELLECT_GIT_SHA`/revision 直接取 `github.sha`；若从 main 手动补发旧 tag，会拿错代码/SHA；
  - merge 的 `if` 与 tag 规则只处理 release/else main；无 dispatch 分支。
- 本轮已在 `030290a` 修复：
  - 新增 `workflow_dispatch.inputs.tag`（必填，`vX.Y.Z` 格式）；
  - build 两个 job：先校验 dispatch tag 格式；缺 Docker Hub credentials 时对 `release`/`workflow_dispatch` **fail-fast**（main push 仍保持 notice+跳过推送）；`should_push` 输出统一控制登录/按 digest 推送/digest artifact；
  - checkout 使用 `inputs.tag || github.sha`；读取 `git_sha` 输出用于 build-arg 与 OCI revision；dispatch tag 与 `pyproject` 版本不匹配时失败；
  - merge 增加 `workflow_dispatch` 分支：仅打 `:<tag>` 与 `:<semver>`（不移动 `:main`/`:latest`），并校验 `v${SEMVER} == ${DISPATCH_TAG}`；
  - 新增 `tests/docker/test_dockerfile_context.py` 静态回归。

### 3.2 第 5 项：post-release smoke 实跑

- 旧 run [52691003642](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52691003642)：`completed/failure`，唯一失败 job 为 `Smoke test from GitHub Release`；根因是无 checkout 下 `gh release view` 报 `not a git repository`，修复 `3095fc0` 已在 main（`GH_REPO: ${{ github.repository }}` 已写入 smoke job）。
- 旧 run 定义不会因重跑更新；必须重新 dispatch。
- **本轮发现并修复一个发布安全漏洞**：原 `publish-github-release` 步骤先 `gh release delete "$TAG" --cleanup-tag --yes` 再 `gh release create "$TAG" ...`。在 main 已前进的情况下，若 tag 被成功删除，`gh release create` 会在当前默认分支 HEAD 重新创建 `v0.7.5`，导致已发布 tag 被移动；2026-12-30 首次 dispatch 时 main 恰好在同一提交（`a9c7355`）且 tag 未移动是运气。`030290a` 改为：已存在 release → `gh release upload --clobber` 原地替换资产；不存在 → `gh release create --verify-tag`（绝不创建/移动 tag）。
- 本轮重新 dispatch：run [52769779161](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52769779161)，`--ref main -f tag=v0.7.5`。执行前 tag：`15aadac` → `a9c7355`；需在完成后核对 tag 对象未变。
- 预期链路：build-python → build-platform ×4 → build-installers ×4 → publish-github-release（原地更新 40+ assets）→ smoke-test-release（GH_REPO 修复生效）与 3 个 wheel smoke。

### 3.3 第 6 项：Gitee 侧产物核验

- 已确认：Gitee `main` = `36b43cd`（与 GitHub 同步）；Gitee `v0.7.5` tag 对象 `15aadac` → `a9c7355`，与 GitHub 一致。证据 [baseline-git-refs.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/baseline-git-refs.log)。
- **Gitee Release 实际不存在**（不再只是“无法访问”）：
  - 带 token 的 Gitee API `GET /repos/ontoweb/intellect-agent/releases` → `200 []`；
  - `GET .../releases/tags/v0.7.5` → `200 null`；`v0.7.4` 同为 `null`；
  - releases 页面返回 HTTP 200，页面标记 `暂无数据` + `登录后`。
  - 证据 [baseline-gitee-api.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/baseline-gitee-api.log)。
- **根因定位：Gitee Go 未开通**：
  - Gitee Go API `GET https://go-api.gitee.com/ontoweb/intellect-agent/gitee-go/ipipe/rest/v1/billing/gitee-go-service/status`（Bearer token）→ `{"code":0,"data":{"giteeGoStatus":"not_open","surplusTime":1000}}`；
  - 仓库 pipeline 列表（ref `main`/`v0.7.5`）只有 Gitee Go 默认模板：`branch-pipeline.yml`（BranchPipeline）、`master-pipeline.yml`（MasterPipeline）、`pr-pipeline.yml`（PRPipeline）；没有 `.gitee/workflows/release-linux.yml` / `release-sync.yml`；
  - `builds/history` 对 `release-linux.yml`、`release-sync.yml`、`branch-pipeline.yml` 均返回 `total=0`（无构建记录）；
  - 仓库 token 账号 `simongu` 在 `ontoweb/intellect-agent` 有 `admin=true`，但 Gitee Go 开通无 API（gitee-cli 源码注释说明需在网页执行：`https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path`）。
  - 证据 [baseline-gitee-go-pipelines.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/baseline-gitee-go-pipelines.log)。
- 待维护者执行：打开 Gitee Go 服务并配置仓库 secrets（`release-sync.yml` 头部要求 `GITHUB_PAT`、`RELEASE_TOKEN`），确认 release-linux/release-sync 流水线启用后对 `v0.7.5` 运行；再核验 Gitee release 与 assets。

### 3.4 第 7 项：GitHub App 凭据

- repo secrets 无 `APP_ID`/`APP_PRIVATE_KEY`；无可用 App 凭据。无凭据值无法配置。
- 影响：`release-gate` Promote 用 `GITHUB_TOKEN` 推送 final tag 时不会触发下游 tag/release workflows；当前已有 `gitee-release.yml` 手动 dispatch，Docker 已补 `workflow_dispatch` 兜底。
- 后续：维护者配置 `APP_ID`/`APP_PRIVATE_KEY`（App 需能 push tag/stable 并触发下游），见操作手册 §5。

### 3.5 第 9 项：晋级后 updater fixture 自动刷新

- 已在 `20487e7` 落地：`release-gate.yml` Promote 在推 final tag/stable 后自动运行 `python3 scripts/audit_updater_surface.py --write` 并只提交 `tests/fixtures/updater_surface.json`；`AGENTS.md`、`docs/release-chain-manual.md`、门禁手册已更新；静态测试 `tests/scripts/test_release_gate.py::test_release_gate_promote_refreshes_updater_surface_fixture` 已覆盖；本地临时仓库模拟 `v9.9.9` 成功且幂等（见 [REPORT-post-release-ci-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-review-fixes-2026-12-30.md) §3.2）。
- 本批仅复核，无需改动；真实 rc 晋级时首次线上实测。

## 4. 环境与验证通道

- 本地：macOS aarch64；`.venv` Python 3.12.13；gh CLI 已登录；Docker 29.10.2 + buildx 0.39.1；无 Docker Hub 凭据；Gitee token 只读核验。
- 远端：GitHub Actions（Tests 6 shards、Lint 5 jobs、Rust CI 5 jobs、Docker Build and Publish、Gitee Release Artifacts）；Gitee Go API（只读）；Docker Hub 公共 API（只读）。
- 无浏览器 UI 交互要求：R1/R2/R4 不适用；以真实 CLI/API/CI 运行记录为证据（R6）。
- 证据目录：`tests/e2e-tests/results/v075-release-completion/`；新日志需脱敏（本批日志不含 secret/local 路径，仍按约定检查）。
- `.gitignore` 已有 `!tests/e2e-tests/results/post-release-ci-gates/*.log` 例外；本模块日志目录需新增同理例外或只提交无敏感内容日志。

## 5. 风险与约束

1. **不可凭空配置 secrets**：`APP_ID`/`APP_PRIVATE_KEY`、`DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` 无值；不得编造，也不得把不相关本地镜像仓库凭据（Aliyun/WUST）用于 Docker Hub。需维护者提供。
2. **Gitee Go 开通需网页/维护者操作**：不能在无授权/无界面下自动开通；本轮只做核验与文档。
3. **Gitee Release Artifacts 重跑副作用**：必须使用 tag-preserving 的 publish 逻辑；否则 main 已前进会移动 `v0.7.5`。本轮先修复 workflow 再 dispatch，并在前后核对 tag 对象。
4. **Docker workflow_dispatch 尚无凭据可实测成功路径**：缺少 Docker Hub secrets 时 dispatch 会按设计在 build job 前 fail-fast；本轮可做静态回归与本地脚本验证，不触发无意义的失败 run（除非验证失败路径）。
5. **GitHub Actions API 偶发 EOF/SSH 断连**：查询/推送失败应重试，不重写历史。
6. **凭据保密**：Gitee token 仅内存读取，不写入日志/命令输出；Docker keychain 仅查服务器名。

## 6. 结论

- 可执行并闭环：第 5 项（重新 dispatch + smoke 验证 + tag 不变）、第 6 项（确认无 release + 根因 Gitee Go 未开通 + 操作手册）、第 9 项（复核已完成）。
- 可修复代码/文档但实际发布受阻塞：第 4/8 项（Docker workflow_dispatch、凭据 fail-fast、文档/回归就绪；镜像发布待 Docker Hub secrets）、第 7 项（App 凭据配置待维护者）。
- 下一步：按九步顺序完成手册/大纲/用例/Spec，等待 run `52769779161` 结果，再验证 Docker workflow 静态与失败路径，提交本批文档/证据并归档。

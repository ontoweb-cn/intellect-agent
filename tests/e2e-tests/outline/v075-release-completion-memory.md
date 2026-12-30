# v075-release-completion — 项目记忆（发布收尾九步交付）

- 日期：2026-12-30
- 报告：`tests/e2e-tests/reports/REPORT-v075-release-completion-2026-12-30.md`
- 手册：`docs/v075-release-completion-manual.md`
- 调研/大纲/Spec：`tests/e2e-tests/outline/v075-release-completion-{research,}.md`、`tests/e2e-tests/spec/v075-release-completion-spec.md`
- 基线：`main` = `030290a`；目标发布 `v0.7.5`（tag `15aadac` → `a9c7355`）
- 证据：`tests/e2e-tests/results/v075-release-completion/`

## 复跑/核验口令

```bash
# 第 5 项实跑（新 workflow 定义；约 30-40 分钟）
gh workflow run gitee-release.yml --ref main -f tag=v0.7.5
gh run list --workflow gitee-release.yml --limit 3
gh run view <run-id> --json status,conclusion,jobs
# dispatch 前后必须核对 tag 对象
git ls-remote github refs/tags/v0.7.5 'refs/tags/v0.7.5^{}'

# 本地 workflow 回归
scripts/run_tests.sh tests/scripts/test_release_gate.py tests/docker/test_dockerfile_context.py \
  tests/ci/test_updater_surface.py tests/scripts/test_version_carriers.py -- -q
git checkout -- test_durations.json

# Docker Hub 现状（无 secrets 时为旧 tag）
curl -s 'https://hub.docker.com/v2/repositories/ontoweb/intellect-agent/tags?page_size=20'

# Gitee 只读核验（token 从 ~/.config/gitee/token 内存读取，不要打印）
#   GET https://gitee.com/api/v5/repos/ontoweb/intellect-agent/releases        -> []
#   GET https://gitee.com/api/v5/repos/ontoweb/intellect-agent/releases/tags/v0.7.5 -> null
#   GET https://go-api.gitee.com/ontoweb/intellect-agent/gitee-go/ipipe/rest/v1/billing/gitee-go-service/status (Bearer) -> giteeGoStatus=not_open
#   GET https://go-api.gitee.com/ontoweb/intellect-agent/gitee-go/ipipe/rest/v5/pipelines?ref=v0.7.5 (Bearer) -> only branch/master/pr-pipeline.yml
```

## 事实与陷阱

- **Gitee 状态根因（2026-12-30）**：Gitee API 已可正常访问（token 只读）：releases 列表 `[]`、`releases/tags/v0.7.5` 与 `v0.7.4` 均 `null`；releases 页面 `暂无数据`。Gitee Go 服务状态 `giteeGoStatus="not_open"`；仓库仅有默认 `branch-pipeline.yml`/`master-pipeline.yml`/`pr-pipeline.yml`，没有 `.gitee/workflows/release-linux.yml`/`release-sync.yml`；相关 build history 为空。**结论：Gitee Release 尚未创建，根因是 Gitee Go 未开通**（不是日志拿不到/限流）。开通入口：`https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path`（gitee-cli 源码说明网页开通，无 API 自动开通）。需在 Gitee 仓库配置 `RELEASE_TOKEN`（release-linux）与 `GITHUB_PAT`+`RELEASE_TOKEN`（release-sync），并启用自定义流水线。
- **Gitee Go API 端点**（go-api.gitee.com，Bearer token）：服务状态 `/ontoweb/intellect-agent/gitee-go/ipipe/rest/v1/billing/gitee-go-service/status`；pipeline 列表 `/.../gitee-go/ipipe/rest/v5/pipelines?ref=<ref>`；构建历史 `/.../gitee-go/ipipe/rest/v5/pipelines/builds/history?fileName=<fn>&ref=<ref>&current=1&pageSize=5`。Gitee API releases 用 `https://gitee.com/api/v5/repos/...`（token 参数/Authorization token）。
- **gitee-release publish 安全修复（`030290a`）**：旧实现 `gh release delete --cleanup-tag` + `gh release create` 在 main 前进后重跑可能移动 `v0.7.5` tag；现改为已存在 release → `gh release upload --clobber`，不存在 → `gh release create --verify-tag`。重跑前后必须核对 tag 对象（应为 `15aadac` → `a9c7355`）。静态测试 `test_gitee_release_publish_updates_in_place_without_moving_tag`。
- **Docker 手动补发（`030290a`）**：`docker-publish.yml` 新增 `workflow_dispatch.inputs.tag`（必填 `vX.Y.Z`）。两个 build job 先校验 tag 格式与 Docker Hub 凭据：`release`/`workflow_dispatch` 缺 `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` → fail-fast；`push main` 缺凭据仍 notice+跳过（保留开发构建）。`should_push` 输出控制登录/推送/digest artifact；checkout `inputs.tag || github.sha`；`Read project version` 输出 `git_sha` 并校验 `v${VERSION} == DISPATCH_TAG`；merge 支持 dispatch，仅打 `:<tag>`+`:<semver>`（不移动 `:main`/`:latest`）。静态测试在 `tests/docker/test_dockerfile_context.py`。
- **Docker Hub/App 凭据**：`gh secret list` 仅 `GPG_KEY_ID`/`GPG_PRIVATE_KEY`；无 `APP_ID`/`APP_PRIVATE_KEY`/`DOCKERHUB_*`。本机 Docker keychain 仅 Aliyun 与 `hub.wust.edu.cn`（无 Docker Hub）；未使用/外传任何本地凭据。配置命令：`gh secret set APP_ID/DOCKERHUB_USERNAME ... --body`、`gh secret set APP_PRIVATE_KEY < key.pem`、`gh secret set DOCKERHUB_TOKEN ...`；配置后 Docker 补发：`gh workflow run docker-publish.yml --ref main -f tag=v0.7.5`。Docker Hub 当前仅 0.1.1 系列/latest，`v0.7.5` 404。
- **第 9 项**：release-gate Promote 自动刷新 updater fixture 已在 `20487e7` 实现并有静态测试；本批复核通过。
- **版本字面量陷阱再次出现**：Docker `workflow_dispatch` 描述初稿写了当前版本字面量，触发 `test_version_carriers.py` discovery 报 `.github/workflows/docker-publish.yml` 未知载体；改为 `vX.Y.Z` 后通过（63 tests）。`docs/` 新手册也不写当前版本字面量。
- **Security Scan 失败非代码原因**：run `52769744407` 失败于 GitHub SARIF 上传 `API rate limit exceeded for installation`；其他门禁以实际结果为准。
- **PowerShell/API 注意**：GitHub Actions API 偶发 EOF/TLS timeout；`gh run list --commit` 偶发空结果，用 `--limit` 或重试。Gitee Go API 需 Bearer token；Gitee API v5 需 `Authorization: token`。
- **证据跟踪**：`.gitignore` 已新增 `!tests/e2e-tests/results/v075-release-completion/*.log`；日志中不写 token/本地路径；README 说明脱敏/跟踪。

## 远端结果（2026-12-30）

- `030290a`：Tests `52769744605` success（6m25s）；Lint `52769744456` success（48s）；Docker Build and Publish（main push）`52769744411` success（5m53s，merge skipped）；Security Scan `52769744407` failure（GitHub SARIF API rate limit，非代码问题）。
- `037f166`：smoke-only dispatch 模式；Lint `52778705608` success；Tests 被 `c88957e` 并发取消。
- `c88957e`：smoke Linux Rust wheel 正则修复；Lint `52779353679` success；Security Scan `52779353861` success；Tests `52779353757` success（7m55s，6 shards + 辅助 jobs）。
- `a972954`（文档/证据提交）：Tests `52781380689` success（7m50s）；Lint `52781380587` success（35s）；Security Scan `52781380592` success；最终干净状态快照 `post-D4-final-git-state.md`。
- `gitee-release` 全量构建 3 次（`52769779161`、`52772950036`、后者 `rerun --failed`）均因 GitHub hosted macOS arm64 runner 容量被取消（`The job was not acquired by Runner of type hosted...`），未走完 publish；期间 tag 始终 `15aadac` → `a9c7355`。
- smoke-only：首次 `52778752720` 失败于 Rust wheel 正则（arch/linux 顺序）；修复后 `52779377201` **success**（33s），`Smoke test from GitHub Release` 通过（`Post-release smoke test PASSED`）。
- 最终 tag 核对：`15aadac` → `a9c7355`；GitHub Release `v0.7.5` 非 draft/pre、40 assets、published `2026-12-30T06:28:34Z`。
- 未触发 Rust CI（未改 `rust-core/**`）。

## 遗留

- Docker 镜像 `v0.7.5` 实际补发（需 Docker Hub secrets）。
- GitHub App secrets 配置（需 App 凭据；手动 dispatch 兜底已齐）。
- Gitee Go 开通 + Gitee secrets + 运行 release-linux/release-sync，创建 Gitee Release。
- 首次真实 rc 晋级验证 fixture 自动刷新。

# 发布收尾与补发操作手册（Docker / Gitee / 下游触发）

> 面向：发布负责人、值班维护者。
> 适用：SemVer 版本晋级后，`main` 门禁已绿，但**发布产物/下游流程**尚未补齐的场景（Docker 镜像、Gitee Release、post-release smoke、GitHub App / Docker Hub 凭据、后续版本的 updater fixture 自动刷新）。
> 关联：[发布链手册](/Users/simon/workspace/intellect-agent/docs/release-chain-manual.md)、[CI 门禁手册](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)、[本次方案](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/v075-release-completion-spec.md)、[本次报告](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-v075-release-completion-2026-12-30.md)

## 1. 发布完成判定（六个面都要看）

| 面 | 判定口径 | 入口/证据 |
|---|---|---|
| GitHub tag / stable | 附注 tag 存在、对象指向晋级提交；`stable` 指向同一提交 | `git ls-remote github refs/tags/vX.Y.Z 'refs/tags/vX.Y.Z^{}' refs/heads/stable` |
| GitHub Release | 正式发布（非 draft/pre）；assets 数量与产物矩阵一致 | `gh release view vX.Y.Z` |
| 三条 main 门禁 | Tests（6 shards）、Lint（5 jobs）、Rust CI（5 jobs）在包含代码/证据的提交上全绿 | Actions runs / `gh run view` |
| Docker 镜像 | Docker Hub 存在 `:vX.Y.Z` 与 `:X.Y.Z`（多架构 manifest） | Docker Hub API / `docker buildx imagetools inspect` |
| Gitee tag / main | Gitee 的 `main` 已包含 tag 指向提交；tag 对象与 GitHub 一致 | `git ls-remote origin refs/heads/main refs/tags/vX.Y.Z` |
| Gitee Release + assets | Gitee Release 存在且资产齐全（由 Gitee Go 流水线同步） | Gitee API `releases/tags/vX.Y.Z` / 页面 |

## 2. Docker 镜像补发（`workflow_dispatch`）

### 2.1 前置：配置 Docker Hub secrets

入口：仓库 Settings → Secrets and variables → Actions，或用 `gh secret set`。

```bash
gh secret set DOCKERHUB_USERNAME --body '<Docker Hub 用户名>'
gh secret set DOCKERHUB_TOKEN --body '<带 Read & Write 权限的 Docker Hub Access Token>'
```

预期：`gh secret list` 中出现 `DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`（只显示名称与时间，不显示值）。

### 2.2 补发已有 release tag

入口（从 `main` 发起，构建的代码是目标 tag 的内容）：

```bash
gh workflow run docker-publish.yml --ref main -f tag=vX.Y.Z
```

行为与预期：
- `workflow_dispatch` 的 `tag` 必填且必须是 `vX.Y.Z`；构建前校验 tag 与检出提交的 `pyproject.toml` 版本一致。
- build-amd64 / build-arm64 会检出该 tag、使用真实检出 commit 作为 `INTELLECT_GIT_SHA` / OCI revision；分别 smoke test 镜像。
- 登录 Docker Hub 并推送 per-arch digest，merge job 生成多架构 manifest：`:vX.Y.Z` 与 `:X.Y.Z`（**不会**移动 `:main`/`:latest`）。
- 完成后检查：`docker buildx imagetools inspect ontoweb/intellect-agent:vX.Y.Z`，以及 Docker Hub API `/v2/repositories/ontoweb/intellect-agent/tags/` 中包含两个新 tag。

错误路径：
- `Docker Hub credentials (DOCKERHUB_USERNAME/DOCKERHUB_TOKEN) are required for workflow_dispatch image publication.`：secrets 未配置；先按 §2.1 配置再 dispatch。**不会**静默跳过。
- `workflow_dispatch requires tag like vX.Y.Z` / `requested tag ... does not match pyproject version`：输入修正后重跑。
- `dispatch tag ... does not match built version`：tag 与版本不一致，修正后重跑。

### 2.3 常规发布（无需手动）

- `push main` 且镜像内容载体变更时自动构建；有 Docker Hub 凭据时打 `:main`/`:latest`，无凭据时仅构建测试并 notice 跳过推送（不影响普通 main 开发）。
- `release: published` 事件触发时打 `:<release tag>` 与 `:<semver>`；若 secrets 缺失会在构建前 fail-fast，避免“发布成功但镜像静默缺失”。

## 3. post-release smoke 实跑（`gitee-release.yml`）

入口（`main` 上包含 `GH_REPO` 修复与 tag-preserving 发布逻辑）：

```bash
gh workflow run gitee-release.yml --ref main -f tag=vX.Y.Z
```

仅验证 smoke（不重建、不发布，直接对已有 GitHub Release 资产运行 `Smoke test from GitHub Release`；macOS runner 容量受限时可先做此验证，正常发布仍需全量 run）：

```bash
gh workflow run gitee-release.yml --ref main -f tag=vX.Y.Z -f smoke_only=true
```

预期：
- build-python、4 个 platform、4 个 installer、3 个 wheel smoke 全部成功；
- `Publish to GitHub Release (intermediate)`：**已存在 Release 时**用 `gh release upload --clobber` 原地替换资产；**不存在时**用 `gh release create --verify-tag`（绝不创建/移动 tag）；
- `Smoke test from GitHub Release`：无 checkout 通过 `GH_REPO` 解析仓库，下载 wheel + `SHA256SUMS` 校验、干净安装并验证 Rust 扩展与 CLI 版本；应输出 `=== Post-release smoke test PASSED ===`；
- 完成后核对 tag 对象未变化：`git ls-remote github refs/tags/vX.Y.Z 'refs/tags/vX.Y.Z^{}'`。

错误路径：
- 旧 run 重跑仍使用旧 workflow 定义 → 必须重新 dispatch，不要只重跑旧 run；
- smoke 失败先看 `GH_REPO`/`gh release view` 输出；API 传播延迟由 6 次重试覆盖；
- `ERROR: Could not find wheels in release assets`：检查 smoke 的 wheel 匹配正则是否匹配真实文件名（Linux 平台名在 arch 之前，如 `manylinux_2_34_x86_64.whl`）；macOS 文件名也含 `x86_64`，不要误选；
- macOS runner 长时间排队后被取消（`The job was not acquired by Runner of type hosted...`）：这是 GitHub hosted 容量问题；可稍后 `gh run rerun <run-id> --failed` 重试，或先用 `smoke_only=true` 验证 smoke；
- 若发布步骤报 `release not found` 或 create 失败，检查 tag 是否存在、token `contents: write` 权限与 Release 状态。

## 4. Gitee 侧核验与启用

### 4.1 只读核验

- tag/main 同步：`git ls-remote origin refs/heads/main refs/tags/vX.Y.Z 'refs/tags/vX.Y.Z^{}'`。
- Release 是否存在：带 token 调 Gitee API `GET /api/v5/repos/ontoweb/intellect-agent/releases` 与 `.../releases/tags/vX.Y.Z`；有 token 可用 `~/.config/gitee/token`（仅本地内存读取，勿输出/提交）。
- Gitee Go 状态（Bearer token）：
  `GET https://go-api.gitee.com/ontoweb/intellect-agent/gitee-go/ipipe/rest/v1/billing/gitee-go-service/status`
  → `data.giteeGoStatus`；`not_open` 表示服务未开通，仓库内 `.gitee/workflows/*.yml` 不会产生构建。
- 流水线列表/历史：
  `GET .../gitee-go/ipipe/rest/v5/pipelines?ref=vX.Y.Z`
  `GET .../gitee-go/ipipe/rest/v5/pipelines/builds/history?fileName=<pipeline>.yml&ref=vX.Y.Z&current=1&pageSize=5`
  正常应有 `release-linux.yml` / `release-sync.yml` 及对应构建历史；若只看到 `branch-pipeline.yml`/`master-pipeline.yml`/`pr-pipeline.yml` 且历史为空，说明 Gitee Go 未开通或自定义流水线未启用。

### 4.2 开通与配置（需维护者网页操作）

1. 打开 `https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path` 开通 Gitee Go（当前状态 `not_open`）。
2. 在 Gitee 仓库配置流水线 secrets（见 `.gitee/workflows/release-sync.yml` 头部）：
   - `GITHUB_PAT`：只读访问 GitHub 仓库；
   - `RELEASE_TOKEN`：创建 Gitee Release 并上传资产。
3. 确认 `release-linux.yml`（Linux 构建）与 `release-sync.yml`（macOS/Windows wheel 从 GitHub Release 同步）已启用。
4. 触发目标 tag 的流水线（tag push 触发；或在 Gitee Go 页面手动运行对应流水线）。
5. 验收：Gitee API `releases/tags/vX.Y.Z` 非 `null`，release assets 包含 Linux 包与 macOS/Windows wheel；页面显示版本号与下载项。

当前已知阻塞：Gitee Go 状态为 `not_open`，仅默认模板 pipeline；Gitee Release 列表为空、`vX.Y.Z` 与 `v0.7.4` 均为 `null`；因此 **Gitee Release 尚未创建**，不是单纯 API 限流。需要维护者先完成 §4.2。

## 5. GitHub App 凭据配置（避免 final tag 下游不触发）

原因：`release-gate` Promote 若用 `GITHUB_TOKEN` 推送 final tag/stable，GitHub 抑制后续 workflow 触发（`gitee-release.yml`、`docker-publish.yml` 等不会自动跑）。

配置：

```bash
gh secret set APP_ID --body '<GitHub App ID>'
gh secret set APP_PRIVATE_KEY < '<app-private-key.pem 路径>'
```

要求：App 对仓库具备 Contents 读写（推送 tag/stable 与触发下游）；装好 App 后，Promote 会自动生成 App token（`actions/create-github-app-token`）。验收：`gh secret list` 出现 `APP_ID`、`APP_PRIVATE_KEY`；下一次 rc 晋级日志显示 `configured=true`，且 final tag push 自动触发 `gitee-release.yml`/`docker-publish.yml`。

兜底（未配置 App 时）：手动 dispatch `gitee-release.yml`（§3）与 `docker-publish.yml`（§2）；二者均不依赖 App token。

## 6. Docker Hub 凭据配置

见 §2.1；另请在仓库/组织 secrets 中保持值不要打印到日志。验证：
- `gh secret list` 含 `DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`；
- 下一次 `push main` 的 Docker workflow 日志不再出现 `credentials are not configured`，且 `:main`/`:latest` 被推送。

## 7. 晋级后 updater fixture 自动刷新

- `release-gate.yml` Promote 在推送 final tag/stable 后自动运行 `python3 scripts/audit_updater_surface.py --write`，只提交 `tests/fixtures/updater_surface.json` 到 main（3 次 push 重试；App 未配置时输出 notice；失败会 fail 该步骤）。
- 若自动步骤失败或手工创建 tag：在 main 上运行 `python3 scripts/audit_updater_surface.py --write`，检查只有 fixture 变化，提交并推送；`Tests` 会在下一次运行中验证。
- `Tests` 的 `test` job checkout 已显式 `fetch-tags: true`，支持窗口测试会断言窗口非空且包含最近 `min_tags` 个 tag；无 tag 会直接失败并提示。

## 8. 常见问题

- **为什么 `Docker Build and Publish` 显示成功但 Docker Hub 没有新 tag？** 因为缺 Docker Hub secrets 时旧逻辑静默跳过推送；先配置 secrets，再 dispatch（新逻辑对 release/dispatch 缺凭据会 fail-fast）。
- **为什么 `git release`/Gitee 页面显示暂无？** 先看 Gitee Go 状态是否 `not_open`，再看 pipeline 是否启用及 secrets 是否配置；tag 同步不等于 Gitee Release 已创建。
- **重跑 `gitee-release.yml` 会不会移动已发布 tag？** 当前 workflow 已改为原地更新资产 / `--verify-tag`；仍建议重跑前后核对 tag 对象。
- **`v0.7.x` 版本字面量为什么不出现在本手册？** 版本载体 discovery 会扫描 `docs/`；手册使用 `vX.Y.Z` 占位，具体版本以 `pyproject.toml`/tag 为准。

## 9. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-30 | 初版：发布收尾六面判定、Docker 手动补发、gitee-release smoke 实跑、Gitee Go 核验/开通、GitHub App/Docker Hub secrets 配置、fixture 自动刷新说明 |
| 2026-12-30 | 评审/实跑补充：gitee-release 改为 tag-preserving 发布；新增 `smoke_only` 快速验证；修复 smoke Linux Rust wheel 正则；补充 macOS runner 容量与 wheel 匹配排障 |

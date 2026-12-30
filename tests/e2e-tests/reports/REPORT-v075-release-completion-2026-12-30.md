# REPORT-v075-release-completion-2026-12-30

> 模块：v075-release-completion（发布收尾：Docker 镜像补发、post-release smoke 实跑、Gitee 产物核验、GitHub App/Docker Hub 凭据、updater fixture 自动刷新）
> 日期：2026-12-30
> 基线：`main` = `030290a`；目标发布 `v0.7.5`（tag `15aadac` → `a9c7355`）
> 手册：[v075-release-completion-manual.md](/Users/simon/workspace/intellect-agent/docs/v075-release-completion-manual.md)
> 调研：[v075-release-completion-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion-research.md)
> 大纲：[v075-release-completion.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion.md)
> Spec：[v075-release-completion-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/v075-release-completion-spec.md)
> 记忆：[v075-release-completion-memory.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion-memory.md)
> 证据：[results/v075-release-completion](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion)

## 1. 结论摘要

| # | 项 | 结论 | 状态 |
|---|---|---|---|
| 4 | Docker 镜像 `v0.7.5` 未发布 | **代码/工作流/文档已就绪；实际镜像发布被 Docker Hub secrets 缺失阻塞**（本机与 GitHub 均无 `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN`；Docker Hub 仍无 `v0.7.5`）。新增 `workflow_dispatch(tag)` 手动补发入口、凭据 fail-fast、tag/版本校验与静态回归；维护者配置 secrets 后一条命令即可补发。 | **阻塞**（R6-1） |
| 5 | post-release smoke 修复未实跑 | 真实 smoke job **已通过**：smoke-only run `52779377201` success（`GH_REPO` + Rust wheel 正则修复）。全量 build/publish 因 GitHub hosted macOS arm64 runner 容量在 3 次尝试中均被取消（R6-4）。同时修复了 publish 步骤可能删除/移动正式 tag 的隐患（`030290a`）。 | **smoke 验证完成；全量重建受 runner 容量限制** |
| 6 | Gitee Release 产物未核验 | **已核验：Gitee Release 确实不存在**（API releases `[]`、v0.7.5/v0.7.4 均为 `null`；页面“暂无数据”）。根因：**Gitee Go 服务 `not_open`**，仓库仅有默认 branch/master/pr 模板 pipeline，没有 release-linux/release-sync，构建历史为空。tag/main 已同步。需维护者网页开通 Gitee Go 并配置 `GITHUB_PAT`/`RELEASE_TOKEN`。 | **核验完成；发布阻塞**（R6-3） |
| 7 | GitHub App 凭据 | 无 `APP_ID`/`APP_PRIVATE_KEY`，无法配置；`gitee-release` 与新增的 Docker `workflow_dispatch` 已提供手动兜底；手册给出 `gh secret set` 命令与验证方式。 | **阻塞**（R6-2） |
| 8 | Docker Hub 凭据 | 无 `DOCKERHUB_*`；本地 Docker keychain 也无 Docker Hub 凭据（仅 Aliyun/WUST）；未使用不相关凭据。Docker workflow 对 release/dispatch 缺凭据改为 fail-fast（main push 保持跳过+notice）。 | **阻塞**（R6-1） |
| 9 | 晋级后自动刷新 updater fixture | 已在前批 `20487e7` 完成（release-gate Promote 自动 `audit_updater_surface.py --write` + 提交 + 静态测试 + 临时仓库模拟）；本批复核确认。 | **已完成** |

- **代码修复提交**：`030290a`（`gitee-release` tag-preserving 发布 + Docker `workflow_dispatch`/fail-fast/版本校验 + 静态回归）；`037f166`（`gitee-release` smoke-only 验证模式）；`c88957e`（post-release smoke Linux Rust wheel 匹配正则修复 + 回归）；`a972954`（九步文档/报告/证据）。
- **执行运行时**：3 次全量 `gitee-release` 尝试（macOS runner 容量取消）+ smoke-only 验证 run `52779377201`（成功）。
- **未执行/阻塞**：Docker 实际镜像推送（缺 secrets）、GitHub App secrets 配置、Gitee Go 开通与 Gitee Release 创建（需网页/维护者）。
- **安全/完整性**：`v0.7.5` tag 对象、指向提交、`stable`、GitHub Release 均未被破坏（结果见 §4）。

## 2. 本轮发现与修复

### 2.1 高优先级发现：gitee-release 重跑可能移动正式 tag（已修）

- **原实现**：`publish-github-release` 先 `gh release delete "$TAG" --cleanup-tag --yes 2>/dev/null || true`，再 `gh release create "$TAG" ...`。
- **风险**：当 main 已前进后重新 dispatch，若 tag 删除成功，`gh release create` 会在默认分支当前 HEAD 重新创建 `v0.7.5`，导致已发布 tag 指向漂移、与 `stable`/已发布产物不一致；静默 `|| true` 还掩盖了删除失败。
- **修复（`030290a`）**：
  - Release 已存在 → `gh release upload "$TAG" dist/combined/* --clobber` 原地更新资产；
  - Release 不存在 → `gh release create ... --verify-tag`（只接受已存在的 tag，绝不创建/移动 tag）；
  - 移除 `gh release delete` / `--cleanup-tag`。
- **回归**：`tests/scripts/test_release_gate.py::test_gitee_release_publish_updates_in_place_without_moving_tag`。
- **取舍**：已有 Release 的标题/notes/创建时间不再随重跑刷新；换取 tag/Release 指向不可被重跑改变。

### 2.2 Docker 手动补发入口（第 4/8 项，`030290a`）

- 新增 `workflow_dispatch.inputs.tag`（必填，`vX.Y.Z`）。
- 两个 build job 开始处统一校验：
  - dispatch tag 格式（`^v\d+\.\d+\.\d+$`）；
  - Docker Hub 凭据：`release`/`workflow_dispatch` 缺失 → **fail-fast**；`push main` 缺失 → 保持 notice+跳过（不影响普通开发构建）；
  - 输出 `should_push`，统一控制 Docker Hub 登录、按 digest 推送、digest artifact 上传。
- checkout 使用 `inputs.tag || github.sha`；`Read project version` 输出 `git_sha` 并校验 `v${VERSION} == DISPATCH_TAG`；build-args/OCI revision 改用真实检出 SHA。
- merge job 支持 `workflow_dispatch`：仅打 `:<release tag>` 与 `:<semver>`，不移动 `:main`/`:latest`；再次校验 tag 与版本一致。
- 回归：`tests/docker/test_dockerfile_context.py::test_docker_workflow_supports_manual_release_backfill`。

### 2.3 Gitee 状态根因（第 6 项）

- 此前只看到 Gitee API 403/404 与页面“暂无”，无法定论；本轮使用本机只读 Gitee token（`~/.config/gitee/token`，仅在内存中使用，未打印/未落盘）核实：
  - `GET /api/v5/repos/ontoweb/intellect-agent/releases` → `200 []`；`releases/tags/v0.7.5` 与 `v0.7.4` → 均 `null`；
  - Gitee Go 服务状态 → `{"giteeGoStatus":"not_open"}`；
  - Gitee Go pipeline 列表（ref `main`/`v0.7.5`）仅 `branch-pipeline.yml`/`master-pipeline.yml`/`pr-pipeline.yml` 默认模板，无 `release-linux.yml`/`release-sync.yml`；
  - 上述流水线 build history 对 `v0.7.5` 均为空（`total=0`）；
  - `ontoweb/intellect-agent` 对 token 账号权限 `admin=true`、仓库 public。
- 结论：Gitee Release 未创建的直接原因是 **Gitee Go 未开通**（并非仅限流或页面登录）；开通入口 `https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path`（gitee-cli 源码说明无 API 自动开通）。需同时配置 Gitee 仓库 secrets：`RELEASE_TOKEN`（release-linux 需要）、`GITHUB_PAT` + `RELEASE_TOKEN`（release-sync 需要）。

### 2.4 凭据盘点（第 7/8 项）

- GitHub repo secrets：仅 `GPG_KEY_ID`、`GPG_PRIVATE_KEY`；无 `APP_ID`、`APP_PRIVATE_KEY`、`DOCKERHUB_USERNAME`、`DOCKERHUB_TOKEN`。
- `gh` 账号 `simongu` 对仓库 `admin=true`（有管理权限，但无 App/Docker Hub 凭据值可配置）。
- 本机 Docker：Docker 29.10.2（OrbStack）；`~/.docker/config.json` `credsStore=osxkeychain`；keychain 仅 `crpi-...aliyuncs.com` 与 `hub.wust.edu.cn`，无 Docker Hub；进程环境无相关变量。
- 处理原则：不编造 secrets、不使用不相关仓库凭据、不将本地凭据上传；仅提供配置命令与 fail-fast/手动入口。

### 2.5 updater fixture 自动刷新（第 9 项）

- 复核 `release-gate.yml` Promote 步骤已包含 `audit_updater_surface.py --write`、`tests/fixtures/updater_surface.json`、`git push origin HEAD:main`；`tests/scripts/test_release_gate.py` 静态测试通过（32 tests）；前批临时仓库模拟 `v9.9.9` 成功且幂等。无需新改动。

### 2.6 实跑暴露的 post-release smoke 缺陷（`c88957e`）

- `GH_REPO` 修复经 smoke-only 实跑确认有效：smoke job 成功列出 40 个 Release assets（修复前为 `not a git repository`）。
- 随后暴露**第二个缺陷**：`smoke-test-release` 的 Linux Rust wheel 正则写为 `intellect_community_core-.*(x86_64|amd64).*(linux|manylinux)`，要求 arch 出现在 linux 之前；真实文件名是 `...-manylinux_2_34_x86_64.whl`（platform 在前），导致 `ERROR: Could not find wheels in release assets`。修复为正则 `(manylinux|linux).*(x86_64|amd64).*\.whl`（并排除 macOS universal wheel，后者文件名也含 `x86_64`），新增回归测试 `test_gitee_release_smoke_asset_patterns_match_published_names`；第二次 smoke-only run `52779377201` 通过。
- smoke-only 模式（`037f166`）新增 `workflow_dispatch.inputs.smoke_only`：跳过 build/publish，仅对已有 Release 资产运行 smoke；用于 macOS runner 容量受限时验证 smoke，正常发布仍走全量模式。

## 3. 本地/静态验证

- **测试**：`tests/docker/test_dockerfile_context.py` 11 passed；`tests/scripts/test_release_gate.py` 32 passed；`tests/ci/test_updater_surface.py` 7 passed；`tests/scripts/test_version_carriers.py` 15 passed；合计 **65 passed**。证据 [review-docker-workflow-tests.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/review-docker-workflow-tests.log)。
- **Docker 凭据/版本 guard 本地模拟**（逐分支运行提取脚本）：
  - dispatch 无凭据 → exit 1，`Docker Hub credentials ... are required for workflow_dispatch image publication.`；
  - dispatch 非法 tag → exit 1，`workflow_dispatch requires tag like vX.Y.Z`；
  - release 无凭据 → exit 1；push main 无凭据 → exit 0 + notice（`available=false`）；
  - dispatch 有（假）凭据 → exit 0 + `available=true; should_push=true`；PR → exit 0 + `should_push=false`；
  - 版本校验：`DISPATCH_TAG=v0.7.5` → 输出 `version/rust_version/git_sha`；`v9.9.9` → exit 1 版本不匹配。
  - 证据 [review-docker-credential-step.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/review-docker-credential-step.log)。
- **Docker merge tag 逻辑模拟**（stub docker）：release → `:v0.7.5` + `:0.7.5`；dispatch → `:v0.7.5` + `:0.7.5`；push main → `:main` + `:latest`。证据 [review-docker-merge-logic.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/review-docker-merge-logic.log)。
- **workflow 静态校验**：4 个 workflow YAML 解析通过；docker-publish/gitee-release 共 22 个 run block `bash -n` 0 错误；`gh workflow view docker-publish.yml` 已显示 `workflow_dispatch` + `tag` 输入与凭据 fail-fast 脚本；`git diff --check` OK。证据 [post-workflow-validation.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/post-workflow-validation.log)。
- **版本载体/文档**：`docs/v075-release-completion-manual.md` 不含当前版本字面量，`discover_unknown_carriers` 无新增；手册链接/大纲链接校验见 [post-doc-validation.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/post-doc-validation.log)。

## 4. 远端执行结果

### 4.1 第 5 项：`gitee-release.yml` 重新 dispatch

- **全量构建尝试（3 次，均因 GitHub hosted macOS arm64 runner 容量被取消）**：
  - 尝试 1：[52769779161](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52769779161) — Python/Linux/Windows 成功，`Platform darwin-universal2` 排队 15m 后被取消（annotation：`The job was not acquired by Runner of type hosted even after multiple attempts`），下游 installers/publish/smoke skipped；证据 `post-dispatch-attempt1.log`。
  - 尝试 2：[52772950036](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52772950036) — 同样在 macOS 排队后被取消，Linux/Windows 成功；证据 `post-dispatch-attempt2.log`。
  - 尝试 3：`gh run rerun 52772950036 --failed` — 复用已完成 Linux/Windows 产物，仅重试 `Platform darwin-universal2` 及下游；darwin 再次被取消，仍未到达 publish。
  - 三次尝试期间 tag 始终 `15aadac` → `a9c7355`，Release 仍 40 assets，未被触碰。
- **smoke-only 验证模式（`037f166` 新增）**：为在 macOS 容量受限时仍能真实验证 smoke，新增 `workflow_dispatch.inputs.smoke_only`（跳过构建/发布，仅对已有 GitHub Release 资产运行 `Smoke test from GitHub Release`）。
  - 首次 smoke-only run [52778752720](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52778752720)：资产列表通过（`GH_REPO` 修复生效），但暴露第二个真实缺陷——Rust wheel grep 正则要求 arch 在 linux 之前，无法匹配 `...-manylinux_2_34_x86_64.whl`，报 `ERROR: Could not find wheels in release assets`。证据 `post-smoke-only-attempt1.log`。
  - 修复 `c88957e`：正则改为 `(manylinux|linux).*(x86_64|amd64).*\.whl`（并排除 macOS universal wheel）；补正则回归测试。
  - 重跑 smoke-only [52779377201](https://github.com/ontoweb-cn/intellect-agent/actions/runs/52779377201)：`completed/success`（33s），`Smoke test from GitHub Release` success；日志确认 `GH_REPO: ontoweb-cn/intellect-agent`、资产列表含 40 项、下载 `intellect_community_core-0.7.5-cp312-cp312-manylinux_2_34_x86_64.whl`、两个 wheel 校验 `OK`、`Rust extension: OK`、`intellect-agent version: 0.7.5`、`=== Post-release smoke test PASSED ===`。证据 `post-smoke-only-success.log`。
- **Dispatch 后 tag 核对**：`15aadac5a3327ff589be4a3375e55089c303a24c` → `a9c735526d38f45173aabf85e2498a62ffba83f1`（未变）。
- **GitHub Release 核对**：`v0.7.5` / `Intellect Agent v0.7.5`，`draft=false`、`prerelease=false`、`assets=40`、`published=2026-12-30T06:28:34Z`。
- **本地 GH_REPO 等价验证**：非 git 目录无 `GH_REPO` 报 `not a git repository`；带 `GH_REPO` 列出 40 assets；证据 `post-local-gh-repo-check.log`。
- **结论**：smoke 修复（`GH_REPO` + Rust wheel 正则）已在真实 GitHub Actions smoke job 上通过；全量 build/publish 路径因 macOS runner 容量 3 次取消未在本次实跑中走完（R6-4），publish 的原地更新逻辑目前由静态回归覆盖。

### 4.2 main 门禁（各代码提交）

- `030290a`：Tests `52769744605` **success**（6m25s，6 shards + 辅助 jobs）；Lint `52769744456` **success**（48s）；Rust CI 未触发（未改 `rust-core/**`）。
- `030290a` `Docker Build and Publish`（main push）`52769744411` **success**（5m53s）：`build-amd64`/`build-arm64` success、`merge` skipped；build 日志出现 `Docker Hub credentials are not configured; image push steps will be skipped.`，证明新 workflow 在缺凭据时仍能构建/测试并跳过推送，且未静默失败。证据 `post-docker-main-notice.log`、`post-ci-runs.log`。
- `037f166`（smoke-only 模式）：Lint `52778705608` success；Tests `52778705593` 被后续提交 `c88957e` 并发取消（superseded）；Security Scan success。
- `c88957e`（smoke 正则修复，最终代码提交）：Lint `52779353679` success（37s）；Security Scan `52779353861` success（58s）；Tests `52779353757` **success**（7m55s，6 shards + 辅助 jobs；run `52779353757`）；Nix/CodeQL 非门禁按触发规则运行。
- `a972954`（文档/报告/证据提交）：Tests `52781380689` **success**（7m50s，6 shards + 辅助 jobs）；Lint `52781380587` **success**（35s）；Security Scan `52781380592` success。
- `030290a` 的 `Security Scan` run `52769744407` 失败原因为 GitHub SARIF 上传 API rate limit（`API rate limit exceeded for installation`），与代码改动无关；后续 `c88957e` 已成功。
- 其余非门禁 workflow（Nix/CodeQL 等）按各自触发规则运行，不作为本轮 DoD。

### 4.3 第 6 项：Gitee 最终状态

- Gitee `main` 与代码提交同步（`c88957e`；最终收尾 md 提交后同步提交哈希见最终状态快照）；`v0.7.5` tag 对象 `15aadac` → `a9c7355`；详见 `baseline-git-refs.log` 与最终快照。
- Gitee Release 仍不存在（releases API `[]`、tag v0.7.5 `null`）；Gitee Go `not_open`；需按手册 §4.2 由维护者开通并配置 secrets。

### 4.4 第 4/7/8 项：实际发布状态

- Docker Hub 仍无 `v0.7.5`/`0.7.5`（基线：仅有 0.1.1 系列/latest；`v0.7.5` 404）；`DOCKERHUB_*`/`APP_*` secrets 仍缺失。待维护者配置后执行：
  - `gh secret set DOCKERHUB_USERNAME ...; gh secret set DOCKERHUB_TOKEN ...; gh workflow run docker-publish.yml --ref main -f tag=v0.7.5`
  - `gh secret set APP_ID ...; gh secret set APP_PRIVATE_KEY < key.pem`
- 本轮已交付可运行的手动入口、明确错误提示、文档与回归；实际推送/触发未伪造。

## 5. 受限注记（R6）

| 编号 | 现状/限制 | 后续 |
|---|---|---|
| R6-1 | 第 4/8 项：GitHub repo secrets、本机环境、Docker keychain 均无 Docker Hub 凭据；未执行真实镜像补发，未触发无意义的失败 Docker run；Docker Hub `v0.7.5` 仍 404 | 维护者配置 `DOCKERHUB_USERNAME/TOKEN` 后按手册 §2 执行；补齐后需回填镜像验收 |
| R6-2 | 第 7 项：无 `APP_ID`/`APP_PRIVATE_KEY`，未配置 App；当前靠手动 dispatch 兜底 | 维护者配置 App secrets；下一次 rc 晋级验证自动触发 |
| R6-3 | 第 6 项：Gitee Release 不存在；根因 Gitee Go `not_open`，开通/配置需网页登录或维护者操作；本轮仅只读核验，不自动开通 | 按手册 §4.2 开通并配置 `GITHUB_PAT`/`RELEASE_TOKEN`，触发流水线后验收 |
| R6-4 | 第 5 项：全量 `gitee-release` 3 次尝试（`52769779161`、`52772950036`、后者 `rerun --failed`）均在 `Platform darwin-universal2` 因 GitHub hosted macOS arm64 runner 容量被取消（`The job was not acquired by Runner of type hosted...`），未走完 build→publish；smoke 通过 `smoke_only=true` 的 run `52779377201` 验证；publish 原地更新逻辑仅由静态测试覆盖，待下一次全量/正常发布实跑验证 | 后续在 macOS runner 容量可用时重跑全量，验证发布步骤 |
| R6-5 | 无浏览器 UI 证据；采用真实 CLI/API/GitHub Actions run 记录 | 已满足目标系统断言 |
| R6-6 | Gitee token 仅在内存读取用于只读 API；日志不含 token；Docker keychain 仅列服务器名 | 保持 |
| R6-7 | `030290a` 的 `Security Scan`（run 52769744407）因 GitHub installation API rate limit 失败，与改动无关；`c88957e` 上 Security Scan `52779353861` 已 success | 非门禁；限流恢复后已通过 |
| R6-8 | 本轮未重跑完整测试套件；采用 65 项定向测试 + 远端 Tests 全量 | 远端覆盖全量；结论以 run 结果为准 |
| R6-9 | 证据日志由新 `.gitignore` 例外跟踪；本批日志未含本地绝对路径/token（提交前检查） | README 说明 |

## 6. 给维护者的后续操作（最短路径）

1. **Docker 镜像**：配置 `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` → `gh workflow run docker-publish.yml --ref main -f tag=v0.7.5` → 核验 Docker Hub `v0.7.5`/`0.7.5` 与多架构 manifest。
   - 快速复验 smoke：`gh workflow run gitee-release.yml --ref main -f tag=v0.7.5 -f smoke_only=true`（不重建）。
2. **Gitee Release**：打开 `https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path` 开通 Gitee Go → 配置 Gitee 仓库 secrets `GITHUB_PAT`、`RELEASE_TOKEN` → 确认 `release-linux.yml`/`release-sync.yml` 启用 → 对 `v0.7.5` 运行 → 核验 Gitee release API 与 assets。
3. **GitHub App**：配置 `APP_ID`/`APP_PRIVATE_KEY`；下一次 rc 晋级验证 final tag 自动触发下游。
4. **可选**：若暂不配置 App，继续用手动 dispatch（gitee-release/docker-publish 均已支持）。

## 7. 九步闭环声明与三方一致

- 步骤 1 调研（研究笔记）、步骤 2 手册、步骤 3 双向检视（大纲 §2）、步骤 4 大纲/用例、步骤 5 基线与缺陷/阻塞清单、Spec 批准门（用户预先授权）、步骤 6 修复 `030290a`、步骤 7 审查/构建/推送/dispatch、步骤 8 回归（本地 63 tests + 远端 run）、步骤 9 本报告/记忆/归档。
- 三方一致：手册 §2/§3/§4/§5/§7 ↔ 用例 A/B/C/D ↔ 本报告 §4 实测结果与阻塞注记。
- 未执行项全部以 R6 明确标注，无伪造通过；未触碰 `v0.7.5` tag/Release/stable 的预期指向。
- 最终干净状态快照：[post-D4-final-git-state.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/v075-release-completion/post-D4-final-git-state.md)（`a972954` 时点；快照后的 md-only 收尾提交不改变代码树）。

## 8. 评审限制

- Gitee 侧 Gitee Go 运行日志无法查看（服务未开通）；结论基于 Gitee API/Gitee Go API 状态与 history 均为空。
- Docker 实际推送未验证（无凭据）；仅静态测试、脚本逐分支模拟与 YAML/语法校验。
- 真实 rc 晋级验证 fixture 自动刷新仍待下一次发布。

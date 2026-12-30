# v075-release-completion Spec（发布收尾范围、阻塞项与修复方案）

> 日期：2026-12-30
> 基线：`main` = `030290a`（含 workflow 修复）；目标发布 `v0.7.5`（tag `15aadac` → `a9c7355`）
> 调研：[v075-release-completion-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion-research.md)
> 手册：[v075-release-completion-manual.md](/Users/simon/workspace/intellect-agent/docs/v075-release-completion-manual.md)
> 大纲：[v075-release-completion.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/v075-release-completion.md)
> 报告：[REPORT-v075-release-completion-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-v075-release-completion-2026-12-30.md)

## 1. 背景与批准门

用户指令：「调用九步交付技能，继续处理：二、发布产物 / 验证未完成（4 Docker 镜像、5 post-release smoke、6 Gitee 产物核验）；三、基础设施 / 流程改进（7 GitHub App 凭据、8 Docker Hub 凭据、9 晋级后自动刷新 updater fixture）」。

本 spec 为步骤 5→6 的批准门产物。用户已预先授权继续处理；以下范围、阻塞项与取舍已列明。**任何需要秘密值或第三方网页开户的操作（配置 secrets、开通 Gitee Go）在无值/无登录态时不伪造、不擅自执行**，以阻塞项 + 精确操作手册交付。

## 2. 现状/缺陷清单（步骤 5 实测）

| 编号 | 项 | 实测现状 | 证据 |
|---|---|---|---|
| B-1 | Docker Hub secrets 缺失（第 4/8 项） | `gh secret list` 仅 `GPG_KEY_ID`、`GPG_PRIVATE_KEY`；无 `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN`；本地 Docker keychain 仅 Aliyun/hub.wust.edu.cn；Docker Hub 无目标版本（`v0.7.5` 404） | `baseline-docker-secrets-release.log`、`baseline-credentials.log` |
| B-2 | GitHub App 凭据缺失（第 7 项） | 无 `APP_ID`/`APP_PRIVATE_KEY`；无环境变量/密钥文件；当前 gh token 有 repo admin 权限但无 App 凭据值 | 同上 |
| B-3 | Gitee Release 未创建 + Gitee Go 未开通（第 6 项） | Gitee API releases `[]`、v0.7.5/v0.7.4 `null`；页面 `暂无数据`；Gitee Go 状态 `not_open`；仅有默认 branch/master/pr 模板 pipeline，无 release-linux/release-sync；构建历史为空 | `baseline-gitee-api.log`、`baseline-gitee-go-pipelines.log` |
| D-01 | `gitee-release.yml` 重跑会删除/重建 Release 与 tag，存在移动正式 tag 风险 | `gh release delete --cleanup-tag` + `gh release create`（无 `--verify-tag`）；main 已前进时可能将 `v0.7.5` 移到当前 main | 源码历史 + 评审发现 |
| D-02 | `docker-publish.yml` 无手动补发；缺凭据静默跳过；dispatch 场景缺 ref/sha/tag 处理 | 原只有 push/release 触发与 main/latest 或 release 标签；push 条件不含 dispatch；build-arg 用 `github.sha` | 源码历史 |
| P-01 | 第 5 项 smoke 尚未在新 workflow 上实跑 | 旧 run `52691003642` 失败于 smoke；修复 `3095fc0` 已推但旧 run 定义不会更新 | run 记录 |
| P-02 | 第 9 项 fixture 自动刷新 | 已在 `20487e7` 实现并有静态测试/模拟；需复核 | 前批报告 |

## 3. 修复方案与取舍

### 3.1 已落地（提交 `030290a`，已推送双远端）

1. **Gitee Release 发布标签安全（D-01/P-01）**：`gitee-release.yml` `publish-github-release`：
   - 已存在 Release → `gh release upload "$TAG" dist/combined/* --clobber`（原地替换资产，不删除 release/tag）；
   - 不存在 → `gh release create ... --verify-tag`（只对已存在 tag 创建 release，绝不隐式创建/移动 tag）；
   - 删除 `gh release delete --cleanup-tag`。
   - 静态回归：`test_gitee_release_publish_updates_in_place_without_moving_tag`。
   - 取舍：不再刷新已存在 Release 的标题/notes/时间；换来 tag/Release 指向不可被重跑改变。首次发布行为保持不变（`--verify-tag` 要求 tag 由发布门创建）。
2. **Docker 手动补发（D-02/B-1）**：`docker-publish.yml`：
   - `workflow_dispatch.inputs.tag`（必填 `vX.Y.Z`）；两 build job 先校验格式与 Docker Hub 凭据，`release`/`workflow_dispatch` 缺凭据 fail-fast，`push main` 保持 notice+跳过；
   - `should_push` 输出统一控制登录/推送/digest artifact；checkout 使用 `inputs.tag || github.sha`；
   - `Read project version` 输出 `git_sha` 并校验 `v${VERSION} == DISPATCH_TAG`；build-arg/OCI revision 使用 `git_sha`；
   - merge 支持 dispatch：仅打 `:<tag>` 与 `:<semver>`，不移动 `:main`/`:latest`；再次校验版本一致；
   - 静态回归：`tests/docker/test_dockerfile_context.py` 新增 backfill 测试。
3. **测试/文档**：本 spec/调研/手册/大纲/用例；Docker Hub/App/Gitee Go 配置与排障步骤；阻塞记录。

### 3.2 本批执行（验证第 5 项）

- 重新 dispatch `gitee-release.yml --ref main -f tag=v0.7.5` → run `52769779161`（等待全 job）。
- dispatch 前后核对 `v0.7.5` tag 对象 `15aadac` → `a9c7355`、Release 非 draft/pre、资产完整、smoke 日志 `Post-release smoke test PASSED`。
- 任何 smoke 失败：读取日志定位，必要时在 main 修复后再次 dispatch（不重跑旧 run 定义以图绕过）。

### 3.3 阻塞项与不做什么

- **不配置 secrets**：无 `APP_ID`/`APP_PRIVATE_KEY`/`DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` 值；不得编造，也不得将本地其他仓库凭据（Aliyun/WUST）挪用于 Docker Hub。提供 `gh secret set` 命令与验收口径（手册 §5/§6），配置后直接 `gh workflow run docker-publish.yml --ref main -f tag=v0.7.5` 即可补发。
- **不自动开通 Gitee Go**：服务状态 `not_open`；开通需维护者网页登录/授权（`https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path`），并配置 `GITHUB_PAT`/`RELEASE_TOKEN`。本轮只核验与文档化。
- **不触发无凭据的 Docker dispatch 成功路径**：缺少 secrets 时会按设计 fail-fast；仅做静态/本地脚本验证，不制造失败 CI run。
- **不改 `v0.7.5` tag/Release/stable 指向**；不改 `deny.toml`/版本载体；不动无关历史遗迹。

## 4. 验收矩阵

| 验收项 | 用例 | 通过条件 | 状态 |
|---|---|---|---|
| Docker 工作流可手动补发且安全校验完整 | A2 | 静态测试 docker 11 + release_gate 30 passed；YAML/bash 校验通过；凭据 step 本地模拟符合预期 | 本批 |
| Docker Hub 镜像 v0.7.5 发布 | A4 | Docker Hub 存在 `:v0.7.5` 与 `:0.7.5` 多架构 manifest | **阻塞 B-1** |
| post-release smoke 新定义实跑 | B1–B4 | run `52769779161` 全 job success；smoke PASSED；release assets 正常；tag 不变 | 本批 |
| Gitee Release 核验 | C1–C3 | tag/main 同步；release API 为空；Gitee Go `not_open` + pipeline/历史证据 | 本批 |
| Gitee Release 创建 | C4 | Gitee release 与 assets 存在 | **阻塞 B-3** |
| GitHub App 配置 | D1/D2 | secrets 存在且 Promote 日志 configured=true | **阻塞 B-2** |
| Docker Hub secrets 配置 | D1 | `gh secret list` 含两项 | **阻塞 B-1** |
| fixture 自动刷新 | D3 | Promote 步骤 + 静态测试 + 前批模拟 | 已复核 |
| 最终状态/门禁 | D4 | 仓库 clean、双远端一致、门禁 green、tag 未变 | 本批 |

## 5. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 重新 dispatch `gitee-release` 更新 Release 资产影响现有资产 | 使用 `--clobber` 仅替换同名资产；不删 Release/tag；dispatch 前后核对 tag/Release；保留旧资产名兼容 |
| 新 Docker dispatch 改动影响 main push 构建 | 保留原 push main/release 分支逻辑；`should_push` 只在凭据+适用事件时为 true；静态测试覆盖触发面；不触发缺凭据 run |
| 误用硬编码版本字面量触发 carrier discovery | workflow input 描述与手册用 `vX.Y.Z`；已复跑 `test_version_carriers` |
| Gitee token 泄露 | 仅 Python 内存读取，不打印、不落盘；日志只输出状态字段 |
| 推送时网络抖动 | GitHub SSH 偶发断连，重试；不重写历史 |

**回滚**：`030290a` 可用 `git revert` 回滚（会恢复旧行为但不要回滚后重跑旧 gitee-release；Docker 无 dispatch）；本轮文档/证据可独立回滚。不回滚 `v0.7.5` tag/Release。

## 6. 明确不在本轮

- 不提供/伪造 GitHub App 或 Docker Hub 凭据；不购买/变更 Gitee 套餐。
- 不迁移 Docker 发布到 GHCR（可作为未来备选，但会改变用户拉取地址，未获指令不做）。
- 不改 Gitee 流水线 YAML（当前未运行因服务未开通；`release-linux.yml`/`release-sync.yml` 已存在）。
- 不处理 Docker 镜像历史旧 tag（0.1.1）清理。

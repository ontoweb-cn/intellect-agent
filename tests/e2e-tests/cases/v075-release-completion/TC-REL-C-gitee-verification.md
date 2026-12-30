# TC-REL-C：Gitee 侧 Release 产物核验（第 6 项）

> 证据目录：`tests/e2e-tests/results/v075-release-completion/`
> 前置依赖：Gitee token 可读（`~/.config/gitee/token`，仅内存读取，不写入日志）；Gitee Go API 可访问
> 隔离声明：只读 API，不创建/修改 Gitee Release、不改变 Gitee Go 状态、不输出 token
> R6：无 UI 登录；通过 Gitee API + Gitee Go API 验证；开通服务需维护者网页操作

## TC-REL-C1：Gitee main/tag 同步

| 项 | 内容 |
|---|---|
| 目的 | 确认代码与 tag 已同步到 Gitee |
| 前置条件 | 无 |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §4.1 |
| 证据文件 | `baseline-git-refs.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `git ls-remote origin refs/heads/main refs/tags/v0.7.5 'refs/tags/v0.7.5^{}'` | main 与 GitHub 一致（`030290a` 时点为 `36b43cd`）；tag 对象 `15aadac` → `a9c7355` | `baseline-git-refs.log` |

## TC-REL-C2：Gitee Release 是否存在

| 项 | 内容 |
|---|---|
| 目的 | 用带 token 的官方 API 判定 Release 是否存在（替代此前 403/404 的不确定状态） |
| 前置条件 | Gitee token 可用 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §4.1 |
| 证据文件 | `baseline-gitee-api.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `GET https://gitee.com/api/v5/repos/ontoweb/intellect-agent/releases`（token） | HTTP 200，返回 `[]` | `baseline-gitee-api.log` |
| 2 | `GET .../releases/tags/v0.7.5` 与 `v0.7.4` | 均返回 `null` | 同上 |
| 3 | 匿名 GET releases 页面 | HTTP 200，页面标记 `暂无数据` | 同上 |

## TC-REL-C3：Gitee Go 服务/流水线/构建历史

| 项 | 内容 |
|---|---|
| 目的 | 定位 Gitee Release 未创建的根因 |
| 前置条件 | Gitee token 可用 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §4.1、§4.2 |
| 证据文件 | `baseline-gitee-api.log`、`baseline-gitee-go-pipelines.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `GET https://go-api.gitee.com/ontoweb/intellect-agent/gitee-go/ipipe/rest/v1/billing/gitee-go-service/status`（Bearer） | HTTP 200，`giteeGoStatus="not_open"` | `baseline-gitee-api.log` |
| 2 | `GET .../ipipe/rest/v5/pipelines?ref=v0.7.5`（Bearer） | 仅默认模板 `branch-pipeline.yml`/`master-pipeline.yml`/`pr-pipeline.yml`；无 `release-linux.yml`/`release-sync.yml` | `baseline-gitee-go-pipelines.log` |
| 3 | `GET .../pipelines/builds/history?fileName={release-linux,release-sync,branch-pipeline}.yml&ref=v0.7.5` | 均 `total=0`/`data:null` | 同上 |
| 4 | 仓库权限核验 `GET /repos/ontoweb/intellect-agent`（token） | `admin=true`, `private=false`（只读核验账号有权限） | 同上 |

## TC-REL-C4：开通 Gitee Go 并创建 Gitee Release（阻塞，待维护者）

| 项 | 内容 |
|---|---|
| 目的 | 完成 Gitee Release 与资产同步 |
| 前置条件 | 维护者在 Gitee Go 开通页面启用服务（`https://gitee.com/ontoweb/intellect-agent/gitee_go/open?qt=path`），配置 `GITHUB_PAT`、`RELEASE_TOKEN` 并启用 release-linux/release-sync 流水线 |
| 测试数据 | 无 |
| 优先级 | P1 |
| 关联手册章节 | §4.2 |
| 证据文件 | 待执行 |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | 在 Gitee Go 页面开通服务并配置 secrets | 服务状态不再是 `not_open`；pipeline 列表出现 release-linux/release-sync | 待执行 |
| 2 | 对 tag `v0.7.5` 触发 Gitee Go 流水线 | 构建成功，Gitee Release 被创建/更新 | 待执行 |
| 3 | `GET .../releases/tags/v0.7.5` 与页面检查 | 非 `null`，assets 含 Linux 包与 macOS/Windows wheel | 待执行 |

> 现状：**Gitee Release 未创建（已确认）**；根因 Gitee Go `not_open`。开通属维护者网页/权限操作，本轮不自动执行（R6-2）。

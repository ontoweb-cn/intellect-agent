# TC-REL-A：Docker 镜像 v0.7.5 补发（第 4/8 项）

> 证据目录：`tests/e2e-tests/results/v075-release-completion/`
> 前置依赖：`main` = `030290a`（含 Docker dispatch 修复）；`v0.7.5` tag = `15aadac` → `a9c7355`
> 隔离声明：不修改已有 tag/Release；不输出/设置任何 secret 值；未获 Docker Hub 凭据时不推镜像
> R6：无 UI；实际镜像发布因 secrets 缺失未执行；使用真实 API/CLI 与静态回归作为证据

## TC-REL-A1：基线——Docker Hub 无目标版本

| 项 | 内容 |
|---|---|
| 目的 | 确认 Docker 镜像缺口的当前事实 |
| 前置条件 | 无 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §1、§2 |
| 证据文件 | `baseline-docker-secrets-release.log`、`baseline-git-refs.log` |

| # | 操作（CLI/API） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `curl https://hub.docker.com/v2/repositories/ontoweb/intellect-agent/tags?page_size=20` | 仅旧 tag（0.1.1/0.1.1-amd64/0.1.1-arm64/latest） | `baseline-docker-secrets-release.log` |
| 2 | `curl -o /dev/null -w '%{http_code}' .../tags/v0.7.5` | HTTP 404 | 同上 |
| 3 | `gh secret list` | 仅 `GPG_KEY_ID`、`GPG_PRIVATE_KEY`；无 `DOCKERHUB_*`、`APP_*` | 同上 |

## TC-REL-A2：修复后 workflow 静态/脚本验证

| 项 | 内容 |
|---|---|
| 目的 | 验证 `workflow_dispatch` 补发入口与安全校验正确接入 |
| 前置条件 | `030290a` 已推送 |
| 测试数据 | 无；通过 YAML 解析、`bash -n`、静态测试验证 |
| 优先级 | P0 |
| 关联手册章节 | §2 |
| 证据文件 | `review-docker-workflow-tests.log`、`post-workflow-validation.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/docker/test_dockerfile_context.py tests/scripts/test_release_gate.py` | 全部通过（docker 11 tests；release_gate 30 tests） | `review-docker-workflow-tests.log` |
| 2 | 解析 `docker-publish.yml`：dispatch inputs、build jobs checkout ref、credentials step、merge 分支 | `tag` required、`inputs.tag` 参与 checkout、`should_push`、`DISPATCH_TAG`、`workflow_dispatch` 在 merge if 与脚本中 | `post-workflow-validation.log` |
| 3 | 对所有 run block 执行 `bash -n` | 0 个语法错误 | `post-workflow-validation.log` |
| 4 | 本地模拟 credentials step：无凭据 + workflow_dispatch / release / push main | dispatch/release exit 1 并输出明确错误；push main 输出 notice 并继续（should_push 不设置/跳过推送） | `review-docker-credential-step.log` |
| 5 | 静态检查 `gh workflow view docker-publish.yml`（推送后） | workflow 可识别，存在 `workflow_dispatch` | `post-workflow-validation.log` |

## TC-REL-A3：Docker Hub 凭据缺口确认

| 项 | 内容 |
|---|---|
| 目的 | 如实确认为何不能执行真实补发 |
| 前置条件 | 无 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §2.1、§6 |
| 证据文件 | `baseline-docker-secrets-release.log`、`baseline-credentials.log` |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh secret list` | 无 `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` | `baseline-docker-secrets-release.log` |
| 2 | 检查 `~/.docker/config.json` 与 `docker-credential-osxkeychain list`（仅服务器名） | 仅有 Aliyun 与 hub.wust.edu.cn；无 Docker Hub 凭据 | `baseline-credentials.log` |
| 3 | 检查环境变量名 | 无 `DOCKERHUB_*` | `baseline-credentials.log` |

## TC-REL-A4：真实补发与镜像验收（阻塞，待 secrets）

| 项 | 内容 |
|---|---|
| 目的 | 凭据配置后补发 v0.7.5 多架构镜像并验收 |
| 前置条件 | 维护者执行 `gh secret set DOCKERHUB_USERNAME/TOKEN`（见手册 §2.1） |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §2 |
| 证据文件 | 待执行 |

| # | 操作 | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `gh workflow run docker-publish.yml --ref main -f tag=v0.7.5` | run 启动；不再因缺少凭据 fail-fast | 待执行 |
| 2 | 等待 workflow 完成 | build-amd64/build-arm64/merge 全 success；`Push ... by digest` 与 manifest 创建成功 | 待执行 |
| 3 | Docker Hub API 查询 `v0.7.5`/`0.7.5` | 两者均存在，且 manifest 含 amd64+arm64 | 待执行 |
| 4 | `docker buildx imagetools inspect ontoweb/intellect-agent:v0.7.5` | 输出多架构 manifest；`org.opencontainers.image.version=0.7.5`、revision=a9c7355 | 待执行 |

> 现状：**BLOCKED（R6-1）** — 无 Docker Hub 凭据；已按手册给出配置与补发命令，待维护者提供后执行。

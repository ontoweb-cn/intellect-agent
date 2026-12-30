# v075-release-completion 证据目录

2026-12-30 发布收尾（Docker 补发 / post-release smoke 实跑 / Gitee 核验 / secrets 与 fixture 自动化）的命令输出与远端记录。

## 分组

- `baseline-*`：执行前基线（Docker Hub tags、secrets 清单、凭据元数据、Gitee refs/API/Gitee Go、旧 smoke run）。
- `review-docker-*`：Docker workflow 的静态测试、凭据/版本 guard 本地模拟、merge tag 逻辑模拟。
- `post-*`：本轮 workflow 修复后的远端 run 记录、tag/Release 核对、文档/链接/版本载体检查、最终状态快照。
- 说明：`baseline-gitee-api.log` / `baseline-gitee-go-pipelines.log` 由本机 Gitee token 只读查询生成；token 值未写入日志。
- `.gitignore` 的 `*.log` 仍生效；本目录通过 `!tests/e2e-tests/results/v075-release-completion/*.log` 显式例外跟踪脱敏证据日志。

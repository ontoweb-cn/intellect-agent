# post-release-ci-gates 证据目录

本目录保存 v0.7.5 发布后 CI 门禁回绿（九步交付）以及 2026-12-30 评审整改的命令输出、提交 diff 与远端 run 记录。

## 文件分组

- `baseline-*`：修复前失败/对照证据。
- `post-*`：原修复批次（`f663d0f`…`766fc5f`）的修复后验证、远端 run 记录与快照；`post-D7`/`post-D8` 是文档提交的记录，`post-D4-git-state.log` 是 `0dbad38` 时点的历史快照。
- `review-fix-*`：2026-12-30 评审整改批次的本地验证（Python 回归、Rust 检查、静态检查、workflow 语法）。
- `*.diff`：对应提交的真实 diff 副本（未脱敏，仅含仓库代码内容，已与 `git diff` 核对一致）。
- `*.md`：远端记录/快照；最终干净状态快照见 `post-D4-final-git-state.md`（评审整改收尾时采集）。

## 日志脱敏与跟踪约定

- **脱敏**：2026-12-30 评审整改时，本目录全部 `.log` 已将本机绝对路径替换为占位符：`/Users/<user>` → `<HOME>`、`/opt/homebrew/bin/maturin` → `maturin`、`/opt/homebrew/bin/` → `<PATH>/`；其余内容保持原始命令输出。原始未脱敏日志不保留在仓库。
- **跟踪方式**：`.gitignore` 的 `*.log` 仍生效；本目录通过显式例外 `!tests/e2e-tests/results/post-release-ci-gates/*.log` 允许已脱敏证据日志入库，不再使用 `git add -f` 绕过忽略规则。新增日志提交前请先检查并脱敏。
- **CI 影响**：`.log` 不命中 Tests/Lint 的 `paths-ignore`（仅 `**/*.md` 与 `docs/**`），提交证据日志会触发完整 Tests/Lint；请合并为一次提交，避免多次触发。`.md` 收尾提交不会触发这三条门禁。
- **敏感信息检查**：入库前扫描 Token、私钥、带签名 URL、邮箱与本地绝对路径；当前扫描结果为 0 命中（本地路径已替换为占位符）。

# TC-PRCG-C：Rust 供应链审计（Rust CI / F-03）

> 证据目录：`tests/e2e-tests/results/post-release-ci-gates/`（本组无浏览器 UI，证据为命令输出、lockfile diff 与 CI run，R6-1）
> 前置依赖：本地 `main` = `3095fc0`；`rust-core/Cargo.lock` 中 `serde_json 1.0.150`；本地 cargo/rustc 1.96.0、cargo-deny 可用；cargo-audit 0.23.0（安装后复验）
> 隔离声明（R3/R5）：只更新 `rust-core/Cargo.lock`；不新增依赖、不改 `Cargo.toml`、不改 `deny.toml` 忽略清单；`cargo install` 只写用户 `~/.cargo`
> 原生弹窗约定：无弹出窗口
> R6 现状口径：本地无 nix；本地 `.venv` 的 Rust 扩展是旧构建（0.7.4），`rust-full`/`rust-python-verify` 以远端 Rust CI 为最终证据；无截图，证据为日志与 diff

## 组头说明

- 测试对象：`rust-core/Cargo.lock`、`rust-core/Cargo.toml`、`rust-core/deny.toml`、`.github/workflows/rust-ci.yml`
- 关联手册：§5.1、§5.2、§5.3、§8
- 基线命令：`cd rust-core && cargo deny check advisories`、`cargo audit`
- 证据命名：`baseline-C*.log`、`post-C*.log`、`post-C2-Cargo.lock.diff`

## TC-PRCG-C1：基线复现——3 个 RustSec 漏洞，cargo-deny 与 cargo-audit 均失败

| 项 | 内容 |
|---|---|
| 目的 | 修复前确认漏洞数量、受影响的 crate/版本与修复版本 |
| 前置条件 | HEAD=`3095fc0`；`rust-core/Cargo.lock` 中 `serde_json 1.0.150`；cargo-deny 已安装；cargo-audit 已安装 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.1、§5.3 |
| 证据文件 | `baseline-C1-cargo-deny.log`、`baseline-C1-cargo-audit.log`、`baseline-C1-cargo-tree.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `grep -A2 'name = "serde_json"' rust-core/Cargo.lock > results/.../baseline-C1-cargo-tree.log` | 显示 `serde_json` 版本 `1.0.150` | `baseline-C1-cargo-tree.log` |
| 2 | `cd rust-core && cargo tree -i serde_json --locked >> results/.../baseline-C1-cargo-tree.log 2>&1` | 仅 `intellect-community-core v0.7.5` 直接依赖 `serde_json v1.0.150` | `baseline-C1-cargo-tree.log` |
| 3 | `cd rust-core && cargo deny check advisories > results/.../baseline-C1-cargo-deny.log 2>&1; echo EXIT:$? >> ...` | 退出码 1；列出 RUSTSEC-2026-0649 / 0650 / 0659；`advisories FAILED` | `baseline-C1-cargo-deny.log` |
| 4 | `cd rust-core && cargo audit > results/.../baseline-C1-cargo-audit.log 2>&1; echo EXIT:$? >> ...` | 退出码 1；`error: 3 vulnerabilities found!`（另 1 条已配置允许的 unmaintained warning） | `baseline-C1-cargo-audit.log` |

## TC-PRCG-C2：修复——`serde_json` 精确升级到 1.0.157，lockfile 仅 1 包变化

| 项 | 内容 |
|---|---|
| 目的 | 将直接依赖升级到覆盖 3 个公告的修复版本，且不夹带无关变更 |
| 前置条件 | TC-PRCG-C1 已复现 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.2 |
| 证据文件 | `post-C2-update-dry-run.log`、`post-C2-update.log`、`post-C2-Cargo.lock.diff`、`post-C2-version-check.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `cd rust-core && cargo update -p serde_json --dry-run > results/.../post-C2-update-dry-run.log 2>&1` | `Updating serde_json v1.0.150 -> v1.0.157`；仅 1 个包 | `post-C2-update-dry-run.log` |
| 2 | `cd rust-core && cargo update -p serde_json > results/.../post-C2-update.log 2>&1` | lockfile 实际更新到 1.0.157 | `post-C2-update.log` |
| 3 | `git diff -- rust-core/Cargo.lock > results/.../post-C2-Cargo.lock.diff` 并核对 | diff 仅 `serde_json` 的 `version` 与 `checksum` 两行变化；无其它 package 变化；`Cargo.toml`/`deny.toml` 无改动 | `post-C2-Cargo.lock.diff` |
| 4 | `.venv/bin/python` 解析 Cargo.lock 打印 `serde_json` 版本并 `cargo tree -i serde_json --locked` | 版本 `1.0.157`；仍仅 `intellect-community-core` 直接依赖 | `post-C2-version-check.log` |

## TC-PRCG-C3：`cargo deny check` 全项通过

| 项 | 内容 |
|---|---|
| 目的 | 验证 advisories / bans / licenses / sources 四项全绿 |
| 前置条件 | TC-PRCG-C2 完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.3 |
| 证据文件 | `post-C3-cargo-deny.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `cd rust-core && cargo deny check > results/.../post-C3-cargo-deny.log 2>&1; echo EXIT:$? >> ...` | `advisories ok, bans ok, licenses ok, sources ok`；退出码 0 | `post-C3-cargo-deny.log` |

## TC-PRCG-C4：`cargo audit` 通过

| 项 | 内容 |
|---|---|
| 目的 | 与 CI `cargo-audit` job 对齐，确认无漏洞公告命中 |
| 前置条件 | TC-PRCG-C2 完成；cargo-audit 已安装 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.1、§5.3 |
| 证据文件 | `post-C4-cargo-audit.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `cd rust-core && cargo audit > results/.../post-C4-cargo-audit.log 2>&1; echo EXIT:$? >> ...` | 退出码 0；无 `vulnerabilities found`；仅剩白名单 `RUSTSEC-2024-0449` 的 allowed warning（若上游公告库未变） | `post-C4-cargo-audit.log` |

## TC-PRCG-C5：Rust 单元测试与测试数下限

| 项 | 内容 |
|---|---|
| 目的 | 确认依赖升级未破坏 Rust 单元测试；对齐 CI `rust-unit` 的 >=84 测试断言 |
| 前置条件 | TC-PRCG-C2 完成 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.2 |
| 证据文件 | `post-C5-cargo-test.log`、`post-C5-test-count.log` |

| # | 操作（CLI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | `cd rust-core && cargo test --no-default-features -- --test-threads=1 > results/.../post-C5-cargo-test.log 2>&1; echo EXIT:$? >> ...` | 退出码 0；所有测试通过、无 failed | `post-C5-cargo-test.log` |
| 2 | `cd rust-core && COUNT=$(cargo test --no-default-features -- --list 2>&1 \| grep -c ': test$' \|\| true); echo COUNT=$COUNT` | `COUNT >= 84` | `post-C5-test-count.log` |

## TC-PRCG-C6：Rust 扩展构建与 Python 级验证（远端为准）

| 项 | 内容 |
|---|---|
| 目的 | 验证 `maturin` 构建 wheel、绑定握手、parity、sandbox/AST/token 检查在依赖升级后仍通过 |
| 前置条件 | 代码已推送；远端 `Rust CI` 触发 |
| 测试数据 | 无 |
| 优先级 | P0 |
| 关联手册章节 | §5.1 |
| 证据文件 | `post-D3-rust-ci.log`（远端 run 作业与结论）；R6-3 说明本地限制 |

| # | 操作（CLI / CI） | 预期结果 | 证据 |
|---|---|---|---|
| 1 | 本地检查可用性：`command -v maturin`；确认 `.venv` 扩展版本 | 记录本地是否可执行完整构建；若不可用按 R6-3 以远端为准 | `post-C6-local-env.log` |
| 2 | 远端 `Rust CI` 的 `rust-full` 与 `rust-python-verify` jobs | 均 success（wheel 构建、绑定握手、>=45 parity、sandbox、AST、token 全部通过） | 远端 run 日志（`post-D3-rust-ci.log`） |

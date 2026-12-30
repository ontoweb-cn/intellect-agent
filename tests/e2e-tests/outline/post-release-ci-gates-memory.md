# post-release-ci-gates — 项目记忆（步骤 9）

- 日期：2026-12-30
- 基线：`main` = `3095fc0`；已发布 `v0.7.5`；本轮代码修复提交 `f663d0f`、`8205065`、`bd42565`，九步资产提交 `0dbad38`
- 报告：`tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md`
- 手册：`docs/post-release-ci-gates-manual.md`
- 结果日志：`tests/e2e-tests/results/post-release-ci-gates/`
- 评审整改（2026-12-30）：见 `tests/e2e-tests/reports/REPORT-post-release-ci-review-fixes-2026-12-30.md` 与 `tests/e2e-tests/outline/post-release-ci-review-fixes-memory.md`（Promote 自动刷新 fixture、Tests 显式抓 tags、日志脱敏等）。

## 复跑口令（一句话回归）

```bash
# F-01 updater fixture + 版本载体 discovery
scripts/run_tests.sh tests/ci/test_updater_surface.py tests/scripts/test_version_carriers.py -- -q
# F-02 Windows footgun + 控制 socket 回归（含新增 getuid 缺失用例）
.venv/bin/python scripts/check-windows-footguns.py --all
scripts/run_tests.sh tests/gateway/test_control_socket_hardening.py tests/gateway/test_control_socket.py tests/gateway/test_control_socket_drain.py tests/test_lint_config.py -- -q
# F-03 Rust 供应链与单测
cd rust-core && cargo deny check && cargo audit && cargo test --no-default-features -- --test-threads=1
# 每轮跑完 scripts/run_tests.sh 后还原缓存副作用
git checkout -- test_durations.json
```

## 事实与陷阱

- **发布晋级后 fixture 必刷**：final tag 创建后即进入 12 个月支持窗口，`tests/ci/test_updater_surface.py::test_fixture_covers_the_support_window` 会报 `release tags entered the support window ... ['vX.Y.Z']`。按 runbook 执行 `scripts/audit_updater_surface.py --write` 并提交 `tests/fixtures/updater_surface.json`；v0.7.5 实测 tags 10→11、entries 67→69（新增 `intellect_cli.gateway:begin_update_gateway_drain` / `end_update_gateway_drain`），rule 不变、无移除条目。手工改 fixture/缩窗口不可取。
- **`audit_updater_surface.py --write` 的两个细节**：冻结面按 `git show <tag>:<file>` 计算（工作区未提交代码不参与）；末尾 current-tree 检查是信息性的，`--write` 时即使有失败也不改退出码，真正的导入拦截在 `test_frozen_names_import_on_the_current_tree`。
- **`tests/e2e-tests/` 被版本载体 discovery 整体跳过**（`DISCOVERY_SKIP_DIRS` 含 `tests`）；`docs/` 不跳过，`docs/` 手册里写当前版本字面量会被 `discover_unknown_carriers` 判为未知载体。本轮手册因此不写当前版本号，回归用 `tests/scripts/test_version_carriers.py` 兜底。
- **Windows footgun 门禁**：`scripts/check-windows-footguns.py --all` 是 Lint 的 `Windows footguns (blocking)`；同一行含 `getattr(os,` 等 guard hint 即可消除命中，确属有意用 `# windows-footgun: ok`。`gateway/control_socket.py::_peer_allowed` 现用 `getattr(os, "getuid", None)` 并在缺失时 fail-open；不依赖豁免注释。`test_lint_config.py` 会阻断 `|| true` / `--exit-zero` 掩码。
- **RustSec 修复**：`serde_json 1.0.150` 同时命中 RUSTSEC-2026-0649 / -0650（修复 >=1.0.157）与 -0659（修复 >=1.0.156）；`cargo update -p serde_json` 一次升到 1.0.157，`Cargo.lock` 仅 version+checksum 两行变化。`cargo-deny` 与 `cargo-audit` 两关都要看：`deny.toml` 只保留无修复的 `unmaintained` 白名单（RUSTSEC-2024-0449），有修复版本的漏洞不得 `ignore`。
- **本地 `cargo audit` 拉库超时**：直连 GitHub 拉 RustSec advisory-db 可能挂起（本轮 180s 超时）；可临时复用 cargo-deny 当日缓存快照：`cargo audit -d ~/.cargo/advisory-dbs/advisory-db-* --no-fetch --stale`（本轮装载 1711 条公告，与 cargo-deny 一致）。CI 环境独立联网拉取最新库；不要把本机 `~/.cargo/advisory-db` 空克隆当成无漏洞。
- **`scripts/run_tests.sh` 以文件为粒度**：不接受 pytest node-id（`文件::用例` 会被当成文件路径，报 “No test files discovered”）；单测过滤用 `文件 -- -q -k <expr>`。每轮会改写 `test_durations.json`，提交前 `git checkout -- test_durations.json`。
- **Rust 本地环境**：本机 `maturin` 可用但 `.venv` 的编译扩展仍是旧版本（导入有 version mismatch warning）；`cargo test --no-default-features -- --test-threads=1` 可本地跑（本轮 202 passed）。`rust-full`（maturin wheel）与 `rust-python-verify`（绑定握手/parity/sandbox/AST/token）以远端 Rust CI 为准。本机无 `nix`。
- **Nix 与 Rust 解耦**：`nix/`、`nix.yml`、`nix-lockfile-fix.yml` 未引用 `rust-core`/`cargo`/`maturin`；更新 `rust-core/Cargo.lock` 不需要 Nix hash 刷新（`nix-lockfile-fix` 只刷 TUI npm hash）。
- **CI 路径过滤**：`Tests` 与 `Lint` 忽略 `**/*.md` 与 `docs/**`（但 `tests/e2e-tests/results/**` 的 `.log`/`.diff` 不忽略，会触发）；`Rust CI` 只在 `rust-core/**` 或 workflow 自身变更时触发。因此代码提交（含日志资产）需一次推送；最终只改 `.md` 的收尾提交不会触发这三个门禁，Rust CI 证据指向包含 `Cargo.lock` 的代码 HEAD。
- **GitHub SSH 偶发 `Connection closed by ... port 443`**：本轮首次 push github 失败一次，立即重试成功；`gh` API 也偶发 EOF，重试即可，不要据此判断远端状态或重写历史。

## 远端验收结果（已达成）

- `0dbad38`（代码+文档+diff 资产）：Tests run `52751007186` success（6m43s，6 shards + 辅助 jobs）；Lint run `52751007155` success（34s，5/5）；Rust CI run `52751007215` success（3m21s，5/5，含 `rust-full`/`rust-python-verify`）。
- `785463d`（仅跟踪 `.log` 证据 + 用例回填）：Tests run `52752578722` success；Lint run `52752578675` success；无 `rust-core/**` 变更未触发 Rust CI。
- `2b989c5`（报告/记忆 + 两份 `.log` 证据回填）：Tests run `52753831329` success（6m40s）；Lint run `52753831336` success（35s）；无 `rust-core/**` 变更未触发 Rust CI。
- 远端内容反查（`785463d`）：`gh api` 拉取的三处修复均与本地一致（`post-D6-remote-content-check.log`）。
- 最终收尾提交仅改 `.md`（报告/记忆/用例回填），命中 Tests/Lint 的 `paths-ignore` 与 Rust CI 的 path filter，不再触发三门禁；Rust CI 验收点固定为包含 `Cargo.lock` 的 `0dbad38`。

## 报告与受限注记索引

- 报告：`tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md`（§4 受限注记：R6-1 无 UI 截图、R6-2 本地无 nix、R6-3 本地扩展旧构建/远端为准、R6-4 远端运行器耗时、R6-5 手册页签口径不适用）
- 用例：`tests/e2e-tests/cases/post-release-ci-gates/TC-PRCG-{A,B,C,D}-*.md`
- 方案：`tests/e2e-tests/spec/post-release-ci-gates-spec.md`
- 基线日志：`baseline-A1-*`、`baseline-B1-*`、`baseline-C1-*`；修复后日志：`post-A2/A3/A4-*`、`post-B2/B3/B4/B5-*`、`post-C2/C3/C4/C5/C6-*`；远端：`post-D*` 与 `post-C6-rust-ci*`（以最终报告回填为准）

## 未竟/遗留建议

- 发布流程自动化：晋级后自动刷新 updater fixture（bot 或 gate promote 后步骤），避免每次发版 main Tests 首次必红；本轮未擅自扩大范围。
- 与三条门禁无关的既有项不在本批：Docker v0.7.5 发布、Gitee Release 产物核验、post-release smoke 重跑验证、GitHub App / Docker Hub secrets 配置。
- `rust-core` 存在既有 rustfmt 漂移（如 `src/backend.rs`），`cargo fmt --check` 非 CI 门禁，本轮未动。

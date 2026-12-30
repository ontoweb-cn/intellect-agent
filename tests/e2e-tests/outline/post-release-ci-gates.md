# post-release-ci-gates 测试大纲（步骤 4，含步骤 3 双向检视）

> 日期：2026-12-30
> 模块：post-release-ci-gates（发布后 main CI 门禁回绿：Tests / Lint / Rust CI）
> 调研笔记：[post-release-ci-gates-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-research.md)
> 用户手册：[post-release-ci-gates-manual.md](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)
> 方案/批准门：[post-release-ci-gates-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/post-release-ci-gates-spec.md)
> 结果报告：[REPORT-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md)
> 基线：`main` = `3095fc0`；已发布 `v0.7.5`
> 证据目录：`tests/e2e-tests/results/post-release-ci-gates/`（纯文本日志/JSON；无浏览器截图，原因见 §3 R6）

## 1. 范围与验收目标

| 缺陷 | 门禁 | 验收目标（DoD） |
|---|---|---|
| F-01 | Tests / `test_updater_surface.py` | fixture 覆盖支持窗口含 `v0.7.5`；冻结名在当前树可导入；`test_version_carriers.py` 无未知载体；远端 `Tests` 6 shards 全绿 |
| F-02 | Lint / `Windows footguns (blocking)` | 全仓 footgun 扫描 0 命中；`os.getuid` 缺失时 `_peer_allowed` 仍 fail-open；控制 socket 相关测试全绿；远端 `Lint` 全绿 |
| F-03 | Rust CI / `cargo-audit` + `cargo-deny` | `serde_json` 从 1.0.150 升至 1.0.157（仅此 1 包）；`cargo deny check` 与 `cargo audit` 通过；`cargo test --no-default-features` 通过；远端 `Rust CI` 5 jobs 全绿 |

## 2. 步骤 3：手册 ↔ 代码双向检视

### 2.1 手册 → 代码依据（每条口径都有实现/配置依据）

| 手册章节/口径 | 代码/配置依据 |
|---|---|
| §1 三条门禁为阻塞式 | `.github/workflows/tests.yml` 无 `continue-on-error`；`.github/workflows/lint.yml:258-259` `check-windows-footguns.py --all` 无掩码；`.github/workflows/rust-ci.yml` `cargo audit` / `cargo deny check` 直接执行 |
| §2 支持窗口规则（12 个月 / 最少 3 tag / SemVer） | `scripts/audit_updater_surface.py` `support_window()` / `semver_tags()` / `DEFAULT_WINDOW_MONTHS=12` / `DEFAULT_MIN_TAGS=3` / `SEMVER_TAG_RE` |
| §2 更新入口与同文件传递闭包 | `ENTRY_FUNCTIONS`、`ENTRY_FILES`、`surface_at_tag()` 的 frontier 循环 |
| §2 动态 import 不可见 | `audit_updater_surface.py` 模块 docstring「Known limitation」；`AGENTS.md` Release Chain 段 |
| §3.2 重新生成命令 `--write`、回归命令 | `audit_updater_surface.py` `main()`；`tests/ci/test_updater_surface.py` |
| §3.4 `--write` 按 tag 内容计算、current-tree 检查为信息性 | `surface_at_tag()` 用 `git show {tag}:{path}`；`main()` 中 `if failures:` 仅在 `not args.write` 时 `sys.exit(1)`；真正拦截在 `test_frozen_names_import_on_the_current_tree` |
| §3.3 失败提示三类原文 | `tests/ci/test_updater_surface.py` 断言文案（已对照实测输出） |
| §4.1 Lint 入口 `--all`、`--diff`、指定路径 | `scripts/check-windows-footguns.py` `main()` argparse；`get_staged_files()` 默认 staged |
| §4.2 优先用 `getattr`/`hasattr` 等平台安全写法；`# windows-footgun: ok` 豁免 | 脚本顶部 docstring、`GUARD_HINTS`、`SUPPRESS_MARKER`；规则提示「Fix: Use getpass.getuser() ... or gate with hasattr(os, 'getuid')」 |
| §4.2 禁止掩码（`|| true`、`--exit-zero`） | `tests/test_lint_config.py::test_workflow_has_blocking_windows_footgun_step` |
| §5.1 Rust CI 5 jobs 与触发路径 | `.github/workflows/rust-ci.yml` job 定义（`rust-unit`/`rust-full`/`rust-python-verify`/`cargo-audit`/`cargo-deny`）与 `on.push.paths` |
| §5.2 升级命令与 `--dry-run`、`cargo tree -i` | 本地实测 `cargo update -p serde_json --dry-run` → `1.0.150 -> 1.0.157`；`cargo tree -i serde_json --locked` 仅 `intellect-community-core` 直接依赖 |
| §5.3 `unmaintained` 白名单参考 `RUSTSEC-2024-0449` | `rust-core/deny.toml` `[advisories] ignore` 注释 |
| §5.3 有修复版本的漏洞不得 ignore | `rust-core/deny.toml` 策略注释 + RustSec 公告 Patched 字段（`>=1.0.157` / `>=1.0.156`） |
| §7 完成标准 | `.github/workflows/tests.yml`（6 shards）、`lint.yml`（5 jobs）、`rust-ci.yml`（5 jobs） |
| §8 Nix 不受 Rust lockfile 影响 | `nix/`、`.github/workflows/nix.yml`、`nix-lockfile-fix.yml` 未引用 `rust-core`/`cargo`/`maturin`（grep 已确认） |

### 2.2 代码 → 手册覆盖（用户可见行为均有手册条目）

| 代码行为/错误路径 | 手册位置 |
|---|---|
| 新 tag 进入窗口但 fixture 未覆盖 → 测试失败提示 | §3.3 表第 1 行 |
| 冻结名在当前树消失 → 导入失败提示，需 shim | §3.3 表第 2 行、§3.4 |
| fixture 为空/整体无法导入 → 失败 | §3.3 表第 3 行 |
| `--write` 的信息性检查与真正的测试拦截 | §3.4 |
| 全仓扫描命中 → exit 1；修复后 exit 0 | §4.2、§4.3 |
| 运行期被 `try/except` 包住但静态仍命中 | §4.3 表第 2 行 |
| 误报/确属有意平台 gating → 同行豁免 + 理由 | §4.2 第 3 步、§4.3 表第 3 行 |
| `cargo-deny` 与 `cargo-audit` 策略差异 | §8 第 2 条、§5.1 |
| advisory 漏洞 / unmaintained / bans / licenses / sources 失败 | §5.3 表 |
| `Cargo.lock` 夹带无关升级 | §5.3 表第 4 行 |
| Nix 是否受影响 | §8 第 5 条 |
| 发布后 fixture 必刷说明 | §3.4、§8 第 1 条 |

### 2.3 差异清单与手册修订（步骤 3 产出）

| # | 检视发现 | 处理 | 状态 |
|---|---|---|---|
| D-01 | 手册初稿 §9 变更记录写入当前版本字面量，触发 `scripts/version_carriers.py::discover_unknown_carriers` 将 `docs/post-release-ci-gates-manual.md` 判为未知载体 | 改写为不含版本字面量的表述；复检 `unknown: []` | 已修订 |
| D-02 | 手册初稿未说明 `--write` 的 current-tree 检查不改变退出码、且冻结面按 tag 内容而非工作区计算 | 补入 §3.4 两条口径，与 `audit_updater_surface.py` 实现对齐 | 已修订 |
| D-03 | `docs/` 中新增文件会被 carrier discovery 扫描；`tests/e2e-tests/` 被 `DISCOVERY_SKIP_DIRS` 整体跳过 | 测试资产全部放 `tests/e2e-tests/`；手册避免当前版本字面量；以 `test_version_carriers.py` 回归兜底 | 已处理 |
| D-04 | 本地 `.venv` 的已编译 Rust 扩展为旧版本，导入时有版本不匹配 warning；本地无 `nix`、`cargo-audit` 初始未安装 | 记入 R6 现状注记；Rust 验证以 `cargo test`+`cargo deny`+`cargo audit`（安装后）为准，`rust-full`/`rust-python-verify` 以远端 CI 为准 | 已记录 |

## 3. 测试策略、隔离与口径（R1–R6）

- **R1（真实 UI）**：本模块无浏览器界面，全部为 CLI / CI 门禁；按「真实命令 + 真实 CI run」等价执行，不使用脚本注入伪造状态。
- **R2（夹具直传）**：本模块不涉及文件上传，无原生弹窗；无夹具文件。
- **R3（隔离）**：所有命令只读仓库/使用临时本地工具链；修改仅限本轮批准范围（fixture、`gateway/control_socket.py`、其测试、`rust-core/Cargo.lock` 与九步资产）；`scripts/run_tests.sh` 产生的 `test_durations.json` 缓存每轮还原；`cargo install` 只写用户 `~/.cargo`。
- **R4（跨模块目标页断言）**：不适用；远端断言在目标 workflow（Tests/Lint/Rust CI）本身完成。
- **R5（e2e 前缀隔离）**：不造业务数据；证据文件统一放 `tests/e2e-tests/results/post-release-ci-gates/`。
- **R6（如实记录）**：
  1. 无浏览器截图；证据为真实命令 stdout/exit code、`git diff`、GitHub Actions run 状态与日志。
  2. 本地无 `nix`，无法本地执行 `nix flake check`；Nix 非本轮修复面，由远端非阻塞观察。
  3. 本地 `.venv` 的 Rust 扩展仍是旧版本（0.7.4 构建产物），不等于 `rust-core` 代码缺陷；本轮不重建本地扩展，`rust-full`/`rust-python-verify` 以远端 Rust CI 为准。
  4. 远端 `Tests`/`Lint`/`Rust CI` 的实际耗时与运行器分配以 GitHub Actions 为准；本地只做等价预检。
  5. 九步要求的 UI 手册页签/弹窗口径在本模块无对应物，由门禁入口/错误路径表替代。

## 4. 用例矩阵（五轴覆盖：正常 / 边界 / 错误 / 联动 / 直达入口）

| 用例编号 | 主题 | 类型 | 优先级 | 预期（基线 → 修复后） | 关联手册 |
|---|---|---|---|---|---|
| TC-PRCG-A1 | 基线复现 updater 支持窗口失败 | 错误 | P0 | FAIL（missing `v0.7.5`） | §3.1/§3.3 |
| TC-PRCG-A2 | 重新生成 fixture：tag 覆盖、规则不变、diff 可解释 | 正常+边界 | P0 | 修复前未执行；修复后 PASS | §3.2 |
| TC-PRCG-A3 | 冻结名当前树可导入 + fixture 行为契约 | 正常 | P0 | PASS（7 tests） | §3.3 |
| TC-PRCG-A4 | 版本载体 discovery 无未知文件（联动 TestLint 外的 Tests 另一文件） | 联动 | P1 | PASS（15 tests） | §3.4 |
| TC-PRCG-B1 | 基线复现 Windows footgun 命中 | 错误 | P0 | FAIL（1 hit at control_socket.py:376） | §4.1/§4.3 |
| TC-PRCG-B2 | 修复后全仓扫描 0 命中、无掩码/无违规豁免 | 正常+错误 | P0 | 修复前 FAIL；修复后 PASS | §4.2 |
| TC-PRCG-B3 | 新增：`os.getuid` 缺失时 `_peer_allowed` fail-open | 边界 | P0 | 新增测试，修复后 PASS | §4.2/§4.3 |
| TC-PRCG-B4 | 既有 peer 校验行为回归（同 UID/异 UID/不可用） | 正常+错误 | P0 | PASS | §4.3 |
| TC-PRCG-B5 | Lint 门禁接线未被掩码（配置回归） | 联动 | P1 | PASS | §4.2 |
| TC-PRCG-C1 | 基线复现 cargo-deny/cargo-audit 漏洞 | 错误 | P0 | FAIL（3 advisories） | §5.1/§5.3 |
| TC-PRCG-C2 | `serde_json` 精确升级至 1.0.157，lockfile 仅 1 包变更 | 正常+边界 | P0 | 修复前 1.0.150；修复后 1.0.157 | §5.2 |
| TC-PRCG-C3 | `cargo deny check` 全部检查通过 | 正常 | P0 | 修复前 advisories FAILED；修复后 PASS | §5.3 |
| TC-PRCG-C4 | `cargo audit` 通过 | 正常 | P0 | 修复前 3 vulnerabilities；修复后 PASS | §5.1/§5.3 |
| TC-PRCG-C5 | Rust 单元测试与测试数下限 | 联动 | P0 | PASS（>=84） | §5.2 |
| TC-PRCG-C6 | Rust 扩展构建与 Python 级验证 | 联动 | P0 | 远端 CI `rust-full` + `rust-python-verify` PASS；本地受限记 R6 | §5.1 |
| TC-PRCG-D1 | 远端 Tests 全绿（6 shards + 辅助 jobs） | 正常 | P0 | 推送后 PASS | §7 |
| TC-PRCG-D2 | 远端 Lint 全绿（5 jobs） | 正常 | P0 | 推送后 PASS | §7 |
| TC-PRCG-D3 | 远端 Rust CI 全绿（5 jobs） | 正常 | P0 | 推送后 PASS | §7 |
| TC-PRCG-D4 | 双远端同步、工作区干净、范围未越界 | 正常 | P0 | PASS | §6 |
| TC-PRCG-D5 | 同时触发的非门禁 workflow 状态观察 | 联动 | P2 | 如实记录，不计入 DoD | §6 |

**直达入口覆盖**：三条门禁均从 GitHub Actions 真实触发入口验证（push main），而非仅本地脚本；本地命令为等价预检（R1 口径）。

## 5. 执行顺序与命令

1. 基线：A1 → B1 → C1（并记录 A3/A4/B4/B5/C5 修复前状态，便于区分既有通过项）。证据写入 `results/post-release-ci-gates/baseline-*.log`。
2. Spec 批准门：写 `spec/post-release-ci-gates-spec.md`（本轮用户已预先授权「先修 1、2，再处理 3」，批准后连续执行）。
3. 修复 F-01（fixture）→ 回归 A1–A4；修复 F-02（`control_socket.py` + 新测试）→ 回归 B1–B5；修复 F-03（`Cargo.lock`）→ 回归 C1–C5。
4. 代码审查 + 本地 `git diff --check`、相关测试、`cargo fmt --check`（若可用）。
5. 提交 F-01、F-02、F-03 三个提交；推送 `github` + `origin`。
6. 远端验收 D1–D4（等待 workflow 完成）；D5 如实记录。
7. 回填结果与最终报告（步骤 9）。

## 6. 缺陷编号与回归映射

| 缺陷 | 根因 | 修复文件（预期） | 回归用例 | 证据 |
|---|---|---|---|---|
| F-01 | 新 tag 进入支持窗口，fixture 未含 | `tests/fixtures/updater_surface.json` | A1–A4、D1 | baseline/post fix 日志 |
| F-02 | 裸 `os.getuid()` 被静态门禁命中 | `gateway/control_socket.py`、`tests/gateway/test_control_socket_hardening.py` | B1–B5、D2 | baseline/post fix 日志 |
| F-03 | `serde_json 1.0.150` 命中 3 个 RustSec 漏洞 | `rust-core/Cargo.lock` | C1–C6、D3 | baseline/post fix 日志、GitHub run |

## 7. 完成判定（DoD）

- 用例 A1–D5 全部执行并留痕，无未解释 FAIL；受限项按 R6 编号。
- 修复后本地相关测试全绿；远端 `Tests`、`Lint (ruff + ty)`、`Rust CI` 三个 workflow 在推送后的 `main` HEAD 上全绿。
- 手册 ↔ 用例 ↔ 实测三方一致；最终报告含受限注记、遗留建议、九步闭环声明。

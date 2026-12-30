# post-release-ci-gates 调研笔记（步骤 1）

> 日期：2026-12-30
> 仓库：`/Users/simon/workspace/intellect-agent`
> 基线：`main` = `3095fc0`（`fix(ci): set GH_REPO for post-release asset smoke`），已发布 tag `v0.7.5`（`15aadac` → `a9c7355`）
> 关联交付报告：[REPORT-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md)

## 1. 范围与目标

v0.7.5 发布后，`main` 仍有三条非发布门禁的 CI 红灯。本次九步交付的对象是 **CI 门禁模块** 的三个独立缺陷：

| 缺陷编号 | 门禁 / Workflow | 失败 job | 一句话根因 |
|---|---|---|---|
| F-01 | Tests run `52695592188` | `test (1)` | 新晋级 tag `v0.7.5` 进入 updater 支持窗口，冻结 fixture 尚未包含它 |
| F-02 | Lint (`ruff + ty`) run `52695592241` | `Windows footguns (blocking)` | `gateway/control_socket.py:376` 裸用 `os.getuid()` 被静态规则命中 |
| F-03 | Rust CI run `52687259319` | `cargo-audit`、`cargo-deny` | `serde_json 1.0.150` 命中 3 个 RustSec 漏洞（修复版本 `>=1.0.157`） |

不在本次范围（已在发布完成回复中列明）：Docker 镜像发布、Gitee Release 产物核验、GitHub App / Docker Hub secrets 配置、post-release smoke 重跑验证、`3095fc0` 之后的其它基础设施项。

## 2. 门禁入口与代码路径（已逐一打开源码确认）

### 2.1 F-01：Tests / updater lazy-import surface freeze

- **CI 入口**：`.github/workflows/tests.yml` 的 `Tests` workflow，6 个 shard 运行全量 pytest；本次 `test (1)` 选中了 `tests/ci/test_updater_surface.py`。
- **契约测试**：`tests/ci/test_updater_surface.py`
  - `test_fixture_covers_the_support_window`（第 54–66 行）调用 `audit.support_window(...)` 计算当前支持窗口，与 fixture `tags` 集合求差；`v0.7.5` 不在 fixture 中即失败。
  - 其余 6 个测试校验 fixture 非空、冻结的 `(module, name)` 在当前树仍可导入、checker 本身能识别坏名字/坏模块、Windows-only 导入容忍等。
- **窗口算法**：`scripts/audit_updater_surface.py`
  - `semver_tags()` 用 `git tag --sort=-creatordate` 读取 SemVer tag 的 creatordate；只接受 `^v(\d+)\.(\d+)\.(\d+)$`。
  - `support_window()`：最近 `window_months=12` 个月内创建的 SemVer tag；数量不足 `min_tags=3` 时取最新 3 个。fixture 记录的规则为 `{'window_months': 12, 'min_tags': 3, ...}`。
  - 当前仓库 12 个月内共 11 个 SemVer tag：`v0.6.5` … `v0.7.4`、`v0.7.5`（`v0.7.5` creatordate 为 2026-12-30）。
  - AST 面：更新入口函数 `cmd_update`、`_cmd_update_impl`、`_cmd_update_check`、`_cmd_update_pip`、`_update_via_zip`（位于 `intellect_cli/main.py` / `cli.py`）及其同文件普通函数调用的传递闭包；只做静态 AST，动态 `importlib.import_module` 不可见。
  - `--write` 重写 `tests/fixtures/updater_surface.json`（当前 fixture：tags 10 个，entries 67 条；重新计算为 69 条，新增 `v0.7.5` 带来的 2 条）。
- **当前基线**：`tests/ci/test_updater_surface.py` → 1 failed, 6 passed；失败信息：`release tags entered the support window but are not in the frozen surface — regenerate via scripts/audit_updater_surface.py --write: ['v0.7.5']`。
- **发现**：`tests/ci/test_version_carriers.py` 的 discovery 扫描会跳过 `tests` 目录（`DISCOVERY_SKIP_DIRS` 含 `tests`），因此测试资产与 fixture 中出现版本号不会触发 carrier 误报；但 `docs/` 不在跳过范围，本轮 `docs/` 手册不得写入当前版本字面量。

### 2.2 F-02：Lint / Windows footguns

- **CI 入口**：`.github/workflows/lint.yml` 的 `windows-footguns` job（name: `Windows footguns (blocking)`，第 241–259 行）：
  - checkout → setup-python 3.11 → `python scripts/check-windows-footguns.py --all`，无 `|| true` / `--exit-zero` 掩码。
  - 同 workflow 其余 job（ruff enforcement、credential raw-read gate、uv lock freshness、ruff + ty diff）在本次 run 全部成功。
- **检查器**：`scripts/check-windows-footguns.py`
  - 扫描全部 `.py`（排除 `.venv`/`target`/`node_modules` 等目录与二进制/锁文件后缀），`--all` 为全仓；退出码 0（无命中）或 1（有未豁免命中）。
  - 规则包含 `[bare os.getuid / os.geteuid / os.getgid]`；修复提示：用 `getpass.getuser()` 或 `hasattr(os, 'getuid')` 做平台门控。
  - 豁免机制：同行 `# windows-footgun: ok` 预期豁免；或代码行包含 guard hint（如 `hasattr(os,`、`getattr(os,`、`hasattr(signal,`、`getattr(signal,`、`shutil.which(`、`sys.platform` 判断等）降低误报。
  - 检查器自身与 `CONTRIBUTING.md` 被排除扫描；`gateway/` 不在排除范围。
- **缺陷位置**：`gateway/control_socket.py`
  - `_peer_uid(conn)`（第 332 行起）：POSIX `SO_PEERCRED` / macOS `getpeereid` 获取 peer uid；不可用返回 `None`。
  - `_peer_allowed(conn)`（第 370 行起）：`_peer_uid` 为 `None` 时返回 `True`（无法验证即放行）；否则 `try: expected = os.getuid() except Exception: return True`，随后比较 uid。
  - `_serve_connection`（第 397 行）在读取请求前调用 `_peer_allowed(conn)`。
  - 第 376 行 `expected = os.getuid()` 是唯一被拦截的行；该调用在 `try/except Exception` 内，Windows 上 `os.getuid` 缺失会抛 `AttributeError` 并被捕获返回 `True`，运行期不会崩，但阻塞静态门禁。
- **引入来源**：`gateway/control_socket.py` 最近一次修改是 `3fd9221`（发布链首笔）；该提交起 Lint 的 `Windows footguns` 即失败（已核对 run `52685642370` 的日志，命中同一行），非 `3095fc0`/版本号提交引入。
- **现有测试**：`tests/gateway/test_control_socket_hardening.py` 覆盖 0700 父目录、symlink 拒绝、总 deadline、`_peer_uid` 不匹配拒绝（同 UID 放行）、`_peer_uid` 不可用仍服务；尚无「`os.getuid` 不存在时 fail-open」的直接用例。
- **当前基线**：`.venv/bin/python scripts/check-windows-footguns.py --all` → 扫描 744 个文件，命中 1 个 footgun（`gateway/control_socket.py:376`），退出码 1。

### 2.3 F-03：Rust CI / 供应链审计

- **CI 入口**：`.github/workflows/rust-ci.yml`（push main / PR 且 `rust-core/**` 或 workflow 自身变更时触发）5 个 job：
  1. `rust-unit`：`cargo test --no-default-features -- --test-threads=1` + 至少 84 个测试断言。
  2. `rust-full`：构建 PyO3 release wheel。
  3. `rust-python-verify`：绑定握手、parity、sandbox、AST、token 验证。
  4. `cargo-audit`（第 279–289 行）：`cargo install cargo-audit --locked` → `cd rust-core && cargo audit`。
  5. `cargo-deny`（第 291–301 行）：`cargo install cargo-deny --locked` → `cd rust-core && cargo deny check`。
- **Gitee 镜像**：`.gitee/workflows/rust-ci.yml` 同样运行 `cargo test --no-default-features -- --test-threads=1`、`cargo audit`。
- **依赖与配置**：
  - `rust-core/Cargo.toml` 第 25 行：`serde_json = "1"`；其余直接依赖为 `pyo3`、`rusqlite`、`serde`、`serde_yaml` 等。
  - `rust-core/Cargo.lock`：`serde_json` 版本 `1.0.150`，且 `serde_json` 只被 `intellect-community-core` 直接依赖（`cargo tree -i serde_json --locked` 已确认）。
  - `rust-core/deny.toml`：`[advisories] unmaintained = "all"`，`ignore` 仅列 `RUSTSEC-2024-0449`（unsafe-libyaml 不再维护，非漏洞、无安全升级）。
  - 全仓仅 `rust-core/Cargo.toml` 一处声明 `serde_json`；无其它 lock/依赖文件固定该 crate。
- **漏洞详情**（RustSec，2026-12-07 发布；已核对 rustsec.org 页面）：
  - `RUSTSEC-2026-0649`：`serde_json` RawValue 从 Map 反序列化时跳过校验；修复 `>=1.0.157`。
  - `RUSTSEC-2026-0650`：`serde_json` 解析 Value 可栈溢出（DoS）；修复 `>=1.0.157`。
  - `RUSTSEC-2026-0659`：bool 作为 map key 时非 UTF-8 错误消息未定义行为；修复 `>=1.0.156`。
  - 三者在当前 lockfile 上均命中 `1.0.150`。
- **当前基线**：
  - `cargo update -p serde_json --dry-run` → 可更新 `1.0.150 -> 1.0.157`（仅此 1 个包）。
  - `cd rust-core && cargo deny check advisories` → 失败，列出 RUSTSEC-2026-0649/0650/0659（`advisories FAILED`），退出码 1。
  - 本地环境已装 `cargo-deny`，正在后台安装 `cargo-audit` 以做与 CI 一致的复验。
- **Nix 影响评估**：`nix/` 目录与 Nix workflow 只覆盖 Python/TUI npm 依赖，未引用 `rust-core`/`cargo`/`maturin`；`nix-lockfile-fix.yml` 仅刷新 `ui-tui` npm hash。更新 `rust-core/Cargo.lock` 不会改变 Nix 固定输出哈希，无需 Nix hash bot 介入。
- **Rust 本地环境**：macOS，cargo/rustc `1.96.0`，`cargo-deny` 已安装；`cargo-audit 0.23.0` 安装中（`cargo install cargo-audit --locked`）；无 nix。local `.venv` 的已编译扩展仍是 0.7.4（Python 包装期望 0.7.5，导入时会有版本不匹配 warning），与本次门禁修复无关，属本机旧构建产物。

## 3. 真实运行库 / 验证通道

- 本次没有浏览器 UI 交互；R1（真实 UI）、R2（文件上传夹具）、R4（跨模块目标页断言）不适用，按 CLI/CI 真实命令等价执行并在报告「受限注记」中说明。
- **门禁真源**：GitHub Actions 上 `main` 的 `Tests`、`Lint (ruff + ty)`、`Rust CI` 三个 workflow（另有 Nix、CodeQL、Security Scan 等非阻塞观察项）。
- **本地等价命令**（与 CI 对齐）：
  - F-01：`scripts/run_tests.sh tests/ci/test_updater_surface.py`；修复后加跑 `tests/scripts/test_version_carriers.py`。
  - F-02：`.venv/bin/python scripts/check-windows-footguns.py --all`；修复后加跑 `tests/gateway/test_control_socket_hardening.py`、`tests/gateway/test_control_socket.py`、`tests/gateway/test_control_socket_drain.py`。
  - F-03：`cd rust-core && cargo update -p serde_json`、`cargo test --no-default-features -- --test-threads=1`、`cargo deny check`、`cargo audit`（待 cargo-audit 装好后）。
- **部署/生效真源**：提交推送到 `github` 与 `origin`（Gitee）后，以 GitHub Actions 新 run 的最终状态验收；不以本地结果替代远端结论。注意 `scripts/run_tests.sh` 会改写 `test_durations.json`，每轮结束若仅用于缓存须 `git checkout -- test_durations.json`，避免混入提交。

## 4. 交付物与约束

- 九步产物统一放 `tests/e2e-tests/`（`outline/`、`cases/post-release-ci-gates/`、`spec/`、`results/post-release-ci-gates/`、`reports/`）；行为手册按约定放 `docs/post-release-ci-gates-manual.md`。
- 不新增第三处依赖：F-01 只重写 fixture；F-02 只改 `gateway/control_socket.py` 并补回归用例；F-03 只更新 `rust-core/Cargo.lock`（`serde_json = "1"` 已兼容 1.0.157，不新增 Cargo.toml 约束）。
- 不改动发布 tag / Release / Gitee 状态，不触碰 Docker、GitHub App、Gitee 产物等范围外事项。
- 提交顺序：F-01、F-02 → F-03；提交前 `git diff --check`，提交后推 `github` + `origin` 双远端。
- 版本号字面量只允许出现在 `tests/e2e-tests/` 资产中（该目录被 carrier discovery 跳过）；`docs/` 手册与源码注释不写当前版本号。

## 5. 风险与预判

1. **F-01 fixture 重新生成会新增 2 条冻结条目**：必须通过 `test_frozen_names_import_on_the_current_tree`，确认当前树仍提供这些名字（否则需评估是否 shim；先看实际 diff）。
2. **F-01 每次晋级新 tag 后都会复现**：这是发布链的固有后置步骤；本次先按规范刷新 fixture，报告中给出是否加自动化 bot 的建议，不擅自扩大范围。
3. **F-02 选择 `getattr(os, "getuid", None)` 而非豁免注释**：更符合文件既有「无法验证即放行」语义，同时消除静态命中；需补一条 `os.getuid` 缺失时 fail-open 的回归测试。
4. **F-03 只更新 lockfile**：`cargo update -p serde_json --dry-run` 已确认仅 1 个包变动；本地全量 `cargo deny check` 与 `cargo audit` 复验通过后再推送，避免只修一个 advisory。
5. **远端 CI 耗时**：Tests 约 7 分钟（6 shards）、Lint 约 1 分钟、Rust CI 约 5–8 分钟；推送后需要轮询到全部完成，不能以本地通过代替。
6. **文件写入冲突**：仅本次新增/修改的文件；`test_durations.json` 为本机测试缓存副作用需还原；`cargo install` 只写 `~/.cargo`，不影响仓库。

## 6. 调研结论

三项缺陷互相独立、范围清晰、修复面小；均可本地复现与验证，其中 F-03 有确定的修复版本（`serde_json 1.0.157`）。可按用户指定顺序（先 1、2，后 3）实施，并在推送后以远端 `Tests`、`Lint`、`Rust CI` 全绿作为最终验收。

# CI 门禁维护手册（发布后回绿）

> 面向：发布负责人、值班维护者、提交 CI 修复的开发者。
> 适用范围：`main` 分支的 **Tests（更新器懒加载面冻结）**、**Lint（Windows 跨平台隐患）**、**Rust CI（供应链审计）** 三条门禁。
> 关联方案：[post-release-ci-gates-spec.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/post-release-ci-gates-spec.md)
> 关联报告：[REPORT-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md)

## 1. 三条门禁分别守护什么

| 门禁 | 一句话业务目标 | 失败意味着什么 | 谁需要关心 |
|---|---|---|---|
| **更新器懒加载面冻结（Tests）** | 旧版本安装里的 `intellect update` 在替换新代码树后，仍能导入它依赖的全部模块与函数 | 新版本删改/重命名了更新路径上的模块或函数，老用户升级可能中途失败 | 发布负责人、改 `intellect_cli/main.py` / `cli.py` 的开发者 |
| **Windows 跨平台隐患（Lint）** | 防止 POSIX-only 的系统调用让 Windows 用户导入即崩或运行时报错 | 某行代码在 Windows 上不存在对应 API，属于阻塞级静态缺陷 | 所有提交 Python 代码的开发者、评审者 |
| **Rust 供应链审计（Rust CI）** | 依赖树里不能有已知安全漏洞、禁用来源或不允许的许可证 | 当前锁定的第三方 crate 存在已公开漏洞，需要升级或给出明确的处置 | 维护 `rust-core/` 依赖的开发者、发布负责人 |

三条门禁都是 **阻塞式** 的：在 `main` 上任意一条为红，视为 `main` 未回绿，需要在后续提交修复；本次修复目标就是让三条同时转绿。

## 2. 术语表

| 术语 | 说明 |
|---|---|
| **支持窗口（support window）** | 更新器兼容承诺覆盖的发布 tag 集合。规则：最近 12 个月内创建的 SemVer tag；不足 3 个时取最新 3 个。 |
| **冻结 fixture** | `tests/fixtures/updater_surface.json`，记录支持窗口内更新入口所依赖的模块与函数名，是行为契约，不是可随意回退的快照。 |
| **更新入口** | `intellect_cli/main.py` 与 `cli.py` 中的 `cmd_update`、`_cmd_update_impl`、`_cmd_update_check`、`_cmd_update_pip`、`_update_via_zip`，以及它们在**同文件内**普通函数调用的传递闭包。 |
| **退回/收回（shim）** | 为兼容旧更新器而保留的别名导出，例如模块级 `__getattr__` 重导出旧名字。 |
| **footgun** | 在 Windows 上会静默失败或崩溃的跨平台隐患写法（如裸用 `os.getuid()`）。 |
| **guard hint / 豁免标记** | 检查器认可的显式平台判断（如 `getattr(os, ...)`、`hasattr(os, ...)`、`sys.platform` 判断）；或同行 `# windows-footgun: ok` 的有意豁免注释。 |
| **advisory / RUSTSEC** | RustSec 漏洞公告与编号。advisory 可能标记漏洞、不再维护、yanked 等类别；只有漏洞类会直接阻塞。 |
| **lockfile 锁定** | `rust-core/Cargo.lock` 中记录的精确版本；升级依赖后必须提交该文件，CI 才会使用新版本。 |
| **门禁真源** | GitHub Actions 在 `main` 上运行的 workflow 结果，是最终验收依据；本地通过仅作为推送前预检。 |

## 3. 功能一：更新器懒加载面冻结检查（Tests）

### 3.1 入口与触发

- **自动触发**：推送到 `main` 或 PR 时，`Tests` workflow 的 6 个 shard 会运行 `tests/ci/test_updater_surface.py`（通常落在 `test (1)`）。`test` job 的 checkout 显式设置 `fetch-tags: true`，确保支持窗口检查能看到发布 tag；若 tags 不可见，测试会以“support window is empty”失败而不是空通过。
- **直接入口**：`scripts/run_tests.sh tests/ci/test_updater_surface.py`。
- **冻结面生成/更新工具**：`.venv/bin/python scripts/audit_updater_surface.py`（只查看）与 `--write`（重写 fixture）。

### 3.2 操作步骤

1. **看失败提示**：若失败信息写着 `release tags entered the support window but are not in the frozen surface`，说明有发布 tag（例如刚晋级的新 tag）进入窗口但尚未写入冻结面。正常情况下晋级 final tag 时 release-gate 的 Promote job 会自动刷新并提交；只有自动步骤失败、手工创建 tag 或调整窗口规则时才需要手工执行下面步骤。
2. **本地复现**：
   ```bash
   scripts/run_tests.sh tests/ci/test_updater_surface.py
   ```
3. **重新生成冻结面**（仅在确认窗口变化为预期时）：
   ```bash
   .venv/bin/python scripts/audit_updater_surface.py --write
   git diff -- tests/fixtures/updater_surface.json
   ```
   检查 diff 是否只包含新 tag 与其带来的条目变化；确认没有意外丢 tag 或丢冻结名。
4. **回归验证**：
   ```bash
   scripts/run_tests.sh tests/ci/test_updater_surface.py tests/scripts/test_version_carriers.py
   git checkout -- test_durations.json  # 还原测试缓存副作用
   ```
5. **提交**：连同 fixture 与必要的说明一起提交，推送到 `github` 与 `origin`，等待 `Tests` 全绿。

### 3.3 预期结果

- 正常：`test_updater_surface.py` 全部通过；`tests/scripts/test_version_carriers.py` 无未知版本载体；`Tests` workflow 6 个 shard 全部成功。
- 失败时的三种典型提示与含义：

| 失败提示 | 含义 | 处置 |
|---|---|---|
| `release tags entered the support window but are not in the frozen surface: [...]` | 有发布 tag 进入窗口但 fixture 未覆盖 | 按 3.2 步骤重新生成 fixture；不要在未确认情况下改窗口规则 |
| `frozen updater names broke on the current tree` | 支持窗口内某个旧更新器依赖的模块/函数在当前树已不存在 | **保留兼容 shim**（别名导出）恢复导入；确需移除时按发布 runbook 走最小版本支持策略，并同步说明 |
| `every frozen entry failed to import` / fixture 为空 | 冻结面整体不可校验或文件损坏 | 检查 fixture 是否被误删、环境依赖是否缺失；重新生成并复核 diff |

### 3.4 注意事项与边界

- `audit_updater_surface.py --write` 按 **git tag 指向的提交内容**计算冻结面（`git show <tag>:<file>`），不读取工作区未提交代码；因此必须先提交代码改动再晋级/生成 tag，生成后复核 diff。
- `--write` 末尾的 current-tree 导入检查只是信息性提示，不会因失败而改变退出码；真正拦截导入失败的是 `tests/ci/test_updater_surface.py::test_frozen_names_import_on_the_current_tree`，所以生成后必须跑测试。
- fixture 是 **行为契约**：允许新增懒加载依赖（不会失败），但删除/重命名冻结名会失败。
- 静态 AST 审计看不到 `importlib.import_module(...)` 等动态导入；重命名相关模块前需人工 grep 动态导入。
- 不要用「手工缩小窗口」来绕过新 tag；窗口规则与 `rule` 字段受测试保护。
- 发布晋级后本检查**会**因新 tag 进入窗口而需要一次 fixture 刷新；release-gate 的 Promote job 现已自动完成该步骤（运行 `python3 scripts/audit_updater_surface.py --write`，仅提交 `tests/fixtures/updater_surface.json`，推送失败会重试）。若该步失败或手工创建 tag，按 §3.2 手工刷新并提交。
- 测试依赖本地 git tag 可见性：`Tests` `test` job 已显式 `fetch-tags: true`；本地浅克隆若无 tags，`test_fixture_covers_the_support_window` 的“support window is empty”断言会失败并提示补抓 tags，不要忽略该提示。

## 4. 功能二：Windows 跨平台隐患排查（Lint）

### 4.1 入口与触发

- **自动触发**：`.github/workflows/lint.yml` 的 `windows-footguns` job，执行 `python scripts/check-windows-footguns.py --all`。
- **本地入口**：
  - 全仓：`.venv/bin/python scripts/check-windows-footguns.py --all`
  - 指定文件/目录：`.venv/bin/python scripts/check-windows-footguns.py gateway/control_socket.py`
  - 对比分支：`.venv/bin/python scripts/check-windows-footguns.py --diff main`

### 4.2 操作步骤（发现命中时）

1. **确认命中内容**：输出会给出 `文件:行号: [规则]`、源码行与修复提示。
2. **优先修代码**：用检查器提示的平台安全写法，例如：
   - 缺少 `os.getuid` 等 POSIX 接口时：`getuid = getattr(os, "getuid", None)`，缺失即走「无法验证」的安全分支；
   - 平台门控：`if hasattr(os, "setsid"): ...`、`getattr(signal, "SIGKILL", signal.SIGTERM)`、`sys.platform` 判断。
3. **确属有意豁免时**：在同一行末尾写 `# windows-footgun: ok` 并附原因（例如「仅 POSIX 分支调用」）；评审时需能说明为何 Windows 不可达。
4. **复验**：
   ```bash
   .venv/bin/python scripts/check-windows-footguns.py --all
   ```
   预期退出码 0、输出无未豁免命中；同时运行相关单测（本次为 `tests/gateway/test_control_socket_hardening.py`）。
5. **不得**删除/掩盖 CI 中的检查步骤；`test_lint_config.py` 会断言该步骤存在且未被 `|| true`、`--exit-zero` 掩码。

### 4.3 预期结果与错误路径

- 正常：全仓扫描 0 个未豁免 footgun，退出码 0；Lint workflow 5 个 job 全绿。
- 错误路径：

| 现象 | 原因 | 处置 |
|---|---|---|
| 退出码 1，列出 1 条命中 | 存在未修复或未豁免的平台隐患 | 修代码；确属有意再加豁免标记 |
| 修复提示与运行期实际表现不一致 | 例如调用被 `try/except` 包裹、Windows 实际可达性低 | 仍应消除静态命中：改为显式安全写法或带理由豁免，而不是忽略门禁 |
| 误报且无法改代码 | 第三方生成代码等 | 加入检查器既有排除清单需评审；一般优先用同行豁免标记并写清原因 |

### 4.4 安全边界：Windows 与不可验证 peer

- `gateway/control_socket.py` 的 peer UID 校验在 Linux 用 `SO_PEERCRED`、macOS/BSD 用 `getpeereid`；Windows 没有这两种接口也没有 `os.getuid`，`_peer_uid` 返回 `None`、`_peer_allowed` 按「无法验证即放行」处理（已有测试 `test_peer_allowed_when_getuid_unavailable_is_fail_open` 固化）。
- 因此 Windows 上控制 socket 的访问控制依赖 `INTELLECT_HOME`（socket 所在目录）的 ACL，而不是 UID 比较；请将 `INTELLECT_HOME` 放在仅当前用户可访问的位置。若需跨用户隔离，应改用带显式用户 DACL 的命名管道/等价机制，并在 Windows 实机验证目录 ACL。
- 同样地，`getuid()` 调用抛异常时保持 fail-open（`_peer_allowed` 不崩溃也不误拒）；这是既有契约，修改该函数时须同步更新对应测试。

## 5. 功能三：Rust 供应链审计（Rust CI）

### 5.1 入口与触发

- **自动触发**：`rust-core/**` 或 `.github/workflows/rust-ci.yml` 变更推送到 `main` / PR 时，`Rust CI` 运行 5 个 job：`rust-unit`、`rust-full`、`rust-python-verify`、`cargo-audit`、`cargo-deny`。
- **本地入口**：
  ```bash
  cd rust-core
  cargo audit          # 漏洞公告扫描（RUSTSEC advisory DB）
  cargo deny check     # 漏洞 + bans + licenses + sources 综合检查
  cargo test --no-default-features -- --test-threads=1
  ```

### 5.2 操作步骤（发现漏洞）

1. **记录现状**：保存 `cargo deny check` / `cargo audit` 的漏洞 ID、受影响 crate 版本与修复版本；确认是直接依赖还是传递依赖（`cargo tree -i <crate> --locked`）。
2. **升级依赖**：
   - 若 `Cargo.toml` 的版本约束已允许修复版本（例如 `serde_json = "1.0.157"`），只需更新 lockfile：
     ```bash
     cd rust-core
     cargo update -p serde_json
     ```
   - 先用 `--dry-run` 确认只更新目标包：
     ```bash
     cargo update -p serde_json --dry-run
     ```
   - 若约束不允许，再调整 `Cargo.toml` 的最低版本并同步 lockfile。
3. **验证**：
   ```bash
   cd rust-core
   cargo test --no-default-features -- --test-threads=1
   cargo deny check
   cargo audit
   ```
   检查 `Cargo.lock` diff 只含目标依赖升级（不夹带无关升级）。
4. **提交与观察**：提交 `rust-core/Cargo.lock`（必要时含 `Cargo.toml`），推送 `github` + `origin`，等待 `Rust CI` 5 个 job 全绿（含 Gitee 镜像按自身配置触发）。

### 5.3 预期结果与错误路径

- 正常：`cargo deny check` 输出 `advisories ok, bans ok, licenses ok, sources ok`；`cargo audit` 退出 0，无未豁免漏洞；`cargo test` 全部通过。
- 错误路径：

| 现象 | 含义 | 处置 |
|---|---|---|
| `advisories FAILED` / `cargo audit` 报 `vulnerabilities found` | 锁定的依赖命中漏洞公告 | 升级到公告给出的修复版本；不得直接忽略有修复版本的漏洞 |
| 公告为 `unmaintained` 且无安全修复 | 依赖停止维护，非漏洞 | 可在 `rust-core/deny.toml` 的 `ignore` 中**带原因注释**显式记录（当前白名单：`RUSTSEC-2024-0449` unsafe-libyaml；待 `serde_yaml` 迁移后移除），并在评审中说明迁移计划 |
| `bans` / `licenses` / `sources` 失败 | 重复版本、许可证不在白名单、非允许来源 | 按 `deny.toml` 规则处理并评审；不要为过门禁随意扩大 allow 列表 |
| `cargo update` 后 `Cargo.lock` 出现大量无关改动 | 解析范围过宽 | 用 `-p <crate>` 收紧；必要时 `--precise <version>`；复核 diff |

## 6. 发布后门禁回绿标准操作流程（SOP）

1. **看 Red 列表**：打开 `main` 最近一次提交对应的 `Tests`、`Lint`、`Rust CI` 运行结果，记录失败 job 与日志。
2. **本地复现**：按第 3/4/5 节对应入口执行，保存基线日志到 `tests/e2e-tests/results/<模块>/`。
3. **定位与修复**：只修当前门禁失败范围；每项修复配一个可复验的命令或测试。
4. **本地预检**：相关测试 + 静态检查 + `git diff --check`；确保 `test_durations.json` 等缓存副作用已还原。
5. **提交**：一项修复一个提交（或清晰分组），commit message 说明门禁与根因。
6. **推送**：`github` 与 `origin` 双远端同步到 `main`。
7. **远端验收**：等待新 run 全部完成，确认失败 job 转绿；**本地绿 ≠ 远端绿**。若远端仍有失败，读取日志继续修复，不修改历史/强推。
8. **收尾**：把基线/修复后日志、报告、手册链接归档；更新项目记忆。

## 7. 判定口径（完成标准）

- `Tests`：6 个 shard 全绿（含 `test (1)` 的 `test_updater_surface.py`）。
- `Lint (ruff + ty)`：`Windows footguns (blocking)` 及其余 4 个 job 全绿。
- `Rust CI`：5 个 job 全绿（`rust-unit`、`rust-full`、`rust-python-verify`、`cargo-audit`、`cargo-deny`）。
- 工作区干净，本地与双远端 `main` 一致；修复只涉及门禁范围，不夹带无关改动。

## 8. 常见问题

- **为什么刚发完版 Tests 就红了？** 新晋级 tag 进入支持窗口，fixture 必须把新 tag 纳入。release-gate Promote 现在会自动刷新并提交 fixture；若自动步骤失败或手工发布 tag，按第 3 节刷新即可。若提示 `support window is empty`，说明 checkout 没抓到 tags（检查 `fetch-tags: true`）。
- **为什么 `cargo-deny` 过了但 `cargo-audit` 挂了（或反之）？** 两者数据源与策略不同：`cargo-audit` 聚焦漏洞公告；`cargo-deny` 还查许可证、禁用来源、重复版本。必须两者都绿（CI 分别执行）。
- **能直接加 `ignore` 让门禁变绿吗？** 只有在公告无可用修复且风险已评估（例如 unmaintained）时，才在 `deny.toml` 带原因记录；有修复版本的漏洞必须升级。
- **可以给 Windows footgun 步骤加 `|| true` 吗？** 不可以。该步骤是 blocking 门禁，`tests/test_lint_config.py` 会阻断这种掩码。
- **Nix 构建会受 Rust lockfile 影响吗？** 当前 Nix 只覆盖 Python/TUI npm 依赖，不构建 `rust-core`，因此 `Cargo.lock` 升级不需要 Nix hash 刷新；若未来 Nix 接入 Rust 构建，需要重新评估。
- **`serde_json` 的修复版本如何防止回退？** `Cargo.toml` 已显式要求 `serde_json = "1.0.157"`（Cargo caret 语义等价 `>=1.0.157,<2`），`Cargo.lock` 固定实际解析版本；重建 lockfile 或更新依赖时都不会掉回受影响的 `1.0.150`。

## 9. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-12-30 | 初版：基于一次正式发布后三条门禁红灯的修复交付编写 |
| 2026-12-30 | 评审整改：Promote 自动刷新 fixture、Tests 显式抓 tags 与窗口断言、控制 socket Windows/peer 安全边界说明、`serde_json` 最低版本与 `RUSTSEC-2024-0449` 白名单说明 |

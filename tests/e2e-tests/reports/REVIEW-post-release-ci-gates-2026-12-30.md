# 代码质量与安全评审报告（post-release-ci-gates 增量）

> 评审日期：2026-12-30
> 评审对象：`3095fc0..766fc5f`（v0.7.5 发布后 CI 门禁修复增量，7 个提交、55 个文件；代码主体为 updater fixture、`gateway/control_socket.py`、控制 socket 测试、`rust-core/Cargo.lock`，其余为九步交付文档与证据日志）
> 基线：`main` = `766fc5f`；已发布 `v0.7.5`（tag/Release 未变）
> 评审性质：**只读评审**。未修改生产代码、既有文档/日志，未改动 git 历史或远端状态；本报告为唯一新增文件。
> 相关产物：[修复报告](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md)、[门禁手册](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)、[Spec](/Users/simon/workspace/intellect-agent/tests/e2e-tests/spec/post-release-ci-gates-spec.md)、[项目记忆](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-memory.md)、[上一轮全量评审](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REVIEW-code-quality-security-2026-12-30.md)
> **修复进展（2026-12-30 整改）**：P2-1、P2-2、P3-1、P3-2、P3-3、P3-4、P3-5 已修复；P2-3 已补代码注释/手册安全边界说明（运行语义不变，Windows 实机 ACL 验证保留）；P3-6 记录为既有接受风险。处置明细、验证结果与受限注记见 [REPORT-post-release-ci-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-review-fixes-2026-12-30.md)（整改提交 `20487e7`）。

## 1. 结论摘要

**P0：0 项；P1：0 项。** 未发现本轮新引入的认证绕过、越权、命令/代码执行、依赖投毒或数据破坏路径。三个修复提交均为最小化改动：fixture 由官方工具重生成且只增不删；`_peer_allowed` 只把既有 `try/except` 语义显式化（POSIX 行为不变）；`Cargo.lock` 只升级 `serde_json` 一个包且校验和与 crates.io 官方值一致。

| 级别 | 数量 | 概述 |
|---|---|---|
| P2 | 3 | 晋级后 updater fixture 仍靠人工刷新且 runbook 未记录；Tests CI 未显式抓取 tags，支持窗口门禁依赖隐式环境；Windows/不可验证 peer 的 control socket 访问边界为 fail-open（既有设计） |
| P3 | 6 | 修复报告统计数字错误；D4 证据日志与“工作区干净”结论不一致；证据日志强制入库且含本地绝对路径/触发额外 CI；`getuid()` 异常分支/Windows 实机缺测试；`Cargo.toml` 未提升修复版本下限；`unsafe-libyaml` unmaintained 告警仍在白名单（既存） |

**总体判断**：本轮代码修复**质量良好、可以接受**；代码审查与远端三门禁（Tests / Lint / Rust CI）均已通过，证据链可追溯。剩余问题集中在**发布流程自动化与门禁可重复性**（P2-1/P2-2）、**既有 Windows 安全边界**（P2-3）以及**文档与证据卫生**（P3），不阻塞本轮发布或代码合入，建议作为下一批维护项处理。

## 2. 评审范围与方法

- **范围**：`git diff 3095fc0..766fc5f` 全部 55 个文件；重点逐行审查 4 个代码/数据文件（`tests/fixtures/updater_surface.json`、`gateway/control_socket.py`、`tests/gateway/test_control_socket_hardening.py`、`rust-core/Cargo.lock`）及其调用链（`scripts/audit_updater_surface.py`、`scripts/check-windows-footguns.py`、`scripts/version_carriers.py`、`tests/ci/test_updater_surface.py`、`intellect_constants.py::secure_parent_dir`、workflows）。v0.7.5 之前的大批次改动由上一轮评审覆盖，不在本次重复。
- **已执行**：
  - 核对 `git diff`、提交边界、证据 `.diff` 与真实提交 diff 一致性（3 份全部一致）；
  - 重读 control socket 的 UID 获取/判定/权限收紧全链路（Linux `SO_PEERCRED`、macOS/B SD `getpeereid`、Windows 路径、`umask`/`chmod`/`secure_parent_dir`）；
  - 核对 RustSec 公告、`Cargo.lock` diff、crates.io 官方校验和（`debc07d7854b58dfc9e9b75c1ed833dbc8fa7e5a1458fc0c7e33d217567eb9cc` 一致）、`deny.toml` 策略；
  - 证书/密钥/Token/带签名 URL/邮箱等敏感信息模式扫描（新增 55 文件 + 35 份 `.log`）：未发现凭据、私钥、Token 或签名 URL；发现 15 处本地绝对路径（见 P3-3）；
  - 63 条新增 Markdown 本地链接存在性检查：0 缺失；
  - 对支持窗口测试做浅克隆（`--no-tags --depth=1`）行为推演/局部复现；检查 Actions `test (1)` 日志中的 checkout 参数；
  - 复核远端 run `52751007186` / `52751007155` / `52751007215` 及后续文档提交的 run 记录、远端内容反查日志；
  - 复核上一轮修复报告、手册、Spec、用例表内部一致性与计数。
- **未执行（评审限制）**：
  - 未重跑全量测试套件、未重建 Rust wheel；采用本地定向验证 + 远端 CI 结果作为证据（本地定向：updater 7 passed、版本载体 15 passed、控制 socket 49 passed、lint config 6 passed、`cargo test` 202 passed、`cargo deny check` 全 ok、`cargo audit` exit 0）；
  - 无 Windows 实机，Windows 控制 socket 权限/ACL 行为未实测；
  - 未做外部渗透测试、容器扫描或全仓依赖审计；未重新拉取远端最新咨询库（使用当日 cargo-deny 缓存快照，远端 `cargo-audit` 已联网通过）；
  - 不覆盖 Docker/Gitee 发布产物、GitHub App/Docker Hub secrets 等上一轮遗留项。

## 3. P2 发现

### P2-1 晋级后 updater fixture 刷新仍是人工后置步骤，runbook 未记录，下一次正式发布 main Tests 大概率再次变红

- **位置**：[release-gate.yml](/Users/simon/workspace/intellect-agent/.github/workflows/release-gate.yml#L65-L125)（Promote job 只打 final tag/移 stable，不刷新 fixture）、[test_updater_surface.py](/Users/simon/workspace/intellect-agent/tests/ci/test_updater_surface.py#L55-L66)、[audit_updater_surface.py](/Users/simon/workspace/intellect-agent/scripts/audit_updater_surface.py#L57-L96)、[AGENTS.md](/Users/simon/workspace/intellect-agent/AGENTS.md#L388-L396)、[release-chain-manual.md](/Users/simon/workspace/intellect-agent/docs/release-chain-manual.md#L64-L65)。
- **问题**：支持窗口由**本地 git tags 的 creatordate** 动态计算。release gate 在 `vX.Y.Z` tag 创建前运行，因此当次 gate 通过；Promote 创建 final tag 后，新 tag 立即进入窗口，fixture 必然缺项，main 的 Tests 随即变红。本轮 F-01 正是这一机制（`baseline-A1-updater-surface.log` 捕获 `missing ['v0.7.5']`），修复提交 `f663d0f` 只是事后刷新。`AGENTS.md:395-396` 仍写「只在有意修改支持窗口时才重生成 fixture」，`docs/release-chain-manual.md:64-65` 也没有「晋级后刷新」步骤；只有新增的 `docs/post-release-ci-gates-manual.md` 与项目记忆提到该操作。
- **影响**：每次正式发布都会消耗一次「发布后 main 红灯 → 手工修复」流程；若值班者未按新手册操作，main Tests 会长期红，甚至让后续发布者误以为有回归。属于**流程/质量门禁设计缺口**，非本轮代码错误。
- **建议**：
  1. 在 Promote job 成功后增加自动提交/机器人（复用 `nix-lockfile-fix.yml` 的 bot 模式）执行 `scripts/audit_updater_surface.py --write` 并推送 main；或在 gate 中生成包含目标版本（预期 final tag）的 fixture；
  2. 同步更新 `AGENTS.md` 与 `docs/release-chain-manual.md` 的发布链步骤，明确「晋级后必须刷新 fixture」；
  3. 增加回归：在 Promote 流程测试中断言 tag 创建后 fixture 自动覆盖，或加一个 release 后自动检查。
- **来源**：既有发布链设计（RL-03）；本轮修复仅消除当前红灯。

### P2-2 Tests CI 未显式获取 git tags，支持窗口门禁依赖隐式环境状态

- **位置**：[tests.yml](/Users/simon/workspace/intellect-agent/.github/workflows/tests.yml#L84-L95)（`test` job 的 `actions/checkout` 未设置 `fetch-depth`/`fetch-tags`；`Run tests` 在 L144）、[test_updater_surface.py](/Users/simon/workspace/intellect-agent/tests/ci/test_updater_surface.py#L55-L66)、[test_updater_surface.py](/Users/simon/workspace/intellect-agent/tests/ci/test_updater_surface.py#L96-L105)、[audit_updater_surface.py](/Users/simon/workspace/intellect-agent/scripts/audit_updater_surface.py#L57-L96)。
- **问题**：`support_window()` 依赖 `git tag --sort=-creatordate` 读取本地 tag；但 Tests workflow 的 checkout 使用默认 `fetch-depth: 1` / `fetch-tags: false`，GitHub Actions 日志（run `52751007186` 的 `test (1)` Checkout 步骤）显示实际命令为 `git fetch --no-tags ... --depth=1 origin +<sha>:refs/remotes/origin/main`。评审本地以相同参数构造 GitHub 浅克隆时 `git tag` 为 0 个、`support_window()` 返回 `[]`：此时 `test_fixture_covers_the_support_window`（只检查 `expected - recorded`）会**空通过**，只有 `test_support_window_rule_pins_the_contract` 的 `assert tags` 会因无 tag 报错。
- **对照实测**：线上 run `52751007186` 的 `test_updater_surface.py` 7/7 通过（含 `test_support_window_rule_pins_the_contract`），且旧 run `52695592188` 确实捕获了缺失 `v0.7.5`；说明当前 runner 实际提供了 tag（来源未在 workflow 中声明）。但这使门禁依赖 checkout/runner 的隐式行为：若未来 runner Git、checkout 参数或 PR merge-ref 检出方式变化，可能退化为部分 tag/无 tag，覆盖检查不再可信。
- **影响**：门禁可靠性/可移植性风险；不会直接造成安全事故，但可能漏掉旧支持窗口 tag 的兼容性回归（例如只拉到最近若干 tag 时，`expected - recorded` 不报缺失的旧 tag）。
- **建议**：
  1. 在 Tests 的 `test` job（以及任何运行 `test_updater_surface.py` 的 job）显式设置 `fetch-depth: 0` 或 `fetch-tags: true`（成本仅为数秒的 tag 抓取）；
  2. 在测试中增加窗口完整性断言（例如对照 `git ls-remote --tags` 或 fixture 中的窗口规则/`min_tags`，至少断言支持窗口非空且最近 N 个 SemVer tag 均在其中）；
  3. 在 `audit_updater_surface.py` 文档与 runbook 说明该测试对 tag 的依赖，避免本地浅克隆/CI 变更引入假绿。
- **来源**：既有 RL-03 实现与 CI 配置；本轮新增/更新的 fixture 依赖同一路径。

### P2-3 Windows/不可验证 peer 的 control socket 访问控制为 fail-open，Windows 的 POSIX 权限语义也不保证（既有边界，本轮显式化）

- **位置**：[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L332-L367)（`_peer_uid`：Linux `SO_PEERCRED` / macOS `getpeereid`，不可用返回 `None`）、[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L370-L391)（`_peer_allowed`：`uid is None`、`getuid is None`、`getuid()` 异常均 `return True`）、[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L472-L521)（`umask 0o177`、`secure_parent_dir`）、[intellect_constants.py](/Users/simon/workspace/intellect-agent/intellect_constants.py#L304-L321)（仅 `os.chmod(0o700)`）、[test_control_socket_hardening.py](/Users/simon/workspace/intellect-agent/tests/gateway/test_control_socket_hardening.py#L136-L140)（新测试固化 fail-open 语义）。
- **问题**：POSIX 上有同 UID 对端校验；Windows 上 `_peer_uid` 恒返回 `None`（且无 `os.getuid`），因此 `_peer_allowed` 恒放行；`os.umask`/`os.chmod(0o700/0600)` 的 POSIX mode 语义在 Windows 上不等价于 ACL 强制（实际保护退化为 `INTELLECT_HOME` 目录继承 ACL）。若用户把 `INTELLECT_HOME` 放在共享目录或 ACL 宽松位置，同机其他用户可能连接控制 socket，执行 `identify`/`status`/`drain-request`/`drain-cancel`（可造成 gateway 拒绝新回合的本地 DoS 或读取运行状态）。
- **定性**：**既有设计边界，非本轮引入**；本轮 `8205065` 仅把原 `try/except` 行为改为显式 `getattr` 分支且未改变任何平台的放行/拒绝结果，POSIX 行为逐分支等价；新增测试把该语义固定下来。评审指出是因为它直接位于本轮修改函数内，且门禁修复后容易让人误以为“peer 校验已完成”。
- **建议**：
  1. 在 Windows 上验证 `ControlSocketServer` 的 socket/目录实际 ACL；若不满足仅当前用户可访问，改用带显式用户 SID DACL 的命名管道或等价机制；
  2. 至少在手册/威胁模型中明确「Windows 下不校验 peer UID，安全性依赖目录 ACL」，并补 Windows 实机/平台测试；
  3. 若产品不承诺 Windows 上 gateway control socket 安全隔离，也可显式禁用 Windows control socket 或加显式配置开关。
- **来源**：既有 `3fd9221` control socket hardening；本轮修改区域。

## 4. P3 发现

### P3-1 修复报告内部统计数字错误（23 vs 20）

- **位置**：[REPORT-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md#L65)。
- **问题**：写「共 23 条用例/检查项（A 4、B 5、C 6、D 5）」，但 4+5+6+5=**20**；用例文件本身也只有 A1–A4、B1–B5、C1–C6、D1–D5。属报告笔误，不影响测试结果。
- **建议**：改为 20（或统一为「20 条用例 + 2 组补充重跑」，并核对全文其他计数）。

### P3-2 D4 证据日志与“工作区干净”结论不一致，且未归档最终 HEAD 快照

- **位置**：[post-D4-git-state.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-D4-git-state.log#L7-L10)、[修复报告](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md) §2 D4 行与 §4.3。
- **问题**：报告 D4 结论为「本地/双远端 main 一致；工作区干净」，但所引用的 `post-D4-git-state.log` 捕获于 `0dbad38` 时点，日志中明确有 `M tests/e2e-tests/outline/release-chain-memory.md`、`?? tests/e2e-tests/outline/post-release-ci-gates-memory.md` 两条未提交状态，且 HEAD 是 `0dbad38` 而非最终 `766fc5f`。最终干净状态是后续交互式校验的结论，未固化到该证据文件。
- **影响**：证据可信度/可审计性；不改变最终仓库实际干净的事实（评审已复核 `git status --short` 为空、本地与双远端均为 `766fc5f`）。
- **建议**：在最终 HEAD 上重新生成 `post-D4-git-state.log`（含 `git status --porcelain` 空输出、`git rev-parse HEAD`、双远端 main、tag 对象），并让报告链接指向该最终版本；若保留旧快照，注明采集时点与未提交文件原因。

### P3-3 证据 `.log` 强制入库、含本地绝对路径，并额外触发完整 CI

- **位置**：[.gitignore](/Users/simon/workspace/intellect-agent/.gitignore#L23)（`*.log`）、`tests/e2e-tests/results/post-release-ci-gates/`（35 份 `.log`、总计 106 KB）、例：`post-C4-cargo-audit.log`（`/Users/simon/.cargo/...`）、`baseline-A1-updater-surface.log`（`/Users/simon/workspace/...`）、`post-C2-version-check.log`。
- **问题**：
  1. 35 份证据日志被 `git add -f` 强制绕过 `.gitignore` 的 `*.log` 规则入库；虽先例存在（如 `tests/e2e-tests/results/code-review-fixes/regression-batch*.log` 已跟踪），但默认忽略规则被绕过，后续若照此模式批量提交日志，误带 Token/凭据/本地路径的风险上升；
  2. 评审扫描发现 **15 处 `/Users/simon/...` 绝对路径**（分布在 9 份日志：baseline-A1、baseline-C1-*、post-A2、post-C2、post-C3、post-C4、post-C5 等），泄露本地用户名/目录结构；未发现 Token、私钥、带签名 URL、邮箱等；
  3. 因 `.log` 未命中 `paths-ignore: '**/*.md'`，`785463d`、`2b989c5` 两次证据/回填提交各触发一轮完整 Tests（约 6m32s、6m40s）与 Lint；`0dbad38` 已跑过一次，存在明显 CI 资源浪费。
- **建议**：
  1. 提交前对日志做路径脱敏（`/Users/<user>`、`/home/runner/...` → 占位符）或只提交聚合摘要/关键断言片段；
  2. 以显式 `.gitignore` 例外（如 `!tests/e2e-tests/results/**/post-*.log`）替代 `git add -f`，或在 `AGENTS.md`/评审清单中强制日志脱敏检查；
  3. 证据日志文件名避开会触发 `Tests`/`Lint` 的路径或改为 `.md`/附件/CI artifact，减少无意义的完整门禁重跑；若保留 `.log`，应在流程上预期并接受重跑。

### P3-4 新增测试未覆盖 `getuid()` 抛异常分支与真实 Windows 路径

- **位置**：[control_socket.py](/Users/simon/workspace/intellect-agent/gateway/control_socket.py#L375-L384)（两个 fail-open 分支：`getuid is None` 与 `getuid()` 抛异常）、[test_control_socket_hardening.py](/Users/simon/workspace/intellect-agent/tests/gateway/test_control_socket_hardening.py#L136-L140)。
- **问题**：新测试 `test_peer_allowed_when_getuid_unavailable_is_fail_open` 只覆盖 `os.getuid` 属性缺失；`getuid()` 调用抛异常（`except Exception: return True`）及真实 Windows 执行路径无测试。现有测试里的 `test_peer_uid_unavailable_still_serves` 只测 `_peer_uid` 返回 `None`。
- **影响**：低；两条分支目前逻辑简单且保守，但未来改动可能破坏其中一条而不被发现。
- **建议**：补 `monkeypatch.setattr(os, "getuid", lambda: (_ for _ in ()).throw(RuntimeError()))` 断言放行；对 Windows 平台增加 `pytest.mark.skipif`/平台条件测试或在 Windows CI lane 运行控制 socket 测试。

### P3-5 `serde_json` 仅在 lockfile 锁定修复版本，`Cargo.toml` 未提升最低版本

- **位置**：[rust-core/Cargo.lock](/Users/simon/workspace/intellect-agent/rust-core/Cargo.lock#L511-L513)（1.0.157）、[rust-core/Cargo.toml](/Users/simon/workspace/intellect-agent/rust-core/Cargo.toml#L25)（`serde_json = "1"`）。
- **说明**：Cargo.lock 是构建真源，本轮 `cargo update -p serde_json` 已验证只升这一个包，且 1.0.157 的 checksum 与 crates.io 官方值一致；当前构建/CI 均使用修复版本。风险在于重新解析依赖（删除/重建 lockfile）或人工 `--precise` 降级时，`Cargo.toml` 的 `"1"` 不阻止回退到受影响版本（如 1.0.150）。
- **建议**：按仓库 Cargo 风格将直接依赖最低版本显式写为 `serde_json = ">=1.0.157,<2"`（或 `"1.0.157"`），与新安全基线对齐；非阻塞（低风险加固）。

### P3-6 `unsafe-libyaml` unmaintained 告警仍在白名单（既有接受风险）

- **位置**：[rust-core/deny.toml](/Users/simon/workspace/intellect-agent/rust-core/deny.toml#L22-L29)（`RUSTSEC-2024-0449`）、[post-C4-cargo-audit.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/post-C4-cargo-audit.log)（`warning: 1 allowed warning found`）。
- **说明**：该告警非漏洞（unmaintained，无修复版本），已由 `deny.toml` 带原因注释接受；`cargo audit` / `cargo deny` 均通过。没有新引入问题，但从供应链长期安全看仍有迁移需求（serde_yaml → 纯 Rust 替代），建议列入技术债跟踪而非本轮修复。

## 5. 已复核通过项（正向结论）

| 检查项 | 结果 |
|---|---|
| 最小化与范围控制 | 代码变更仅 4 个文件：fixture、`_peer_allowed` 守卫、1 个回归测试、1 个 lockfile 包；未改 workflow/Cargo.toml/deny.toml/版本载体/tag/Release |
| F-01 fixture 语义 | 由官方脚本生成；tags 10→11、entries 67→69；**移除条目 0**、旧 tag 保留、`rule` 逐字段不变；新增 2 条为 `intellect_cli.gateway` drain 入口；当前树全部可导入 |
| F-02 `_peer_allowed` 逻辑 | `getattr(os,"getuid",None)` 不改变 POSIX 行为；无 `getuid` 或异常时仍 fail-open（与修改前 `try/except` 等价）；调用点未变；未使用 `# windows-footgun: ok` 豁免；ruff / `py_compile` 通过；footgun `--all` 0/744 |
| F-02 测试 | 新测试 `test_peer_allowed_when_getuid_unavailable_is_fail_open` 直击缺失属性场景；既有 mismatch/same-UID/unavailable 测试不回归（控制 socket 三文件 49 passed，hardening 5→6） |
| F-03 依赖升级 | `cargo update -p serde_json --dry-run` 与实跑一致：仅 `1.0.150→1.0.157`；`Cargo.lock` 仅 version+checksum 两行；checksum 与 crates.io 1.0.157 官方值一致；`cargo deny check` 四项全 ok；`cargo test --no-default-features` 202 passed；远端 `cargo-audit`/`cargo-deny`/`rust-full`/`rust-python-verify` 全 success |
| 证据一致性 | 3 份证据 `.diff`（fixture/control_socket/Cargo.lock）与对应提交的实际 diff 完全一致；远端内容反查确认三处修复已落到 `785463d` |
| 链接与文档结构 | 新增/修改 Markdown 共 63 条本地链接全部可达；手册 ↔ 用例 ↔ 实测矩阵基本一致（除 P3-1 计数、P3-2 快照时点） |
| 敏感信息 | 对新增文本与 35 份日志扫描 Token/API key/私钥/带签名 URL/邮箱：**0 命中**；仅本地绝对路径问题（P3-3） |
| 远端门禁 | `0dbad38`：Tests `52751007186` success、Lint `52751007155` success、Rust CI `52751007215` success；`785463d`、`2b989c5` 的 Tests/Lint 复跑 success；`v0.7.5` tag/Release 与 `stable` 未受影响 |
| 既有 fmt 漂移 | `cargo fmt --check` 在 `rust-core/src/backend.rs` 等处有既有漂移（非本轮引入、非 CI 门禁）；仅提示，不纳入本轮缺陷 |

## 6. 处理建议与优先级

| 顺序 | 项 | 类型 | 建议动作 |
|---|---|---|---|
| 1 | P2-1 | 流程/质量 | 晋级后自动刷新 updater fixture + 更新 `AGENTS.md`/`release-chain-manual.md` |
| 2 | P2-2 | 测试可靠性 | Tests job 显式 `fetch-depth: 0`/`fetch-tags: true`；补窗口完整性断言 |
| 3 | P3-1、P3-2 | 文档/证据 | 修正 23→20；重采最终 HEAD 的 D4 证据并更新链接 |
| 4 | P3-3 | 证据卫生 | 脱敏绝对路径；用 `.gitignore` 显式例外替代强制入库；避免日志触发整轮 CI |
| 5 | P3-4、P3-5、P3-6 | 加固 | 补异常分支测试；评估 Cargo 下限；规划 unsafe-libyaml 迁移 |
| — | P2-3 | 既有安全边界 | 先在 Windows 实机验证 ACL；必要时引入命名管道 DACL/显式禁用或文档化威胁模型 |

## 7. 九步式闭环说明（本次评审自身）

- 评审输入：代码 diff、测试/构建日志、CI 运行记录、九步交付文档与证据；未更改代码或既有产物。
- 评审输出：本报告（结论、P2/P3 发现、正向复核、处理建议、限制说明）。
- 证据/命令可复跑：`git diff 3095fc0..766fc5f`、`git diff <parent> <commit> -- <file>` 对照 `results/...` 中 `.diff`、`gh run view ...` 对照 `post-D*.log`、`grep -rn '/Users/simon' tests/e2e-tests/results/post-release-ci-gates/`、`git ls-files tests/e2e-tests/results/post-release-ci-gates | wc -l`。
- 结论：**建议接受本轮修复**；P2/P3 项按上表另行安排，不阻塞。

## 8. 评审限制

- 未对 v0.7.5 之前的大批次（`3fd9221` 等）重做全量评审（见上一轮 REVIEW）。
- 未在 Windows/macOS 实机执行 control socket peer 校验与权限测试；P2-3 的 Windows 影响为基于源码与平台语义的风险判断，需实机验证。
- 未重跑完整测试套件；本地验证与远端 CI 运行结果已相互印证，但远端 runs 采用 GitHub-hosted runner 结果，评审未独立复现每个 job。
- CI tag 来源的具体机制尚未定位（checkout 日志为 `--no-tags`，但线上测试通过且能捕获新 tag）；P2-2 基于配置/日志/浅克隆行为提出可重复性风险，建议显式化后复测。
- `cargo audit` 本地使用 cargo-deny 缓存快照（R6-4）；远端 `cargo-audit` job 已联网通过，未重新拉取最新公告库。
- 本报告不构成完整安全审计；未做渗透测试、容器镜像扫描、依赖许可证逐项复核或全仓 SAST。

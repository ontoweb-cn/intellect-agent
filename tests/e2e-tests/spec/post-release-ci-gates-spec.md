# post-release-ci-gates Spec（缺陷清单、修复方案与回归矩阵）

> 日期：2026-12-30
> 基线：`main` = `3095fc0`；已发布 tag `v0.7.5`
> 调研：[post-release-ci-gates-research.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates-research.md)
> 手册：[post-release-ci-gates-manual.md](/Users/simon/workspace/intellect-agent/docs/post-release-ci-gates-manual.md)
> 大纲：[post-release-ci-gates.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/outline/post-release-ci-gates.md)
> 报告：[REPORT-post-release-ci-gates-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-post-release-ci-gates-2026-12-30.md)

## 1. 背景与批准门

v0.7.5 已正常发布；发布后 `main` 上三条非发布门禁仍红（Tests / Lint / Rust CI）。用户明确指示：

> 「调用九步交付技能实施：先修 1、2（都是一行/一条命令级的改动，可立刻让 Tests 和 Lint 回绿），再处理 3（依赖升级）」

本 spec 为步骤 5→6 的 **Spec 批准门** 产物：缺陷清单、修复方案、取舍、验证与回滚均已列明。用户已预先授权按「先 1、2，再 3」顺序实施，批准门视为通过；后续连续执行至完成，不再中途确认。

## 2. 缺陷清单（步骤 5 实测）

| 编号 | 缺陷 | 基线证据 | 根因 | 严重度 |
|---|---|---|---|---|
| F-01 | Tests `test (1)` 失败：updater 支持窗口缺 `v0.7.5` | [baseline-A1-updater-surface.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-A1-updater-surface.log)：`1 failed, 6 passed`；断言 `['v0.7.5']` | 晋级 tag `v0.7.5` 创建后进入 12 个月支持窗口；`tests/fixtures/updater_surface.json`（10 tags / 67 entries）尚未纳入 | P0（阻塞 main Tests） |
| F-02 | Lint `Windows footguns (blocking)` 失败 | [baseline-B1-footguns.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-B1-footguns.log)：744 文件扫描命中 1 条，`gateway/control_socket.py:376: [bare os.getuid / os.geteuid / os.getgid]`，退出码 1 | `_peer_allowed()` 直接引用 `os.getuid()`；运行期虽在 `try/except Exception` 内、Windows 不会崩，但静态 blocking 规则命中 | P0（阻塞 main Lint） |
| F-03 | Rust CI `cargo-audit` + `cargo-deny` 失败：3 个 RustSec 漏洞 | [baseline-C1-cargo-deny.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-C1-cargo-deny.log)：`advisories FAILED`；[baseline-C1-cargo-audit.log](/Users/simon/workspace/intellect-agent/tests/e2e-tests/results/post-release-ci-gates/baseline-C1-cargo-audit.log)：`error: 3 vulnerabilities found!` | `rust-core/Cargo.lock` 锁定 `serde_json 1.0.150`；命中 RUSTSEC-2026-0649 / -0650（修复 `>=1.0.157`）与 -0659（修复 `>=1.0.156`） | P0（阻塞 main Rust CI；供应链安全） |

补充基线事实：

- A4（版本载体 discovery）基线通过：`unknown: []`，`test_version_carriers.py` 全部通过。
- B4/B5 相关测试基线 54 passed（hardening 5、control_socket 10、drain 33、lint_config 6）。
- C2 更新预演基线：`cargo update -p serde_json --dry-run` → `Updating serde_json v1.0.150 -> v1.0.157`（仅 1 个包）。
- F-02 自 `3fd9221` 起即存在，非版本提交引入；F-01 是晋级 tag 后的预期后置步骤；F-03 在 `ae0f7ae` run 上已存在，`3095fc0` 只改 YAML 未重跑 Rust CI。

## 3. 修复方案（含取舍）

### F-01：按官方工具刷新冻结面

- **方案**：在包含本地 tag `v0.7.5` 的仓库上执行 `.venv/bin/python scripts/audit_updater_surface.py --write`，重写 `tests/fixtures/updater_surface.json`；随后用 `tests/ci/test_updater_surface.py` 验证冻结名导入与窗口覆盖。
- **预期变更**：tags 10 → 11（增 `v0.7.5`）；entries 67 → 69（新增 2 条由 `v0.7.5` 更新入口引入的冻结名）；`rule` 不变（`window_months=12`、`min_tags=3`）。
- **取舍**：
  - 不手工改 fixture 或缩小窗口（会删支持承诺，且被 `rule` 校验/评审禁止）。
  - 不新增 shim：当前树仍提供所有冻结名（若 `test_frozen_names_import_on_the_current_tree` 失败再评估）。
  - 是否顺带加「发布后自动刷新 fixture」bot：超出本轮范围，作为遗留建议写入报告，不擅自实现。

### F-02：`_peer_allowed` 显式平台门控 + 回归测试

- **方案**：`gateway/control_socket.py::_peer_allowed` 将裸 `os.getuid()` 改为：
  ```python
  getuid = getattr(os, "getuid", None)
  if getuid is None:
      return True
  try:
      expected = getuid()
  except Exception:
      return True
  ```
  保持既有语义：无法验证 peer UID 时放行（与 `_peer_uid` 返回 `None` 时一致），POSIX 上行为不变。同步在 `tests/gateway/test_control_socket_hardening.py` 新增 `test_peer_allowed_when_getuid_unavailable_is_fail_open`：`monkeypatch` 删除 `os.getuid`、`_peer_uid` 返回非 `None`，断言 `_peer_allowed` 返回 `True` 不抛异常。
- **取舍**：
  - 不采用 `# windows-footgun: ok` 纯豁免：虽最小，但保留裸调用；显式 `getattr` 同时满足检查器 guard hint 与运行期语义，语义更清晰，也符合脚本修复提示。
  - 不让 Windows 走拒绝分支：既有契约是「无法验证即放行」，改动会改变 POSIX/Windows 行为边界，不在本轮范围。
  - 新增回归测试 1 条，确保门控缺失时不会反而抛异常；测试文件基线 5 → 6 条。

### F-03：`serde_json` 锁定升级到 1.0.157

- **方案**：`cd rust-core && cargo update -p serde_json`，只更新 `rust-core/Cargo.lock` 中 `serde_json`（1.0.150 → 1.0.157）及其 checksum；`Cargo.toml` 的 `serde_json = "1"` 已允许该版本，不改 `Cargo.toml`，不改 `deny.toml` 忽略清单。
- **验证**：`cargo update -p serde_json --dry-run`（变更范围预演）→ `cargo test --no-default-features -- --test-threads=1`（rust-unit，>=84 测试）→ `cargo deny check`（advisories/bans/licenses/sources）→ `cargo audit`；远端 `Rust CI` 5 jobs（含 `rust-full`/`rust-python-verify`）全绿。
- **取舍**：
  - 不新增 `ignore`：三个公告均有修复版本，按仓库策略必须升级。
  - 不把 `Cargo.toml` 提升到 `"1.0.157"`：现有约束已解析到修复版本；避免夹带未请求的依赖策略变更。
  - 不升级其它 crate：`--dry-run` 显示仅 `serde_json` 一个包变动；最小化 diff。
  - Nix 无 Rust 构建耦合（已核实），无需 Nix hash 刷新。

## 4. 影响文件与提交计划

| 提交 | 内容 | 文件（预期） |
|---|---|---|
| 1 | `fix(ci): refresh updater surface fixture for v0.7.5` | `tests/fixtures/updater_surface.json` |
| 2 | `fix(lint): guard os.getuid in control socket peer check` | `gateway/control_socket.py`、`tests/gateway/test_control_socket_hardening.py` |
| 3 | `fix(rust): bump serde_json to 1.0.157 for RustSec advisories` | `rust-core/Cargo.lock` |
| 4（可并入 1–3 之后） | `docs(delivery): post-release CI gate nine-step artifacts` | `docs/post-release-ci-gates-manual.md`、`tests/e2e-tests/{outline,cases,spec,results,reports}/...` |

- 推送：`git push github main` 与 `git push origin main`（Gitee），并保持本地 `main` 跟踪 `github/main`。
- **不触碰**：`v0.7.5` tag 对象与指向、`stable` 分支、GitHub Release、Docker/Gitee 产物、`AGENTS.md` 版本号、任何版本载体。

## 5. 验收矩阵

| 验收项 | 用例 | 通过条件 |
|---|---|---|
| fixture 覆盖窗口且规则不变 | A2、A3 | tags 含 `v0.7.5`；entries 69；`test_updater_surface.py` 7 passed |
| 冻结名当前树可导入 | A3 | 7 tests 全过（含 `test_frozen_names_import_on_the_current_tree`） |
| 版本载体无误报 | A4 | `unknown: []`；`test_version_carriers.py` 全过 |
| footgun 清零且无掩码 | B2、B5 | `--all` exit 0；未加豁免注释；`test_lint_config.py` 全过 |
| peer 校验语义保持 + 新边界 | B3、B4 | 新增 1 测试通过；控制 socket 三个文件全过（hardening 6） |
| 漏洞修复且 lockfile 最小 | C1、C2、C3、C4 | `serde_json 1.0.157`；仅 1 包 diff；`cargo deny check` 全 ok；`cargo audit` 无漏洞 |
| Rust 单测不回归 | C5 | `cargo test --no-default-features -- --test-threads=1` 全过；测试数 >=84 |
| Rust 扩展/Python 级验证 | C6、D3 | 远端 `rust-full`、`rust-python-verify` success |
| 远端门禁全绿 | D1、D2、D3 | 推送后 `Tests`（6 shards）、`Lint`（5 jobs）、`Rust CI`（5 jobs）全 success |
| 仓库状态与范围 | D4、D5 | 双远端同 HEAD、工作区干净、无范围外改动；其它 workflow 如实记录 |

## 6. 风险、缓解与回滚

| 风险 | 缓解 |
|---|---|
| fixture 新增 2 条冻结名包含当前树已不存在的名字 | 先审查 `audit --write` diff；`test_frozen_names_import_on_the_current_tree` 验证；必要时补 shim（预期不需要） |
| 修改 `control_socket.py` 破坏 peer 校验 | 保持原语义；重跑 hardening/control_socket/drain 共 54+ 测试；新增缺失 `getuid` 边界用例 |
| `cargo update` 夹带其它依赖升级或引入失败 | 先 `--dry-run`；核对 `Cargo.lock` diff 仅 1 包；跑 `cargo test`/`cargo deny`/`cargo audit` |
| 本地 `cargo audit` 无法拉取 advisory DB（实测 GitHub 拉取超时） | 使用 cargo-deny 当日缓存快照 `--db ... --no-fetch --stale` 复现并记录 R6；CI 使用独立联网环境拉取最新库验收 |
| 远端耗时/失败 | 推送后轮询三个 workflow 全部 job；失败则读日志继续修，不强推/不改历史；不以本地通过替代远端 |
| 文档触发版本载体误报 | 手册不含当前版本字面量；`test_version_carriers.py` + `discover_unknown_carriers` 复检 |
| 测试缓存副作用 | 每轮 `git checkout -- test_durations.json`，提交前检查 `git status` |

**回滚**：本轮仅新增 3 个修复提交与文档资产；如需回滚，按提交逆序 `git revert`（不改写已发布 tag/Release）。回滚 F-03 会使 Rust CI 重新报警，不建议单独回滚。

## 7. 明确不在本轮范围

- Docker 镜像 `v0.7.5` 补发、Docker Hub / GitHub App secrets 配置。
- Gitee Release 产物核验、post-release smoke 重跑（`3095fc0` 修复的实跑验证）。
- 其它非门禁失败（如 Lint/Rust CI 之外的历史项）与发布流程自动化改造（updater fixture 自动刷新 bot 仅列为建议）。
- 修改版本号、tag、Release、stable 分支或任何发布状态。

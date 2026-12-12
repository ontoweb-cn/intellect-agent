# 发布链批次 — 修复/实现 Spec（步骤 5/6 门）

## 背景与授权

来源：`docs/plans/2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md` 批次 1「发布链」（RL-01/02/03），25 项裁决已定。用户 2026-12-12 指令「调用九步交付技能实施批次 1」作为执行范围授权；本 spec 记录基线缺陷、方案取舍与验收，不阻塞执行（沿 2026-11-27 先例）。

## 基线缺陷（步骤 5 探针确认，见 results/release-chain/baseline-probe.txt）

| ID | 级别 | 描述 | 证据 |
|---|---|---|---|
| D-RLC-01 | P1 | 发版手改 19 文件；除 ACP manifest 外无一致性门禁（当前 19/19 一致，缺的是门） | P1 探针 |
| D-RLC-02/03 | P1 | 无认领门；认领会落在 npm 比 nix 哈希新的提交上；tag 先公开后构建 | 静态 + CI 记录 |
| D-RLC-04 | P1 | tests.yml / gitee-release.yml 无 workflow_call；publish job 无条件执行 | 文件 |
| D-RLC-06 | P1 | 更新入口 43 条惰性导入无冻结保护 | P2 探针（v0.7.3 = 43） |
| D-RLC-07 | P1 | `_cmd_update_pip` 在 `check_via_pypi()→None` 时仍执行升级（且再升级 rust 包） | P4 探针 |
| D-RLC-08 | P2 | `recommended_update_command_for_method("pip")` 无条件给 PyPI 命令 | P5 探针 |
| D-RLC-05/09 | P2/P3 | 无 mirror 子命令；maintainer-release.md 载体表过时 | 静态 |

## 方案与取舍

1. **RL-01**：新建 `scripts/version_carriers.py`（载体表 + `check_consistency`/`discover`/`apply_bump`，正则按锚定位替换、不整体重生成 lockfile；每载体记录期望命中数，0 命中且新值已到位视为已应用=幂等，否则报错）。`scripts/release_semver.py` 的 `plan`/`apply` 驱动它；`apply` 后本机有 nix 才跑 `nix run .#fix-lockfiles -- --apply`。测试：真树一致性 + 发现式检查（白名单：egg-info、`docs/plans/`、`webui/quartz/_quartz/package-lock.json`、`intellect_cli/__init__.py` 字面量）+ 临时树 apply 单测。
2. **RL-02**：`release_semver.py` 加 `claim/status/abandon/mirror/verify-promotion`。claim 四项校验（远端 main 祖先、载体一致、工作区净、lockfile 时间戳 ≤ tui.nix）；rc 附注标签只推 GitHub；mirror 前核对 gitee main 含目标提交。CI：`release-gate.yml`（`rc.*-v*` 触发）调 `tests.yml`（新增 workflow_call）+ 自带 nix lane（无 continue-on-error）+ 调 `gitee-release.yml`（新增 workflow_call，`publish: false`，publish 与 release-smoke 用 `event != 'workflow_call' || inputs.publish == true` 门住，push/dispatch 行为不变；`smoke-test` 的 needs 改挂构建 job）+ `promote` job（App token 模式照 `nix-lockfile-fix.yml:58-73`；先跑 `verify-promotion` 三项复核再打最终 tag 并强推 `stable`）。取舍：App token 能否触发下游 workflow 未实测（计划 §七 已登记），门-1 演练验证；测试用本地路径远端的临时 git 仓离线跑真 git。
3. **RL-03**：`scripts/audit_updater_surface.py`（AST 收集 5 入口的导入 + 一层调用图；标签窗口=近 12 个月 SemVer 全量、不足 3 取 3）→ `tests/fixtures/updater_surface.json`；`tests/ci/test_updater_surface.py` 逐项 import 检查 + 标签覆盖检查（不做整档快照对比，避免 change-detector；新增名字不红、删名才红，符合冻结语义）。pip 修正：`_cmd_update_pip` 开头查 `check_via_pypi`，None → 说明 + exit 1，不执行任何升级；0/1 → 现状行为。`recommended_update_command_for_method("pip")`：uv tool 保持，其余返回 `intellect update`（通用入口自行路由）。既有 `test_uv_tool_update.py` 的期望与 mock 面随之更新（属行为修正，非测试腐化）。

## 验收（步骤 8 回归门）

1. `tests/scripts/test_version_carriers.py`、`tests/scripts/test_release_gate.py`、`tests/ci/test_updater_surface.py` 全绿。
2. `tests/intellect_cli/`（uv_tool_update、banner_pip_update、managed_installs、cmd_update 系）零新增失败。
3. 临时克隆 E2E：`apply --bump patch` → 一致性测试绿 → `uv lock --check`、`cargo metadata --locked` 通过；claim→abandon→再 claim 生命周期走通（本地路径远端）。
4. `scripts/run_tests.sh tests/scripts tests/ci tests/intellect_cli -q` 全绿；ruff 对新改文件零告警。

## 风险

- `gitee-release.yml` 改 `on:`/`env:`/needs 必须保持 tag-push 行为不变（用例 TC-RLC-05 静态断言）。
- 真仓库不执行 apply/claim/push 的破坏性路径；演示只在临时克隆。
- 新测试文件较重（真实 git 操作、 intellect_cli 导入），进分片后由 CI-04 的权重机制均衡，不在本批处理。

# 发布链批次 — 九步交付报告

- 日期：2026-12-12
- 模块：release-chain（RL-01 版本载体、RL-02 rc 发布门、RL-03 更新器兼容面）
- 计划来源：`docs/plans/2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md` 批次 1，25 项裁决已定
- 执行方式：九步交付法（用户指令「调用九步交付技能实施批次 1」作为范围授权；Spec 见 `spec/release-chain-spec.md`）

## 1. 结论摘要

| 缺陷/改进 | 修复 | 验收证据 |
|---|---|---|
| D-RLC-01 发版手改 19 文件、无一致性门禁 | `scripts/version_carriers.py`（19 载体表 + 一致性/发现式检查 + 幂等改写）+ `release_semver.py plan/apply`（`--bump` 相对 / `--to` 绝对）+ `test_version_carriers.py` 14 测 | TC-RLC-01/02；临时克隆 apply→测试绿→`uv lock --check`、`cargo metadata --locked` 通过（e2e-tc02.txt） |
| D-RLC-02/03/04 无发布门；tag 先公开后构建 | `release_semver.py claim/status/abandon/mirror/verify-promotion` + `.github/workflows/release-gate.yml`（三 lane：tests.yml 复用、nix 硬门、gitee-release 复用 publish=false；App token 晋级）+ `tests.yml`/`gitee-release.yml` 增 `workflow_call` + `test_release_gate.py` 24 测 | TC-RLC-03/04/05；E2E 生命周期：claim→abandon→rc.2 递进→verify-promotion→mirror（e2e-tc03.txt） |
| D-RLC-05/09 无 mirror；载体文档过时 | `mirror --tag`（先核对 gitee main 含目标提交与附注标签） | E2E 拒绝路径 + 成功路径各一次；maintainer-release.md 载体表已更正并指向载体表 |
| D-RLC-06 更新入口 43 条惰性导入无保护 | `scripts/audit_updater_surface.py`（窗口=近 12 个月 SemVer 全量、不足 3 取 3；同文件调用闭包）+ `tests/fixtures/updater_surface.json`（9 tag、67 条）+ `tests/ci/test_updater_surface.py` 7 测 + `intellect_constants.py` 惰性 `__getattr__` shim | TC-RLC-06；冻结测试在无 shim 的克隆里**当场抓住**缺失常量，补 shim 后 7/7 绿（e2e-part3.txt） |
| D-RLC-07 pip 路径 PyPI 不可达仍升级 | `_cmd_update_pip` 先查 `check_via_pypi()`，None → 提示 + exit 1，不执行任何升级；0/1 行为不变 | TC-RLC-07 + 修复前后探针对比（0 次 vs 1 次 subprocess 调用，baseline-probe.txt） |
| D-RLC-08 推荐命令指向不存在的 PyPI 包 | uv-tool 安装保持 `uv tool upgrade`；其余返回 `intellect update` | 探针 P5 修复后输出 `intellect update` |

新增/变更测试合计：**14 + 24 + 7 + 5 = 50 个新测试**；受影响既有套件（uv_tool_update、cmd_update、pip_install_detection、managed_installs、banner_pip_update、update_check、cmd_update_docker、release_acp_registry、run_tests_parallel_no_isolate、registry_manifest）全部通过。终回归：11 文件 131 测 + 3 文件 11 测，0 失败（step8-regression.log）。

## 2. 用例执行结果

| 用例 | 结果 | 证据 |
|---|---|---|
| TC-RLC-01 载体一致性基线 | PASS | step8-regression.log（real-tree 3 测） |
| TC-RLC-02 plan/apply 临时克隆 | PASS | e2e-tc02.txt（dry 不写文件；apply 全改；同 `--to` 重跑 nothing-to-do；`--bump` 每次进一格） |
| TC-RLC-03 claim 生命周期 | PASS | e2e-tc03.txt（干净 bare 上 claim→status 列出→abandon→rc.2→verify-promotion→远端标签清单） |
| TC-RLC-04 tag glob 安全 | PASS | baseline-probe.txt P3 + glob 单测 |
| TC-RLC-05 门禁 workflow 接线（静态） | PASS | step8-regression.log |
| TC-RLC-06 更新面审计与冻结 | PASS | TC-RLC-06.txt（计划补写）+ step8-regression.log |
| TC-RLC-07 pip PyPI 守卫 | PASS | step8-regression.log + 探针对比 |
| TC-RLC-08 推荐命令路由 | PASS | step8-regression.log（含回归注记：旧期望系有意变更） |

## 3. 交付物

### 代码
- `scripts/version_carriers.py`（新）、`scripts/release_semver.py`（新）、`scripts/audit_updater_surface.py`（新）
- `intellect_cli/main.py`（pip 守卫）、`intellect_cli/config.py`（推荐命令路由）、`intellect_constants.py`（惰性 shim）
- `.github/workflows/release-gate.yml`（新）、`tests.yml`/`gitee-release.yml`（workflow_call + publish 门 + smoke needs）

### 测试
- `tests/scripts/conftest.py`（载体树 + git 仓夹具）、`test_version_carriers.py`、`test_release_gate.py`
- `tests/ci/test_updater_surface.py`、`tests/fixtures/updater_surface.json`
- `tests/intellect_cli/test_pip_update_pypi_guard.py` + 三个既有测试文件的行为更新（带回归注记）

### 文档
- 用户手册 `docs/release-chain-manual.md`（步骤 2 产物）
- `AGENTS.md` 新增「Release Chain (SemVer)」章节；`docs/packaging/maintainer-release.md` 载体表更正

### 测试资产
- 调研/大纲/用例/夹具/Spec：`tests/e2e-tests/{outline,cases,fixtures,spec}/release-chain*`
- 结果：`tests/e2e-tests/results/release-chain/`（baseline-probe、e2e-tc02/03、e2e-part3、step8-regression.log）

## 4. 受限注记（R6）

1. **门禁真实触发未演练**：release-gate.yml 需要 GitHub 远端与 APP_ID/APP_PRIVATE_KEY；静态接线断言 + fnmatch 替代。门-1（在测试远端完整走 claim→门禁→晋级→abandon 重认领）留待部署演练，同时可实测「App token 推 tag 能否触发下游 workflow」（计划 §七 已登记的未验证假设）。
2. **E2E 的晋级是模拟的**：临时克隆里以手工附注 tag 模拟 CI 晋级；真实晋级逻辑（verify-promotion + 打 tag + stable）在 workflow YAML 与脚本函数里，由单测覆盖。
3. **claim 的 check-then-act 竞态**：单维护者场景接受；权威复核在晋级 job 的 verify-promotion（远端数据）。
4. **config.py 的 6 个 ruff 告警为存量**（已验证 main 上同样存在），非本批引入。
5. **`test_durations.json` 因运行新增测试被 runner 更新**（含本批新文件的耗时），属 runner 既有行为，CI-04 将把该文件移出跟踪。

## 5. 遗留建议

- 门-1 演练时优先实测 App token 触发链；若不触发，晋级后需手动补推或调整 workflow 触发。
- `smoke-test` 的 windows arm 矩阵与 `gate-nix` 仅 Linux 与 nix.yml 现状一致；nix lane 首跑耗时需观察（timeout 30m）。
- `audit_updater_surface.py` 的窗口按 tag creatordate 计算；若未来批量 re-tag 历史版本需重估。
- 后续批次按计划顺序：独立小批（WE-01/02、AR-02）→ 批次 2（CI-04 先行，把 `test_durations.json` 移出跟踪并做稳定分片）。

## 6. 九步闭环声明

调研、手册、手册↔代码双向检视（差异清单 D-RLC-01…09）、大纲/用例/夹具、基线探针执行、Spec、修复（含 E2E 现场发现的 `--bump` 重跑缺陷与 shim 缺失的真实冻结违规）、lint/审查、回归（131+11 测全绿 + 临时克隆 E2E）、报告/归档均完成；受限项按 R6 如实记录，未伪造通过。

## 7. 评审修复记录（2026-12-12，评审意见全收）

质量与安全评审（16 项发现，0 个 P1）后一个提交收完：

- **P2**：Q-R-01 审计脚本调用图语义诚实化为「同文件调用闭包」（docstring、行内注释、fixture `rule` 字段、AGENTS.md 同步，冻结范围不变）；S-R-02 `gate-nix` checkout 补 `persist-credentials: false`（仓库惯例）；Q-R-03 abandon 的 marker 推送失败改为回滚（先推墓碑、后动 rc 标签，失败时本地全量还原）；Q-R-04 abandon 增加「已晋级」守卫（final tag 已兑现的 claim 拒写墓碑）；Q-R-05 mirror 区分「远端无此标签」与「本地同名标签 clobber 被拒」。
- **P3**：S-R-06 git 帮手统一注入 `GIT_TERMINAL_PROMPT=0`（杜绝凭据交互挂起）；Q-R-07 `resolve_version_at` 的裸 ValueError 两处调用点转干净报错；Q-R-08 `plan_bump` 缺载体文件改为报告行（原为裸抛）；Q-R-09 promote 竞态窗口写进 workflow 注释；Q-R-10 最终 tag 消息改多 `-m` 段落（去掉 YAML 缩进）；Q-R-11 手册白名单举例对齐真实 `DISCOVERY_SKIP_*`。
- **P4**：Q-R-12 载体表头注释改写 + 删除死配置 `min_count`；Q-R-13 删除死代码 `acp_manifest_version`；Q-R-14 CRLF 已知局限写进模块 docstring；Q-R-15 `pypi_state` 死变量内联；Q-R-16 头注释措辞改「唯一受认可路径」。

新增回归测试 4 个（promoted 守卫、abandon 回滚、mirror clobber、plan 缺文件），全绿。

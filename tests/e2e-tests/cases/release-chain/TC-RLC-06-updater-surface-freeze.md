# TC-RLC-06 — 更新面审计与冻结（RL-03）

目的：审计脚本对支持窗口（近 12 个月全部 SemVer tag）产出确定清单并写夹具；冻结测试逐项可导入；窗口缩小时测试变红；坏名/坏模块能被检出；平台专属导入在非 Windows 豁免。
前置：`.venv`。优先级：P1；关联手册 §6 / D-RLC-06。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `audit_updater_surface.py`（无 --write） | 9 个 tag、67 条，current-tree check 全过 | `results/release-chain/TC-RLC-06.txt` |
| 2 | `scripts/run_tests.sh tests/ci/test_updater_surface.py` | 7 测全绿 | `results/release-chain/step8-regression.log` |

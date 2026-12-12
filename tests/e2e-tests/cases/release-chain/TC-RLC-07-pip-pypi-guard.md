# TC-RLC-07 — pip 路径在 PyPI 不可达时不升级（RL-03）

目的：`check_via_pypi()→None` 时不执行任何升级命令、退出码 1、提示源码替代；返回 0/1 时行为与现状一致。
前置：mock 传输。优先级：P1；关联手册 §7 / D-RLC-07。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `tests/intellect_cli/test_pip_update_pypi_guard.py` | 5 测全绿 | `results/release-chain/step8-regression.log` |
| 2 | 基线/修复后探针对比（P4 段） | 修复前：升级命令被执行；修复后：无 subprocess 调用 | `results/release-chain/baseline-probe.txt`、`after-fix-probe.txt` |

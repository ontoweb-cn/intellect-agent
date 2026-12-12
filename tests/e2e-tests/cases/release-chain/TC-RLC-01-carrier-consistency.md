# TC-RLC-01 — 载体一致性与发现式检查（RL-01）

目的：当前树上 19 个载体全部与 pyproject 版本一致；发现式扫描没有未登记的版本载体。
前置：真仓库只读；`.venv`。夹具：无（读真实载体）。
优先级：P1；关联手册 §2 / D-RLC-01。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `scripts/run_tests.sh tests/scripts/test_version_carriers.py` | real-tree 三测全绿（一致性=[]、发现=[]、文件齐全） | `results/release-chain/step8-regression.log` |

> R6：修复前基线（无门禁、载体当前一致）见 baseline-probe.txt P1 段。

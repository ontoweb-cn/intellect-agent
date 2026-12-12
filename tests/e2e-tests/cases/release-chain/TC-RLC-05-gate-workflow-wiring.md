# TC-RLC-05 — 门禁 workflow 的 lane 复用与晋级条件（RL-02，静态）

目的：release-gate.yml 由 rc.*-v* 触发；三条 lane（tests.yml 调用 / nix 硬门 / gitee-release 调用 publish=false）；promote 需要 job 全体、含 App token 与 verify-promotion；tests.yml、gitee-release.yml 有 workflow_call 且 push/dispatch 行为不变。
前置：无。优先级：P1；关联手册 §4 / D-RLC-04。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `test_release_gate.py` 的三个 workflow 静态测试 | 全绿 | `results/release-chain/step8-regression.log` |

> R6：门禁真实触发（含 App token 能否联动下游）属门-1 演练，需要测试远端，本批不做。

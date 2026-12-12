# TC-RLC-04 — rc 标签不触发任何发布流水线（RL-02）

目的：`rc.N-vX.Y.Z` 与 `abandoned-rc.*` 不匹配 `v20*`、`v[0-9]*.*`、`v*`；`vX.Y.Z` 恰好匹配 gitee-release 与 docker。前置：无。优先级：P1；关联手册 §4。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `test_release_gate.py` 的 glob 断言（fnmatch，含基线探针 P3） | 全绿 | `results/release-chain/baseline-probe.txt` P3 段 |

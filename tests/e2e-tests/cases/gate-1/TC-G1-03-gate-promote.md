# TC-G1-03 — 门禁三 lane 与晋级

目的：tests 6 分片 + nix（Linux 硬门）+ artifacts/smoke 全绿；promote 复核通过后创建附注 v0.7.4 并新建 stable 指向同提交。
前置：TC-G1-02 的 rc.2。优先级：P1；关联手册 §4。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 轮询 release-gate run 至 completed | 三 lane 全部 success | `results/gate-1/TC-G1-03.txt` |
| 2 | promote job 日志取证 | verify-promotion 通过行；v0.7.4 创建/推送行；stable 推送行 | 同上 |
| 3 | `git ls-remote` 核对 | github 有附注 v0.7.4（cat-file -t = tag）与 stable = 同一 commit | 同上 |

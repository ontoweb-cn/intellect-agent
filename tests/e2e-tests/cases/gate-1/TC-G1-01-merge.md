# TC-G1-01 — 分支合并入 main

目的：4 提交进 main；双远端 main 一致；main 推送触发 tests/nix/lint 等（只读观察，门禁才权威）。
前置：分支已推远端。优先级：P1；关联手册 §1。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | checkout main; merge --no-ff feat/release-chain-batch1 | 合并提交生成，树 = 分支内容 | `results/gate-1/TC-G1-01.txt` |
| 2 | push github main; push origin main | 双远端 main = 合并提交 | 同上 |

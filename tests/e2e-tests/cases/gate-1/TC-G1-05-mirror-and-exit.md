# TC-G1-05 — mirror 与门-1 出口对照

目的：mirror 前置核对生效；gitee 落 v0.7.4；对照 §3.3 门-1 全项。
前置：TC-G1-03/04。优先级：P1；关联手册 §5。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `mirror --tag v0.7.4` | 核对通过（附注 + gitee main 含提交）→ 推送成功 | `results/gate-1/TC-G1-05.txt` |
| 2 | `git ls-remote origin` 核对 | gitee 有 v0.7.4 | 同上 |
| 3 | 门-1 全项清单对照 | 认领/门禁/晋级/abandon→重认领/stable 指向/nix build 全部有证据 | 同上 |

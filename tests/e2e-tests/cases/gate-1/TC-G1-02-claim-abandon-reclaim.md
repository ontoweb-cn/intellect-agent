# TC-G1-02 — claim → abandon → 重认领

目的：真实仓库上四项校验全过；rc.1 只进 github；abandon 删 rc 留墓碑；重认领递增 rc.2；被弃 rc 的门禁 run 取消且不晋级。
前置：TC-G1-01。优先级：P1；关联手册 §3/§4。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `claim --commit HEAD --yes` | rc.1-v0.7.4 附注标签只进 github；release-gate run 触发 | `results/gate-1/TC-G1-02.txt` |
| 2 | `abandon --tag rc.1-v0.7.4` | 墓碑标签推送、rc 删除（本地+远端） | 同上 |
| 3 | `gh run cancel` 被弃 rc 的门禁 run | run cancelled；promote 不发生 | 同上 |
| 4 | `claim --commit HEAD --yes`（重认领） | rc.2-v0.7.4（N 递进） | 同上 |

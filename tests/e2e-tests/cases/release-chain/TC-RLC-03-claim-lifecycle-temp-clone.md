# TC-RLC-03 — claim 四项校验与 rc 生命周期（RL-02）

目的：祖先/一致性/工作区/nix-freshness 校验各自拒绝；claim→status→abandon→再 claim（N 递进）；rc 标签只进 github。
前置：临时克隆 + 两个本地路径 bare 远端。优先级：P1；关联手册 §3 / D-RLC-02、03。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 单测 `test_release_gate.py`（含全部拒绝路径与生命周期，真 git） | 24 测全绿 | `results/release-chain/step8-regression.log` |
| 2 | E2E：克隆内 bump 提交后模拟 bot 提交（只动 nix/tui.nix），`claim --commit HEAD --yes` | rc.1-v0.7.5 创建并只推 github | `results/release-chain/TC-RLC-03-e2e.txt` |
| 3 | `abandon --tag rc.1-v0.7.5` 后再 `claim` | abandoned 标记存在，新认领为 rc.2 | 同上 |

> R6：freshness 的时间戳在单测里显式钉日期（同秒提交会使规则失效）。

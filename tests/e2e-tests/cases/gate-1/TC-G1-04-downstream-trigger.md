# TC-G1-04 — 下游 workflow 触发实测（App token 答案）

目的：回答 RL-02 的关键假设——晋级 tag 的 push 能否触发 gitee-release.yml/docker-publish.yml。
前置：TC-G1-03。优先级：P1；关联手册 §4/§5。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | promote 完成后 2 分钟内列 run | 有 gitee-release + docker-publish run = App token 生效；无 = fallback（promote 日志应有 ⚠ 警告） | `results/gate-1/TC-G1-04.txt` |
| 2 | fallback 时：`gh workflow run gitee-release.yml -f tag v0.7.4`（工作流内置的手动补路，非豁免） | 流水线跑起来，GitHub Release 创建 | 同上 |
| 3 | 终态核对 | GitHub Release v0.7.4 存在 + Docker tag 推送（docker-publish 结论） | 同上 |

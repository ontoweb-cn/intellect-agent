# 门-1 演练 — 测试大纲（步骤 3/4）

- 结果目录：`tests/e2e-tests/results/gate-1/`
- 前置依赖：`gh`（已登录 simongu）、双远端凭据、`scripts/release_semver.py`（分支上）。
- 隔离声明（R3/R5）：演练对象是真实发布流程，**产物即真实发布**（v0.7.4）；不使用任何 e2e 假数据。
- 原生弹窗：无浏览器面。R6：App token 可用性只能运行时观察。
- 手册↔代码差异清单：无新增（沿用 docs/release-chain-manual.md，其 §3-5 即本演练的验收口径）。

## 用例矩阵

| 用例 | 场景 | 优先级 | 关联手册 |
|---|---|---|---|
| TC-G1-01 | 合并入 main，双远端一致，main CI 触发 | P1 | §1 |
| TC-G1-02 | claim 四项校验通过、rc.1 只进 github；abandon→重认领递增为 rc.2；被弃 rc 的门禁不晋级 | P1 | §3/§4 |
| TC-G1-03 | 门禁三 lane 全绿；promote 复核 + v0.7.4 附注 tag + stable 新建指向同提交 | P1 | §4 |
| TC-G1-04 | 下游触发实测：App token 生效→自动触发；fallback→警告 + 手动 dispatch 补链（记录答案） | P1 | §4/§5 |
| TC-G1-05 | mirror 前置核对 + gitee tag 落地；门-1 全项对照 | P1 | §5 |

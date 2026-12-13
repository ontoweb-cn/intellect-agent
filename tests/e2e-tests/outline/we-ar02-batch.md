# 独立小批（WE-01/WE-02/AR-02）— 测试大纲（步骤 3/4）

- 结果目录：`tests/e2e-tests/results/we-ar02/`
- 前置依赖：`.venv`、`scripts/run_tests.sh`
- 隔离（R3/R5）：全部 mock 传输；临时 home 由 conftest 处置；无真实网络。
- 原生弹窗：无（R6）。
- 手册↔代码差异清单（步骤 3）：
  - D-WE1-01 SSE 切帧误伤 U+2028（手册 §2 的现状反面）
  - D-WE1-02 charset 不读 Content-Type
  - D-WE1-03 「no payload」与「无文本」混报
  - D-WE1-04 策略门只在 firecrawl 内部，其余后端与工具层缺位
  - D-WE1-05 重定向后的最终 URL 无人复核
  - D-WE2-01 rescue exclude 对 keyless 视图失效
  - D-AR2-01 smart 连拒无断路、无计数日志
  - 手册其余口径与代码一致；无「已修缺陷的手册仍写旧行为」条目。

## 用例矩阵

| 用例 | 场景 | 类型 | 优先级 | 关联手册/差异 |
|---|---|---|---|---|
| TC-WEA-01 | SSE 切帧：U+2028、裸 CR、charset=gbk、无文本 envelope | 边界 | P1 | §2 / D-WE1-01…03 |
| TC-WEA-02 | 策略门上提工具层：被拦 URL 不达任何 provider；最终 URL 复核 | 错误/安全 | P1 | §3 / D-WE1-04、05 |
| TC-WEA-03 | firecrawl 带出 final_url（keyed + keyless） | 正常 | P2 | §3 |
| TC-WEA-04 | rescue 排除：keyless 主路径失败不选回同厂商；keyed 主路径行为不变 | 错误 | P1 | §1 / D-WE2-01 |
| TC-WEA-05 | denial breaker：连续 3 次拒 → 第 4 次带断路文本；计数日志；复位；手动拒绝不计；0 关闭；封顶淘汰 | 错误/边界 | P1 | §4 / D-AR2-01 |
| TC-WEA-06 | 配置键进 DEFAULT_CONFIG，行为受键控制 | 配置 | P2 | §4 |

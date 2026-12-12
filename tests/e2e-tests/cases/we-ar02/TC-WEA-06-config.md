# TC-WEA-06 — 配置键

目的：`approvals.denial_breaker_threshold` 进 DEFAULT_CONFIG（默认 3，0=关），行为受键控制。
前置：config 加载。优先级：P2；关联手册 §4。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 默认配置读取 | 键存在且 = 3 | config/断路测试 |
| 2 | 设 0 | 断路永不触发 | 同上 |
| 3 | 现有 config（无该键）加载 | deep-merge 自动补 3，不 bump _config_version | 同上 |

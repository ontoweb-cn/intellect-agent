# TC-WEA-05 — denial breaker

目的：连续阈值触发断路文本；每次拒绝带计数日志；批准复位；手动拒绝不计；0 关闭；封顶淘汰。
前置：monkeypatch _smart_approve。优先级：P1；关联手册 §4。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 连续 3 次 smart deny 后第 4 次检查 | 消息含 DENIAL BREAKER 文本 | `tests/tools/test_approval_denial_breaker.py`（新） |
| 2 | 每次拒绝 | 结构化 warning（approval_denial_breaker，含 count） | 同上 |
| 3 | 任一批准后重计 | 计数清零 | 同上 |
| 4 | 用户手动拒绝 | 不计数 | 同上 |
| 5 | 阈值 0 | 永不触发 | 同上 |
| 6 | 超过 256 会话 | 最久未拒淘汰 | 同上 |

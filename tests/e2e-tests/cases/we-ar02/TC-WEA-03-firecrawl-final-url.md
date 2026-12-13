# TC-WEA-03 — firecrawl 带出 final_url

目的：keyed 与 keyless 的 firecrawl 结果在 metadata.url 存在时带出 final_url。
前置：mock SDK/transport。优先级：P2；关联手册 §3。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | keyed extract：metadata.url ≠ 请求 url | 结果含 final_url=metadata.url | firecrawl provider 测试新增 |
| 2 | keyless extract_keyless：metadata.url 存在 | sourceURL/final_url 用 metadata.url（不再硬编码请求 url） | 同上 |

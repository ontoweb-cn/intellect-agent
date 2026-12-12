# TC-WEA-01 — MCP 传输健壮性

目的：`_unwrap_sse` 只按 CRLF/CR/LF 切帧（U+2028 在 JSON 字符串内存活）；charset 声明解码；无文本 envelope 的错误口径。
前置：mock httpx。优先级：P1；关联手册 §2。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | SSE data: 行内 JSON 含 U+2028 | 解析成功（splitlines 不再切断） | 单测 test_keyless_endpoints 新增 4 条 |
| 2 | 裸 CR 终止符的多 data: 帧 | 最后一帧生效 | 同上 |
| 3 | Content-Type charset=gbk 的响应体 | 按 gbk 解码 | 同上 |
| 4 | result 有 envelope 无文本 | 错误消息含 "no text content" | 同上 |

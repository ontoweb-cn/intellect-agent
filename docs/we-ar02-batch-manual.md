# keyless 检索与审批断路 — 用户手册

## 1. keyless 一次性救援（rescue）

入口：`web_search` 的主检索后端失败（无凭据、配额、5xx）时，自动发起的一次匿名救援。

预期：
- 救援不会再选回刚刚失败的那家厂商——无论主路径本身是 keyed 还是 keyless 视图。
- 救援结果带 `rescued_from` 标记，不缓存、不粘滞。
- keyless 默认关闭（`web.keyless_fallback: false`），开启后本节行为才生效。

错误路径：所有匿名厂商都不可用时，抛出原始错误。

## 2. MCP 传输健壮性（keyless 客户端）

入口：keyless 检索/抓取的 HTTP 调用。

预期：
- SSE 响应按真正的换行（CRLF/CR/LF）切帧；JSON 字符串里的 Unicode 排版字符（如 U+2028）不再被误当换行切断。
- 响应体按 Content-Type 声明的字符集解码，无声明按 UTF-8。
- 服务器返回了结果但没有文本内容时，错误信息明确说「returned no text content」，与「没有 payload」区分。

错误路径：HTTP 错误照旧 raise；JSON-RPC error 照旧 raise。

## 3. 网站策略门对所有抓取后端生效

入口：`web_extract`。

预期：
- 请求前：URL 先过 SSRF 检查，再过网站策略门（`website-policy` 配置的屏蔽规则）。被策略拦截的 URL 不会到达任何抓取后端。
- 请求后：内容实际来源的最终 URL（重定向后）会再次过 SSRF 与策略复核；不过关的结果内容被清空并标注。目前 Firecrawl 会带出最终 URL；其余后端不报告重定向，复核退化为对请求 URL 的第二次确认。

错误路径：被拦截的条目带 `blocked_by_policy`（host/rule/source）；重定向复核失败带 `final_url_blocked`。

## 4. 审批 denial breaker（smart 模式）

入口：`approvals.mode: smart` 时，辅助风险审查 LLM 拒绝命令的场合。

预期：
- 同一会话内连续第 N 次（默认 3，`approvals.denial_breaker_threshold`）smart 拒绝起，拒绝消息追加一段要求停手的断路文本，明确让 agent 改问用户而不是继续加码。
- 每一次 smart 拒绝都记一条带连续计数的结构化日志（`approval_denial_breaker`，含会话与计数），供事后统计硬止损的潜在收益。
- 任何一次批准（会话级、永久级、/approve、smart 通过）都会把计数清零；用户手动拒绝不计入。
- 断路不跳过审查：触发后每条命令仍会过 guardian，只是文案升级。没有硬止损。

错误路径：阈值设 0 完全关闭；长驻进程的计数表按会话数封顶淘汰。

# TC-WEA-02 — 策略门上提工具层

目的：`web_extract_tool` 分发前统一过策略门（任何 provider 都到不了被拦 URL）；分发后按 final_url/url 复核 SSRF+策略并清空内容。
前置：monkeypatch check_website_access 与 provider。优先级：P1；关联手册 §3。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 策略拦截 example.com，fake provider 记录入参 | provider 未收到被拦 URL；结果带 blocked_by_policy | `tests/tools/test_web_extract_policy_gate.py`（新） |
| 2 | provider 返回 final_url=被拦域 | 该条目 final_url_blocked=True、content 清空 | 同上 |
| 3 | final_url 为空或未报告 | 复核退化为对 url 的再确认，行为不变 | 同上 |

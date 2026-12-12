# 独立小批（WE-01/WE-02/AR-02）— Spec（步骤 5/6 门）

## 范围授权

用户指令「调用九步交付技能继续实施：…下一步建议进独立小批（WE-01/02、AR-02）」为执行授权；spec 沿 2026-11-27 先例记录不阻塞。

## 缺陷清单（基线探针 = 复现测试先行）

| ID | 级别 | 描述 |
|---|---|---|
| D-WE1-01..03 | P2 | SSE splitlines 误切 U+2028；charset 不读声明；payload/无文本混报 |
| D-WE1-04 | P1 | 策略门只在 firecrawl 内部；tavily/exa/parallel/keenable（keyed+keyless）与工具层都缺 |
| D-WE1-05 | P1 | 重定向最终 URL 无人复核（firecrawl keyed metadata 里也只有请求 url） |
| D-WE2-01 | P1 | rescue exclude 用视图名（-keyless 后缀）对裸名 → 永不命中（先写复现测试） |
| D-AR2-01 | P2 | smart 连拒无断路文案、无计数日志 |

## 方案与取舍

1. **WE-02**：`KeylessProviderView.inner_name` + `get_keyless_provider` 归一化 exclude（剥 `-keyless` 后缀）。
2. **WE-01 传输**：`_post_json` 按 Content-Type charset 解码 `response.content`（未知 charset/解码失败退 UTF-8 replace）；`_unwrap_sse` 用 `re.split(r"\r\n|\r|\n")`；`mcp_call`/`mcp_session_call` 区分「no payload」与「no text content」。
3. **WE-01 访问门**：`web_extract_tool` 在 SSRF 循环后加策略门循环（形状一致，被拦条目带 blocked_by_policy）；分发后对每条结果按 `final_url or url` 复核 SSRF+策略，失败清空内容标 `final_url_blocked`；firecrawl keyed/keyless 在 metadata.url 存在时带 `final_url`。其余 provider 不报告重定向（复核退化为二确认）——按计划验收口径记录。不建环内轮询（隐私立场）。
4. **AR-02**：`_denial_tally`/`_record_denial`/`_reset_denials`/`_denial_breaker_addendum`；两个 smart-deny 返回点统一走 `_finalize_smart_denial`（记录 + 结构化 warning + 断路附加文案）；复位挂进 `approve_session`/`approve_permanent`；表按会话封顶 256（再插入=LRU 访问序，淘汰最旧）。新键 `approvals.denial_breaker_threshold`（默认 3，0 关，无版本 bump）。不做硬止损（裁决 #22）。
5. **文档**：手册 `docs/we-ar02-batch-manual.md`；`website/docs/user-guide/security.md` 补 denial breaker 一段（approvals.mode=smart 用户可见行为）。

## 验收（步骤 8）

1. 复现测试先红后绿：`test_keyless_pool.py` 的 rescue 排除新用例。
2. 新增套件全绿：keyless_endpoints +4、policy_gate（新文件）、firecrawl final_url、approval_denial_breaker（新文件，≥7 条）、config 键测试。
3. 既有回归零新增失败：keyless_endpoints、keyless_pool、approval 系、config 系、web tools 系。
4. ruff 对改动文件零告警。

## 风险

- 工具层策略门 fail-open（website_policy 缺省行为）——与现状一致，不新增拦截强度。
- firecrawl keyless `metadata.url` 真实形态未验证（本地一次真网络验证，不进测试；R6）。
- 复位挂在 approve_session/approve_permanent 理论上覆盖全部批准路径；若有绕过这两者的批准点，计数会偏保守（多拒一两次才触发）——偏安全方向。

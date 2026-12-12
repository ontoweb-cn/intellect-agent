# 独立小批（WE-01/WE-02/AR-02）— 调研（步骤 1）

Date: 2026-12-12；分支 feat/batch-we-ar02（自 main 6514efb）。
Scope source: 计划 §二 2.3/2.4 + §六 裁决（#7/#22）。

## 代码定位

### WE-01 传输
- `agent/web_keyless_mcp.py:54` `text.splitlines()` 会按 U+2028/U+2029/\x85 等切帧；:82 `response.text` 默认解码不读 Content-Type charset。
- :115/:159 `returned no payload` 不区分「无 envelope」与「envelope 无文本」。

### WE-01 访问门
- `tools/web_tools.py:951-961` SSRF 统一循环；:964-1031 分发；结果合并 :1034。
- `tools/website_policy.py:232` `check_website_access(url) -> None | {host,rule,source,message}`，默认 fail-open。
- 只有 firecrawl provider 内部有策略门（`plugins/web/firecrawl/provider.py:543`），keyed 结果的 `metadata.sourceURL` 用的是请求 URL（:450），keyed/keyless 都未带出 final URL。keyless `extract_keyless` 把 sourceURL 硬编码成请求 URL。
- 其余 provider（tavily/exa/parallel/keenable）的 keyed/keyless extract 均无策略门与 final URL。

### WE-02
- `agent/web_search_registry.py:160-193` `KeylessProviderView`（name 带 `-keyless` 后缀）；:334-365 `get_keyless_provider` 的 `exclude` 与裸名比较 → 排除永不命中。
- `tools/web_tools.py:861` `exclude=provider.name`。

### AR-02
- `tools/approval.py:1193-1200`（terminal smart deny）、:1588-1599（execute_code smart deny）两处返回点。
- 复位点收敛：`approve_session` :506 / `approve_permanent` :571（gateway /approve :931-934、CLI :1278-1281/:1355-1359、smart 通过 :1187 全部经过它们）。
- 配置读取模式：`_get_approval_config()` + `_get_approval_timeout()`（:763-775），阈值 helper 照抄。
- `intellect_cli/config.py:1778-1781` approvals 节（新键不加版本号，deep-merge 自动补）。
- 计数表上限 256，dict 再插入=LRU 访问序。

## 真实运行库 / UI 可观测面
- 无浏览器面；证据=单测（mock 传输）+ 结构化日志事件。R6：Firecrawl keyless `metadata.url` 是否真实返回需一次本地真网络验证（不进测试）。

## 环境基线
- 分支 feat/batch-we-ar02；`.venv` 3.12 + Rust 扩展就绪；测试经 `scripts/run_tests.sh`。

# hermes-ref-residuals 测试大纲

> 日期：2026-12-30；关联手册：`docs/hermes-ref-residuals-manual.md`；调研：`hermes-ref-residuals-research.md`；基线报告：`tests/e2e-tests/reports/REPORT-hermes-ref-batch-2026-12-30.md` §4。
> 隔离声明（R3/R5）：后端/CLI/gateway 用例全部使用 `tmp_path` / 临时 `INTELLECT_HOME`；不写真实 `~/.intellect`；不触发真实网络/OAuth/真实 gateway 服务/真实 update 重启。WebUI 消息游标用例使用隔离 `/tmp` state dir 与合成会话，不读真实用户数据。
> R6 口径：本批以离线单元/集成测试 + CLI 真实函数调用为证据；R-07 WebUI 消息加载另做 headless Chrome + CDP 真实浏览器验收（截图归档 `tests/e2e-tests/results/hermes-ref-residuals/`）。其余项无独立浏览器页面，不伪造截图。

## 组 A — R-02 残留（client/meta 绑定与 mcp_config 接线）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-A1 | client 信息 URL 绑定 | 临时 mcp-tokens；伪造 OAuthClientInformationFull | `set_client_info` 写 `intellect_resource`；同 URL 读取成功；不同 URL 返回 None、warning、文件保留 | 断言 JSON + caplog |
| TC-HRR-A2 | OAuth metadata URL 绑定 | 同上，伪造 OAuthMetadata | `save_oauth_metadata` 写 resource；同 URL 读取成功；不同 URL 返回 None、文件保留 | 断言 |
| TC-HRR-A3 | client/meta 旧文件 adopt 与兼容 | 无 resource 的旧 JSON；unbound storage | 绑定 storage 首次读取成功并就地补写 resource；损坏文件忽略；unbound 不写不 adopt、可读绑定/旧文件；`_maybe_preregister_client` 写入带 resource | 断言 |
| TC-HRR-A4 | `_oauth_tokens_present` URL 感知 | 临时 token JSON（绑定 URL1） | 传 URL1 返回 True；传 URL2 返回 False；legacy 无 resource 返回 True | 断言 |
| TC-HRR-A5 | mcp login 绑定校验 | mock `_probe_single_server`，写入 URL1 token，配置为 URL2 | 不报 false success；提示重新授权/未获取 token；同 URL 正常成功 | 断言 stdout + 返回 |
| TC-HRR-A6 | mcp add `auth: oauth` 写配置时点 | mock probe 成功/失败、token 有无 | 无匹配 token 的 false-success 不保存 auth: oauth；probe 失败“仍保存”且无 token 时去掉 auth: oauth；真正拿到 token 时正常保存 | 断言 config + stdout |

## 组 B — R-04 残留（attempt fail-closed 与 blocked 分支）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-B1 | 写失败 fail-closed | fake SessionDB/agent；`record_tool_attempt` 抛错；真实顺序执行路径 | handler 未被调用；返回明确“工具未启动”错误结果；不抛出未捕获异常 | 断言调用次数/结果 JSON |
| TC-HRR-B2 | 并发路径写失败 | 并发 `execute_tool_calls_concurrent` + 写失败 | 同 B1；worker 清理正常、results 完整、无 attempt 完成/悬挂 | 断言 |
| TC-HRR-B3 | 无持久化会话兼容 | agent 无 `_session_db` | 工具正常执行，不写 attempt，不报错 | 断言 |
| TC-HRR-B4 | blocked 分支不写 attempt | plugin block / guardrail block / Tool Search probe | 真实顺序/并发路径下均不调用 handler、不写 tool_attempts 行；正常调用写+完成 | 断言 DB 行数/结果 |
| TC-HRR-B5 | 恢复提示回归 | 既有 resume note 逻辑 | 未完成 attempt 仍一次性提示，finish 失败只 warning | 断言 + 回归 |

## 组 C — R-05 残留（cron CLI --jitter-seconds）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-C1 | CLI create 设置 jitter | 离线 home/INTELLECT_HOME | `intellect cron create "0 9 * * *" "digest" --jitter-seconds 300` 成功，job 字段=300；输出含 Jitter/next run | pytest + 结果日志 |
| TC-HRR-C2 | CLI edit 设置/清除/省略 | 已有 job | edit 300 → 300；edit 0 → 字段清除；省略 → 保持原值 | pytest |
| TC-HRR-C3 | 非法值 | 同上 | 非整数 argparse 报错；负数/3601 由工具校验失败，不落盘 | pytest |
| TC-HRR-C4 | 默认/展示与回归 | 不带 flag；cron list | 无 jitter 不写字段；list 展示已设置 jitter；既有 test_cron/test_cron_jitter 全绿 | pytest |

## 组 D — R-06 残留（CLI/update drain 与 cron ticker 暂停）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-D1 | gateway drain CLI 往返 | 临时 control socket 或 fake socket | `drain` 发送 drain-request，marker 活跃、输出状态/JSON；`drain-cancel` 清除并恢复；幂等 | pytest |
| TC-HRR-D2 | socket 缺失回退 | 无 control socket | drain 回退写 marker 并提示；drain-cancel 回退清 marker；不误报成功/失败 | pytest |
| TC-HRR-D3 | gateway status 展示 | 活跃/非活跃 marker | 活跃时输出 principal/reason/expires；非活跃保持原状态输出 | pytest |
| TC-HRR-D4 | update 接线 | fake 运行 gateway/control socket；mock 重启路径 | update 重启前 drain-request（principal=updater），结束后 cancel；已有 drain 不误取消；`gateway_mode` 不写外部 marker；异常不阻断且清理自己的 marker | pytest |
| TC-HRR-D5 | cron ticker drain 暂停 | 临时 marker；可控制 stop_event；mock cron_tick | drain 活跃期间 tick 不调用；cancel 后恢复调用；stop_event 正常退出；已有 15 条 R-06 测试全绿 | pytest |
| TC-HRR-D6 | 既有 R-06 兼容 | 原 control socket drain 测试 | identify/status/drain 协议与 15 条测试保持通过 | pytest |

## 组 E — R-07 残留（WebUI 消息 UID/游标与 importable rows）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-E1 | 消息 UID 稳定 | WebUI `/api/session` 测试 fixture；state.db + sidecar 消息 | 响应消息均有 `message_uid`；重复请求/追加后旧消息 UID 不变；sidecar 也稳定 | pytest |
| TC-HRR-E2 | 尾部窗口与旧参数兼容 | `msg_limit=N` / 无参数 / 旧 `msg_before=N` | 旧行为不变；窗口消息带 UID；`_messages_offset/_messages_truncated` 正确 | pytest |
| TC-HRR-E3 | `msg_before_uid` 向上翻页 | 构造 >60 条消息（含同步/工具消息） | 逐页 `msg_before_uid` 向上无重复无遗漏、顺序正确；追加新消息后旧 UID cursor 仍稳定；末尾 `_messages_truncated=false` | pytest |
| TC-HRR-E4 | 参数错误 | 同时给 msg_before + msg_before_uid；未知 UID；非法值 | 400 明确 error；不影响旧参数路径 | pytest |
| TC-HRR-E5 | 前端消费与回退 | `webui/static/sessions.js` 静态契约 + 浏览器 | `_loadOlderMessages` 主路径用 `msg_before_uid`、按 UID 去重、保留回退；浏览器点 `#loadOlderIndicator` 后请求带 `msg_before_uid` 且消息数增加不重复 | pytest + 浏览器截图/JSON |
| TC-HRR-E6 | importable rows 不截断 | state.db 构造大量被过滤/空消息/压缩段 + 少量可见行 | `read_importable_agent_session_rows_for_profile(..., limit=N)` 返回 N 条可见行（旧 `limit*8` 不足场景）；`limit=None` 取尽；legacy raw SQLite 同样不截断；压缩链仍折叠 | pytest |

## 组 F — R-08 残留（每 API 快照/第三方 summary/feasibility outcome）

| 编号 | 目的 | 测试数据/前置 | 操作与预期 | 输出 |
|---|---|---|---|---|
| TC-HRR-F1 | 无工具单 API 调用 | 自定义 RecordingEngine + fake agent | 仅 1 次 snapshot：phase=`turn_start`、api_call_number=1；无 secrets | pytest |
| TC-HRR-F2 | 工具循环多 API 调用 | fake agent 先返回 tool_call 再 final | 2 次 snapshot：turn_start + api_call，api_call_number=1/2，第二次 message_count 反映工具结果；hook 异常不影响循环 | pytest |
| TC-HRR-F3 | 第三方 summary 接口 | RecordingEngine 不设 `_last_summary_text`、覆写 `get_last_compaction_summary` | outcome.summary/summary_chars 正确；不覆写/异常/非字符串回退兼容 | pytest |
| TC-HRR-F4 | feasibility 异常 outcome | 强制 feasibility 非 ValueError 异常 | 压缩仍成功；outcome.feasibility_error 记录脱敏异常；无异常为 None；ValueError 仍抛出 | pytest |
| TC-HRR-F5 | 既有 R-08 兼容 | 原 26 条契约测试 + context/compression 回归 | 默认引擎零额外成本、outcome 成功/失败/abort/fallback 全部保持；更新后的 per-API 契约通过 | pytest |

## 组 G — 回归与总检

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRR-G1 | 新增测试文件全跑 | 各子任务新增/修改测试全部通过 | 报告记录 |
| TC-HRR-G2 | 相关工作区回归 | R-02–R-08 既有测试与邻近回归全绿 | 报告记录 |
| TC-HRR-G3 | 语法检查 | `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js`；Python 修改文件 `py_compile` | 报告记录 |
| TC-HRR-G4 | 文档/工作区卫生 | 手册↔用例↔实测一致；`test_durations.json` 还原；`git diff --check`；未提交 git、未动无关文件 | 报告记录 |

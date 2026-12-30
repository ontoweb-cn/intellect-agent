# TC-HRR-E — R-07 残留：WebUI 消息 UID/游标与 importable rows

截图目录：`tests/e2e-tests/results/hermes-ref-residuals/`（浏览器消息加载截图）；后端用例离线 tmp_path。关联手册 §5；隔离：合成会话，不读真实用户数据。

| 用例 | 前置/数据 | 操作 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-E1 | WebUI `/api/session` 测试 fixture；state.db + sidecar | 请求消息；重复请求；追加新消息后重取 | 每条消息有稳定 `message_uid`；旧消息 UID 不变 | pytest |
| TC-HRR-E2 | 多条消息 | 无参数、`msg_limit`、旧 `msg_before` | 旧行为不变；窗口带 UID；`_messages_offset/_messages_truncated` 正确 | pytest |
| TC-HRR-E3 | 构造 >60 条消息 | 逐页 `msg_before_uid` 向上；追加新消息后复用旧 cursor | 无重复/无遗漏/顺序正确；cursor 稳定；最旧页 truncated=false | pytest |
| TC-HRR-E4 | 非法参数 | `msg_before`+`msg_before_uid` 同用；未知 UID；空/非法 | 400 明确 error；旧参数路径正常 | pytest |
| TC-HRR-E5 | 真实浏览器：隔离 WebUI + 合成 80 消息会话 | 打开会话 → 点击 `#loadOlderIndicator`/向上滚动 | 首屏 30 条；点击后发出带 `msg_before_uid` 请求；消息增加且无重复，UID 保持；截图归档 | 浏览器 JSON + PNG |
| TC-HRR-E6 | state.db：大量过滤/空消息/压缩段 + 少量可见行 | `read_importable_agent_session_rows*`（for_profile + legacy） | limit=N 返回 N 条可见行（旧 limit*8 不足场景）；limit=None 取尽；压缩链折叠不变 | pytest |

> 执行：`scripts/run_tests.sh` 新增后端测试 + `node --check webui/static/sessions.js` + CDP 浏览器脚本（见报告）。

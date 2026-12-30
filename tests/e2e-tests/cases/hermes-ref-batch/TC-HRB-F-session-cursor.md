# TC-HRB-F — R-07 session 游标与消息稳定身份

截图目录：无（R6：API server/SessionDB，离线测试）。
前置依赖：临时 SessionDB，API adapter stub；`tests/plugins/platforms/test_api_server_session_pagination.py`。
隔离声明：`tmp_path`；不启动真实 HTTP 服务器。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-F1 | 写入多条消息后读取 | 每条带稳定 `message_uid`（row id 字符串），重复读取不变 | 单元测试 |
| TC-HRB-F2 | `limit`/`cursor` 逐页读 | 跨页无重复/无遗漏，顺序稳定，末页 `next_cursor=None` | 单元测试 |
| TC-HRB-F3 | 不带分页参数调用 | 仍返回全量消息，旧字段保留 | 单元测试 |
| TC-HRB-F4 | API server/WebUI `/api/sessions` cursor 翻页 | 无重复/遗漏；旧 `limit`/`offset` 或默认全量响应保留 | 单元测试 |
| TC-HRB-F5 | 非法 cursor/不存在 session | 400/404；无 DB 503 | 单元测试 |

> 执行：`scripts/run_tests.sh tests/plugins/platforms/test_api_server_session_pagination.py -- -q`，4 passed；`tests/webui/test_sessions_cursor_pagination.py -- -q`，4 passed。

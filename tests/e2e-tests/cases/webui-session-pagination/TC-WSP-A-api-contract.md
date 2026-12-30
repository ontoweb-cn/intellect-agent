# TC-WSP-A — 后端 `/api/sessions` 分页契约

截图目录：无（后端接口，离线单元测试）。关联手册 §4；测试文件 `tests/webui/test_sessions_cursor_pagination.py`。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-WSP-A1 | 无参数 GET | 返回全量、旧排序；limit null / has_more false / next_cursor null | pytest |
| TC-WSP-A2 | limit=2 逐页 | 无重复/遗漏；cursor 无 limit 默认 50 | pytest |
| TC-WSP-A3 | include_archived/project/source/q | 过滤正确；total/counts 符合口径 | pytest |
| TC-WSP-A4 | limit=1 + focus_session_id | 当前页外时 focus_session 返回，页内时 null | pytest |
| TC-WSP-A5 | 改变 scope 后用旧 cursor | 400 scope mismatch | pytest |
| TC-WSP-A6 | 非法 limit/cursor/source_kind | 400 明确 error | pytest |

> 执行：`tests/webui/test_sessions_cursor_pagination.py -- -q`，7 passed（本批含新增 3 个用例）。

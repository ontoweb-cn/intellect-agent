# TC-WSP-C — WebUI 回归

截图目录：无。前置：本批后端/前端改动在工作区。

| 用例 | 命令 | 预期结果 |
|---|---|---|
| TC-WSP-C1 | `scripts/run_tests.sh tests/webui/ -- -q` | 26 files / 259 tests 全绿 |
| TC-WSP-C2 | `node --check webui/static/sessions.js`；`node --check webui/static/i18n.js` | 语法通过 |
| TC-WSP-C3 | `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py tests/webui/test_sessions_frontend_pagination.py -- -q` | 19 passed |

> 结果：259 passed, 0 failed；19 passed, 0 failed；node 检查通过。真实浏览器 E2E 见 TC-WSP-D。

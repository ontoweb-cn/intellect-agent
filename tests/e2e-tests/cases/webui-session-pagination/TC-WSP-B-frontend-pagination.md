# TC-WSP-B — 前端默认分页/next_cursor 消费

截图目录：无（静态契约）；真实浏览器验收见 `TC-WSP-D-browser-e2e.md` 与 `tests/e2e-tests/results/webui-session-pagination/`。测试文件 `tests/webui/test_sessions_frontend_pagination.py`；语法检查 `node --check`。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-WSP-B1 | 无 q 初始请求 | limit=50 + source/project/archived/all_profiles/focus | 源契约测试 |
| TC-WSP-B2 | q 非空 | 无 limit/cursor 的 q 全量请求；内容搜索仍走原 API | 源契约测试 |
| TC-WSP-B3 | 刷新/SSE/轮询 | 按 loadedLimit 无 cursor 重取；>500 用 cursor 分片补齐；旧全量调用移除 | 源契约测试 |
| TC-WSP-B4 | Load more | 有 has_more/next_cursor 才显示；点击带 cursor、防重复、generation/scope 过期丢弃；失败 toast 保留 cursor | 源契约 + Node vm 冒烟 |
| TC-WSP-B5 | append/replace | append 去重并合并 focus，不重置 projects/clock/SSE；replace 保留原副作用 | 源契约测试 |
| TC-WSP-B6 | counts/scope 重置 | 服务端 counts 优先、fallback 保留；q/source/project/archived/all_profiles 变化重置并刷新 | 源契约测试 |
| TC-WSP-B7 | i18n | 按钮/加载中/失败 toast 使用 `t()` 的 3 个 key；12 个 locale 均含 3 个 key | 源契约测试 + 浏览器 zh 验证 |

> 执行：`tests/webui/test_sessions_frontend_pagination.py -- -q`，12 passed；`node --check webui/static/sessions.js`、`node --check webui/static/i18n.js` 通过。真实浏览器场景见 TC-WSP-D。

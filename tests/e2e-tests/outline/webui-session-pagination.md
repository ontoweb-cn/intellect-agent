# webui-session-pagination 测试大纲

> 日期：2026-12-30；关联手册 `docs/webui-session-pagination-manual.md`；调研 `webui-session-pagination-research.md`；前置分析 `docs/plans/2026-12-30-webui-session-cursor-frontend-analysis.md`
> 隔离声明（R3/R5）：后端用例使用内存假会话/`tmp_path`；不写真实 `~/.intellect`；不访问真实模型/网络。
> R6 口径：已完成本地真实浏览器验收（headless Chrome 159 + CDP，隔离 55 个合成会话 fixture，WebUI 端口 9128）；证据见 `tests/e2e-tests/results/webui-session-pagination/`（7 张截图 + 原始 JSON + 脚本归档）。该 harness 为一次性本地验收，未接入 CI。

## 组 A — 后端 `/api/sessions` 契约（`tests/webui/test_sessions_cursor_pagination.py`）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-WSP-A1 | 旧行为兼容 | 无参数返回全量、旧排序；有 paging 字段 `limit/has_more/next_cursor` | 断言 |
| TC-WSP-A2 | 游标分页 | `limit`/`cursor` 逐页无重复/无遗漏；cursor 无 limit 默认 50 | 断言 |
| TC-WSP-A3 | 服务端过滤/计数 | `q` 标题大小写不敏感；`source_kind` webui/cli；`project_id`（含 `__none__`）；`include_archived=0/1`；`total`、`counts{webui,cli,archived,unassigned}` 正确 | 断言 |
| TC-WSP-A4 | focus 会话 | 活动会话在当前页外时 `focus_session` 返回；在页内时为 null | 断言 |
| TC-WSP-A5 | cursor scope 指纹 | scope 参数变化后复用旧 cursor 返回 400 | 断言 |
| TC-WSP-A6 | 参数错误 | 非法 limit/cursor/source_kind 返回 400 | 断言 |

## 组 B — 前端默认分页与 Load more（`tests/webui/test_sessions_frontend_pagination.py`）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-WSP-B1 | 默认请求 | 无 q 时 `_buildSessionListQuery` 带 limit=50、filters、focus；q 非空走全量 scoped 请求 | 静态契约 |
| TC-WSP-B2 | refresh 范围 | `_fetchSessionListForRefresh` 正常单请求 `limit=_sessionListLoadedLimit` 无 cursor；>500 时分片补齐；旧全量调用移除 | 静态契约 |
| TC-WSP-B3 | apply 模式 | replace/append 分流；append 合并 focus、按 session_id 去重、不重置 projects/时钟/lineage/SSE；replace 保留原副作用 | 静态契约 |
| TC-WSP-B4 | Load more | 生成保护、scope 保护、防重复、带 cursor、失败 toast 保留 cursor 可重试；按钮仅在有更多时显示且加载中禁用 | 静态契约 + Node vm 冒烟 |
| TC-WSP-B5 | counts/焦点/scope | 服务端 counts 覆盖来源/归档/未分配计数（带 fallback）；focus 合并去重；搜索/来源/项目/归档/all_profiles 重置分页并刷新 | 静态契约 |
| TC-WSP-B6 | 语法 | `node --check webui/static/sessions.js` 通过 | 命令结果 |
| TC-WSP-B7 | i18n | `sessions.js` 使用 `t('session_load_more')`/`t('session_load_more_loading')`/`t('session_load_more_failed', err)`；`i18n.js` 12 locale 各含 3 个 key | 静态契约 + 浏览器 zh 验证 |

## 组 C — WebUI 回归

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-WSP-C1 | WebUI 目录 | `scripts/run_tests.sh tests/webui/ -- -q` 全部通过（含本批 2 个测试文件） | 26 files / 259 passed |
| TC-WSP-C2 | R-07 后端契约 | `tests/webui/test_sessions_cursor_pagination.py` 7 passed | 报告 |
| TC-WSP-C3 | 两文件直跑 | `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py tests/webui/test_sessions_frontend_pagination.py -- -q` | 19 passed |
| TC-WSP-C4 | JS/i18n 语法 | `node --check webui/static/sessions.js`；`node --check webui/static/i18n.js` | 均通过 |

## 组 D — 真实浏览器 E2E（headless Chrome + CDP）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-WSP-D1 | 首屏分页 | 打开列表：请求 `limit=50`；50 行、`has_more=true`、`total=55`、显示 `Load more`；中文下显示 `加载更多` | `01-initial-page.png`、JSON |
| TC-WSP-D2 | Load more | 点击按钮：带 `cursor` 请求下一页；55 行、唯一 id=55、按钮消失、`loadedLimit=100` | `02-after-load-more.png`、JSON |
| TC-WSP-D3 | 加载中/失败/重试 | 中文下拦截 Load more：按钮禁用显示 `加载中…`；3 次尝试均失败后 toast `加载更多会话失败：Failed to fetch`，保持 50 行、cursor 保留、按钮恢复；在线重试成功 55 行 | `04-zh-loading.png`、`05-zh-failure-toast.png`、JSON |
| TC-WSP-D4 | SSE/轮询不丢页 | 55 行状态下分别触发 `refreshSessionList('event')` 与 `renderSessionList({deferWhileInteracting:true})`；均请求 `limit=100` 无 cursor，刷新后仍 55 行 | JSON |
| TC-WSP-D5 | 项目筛选 | 点 Unassigned：请求 `project_id=__none__&limit=50`，重置 50 行 + Load more；点 All 恢复 | JSON |
| TC-WSP-D6 | 搜索/清空 | 输入 `E2E Session 0`：请求仅 `q`（无 limit/cursor），10 行、无 Load more；清空恢复 50 行 + Load more | `03-search-filter.png`、`07-search-filter-zh.png`、JSON |
| TC-WSP-D7 | 活动会话 focus | 加载首屏外会话 `e2e000000054` 后刷新：请求带 `focus_session_id`，列表 51 行且活动行高亮；再 Load more 去重后 55 行 | `06-active-session-focus.png`、JSON |
| TC-WSP-D8 | i18n 文案 | zh 下 `t()` 返回 `加载更多` / `加载中…` / `加载更多会话失败：...`；en 返回英文；按钮与 toast 实际渲染一致 | JSON + 截图 |

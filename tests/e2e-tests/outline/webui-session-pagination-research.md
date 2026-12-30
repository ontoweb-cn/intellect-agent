# webui-session-pagination 调研笔记

> 日期：2026-12-30；模块：WebUI 会话列表默认分页与 next_cursor 前端消费（R-07 Phase A/B）
> 基线：intellect-agent main `b346fc9` + 上一轮 R-07 后端 cursor 改动
> 前置分析：`docs/plans/2026-12-30-webui-session-cursor-frontend-analysis.md`

## 1. 目标与两阶段

- **Phase A（后端契约增强）**：WebUI `/api/sessions` 在已有 limit/cursor 上增加服务端过滤、摘要计数、scope 指纹与 active focus；保留无参数兼容行为。
- **Phase B（前端接入）**：WebUI 默认分页（无搜索词时 limit=50），底部 Load more 消费 next_cursor；刷新按已加载范围重取；q 搜索回退全量；筛选/计数/活动会话与现有 UI 对齐。

## 2. 代码地图

| 层 | 位置 | 作用 |
|---|---|---|
| 后端路由 | `webui/api/routes.py` `GET /api/sessions` | all_sessions + CLI 合并 → profile/member/dedupe/cap → 过滤 → 排序 → cursor slice → redact/attention → JSON |
| 后端 helper | `_webui_session_cursor_key`/`_encode_webui_session_cursor`/`_decode_webui_session_cursor`、`_webui_session_scope_key`、`_webui_session_display_title`/`_webui_session_project_id`、`_webui_query_bool` | 稳定排序键、不透明 scope cursor、过滤辅助 |
| 后端过滤/计数 | 同路由 | `q`（标题）、`source_kind`（webui/cli）、`project_id`（`__none__`）、`include_archived`、`focus_session_id`；`counts{webui,cli,archived,unassigned}`、`total`、`focus_session` |
| 前端状态 | `webui/static/sessions.js` 约 1700 行 | `_allSessions`、`_allProjects`、`_activeProject`、`_showArchived`、`_sessionSourceFilter`、`_showAllProfiles`、`_renderSessionListGen` |
| 前端拉取/应用 | `renderSessionList`（约 2479）、`_applySessionListPayload`（约 2443）、`_schedulePendingSessionListApply` | 当前无参数拉取、全量替换 `_allSessions`、副作用（projects/clock/SSE/poll/optimistic/render） |
| 前端渲染 | `renderSessionListFromCache`（约 3478） | 客户端搜索/过滤/计数/日期分组/虚拟窗口/选择模式/按钮 |
| 刷入口 | `refreshSessionList`、SSE `sessions_changed`、visibility/focus、30s gateway poll | 全部走 `renderSessionList` → 全量替换 |
| 搜索 | `filterSessions`（约 2874） | 即时客户端标题过滤 + 防抖 `/api/sessions/search` 内容搜索 |

## 3. 目标契约（已实现于后端）

`GET /api/sessions` 查询参数（除已有 all_profiles）：

- `limit` 1..500、`cursor`（scope-bound opaque）
- `q`：标题大小写不敏感（`display_title`/`_state_db_title`/`title`）
- `source_kind`：`webui` | `cli`（与 `_is_cli_session_for_settings` 一致）
- `project_id`：project id | `__none__`
- `include_archived`：`0`/`1`（默认 1 保持旧行为）
- `focus_session_id`：活动会话；若过滤后在当前页外，响应的 `focus_session` 携带之，不参与 cursor 位置

响应增量：`total`、`counts{webui,cli,archived,unassigned}`、`focus_session`；既有 `sessions`、`limit`、`has_more`、`next_cursor` 保留。counts 口径：`webui/cli` 为 q 后、source 前；`archived` 为 source+project 后、归档过滤前；`unassigned` 为 source 后。

## 4. 前端目标（待实现）

- 默认无 q 请求：`limit=50` + filters（source_kind/project_id/include_archived）+ focus_session_id + all_profiles；有 q 时全量（无 limit/cursor），保持标题+内容搜索完整。
- 状态：`_sessionListNextCursor`、`_sessionListHasMore`、`_sessionListLoadedLimit`、`_sessionListLoadingMore`、`_sessionListCounts`。
- `_applySessionListPayload`：replace/append 两模式；append 按 session_id 去重；focus_session 合并；replace 更新 projects/clock/SSE/poll；append 不重置这些副作用。
- 渲染底部 Load more：has_more && next_cursor 时显示；点击带 cursor 拉下一页；失败 toast 且 cursor 可重试；加载中防重复；generation 保护（`_renderSessionListGen`）。
- 刷新/SSE/轮询：无 q 时按 `limit=_sessionListLoadedLimit`（无 cursor）重取已加载范围替换，不丢页；有 q 时全量。
- scope 变化重置分页并刷新：q 变化、source/project（所有芯片路径）/archived/all_profiles。
- 计数：优先服务端 `counts` 修正来源页签、archivedCount、hasUnprojected；缺省回退原客户端计算。
- 保留现有排序、客户端过滤、乐观首轮、项目/时钟/SSE 交互与虚拟滚动。
- i18n：按钮/加载中/失败 toast 使用 `t('session_load_more')`、`t('session_load_more_loading')`、`t('session_load_more_failed', err)`；12 个 locale 均已补 key（`webui/static/i18n.js`）。

## 5. 环境与验证口径

- 前端是原生 JS 文件（无构建步骤）；用 `node --check webui/static/sessions.js` 与 `node --check webui/static/i18n.js` 做语法门。
- 已用 headless Chrome 159 + CDP 对本地隔离 WebUI（55 个合成会话，端口 9128）做真实浏览器验收；证据归档在 `tests/e2e-tests/results/webui-session-pagination/`（7 张截图、原始 JSON、脚本）。该 harness 为一次性本地验收，未接 CI。
- 后端用 `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py -- -q`（7 个契约用例）和 webui 目录回归（26 files/259 tests）。
- 真实数据隔离：后端测试用 `tmp_path`/fake sessions；不读真实 `~/.intellect`。

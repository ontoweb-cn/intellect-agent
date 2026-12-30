# REPORT-webui-session-pagination-2026-12-30

> 模块：WebUI 会话列表默认分页与 `next_cursor` 消费（R-07 Phase A/B），含 Load more i18n 与真实浏览器验收
> 基线：intellect-agent main `b346fc9` + 上一轮未提交的 R-07 后端 cursor 改动
> 关联：手册 `docs/webui-session-pagination-manual.md`；调研 `tests/e2e-tests/outline/webui-session-pagination-research.md`；大纲 `tests/e2e-tests/outline/webui-session-pagination.md`；用例 `tests/e2e-tests/cases/webui-session-pagination/`；spec `tests/e2e-tests/spec/webui-session-pagination-spec.md`；浏览器证据 `tests/e2e-tests/results/webui-session-pagination/README.md`

## 1. 结论摘要

| 阶段 | 交付 | 验收证据 | 结果 |
|---|---|---|---|
| Phase A 后端契约 | `webui/api/routes.py` `/api/sessions`：`q`/`source_kind`/`project_id`/`include_archived` 服务端过滤；`total`/`counts`/`focus_session`；scope-bound cursor | `tests/webui/test_sessions_cursor_pagination.py` 7 passed；WebUI 目录回归 | 通过 |
| Phase B 前端接入 | `webui/static/sessions.js`：默认 limit=50、filters/focus、q 回退全量、refresh 按 loadedLimit、append 去重、Load more、scope 重置、服务端 counts；`style.css` 按钮样式 | `tests/webui/test_sessions_frontend_pagination.py` 12 passed；`node --check`；真实浏览器 E2E | 通过 |
| i18n | `webui/static/i18n.js`：12 个 locale 增加 `session_load_more` / `session_load_more_loading` / `session_load_more_failed`；`sessions.js` 全部改用 `t()` | 静态测试 12 locale × 3 key；浏览器 zh 下按钮 `加载更多`/`加载中…`、toast `加载更多会话失败：...` | 通过 |
| 真实浏览器 E2E | headless Chrome 159 (CDP) + 本地 WebUI 9128 + 隔离 55 会话 fixture | 首屏 50 / Load more 55 / 刷新与 SSE/轮询保页 / 搜索与项目筛选 / 活动会话 focus / 失败重试 | 通过（7 张截图，见 §2） |
| 回归 | WebUI 测试目录 | **26 files / 259 passed, 0 failed** | 通过 |

## 2. 用例执行

| 组 | 用例/文件 | 结果 |
|---|---|---|
| TC-WSP-A | `tests/webui/test_sessions_cursor_pagination.py` | 7 passed |
| TC-WSP-B | `tests/webui/test_sessions_frontend_pagination.py`（含 i18n key 覆盖） | 12 passed |
| TC-WSP-C | `scripts/run_tests.sh tests/webui/ -- -q` | **26 files / 259 passed** |
| TC-WSP-D | 真实浏览器 E2E（`results/webui-session-pagination/`） | 7 张截图 + 2 份原始结果 JSON，全部断言通过 |
| 语法 | `node --check webui/static/sessions.js`；`node --check webui/static/i18n.js` | 均通过 |
| 两文件直跑 | `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py tests/webui/test_sessions_frontend_pagination.py -- -q` | 19 passed |

### 2.1 真实浏览器验收详情

环境：macOS，headless Chrome 159（CDP 9225），隔离 fixture `/tmp/intellect-webui-e2e-state-20261230`（55 个合成会话 `E2E Session 00..54`，不读真实用户会话），WebUI 端口 9128。

| 场景 | 观察结果 | 截图 |
|---|---|---|
| 首屏分页 | 请求 `limit=50&source_kind=webui&include_archived=0`；50 行、`has_more=true`、`total=55`、`counts.webui=55`、按钮 `Load more` | `01-initial-page.png` |
| Load more | 第 2 页请求 `limit=50&cursor=...`；55 行且 55 个唯一 `data-sid`；`loadedLimit=100`、`has_more=false`、按钮消失 | `02-after-load-more.png` |
| 搜索 / 清空 | 输入 `E2E Session 0`：请求 `q=E2E Session 0`（无 limit/cursor），10 行、无 Load more；清空后回到 `limit=50`、50 行 + Load more | `03-search-filter.png`、`07-search-filter-zh.png` |
| 加载中 + 失败 + 重试 | 中文 locale 下按钮 `加载中…` 且 `disabled=true`；CDP 拦截并连续失败 `api()` 的 3 次尝试（每次均带同一 cursor）；toast `加载更多会话失败：Failed to fetch`；列表保持 50 行、按钮恢复 `加载更多`、cursor 保留；随后重试成功 55 行 | `04-zh-loading.png`、`05-zh-failure-toast.png` |
| SSE 刷新路径 | `refreshSessionList('event')` 发出 `limit=100`（无 cursor）请求；列表保持 55 行 | 结果 JSON |
| 30s 轮询路径 | `renderSessionList({deferWhileInteracting:true})`（`startGatewayPollFallback` 的回调）发出 `limit=100`（无 cursor）请求；列表保持 55 行 | 结果 JSON |
| 项目筛选 | 点击 `Unassigned` 发出 `project_id=__none__&limit=50` 并重置为 50 行 + Load more；点 `All` 恢复 50 行 + Load more | 结果 JSON |
| 活动会话 focus | `loadSession('e2e000000054')` 后刷新请求带 `focus_session_id=e2e000000054`；列表 51 行（50+focus），活动行高亮；再 Load more 去重为 55 行（非 56） | `06-active-session-focus.png` |

> 原始结果：`results/webui-session-pagination/browser-e2e/e2e-extended-result.json`、`e2e-zh-shots-result.json`；脚本副本同目录。首次 `initialReqs` 捕获到两次相同 `limit=50` 请求，可能是页面切换前旧页轮询与新页首屏请求各一次（监听器在导航前启用）；未进一步区分，不影响验收结论。

## 3. 交付物

- 代码：`webui/api/routes.py`、`webui/static/sessions.js`、`webui/static/style.css`、`webui/static/i18n.js`
- 测试：`tests/webui/test_sessions_cursor_pagination.py`（7 例）、`tests/webui/test_sessions_frontend_pagination.py`（12 例，含 12 locale × 3 key 断言）
- 文档：`docs/webui-session-pagination-manual.md`、`docs/plans/2026-12-30-webui-session-cursor-frontend-analysis.md`（前置分析）
- 九步：`outline/webui-session-pagination-research.md`、`outline/webui-session-pagination.md`、`cases/webui-session-pagination/TC-WSP-*.md`、`spec/webui-session-pagination-spec.md`、本报告
- 浏览器证据：`tests/e2e-tests/results/webui-session-pagination/`（README、7 张截图、fixture/脚本/原始 JSON）

## 4. 受限注记（R6）

1. **浏览器验收是本地一次性 harness**：使用 headless Chrome + CDP 与隔离 fixture 完成，脚本已归档但未接入 CI；fixture 无 CLI 会话/归档/跨 profile 数据，因此来源页签切换、归档开关、all_profiles 的浏览器侧未直接验证，由后端与静态契约测试覆盖。建议后续需要持续回归时引入 Playwright/CDP harness 并不依赖真实 home。
2. **批量操作范围**：批量全选/操作仍只覆盖已加载的 `_allSessions`（分页后的当前加载集合）；跨全部会话的批量语义未实现。
3. **q 模式计数**：服务端 counts 为标题 q 过滤后口径；内容搜索（`/api/sessions/search`）命中不改变页签/归档计数，可能和旧客户端在内容搜索时略有差异。q 非空时请求全量，保证标题+内容搜索结果完整。
4. **i18n 范围**：3 个新 key 覆盖 12 locale 与按钮/toast；`{0}` 仍展示底层错误详情（浏览器原生英文如 `Failed to fetch`），toast 的公共 `Copy` 按钮未本地化（公共组件，非本功能文案）。切换语言后按钮在下次渲染使用新文案。
5. **all_profiles**：`panels.js` 中直接写 `_showAllProfiles` 的调用不在本轮写入范围；由 `renderSessionList` scope 指纹兜底重置分页，并暴露 `window._setShowAllProfiles`。
6. **api 重试语义**：`api()` 对网络错误最多 3 次尝试；本次失败用例通过 CDP Fetch 让 3 次全部失败后验证 toast/保留 cursor/可重试。
7. **验证范围**：未跑全量仓库测试；只跑 WebUI 目录（259 tests）、两文件直跑（19 tests）、JS 语法检查与浏览器 E2E。`test_durations.json` 已还原。
8. **前端 payload 体积**：未做真实大列表基准；默认首屏 limit=50，refresh 为已加载范围（无 cursor，超 500 分片补齐）。
9. **抓包重复请求观察**：扩展脚本 `initialReqs` 曾记录两次相同 `limit=50` 请求，可能是导航前旧页轮询与新页首屏请求叠加；未进一步区分，记录备查。

## 5. 与 WebUI 左侧主导航栏的关系（结论：不重复）

- **左侧主导航栏**：`webui/static/index.html` 的 `nav.rail`（`Primary navigation`）是应用级面板导航；`switchPanel()`（`webui/static/panels.js`）负责在 Chat、Wiki、Tasks、Kanban、Skills、Memory、Journey、Spaces、Agents、Todos、Insights、Logs、Settings 间切换，并负责桌面侧栏折叠、移动端 `.sidebar-nav` 镜像。`panels.js` 中没有 `/api/sessions` 或 `_sessionList*` 逻辑。
- **会话列表分页**：位于 Chat 面板的 `.sidebar` 内，由 `webui/static/sessions.js` 请求 `/api/sessions` 的 `limit`/`cursor` 并负责追加、按 loadedLimit 刷新、搜索/项目筛选和活动会话 focus；不负责面板路由。
- **交集**：仅布局/交互层面——rail 的 Chat 图标在桌面端可折叠侧栏，从而隐藏会话列表；两者职责不同，没有功能重复。若未来 rail 增加“会话/历史”面板并复用同一会话列表，才需重新评估重叠。

## 6. 遗留建议

- 若需持续浏览器回归，将 `results/webui-session-pagination/browser-e2e/` 归档脚本整理为 Playwright/CDP harness，并补充 CLI/归档/多 profile fixture。
- 将批量全选语义改为明确的“已加载 N 项”或提供 server-side 批量操作。
- 让 `panels.js` 的 all_profiles 切换走 `_setShowAllProfiles`。
- 评估是否对 toast 的错误详情做二次本地化/隐藏（当前 `{0}` 为原始错误文本），以及公共 `Copy` 按钮的多语言。

## 7. 九步闭环声明

1. 调研：`outline/webui-session-pagination-research.md`
2. 手册：`docs/webui-session-pagination-manual.md`（含 i18n 与左侧导航关系）
3. 手册↔代码检视：差异/限制记入本报告 §4 与 spec §4
4. 大纲/用例：`outline/webui-session-pagination.md`、`cases/webui-session-pagination/`（新增 TC-WSP-D 浏览器用例）
5. 执行与缺陷：`spec/webui-session-pagination-spec.md` F-01..F-09
6. 修复：源码 + 测试 + i18n（用户预先授权，连续执行）
7. 审查/构建：`node --check`（sessions.js、i18n.js）、静态契约测试、WebUI 回归、真实浏览器 E2E 通过
8. 回归：WebUI 目录 26 文件 / 259 tests 全绿；新增/覆盖 19 例通过
9. 终检/报告/归档/记忆：本报告 + spec + 手册 + 用例 + 浏览器证据；项目记忆见下

### 项目记忆更新

- 回归口令：`scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py tests/webui/test_sessions_frontend_pagination.py -- -q`；目录回归 `scripts/run_tests.sh tests/webui/ -- -q`。
- 后端契约：`/api/sessions` 支持 limit/cursor/q/source_kind/project_id/include_archived/focus_session_id；返回 total/counts/focus_session；cursor 带 scope 指纹（scope 不匹配 400）。
- 前端状态：`_sessionListNextCursor/_sessionListHasMore/_sessionListLoadedLimit/_sessionListLoadingMore/_sessionListCounts`；Load more 消费 cursor；q 非空回退全量；scope 变化调用 `_resetSessionListPagination*`。
- i18n：`webui/static/i18n.js` 12 locale 含 `session_load_more`、`session_load_more_loading`、`session_load_more_failed`（`{0}` 错误详情）；`sessions.js` 全部走 `t()`。
- 浏览器 E2E 证据：`tests/e2e-tests/results/webui-session-pagination/`（隔离 55 会话 fixture + headless Chrome CDP；非 CI harness）。
- 左侧 `nav.rail` 是应用级面板导航（`panels.js switchPanel`），与会话分页不重复；Chat 面板内 `.sidebar` 才是会话列表。
- 无浏览器 E2E harness 的旧口径已更新：现在有本地 CDP 验收证据；改动后仍需跑 `node --check webui/static/sessions.js webui/static/i18n.js`（分别执行）与上述测试；测试 runner 会改写 `test_durations.json`，提交前还原。

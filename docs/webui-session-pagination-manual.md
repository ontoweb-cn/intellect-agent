# WebUI 会话列表分页（webui-session-pagination）用户手册

> 日期：2026-12-30；对应 R-07 Phase A（后端契约）/ Phase B（前端消费 next_cursor）。
> 验收记录与截图：`tests/e2e-tests/results/webui-session-pagination/README.md`；交付报告：`tests/e2e-tests/reports/REPORT-webui-session-pagination-2026-12-30.md`。
>
> **后续评审修复（code-review-fixes，2026-12-30）**：游标排序键现为 `(pinned, timestamp, session_id)`（旧置顶会话首屏可见）；API server 游标绑定 scope/session 且 `limit=0` 返回空页；WebUI 列表在 dedupe/cap 后统一按键重排；import refresh/消息合并兼容 UID；前端刷新循环增加 generation/seenCursors 护栏、未知 UID 400 回退；详见 [code-review-fixes-manual.md](/Users/simon/workspace/intellect-agent/docs/code-review-fixes-manual.md) §7 与 [REPORT-code-review-fixes-2026-12-30.md](/Users/simon/workspace/intellect-agent/tests/e2e-tests/reports/REPORT-code-review-fixes-2026-12-30.md)。

## 1. 默认行为

- 打开 WebUI 会话列表（无搜索内容）时，首屏只请求最近 50 条会话（`limit=50`），列表底部若有更多会话显示 **Load more**（中文为 `加载更多`）。
- 点击 **Load more**：带上一页返回的 `next_cursor` 请求下一页，结果追加到列表，不重复、不丢失已显示行；加载中按钮禁用并显示 `Loading…`（中文 `加载中…`），成功/失败会恢复；失败弹出本地化 toast，可再次点击重试。
- 侧栏列表继续按原有时间/固定/日期分组与虚拟滚动渲染。活动会话若不属于首屏，会由服务端 `focus_session` 补入列表，保证当前会话在侧栏可见。

## 2. 刷新、SSE 与轮询

- 30 秒 gateway fallback 轮询、SSE `sessions_changed`、窗口重新可见/Focus 等刷新，在无搜索词时按当前**已加载范围**（`limit=_sessionListLoadedLimit`，不带 cursor）重取，避免已加载的后续页被第一页覆盖。
- 搜索词 q 非空时退出分页，请求全量（不传 limit/cursor），保持标题过滤与 `/api/sessions/search` 内容搜索的完整性；清空搜索后恢复分页（回到 50 条并重新发起首屏请求）。

## 3. 筛选与计数

- 来源页签（WebUI/CLI）、项目筛选（All/Unassigned/具体项目）、归档开关、全部 profile（若可用）都通过 `/api/sessions` 的查询参数在服务端过滤；切换这些状态会重置游标/已加载范围并重新请求。
- 页签计数、归档数量、“Unassigned”芯片是否显示优先采用服务端 `counts{webui,cli,archived,unassigned}`；旧响应缺这些字段时退回原有客户端计算。
- 服务端过滤与现有客户端过滤同时保留（幂等），客户端排序/分组/虚拟化逻辑不变。

## 4. 接口契约（供排查）

`GET /api/sessions`：

- 旧行为：不带分页参数仍返回全量 `sessions`。
- 新参数：`limit`、`cursor`、`q`、`source_kind=webui|cli`、`project_id`（`__none__` 表示未分配）、`include_archived=0|1`、`focus_session_id`（以及已有 `all_profiles=1`）。
- 新响应字段：`total`、`counts{webui,cli,archived,unassigned}`、`focus_session`（活动会话不在当前页时）；`limit`、`has_more`、`next_cursor` 保持。
- `cursor` 绑定筛选 scope；切换搜索/来源/项目/归档/all_profiles 后旧 cursors 不能复用（返回 400，前端应已重置）。

## 5. 错误路径

- 非法 limit（非 1..500）/非法或跨 scope cursor：HTTP 400，JSON `error` 含原因；前端保留原列表并提示可重试（load more 路径）。
- 下一次请求失败：不清空已加载列表；toast 提示，允许再次点击 Load more。`api()` 对网络错误最多尝试 3 次（首次 + 2 次重试），因此网络类失败会在 3 次尝试都失败后弹 toast；cursor 保留。
- 无更多数据：`has_more=false`、`next_cursor=null`，不渲染 Load more；刷新成功后按钮按新状态显示/隐藏。
- `q` 非空且无结果：沿用原搜索空态/页签逻辑；清空搜索恢复分页首屏。

## 6. i18n 文案

Load more 相关 UI 已接入 `webui/static/i18n.js`，12 个 locale（en、zh、zh-Hant、it、ja、ru、es、de、pt、ko、fr、tr）均有以下 key：

| key | en 示例 | zh 示例 | 用途 |
|---|---|---|---|
| `session_load_more` | Load more | 加载更多 | 按钮默认文案 |
| `session_load_more_loading` | Loading… | 加载中… | 加载中按钮文案（同时 `disabled` + `aria-busy=true`） |
| `session_load_more_failed` | Failed to load more conversations: {0} | 加载更多会话失败：{0} | 失败 toast；`{0}` 为底层错误详情（如浏览器原生 `Failed to fetch`） |

- `sessions.js` 通过 `t('session_load_more')`、`t('session_load_more_loading')`、`t('session_load_more_failed', err)` 取值；locale 缺失时 `t()` 自动回退英文。
- 切换语言后，列表重新渲染时按钮使用新文案；其余既有公共 UI 文案（如 toast 的 Copy 按钮）不在本次 key 范围内。

## 7. 与 WebUI 左侧主导航栏的关系（不重复）

- 左侧图标栏是 `webui/static/index.html` 中的 `nav.rail`（`aria-label="Primary navigation"`），由 `switchPanel()`（`webui/static/panels.js`）在应用级面板之间切换：Chat、Wiki、Tasks、Kanban、Skills、Memory、Journey、Spaces（workspaces）、Agents（profiles）、Todos、Insights、Logs、Settings。移动端在 `.sidebar-nav` 中镜像同一组 `data-panel` 按钮；桌面端点击已激活的 rail 图标还会折叠侧栏。
- 会话分页属于 Chat 面板 `.sidebar` 内的会话列表（`sessions.js`）：请求 `/api/sessions` 的 `limit`/`cursor`、追加下一页、按 loadedLimit 刷新、搜索/项目筛选、活动会话 focus。它不负责面板切换。
- 结论：**不重复**。一个是“去哪个应用面板”的导航，一个是“Chat 面板内会话列表加载多少条”的数据分页；`panels.js` 中没有 `/api/sessions` 或 `_sessionList*` 逻辑，rail 也没有会话/历史列表面板。唯一交集是 rail 的 Chat 图标可折叠侧栏从而隐藏会话列表，属于布局交互。
- 若未来在 rail 新增“会话/历史”面板并复用同一列表数据，才需要重新评估是否重复。

## 8. 非目标/限制

- 不改变消息历史的 `msg_before`/`msg_limit` 机制。
- 未改 API server 的 session 接口（其自身已有 limit/offset/cursor，见 R-07 报告）。
- 批量全选/批量操作仍只覆盖当前的 `_allSessions`（已加载页集合）。
- `q` 模式下服务端 counts 为标题匹配口径，内容搜索命中不改变页签/归档计数。
- 本次真实浏览器验收使用隔离 fixture（55 个合成会话），覆盖首屏、Load more、加载中/失败/重试、SSE/轮询刷新、项目筛选、搜索、活动会话 focus；CLI 来源页签、归档与跨 profile 过滤由后端/静态契约测试覆盖。

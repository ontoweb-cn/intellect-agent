# WebUI 会话列表消费 `next_cursor` 的前端分析

> **日期**：2026-12-30
> **状态**：**Phase A/B 已按本方案实施**（2026-12-30，后续轮次）：后端补齐服务端过滤/counts/focus/scope，前端默认 limit=50 并消费 next_cursor；随后补齐 Load more 的 12 locale i18n 与本地真实浏览器 E2E（隔离 55 会话 fixture，证据在 `tests/e2e-tests/results/webui-session-pagination/`）。验证与限制见 `tests/e2e-tests/reports/REPORT-webui-session-pagination-2026-12-30.md`。下文保留当时的问题分析，作为决策依据。
> **前置**：后端 `GET /api/sessions` 已支持可选 `limit`（1..500）/`cursor`，返回 `has_more` 与不透明 `next_cursor`；默认（不带分页参数）仍返回全量。实现与测试见 `tests/webui/test_sessions_cursor_pagination.py`、`tests/plugins/platforms/test_api_server_session_pagination.py`。
> **结论**：这不是在 `renderSessionList()` 里把 URL 加上 `limit=50` 就能完成的小改动。当前前端把 `_allSessions` 当作**完整列表**，并用它计算搜索、计数、项目/归档/来源过滤、选中状态与刷新合并；在这些假设迁移之前直接把默认请求改为分页，会出现“搜索搜不到未加载会话、计数变少、刷新丢页、活动会话不在侧栏”等回归。建议先做“分页模式 + 服务端摘要 + 搜索/筛选时回退全量”的二阶段接入，不要直接切默认。

---

## 1. 当前调用链与状态

1. 主动加载/刷新：`webui/static/sessions.js::renderSessionList()`（约 2479 行）
   - 并发请求 `/api/sessions`（有 `all_profiles=1` 时带查询串）和 `/api/projects`；
   - 用自增 `_renderSessionListGen` 丢弃过期响应；
   - 交互中（hover/focus/滚动）时延迟应用响应；
   - 成功后调用 `_applySessionListPayload(sessData, projData)`。
2. 应用响应：`_applySessionListPayload()`（约 2443 行）
   - `_allSessions = _mergeOptimisticFirstTurnSessions(serverSessions)`；`_allProjects = projData.projects`；
   - `_otherProfileCount`、`server_time`/`server_tz`、流式状态、轮询、SSE 初始化；
   - 调 `renderSessionListFromCache()`。
3. 渲染：`renderSessionListFromCache()`（约 3478 行）
   - **客户端**按 `_allSessions` 做标题搜索、内容搜索结果合并、来源（webui/cli）分页签计数、项目筛选、归档显示/计数、固定与日期分组；
   - 计算 `webuiSessionCount`、`cliSessionCount`、`archivedCount` 等；
   - 只渲染当前虚拟窗口（`SESSION_VIRTUAL_THRESHOLD_ROWS = 80`）的会话行；
   - 最后附加“选择模式”“归档显示”等控制。
4. 刷新来源：SSE `sessions_changed`、visibilitychange/focus、30 秒 gateway fallback 轮询、删除/归档/移动后的 `renderSessionList()`，全部走同一 `renderSessionList()` → 全量替换路径（`refreshSessionList()` 约 2595 行）。
5. 已有“分页”先例是消息而非会话：`_loadOlderMessages()`（约 1528 行）采用“请求更大的累计 `msg_limit`”并把结果与当前消息比对/合并；它依赖消息的 generation 和尾缀连续性校验，不适用于会话列表元数据。

## 2. 为什么不能直接改默认请求

| # | 现状假设 | 直接分页后的后果 |
|---|---|---|
| 1 | `_allSessions` 是完整列表；标题搜索 `titleMatches=_allSessions.filter(...)`；`filterSessions()` 先做客户端标题过滤，再异步合并 `/api/sessions/search` 内容结果 | 只加载第一页后，标题搜索只覆盖已加载会话；内容搜索可能命中未加载会话，但合并/标题 ID 去重基于不完整集合 |
| 2 | 来源分页签计数、`archivedCount`、`webuiSessionCount/cliSessionCount` 都从 `_allSessions` 计算 | 计数变少；“Show N archived”可能出现/消失错误；切到 CLI 页签可能因第一页没有 CLI 会话而显示空 |
| 3 | 项目筛选条 `hasUnprojected`、项目计数、归档过滤都是客户端对 `_allSessions` 的结果 | 第一页没有某项目/未分配会话时 UI 不显示该筛选；选中项目后翻页与过滤顺序互相影响 |
| 4 | 刷新/SSE/轮询都调用 `renderSessionList()`，`_applySessionListPayload` 直接 `_allSessions = serverSessions` | 用户点“Load more”后一次 30 秒轮询或 SSE 事件就把已加载的后续页丢掉；反过来若简单合并旧行，则已删除/归档/移动的旧行会残留 |
| 5 | 活动会话通过 `_activeSessionIdForSidebar()` 与 `_allSessions` 中的行做锚点、自动滚动与展开 | 活动会话不在第一页时侧栏不显示 active 行，虚拟滚动/日期分组也不会锚定它；`loadSession` 仍能打开但侧栏状态不一致 |
| 6 | 乐观首轮会话 `_mergeOptimisticFirstTurnSessions()` 合并到完整列表；`_allSessions.length` 被用于 select-all、批量操作、无会话判断 | 分页后“全选”实际只选已加载页；乐观行可能与后续页重复，需要按 `session_id` 去重并决定谁覆盖谁 |
| 7 | 搜索、筛选、日期分组、固定排序、归档开关全部在前端；服务端响应没有 total/各来源计数/各项目计数 | 无法在不加载所有会话的情况下给出正确的计数/空态/过滤条；服务端已有 `/api/sessions/search` 仅覆盖内容/FTS 搜索，标题过滤仍是客户端 |
| 8 | 删除/归档/移动后 `renderSessionList()` 重新拉全量 | 分页状态下要么重新加载全部页（收益大幅缩水），要么需要增量更新本地页；当前没有页缓存/游标状态 |

补充：`_sessionTimestampMs()` 使用 `last_message_at || updated_at || created_at`，服务端 WebUI 排序键使用 `_session_sort_timestamp`（还有 `started_at` 兜底）；切换为服务端 cursor 后，渲染端的二次 `sort` 与游标顺序在极少数缺字段行上可能不一致，应统一排序键。

## 3. 可选的接入层级

### 方案 A（推荐先做）：分页模式 + 服务端摘要 + 搜索/筛选回退全量

保留“默认全量”作为兼容路径；只在“无搜索、无项目筛选、无归档切换、无 CLI 来源混合”的主列表启用分页，并增加“加载更多”。

**后端契约增补（小）**

- `/api/sessions` 在分页响应中增加 `total`（当前 scope 下总行数）与摘要计数：至少 `counts: {all, webui, cli, archived}`；项目筛选下可增加当前项目/未分配计数。计数必须与 cursor 相同的过滤、profile scope、dedupe、CLI cap 口径一致。
- `focus_session_id`（可选）：确保活动会话在返回页中（即使它在第一页之后）；或返回 `focus_included`/该会话的独立元数据。前端可在首屏用活动会话 id 携带该参数。
- `cursor` 增加 scope 指纹（profile/all_profiles/来源/项目等）并在不匹配时返回 400 或由前端重置；避免跨 scope 复用游标导致漏行。
- 现有 `message_uid`/消息游标不变。

**前端（中等）**

- 新状态：`_sessionPages`（或 `_allSessions` + `_sessionListHasMore/_sessionListCursor/_sessionListLoadedCount`）、请求 generation、加载中标志；`_applySessionListPayload` 增加 `append` 模式（按 `session_id` 去重、不覆盖 `_allProjects`/事件初始化等副作用），`renderSessionList()` 在分页模式请求 `limit=50`。
- 刷新策略：SSE/轮询以 `limit=loadedCount` 重取已加载范围（不丢页），或先取第一页 + 用合并规则更新已加载行；删除/归档后的处理需显式重新加载已加载范围并在 summary 计数变化时保留 cursor 一致性。推荐前者（简单、仍小于全量）。
- UI：在 `renderSessionListFromCache()` 的分组/虚拟列表之后加“加载更多”哨兵按钮（沿用消息 `_loadOlderMessages()` 的加载中/失败重试文案与防重复点击），点击带 `cursor` 请求下一页，追加后更新 `has_more/next_cursor`；保留滚动位置。
- 搜索/项目/归档/CLI 来源筛选：切换时退出分页、请求全量（或先重置到第一页并禁用依赖完整列表的计数），避免搜索/筛选只覆盖已加载页；无筛选时再恢复分页。这样不需要立刻重写所有客户端过滤逻辑。
- 活动会话：首屏带 `focus_session_id`；若后端暂不增加该字段，前端在首屏加载后若活动会话不在页内，可额外请求一次该会话的载荷（需要服务端支持按 id 获取 session 元数据，现有 `/api/session?session_id=...` 可能可用）或暂时回退全量加载。需二选一并测试。
- 所有分页状态变更（profile 切换、项目切换、搜索、归档、CLI 开关、新会话）必须重置 cursor 并 bump generation，丢弃旧响应。

**验收（建议）**：首屏请求带 limit；默认无筛选时只返回第一页且能连续加载；每页无重复/无遗漏；活动会话可见；计数与全量口径一致；搜索/筛选正确覆盖未加载会话；SSE/轮询不丢已加载页；切换 scope 后游标重置；错误 cursor 给出可恢复提示；用浏览器/接口双证据记录（R6 说明测试环境）。

### 方案 B（后续）：完整前端状态迁移并默认分页

需要额外完成：把标题搜索、项目/归档/来源筛选改为服务端查询与摘要；客户端只渲染页缓存并统一排序键；把批量选择/全选、归档计数、select-all 语义改成“已加载”或提供 server-side actions；重构 `_applySessionListPayload` 的强副作用；完整浏览器回归。`_allSessions` 被 100+ 处引用（本文件内搜索、分组、过滤、选中、刷新等），不是小改动，建议在方案 A 稳定后再做。

## 4. 建议决策与工作量

- **当前默认保持全量**是合理的兼容策略：API/WebUI 后端的 cursor 已可用，现有 UI 不受影响；不建议为了“用了 cursor”而牺牲正确性。
- 先做方案 A 的**后端摘要 + focus**（约 S）与**前端分页模式/load more**（约 M；含状态/错误/测试）。前端消费 `next_cursor` 的“最小可用版本”应至少满足：①无筛选首屏分页；②可加载更多且不丢页；③活动会话可见；④搜索/筛选仍正确（回退全量）；⑤计数正确。否则只是形式上用了 cursor。
- 方案 B（默认分页 + 服务端搜索/筛选完整迁移）约 M–L，需单独排期与浏览器回归；本次未实施。
- 若短期只想验证后端 cursor 收益，可在非默认的设置项/URL 参数（例如 `paged=1`）下让 WebUI 使用方案 A，再做灰度；不要把未完成摘要/搜索语义的分页直接作为默认。

## 5. 测试与验收建议（供后续实施）

1. 后端：`tests/webui/test_sessions_cursor_pagination.py` 扩展 total/counts/focus/scope-fingerprint 不匹配等合同；`tests/plugins/platforms/test_api_server_session_pagination.py` 已有分页/非法 cursor 回归。
2. 前端状态单测（若现有 JS 测试设施不足，可抽出纯函数）：`mergeSessionPages` 去重/覆盖规则、`resetPaginationOnScopeChange`、cursor 过期处理；服务端请求参数快照。
3. 浏览器级（在可运行 WebUI 的环境）：首屏 payload 大小 vs 全量；加载更多无重复；30 秒轮询/SSE 后已加载页仍在；活动会话在首页后仍可见；切 profile/搜索/项目/归档/CLI 页签正确；删除/归档后计数与列表一致；错误 cursor 的恢复文案。
4. R6 记录：本次只做分析，未改前端；无 UI 截图。

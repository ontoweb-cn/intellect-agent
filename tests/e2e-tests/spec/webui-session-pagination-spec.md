# webui-session-pagination Spec

> 日期：2026-12-30；模块：WebUI 会话列表分页（R-07 Phase A/B）
> 输入：`docs/plans/2026-12-30-webui-session-cursor-frontend-analysis.md`、R-07 报告
> 授权：用户直接指示“调用九步交付分两阶段实施”，已按此实施；未另设人工审批等待点。

## 1. 缺陷/缺口与修复

| 编号 | 现状 | 根因/影响 | 修复 |
|---|---|---|---|
| F-01 | WebUI 默认拉全量 `/api/sessions` | 会话多时首屏负载大；后端 cursor 从未被前端使用 | 无 q 时默认 `limit=50`；`_sessionListLoadedLimit` 记录已加载范围；refresh 按该范围无 cursor 重取 |
| F-02 | 分页后刷新/SSE/30s 轮询会全量替换 `_allSessions` | 已加载页丢失 | `_applySessionListPayload` 支持 replace/append；refresh 按 loadedLimit 重取；>500 时用 cursor 分片补齐；append 只合并新页 |
| F-03 | 前端需要 total/counts 才能正确展示页签/归档/项目 | 仅加载一页时客户端计数错误 | `/api/sessions` 增加 `total`、`counts{webui,cli,archived,unassigned}`；前端优先用服务端 counts，缺失回退 |
| F-04 | 活动会话可能在第一页之外 | 侧栏 active 行/锚点缺失 | 请求带 `focus_session_id`；后端返回页外 `focus_session`，前端按 session_id 去重合并 |
| F-05 | 搜索/来源/项目/归档/all_profiles 是客户端过滤 | 分页后过滤只覆盖已加载页或 scope 混用 cursor | 后端增加 `q`/`source_kind`/`project_id`/`include_archived`；cursor 绑定 scope 指纹；前端 scope 变化重置分页并重新请求；q 非空回退全量以保持内容搜索完整 |
| F-06 | 无 Load more/错误重试 | 用户无法加载更多；失败可能重复请求 | 新增 `loadMoreSessions`、底部 Load more 按钮、加载中禁用、generation+scope 双守卫、失败 toast 保留 cursor 可重试；按钮样式 `.session-load-more` |
| F-07 | 删除后回退只取第一个会话的请求仍全量 | 小优化/一致性 | 两处 `api('/api/sessions')` 改为 `?limit=1` |
| F-08 | 请求响应异常/undefined 可能清空列表 | api 重定向/失败时 `_fetchSessionListForRefresh` 可能返回空表 | 强制校验响应 `sessions` 为数组，否则抛错由 catch 保留旧列表（Load more 则 toast） |
| F-09 | Load more / Loading / 失败 toast 为英文硬编码 | 12 locale 无法本地化该功能文案 | `i18n.js` 12 locale 增加 `session_load_more`、`session_load_more_loading`、`session_load_more_failed`（`{0}` 错误详情）；`sessions.js` 改用 `t()`；静态测试断言 12×3 key |

## 2. 方案取舍

- **服务端过滤 + 客户端过滤并存**：服务端按真实 scope 过滤/分页，客户端现有过滤逻辑保留（幂等），避免重写排序/分组/虚拟化。
- **q 仍走全量**：`/api/sessions/search` 内容搜索独立于标题过滤；保留 q 全量请求可保证标题结果与内容结果合并的完整性；默认分页仅针对无搜索词列表。
- **cursor 带 scope 指纹**：任何影响列表的 scope 变化（all_profiles、active_profile、show_cli_sessions、q、source_kind、project_id、include_archived）后旧 cursor 返回 400；前端请求前/响应后都校验 scope 并重置。
- **active focus 不参与 cursor 位置**：focus_session 独立返回，避免插入一条页外行破坏 keyset 连续分页。
- **默认行为兼容**：后端无参数仍返回全量；前端 q 非空仍全量；旧 `msg_before`/`msg_limit` 不变。
- **与左侧主导航栏不重复**：`nav.rail`（`panels.js switchPanel`）是应用级面板导航；会话分页只在 Chat 面板 `.sidebar` 内消费 `/api/sessions`，不改变 rail/panel 切换逻辑（详见报告 §5）。

## 3. 验证结果

| 验证 | 命令 | 结果 |
|---|---|---|
| 后端契约 | `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py -- -q` | **7 passed** |
| 前端静态契约 | `scripts/run_tests.sh tests/webui/test_sessions_frontend_pagination.py -- -q` | **12 passed**（含 i18n 12 locale × 3 key 覆盖） |
| 两文件 | `scripts/run_tests.sh tests/webui/test_sessions_cursor_pagination.py tests/webui/test_sessions_frontend_pagination.py -- -q` | **19 passed** |
| WebUI 目录 | `scripts/run_tests.sh tests/webui/ -- -q` | **26 files / 259 passed**（含新增 2 文件） |
| JS 语法 | `node --check webui/static/sessions.js`、`node --check webui/static/i18n.js` | 均通过 |
| 真实浏览器 E2E | headless Chrome 159 + CDP + 隔离 55 会话 fixture（`tests/e2e-tests/results/webui-session-pagination/`） | 首屏 50、Load more 55、搜索/筛选、SSE/轮询保页、活动会话 focus、中文加载中/失败/重试全部通过；7 张截图 + 原始 JSON |
| 队友 Node vm 冒烟（非仓库/非浏览器） | 临时 Node vm 跑 10 个场景（query/focus、loadMore 去重/副作用、refresh、q 全量、generation、错误重试、scope 重置、防抖、all_profiles、>500 分片） | 全部通过（队友报告） |

## 4. 限制/风险（R6）

1. **真实浏览器 E2E 为本地一次性 harness**：已完成 headless Chrome + CDP 验收并归档脚本/截图/JSON，但未接入 CI；fixture 无 CLI 会话、归档、跨 profile 数据，这些范围由后端与静态契约测试覆盖。后续需要持续回归时建议引入 Playwright/CDP harness。
2. **批量选择/全选范围**：`_allSessions` 仅已加载页，批量全选/操作覆盖已加载会话；跨全部会话的批量语义未实现（按需另立）。
3. **q 模式下 counts 口径**：服务端 counts 是 q（标题）过滤后口径，`/api/sessions/search` 内容搜索命中不改变页签/归档计数；与旧客户端在内容搜索时的计数可能略有差异。
4. **i18n 范围**：3 个 key 已覆盖 12 locale 与按钮/toast；`{0}` 仍为底层错误详情（浏览器原生 `Failed to fetch`），toast 公共 `Copy` 按钮不在本次 key 范围。切换语言后按钮在下次渲染使用新文案。
5. **all_profiles 直接赋值**：`panels.js` 仍有直接写 `_showAllProfiles` 的地方（本轮写入范围外）；通过 `renderSessionList` 的 scope 指纹兜底检测并重置分页，另暴露 `window._setShowAllProfiles`；未改面板 UI handler。
6. **默认来源过滤**：继续沿用现有 `_sessionSourceFilter` 默认 `'webui'`；服务端 `source_kind` 与之对齐。
7. **前端未打真实 payload 体积基准**；仅保证默认请求为 limit=50、refresh 为 loadedLimit 无 cursor。
8. **抓包重复请求观察**：扩展脚本 `initialReqs` 曾记录两次相同 `limit=50` 请求，可能是导航前旧页轮询与新页首屏请求叠加；未进一步区分，记录备查。

## 5. 裁决

- 按用户预先授权实施两阶段；i18n 与浏览器验收已完成；限制登记于报告 §4，不阻塞交付。

# TC-WSP-D — 真实浏览器 E2E（headless Chrome + CDP）

截图目录：`tests/e2e-tests/results/webui-session-pagination/`；原始结果与脚本：同目录 `browser-e2e/`；复现步骤见同目录 `README.md`。

环境：macOS，headless Chrome 159（CDP 9225），本地 WebUI 9128，隔离 fixture `/tmp/intellect-webui-e2e-state-20261230`（55 个合成会话 `E2E Session 00..54`，profile default）。未使用真实用户会话数据；非 CI harness。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-WSP-D1 | 打开 WebUI 会话列表 | 请求 `limit=50&source_kind=webui&include_archived=0`；50 行、`has_more=true`、`total=55`、显示 `Load more`；中文 locale 显示 `加载更多` | `01-initial-page.png`、JSON |
| TC-WSP-D2 | 点击 Load more | 带 `cursor` 请求下一页；55 行且唯一 id=55；按钮消失、`loadedLimit=100`、`has_more=false` | `02-after-load-more.png`、JSON |
| TC-WSP-D3 | 中文下拦截 Load more（加载中/失败） | 按钮 `disabled` 且显示 `加载中…`；`api()` 3 次尝试均失败后弹 toast `加载更多会话失败：Failed to fetch`；列表仍 50 行、按钮恢复 `加载更多`、cursor 保留 | `04-zh-loading.png`、`05-zh-failure-toast.png`、JSON |
| TC-WSP-D4 | 失败后在线重试 | 再次点击成功：55 行去重、按钮消失 | JSON |
| TC-WSP-D5 | SSE 刷新 / 30s 轮询刷新 | `refreshSessionList('event')` 与 `renderSessionList({deferWhileInteracting:true})` 均请求 `limit=100`（无 cursor）；刷新后仍 55 行 | JSON |
| TC-WSP-D6 | 项目筛选 | 点 Unassigned：请求带 `project_id=__none__&limit=50`，重置为 50 行 + Load more；点 All 恢复 | JSON |
| TC-WSP-D7 | 搜索/清空 | 输入 `E2E Session 0`：请求仅 `q`（无 limit/cursor），10 行、无 Load more；清空后回 50 行 + Load more | `03-search-filter.png`、`07-search-filter-zh.png`、JSON |
| TC-WSP-D8 | 活动会话 focus | 加载首屏外 `e2e000000054` 后刷新：请求带 `focus_session_id`；列表 51 行（50+focus），活动行高亮；再 Load more 去重后 55 行（非 56） | `06-active-session-focus.png`、JSON |
| TC-WSP-D9 | i18n 按钮/toast | zh 下 `t('session_load_more')`=`加载更多`、`t('session_load_more_loading')`=`加载中…`、`t('session_load_more_failed','boom')`=`加载更多会话失败：boom`；en 下为英文 | JSON |

> 执行结果：D1–D9 全部通过；截图 7 张，原始 JSON：`browser-e2e/e2e-extended-result.json`、`browser-e2e/e2e-zh-shots-result.json`。
> 未覆盖：fixture 无 CLI 会话/归档/跨 profile 数据，来源页签切换、归档开关、all_profiles 由 TC-WSP-A/B 覆盖；失败 toast 的 `{0}` 为浏览器原生错误文本，公共 `Copy` 按钮不在本次 i18n key 范围。

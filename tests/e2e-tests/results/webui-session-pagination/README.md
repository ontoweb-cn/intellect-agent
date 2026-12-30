# WebUI 会话列表分页 — 真实浏览器 E2E 证据

> 日期：2026-12-30；环境：macOS，headless Chrome 159（CDP，端口 9225），本地 WebUI `python -m webui.server`（端口 9128）。
> 数据：隔离 fixture `/tmp/intellect-webui-e2e-state-20261230`，仅 55 个合成会话 `E2E Session 00..54`（profile `default`）；未使用真实用户会话数据。本目录脚本为本次验收的归档副本，非 CI harness。

## 1. 截图

| 文件 | 场景 | 关键断言 |
|---|---|---|
| `01-initial-page.png` | 首屏默认分页 | 请求 `limit=50`、列表 50 行、底部 `Load more`、`has_more=true`、`total=55` |
| `02-after-load-more.png` | 点击 Load more 后 | 返回下一页 5 行，去重合并后 55 行（无重复），按钮消失、`loadedLimit=100` |
| `03-search-filter.png` | 搜索 `E2E Session 0` | 退出分页，请求 `q=E2E Session 0`（无 limit/cursor），标题过滤后 10 行、无 Load more |
| `04-zh-loading.png` | 中文 locale + 加载中 | 按钮禁用并显示 `加载中…`（请求被 CDP Fetch 暂停时截图） |
| `05-zh-failure-toast.png` | 中文 locale + 失败后 | `api()` 3 次尝试均失败；toast `加载更多会话失败：Failed to fetch`；列表保持 50 行、按钮恢复 `加载更多`、cursor 保留可重试 |
| `06-active-session-focus.png` | 活动会话在首屏外在侧栏可见 | `loadSession('e2e000000054')` 后刷新请求带 `focus_session_id=e2e000000054`；列表 50+focus=51 行，活动行高亮 |
| `07-search-filter-zh.png` | 中文 locale 搜索 | 搜索结果 10 行，无 Load more |

## 2. 关键结果（来自 `browser-e2e/e2e-extended-result.json` 与 `e2e-zh-shots-result.json`）

| 场景 | 观察到的请求/状态 |
|---|---|
| 首屏 | `source_kind=webui&include_archived=0&limit=50`；50 行、`has_more=true`、`loadedLimit=50`、`total=55`、`counts.webui=55` |
| Load more | 第 2 页请求带 `limit=50&cursor=...`；55 行、55 个唯一 `data-sid`、按钮消失、`loadedLimit=100`、`has_more=false` |
| 失败重试 | 失败请求均带 `cursor=...`；3 次尝试全部失败后出现本地化 toast；随后重试成功 55 行 |
| SSE `sessions_changed` 刷新路径 | `refreshSessionList('event')` 请求 `limit=100`（无 cursor），刷新后仍 55 行 |
| 30s gateway fallback 轮询路径 | `renderSessionList({deferWhileInteracting:true})` 请求 `limit=100`（无 cursor），刷新后仍 55 行 |
| 项目筛选 Unassigned | 请求带 `project_id=__none__&limit=50`；重置为 50 行 + Load more；点 All 恢复 50 行 + Load more |
| 搜索 / 清空 | 搜索请求 `q=E2E Session 0`（无 limit/cursor）返回 10 行；清空后回 `limit=50`、50 行 + Load more |
| 活动会话 focus | 请求带 `focus_session_id=e2e000000054`；50+focus=51 行，活动行 active；再点 Load more 去重后 55 行（非 56） |
| i18n | `t('session_load_more')` / `t('session_load_more_loading')` / `t('session_load_more_failed','boom')` 在 zh 下为 `加载更多` / `加载中…` / `加载更多会话失败：boom`；en 下为英文；12 locale 由 Python 静态测试覆盖 |

## 3. 复现步骤

```bash
# 1) 隔离 fixture（55 个合成会话）
cd /Users/simon/workspace/intellect-agent
rm -rf /tmp/intellect-webui-e2e-state-20261230 /tmp/intellect-webui-e2e-workspace
mkdir -p /tmp/intellect-webui-e2e-state-20261230/sessions /tmp/intellect-webui-e2e-workspace
INTELLECT_WEBUI_STATE_DIR=/tmp/intellect-webui-e2e-state-20261230 \
  .venv/bin/python tests/e2e-tests/results/webui-session-pagination/browser-e2e/fixture-setup.py

# 2) 启动隔离 WebUI（端口 9128）
INTELLECT_WEBUI_HOST=127.0.0.1 INTELLECT_WEBUI_PORT=9128 \
INTELLECT_WEBUI_STATE_DIR=/tmp/intellect-webui-e2e-state-20261230 \
  .venv/bin/python -m webui.server

# 3) 启动 headless Chrome（另开终端；CDP 端口 9225）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --disable-gpu --no-first-run --no-default-browser-check \
  --remote-debugging-port=9225 --user-data-dir=/tmp/chrome-e2e-profile about:blank

# 4) 运行归档脚本（脚本内 BASE/OUT 按本机路径硬编码，复跑前按需调整）
node tests/e2e-tests/results/webui-session-pagination/browser-e2e/run-e2e.mjs
node tests/e2e-tests/results/webui-session-pagination/browser-e2e/run-e2e-extended.mjs
node tests/e2e-tests/results/webui-session-pagination/browser-e2e/run-zh-shots.mjs
node tests/e2e-tests/results/webui-session-pagination/browser-e2e/retake-after-load-more.mjs
```

脚本文件：

- `run-e2e.mjs`：首屏 / Load more / refresh / 搜索 / 清空（英文）。
- `run-e2e-extended.mjs`：i18n、加载中+3 次失败+重试、SSE/轮询刷新保页、项目筛选、搜索、活动会话 focus+去重；输出 `e2e-extended-result.json`。
- `run-zh-shots.mjs`：中文全量 UI 下的加载中/失败截图与 55 条去重；输出 `e2e-zh-shots-result.json`。
- `retake-after-load-more.mjs`：等 toast 消失后重拍 `02-after-load-more.png`。
- `fixture-setup.py`：生成隔离 fixture。

## 4. 未覆盖 / 备注

- fixture 没有 CLI 会话、归档会话、跨 profile 会话，因此本次浏览器验收未覆盖来源页签切换、归档开关、all_profiles；这些路径由后端契约测试与前端静态契约覆盖。
- 失败 toast 的 `{0}` 是浏览器原生的错误文本（`Failed to fetch`），模板本身已本地化；toast 自带的 `Copy` 按钮是既有公共 UI，不在本次 3 个 key 范围内。
- 首次 `run-e2e-extended.mjs` 的 `initialReqs` 记录了两次相同的 `limit=50` 请求，可能是导航前旧页轮询与新页首屏请求各一次（监听器在导航前启用）；未进一步区分，不影响分页行为。
- 浏览器脚本为一次性本地验收归档，未接入 CI；建议后续需要持续回归时再引入 Playwright/CDP harness 并纳入隔离 fixture。

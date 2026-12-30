# R-02 二轮：真实 loopback OAuth 网络验收证据（TC-HRH-B3）

> 日期：2026-12-30；任务：`task-15`（R-02 二轮：mcp_catalog auth 时点 + 真实 loopback OAuth 验收），`task-20`（评审 P1-2/P2-9 修复：`iss` 回传、真实生产回调路径、多 provider 独立回调端口）。
> 隔离声明：仅绑定 `127.0.0.1` 临时端口与隔离 `INTELLECT_HOME`；不访问公网、不使用真实凭据、不写真实 `~/.intellect`。

## 产物

| 文件 | 说明 |
|---|---|
| `run_r02_loopback_e2e.sh` | 一键复跑：先跑 hermetic pytest，再跑独立真实 HTTP 协议验收脚本并 tee 日志 |
| `r02_loopback_e2e.log` | 最新一次复跑日志（pytest 摘要 + 真实协议摘要 + 告警/结果） |
| `r02_loopback_oauth_acceptance.py` | 独立验收脚本：生成协议 transcript JSON，任一断言失败非零退出 |
| `r02_loopback_oauth_transcript.json` | 真实 HTTP 协议、生产回调与存储绑定证据（端点、PRM/ASM/DCR/authorize/token/resource 记录、回调证据、检查项） |
| `tests/tools/_loopback_oauth_harness.py` | aiohttp loopback OAuth AS/资源服务器 + 真实 `intellectMCPOAuthProvider`/存储/生产回调驱动逻辑（pytest 与脚本共用） |
| `tests/tools/test_mcp_oauth_loopback_e2e.py` | pytest 回归入口（5 条：初始流程、refresh、URL 切换、缺失 `iss` 拒绝、隔离护栏） |

## 最新结果

- 复跑命令：`tests/e2e-tests/results/hermes-ref-hardening/run_r02_loopback_e2e.sh`
- 日志时间：`2026-12-30T05:11:30Z` → `2026-12-30T05:11:40Z`；结果：**PASSED**（退出码 0；评审修复后复跑）
- pytest：`tests/tools/test_mcp_oauth_loopback_e2e.py` — **5 passed**（hermetic `scripts/run_tests.sh`，4.4s）
- 独立协议验收：`[PASS] R-02 loopback OAuth acceptance completed in 2.977s at 2026-12-30T05:11:39Z`
- 环境：`mcp 2.3.0` + `httpx2 2.13.1` + `aiohttp 3.14.5`；`loopback_only=True`、`external_network=False`、`browser_ui_replaced=True`、`callback_handler=production`、`paste_fallback_exercised=False`

关键协议证据（`r02_loopback_oauth_transcript.json`）：

- `initial_flow`：
  - PRM 真实请求：`GET /.well-known/oauth-protected-resource/mcp-a`
  - AS 元数据真实请求：`GET /.well-known/oauth-authorization-server`（声明 `authorization_response_iss_parameter_supported=true`）
  - DCR：`POST /register`（1 次，签发 `loopback-client-1`）
  - 授权：`GET /authorize`（PKCE `S256`，`resource=http://127.0.0.1:63814/mcp-a`）→ 302 到 **生产回调地址** `http://127.0.0.1:63815/callback?code=...&state=...&iss=http://127.0.0.1:63814`
  - 回调：生产 `tools.mcp_oauth._wait_for_callback`（绑定 63815，与 AS 端口 63814 不同）+ `_make_callback_handler` 真实接收 HTTP GET，返回 200 生产成功页；回调查询键为 `code/iss/scope/state`，`iss=http://127.0.0.1:63814`；`_wait_for_callback` 经 `mcp_compat.authorization_code_result(code, state, iss)` 回传，SDK 校验 `state` 与 `iss` 通过
  - 令牌：`POST /token`，`grant_type=authorization_code`，服务端验证 PKCE verifier 通过；返回 `at-1`/`rt-1`
  - 资源：`GET /mcp-a` 先 401（无 Authorization）→ 重试 200（带 `Bearer at-1`）
  - 文件：`loopback-srv.json` / `.client.json` / `.meta.json` 均写入 `intellect_resource=http://127.0.0.1:63814/mcp-a`；对 `/mcp-b` 的绑定检查返回无 token/无 client/无 meta 且不删文件
- `refresh_flow`：
  - 冷启动加载磁盘上已过期（回写 `expires_at` 为过去）的 token → 真实 `POST /token` `grant_type=refresh_token`（`refresh_token_in=rt-1`）
  - 返回并落盘 `at-2`/`rt-2`，`intellect_resource` 保持 URL A；未重新 PRM/ASM/DCR/authorize/callback；资源请求直接使用新 bearer 返回 200
  - refresh 流程使用独立的 AS/回调端口：AS `http://127.0.0.1:63889`，生产回调 `http://127.0.0.1:63890/callback`（`redirect_uri` 与 `_wait_for_callback` 绑定端口一致）
- `url_switch_flow`：
  - 同名 server 改到 `http://127.0.0.1:63901/mcp-b`：旧 token/client/meta 被忽略且文件先保持不变
  - 首个 `/mcp-b` 请求 **未携带旧 bearer**（401, `had_authorization=False`），随后走全新 PRM/ASM/DCR（`loopback-client-2`）/authorize/token（`resource=.../mcp-b`）
  - URL A 与 URL B 的授权分别使用生产回调 `http://127.0.0.1:63902/callback` 与 `http://127.0.0.1:63909/callback`（每个 provider 独立绑定自己的回调端口与 handler），两次都真实由生产监听器接收；新 token `at-2` 落盘，`intellect_resource` 与 client/meta 全部重绑到 `/mcp-b`
- 负向 RFC 9207 回归（pytest 第 5 条 `test_real_loopback_missing_iss_rejected_by_sdk`）：
  - AS 声明 `authorization_response_iss_parameter_supported=true` 但故意省略 `iss`；生产回调监听器仍真实接收并返回 200，SDK 抛出 `OAuthFlowError`（消息提及 `iss`），且 `/token` 无任何请求。证明生产回调真正解析并回传了 `iss`，不是静默放行。

## 真实 vs 替代边界

**真实执行**：

- 真实 TCP/HTTP 网络（aiohttp HTTP 服务器，`127.0.0.1` 临时端口；httpx2 客户端）
- 真实 MCP SDK `OAuthClientProvider` 及其子类 `intellectMCPOAuthProvider`、真实 `MCPOAuthManager`、真实 `intellectTokenStorage` 和 token/client/meta 文件读写
- 真实 OAuth 2.1 协议消息：RFC 9728 PRM、RFC 8414 AS metadata、RFC 7591 DCR、authorization code + PKCE S256、`resource` 参数、RFC 9207 `iss`、state/iss 校验、token exchange、refresh_token grant、bearer 资源访问
- **真实生产回调路径**：每个 provider 的回调端口与 `_redirect_handler`/`_wait_for_callback` 通过 `functools.partial` 绑定（`tools/mcp_oauth.py::_bind_provider_handlers`）；AS 的 302 指向 `http://127.0.0.1:<callback_port>/callback`（与 AS 端口不同）；真实生产 HTTPServer 监听该端口，生产 `_make_callback_handler` 解析 `code/state/iss` 并返回 200；`_wait_for_callback` 将 `iss` 传给 `mcp_compat.authorization_code_result(code, state, iss)`，SDK 校验 state 与 iss。harness 在 `_new_provider` 中断言 `provider.context.callback_handler` 是绑定到 `redirect_uri` 端口的 `tools.mcp_oauth._wait_for_callback` partial，且绝不覆盖它

**仅替代/未覆盖**：

- **仅替换“人工浏览器 UI”**：`ProgrammaticBrowser` 发起真实 `GET /authorize`（不自动跟随 302），捕获 `Location`，再向生产回调地址发起真实 HTTP GET，并在监听器尚未就绪时短暂重试；它不覆盖、不解析 `callback_handler`，只驱动“用户点击/浏览器跳转”这一外部步骤
- 交互式 TTY 粘贴回调（paste + `iss` 解析、`skip` 退出）不在 loopback/独立脚本中执行：harness 在自动运行时将 stdin 置为非 TTY，避免阻塞终端；该路径由 `tests/tools/test_mcp_oauth.py` 的单元测试覆盖
- 受保护资源是最小 401/200 HTTP 端点，**不是完整 MCP JSON-RPC 服务器**（不验证 tools/list 等 MCP 协议；MCP 协议由既有单测/集成套件覆盖）
- 未使用 TLS/公网 provider/真实凭据；loopback AS 是协议级实现（校验 PKCE、redirect_uri、resource、refresh 轮换、iss），非第三方一致性认证
- refresh 的过期通过回写 `expires_at` 为过去模拟（等价于进程停机期间自然过期），仍需真实发 refresh 请求
- 未在此脚本中运行 `intellect mcp install/login` CLI 的完整交互流程（CLI 闭环由 `test_mcp_catalog.py` / `test_mcp_config.py` 覆盖）；本脚本验证其底层真实 OAuth 网络与存储绑定
- 缺失 `iss` 的负向场景只在 pytest 中执行（未写入独立验收 transcript）；独立脚本只覆盖正向初始/refresh/URL 切换三条流程

## 复跑命令

```bash
# 一键复跑本目录 loopback 验收（重新生成日志与 transcript）
tests/e2e-tests/results/hermes-ref-hardening/run_r02_loopback_e2e.sh

# 定向单测/回归（catalog / mcp_config / 资源绑定 / client-meta 绑定 / loopback）
scripts/run_tests.sh \
  tests/intellect_cli/test_mcp_catalog.py \
  tests/intellect_cli/test_mcp_config.py \
  tests/tools/test_mcp_oauth_resource_binding.py \
  tests/tools/test_mcp_oauth_client_meta_binding.py \
  tests/tools/test_mcp_oauth_loopback_e2e.py -- -q

# 扩展 OAuth/MCP 定向回归（含 test_mcp_oauth、integration、manager）
scripts/run_tests.sh \
  tests/tools/test_mcp_oauth.py \
  tests/tools/test_mcp_oauth_resource_binding.py \
  tests/tools/test_mcp_oauth_client_meta_binding.py \
  tests/tools/test_mcp_oauth_loopback_e2e.py \
  tests/tools/test_mcp_oauth_integration.py \
  tests/tools/test_mcp_oauth_manager.py \
  tests/intellect_cli/test_mcp_catalog.py \
  tests/intellect_cli/test_mcp_config.py -- -q

# MCP 全量回归
scripts/run_tests.sh tests/tools/test_mcp_*.py tests/intellect_cli/test_mcp_*.py -- -q
```

最近一次定向验证：**5 files / 201 tests passed**（catalog 47 / mcp_config 82 / resource binding 39 / client meta 28 / loopback 5）；扩展 OAuth/MCP 定向回归：**8 files / 291 tests passed**；MCP 全量回归：**34 files / 707 tests passed**。

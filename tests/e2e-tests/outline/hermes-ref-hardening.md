# hermes-ref-hardening 测试大纲

> 日期：2026-12-30；关联手册 `docs/hermes-ref-hardening-manual.md`；调研 `hermes-ref-hardening-research.md`
> 隔离声明（R3/R5）：后端/CLI/gateway 用例使用 `tmp_path`/临时 `INTELLECT_HOME`；真实多进程/loopback 用例使用隔离 `/tmp` 与临时端口；不写真实 `~/.intellect`、不访问公网/真实凭据、不启停真实系统服务；用例结束清理进程/端口/临时目录。
> R6 口径：真实多进程 E2E 与 loopback OAuth E2E 归档到 `tests/e2e-tests/results/hermes-ref-hardening/`；其余为离线单测/集成；不伪造通过。

## 组 A — R-06 二轮（owner 失效、后台任务、真实多进程 E2E）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-A1 | owner PID 存活判定 | marker 带 owner_pid/epoch；owner 活着→draining；owner 死亡→不活跃（可选自动清理）；旧 marker 无 owner→仍按时间/epoch/max-age；死 owner marker 不被 `begin_update_gateway_drain` 当作 already_draining | pytest |
| TC-HRH-A2 | update 传 owner / supervisor fan-out | `begin_update_gateway_drain`/CLI request 写 owner_pid；supervisor drain-request 透传 owner 到子 socket；control socket 参数校验 | pytest |
| TC-HRH-A3 | 后台新工作阻止 | external drain 时 `/background`、`/review` 等新工作命令被拒绝；查询/审批/stop 仍可派发 | pytest |
| TC-HRH-A4 | 已运行后台任务继续 & 优雅等待 | 已启动 `_background_work_tasks` 在 external drain 下不被取消；shutdown/update drain 在 timeout 内等待后台任务完成，超时才取消；status 暴露活跃后台数 | pytest |
| TC-HRH-A5 | 真实多进程 gateway + CLI | 隔离 home 启动真实 gateway 子进程 → 真实 `intellect gateway drain --json` 返回 via=control-socket、status 展示、进程存活 → `drain-cancel` 恢复 | 脚本/日志 + pytest（如有） |
| TC-HRH-A6 | 真实 update 重启语义 + updater SIGKILL | 真实两代 gateway 进程 + 真实 update drain helpers/重启序列（仅替代 git/pip 步骤），验证重启后新 gateway 接受新工作；SIGKILL updater 后 marker 自动失效、新 gateway 不被卡住 | 脚本/日志 |

## 组 B — R-02 二轮（catalog auth 时点、login 闭环、loopback OAuth）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-B1 | catalog 安装无 token | probe 失败/无 tools/false-success 且无匹配 token → 持久配置不保留 `auth: oauth`；有匹配 token → 保留；URL 不匹配 token 视为无 token | pytest |
| TC-HRH-B2 | mcp login 闭环 | URL server 无 `auth: oauth` 时 login 成功取得匹配 token 后补写 `auth: oauth`；失败不写；非 URL/不适用场景仍拒绝；mcp add 提示与 login 闭环一致 | pytest |
| TC-HRH-B3 | 真实 loopback OAuth 网络 | 本地 HTTP OAuth/MCP 端点真实走 metadata/DCR/authorize redirect/token/refresh；token 文件写 `intellect_resource`；URL 变更旧 token 不被复用 | 测试日志 + 脚本 |
| TC-HRH-B4 | 回归 | 既有 OAuth 资源绑定/client/meta/mcp_config/catalog 测试全绿 | pytest |

## 组 C — R-04 二轮（attempt 前移、直接调用覆盖）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-C1 | 顺序路径写失败零前置副作用 | attempt 写失败：handler 未执行、tool.started/tool_start 回调未触发、checkpoint 未创建、activity/_current_tool 未置位、返回 tool not started；正常调用 attempt 在回调/checkpoint 前写入 | pytest |
| TC-HRH-C2 | 并发路径写失败零前置副作用 | 同上（并发 parse/回调/checkpoint/worker 重排）；blocked 不记录；worker 清理正常 | pytest |
| TC-HRH-C3 | execute_code 内嵌直接调用 | 嵌套 `handle_function_call` 每次记录 attempt（真实底层工具名）；写失败该嵌套调用不执行并返回错误；顶层 execute_code 不重复记录；blocked/校验失败不记录 | pytest |
| TC-HRH-C4 | 无上下文/回归 | 无 agent/session 上下文直接调用不崩溃不记录；Tool Search 解包不重复；既有 106/91/27 回归全绿 | pytest |

## 组 D — R-07 二轮（sidecar UID 编辑稳定）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-D1 | 原地改内容 UID 稳定 | 修改中间 sidecar 消息 content/timestamp/工具字段后重取：该消息 UID 不变、其他 UID 不变；旧 `msg_before_uid` 仍能定位并向上分页无重无漏 | pytest |
| TC-HRH-D2 | 追加/重复请求稳定 | 追加新消息不改变旧 UID/cursor；重复请求一致；重复同内容消息不依赖 occurrence hash 冲突 | pytest |
| TC-HRH-D3 | 混合/显式 id/边界 | state.db row id 与显式 id 行为保持；混合合并/CLI+sidecar 窗口元数据一致；未知 UID/旧数字参数 400/兼容；插入删除边界文档化 | pytest |
| TC-HRH-D4 | WebUI 回归 | 既有 cursor/importable/frontend/API 测试 + 75 消息浏览器流程（30→60→75）回归 | pytest + 截图/JSON |

## 组 E — R-08 二轮（retry/fallback 快照、success 语义、ValueError outcome）

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-E1 | retry 快照 | 同一 API 调用内 retry 实际请求前再发快照：attempt_number 递增、api_call_number 不变、phase 保持 turn_start（首次）/api_call（其余）；未实际请求的 guard 跳过不发 | pytest |
| TC-HRH-E2 | fallback 快照 | provider fallback 后实际请求前发快照，attempt_number 递增；hook 异常不影响重试/回退 | pytest |
| TC-HRH-E3 | feasibility_error 影响 success | 非致命 feasibility 异常时 compression 继续、performed 可 true、success=false、feasibility_error 脱敏有界；无异常时 success 正常；abort/fallback 语义合理 | pytest |
| TC-HRH-E4 | ValueError outcome | ValueError 仍 raise；抛出前 engine 收到 performed=false/success=false/aborted=true 的失败 outcome（tokens/messages 不变、脱敏有界）；outcome hook 异常不掩盖 ValueError；非 compress_context 路径仍只抛出 | pytest |
| TC-HRH-E5 | 回归 | 既有 40+19+178 context 契约/邻近回归 + 压缩回归通过 | pytest |

## 组 F — 回归与总检

| 编号 | 目的 | 操作与预期 | 输出 |
|---|---|---|---|
| TC-HRH-F1 | 合并后定向总回归 | 本批新增/修改 + 前置 R-02–R-08 相关回归全部通过 | 报告 §2 |
| TC-HRH-F2 | 真实 E2E 与浏览器回归 | R-06 多进程脚本、R-02 loopback 脚本、R-07 浏览器流程均通过并有证据 | `results/hermes-ref-hardening/` |
| TC-HRH-F3 | 语法/卫生 | `node --check`、`py_compile`、`git diff --check`、`test_durations.json` 还原、临时进程/文件清理 | 报告 §4/§6 |

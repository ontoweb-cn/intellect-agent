# Hermes Agent 更新对 Intellect Agent 的参考评估（2026-08-30 → 2026-12-21）

> **日期**：2026-12-30
> **状态**：评估完成；R-02–R-08 已由后续批次实施（R-01 仅设计稿，R-03 无行为改动）；残留补齐见 `tests/e2e-tests/reports/REPORT-hermes-ref-residuals-2026-12-30.md`，原批次见 `REPORT-hermes-ref-batch-2026-12-30.md`。
> **回答的问题**：`hermes-agent` 自 2026-08-31 以来的更新，能给本项目 `intellect-agent` 提供哪些参考？
> **输入**：
> - `intellect-team/docs/origin/update-summary-2026-08-30-to-2026-12-21.md`（下称“更新总结”）
> - `intellect-team/docs/origin/review-update-summary-2026-08-30-to-2026-12-21.md`（总结评审）
> - `intellect-agent/docs/plans/2026-12-12-hermes-v0.20.6-v1.0.2-change-review.md` 与 `2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md`（本项目已对照到 Hermes v1.0.2 的变化与计划）
> - 代码实测：`hermes-agent` HEAD `200e57beae0`（2026-12-21）；`intellect-agent` main `b346fc9`（2026-12-14，v0.7.4）

---

## 0. 结论先行

1. **12-12 已有计划仍然有效，本文不重做。** 截至 `intellect-agent` 当前 HEAD，12-12 计划的 `RL-01/02/03`、`WE-01/02`、`AR-02` 已落地；`CI-01`、`CI-04` 等其余任务仍未落地。该计划覆盖的是 Hermes v0.20.6 → v1.0.2；本文重点看之后的 `v1.0.3–v1.0.8`（`59e88db4b9..200e57beae0`，含合并约 5,927 个提交），并补上 12-12 计划没有覆盖、但对本项目仍然成立的参考项。
2. **新窗口里最值得参考的四项**：
   - **R-01 工具级审批策略 `approvals.tools`**：按工具（含 MCP / 插件工具）设置 `allow/ask/deny`，可按参数 glob 限定，最严格优先、配置损坏 fail-closed。它补的是 Intellect 目前只有“终端命令级审批”的缺口，价值最高。
   - **R-02 MCP OAuth 授权绑定完整性**：尤其把 OAuth token 绑定到 server URL（同名的 MCP server 改 URL 后不得复用旧 token）；附带的 issuer / client secret / 空 token 保存等修复可一起核对。这是小而确定的安全补强。
   - **R-03 记忆写入去重与版本**：内容未变或操作被拒时不重复通知 memory provider，并携带 scope_version。Intellect 的 memory provider 桥接目前会在“已存在、未改变”的写入后继续通知，属于可直接修的正确性问题。
   - **R-04 工具执行尝试记录与“工具可能已执行”时的重试安全**：在调用 handler 之前先持久化 attempt；当工具可能已运行、结果未知时，不再给出盲重试/重发建议。
3. **可做但优先级更低**：cron 每任务 jitter 与确定性槽位分散（R-05）、control socket 的 drain/status 动词（R-06）、session 游标分页与消息稳定身份（R-07）、context engine 的 turn 快照/压缩结果契约（R-08）。另有一些“顺手参考”的插件/技能/压缩小项列在 §4.5。
4. **明确不适用或不建议借鉴**：
   - 共享聊天/群聊向的审批卡、可作答人、`/usage`/`/billing` 隐私视图、Hosted Rooms、`session_search recall_scope`：本项目是**永久单用户**，没有 members/teams 语义。
   - `projects` 跨多个 agent 共享（HADESK-1097）：与本项目单用户、已移除 projects 产品面（仅留兼容空壳）的方向相反。
   - Desktop/Portal、GPT-Live/语音、视频增强、i18n、plugin-catalog 与自动更新、发布流水线、PM 打包：属于 Hermes 的产品形态或本仓不覆盖的面。
   - Hermes 的 `persistence/` 重写、session authority 单写者协议、owner takeover/租约协调：与本项目已有架构（gateway per-agent 子进程、SQLite SessionDB、turn lease/resume_pending）不同，不应改写成 Hermes 形态。
   - prompt-cache warming、缓存时钟、过期前压缩/prepared compaction：12-12 计划已明确暂缓（触发时机与成本理由未变）；Hermes 新窗口继续推进这些能力，不改变本项目的裁决。
5. **如果只先做两件事**：先做 **R-02（小、确定的安全修复）** 和 **R-03（小、正确的通知语义）**，再做 **R-01（价值最大、但需要设计）**。

---

## 1. 口径与已有计划状态

### 1.1 两个时间窗口

| 窗口 | 起止 | 已有处理 |
|---|---|---|
| 前段 | Hermes v0.20.6（08-29）→ 12-11 端点 `59e88db4b9` | 已由 `2026-12-12-hermes-v0.20.6-v1.0.2-change-review.md` 分析，并由 `2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md` 给出 RL/CI/AR/WE/SK/PL 任务 |
| 新段 | `59e88db4b9`（12-11）→ `200e57beae0`（12-21，覆盖 v1.0.3–v1.0.8） | 本文新增评估；对应 12-21 更新总结 |

> 更新总结的统计窗口从 08-30 晚间开始，因此也覆盖了前段；本文对前段只做状态复核与计划外补充，不重复前段已完成的逐项设计。

### 1.2 12-12 计划当前状态（以 `intellect-agent` HEAD `b346fc9` 为准）

- **已落地**：`RL-01`（版本载体单一事实源）、`RL-02`（rc 认领发布门）、`RL-03`（更新器兼容面冻结）——`7d1f5f4` / `79904c0`；`WE-01`（keyless 健壮性与访问门）、`WE-02`（keyless rescue 排除失效）、`AR-02`（审批 denial breaker）——`b346fc9`。
- **仍未落地**（12-12 计划 §0.1 中其余任务）：`RL-04`、`CI-01..CI-05`、`AR-01`、`AR-03..AR-05`、`SK-01/02`、`PL-01/02`。其中计划标为 **P1** 且未完成的还有 `CI-01`（prompt surface 快照）与 `CI-04`（测试分片一致性）。
- 本文的 R-01..R-08 是**计划外的新增候选**；它们不替代上述任务，尤其不替代 P1 的 `CI-01`/`CI-04`。

---

## 2. 新窗口（v1.0.2 → v1.0.8）的主题与对本项目的判断

更新总结把整窗的变化概括为：Desktop/Portal、单一 multiplex gateway 与会话权威、approval 策略层、持久化与消息身份、prompt-cache 治理、插件/catalog、voice/媒体、发布工程等。下表只抽对本项目（Python、单用户、本机/子进程 gateway、SessionDB）有参考价值的部分。

| 主题 | Hermes 新窗口的主要变化 | 对本项目的判断 |
|---|---|---|
| 审批与安全策略 | `approvals.tools` 每工具 allow/ask/deny、最严格优先、按参数 glob、配置错误 fail-closed、`approvals test` 预览；过期提示可保存规则；preapproved-only 模式；共享聊天审批归因 | **R-01 高价值**；取核心策略面，不取共享聊天相关子特性 |
| 工具执行与重试安全 | handler 前记录 tool attempt；`tools_may_have_run` 进入 turn/error surface，可能已执行时去掉盲重试；工具调用 ID/效果证据修补（12-18 至 12-21） | **R-04 中高价值**；与 Intellect 的 resume_pending 理念一致，但需新增尝试台账 |
| 记忆与上下文 | memory 变更去重 + scope_version；context engine 的 turn 快照/压缩结果契约；prepared compaction、cache clock、压缩硬上限 | **R-03 小修**；R-08 可选；压缩基础设施见 §5，仍暂缓重做 |
| Cron | 每任务 `jitter_seconds`、确定性槽位分散；missed-run/catch_up/cancel、failure_deliver、wrap_response 等 | **R-05 可选**；Intellect 已有 catch_up/wrap_response 等，jitter/spread 是缺的 |
| Gateway 运维 | control socket 增加 `drain-request`/`drain-cancel` 与 portal 状态字段；session Stop 与 hold 的定序修复 | **R-06 可选**；Intellect 的 control socket 目前仅 `identify`/`status`，可参考 drain 动词，portal 字段不需要 |
| 会话/存储 API | `message_uid` 与工具调用 UID；`session.list` 游标分页、消息游标分页；StoreAdmin/owner takeover 的不可读保护 | **R-07 长线**；schema 不同，不照搬 UID 表，只参考稳定身份+游标契约 |
| 插件/Provider API | typed endpoints、插件 OAuth/登录状态、context engine 宿主绑定、插件 pause check/typed delegation events、profile-owned speech/media | 可选参考（R-08）；不列为首要项目，避免插件平台无限扩张 |
| 客户端/媒体/模型 | Desktop/Portal、prompt 建议、GPT-Live/语音、视频增强、模型目录更新 | 不纳入本项目核心；模型清单更新另行走常规目录刷新 |
| 发布/CI/文档/目录 | build stamp/claim tag、canary、pm、plugin-catalog、i18n、docs 迁移 | Hermes 在这些面领先或形态不同；不移植 |

---

## 3. 建议借鉴项（详细）

### R-01 · 工具级审批策略（`approvals.tools`）｜P1｜M–L

**Hermes 依据**

- 更新总结 §3.8 / §4.4 明确列出：“每工具 `allow/ask/deny` 策略（`approvals.tools`），最严格优先；过期审批提示可保存规则；preapproved-only 聊天模式；…”。
- 本地 HEAD：`approval/tool_policy.py`（规则解析、工具名/参数 glob、严格度合并、配置读取失败的处理），`hermes_cli/config_defaults.py:1626-1628`（`tools: {}` 及 do-not-edit 注释），文档 `apps/docs/content/en/user-guide/security.md:215`。相关提交 `5a39e847e56`（规则与 `approvals test`）、`ce2d2b54f93`（per-tool allow/ask/deny、fail-closed、中间件/参数转换后的最终参数、子代理/cron 等面），均为 12-20 的新增。
- 语义要点（文档原文总结）：`allow`/`ask`/`deny` 三档；工具名或 `fnmatch` glob，可加 `(argument=glob)`；最严格规则胜出；值非法、规则格式错、读取失败时 fail-closed 阻塞；`ask` 即使在 yolo/off/cron/subagent 场景也不被自动放行；覆盖 built-in、MCP、插件工具以及 `execute_code`/Tool Search 的直接调用。

**Intellect 现状**

- 审批是**命令级**的：`tools/approval.py`（1766 行）围绕终端命令的危险模式、会话/永久 allowlist、smart approve 与 denial breaker；`intellect_cli/config.py:1780` 的 `approvals` 只有 `mode`、`timeout`、`cron_mode`、`denial_breaker_threshold` 等。
- `model_tools.py` 的 `handle_function_call` 是总调度入口，注释明确写着 `(single-user: no tool RBAC)`；工具可通过 toolset 开/关，但没有“每次调用按工具/参数询问或拒绝”的策略。`tools/approval.py` 不处理 `send_message`、文件写入、浏览器、MCP 等非终端工具。
- 已有的 `pre_tool_call` 插件钩子可以阻塞工具，但那是代码级插件，不是用户可配置的策略；也没有 `ask`/预览语义。

**可借鉴的最小形态**

1. 新增 `approvals.tools` 配置（默认 `{}`，不改变现有行为）。规则值仅 `allow`/`ask`/`deny`；支持工具名与 glob，可选参数 glob；按**最严格**匹配；未命中视为 `allow`。
2. 在最终参数确定后执行策略——即 hook 与参数 coercion 之后、真正调用 handler 之前；覆盖 `handle_function_call` 的 Tool Search 解包路径，以及 `execute_code` 内的直接调用。终端工具仍走原有命令级审批，策略中的 `ask`/`deny` 与命令级规则叠取更严者。
3. 配置损坏、规则非法、策略读取失败时 fail-closed；若尚未实现 last-known-good 副本，可先按“无法评估则阻塞相关调用”的保守语义，并给出本地诊断/测试命令（类似 `intellect approvals test`）预览 verdict 与命中规则。
4. 当 `ask` 处于无人可答的上下文（cron、子代理自动批准、`approvals.mode: off` 等）时拒绝，而不是跳过策略；`deny` 不可被 yolo 绕过。要保留 Intellect 的 `manual`/`smart` 审批流：`ask` 复用同一 prompt，并确保按**精确参数**授权，不能用工具名级别的临时批准覆盖另一次不同参数的调用。
5. **不取**共享聊天相关部分（可作答人、shared-chat 审批卡、Always 可见性、`/usage`、`/billing` 隐私视图）——永久单用户下没有这些对象。

**规模与风险**：M–L。主要风险不是解析规则，而是覆盖所有派发路径与绕过口（Tool Search、`execute_code`、插件/MCP、子代理、cron），以及破坏现有“命令审批已批准”的用户预期。建议先做只读评估/预览命令，再开执行路径；测试至少覆盖：非法配置 fail-closed、`deny` 压过 `allow`、参数 glob、Tool Search 解包后按真实工具名判定、`execute_code` 直接调用、cron/subagent 下 `ask` 阻塞、yolo 不绕过 `ask`/`deny`。

---

### R-02 · MCP OAuth 授权绑定完整性（server URL 必做）｜P1｜S–M

**Hermes 依据**

- 本地窗口提交 `e2c88b2cb32`（12-17）：MCP OAuth token 文件只按**配置的 server name** 存放；同名的 server 改了 URL 后，新 provider 会读到旧授权并把 access token 发给新 URL。修复是在 token 存储上记录 server URL；读取时 URL 不同视为无 token（触发重新登录），旧文件在首次使用时就地补记 URL 以兼容；写入时记录当前 URL。文档 `apps/docs/content/en/user-guide/features/mcp.md`。
- 同一窗口中还有 `0687a3cb4c5`（只对配置的 URL 推断 portable OAuth）以及其他 issuer/client-secret/空 token 绑定修复（12-07 至 12-18）；更新总结 §3.6 也提到“OAuth refresh token 绑定 issuer”。

**Intellect 现状**

- `tools/mcp_oauth.py:220` 的 `intellectTokenStorage(server_name)` 把 token 存在 `INTELLECT_HOME/mcp-tokens/<server_name>.json`，构造参数只有 `server_name`；`get_tokens()` 直接读文件并返回，没有 server URL（或 issuer）绑定。
- 调用侧 `tools/mcp_oauth_manager.py:428`、`tools/mcp_oauth.py:635/760` 以 `server_name` 构造存储；`_ProviderEntry` 已经保存 `server_url`（用于 URL 变更时丢弃内存中的 provider），但持久 token 文件并不知道这个 URL。

**可借鉴的形态**

1. 在 `intellectTokenStorage` 增加 `server_url`（或 resource key）参数，写入 token 时记录规范化后的 URL/identifier；读取时与当前配置 URL 比较，不一致则当作无 token 并记录警告，让用户重新登录。
2. 兼容旧 token 文件：没有 URL 字段的文件在首次成功读取时补写当前 URL（一次性 adopt），不要把已有用户全部踢出登录；补写时要保留原有过期语义。
3. 核对 `set_tokens`/`get_tokens` 的全部构造点（`mcp_oauth.py` 两处、`mcp_oauth_manager.py` 一处）并传入配置 URL。
4. 顺带核对同一类绑定：issuer 是否需要在刷新/换服务器时校验、`oauth.client_secret` 是否只发往配置的授权服务器、authorize 未拿到 token 时是否曾把 `auth: oauth` 写进配置（Hermes 的 `345014ebeaa` 等）。前两项若 Intellect 当前没有对应字段，可先只做 URL 绑定；不要为一个边缘问题引入大改。

**规模与风险**：S–M。改动集中在 token 存储与三个构造点，风险低；需要新增“server URL 变更后旧 token 失效、旧文件 adopt、正常同 URL 不受影响”的测试。

---

### R-03 · 记忆写入去重与版本（`on_memory_write`）｜P2｜S

**Hermes 依据**

- 提交 `f318437eddc`（12-18）与 `5538751ed45`（12-19）：MemoryStore 对已存在的 add 标记 `unchanged`（单操作由 `unchanged=True` 表示；批操作在 `unchanged_operations` 中列出索引）；memory manager 不再把这些未改变的写入通知外部 memory provider；每次镜像写入的 `metadata` 携带 `scope_version`（目标已提交条目内容的哈希，跨进程同内容同版本）；`CommittedScopeVersions` 让合并型 provider 每个 scope 只保留一个待处理版本。staged/refused 的写入本来就不镜像。

**Intellect 现状**

- `tools/memory_tool.py:362` 对重复 add 返回 `success=True`、消息为 “Entry already exists (no duplicate added).”；
- `agent/tool_executor.py` 的 memory bridge 在单操作分支只看 `action in {"add","replace"}`，**没有检查结果 `success`/是否改变**，因此重复 add（甚至失败？）仍会通知 `on_memory_write`；批操作分支只检查整体 `success`，不会跳过 unchanged 的 op。
- `agent/memory_manager.py` 的 `on_memory_write` 已有 metadata 传递兼容层，因此增加 `scope_version` 不需要破坏 provider API。

**可借鉴的形态**

1. MemoryStore 的 add（单/批）返回 `unchanged` 标记；bridge 跳过 unchanged；修正单操作分支先检查 `success`，批操作按 op 的 unchanged 条件过滤。
2. 在 memory store 上提供 `committed_version(target)`（对 committed entries 做稳定哈希，长度与字段可参考 Hermes），调用 `on_memory_write(..., metadata={"scope_version": ...})`；metadata 仍保留 Intellect 已有的 `task_id`/`tool_call_id` 等字段，避免覆盖。
3. 若 Intellect 的合并型 memory provider 有“读到旧版本再提交”的竞争问题，再考虑 `CommittedScopeVersions`；否则先做去重与版本附加即可。

**规模与风险**：S；低风险。测试覆盖：重复 add 不通知、batch 中 unchanged 不通知、replace 通知、失败/拒绝不通知、provider 收到 scope_version 且同内容同版本。

---

### R-04 · 工具执行尝试记录与“可能已执行”下的重试安全｜P2｜M

**Hermes 依据**

- 提交 `40e2f42dbb8`（12-18）：在调用 handler 之前写入 tool attempt 行，绑定已提交的 assistant request 与 call uid，只在活跃 turn lease 下写；重启后对“已派发但仍无应答”的调用标注为结果未知；无法写入记录则不启动 handler。`47e50808d8b`（12-21）把 `tools_may_have_run` 投影到 turn results；`698f2f286b1`、`7c3eb8ac32f`、`02a2e7bff49` 等让错误面/客户端在可能已执行时去掉盲重试/盲目重载动作。这不是让工具可重试，而是**防止重复副作用**。
- 相关代码：`agent/tool_attempts.py`、`agent/error_surface.py`；窗口内还有工具调用 ID 结算与 effect evidence 修复（`3d639b19f43`、`f1167776fcf`、`d5256477fa2` 等）。

**Intellect 现状**

- `gateway/session.py` 有 `resume_pending` 与恢复标记；`intellect_state.py` 持久化消息，但没有“handler 已开始”的 per-call attempt 记录（`grep tool_attempt/tools_may_have_run` 无结果）。
- 因此进程崩溃、会话恢复或 turn 失败后，系统只能知道会话处于 resume_pending，无法回答某个工具调用“是否已经执行”；面向用户的通用重发/重试文案就容易在“写文件/发消息/提交任务”后再次执行。

**可借鉴的形态**

1. 在 SessionDB 增加轻量 attempt 记录（或独立侧表）：turn id / assistant 消息 id / tool call id / attempt id / 时间 / 所处 lease；必须在 handler 开始前、同一提交顺序内写入。任何写入失败都不启动 handler，并给出“工具未启动”的明确结果。
2. 恢复路径读取该标记：无 attempt → 工具未启动；有 attempt 且无结果 → “结果未知，请先检查再决定是否重试”；有结果 → 正常。标记绝不意味着完成或可安全重试。
3. turn/错误结果增加 `tools_may_have_run`（或等价字段）；错误文案/客户端在它为真时不要展示无脑“重试/重发”，改为“先检查/确认结果”。只对可能产生副作用的工具优先启用。
4. 与 Intellect 的 turn lease、`resume_pending`、压缩/中断路径对齐：attempt 不能因 compaction 或会话切换被误绑到下一轮。

**规模与风险**：M。风险在并发/写入顺序与事务边界、旧会话兼容与额外写入开销；建议先在本地工具（文件写入、消息发送、浏览器动作）做窄实现并加单测/崩溃注入测试。

---

## 4. 可选/后置参考

### R-05 · Cron 每任务 jitter 与确定性槽位分散｜P3｜S–M

- **Hermes**：`9b78fa6e289` 引入 `jitter_seconds`（0–3600，opt-in，手动运行不延迟）；`0775f49d222` 把“claim 后随机 sleep”改为按 profile salt + job id + nominal slot 计算确定性偏移（late-only、跨重启稳定），避免同一 tick 内所有任务同时 claim。更新总结 §3.11 也列出“per-job jitter 与确定性槽位分散”。
- **Intellect**：`cron/jobs.py` 的 job 字段与 `cron/scheduler.py` 无 jitter/spread；已有 catch_up 与 wrap_response。若同 schedule 的多任务会一起打上游限流，这两个是合适的参考；只做 opt-in，保持 slot 身份、catch-up 窗口与手动触发不延迟，照搬前需核对 Intellect 的 `grace` 计算（`cron/jobs.py:1001` 起）避免把分散误判为 missed。

### R-06 · Gateway control socket 的 drain/status 动词｜P3｜S–M

- **Hermes**：`5f48287dcbb`（12-19）给 control socket 加 `drain-request`/`drain-cancel` 与 portal 状态字段；drain 语义与 HTTP 入口共享（写 drain marker、可取消、返回 canonical 响应），`gateway/drain_control.py`。更新总结 §3.2/§4.3 也提到 control socket drain/status。
- **Intellect**：`gateway/control_socket.py` 目前只有 `identify`/`status`；内部已有 drain 流程，更新/重启也有信号路径。可以参考“由本地 control socket 请求 graceful drain、可查询 drain 状态”的接口设计；不需要 portal 字段。优先级取决于 `intellect update`/gateway 重启的用户体验需求。

### R-07 · Session 游标分页与消息稳定身份｜P3｜M–L

- **Hermes**：`f3303638f8c`（`session.list` 游标 + 文本过滤）、`a8215d9a750`/`829323e1446`（消息游标分页与 canonical get_messages）、12-19 的 message_uid/occurrence identity 修复（`4ff2f59bca6` 等）；更新总结 §3.4 记录 `message_uid`、工具调用 UID 与分页。
- **Intellect**：SessionDB 的 messages 用 SQLite 自增主键，WebUI 消息窗口是按下标/行位置的 `msg_before`/`msg_limit` 窗口（`webui/api/routes.py` 的 `_message_window_for_display` 返回 `_messages_offset`）以及 `get_messages_around` 一类窗口；`read_importable_agent_session_rows*` 仍是 limit 候选截断。若长会话/多端重放出现重复、遗漏或越翻越慢，值得参考“稳定同序游标 + 消息 UID”；但这是 schema/API/客户端的联动改造，**不建议现在立项**，也不适合照搬 Hermes 的新 persistence。

### R-08 · Context engine 的 turn 快照与压缩结果契约｜P3｜M

- **Hermes**：`e31093212d6`（12-19）把 turn snapshot、compaction outcomes 与 host/limits、库存压缩器的结果返回给 context engine；文档 `apps/docs/content/en/developer-guide/context-engine-plugin.md`。它是插件化 context engine 的契约升级。
- **Intellect**：已有 `agent/context_engine.py` 抽象类（`should_compress`、`compress`、`should_compress_preflight`、`on_session_start/end`、`get_tool_schemas`、`get_status` 等）；如果以后有多个第三方 context engine，或需要让压缩结果/用量对插件可观察，可参考这一契约；目前没有 in-tree 的 context engine 插件，优先级低。

### 4.5 其他可顺手参考，不建议现在立项

| 项 | Hermes 依据 | 对本项目的判断 |
|---|---|---|
| `skills.auto_load` | 2026-09-14 引入（`hermes_cli/config_defaults.py` 的 `auto_load`）；更新总结 §3.6 | Intellect 未见对应配置；把技能固定进每个新会话会增大前缀与成本，等有用户需求再评估，不做默认 |
| 插件 API 的 pause check、typed delegation events、idle task、memory history 绑定 | 12-19/20 提交（`fe7661a9874`、`1032a3b694f`、`ddfff4666ab` 等） | Intellect 插件 API 与 Hermes 不同；需要插件作者实际需求，不建议为对齐而扩张 |
| `compression.context_hard_ceiling_seconds` | `48803156916`（12-17），针对本地 llama-server 的 prompt-reading 进度回传 | Intellect 压缩路径未见同名提示读取延长机制，暂不需要 |
| preapproved-only 模式、过期审批规则保存 | `7978c09796d`、`0b5663e343e`（12-20） | 可在 R-01 落地后按需求追加；不是独立高优先项 |
| Provider typed endpoints / CLI 登录状态管理 | `04382ae1cac`（12-19）等 | 更偏 provider 插件平台，Intellect 的 provider 注册模型不同；暂不涉及 |

---

## 5. 明确不借鉴或不适用

| 方向 | 原因 |
|---|---|
| 共享聊天审批卡、可作答人、`shared_chat_always`、共享聊天 `/usage`/`/billing` 隐私视图 | 本项目永久单用户；没有多人聊天主体或成员语义（见 AGENTS.md 的 single-user 政策） |
| Hosted Rooms、Group Chat authority、`session_search recall_scope`（按群成员限收回） | 同上；属于多人协作面 |
| `projects` 跨多个 agent 共享（HADESK-1097，12-19） | 本项目已明确移除 members/teams/projects 的产品面（兼容空壳保留），且单用户；不引入 |
| Hermes `persistence/` 重写、session authority 单写者、admission FIFO、runtime epoch fence、owner takeover 租约协调 | 架构不同：Intellect 已是 per-agent（multiplex）gateway 子进程 + SQLite SessionDB + 进程内 turn lease/resume_pending；12-12 变化总览已判定 multiplex 路线与上游分叉 |
| Desktop/Portal、prompt-suggestions 幽灵文本、GPT-Live/语音全双工、视频生成增强、i18n/多语言 | 属于客户端/媒体产品面，不在 `intellect-agent` 当前核心路线；voice/video 供应商具体能力也依赖 Intellect 自己的后端 |
| plugin-catalog（3,241 条）、插件自动更新/catalog 发布、PM/.hpkg 打包、canary/稳定版/waiver 发布工程、docs 站迁移 | Hermes 领先且体量/治理模式不同；Intellect 采用仓内捆绑插件与自己的发布链（v0.7.x SemVer 批已有 RL 任务） |
| prompt-cache warming、缓存时钟、过期前压缩/prepared compaction、按缓存用量学习路由 | 12-12 计划 AR-04 已只保留 `cache_ttl: auto`，其余暂缓；Hermes 虽在 v1.0.3+ 继续默认化 prepared compaction，但 Intellect 的触发时机/后台定时器前提未解决，且成本高，维持原裁决 |
| 共享聊天、群聊、跨机器托管房间等审批/用量行为 | 与 permanent single-user 冲突 |

---

## 6. 建议顺序（与 12-12 计划合并看）

1. **先保持 12-12 计划的 P1 主线**：未完成的 `CI-04`（测试分片一致性）、`CI-01`（prompt surface 快照）仍是发布质量任务，优先于本窗口的 P3 项。
2. **R-02（MCP OAuth URL 绑定）+ R-03（memory 去重/版本）**：都小、独立、低风险，适合作为当前迭代的顺手补强；先加测试再改行为。
3. **R-01（`approvals.tools`）**：价值最高但需要先设计；建议按“只读预览 → 配置解析/严格度 → 中央调度接线（含 Tool Search/execute_code）→ cron/subagent/yolo 边界”的分步 PR，避免一次把全部审批语义改完。
4. **R-04（tool attempt）**：在 R-01 之后或并行动手，作为恢复/错误呈现的正确性基础；先窄范围，定义“结果未知”的用户文案与持久化，不要把它做成自动重跑。
5. **按需求再开 R-05/R-06**；R-07/R-08 作为长线，不建议在本迭代启动。
6. **不要重开 prompt-cache/prepared compaction、persistence 重写、共享聊天/多用户面**，除非上游需求或性能数据发生变化。

---

## 7. 方法与局限

- 结论来自：12-21 更新总结与评审、12-12 变化总览/计划、对 `hermes-agent` 当前 HEAD 的提交级抽检（尤其是 `59e88db4b9..200e57beae0` 中 12-11 至 12-21 的 agent/gateway/approval/persistence/tools/cron 等路径）、以及 `intellect-agent` 当前实现的静态核对。
- 没有运行两仓的测试，也没有向 Hermes 或本项目提交 issue/PR。R-02 至 R-04 的依据部分来自 `hermes-agent` 本地窗口提交（更新总结没有逐条列出所有提交）；不能据此认为 Hermes 已对外发布或长期承诺这些细节。
- “未发现”仅指给定检出与检索范围内；Hermes 目录与插件生态很大（3,241 个 YAML 条目），不排除第三方实现。
- Intellect 基线为 main `b346fc9`（12-14）；若之后继续开发，R-01..R-08 需重新核对是否已有部分实现。
- 量级仅按本项目的改动面估计（S ≤ 1 天、M 2–4 天、L 1–2 周，单人净投入），不含评审往返。
- 本文只覆盖 `hermes-agent` 的参考；`hermes-webui`/`intellect-webui` 的 UI 对照属于另一仓库范围。

---

## 附录：复核用命令（只读）

```bash
# Hermes 新窗口边界
cd /Users/simon/workspace/hermes-agent
git log -1 --format='%h %ci %s' 59e88db4b9
git log -1 --format='%h %ci %s' HEAD
git rev-list --count 59e88db4b9..HEAD

# R-01：Hermes 工具级审批策略存在；Intellect 当前只有命令级
grep -n 'approvals.tools\|per-tool' apps/docs/content/en/user-guide/security.md | head
sed -n '1620,1632p' hermes_cli/config_defaults.py
git show --stat 5a39e847e56 ce2d2b54f93 | head -40
cd /Users/simon/workspace/intellect-agent
grep -n '"approvals"' -A12 intellect_cli/config.py
grep -n 'single-user: no tool RBAC' model_tools.py

# R-02：Intellect token 文件只按 server_name；Hermes 绑定 URL
cd /Users/simon/workspace/hermes-agent
git show --stat e2c88b2cb32 0687a3cb4c5 | head -30
grep -n '_RESOURCE_KEY\|_resource_key' tools/mcp/auth/storage.py | head
cd /Users/simon/workspace/intellect-agent
grep -n 'class intellectTokenStorage\|intellectTokenStorage(' tools/mcp_oauth.py tools/mcp_oauth_manager.py | head

# R-03：Intellect memory bridge 不检查 unchanged/success
grep -n 'on_memory_write' agent/tool_executor.py | head
grep -n 'Entry already exists' tools/memory_tool.py
cd /Users/simon/workspace/hermes-agent
git show --stat f318437eddc 5538751ed45 | head -30

# R-04：Intellect 无 attempt 记录；Hermes 有
cd /Users/simon/workspace/intellect-agent
grep -rIn --include='*.py' 'tool_attempt\|tools_may_have_run' agent tools intellect_state.py gateway | head
cd /Users/simon/workspace/hermes-agent
git show --stat 40e2f42dbb8 47e50808d8b 698f2f286b1 | head -30

# R-05/R-06/R-07/R-08：可选参考的存在性
cd /Users/simon/workspace/hermes-agent
git show --stat 9b78fa6e289 0775f49d222 5f48287dcbb e31093212d6 | head -40
cd /Users/simon/workspace/intellect-agent
grep -n 'CONTROL_SOCKET_NAME\|def _handle_request' gateway/control_socket.py
grep -n 'jitter' cron/jobs.py | head -3
```

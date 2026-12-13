# Intellect Agent 完善计划（对照 Hermes v0.20.6 → v1.0.2）

> **日期**：2026-12-12
> **状态**：草案，已过第一轮技术评审并修订。25 项裁决已于 2026-12-12 全部按建议定下（方向性的 7 项，加上原待定的 18 项），并写回各任务，见 §六。未实施。
> **输入**：
> - `2026-12-12-hermes-v0.20.6-v1.0.2-change-review.md`（变化总览；其 §6 的借鉴清单是本计划的来源）
> - 两仓代码摸底：intellect HEAD `8857632`（版本号 0.7.4，尚未打 tag），hermes HEAD `59e88db4b9`（v1.0.2）
> **读法**：§0 是结论和任务总表，§二 是逐任务定义，§三 是分期与依赖。裁决在 §六，评审发现与处理在 §九。
> **与 08-31 计划的关系**：`2026-08-31-intellect-improvement-plan-from-hermes.md` 的 G/MP/BT/PT 任务已随 M0–M5 收口。本计划另起编号，不续用 G-xx。
> **规模口径**：S 不超过 1 天，M 为 2–4 天，L 为 1–2 周。指单人净投入，不含评审往返。
>
> **纪律**（全程不变）：
> - 提示词缓存不可破坏。不改已发送的历史上下文，不中途更换 toolsets，唯一的例外是上下文压缩。新增的注入都是 append-only。
> - 永久单用户。隔离只靠 profile，状态文件路径一律经 `get_intellect_home()`。
> - 新配置键加到 `intellect_cli/config.py` 的 `DEFAULT_CONFIG`。只有重命名或改结构才 bump `_config_version`。
> - 每项交付含单测。测试只写行为契约，不写 change-detector；无真实网络；经 `scripts/run_tests.sh` 运行。
> - 改变默认行为的新能力带开关，默认关闭落地，除非 §六 另有裁决。
> - 一包一提交。每批次结束做一次质量与安全评审。
>
> **Rust 落点**：本计划不新增 `rust-core` 模块。20 项任务都在 Python、脚本或 CI 层。唯一涉及 Rust 的是 CI-05，它只对既有的 `RustSQLiteBackend` 做双实现对比测试，不改 Rust 代码。
>
> **修订记录**：2026-12-12 第一轮技术评审后修订，发现与处理见 §九。要点：更正发布链的三处论据；AR-04 的过期前压缩因触发时机有缺陷而暂缓；WE-01 改为在工具层统一访问门；CI-02 去掉聚合门；AR-02 明确为文案升级；RL-02 的认领与晋级各加一道校验。
> 2026-12-12 第二轮：逐项核对原待定的 18 项后全部定下。4 项的结论与初稿的建议不同：升级支持范围改按时间窗口，CI-03 改为扩 Makefile，扫描类 workflow 不进门禁且失败原因更正，PyPI 暂不发。另更正 4 处事实。核对记录见 §九 9.7。

---

## 0. 结论先行

1. **原 15 项候选变成 19 项任务，另有 1 项新增，共 20 项。** 多数任务的范围比清单初判小，因为摸底发现 intellect 已经具备其中一部分。D4、D5 两项整项不做。对应关系见 §0.2。
2. **发布链是当前最硬的问题，有 CI 记录佐证。** 从 v0.7.4 起，发版提交一次手改 19 个文件，其中 `ui-tui/package-lock.json` 决定 `nix/tui.nix` 的 `fetchNpmDeps` 哈希。发版提交 `f870a6f` 的 CI 记录里，测试、Lint、Docker、Rust 都是绿的，只有 `Nix` 是红的。之后 bot 在 GitHub 上（`8424eaf`）和本机（`6aabfca`）各刷新了一次哈希，两边算出的值一致，最后合并。此前 v0.7.1 至 v0.7.3 的发版提交不碰 npm 文件，没有这个问题。v0.7.4 至今没有打 tag。RL-01 与 RL-02 解决它：前者把哈希刷新并进发版提交，后者保证版本 tag 只打在门禁全绿的 commit 上。
3. **四处摸底结果推翻了清单里的初判。**
   - 平台适配器早已插件化。`plugins/platforms/` 下有 27 个平台插件，`gateway/platforms/` 里 14 个适配器文件只是别名 shim。「是否启动插件化」这个待裁决项不成立。
   - 「审批随 turn hold」在上游引入当天就被回滚，HEAD 上不存在。第一轮分析只凭提交信息把它当成了存活行为。
   - `intellect update` 已经相当完善，有更新前备份、autostash、拉取后语法守卫、`--check`。B3 只剩两个小缺口。
   - keyless 的 6 个上游修复里有 3 个不用移植：2 个不适用，1 个 intellect 现状已满足。
4. **一项摸底时发现的缺陷直接进了计划。** keyless rescue 用 `exclude=provider.name` 排除失败的主路径，但 keyless 视图的名字带 `-keyless` 后缀，比较用的是裸名，排除永远不命中。见 WE-02。
5. **25 项裁决已于 2026-12-12 全部按建议定下。** 其中 7 项影响设计方向或排期：
   - 不做构建时版本注入。
   - rc 门禁失败不允许豁免。
   - 缺参校验影子起步，跑满一个发布版本再翻默认值。
   - stable 通道做成可选，默认通道仍是 main。
   - 可恢复子代理后排，存独立 SQLite 文件。
   - `cache_ttl: auto` 不设为默认。
   - denial breaker 默认开启，阈值 3；自动恢复梯默认 5 轮，cron 会话关闭。

   其余 18 项在第二轮逐项核对后定下，其中 4 项的结论与初稿的建议不同，见 §六。
6. **第一轮技术评审改了方案本身。** 两处设计缺陷（AR-04 的触发时机、WE-01 的修复层次）和三处说过头的论据都出自初稿，处理见 §九。评审还查明两件事：main 没有分支保护，仓库里没有任何必过检查；PyPI 上没有 `intellect-agent` 这个包。

### 0.1 任务总表

| 编号 | 任务 | 来源 | 规模 | 优先级 | 落地时默认 |
|---|---|---|---|---|---|
| RL-01 | 版本载体单一事实源 | A1（改设计） | M | P1 | 流程替换 |
| RL-02 | rc 认领发布门 | A2 | M–L | P1 | 流程替换 |
| RL-03 | 更新器兼容面冻结 | B3 | S–M | P2 | 启用 |
| RL-04 | 源码安装 stable 通道 | B3 | M | P3 | 关，通道仍为 main |
| CI-01 | prompt surface 快照 | A3 | M | P1 | 启用 |
| CI-02 | guard 并单 job | A4 | S–M | P2 | 无开关 |
| CI-03 | 本地与 CI 同源 | A5 | S–M | P2 | 无开关 |
| CI-04 | 测试分片一致性 | B1 | S–M | P1 | 有权重文件即启用 |
| CI-05 | 存储后端契约测试 | B2 | M | P2 | 启用 |
| AR-01 | 内置工具缺参前置校验 | C3 | M | P2 | 关，影子一个版本 |
| AR-02 | 审批 denial breaker | C2 | S | P1 | 开，阈值 3 |
| AR-03 | 有界自动恢复梯 | C6 | S–M | P2 | 开，5 轮，cron 关闭 |
| AR-04 | `cache_ttl` 的 auto 档位 | C4 | S | P3 | 关，`auto` 可选 |
| AR-05 | 可恢复子代理 | C1 | L | P3 | 关 |
| WE-01 | keyless 健壮性与访问门 | C5 | S–M | P1 | 随 keyless 开关 |
| WE-02 | keyless rescue 排除失效 | 新增 | S | P1 | 缺陷修复 |
| SK-01 | skill lock | D3 | M | P2 | 关 |
| SK-02 | 技能扫描规则与信任根对齐 | D3 | S–M | P3 | 启用，零误报才合入 |
| PL-01 | 插件安装钉版与声明核对 | D2 | M | P2 | 记录默认开 |
| PL-02 | qqbot 与 wecom_callback 补齐插件化 | D1（改写） | S–M | P3 | 纯结构调整 |

### 0.2 原清单处置

| 原编号 | 处置 | 去向 | 依据 |
|---|---|---|---|
| A1 版本构建时注入 | 改设计 | RL-01 | 有四处离不开字面版本号，见 RL-01 |
| A2 rc claim 发布锁 | 保留，去掉豁免 | RL-02 | — |
| A3 prompt surface 快照 | 保留 | CI-01 | — |
| A4 guard 并单 job | 缩范围，去掉聚合门 | CI-02 | main 没有分支保护，聚合门没有消费者 |
| A5 本地与 CI 同源 | 保留 | CI-03 | — |
| B1 测试权重分片 | 保留 | CI-04 | — |
| B2 契约测试 | 缩到首条切片 | CI-05 | 全量迁移要数周 |
| B3 update 稳健性 | 拆分并缩小 | RL-03、RL-04 | 备份、`--check`、语法守卫已有 |
| C1 可恢复子代理 | 保留，去掉自动恢复 | AR-05 | — |
| C2 审批 hold 与断路 | 只做断路 | AR-02 | hold 在上游已回滚 |
| C3 tool-call 校验 | 缺参校验，另对齐混合批次 | AR-01 | 未知工具名与坏 JSON 的处理已有；整批跳过改为逐个回错误，见 AR-01 第 4 步 |
| C4 prompt cache 生命周期 | 缩到 auto 档位 | AR-04 | 过期前压缩的触发时机有缺陷，见 §九 R-01 |
| C5 keyless 修复移植 | 6 个取 3 个，另修访问门层次 | WE-01 | 2 个不适用，1 个现状已满足 |
| C6 自动恢复梯 | 保留 | AR-03 | — |
| D1 left-core 迁移框架 | 改写为一个小项 | PL-02 | 平台适配器已插件化，无存量迁移 |
| D2 catalog 供应链模型 | 缩到钉版与声明核对 | PL-01 | 不建 catalog |
| D3 技能信任矩阵与锁 | 只做锁与规则对齐 | SK-01、SK-02 | 三级信任扫描器已有 |
| D4 遥测显式 opt-in | 不做 | — | 没有上报型遥测 |
| D5 配置支持地板 | 不做 | — | 只有 13 个版本分支 |

---

## 一、已具备能力盘点（不重复实施）

| 能力 | intellect 现状 |
|---|---|
| 平台适配器插件化 | `plugins/platforms/` 有 27 个 `kind: platform` 的捆绑插件。`gateway/platforms/` 里 14 个适配器文件是 26 行的别名 shim，实现在各插件的 `adapter.py`。仍在 core 的只有 `wecom_callback.py`、`qqbot/` 包，以及三个监听型平台（`api_server`、`webhook`、`msgraph_webhook`）。后三个上游同样留在 core |
| 技能信任扫描 | `tools/skills_guard.py`，963 行。三级信任（builtin、trusted、community）加安装策略，`scan_skill`、`should_allow_install`。另有 `tools/skills_ast_audit.py`。agent 创建的技能写后扫描，在 `tools/skill_manager_tool.py` |
| skill pin | `tools/skill_usage.py` 的 `.usage.json` 侧车有 `pinned`。curator 对 pinned 技能豁免，`skill_manage` 的删除动作拒绝 pinned 技能 |
| update 加固 | `intellect_cli/main.py`：更新前备份（`_run_pre_update_backup`）、autostash 与恢复、拉取后语法守卫、快速快照（`create_quick_snapshot`）、`--check`、uv tool 与 zip 与 pip 路径 |
| 安装方式感知 | `intellect_cli/config.py` 的 `detect_install_method`、`recommended_update_command` |
| 版本解析回退 | `intellect_cli/__init__.py::_resolve_version`：先读 pyproject，再读包元数据，最后 `git describe` |
| 逐文件测试隔离 | `scripts/run_tests_parallel.py`：每文件一个子进程，`no_isolate` 批合并，LPT 分片（`_slice_files`） |
| 依赖上界门禁 | `supply-chain-audit.yml` 的 dep-bounds；GitHub Actions 钉 commit SHA。例外是 `codeql.yml` 的三个 codeql-action 步骤，用的是 `@v3`，见 §九 X-5 |
| 未知工具名修复与坏 JSON 重试 | `agent/conversation_loop.py`：`_repair_tool_call`，`_invalid_tool_retries` 满 3 次退出。工具名仍然不存在时整批不执行，只回第一个错误名字（:3543 起），见 AR-01 |
| 可中断退避 | `jittered_backoff`，Retry-After 封顶 120 秒，0.2 秒步进可中断 |
| 上下文压缩 | `agent/context_compressor.py`，按 token 阈值触发 |
| 无上报型遥测 | `agent/skill_analytics.py` 只读本地目录、state.db 和 git log，代码里没有任何上报 |

---

## 二、任务定义

### 2.1 发布与更新（RL）

#### RL-01 · 版本载体单一事实源（原 A1，改设计）｜M｜P1

- **裁决**（2026-12-12）：确认不做构建时注入，按本任务的设计做。

- **上游参照**：`pyproject.toml` 恒为 `0.0.0`，版本在构建时注入，运行时读安装戳，main 上没有 bump 提交。启示是版本属于发布产物，不该是散落各处手改的源码状态。
- **为什么不照搬**：intellect 有四处离不开字面版本号。
  1. `acp_registry/agent.json` 的 `uvx` 包钉 `intellect-agent[acp]==X.Y.Z`。
  2. compose 与 k8s 清单里的镜像 tag。
  3. `nix/intellect-agent.nix` 从 `pyproject.toml` 读版本。
  4. Rust 扩展的版本编译进 `.so`，与 `intellect_community_core/__init__.py` 的 `_EXPECTED_RUST_CORE_VERSION` 在导入时握手。

  注入能省掉一次提交，但会让 stale `.so` 的告警语义变复杂，收益不抵风险。
- **intellect 现状**：发版提交 `f870a6f` 改了 19 个文件，分四类。

  | 类别 | 文件 |
  |---|---|
  | Python 与 Rust | `pyproject.toml`、`rust-core/Cargo.toml`、`rust-core/Cargo.lock` 自身条目、`uv.lock` 自身条目、`intellect_community_core/__init__.py`、`acp_registry/agent.json`（`version` 与 `uvx` 钉两处） |
  | Node | 根目录、`ui-tui/`、`website/` 三处的 `package.json` 与 `package-lock.json` |
  | 容器与部署 | `Dockerfile`、`docker-compose.yml`、`packaging/docker/docker-compose.example.yml`、`deploy/k8s/` 下两个清单 |
  | 文档 | `docs/packaging/docker.md`、`docs/architecture/rust-python-interaction.md` |

  `scripts/release.py::update_version_files` 只覆盖第一类里的 4 处，且只服务 CalVer 流程。SemVer 发版靠手改。一致性门禁只有 `tests/acp/test_registry_manifest.py`，管 ACP 清单与 pyproject 的同步，其余载体没有门禁。
- **设计**：
  1. 新建 `scripts/release_semver.py`，不往 2,160 行的 `release.py` 里加。一张载体表（文件、定位方式、替换规则）驱动全部 19 处。`plan --bump patch` 只打印新旧值，`apply` 执行改写。lockfile 的自身条目按包名定位后改，不整体重生成，避免碰到第三方的同号版本（`uv.lock` 里 `annotated-types` 与 `ptyprocess` 也出现过 `0.7.0`）。
  2. `apply` 之后、提交之前，若本机有 nix，运行与 CI 相同的 `nix run .#fix-lockfiles -- --apply`，把 `nix/tui.nix` 的哈希刷新并进发版提交。没有 nix 就跳过并提示，由 RL-02 兜底。开发机上目前没有装 nix，这一步现在总是跳过，nix 哈希是否已刷新实际只靠 RL-02 的认领校验兜底。
  3. 新增 `tests/scripts/test_version_carriers.py`，两条断言。其一，从每个载体解析出版本，全部等于 `pyproject.toml` 的值，不一致时列出全部差异项。其二，发现式检查：全仓搜索当前版本号，命中的文件必须在载体表里，或在显式白名单里（第三方的同号版本）。没有第二条，以后新增的载体漏登记时测试不会红。
  4. 发版说明改成一条命令。
- **验收**：`test_version_carriers.py` 在任一载体被改成不同版本时变红，并列出该载体。在临时克隆上跑 `apply --bump patch` 后测试通过，`uv lock --check` 与 `cargo metadata --locked` 通过。
- **风险**：正则误伤同号的第三方条目，按包名定位并用测试覆盖。载体表会漏掉以后新增的载体，靠第 3 步的发现式检查兜住。
- **第 2 步的依据**：v0.7.4 时本机与 CI 各自算出的 nix 哈希一致（`6aabfca` 与 `8424eaf` 改成了同一个值），说明本地刷新的结果可以直接提交。前提是本机装了 nix；没装就跳过，由 RL-02 的认领校验兜底。

#### RL-02 · rc 认领发布门（原 A2）｜M–L｜P1

- **裁决**（2026-12-12）：门禁失败不允许豁免。晋级只在三个门禁 job 全部成功时发生，不提供任何豁免入口。重跑失败的 job 不算豁免，因为它仍然要求同一个 commit 全绿。真失败只能在 main 上修好，放弃当前认领，再重新认领。第二轮（同日）追加三条：
  - 门禁先取三条 lane，即测试 6 个分片、nix、产物构建与冒烟。CI-02 落地后，把合并后的 guard job 作为第四条加进来。
  - CodeQL、Security Scan、OSV-Scanner 不纳入门禁。
  - 最终的版本 tag 与 `stable` 分支由本地脚本镜像到 gitee。

- **上游参照**：`scripts/releases/`。`release --commit` 原子推送 `rc.<N>-vX.Y.Z` 作为公开锁，全局最多一个未决 attempt。被测 commit 贯穿全程。全绿后才写最终 tag，最终 tag 记录 commit 与产物摘要。失败写 `abandoned-rc.*`，版本号不消耗。测试腿可以经 `waive` 豁免。
- **不照搬**：waiver、lanes、重试上限、canary。intellect 没有需要豁免的规模，失败的 job 用 GitHub 原生的「重新运行失败的作业」即可。
- **intellect 现状**：先发 tag，后构建。
  - tag 是手工创建的轻量 tag，v0.7.0 至 v0.7.3 都是 `commit` 类型。
  - 推 tag 触发 `gitee-release.yml`（匹配 `v20*` 与 `v[0-9]*.*`）和 `docker-publish.yml`（匹配 `v*`）。产物在 tag 已公开之后才构建。`gitee-release.yml` 里两个冒烟 job（`smoke-test` 与 `smoke-test-release`）都依赖 `publish-github-release`，也就是先发布、后冒烟。
  - `upload_to_pypi.yml` 只认 `v20*`。而且 PyPI 上没有 `intellect-agent` 这个包，所以实际上没有任何版本发到过 PyPI，见 §九。
  - main 没有分支保护，也没有 ruleset，仓库里没有任何 required check。发布门会是这里第一个强制性的检查。
  - 发 tag 之前没有任何门。
- **设计**：
  1. `scripts/release_semver.py` 加四个子命令。
     - `claim --commit <sha>`：校验四件事。该 commit 在远端 main 的历史里；载体一致（跑 RL-01 的测试）；工作区干净；该 commit 上 `ui-tui/package-lock.json` 不比 `nix/tui.nix` 新。最后一条是 nix 哈希的结构性检查，不满足就拒绝认领，提示等 bot 的刷新提交落地，或先运行 RL-01 的第 2 步。版本号取自 pyproject，N 取同版本已有 rc 数加一。若已存在另一个未决 rc，拒绝。然后创建附注 tag `rc.<N>-v<X.Y.Z>`，消息含 commit、时间、创建者，只推到 GitHub。gitee 只镜像最终的版本 tag。
     - `status`：列出未决 rc。
     - `abandon --tag <rc>`：创建 `abandoned-rc.<N>-v<X.Y.Z>` 并删除 rc tag。之后同版本可以重新认领。
     - `mirror --tag v<X.Y.Z>`：把最终的版本 tag 镜像到 gitee。执行前核对两件事：GitHub 上该 tag 存在，且是附注 tag；gitee 的 main 已包含 tag 指向的 commit。任何一件不成立就拒绝执行，并提示先推 main。RL-04 落地后，同一个子命令一并镜像 `stable` 分支。
  2. 「未决」的判定：`rc.<N>-v<X.Y.Z>` 存在，且既没有指向同一 commit 的 `v<X.Y.Z>`，也没有对应的 `abandoned-rc.*`。
  3. 新建 `.github/workflows/release-gate.yml`，由 `rc.*-v*` 的 tag 推送触发。三个门禁 job：
     - 测试：复用 `tests.yml` 的 6 个分片。
     - nix：`nix build`，含 TUI 的 npmDeps 哈希校验。
     - 产物：复用 `gitee-release.yml` 的构建 job 与冒烟，只构建不发布。
     - 扩展：CI-02 落地后，把合并后的 guard job 作为第四条加进来，Lint 到那时自然被覆盖。
  4. 晋级 job 先自己复核三件事：认领的 commit 在远端 main 的历史里；tag 里的版本号等于该 commit 上 `pyproject.toml` 的版本；没有另一个未决认领。本地脚本的校验不能替代 workflow 里的校验，因为能推 tag 的人可以绕过本地脚本。复核通过后，三个门禁 job 里任何一个不是成功（包括被跳过），晋级都不发生。全部成功才在该 commit 上创建附注 tag `vX.Y.Z` 并推送，同时把远端的 `stable` 分支指到同一个 commit，供 RL-04 使用。
  5. rc tag 不匹配三个发布 workflow 的任何触发模式，不会误发产物。
- **验收**：`tests/scripts/test_release_gate.py` 断言 N 递进、存在未决 rc 时第二次认领被拒、abandon 后可重新认领、`ui-tui/package-lock.json` 比 `nix/tui.nix` 新的 commit 被拒，并用 `fnmatch` 断言 `rc.1-v0.7.5` 不匹配三个 workflow 文件的 tag 模式。晋级判定单独有测试：三个门禁 job 里任何一个失败或被跳过，晋级都不发生；复核的三件事有任何一件不成立，晋级也不发生。`mirror` 在 gitee 的 main 不含目标 commit 时拒绝执行，含时才推送，git 操作全部 mock。
- **风险与未决细节**：
  - ~~App token 推 tag 能否触发下游 workflow，需实施时验证~~（门-1 演练实测，2026-12-12）：**不能触发**。晋级 job 的 App token mint 成功、tag 与 stable 落地，但 `on.push.tags` 类下游（gitee-release、docker-publish）都没有启动；workflow 内置的手动 dispatch 是当前兜底。另一个链路缺口同场实测发现：CI 内以 `GITHUB_TOKEN` 创建的 GitHub Release 不触发 `release` 事件，docker 镜像需经用户凭据的发布事件补齐。后继改进（App token 创建 Release / 显式 dispatch / CI-02 时代的依赖上界式触发面收敛）见报告遗留建议。
  - 门禁的组成已定，见裁决。背景：测试、nix、产物构建三项目前可以做到全绿。扫描类 workflow 不纳入，因为它们的成功只说明扫描跑完了，不代表没有告警；`CodeQL` 在推送密集时会因 GitHub API 限流而失败（§九 X-4），而发版当天正是 workflow 最密集的时候。
  - gitee 的镜像由本地的 `mirror` 子命令完成，gitee 的凭据只留在本机。gitee 的 main 经常落后于 GitHub，nix bot 直推之后要靠 fetch、rebase 和 force-with-lease 收敛，这条现有流程不变。
  - 每个版本多构建一次产物，发布耗时变长。
- **依赖**：RL-01（硬依赖）。

#### RL-03 · 更新器兼容面冻结（原 B3 的一半）｜S–M｜P2

- **裁决**（2026-12-12）：升级支持范围取最近 12 个月内的全部 SemVer tag，不足 3 个时取最近 3 个。另并入一个小修复：pip 更新路径在包上 PyPI 之前不执行升级命令。

- **上游参照**：`tests/compat/old_updater_surface.json` 与同目录 README。已经在运行的旧更新器，在 checkout 被替换之后做下一次惰性导入时，读的是新树。删掉一个模块名，所有旧版本的更新都会在半新的树上中断。
- **不照搬**：上游 1,726 行的 JSON 和它的 PM 迁移历史审计，那部分与其 PM 迁移强耦合。
- **intellect 现状**：更新路径的入口是 `cmd_update`、`_cmd_update_impl`、`_cmd_update_check`、`_cmd_update_pip`、`_update_via_zip`，都在 `intellect_cli/main.py`。函数体内有十余处惰性导入，来自四个模块：
  - `intellect_cli.config`：`detect_install_method`、`format_docker_update_message`、`recommended_update_command`、`load_config`、`is_uv_tool_install`
  - `intellect_cli.banner`：`check_via_pypi`
  - `intellect_cli.backup`：`create_pre_update_backup`、`create_quick_snapshot`
  - `intellect_constants`：`get_intellect_home`、`display_intellect_home`

  另有 `intellect_cli.__version__`。其中一部分在 `git pull` 之后才执行。仓库经历过 `cli.py` 拆到 `intellect_cli/`，正是会打断旧更新器的那类改动。现在没有任何测试保护这条边界。

  五个入口函数从最早的 tag v0.6.5（2026-06-18）起都在同一个文件里。仓库一共只有 9 个 tag，最近 3 个集中在 2026-10-03 到 10-11 的 8 天里，之后没有发过版。按「最近 3 个版本」取，只会覆盖这 8 天之后安装的用户。我统计了五个函数体内的导入（含标准库）：9 个 tag 各 43 条，并集也是 43 条，没有任何名字只存在于旧 tag 里，所以把范围放宽到全部 9 个 tag 不增加冻结面。被调函数那一层没有统计。

  另有一处相关的事实。`_cmd_update_pip` 假定 `intellect-agent` 在 PyPI 上，会执行 `pip install --upgrade intellect-agent`，并另外尝试升级 `intellect_community_core`。这两个包目前都不在 PyPI 上，这条路走不通。只影响没有 `.git` 目录、也没有安装方式戳的安装；`recommended_update_command_for_method("pip")` 给出的也是指向 PyPI 的升级命令。
- **设计**：
  1. 新建 `scripts/audit_updater_surface.py`。对一组 release tag（最近 12 个月内的全部 SemVer tag，不足 3 个时取最近 3 个；现在是全部 9 个），用 `git show <tag>:<path>` 取出更新入口函数，用 AST 收集函数体内的导入（模块与导入名），求并集，写入 `tests/fixtures/updater_surface.json`，并记录每个名字来自哪个 tag、哪个函数。入口函数按名字在 `cli.py` 与 `intellect_cli/main.py` 里查找。再沿调用图走一层：入口函数直接调用的、定义在 `intellect_cli/` 内的函数，其函数体内的导入一并收入。只看入口函数自身会漏掉被调函数里的惰性导入。
  2. 新增 `tests/ci/test_updater_surface.py`：对冻结算术里的每个 `(module, name)`，断言模块能导入且属性存在。模块若以别名 shim 的形式注册，也算通过。全部被跳过时测试失败。
  3. 写一份两段式的 runbook：要重命名或移动更新路径用到的模块，就保留 shim；要把旧版本移出支持范围，就重生成冻结算术。
  4. pip 更新路径的修正，来自 §九 X-6。`check_via_pypi()` 返回 `None`，即查不到这个包的最新版本时，`_cmd_update_pip` 不执行任何升级命令，改为说明没有查到可用的发布版本、当前安装可能不是从 PyPI 安装的。`recommended_update_command_for_method("pip")` 不再无条件返回 PyPI 命令。它是纯函数，不做网络请求，判定方式实施时定，优先用不需要联网的本地证据。`check_via_pypi` 本来就在冻结面里，旧版本的更新器拉到新代码后会走到修正后的行为。将来 PyPI 发布上线后这段逻辑不用改，查得到版本就走原有的升级路径。
- **验收**：`test_updater_surface.py` 在当前树上全绿。`test_audit_detects_rename` 在临时 fixture 里把一个冻结名改成不存在的，测试变红并列出名字。`test_surface_covers_release_tags` 断言 JSON 记录的 tag 集合覆盖支持范围规则算出的 tag 集合，防止支持范围被悄悄缩小。`_cmd_update_pip` 在 `check_via_pypi` 返回 `None` 时不调用任何升级命令并给出提示；返回新版本号时行为与现状一致。
- **风险**：旧版本里的动态导入（`importlib.import_module(...)`）静态走查覆盖不到，在 runbook 里写明这个局限。

#### RL-04 · 源码安装 stable 通道（原 B3 的另一半）｜M｜P3

- **裁决**（2026-12-12）：做。通道做成可选项，默认通道仍是 main。
- **上游参照**：12 月起，源码安装的 `hermes update` 默认跟 stable 通道（最新 release tag），不再跟 main。通道记录按安装根隔离，不是按 home。
- **intellect 现状**：`scripts/install.sh` 默认 `BRANCH="main"`，`_cmd_update_check` 默认 `branch="main"`。源码安装的用户更新后拿到的是未发布的 main。安装方式的记录在 `~/.intellect/.install_method`，那是按 home 存的。
- **设计**：
  1. 远端维护一个 `stable` 分支。RL-02 晋级时把它更新到发布 commit，再由 RL-02 的 `mirror` 子命令镜像到 gitee，否则从 gitee 克隆的源码安装拿不到这个分支。
  2. 通道记录用 `git config intellect.updateChannel stable|main`，存在 checkout 里，天然按安装根隔离，不需要上游的哈希键。
  3. `intellect update --channel stable|main` 切换通道。
  4. 降级守卫：目标不是当前 HEAD 的后代时，要求 `--allow-downgrade`。从 main 切到 stable 就是这种情况。
- **验收**：`tests/intellect_cli/test_update_channel.py`：通道记录随 checkout 而不随 home；降级被拒；`--allow-downgrade` 放行；未指定通道时行为与现状一致。
- **依赖**：RL-02（`stable` 分支由晋级更新）。

### 2.2 质量门禁（CI）

#### CI-01 · prompt surface 快照（原 A3）｜M｜P1

- **裁决**（2026-12-12）：矩阵共 6 个 surface，即 cli（两个代表模型族）、telegram、discord、cron，加一个叶子子代理。快照测试作为普通测试进测试分片，不加 CODEOWNERS。

- **上游参照**：`scripts/ci/prompt_surface.py` 把模型在首条用户消息之前看到的一切，确定性地渲染成提交进仓库的快照 `tests/fixtures/prompt_surface/`。每个 surface 一份提示词文本，每个工具 schema 一份 JSON。`tests/ci/test_prompt_surface.py` 重新渲染后逐字节比较，过期即红。快照目录写进 `.github/CODEOWNERS`，改动需要核心维护者审批。审批的意义在于提示词稳定层和工具面直接决定缓存前缀，任何改动都应该有人看一眼。
- **不照搬**：PR 上的 diff 摘要评论流水线；依赖上游 `tui_gateway` 装载的 desktop surface。
- **intellect 现状**：装配入口同构。`agent/system_prompt.py::build_system_prompt_parts` 返回稳定、上下文、易变三层。工具 schema 在 `agent/agent_init.py` 生成，后处理链在 `model_tools.py::_compute_tool_definitions`。仓库没有 `.github/CODEOWNERS`，也没有 `.gitattributes`。现有测试都是对单条指南或单个工具名的个体断言，没有任何测试能拦住一行常量改动悄悄改写提示词或工具描述。
- **设计**：
  1. 新建 `scripts/ci/prompt_surface.py`。surface 矩阵共 6 个：cli（两个代表模型族）、telegram、discord、cron，加一个叶子子代理。做法与上游一致，在基准平台上变模型族，在基准模型族上变平台，不做全交叉；上游是 9 个 surface。叶子子代理的工具集被裁剪，按已加载工具裁剪的指导段也随之不同，是系统里工具面差别最大的一个 surface。这一点是从 `build_system_prompt_parts` 的结构推出来的，没有实际渲染对比过。渲染在一次性子进程和一次性 `INTELLECT_HOME` 里进行，环境变量只留 `PATH`、`HOME`、`INTELLECT_HOME`、`TZ`、`LANG`、`PYTHONHASHSEED`、`PYTHONDONTWRITEBYTECODE`。
  2. 确定性靠逐项钉住：`intellect_time.now` 钉固定时刻；`sys.platform` 与 `platform` 模块的各探测函数钉固定值；`tools/registry.py` 的 `_check_fn_cached` 视为全部已配置；环境探测行清空；socket 拒绝连接；bot-mode 关闭；`skip_context_files=True` 加固定 session id；把仓库的 `skills/` 拷进临时 home。输出里的 `INTELLECT_HOME` 与 `HOME` 替换成占位符。
  3. 工具模块导入失败时，渲染整体失败。这是为了防止工具面静默缩水。
  4. 快照写入 `tests/fixtures/prompt_surface/`。新建 `.gitattributes`，该目录强制 LF。
  5. 新增 `tests/ci/test_prompt_surface.py`，用 `python scripts/ci/prompt_surface.py render` 更新快照。
  6. 不加 CODEOWNERS。仓库是单人维护，它带不来第二个评审人。快照 diff 的可见性才是主要收益。
  7. 其余 16 个平台各有一段自己的平台提示（`agent/prompt_builder.py::PLATFORM_HINTS`，共 19 段）。不为它们各存一份完整快照，改用哈希摘要：提交一份每段提示文本的摘要，任何一段被改动都会在 diff 里出现。
  8. 排在 CI-04 之后做，让这个比较重的测试文件拿到合理的分片权重。
- **验收**：
  - `test_committed_prompt_surface_is_current`：改 `prompt_builder.py` 任一常量而不重渲染，测试变红；重渲染后 diff 只含该文本。
  - `test_render_is_deterministic`：同一 checkout 连续渲染两次，字节相等。
  - `test_snapshot_has_no_host_paths`：快照里没有绝对 home 路径。
  - `test_tool_import_failure_fails_render`：一个工具模块导入失败，渲染非零退出。
- `test_platform_hints_digest`：改动 `PLATFORM_HINTS` 里任一未入矩阵的平台提示，测试变红并指出是哪一段。
- **风险**：隐藏的主机依赖会让本地与 CI 的字节不一致，靠逐项钉住和确定性测试处理。本机与 CI 的 Python 小版本不同时，进入提示词的版本信息也会让字节不一致，渲染前要把这类输出一并钉住。

#### CI-02 · guard 并单 job（原 A4）｜S–M｜P2

- **裁决**（2026-12-12）：不引入分支保护。顺带把 `codeql.yml` 的 codeql-action 步骤改为钉 commit SHA。

- **上游参照**：`.github/workflows/repo-guards.yml` 把 13 个 guard workflow 合成一个 job，每个检查是一个 step，全部用 `!cancelled()`，一个失败不掩盖其余。
- **不照搬**：20 条 lane 的变更检测分类器、review 评论流水线、取消重复 run 的逻辑。聚合门与带版本后缀的 required check 也不做，理由见设计。
- **intellect 现状**：21 个 workflow 文件。guard 逻辑分散在至少 10 个文件里，其中一部分是 YAML 内联的 shell：
  - `contributor-check.yml`、`history-check.yml`：各 1 个 job，内联脚本。
  - `supply-chain-audit.yml`：5 个 job，危险模式与依赖上界的 grep 都是内联的。
  - `lint.yml`：5 个 job。其中 uv lock 检查与独立的 `uv-lockfile-check.yml` 重复。
  - `docker-lint.yml`、`docs-site-checks.yml`、`security-scan.yml`、`codeql.yml`、`rust-ci.yml`。

  另外 `lint.yml` 用 `uv tool install ruff` 和 `uv tool install ty`，都没钉版，而 pyproject 的 dev 依赖钉的是 `ruff==0.17.6` 与 `ty==0.0.107`。主门是 `tests.yml`：先构建 Rust 扩展，再跑 6 个分片。

  还有一个事实决定了本任务的目标：main 没有分支保护，也没有 ruleset。所有检查都是提示性的，红了不拦截任何推送或合并。
- **设计**：
  1. 把内联逻辑抽成 `scripts/ci/` 下的脚本：`check_contributor_emails.py`、`check_common_ancestor.py`、`scan_supply_chain.py`（`patterns` 与 `dependency-bounds` 两个子命令）。这一步与 CI-03 共用。
  2. 新建 `.github/workflows/repo-guards.yml`，单 job 多 step：贡献者邮箱、共同祖先、供应链模式、依赖上界、uv lock、Windows footgun、凭据读取审计、ruff 阻断（钉 `ruff==0.17.6`）、hadolint、shellcheck、文档站（仅在 website 变更时跑）。
  3. 旧的 guard workflow 删除。
  4. 顺带：`codeql.yml` 里三个 `github/codeql-action` 步骤从 `@v3` 改为钉 commit SHA 并加版本注释，符合仓库的钉版政策（§九 X-5）。只换钉法，不改扫描配置。实施时核对 v3 是否仍在维护，CI 日志里已有它依赖的 Node 20 运行时被弃用的警告。

  不做聚合门，也不引入分支保护。上游那套 `All required checks pass (v2)` 的意义是让分支保护只挂一个 check。intellect 现状没有分支保护，单维护者直接推 main，做出来的聚合门没有消费者。分支保护已裁决不引入：要求必需检查会拒掉对 main 的所有直接推送，所有改动都得走 PR，nix bot 的直推修复也会被挡。两个与直接推送兼容的可选项不在本计划内，是否执行由维护者自行决定，见 §六 6.1 的注。
- **验收**：`tests/ci/test_scan_supply_chain.py` 用样例 diff 断言危险模式的命中与不命中、依赖上界的违规与合规。抽出来的每个脚本在同一批样例上的结论，与原内联 shell 一致。
- **风险**：把内联 shell 抽成脚本会悄悄改变判定。抽之前先用同一批样例给内联版本记下结论，抽完逐条比对。

#### CI-03 · 本地与 CI 同源（原 A5）｜S–M｜P2

- **裁决**（2026-12-12）：扩 Makefile，不引入 justfile。

- **上游参照**：`justfile`、`scripts/check`、`lefthook.yml`。`just check` 调 `scripts/check`，那是一张名字到命令的表。CI 的 lint workflow 跑同一条命令，所以本地绿等于 CI 绿。同源靠钉版解析：先找与 pyproject 钉值相同版本的安装，找不到就用 `uvx ruff@<pin>`，绝不静默用 PATH 里的版本。
- **不照搬**：lefthook 自举链，以及 justfile 本身。
- **intellect 现状**：没有 `justfile`、pre-commit 配置或任何 git hook。`just` 没有装在开发机上，CI 里也没有。`Makefile` 有 Rust 构建目标和一个 `check` 目标，这个 `check` 只做 `cargo check` 加 5 个文件的语法解析。没有任何地方（Dockerfile、nix、CI）调用 make，改它没有连带影响。`scripts/run_tests.sh` 只覆盖测试。三个检查脚本已经存在（`scripts/check-windows-footguns.py`、`scripts/audit_credential_reads.py`、`scripts/lint_diff.py`），但没有统一入口。JS 侧的 eslint、prettier、tsc 有配置，CI 没有任何 job 跑它们。
- **设计**：
  1. 抽脚本，与 CI-02 第 1 步相同。
  2. 新建 `scripts/check`，表驱动收录 ruff、ty、Windows footgun、凭据读取审计、供应链模式、依赖上界、uv lock、共同祖先、贡献者邮箱。支持 `--only`、`--staged`、`--base`。`--only` 拼错名字时报错，不会空跑出绿灯。ruff 与 ty 经 `uvx ruff@0.17.6` 这类钉版方式调用。
  3. 扩 `Makefile`，不引入 justfile：现有的 `check` 改为调用 `scripts/check`，新增 `test`（转 `scripts/run_tests.sh`）与 `fix`。Rust 目标不动。没有 make 的平台直接调用脚本。同源来自 `scripts/check` 里的钉版调用，与外层用什么包装无关。
  4. 可选：`scripts/check --install-hook` 生成原生 git hook，不引入第三方工具。钩子只做 lint，不跑测试。
  5. 同步 `AGENTS.md` 的测试章节。它描述的 `tests/_isolate_plugin.py` 按测试隔离已经不存在，实际是 `scripts/run_tests_parallel.py` 按文件隔离。
- **验收**：`tests/scripts/test_check_entry.py`：`--only` 给未知名时非零退出；含违规的临时树上 ruff 项非零，干净的树上为零；本地版本与钉值不符时报错并给出目标版本；`--staged` 判定的是将要提交的内容，工作区里放一个违规文件而 index 干净时通过。Makefile 的 `check` 目标转调 `scripts/check`。
- **风险**：钩子打扰开发者，`--no-verify` 可跳过。

#### CI-04 · 测试分片一致性（原 B1）｜S–M｜P1

- **裁决**（2026-12-12）：权重文件入库，`test_durations.json` 移出跟踪。

- **上游参照**：提交进仓库的整数权重文件 `scripts/run_tests_slice_weights.json`。分片只用这份权重，对排好序的文件做稳定分配，保证每个 job 算出同一个划分。耗时缓存不再参与划分，只用来放大单文件超时和决定提交顺序。失败的文件重试一次并报 FLAKY。
- **intellect 现状**：`scripts/run_tests_parallel.py` 的 LPT 分片用的是运行时缓存 `test_durations.json`。问题有四个。
  1. `tests.yml` 的 6 个分片共用同一个缓存键 `test-durations` 恢复数据。两次恢复之间缓存可能被 main 的新推送更新，各分片算出的划分不一致，有漏跑或重跑的风险。
  2. `test_durations.json` 被 git 跟踪在仓库根，共 1,375 条。其中有 1 条本机临时路径（`/private/tmp/pytest-of-simon/...`），还有两条正好卡在 600 秒超时上限的值。污染来自 `tests/test_run_tests_parallel.py` 的嵌套子 runner。
  3. 单文件超时恒为 600 秒，没有缩放。
  4. 失败不重试。

  当前有 1,408 个测试文件。
- **设计**：
  1. 新建 `scripts/run_tests_slice_weights.json`，整数权重。runner 加 `--write-slice-weights`，从 CI 日志重生成。`_slice_files` 在有权重文件时对排好序的文件做稳定分配；没有权重文件时回退到现有行为。
  2. `test_durations.json` 移出跟踪并加进 `.gitignore`。CI 缓存键改成每次运行、每个分片一个键，只在 main 上、首跑全绿时保存。`_save_durations` 丢弃超时退出（rc=124）的样本。嵌套调用加 `--no-save-durations`，堵住污染源。
  3. 移植 `_effective_file_timeout`：上次健康耗时的 3 倍，下限 60 秒。
  4. 失败的文件重试一次，汇总里标 FLAKY。两次都红的确定性失败不能被洗白。
- **验收**：`tests/scripts/test_slice_weights.py`：只收录 8 秒以上的文件，向上取 2 的幂，多份日志取中位。`test_slice_partition_stable`：同一份权重和文件集，两个进程算出的划分逐文件相等。`test_durations_skip_timeouts`：rc=124 的样本不入缓存。`tests/scripts/test_run_tests_parallel_no_isolate.py` 保留并通过。
- **风险**：权重过时只会导致不均衡，不会丢文件。`no_isolate` 批的耗时按批平摊到单文件。`tests/gateway/test_session_store_prune.py` 与 `tests/run_agent/test_run_agent.py` 在缓存里正好是 600 秒，那是超时被杀的值，不是正常耗时。这两个文件要先查清是测试挂起还是单纯慢。按 3 倍放大超时，只会让挂起的文件等更久。

#### CI-05 · 存储后端契约测试（原 B2，缩到首条切片）｜M｜P2

- **裁决**（2026-12-12）：第一条切片选会话存取。两个后端在生产代码里只有两处使用，都在会话存储这条线上：`intellect_state.py` 经 `create_backend` 取 Rust 版，`agent/storage/manager.py` 直接构造 stdlib 版。kanban 不走这两个后端，现在不是可选项。

- **上游参照**：`tests/contracts/`。`conftest.py` 是后端注册表，请求后端夹具的测试自动对所有已注册后端参数化。用例只经公开操作，断言所有后端共同满足的性质。收集时若某条后端绑定用例全部被跳过，收集直接失败。
- **不照搬**：纯内存的参考后端。intellect 只有两个 SQLite 实现，直接互相参数化即可。也不照搬约 5.6 万行的体量。
- **intellect 现状**：`agent/storage/sqlite_backend.py` 里有两个同接口的后端，stdlib 的 `SQLiteBackend` 与 Rust 包装的 `RustSQLiteBackend`。`create_backend` 无条件返回 Rust 版。现有的对比测试是 `tests/intellect_state/test_rust_parity.py`，59 个用例，整文件在 Rust 扩展缺席时跳过。覆盖会静默归零：按 2026-09-15 的修复记录，`tests.yml` 在那之前从不构建 Rust 扩展，这类整文件跳过的测试在 CI 里覆盖为零。
- **设计**：
  1. 新建 `tests/contracts/conftest.py`：后端注册表、function 级后端夹具（teardown 时 `reset_storage_managers`，全部落在临时 `INTELLECT_HOME`）、按后端名参数化、收集政策（后端绑定用例全部跳过即报错）。
  2. 两个注册模块：`_sqlite_stdlib_backend.py` 与 `_sqlite_rust_backend.py`。Rust 扩展缺席时它不注册，而 stdlib 后端始终注册，所以永远不会全部跳过。
  3. 首条切片选会话存取与 FTS 查询。把 `test_rust_parity.py` 里与后端无关的断言迁成契约用例。
  4. 测试直接构造两个后端，不动生产路径上的 `create_backend`。
- **验收**：`tests/contracts/test_session_store_contract.py`：两个后端的读写、查询、错误类型一致。`tests/contracts/test_backend_registry.py`：重复注册名报错，未注册名报错，注册模块的加载顺序确定。`tests/contracts/test_collection_policy.py`：全部跳过的后端绑定集合导致收集失败。
- **风险**：契约化会暴露两实现的存量差异。先挑差异已知很小的会话存取，逐条裁决是对齐还是记为已知差异。

### 2.3 Agent 运行时（AR）

#### AR-01 · 内置工具缺参前置校验（原 C3）｜M｜P2

- **裁决**（2026-12-12）：影子起步，跑满一个发布版本再翻默认值。混合批次对齐，挂在同一个开关下，翻默认值时一起生效。

- **上游参照**：`tools/arg_validation.py`。对内置工具的封闭 schema，在 handler 运行之前点名缺失的必选字段。未知参数名不拦截，只在结果里告知。第三方 schema 仅当自己声明了 `additionalProperties: false` 才校验。
- **intellect 现状**：未知工具名与坏 JSON 的处理已经完整，见 §一。缺必选参数完全不校验：`tools/registry.py::dispatch` 直接调 handler，缺参只能靠 handler 自己报错或抛异常。只有经 `tool_search` 桥接的延迟工具会在 `tools/tool_search.py::validate_deferred_call_args` 里做探测。
- **设计**：
  1. 新建 `tools/arg_validation.py`：`_closed_parameters` 判断封闭 schema，`_missing_and_unknown` 算出缺失与未知的参数名，`call_with_arg_checks` 包住 handler 调用。
  2. 一处接入：`model_tools.py::handle_function_call`，在 `coerce_tool_args` 之后。缺参时返回 `missing required argument(s): <字段名>` 的工具错误。
  3. 影子模式：`tools.arg_validation.enforce` 默认 `false`，只记录「本会拒绝」，不拦截。日志是结构化的单行事件，带工具名、缺失字段和会话 id，这样可以按事件名从 `agent.log` 里统计。`tools/` 下很多 handler 自己给参数兜了默认值，所以翻默认值的条件是：影子日志里抽查不到正当调用被拒。
  4. 对齐混合批次，挂在同一个开关下（已裁决）。上游在一批工具调用里只对无效的调用回错误，有效的照常执行。intellect 现在是整批跳过：一批里只要有一个工具名不存在，整批都不执行，只把第一个错误名字回给模型，`_invalid_tool_retries` 满 3 次这一轮以 partial 结束（`agent/conversation_loop.py:3543` 起）。结果是同批里有效的操作被丢掉，要下一轮重新发起；模型反复编造工具名时，它们根本没执行。缺参校验挂在 `handle_function_call` 上，本来就是逐个调用生效。这一步让工具名不存在的情况也是逐个回错误，有效的调用照常执行，3 次上限保留。开关关闭时行为与现状一致，不新增配置键。
- **验收**：`tests/tools/test_arg_validation.py`：内置工具缺必选参数时 handler 没被调用且错误点名字段；开放 schema 不拦截；未知参数名不拦截；声明了 `additionalProperties: false` 的插件 schema 拦截未声明参数。`tests/agent/test_mixed_invalid_batch.py`：开关打开时，一批里有效的调用产生了真实的工具结果，无效的调用各自得到错误结果，`_invalid_tool_retries` 只前进一次；开关关闭时整批不执行，与现状一致。
- **风险**：个别工具 schema 声明的 required 与 handler 的实际容忍度不符，会误拒。影子模式缓解。

#### AR-02 · 审批 denial breaker（原 C2 的一半）｜S｜P1

- **裁决**（2026-12-12）：默认开启，阈值 3。硬止损不做。

- **上游参照**：`approval/gate.py`。按会话累计连续的 smart 拒绝，任何一次批准即复位。达到 `approvals.denial_breaker_threshold`（默认 3，0 关闭）后，拒绝消息里追加一段要求停手的硬文本。断路器只改拒绝的文案，触发之后每次仍然会调用 guardian LLM。它靠更强的停手指令减少重试，不是机械止损。
- **不做的一半**：「审批随 turn hold」在上游 2026-10-01 被回滚（`afc47d6e4f`）。另外 intellect 的工具调用在 turn 内本来就是串行执行，「hold」没有收益。
- **intellect 现状**：`tools/approval.py` 是进程级状态（`_pending`、`_session_approved`、`_session_yolo`、`_permanent_approved`）。smart approve 走辅助 LLM。没有断路：模型反复撞同一条被拒的命令时，每次都再烧一次 guardian 调用。`approvals.mode` 默认是 `manual`，smart 模式要用户自己开，所以本任务只影响开了 smart 模式的用户。smart 拒绝现在只记 debug 级日志，没有可统计的数据。
- **设计**：
  1. 在 `tools/approval.py` 加 `_denial_tally`、`_record_denial`、`_reset_denials`、`_denial_breaker_addendum`。只在 smart approve 返回拒绝的分支计数。用户手动拒绝不计入。复位点：`approve_session` 与 `clear_session`（/new 不得让复用的 session key 继承旧计数——评审后补）。会话级与永久级批准、`/approve` 路径都复位。计数表按会话封顶，最久没被拒绝的先淘汰，否则长驻的 gateway 进程里会话键会无限增长。
  2. 新配置键 `approvals.denial_breaker_threshold`，加进 `DEFAULT_CONFIG` 的 `approvals:` 节，默认 3，0 为关闭。
  3. 硬止损不做（已裁决）。硬止损是指触发后同一会话的审批请求不再调用 guardian，直接拒绝，直到有一次批准复位或会话结束。上游没有走这一步，风险是连续 3 次拒绝之后，第 4 条本来无害的命令不经审查就被拒。本任务只做文案升级，但每一次 smart 拒绝都记一条带连续计数的结构化日志，不只是触发那一次。跑满一个发布版本后，「计数不小于阈值的拒绝有多少」就是硬止损能省下的 guardian 调用数，以后按这个数据再议。
- **验收**：`tests/tools/test_approval_denial_breaker.py`：连续 3 次 smart 拒绝后，第 4 次的拒绝消息含断路文本；每一次 smart 拒绝都有一条带连续计数的日志事件；中间一次手动批准使计数复位；阈值为 0 时永不触发；用户手动拒绝不计数；计数表超过上限时淘汰最久没被拒绝的会话。
- **风险**：计数点必须区分来源。把用户的手动拒绝也算进去会误伤正常交互。

#### AR-03 · 有界自动恢复梯（原 C6）｜S–M｜P2

- **裁决**（2026-12-12）：默认 5 轮，cron 会话不进梯子。

- **上游参照**：`agent/turn_recovery_autorecover.py`。retries 与 fallback 链都耗尽、故障属于暂时性一类、且还没有任何回答文本流给用户时，按 15、30、60、60、60 秒（带抖动）再试 `agent.auto_recovery_cycles` 轮。每轮显示倒计时，可中断。
- **intellect 现状**：`agent.api_max_retries` 默认 3，之后切 fallback 模型，再不行 turn 就以错误结束，没有后续轮次。错误分类在 `agent/error_classifier.py::FailoverReason`，但没有「暂时性」这个子集。退避等待已经是可中断的。
- **设计**：
  1. 新建 `agent/turn_recovery_autorecover.py`。`ladder_eligible` 判定四个条件：故障属于暂时性子集，即 `FailoverReason` 的 `rate_limit`、`overloaded`、`server_error`、`timeout` 四个成员；尚无已交付的回答文本；轮数大于 0；墙钟预算允许。
  2. 挂在 `agent/conversation_loop.py` 的 retries 与 fallback 耗尽分支之后。每一轮发状态与 `/stop` 提示，做可中断等待，然后把重试计数清零重新进入重试循环。fallback 始终排在梯子之前。梯子的等待计入墙钟预算：`_resolved_run_budget_seconds` 有值且剩余时间不够一轮等待时不进梯子。
  3. 新配置键 `agent.auto_recovery_cycles`，加进 `DEFAULT_CONFIG` 的 `agent:` 节，默认 5，0 为关闭。cron 会话不进梯子，按会话类型判定，不加第二个配置键。计数器是 turn 内的局部状态，不持久化。
- **验收**：`tests/agent/test_turn_recovery_autorecover.py`：前几次全 503、之后成功时最终响应是正常文本，且梯子等待的次数等于配置的轮数；永久性认证故障不进梯子；等待中途中断则返回 interrupted 且会话已持久化；已有流式文本的失败不进梯子；cron 会话不进梯子；设置了墙钟预算且剩余不足时不进梯子；轮数为 0 时行为与现状完全一致。
- **风险**：观感上接近「永远不放弃」，靠轮数硬上限、可见倒计时和可中断来缓解。重放已交付的文本是最危险的路径，「已有文本不进梯子」的守卫必须先于功能上线。cron 会话本来受 3 分钟硬中断约束，梯子等不到结果，所以直接排除。

#### AR-04 · `cache_ttl` 的 auto 档位（原 C4，缩小范围）｜S｜P3

- **裁决**（2026-12-12）：`cache_ttl: auto` 不设为默认，默认值保持 `5m`，auto 作为可选项。空闲定时器的验证先不做：默认缓存时长是 5 分钟，空闲窗口很短，只有把 `cache_ttl` 设成 1h 的用户才可能受益。等 auto 档位上线后，如果有用户反馈空闲之后成本跳升，再回头做这个验证。

- **上游参照**：`agent/prompt_cache_clock.py` 与 `agent/prompt_cache_lifecycle/`。每个会话一个缓存时钟，按 usage 里的缓存读写记录推算前缀何时会冷。`prompt_caching.cache_ttl: auto` 是上游默认：机器定节奏的表面用 5m，人打字的表面用 1h。前缀将冷未冷时，如果上下文足够大，就提前压缩一次，换入小的新前缀。压缩本来是唯一允许的上下文变更，所以不破坏缓存不变量。
- **暂缓的部分**：缓存时钟、过期前压缩、keep-alive warming、路由学习。
  - 过期前压缩在初稿里的触发时机是错的，见 §九 R-01。初稿写的是「下一 turn 进入时，判断距上次缓存事件是否已超过保质期」。那时候缓存已经冷了，压缩这一步自己就要按冷读付大前缀的价格，省不下来。上游的收益来自在过期之前、用户空闲时触发。那需要 turn 之间有后台定时器，正是初稿以成本高为由砍掉的常驻逻辑。
  - 时钟没有消费者就是死代码，所以一并暂缓。intellect 的 `agent/context_compressor.py` 已有与上游同名的两个闸门（`awaiting_real_usage_after_compression` 与 `_summary_failure_cooldown_until`），以后真要做，前置条件是现成的。
  - warming 需要常驻进程并花额外 token，上游自己也删掉了 idle warming。路由学习要长期埋点积累。
- **intellect 现状**：`prompt_caching.cache_ttl` 只允许 `"5m"` 或 `"1h"`，默认 `"5m"`。缓存断点由 `agent/agent_runtime_helpers.py::anthropic_prompt_cache_policy` 决定。压缩只由 token 阈值触发。没有时钟，没有过期前压缩。
- **设计**：
  1. `cache_ttl` 的合法值加上 `"auto"`：`platform` 为 cron 等机器来源时解析为 5m，其余为 1h。配置缺省时的值仍是 `5m`，只有用户显式写 `auto` 才启用。这一项单独就有价值，也不依赖缓存时钟：人打字的会话里，思考超过 5 分钟就会缓存未命中，1h 档能减少这种未命中，代价是写入价格更高。
  2. 在 `agent/agent_init.py` 校验 `cache_ttl` 的地方放行 `auto`，并把解析出的实际档位挂到 agent 对象上，供 `anthropic_prompt_cache_policy` 使用。
- **验收**：`tests/agent/test_prompt_cache_ttl_auto.py`：`auto` 对 cron 解析为 5m、对 CLI 解析为 1h；配置缺省时仍是 `5m`；显式写 `5m` 或 `1h` 的行为与现状完全一致。
- **风险**：auto 选了 1h 档而会话其实是机速时，写入价格更高，读命中的好处却拿不到。所以它只是可选项。

#### AR-05 · 可恢复子代理（原 C1）｜L｜P3

- **裁决**（2026-12-12）：后排。存储用独立的 SQLite 文件，不并入 SessionDB。

- **上游参照**：`agent/subagents/resumable.py` 与 state.db 的 `resumable_subagents` 表。子代理非正常停止时落库，记录重建所需的 spec。`delegate_task(action='continue')` 跨 gateway 重启恢复。认领是跨进程的唯一闸门。`resumable_ttl_hours` 默认 48，`max_resumable` 默认 32。
- **不做的一半**：自动恢复（`delegation.auto_resume`）以及按停止原因细分的多种恢复模式。intellect 先只区分为「可恢复」与「已停止」。
- **intellect 现状**：`tools/delegate_tool.py` 的 `_active_subagents` 是进程内的 dict 加锁，进程一死就没了。`delegate_task` 没有 `action` 参数。`tools/delegation_persistence.py` 只有一张 `completions` 表，存的是完成通知文本，不是子代理状态。
- **设计**：
  1. 新建 `tools/delegation_store.py`，独立 SQLite 文件，放在 `get_intellect_home()` 下，不动 SessionDB。表 `resumable_subagents`：`subagent_id` 主键、`state`、`stop_cause`、`owner_pid`、`record_json`、`created_at`、`updated_at`、`expires_at`。`record_json` 存目标、上下文、toolsets、role、路由、`cwd`、worktree 路径、会话 id。
  2. `_run_single_child` 启动时写开始记录，结束时按退出原因写终态。人或父代理主动中断记为已停止；子进程崩溃记为可恢复。
  3. `delegate_task` 加 `action` 与 `subagent_id` 参数。`continue` 先用条件 UPDATE 认领，再用 `record_json` 和 `_build_child_agent` 重建，然后走 `_run_single_child`。
  4. gateway 与 CLI 启动时扫描 owner 已死的行并做 TTL 清理。
  5. 新配置键 `delegation.resumable_enabled`（默认 `false`）、`resumable_ttl_hours`（48）、`max_resumable`（32）。
- **验收**：`tests/tools/test_delegation_resumable.py`：模拟 owner 崩溃后表里有可恢复的行，且 `record_json` 能完整重建子代理的输入；第二次 `continue` 被认领互斥拒绝；过期的行被启动扫描清除；人为中断记为已停止且不可 continue。
- **风险**：`record_json` 里的路由信息要去掉密钥。worktree 子代理的目录可能已被删，恢复前先探测，失败就报错而不是静默。子代理会话若没有持久化，continue 会退化成从头重跑。

### 2.4 Web 检索（WE）

#### WE-01 · keyless 健壮性与访问门（原 C5，6 个修复取 3 个）｜S–M｜P1

- **上游参照**：`plugins/web/keyless_mcp.py` 在区间内的 6 个修复。
- **intellect 现状**：共享客户端是 `agent/web_keyless_mcp.py`（162 行）。环的选择在 `agent/web_search_registry.py`，rescue 在 `tools/web_tools.py` 的 `web_search_tool` 里。`web.keyless_fallback` 默认 `false`，是有意的隐私立场，不动。

| 上游修复 | 适用 | intellect 现状 | 要改的地方 |
|---|---|---|---|
| Exa 的 SSE 响应体按 UTF-8 解码，且只按换行切帧 | 是 | 用 httpx，默认按 UTF-8 解码，乱码问题应不存在，实施时用测试确认。但 `_unwrap_sse` 用 `str.splitlines()` 切帧，JSON 字符串里的 U+2028 等字符会被当成换行，把 `data:` 行切断 | `_unwrap_sse` |
| SSE 的 CR 终止符与声明的 charset | 是 | `splitlines()` 天然支持裸 CR。没有读 Content-Type 里声明的 charset | `_post_json`、`_unwrap_sse` |
| 402、5xx 与 Keenable 拒绝时切到下一家 | 否 | rescue 本来就对主路径抛出的任何异常触发，401、402、403 与 5xx 已在其中。没有可改之处 | 无 |
| 目标站点的 429 不走 keyless extract 环 | 否 | 没有环内 extract 故障转移，也没有「HTTP 状态来自 origin」的错误形态 | 无 |
| Exa 与 Keenable 的 origin 状态归一 | 否 | 同上 | 无 |
| Firecrawl 缓存体与最终 URL 配对；keyless 路径报告重定向目标 | 一半 | 没有 `tools/web_result_cache.py`，缓存部分不适用。keyless 的 `extract_keyless` 把 `sourceURL` 硬编码成请求的 URL，重定向门看不到真实目的地；keyed 路径有这个门 | `plugins/web/firecrawl/provider.py` |

- **设计**：
  1. `agent/web_keyless_mcp.py::_post_json`：按 Content-Type 声明的 charset 解码 `response.content`，没有声明就按 UTF-8。`_unwrap_sse` 只按 CRLF、CR、LF 切帧。解析成功但没有文本时，报明确的「no text content」，而不是「no payload」。
  2. 访问门上提到工具层。现状是两层不对称：SSRF 检查（`tools/url_safety.py::is_safe_url`）在 `tools/web_tools.py::web_extract_tool` 里对所有 URL、所有 provider 统一做；网站策略门（`tools/website_policy.py::check_website_access`）和对最终 URL 的复核只写在 Firecrawl provider 内部，Parallel、Exa、Keenable 的 keyed 与 keyless 路径都没有。只给 Firecrawl keyless 补一次是治标。改法：`web_extract_tool` 在分发前统一过策略门；各 provider 的结果统一带出最终 URL；工具层对最终 URL 再复核一次 SSRF 与策略。Firecrawl 的 keyless 路径相应地返回响应里的 `metadata.url`，而不是请求时的 URL。
  3. 不照搬上游的环内轮询。那意味着最多 N 次匿名请求，与「一次匿名 rescue」的隐私立场冲突。rescue 只修排除逻辑，见 WE-02。
- **验收**：`tests/agent/test_keyless_endpoints.py` 新增四条：`data:` 行的 JSON 里含 U+2028 时被正确解析；裸 CR 终止符；声明 `charset=gbk` 的响应体；无文本 envelope 的错误消息。`tests/tools/test_web_extract_policy_gate.py`：无论 configured 的是哪个 provider，被策略拦截的 URL 都不到达 provider；最终 URL 落在拦截范围时结果被拒。全部 mock 传输。
- **风险**：keyed 路径的重定向门依赖 Firecrawl 返回的 `metadata.url`，keyless 端点是否返回同样的字段，实施时要先抓一次真实响应确认（只在本地验证，不写进测试）。

#### WE-02 · keyless rescue 排除失效（新增，缺陷修复）｜S｜P1

- **现象**：`tools/web_tools.py` 在主搜索失败后调用 `get_keyless_provider("search", exclude=provider.name)`。主路径本身是 keyless 视图时，`provider.name` 是 `<名字>-keyless`，而 `get_keyless_provider` 拿它与 `_KEYLESS_ROUND_ROBIN` 里的裸名比较。排除永远不命中，rescue 可能再选回同一家刚失败的厂商。
- **依据**：读代码得出，尚未用测试复现。`KeylessProviderView.name` 返回 `f"{self._inner.name}-keyless"`。实施的第一步是写测试复现。
- **设计**：`get_keyless_provider` 的排除比较改为对内部 provider 的名字。`KeylessProviderView` 暴露 `inner_name`。
- **验收**：`tests/agent/test_keyless_pool.py` 新增：主路径是 keyless Firecrawl 且失败时，rescue 绝不返回 firecrawl-keyless。现有的主路径为 keyed 时的排除行为不变。

### 2.5 技能与插件（SK / PL）

#### SK-01 · skill lock（原 D3 的一半）｜M｜P2

- **裁决**（2026-12-12）：terminal 守卫做最小版，与锁同批；命令里出现 `intellect curator unlock` 时也强制审批。

- **上游参照**：提交 `91c51e04f4`。锁住一个技能后，任何写入路径都改不了它：`skill_manage` 拒绝所有变更动作；`write_file` 与 `patch` 拒绝指向锁定技能目录的路径；`terminal` 在审批之前、甚至在 yolo 模式下也拒绝写进锁定技能的命令。curator 不会自动归档锁定的技能。
- **intellect 现状**：只有 pin，语义是「curator 豁免」。agent 仍然可以改 pinned 技能，这是有意的，`AGENTS.md` 写明 patch、edit、write_file 对 pinned 技能放行。没有锁。
- **设计**：
  1. `.usage.json` 侧车加 `locked` 字段，由 `tools/skill_usage.py` 读写。`intellect curator` 加 `lock` 与 `unlock` 两个动词。
  2. pin 与锁的分工写进文档：pin 管自动流程，锁管所有写入路径。
  3. 第一阶段 enforcement：`skill_manage` 的变更动作拒绝；`tools/file_tools.py::_check_sensitive_path` 拒绝锁定技能目录与侧车文件的写入；curator 跳过。
  4. 终端守卫，与前三步同批做最小版：命令里出现被锁定技能的路径时，强制走审批，yolo 模式下也不放过。写在 Python 侧的审批检查里，不进 Rust 的正则层，因为需要解析路径。没有这一步，一条重定向命令就能写进锁定的技能，前三步给出的是假安全感。再补一条触发条件：命令里调用 `intellect curator unlock` 时同样强制审批。没有这一条，agent 可以用终端直接把锁解掉，前三步的拒绝都能绕过；上游也是这样做的。

     最小版有两个已知局限。其一是误报：只是读取被锁技能的命令，比如 cat 和 grep，也会弹审批。其二是漏报：先进到技能目录再写相对路径、运行时拼出来的路径、解压到技能目录，都识别不到。它挡的是无意的改动和 agent 自己的改动，不是防一个存心绕过的人。上游的 `tools/skill_lock.py` 解析 shell 语法（重定向目标、`cd`、环境变量、`find -delete`、解压、内联脚本），并且是硬拒绝，只对本地终端后端生效，锁记录读不出来时按全部上锁处理。锁要是安全边界时才需要做到那个程度。
- **验收**：`tests/tools/test_skill_lock.py`：锁定的技能被 `skill_manage` 的 patch、write、delete 拒绝；`write_file` 与 `patch` 指向锁定目录时被拒；terminal 执行写向锁定目录的命令时需要审批，yolo 模式下也需要；terminal 执行 `intellect curator unlock` 时同样需要审批；解锁后恢复；侧车损坏时只对自动流程失败关闭，不会冻结所有技能编辑。
- **风险**：与 pin 的语义容易混，靠文档和 CLI 输出里的状态区分。

#### SK-02 · 技能扫描规则与信任根对齐（原 D3 的另一半）｜S–M｜P3

- **裁决**（2026-12-12）：`TRUSTED_REPOS` 不扩充，只对齐扫描规则。

- **intellect 现状与上游的差距**：intellect 的 `tools/skills_guard.py` 是 963 行，`TRUSTED_REPOS` 有 4 个：`openai/skills`、`anthropics/skills`、`huggingface/skills`、`NVIDIA/skills`。上游同名文件是 1,215 行，`SCANNER_VERSION` 为 `skills-guard-v17`，`TRUSTED_REPOS` 有 10 个，多出的 6 个是 wandb、qdrant、pinecone-io、makenotion、Airtable、Shopify 的技能仓库，另有独立的 `tools/skills_guard_credentials.py`。两边同源但已分叉，不是简单的落后。

  两边的 `INSTALL_POLICY` 相同：来自信任仓库的技能即使有 high 级别的发现也允许安装，社区仓库在同样情况下会被拦。所以每加一个信任仓库都是放宽一道门。
- **设计**：
  1. 先做 diff：抽出两边的模式 id，分成 intellect 独有、上游独有、共有三类。
  2. 移植上游独有的模式及其测试。只移植，不覆盖 intellect 独有的部分。
  3. 加 `SCANNER_VERSION`，让扫描报告可以互相比较。
  4. `TRUSTED_REPOS` 不扩充（已裁决）。等确实需要从上游多出的 6 个仓库安装技能、并且被拦住时，再逐个评估后加。
- **验收**：每条移植的模式有一条命中测试和一条不命中测试，放在 `tests/tools/` 下现有的 skills guard 测试里。
- **风险**：新模式可能对 bundled 技能误报。移植后对 `skills/` 与 `optional-skills/` 全量扫一遍，零误报才合入。

#### PL-01 · 插件安装钉版与声明核对（原 D2，不建 catalog）｜M｜P2

- **裁决**（2026-12-12）：声明与实际不符时先告警。

- **上游参照**：catalog 条目强制 40 字符 commit SHA pin，loader 拒绝分支、tag 与短 SHA；SHA bump 须新 PR 复审；manifest 声明的 `capabilities` 与实际注册不符按安全问题处理。
- **不照搬**：catalog 本身、live refresh、kill list、review disclosure。这些都需要一个托管注册表。
- **intellect 现状**：`intellect_cli/plugins_cmd.py::_install_plugin_core` 用 `git clone --depth 1` 拉默认分支。`cmd_update` 是 `git pull --ff-only`。不记录来源 URL 与 commit，没有校验，也没有扫描。manifest 的 `kind` 分 standalone、backend、exclusive、platform。用户安装的插件靠 `plugins.enabled` 显式启用，这是现有的信任边界。
- **设计**：
  1. 安装支持 `<仓库>@<ref>`。clone 之后解析 `git rev-parse HEAD`，把来源 URL、commit、ref、安装时间记进 `get_intellect_home()/plugins/.plugin-sources.json`。
  2. `intellect plugins update <name>` 先显示旧 commit 与新 commit，确认后才移动。带 `@ref` 安装的插件是钉住的，没有 `--force` 不动。
  3. `intellect plugins list` 显示短 commit。HEAD 与记录不一致时标「已修改」。
  4. 声明核对：`PluginManager._load_plugin` 在 `register()` 之后，比较经 `ctx.register_tool` 实际注册的工具与 `plugin.yaml` 的 `provides_tools`。只在 manifest 声明了 `provides_tools` 时比较，不声明不告警。不一致时先告警（已裁决）。

     92 个捆绑插件的 manifest 里只有 `google_meet` 与 `spotify` 声明了 `provides_tools`，所以这项核对在起步时影响面很小，直接拒绝的理由不足。它的价值在第三方插件声明了却不符的情况。告警记成结构化日志，便于以后决定是否升级为拒绝。`provides_tools` 要同时写进插件编写文档，否则这项功能落地时基本是空的。
  5. 安装时复用 `tools/skills_guard.py` 的静态扫描，对插件目录出一份发现报告，只提示不拦截。这是上游 install scan 的对应物，不需要新写扫描器。
- **验收**：`tests/intellect_cli/test_plugins_pin.py`：`@sha` 安装会检出该 sha 并记录；update 没有强制选项时不移动钉住的插件；HEAD 与记录不一致时 list 标「已修改」；声明与实际不符时给出告警，未声明时不告警；安装一个含危险模式的 fixture 插件时会打印扫描发现。git 操作全部 mock。
- **风险**：来源记录文件在 home 下，备份与迁移工具（`intellect backup`）要把它带上。

#### PL-02 · qqbot 与 wecom_callback 补齐插件化（原 D1，改写）｜S–M｜P3

- **裁决**（2026-12-12）：做，排最后。它是纯结构调整，也是 20 项里最适合砍的一项：不打算继续给 core 瘦身的话，不做没有损失。

- **现状**：见 §一 第一行。这两个是 core 里仅剩的真实实现：`gateway/platforms/qqbot/` 是一个包（adapter、chunked_upload、crypto、keyboards、onboard、utils 等），`gateway/platforms/wecom_callback.py` 是 425 行。
- **设计**：按 P3-10 已有的模式迁移。实现移到 `plugins/platforms/qqbot/` 与 `plugins/platforms/wecom_callback/`，加 `kind: platform` 的 `plugin.yaml`。`gateway/platforms/` 下的原路径保留为真别名（`sys.modules[__name__] = _impl`），这样调用方的模块级导入与测试的 `monkeypatch.setattr` 都不用改。
- **验收**：现有适配器测试经别名原样通过。新增一条测试断言适配器经插件发现注册。
- **收益**：纯结构一致性。没有功能变化，所以排在 P3。

---

## 三、分期、依赖与门禁

### 3.1 批次

| 批次 | 任务 | 出口门 |
|---|---|---|
| 1 发布链 | RL-01、RL-02、RL-03 | 门-1 |
| 独立小批 | WE-01、WE-02、AR-02 | 无依赖，随时可插 |
| 2 质量门禁 | CI-04、CI-03、CI-02、CI-01、CI-05 | 门-2 |
| 3 Agent 运行时 | AR-01、AR-03 | 门-3 |
| 4 技能与插件 | SK-01、PL-01、SK-02 | 批次评审 |
| 后排 | AR-05、RL-04、PL-02、AR-04 | — |

排序理由：

- **发布链排第一**，因为问题有 CI 记录佐证，而且 RL-02 的门禁是后面所有批次的安全网。
- **CI-04 排在批次 2 的最前**，因为之后每个任务都会新增测试文件，权重文件要在每批次末重生成。
- **CI-03 与 CI-02 同批**，它们共用脚本抽取那一步。
- **CI-01 排在批次 3 之前**，这样 Agent 运行时的每个改动都会在快照 diff 里露出它对提示词和工具面的影响。
- **AR-01 与 AR-03 都改 `agent/conversation_loop.py`**，必须串行。

### 3.2 依赖

- RL-02 硬依赖 RL-01。
- CI-02 与 CI-03 共享脚本抽取。
- RL-04 依赖 RL-02 在晋级时维护的 `stable` 分支。它排在后排；若想少打开发布代码，可以紧随 RL-02 之后做。
- 其余任务之间没有依赖。

### 3.3 出口门

- **门-1**：在一个测试用的远端或分支上完整走一遍认领、门禁、晋级；再做一次 abandon 后重新认领；确认最终 tag 指向的 commit 上 `nix build` 通过，远端 `stable` 分支指向同一个 commit。
- **门-2**：所有 guard 在单 job 里跑通；快照在干净检出上重新渲染后字节一致；6 个分片的划分逐文件确定。
- **门-3**：默认开关下的行为与现状一致；开关打开后各任务的验收测试全绿；prompt surface 快照的 diff 只含预期的文本。

---

## 四、每项统一交付物

1. 实现。
2. 单测，只写行为契约。
3. 回退开关。能做成配置键的做成配置键，纯流程类的（RL-01、RL-02）以旧流程保留一个版本作为回退。
4. 文档。用户可见的行为写进 `website/docs`，开发约定写进 `AGENTS.md` 的对应章节。
5. 一包一提交。
6. 批次末的质量与安全评审，重点看认证面、竞态、锁与 pid 语义、非回环绑定、文件描述符与超时。

---

## 五、显式不做

| 不做的事 | 来源 | 理由 |
|---|---|---|
| 构建时版本注入 | A1 原样形态 | 见 RL-01 |
| 发布流水线的 waiver、lanes、canary | A2 原样形态 | 没有那个规模 |
| 审批随 turn hold | C2 的一半 | 上游当天回滚 |
| keep-alive warming 与路由学习 | C4 的一半 | 成本高，上游自己删了 idle warming |
| 缓存时钟与过期前压缩 | C4 的一半 | 初稿的触发时机拿不到收益，见 §九 R-01。要做需先验证 turn 之间的后台定时器 |
| 自动恢复子代理及其多种恢复模式 | C1 的一半 | 先做手动 continue |
| origin 状态归一、目标站 429 不走环 | C5 的 2 个修复 | intellect 没有环内 extract 故障转移 |
| keyless 环内多厂商轮询 | C5 第 3 个修复的原样形态 | 与「一次匿名 rescue」的隐私立场冲突 |
| left-core 迁移框架与独立 plugin-catalog | D1 原样形态 | 用仓内捆绑插件，没有存量迁移问题 |
| catalog 的 live refresh、kill list、review disclosure | D2 的一半 | 需要托管注册表 |
| 遥测显式 opt-in | D4 | 没有上报型遥测 |
| 配置支持地板 | D5 | 只有 13 个版本分支，不值得引入机制 |
| optional-skills 六个新分类同步 | 清单外 | 共 9 个技能，按需逐个移植并过 HARDLINE 标准 |
| 内存参考后端 | B2 的一部分 | 只有两个 SQLite 实现 |
| 审批硬止损 | AR-02 的延伸 | 等文案升级跑满一个发布版本，按带计数的拒绝日志再定 |
| 扫描类 workflow 进发布门禁 | RL-02 的延伸 | 扫描 job 成功只说明扫描跑完了；CodeQL 在推送密集时因 GitHub API 限流失败，见 §九 X-4 |
| 分支保护的必需检查 | CI-02 的延伸 | 会拒掉对 main 的直接推送，nix bot 的直推修复也会被挡 |
| `TRUSTED_REPOS` 扩充 | SK-02 的延伸 | 每加一个信任仓库都是放宽一道门 |
| PyPI 发布与 ACP registry 提交 | 线外，见 §九 X-6、X-7 | 单独立项；wheel 必须带 Rust 扩展，要按平台构建 |
| 空闲定时器的验证 | AR-04 的延伸 | 默认 5 分钟的空闲窗口很短，受益面小 |

---

## 六、裁决

### 6.1 已裁决（2026-12-12，按建议）

第一轮定下 7 项，第二轮定下 18 项，共 25 项，都已写回各任务的定义。

| # | 问题 | 裁决 |
|---|---|---|
| 1 | RL-01：确认不做构建时注入，改为单一事实源加机械化 bump | 确认 |
| 2 | RL-02：门禁失败是否允许豁免 | 不允许 |
| 3 | AR-01：缺参校验是影子起步还是直接强制 | 影子一个版本再翻 |
| 4 | RL-04：是否做 stable 通道，默认通道是否从 main 改掉 | 做可选通道，默认先不改 |
| 5 | AR-05：现在做还是后排；存储用独立 SQLite 还是并入 SessionDB | 后排；独立 SQLite |
| 6 | AR-04：`cache_ttl: auto` 是否成为默认 | 保持 `5m`，auto 可选。1h 档的写入价格更高 |
| 7 | AR-02 与 AR-03 的默认值：断路阈值取 3、恢复梯取 5 轮是否合适，是否默认开启 | 断路默认开；恢复梯默认 5 轮，cron 关闭 |

### 6.2 第二轮裁决（2026-12-12，按建议）

原待定的 18 项已全部定下。第二轮先逐项对着代码和 CI 记录核对，其中 4 项的结论与初稿的建议不同（#10、#14、#24、#25），4 项的结论不变但做法有补充（#11、#17、#18、#22）。核对记录见 §九 9.7。

| # | 问题 | 裁决 |
|---|---|---|
| 8 | RL-02：门禁包含哪些 job | 先取三条：测试 6 分片、nix、产物构建与冒烟。CI-02 落地后把合并后的 guard job 作为第四条加进来 |
| 9 | RL-02：最终 tag 如何镜像到 gitee | `release_semver.py` 的 `mirror` 子命令在本地推。推之前确认 gitee 的 main 已包含目标 commit |
| 10 | RL-03：升级支持范围 | 最近 12 个月内的全部 SemVer tag，不足 3 个时取最近 3 个（与初稿不同） |
| 11 | CI-01：surface 矩阵 | cli 两个模型族、telegram、discord、cron，加一个叶子子代理，共 6 个；其余 16 个平台的提示用哈希摘要覆盖 |
| 12 | CI-01：快照测试怎么进 CI | 进测试分片，和其他测试一样跑；不加 CODEOWNERS；排在 CI-04 之后 |
| 13 | CI-02：是否顺带引入分支保护 | 不引入。见本节末尾的注 |
| 14 | CI-03：用 justfile 还是扩 Makefile | 扩 Makefile，不引入 justfile（与初稿不同） |
| 15 | CI-04：权重文件入库，`test_durations.json` 移出跟踪 | 是 |
| 16 | CI-05：首条切片选会话存取还是 kanban | 会话存取。kanban 不走这两个后端，现在不是可选项 |
| 17 | AR-01：是否对齐混合批次 | 对齐，挂在 AR-01 的同一个开关下，翻默认值时一起生效 |
| 18 | SK-01：terminal 守卫做到什么程度 | 最小版，与锁同批；命令里出现 `intellect curator unlock` 时也强制审批 |
| 19 | SK-02：`TRUSTED_REPOS` 是否扩充，扩到哪些 | 不扩充，只对齐扫描规则 |
| 20 | PL-01：声明与实际不符时告警还是拒绝 | 告警，并把 `provides_tools` 写进插件编写文档 |
| 21 | PL-02：是否做 | 做，排最后 |
| 22 | AR-02：是否加硬止损，即触发后跳过 guardian 直接拒绝 | 不加。每次 smart 拒绝都记一条带连续计数的日志，跑满一个发布版本后按数据再议 |
| 23 | AR-04：是否为过期前压缩做一次空闲定时器的验证 | 先不做 |
| 24 | RL-02：CodeQL 与 Security Scan 是否纳入门禁 | 不纳入。失败原因是 GitHub API 限流，不是 SARIF 上传（与初稿不同） |
| 25 | SemVer 是否发 PyPI | 现在不发，也不提交 ACP registry。清单从未提交过，已核实。把「PyPI 发布」登记为计划外的待定任务；pip 更新路径的小修复并入 RL-03（与初稿不同） |

**#13 的注。** 两个与直接推送兼容的可选项不在本计划内，是否执行由维护者自行决定，不做也不影响任何任务。

- 在 GitHub 上给 main 加一条只禁 force-push 和删除的规则。它不影响直接推送，但要打开「对管理员也生效」，否则对仓库所有者是空操作。gitee 那边不要做，那里有 force-with-lease 收敛的流程。
- 给 `v*` tag 加一条创建规则，限制谁能创建版本 tag，让「只有晋级 job 能产生最终 tag」由平台保证。

分支保护解决不了「红了没人知道」。那需要的是失败通知，不在本计划里。

### 6.3 沿自上一份文档、未纳入本计划的裁决

1. memory provider 是否跟随上游出核。上游 8 个全部出核，intellect 的政策是既有的保留。不纳入本计划，建议维持现行政策。
2. WebUI 对标基准是否改为 Desktop 信息架构加 Webapp。这是独立的分析任务，不纳入本计划。
3. 依赖钉版是否从范围约束收紧为 `==`。与 `AGENTS.md` 现行的 `>=floor,<next_major` 政策冲突，需要单独裁决，不纳入本计划。

---

## 七、未核实项

第一轮评审和第二轮核对各关闭了一批未核实项，结论记在 §九。仍未核实的如下。

- ~~GitHub App token 推 tag 能否触发下游 workflow（RL-02 的关键假设）~~。**已由门-1 演练实测回答（2026-12-12）**：不能。晋级 job 用组织级 App token（mint 成功）推送 v0.7.4 tag + stable 后，gitee-release.yml 与 docker-publish.yml 均未触发；兜底手动 dispatch 完成了发布。连带发现：CI 里用 `GITHUB_TOKEN` 创建的 GitHub Release 同样不触发 `release: types: [published]` 事件（v0.7.4 的 docker 镜像最终经用户凭据重发布事件补齐）。RL-02 的后继改进（晋级 job 用 App token 创建 Release 或显式 dispatch 下游）登记为遗留建议。
- 各 provider 的 extract 结果是否都带得出最终 URL。Parallel、Exa、Keenable 的返回结构没有逐个读，Firecrawl 的 keyless 端点是否返回 `metadata.url` 也没有抓过真实响应。WE-01 第 2 步依赖这一点。
- WE-02 尚未用测试复现，目前只有读代码的结论。
- intellect 流式文本累积的准确属性名（AR-03「已有文本不进梯子」守卫的锚点）。
- `build_skills_system_prompt` 在空白 `INTELLECT_HOME` 下的行为，以及是否有现成的「同步 bundled 技能到 home」函数（CI-01 渲染器可能要自己拷）。
- `agent/tool_executor.py` 与 `conversation_loop.py` 的职责分界，只读了后者一侧。
- 叶子子代理的提示是否确实与主会话不同，即 CI-01 的第 6 个 surface。现在只从 `build_system_prompt_parts` 按已加载工具裁剪指导段的结构推断，没有实际渲染对比。
- CodeQL 在 2026-11-26、27 的 8 次 main 推送失败里，日志确认是 GitHub API 限流的有 5 次；其余 3 次没有取到可读的错误行。dependabot PR 上的失败原因没有查。
- RL-03 第 4 步里，`recommended_update_command_for_method("pip")` 用什么本地证据判定「不是从 PyPI 安装」没有定，实施时先确认有没有这样的证据。
- CI-02 第 4 步要钉的 codeql-action commit SHA，以及 v3 是否仍在维护，实施时核对。
- 后排的四项（AR-05、RL-04、PL-02、AR-04），加上批次 4 的 SK-02 和 CI-05，只核对了事实，没有深审设计。

---

## 八、对变化总览文档的更正

写本计划时核实出三处事实错误，已在 `2026-12-12-hermes-v0.20.6-v1.0.2-change-review.md` 里改掉：

1. §5.2 第 6 条：intellect 的平台适配器早已是捆绑插件，不是「仍在 core 里」。
2. §3.1：上游的「审批随 turn hold」在引入当天被回滚，HEAD 上不存在。
3. §7：keyless 的 6 个修复里有 3 个不用移植。2 个不适用，1 个（402 与 5xx 切下一家）intellect 现状已满足。

---

## 九、评审与核对记录（2026-12-12）

评审对象是本计划的初稿。做法是先验证初稿里的承重假设，再逐项审设计。验证只读代码、CI 记录和两个远端的状态，没有运行任何测试。9.1 至 9.6 是第一轮的记录，其中列为待定的项（#8 至 #25）已在 9.7 的第二轮核对里全部定下。

**结论**：方向成立。初稿有两处设计缺陷和三处说过头的论据，全部出自初稿自己的推理，已在本次修订中改掉。修订后可以进入批次 1 的细化。

### 9.1 设计缺陷

| ID | 级别 | 位置 | 发现 | 处理 |
|---|---|---|---|---|
| R-01 | P1 | AR-04 | 「过期前压缩」的触发时机拿不到收益。初稿设计成下一 turn 进入时判断缓存是否已过期，那时缓存已冷，压缩自己就要按冷读付大前缀的价格。上游的收益来自在过期之前、用户空闲时触发 | 时钟与过期前压缩暂缓。AR-04 缩为 `auto` 档位，规模 M 降为 S，移到后排。是否做空闲定时器的验证列为待定 #23 |
| R-02 | P1 | WE-01 | 访问门只给 Firecrawl 的 keyless 路径补一次，是治标。实际结构是：SSRF 检查在 `web_extract_tool` 里对所有 provider 统一做，网站策略门和对最终 URL 的复核只写在 Firecrawl provider 内部 | 访问门上提到 `web_extract_tool`，统一做策略门与最终 URL 复核 |

### 9.2 论据说过头

| ID | 级别 | 位置 | 发现 | 处理 |
|---|---|---|---|---|
| R-03 | P1 | §0、RL-01 | 「每个发版提交的 nix 哈希都是旧的」只从 v0.7.4 起成立，v0.7.1 至 v0.7.3 的发版提交不碰 npm 文件。「bot 刷错、人工再修」不成立，两边算出的是同一个哈希。「v0.7.4 的 tag 指向坏提交」没有发生，v0.7.4 至今没有 tag | 改用 CI 记录作证据：发版提交 `f870a6f` 上只有 `Nix` 是红的。两边哈希一致反过来成了 RL-01 第 2 步的依据 |
| R-04 | P2 | AR-02 | 把断路器的收益说大了。上游的实现只改拒绝文案，触发之后每次仍然调用 guardian LLM | 写明是文案升级；计数表加封顶；硬止损列为待定 #22 |
| R-05 | P2 | WE-01 | 第 3 个修复在 intellect 没有可改之处。rescue 本来就对主路径抛出的任何异常触发 | 改为不适用。6 个修复取 3 个 |

### 9.3 遗漏与收紧

| ID | 级别 | 位置 | 发现 | 处理 |
|---|---|---|---|---|
| R-06 | P2 | RL-02 | 本地脚本的校验可以被绕过，能推 tag 的人不必经过它。认领一个 nix 哈希还没刷新的 commit 会白跑一轮门禁 | 晋级 job 自己复核三件事；认领加一条 lockfile 与 `nix/tui.nix` 的新旧比较；认领 tag 只推 GitHub |
| R-07 | P2 | AR-03 | 梯子的等待没有计入墙钟预算 | 加第四个条件与对应的验收。暂时性子集由「以实际枚举为准」改成四个具体成员 |
| R-08 | P2 | CI-02 | main 没有分支保护，聚合门做出来没有消费者 | 去掉聚合门，规模 M 降为 S–M。是否引入分支保护列为待定 #13 |
| R-09 | P2 | SK-01 | 没有终端守卫的锁，一条重定向命令就能绕过 | 终端守卫的最小版改为与锁同批。待定 #18 的建议相应修改 |
| R-10 | P3 | RL-01 | 载体表会漏掉以后新增的载体 | 一致性测试加一条发现式检查 |
| R-11 | P3 | RL-03 | 只看入口函数自身，会漏掉被调函数里的惰性导入 | 沿调用图走一层 |
| R-12 | P3 | CI-01 | CODEOWNERS 对单人仓库没有意义。本机与 CI 的 Python 小版本不同会让快照字节不一致 | 去掉 CODEOWNERS；补钉 `platform` 模块与版本信息。待定 #12 的建议相应修改 |
| R-13 | P3 | PL-01 | 缺安装时的静态扫描。声明核对在 manifest 没声明 `provides_tools` 时会误报 | 复用 `skills_guard` 做扫描；只在声明时比较 |
| R-14 | P3 | CI-04 | 两个测试文件在耗时缓存里正好是 600 秒，那是超时被杀的值 | 记入风险，实施前先查清这两个文件 |

### 9.4 评审关闭的未核实项

| 原未核实项 | 结论 |
|---|---|
| 分支保护里的 required check 名单 | 没有分支保护，也没有 ruleset。API 返回 `Branch not protected` |
| bot 刷新的 nix 哈希为什么又被人工改了一次 | 没有改过。`8424eaf` 与 `6aabfca` 是两条并行分支，各自把哈希刷成同一个值 |
| 压缩器是否有失败后的冷却字段 | 有，与上游同名：`awaiting_real_usage_after_compression`、`_summary_failure_cooldown_until` |
| `FailoverReason` 的暂时性成员 | `rate_limit`、`overloaded`、`server_error`、`timeout` |
| `_INTELLECT_CORE_TOOLS` 的条目数 | 48 |
| httpx 是否默认按 UTF-8 解码 | 不再依赖。WE-01 第 1 步改成显式解码 `response.content` |
| AR-01 的接入点会不会漏掉 agent 级工具 | 不会。`todo`、`memory` 等在 `handle_function_call` 内部被拦截，它是所有工具调用的必经点 |
| 两个冒烟 job 是否在发布之后 | 是。`smoke-test` 与 `smoke-test-release` 都依赖 `publish-github-release` |

### 9.5 线外发现

这几条不是本计划引入的，评审时顺带查到。

| ID | 发现 | 影响 |
|---|---|---|
| X-1 | PyPI 上没有 `intellect-agent`。JSON 接口与 simple 索引都返回 404。`acp_registry/agent.json` 的 `uvx` 钉 `intellect-agent[acp]==0.7.4` 与 `recommended_update_command` 给 pip 用户的升级提示，都指向这个不存在的包 | 已裁决（#25），见 9.7 |
| X-2 | main 没有分支保护。所有 CI 检查都是提示性的，红了不拦截任何推送或合并 | 见 R-08；已裁决不引入（#13） |
| X-3 | `Build Skills Index` 定时任务在 12 月 2 日到 9 日连续失败，12 月 10 日起恢复成功。期间没有任何机制提醒 | X-2 的一个实例。已自愈，不需要处理 |
| X-4 | `CodeQL` 在 `f870a6f` 上变红，与代码无关。第一轮记成「SARIF 上传失败」，第二轮核对日志后更正为 GitHub API 限流，见 9.7 | 已裁决不纳入门禁（#24） |

### 9.6 评审没有覆盖的

- 没有运行测试。R-14 提到的两个 600 秒文件没有复现。
- 后排五项与 CI-05 只核对了事实，设计没有深审。
- RL-02 的 GitHub App token 能否触发下游 workflow，是文档层面的推断，没有实测。

### 9.7 第二轮核对（2026-12-12）

对象是原待定的 18 项。做法与第一轮相同，逐项对着代码、CI 记录和两个远端核对，没有运行任何测试。核对后 18 项全部定下，裁决见 §六。

**与初稿的建议不同的 4 项**

| # | 初稿的建议 | 核对到的事实 | 改为 |
|---|---|---|---|
| 10 | 升级支持范围取最近 3 个 SemVer 版本 | 仓库一共只有 9 个 tag，最近 3 个集中在 8 天里，之后两个月没有发版。五个更新入口函数体内的导入在 9 个 tag 上完全相同 | 最近 12 个月内的全部 tag，不少于 3 个 |
| 14 | 新建 justfile | `just` 没有装在开发机上，CI 里也没有。`Makefile` 已有一个只做 `cargo check` 的 `check` 目标。没有任何地方调用 make | 扩 Makefile |
| 24 | 等 CodeQL 的 SARIF 上传稳定后再纳入 | 失败原因是 GitHub API 限流，推送密集时反复出现，每周的定时扫描是绿的。扫描 job 成功不代表没有告警 | 不纳入，不设前提 |
| 25 | 先确认 ACP 清单是否已提交 | 上游 registry 仓库里没有 `intellect-agent`，也没有相关 PR。整条 pip 更新路径都假定包在 PyPI 上 | 现在不发 PyPI，小修复并入 RL-03 |

**做法有补充的 4 项**：#11 加叶子子代理与平台提示的哈希摘要；#17 明确挂在 AR-01 的同一个开关下；#18 加 `intellect curator unlock` 这条触发条件；#22 要求每次 smart 拒绝都记带计数的日志。

**更正的事实**

| 位置 | 原文 | 更正 |
|---|---|---|
| 9.5 X-4、RL-02 风险项 | CodeQL 因 SARIF 上传失败而红 | GitHub API 限流。8 次 main 推送失败里日志确认的有 5 次，含 `f870a6f` 那次，它随后报的是 `Maximum retry attempts exhausted (4), aborting database upload` |
| CI-03 现状 | `Makefile` 只有安装目标 | 有 Rust 构建目标和一个 `check` 目标 |
| SK-02 现状 | `TRUSTED_REPOS` 只有 2 个 | 有 4 个，多出 `huggingface/skills` 与 `NVIDIA/skills` |
| §七 | 把 SK-02 列在后排 | §3.1 列在批次 4，以后者为准 |

**第二轮新增的线外发现**

| ID | 发现 | 去向 |
|---|---|---|
| X-5 | `codeql.yml` 里三个 `github/codeql-action` 步骤用的是 `@v3` 浮动 tag，没有按仓库政策钉 commit SHA。CI 日志在警告 v3 依赖的 Node 20 运行时已被弃用 | CI-02 第 4 步 |
| X-6 | 整条 pip 更新路径假定 `intellect-agent` 在 PyPI 上，并另外尝试升级 `intellect_community_core`。两个包都不在 PyPI 上，这条路走不通。只影响没有 `.git` 目录、也没有安装方式戳的安装 | RL-03 第 4 步 |
| X-7 | `acp_registry/agent.json` 从未提交给 ACP registry。上游仓库里没有这个目录，文件树里没有相关路径，也没有相关 PR。网站文档已写明 registry 条目尚未可用，所以清单只是一份待提交的稿子 | #25 |
| X-8 | 开发机上没有装 nix，RL-01 第 2 步在发版前本地刷新 nix 哈希总是跳过 | 已写进 RL-01，nix 哈希靠 RL-02 的认领校验兜底 |

**登记为计划外的待定任务**

- PyPI 发布。Rust 扩展是必需的运行时依赖，wheel 必须带原生扩展，要按平台和架构分别构建。现有的 Publish to PyPI workflow 只在 ubuntu 上用 setuptools 打包，按 pyproject 的注释判断打出来的 wheel 不含 Rust 扩展，这一点没有实测。等发布门上线后再评估，它可以作为门禁的一条接进去。
- 失败通知。Build Skills Index 连红 8 天没有任何提醒（X-3），分支保护解决不了这个。

**第二轮没有覆盖的**

- 没有运行任何测试。
- CodeQL 的 8 次 main 推送失败里，有 3 次没有取到可读的错误行；dependabot PR 上的失败原因没有查。
- 上游 registry 的 PR 搜索只按「intellect」匹配标题和正文，没有用其他关键词复查。

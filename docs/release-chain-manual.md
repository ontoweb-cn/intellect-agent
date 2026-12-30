# 发布链 — 用户手册

面向仓库维护者。发布一条新版本（SemVer，如 v0.7.5）时用到的全部操作：改版本号、认领、门禁、晋级、镜像到 Gitee，以及 `intellect update` 对旧安装的承诺。

## 1. 改版本号（一条命令改全部载体）

入口：`python scripts/release_semver.py plan --bump patch` / `apply --bump patch`。

操作与预期：
- `plan` 只打印：每个载体文件的旧值 → 新值。不改任何文件。
- 目标版本两种给法：`--bump patch`（相对当前版本进一格，每运行一次就再进一格）或 `--to 0.7.5`（绝对目标，对同一目标重复运行是安全的空操作）。
- `apply` 把全部载体改写为目标版本号（pyproject、Rust 两个文件、uv.lock 与 Cargo.lock 的自身条目、六个 npm 文件、镜像 tag、k8s 清单、ACP 清单、两份文档），然后：本机装了 nix 时自动运行 `nix run .#fix-lockfiles -- --apply` 刷新 TUI 哈希并报告；没装 nix 时提示跳过（哈希由发布门的认领校验兜底）。
- `apply` 不提交。维护者检查后自行提交为一个发版提交。
- 改写按「定位 → 替换 → 校验恰好改了预期次数」进行，任何一个载体没有找到目标模式即报错退出，不做半截改写（已改的文件保留；用同一 `--to` 重跑即可续完，已一致的载体自动跳过）。

错误路径：
- 任一载体定位失败：报错列出文件与期望模式，退出码非零。
- 版本号不是 X.Y.Z 三段格式：拒绝。

## 2. 版本号一致性是谁在保证

入口：`scripts/run_tests.sh tests/scripts/test_version_carriers.py`；CI 上同一测试随测试分片跑。

预期：
- 仓库里每个载体记录的版本号都等于 `pyproject.toml` 的版本号，不一致时测试变红并列出全部差异文件。
- 发现式检查：全仓搜索当前版本号字符串，出现在载体表之外的文件会让测试变红（防止以后新增载体漏登记）。已知的例外在白名单里：构建产物 `intellect_agent.egg-info/`、内部规划文档 `docs/plans/`、自带版本号的第三方文件 `webui/quartz/_quartz/package-lock.json`、发布工具自身（两个脚本）和 `tests/`。载体文件本身不参与发现扫描，所以 uv.lock 里第三方恰好同号的条目不受影响。

## 3. 认领一个发布（rc 认领发布门）

入口：`python scripts/release_semver.py claim --commit <sha>`。

操作与预期：
- 四项校验全过才创建认领：该提交在远端 main 历史里；版本载体一致；工作区干净；该提交上 `ui-tui/package-lock.json` 不比 `nix/tui.nix` 新（nix 哈希已刷新的结构性检查）。
- 通过后创建附注标签 `rc.<N>-v<X.Y.Z>`（N 从 1 递进），只推送到 GitHub。推送触发发布门 workflow。
- 同一版本同时只允许一个未决认领；已有未决认领时拒绝。
- `status` 列出未决认领；`abandon --tag rc.<N>-v<X.Y.Z>` 写一个 `abandoned-rc.<N>-v<X.Y.Z>` 标记并删除 rc 标签，之后同版本可重新认领。

错误路径（各自拒绝认领并说明原因）：提交不在远端 main；载体不一致；工作区脏；npm 文件比 nix 哈希新；已有未决认领；提交上读不到版本号。

## 4. 发布门（CI 强制检查）

入口：GitHub Actions 的 `Release Gate` workflow，由 `rc.*-v*` 标签推送触发。

预期：
- 三条门禁：完整测试（6 个分片）、nix 构建（含 TUI 哈希校验）、产物构建 + wheel 冒烟（复用发布产物流水线，只构建不发布）。
- 全部成功后晋级：复核认领（提交在远端 main、版本号与提交一致、无其他未决认领），然后在该提交上创建附注标签 `v<X.Y.Z>` 并推送，同时把远端 `stable` 分支指到同一提交。
- 晋级创建 final tag 后，同一 Promote job 会立即在 main 上运行 `python scripts/audit_updater_surface.py --write` 并自动提交 `tests/fixtures/updater_surface.json`（新 tag 已进入更新器支持窗口）；若该步失败，Promote 会报错，需在 main 上手工执行并推送。
- 门禁失败不晋级、不可豁免；重跑失败 job 不算豁免。真失败在 main 上修好后放弃当前认领、重新认领。
- rc 标签不匹配任何发布流水线的触发模式，不会发布产物。
- 宿主架构与 macOS runner：`gitee-release.yml` 的 `build-platform`（darwin）固定在 `macos-15`（arm64），因为独立发行包内的 venv 与 Node 运行时按 arm64 构建；`build-installers`（DMG 仅用 `hdiutil` 打包预构建产物）与 `smoke-test`（Intel 上验证 universal2 wheel 的 x86_64 slice，arm64 slice 由 arm64 上的 `build-platform` venv 导入验证）固定使用 `macos-15-intel`。GitHub 托管 macOS arm64 容量紧张时任务排队 15 分钟即被取消（annotation：`The job was not acquired by Runner of type hosted…`），这不是代码失败：按「重跑失败 job」规则 `gh run rerun <run-id> --failed` 重试即可（复用已成功产物）；只有 `build-platform` 仍依赖 arm64 runner。
- 认领期间不要向 `main` 推送会修改 `.github/workflows/*` 的提交。Promote 用 `GITHUB_TOKEN` 在 claim 提交上创建 final tag；若此时 `main` 已包含更新的 workflow 文件，GitHub 会以 `refusing to allow a GitHub App to create or update workflow … without workflows permission` 拒绝该 tag 推送（v0.7.6 的 rc.1 即此场景：`bb17f91` 修改了 `gitee-release.yml`，而 rc.1 指向更旧的 `a35c384`）。这不是门禁失败：确认门禁全部通过后 `abandon` 当前认领，在新 `main` HEAD 上重新 `claim`（rc.2 指向 `bb17f91`，tag 树与 main 一致即成功）；纯文档或不改 workflow 的提交不受影响。
- Docker 镜像补发（`docker-publish.yml` 的 `workflow_dispatch -f tag=vX.Y.Z`）、`gitee-release.yml` 实跑、Gitee Go 核验/开通、GitHub App / Docker Hub secrets 配置，见发布收尾手册 `docs/v075-release-completion-manual.md`。

## 5. 镜像最终版本到 Gitee

入口：`python scripts/release_semver.py mirror --tag v<X.Y.Z>`（本地执行）。

预期：
- 晋级完成后，维护者在本机运行。脚本核对 GitHub 上该标签存在且是附注标签、Gitee 的 main 已包含该提交，然后推送标签到 Gitee。
- Gitee 的 main 落后时会拒绝并提示先推 main。
- （RL-04 落地后）同一命令把 `stable` 分支一并镜像。

## 6. 旧安装的更新承诺（更新器兼容面）

入口：`intellect update` / `intellect update --check`。

预期：
- 正在运行的旧版本执行 `intellect update` 时，更新脚本会读取仓库新代码里的一组固定入口（更新命令本体、检查、pip 路径、ZIP 兜底）。这些入口用到的模块名和函数名被一份提交进仓库的清单冻结（`tests/fixtures/updater_surface.json`）；重命名或移动它们之前必须保留兼容别名，否则所有旧版本的更新都会中断。
- 清单由 `python scripts/audit_updater_surface.py` 生成，覆盖最近 12 个月内的全部发布标签（不足 3 个时取最近 3 个）。`tests/ci/test_updater_surface.py` 逐项验证清单里的模块可导入、名字存在；全部跳过即失败。
- 晋级 final tag 时 release-gate 的 Promote job 会自动重生成并提交该清单；若自动步骤失败或手工创建 tag，请在 main 上运行 `python scripts/audit_updater_surface.py --write` 并提交。Tests job 显式抓取 tags（`fetch-tags: true`），避免无 tag 的浅检出使窗口检查空通过。
- 支持范围以清单记录的标签集合为准，悄悄缩小支持范围会让测试变红。
- 已知局限：旧版本里的动态导入（`importlib.import_module`）静态审计覆盖不到，写进 runbook。

## 7. pip 安装的更新行为

入口：`intellect update`（非 git、无安装方式戳的安装，走 pip 路径）；`intellect update --check`；各处给出的「推荐升级命令」。

预期：
- 执行升级前先查 PyPI。查不到这个包的发布版本（未发布或网络失败）时，不执行任何升级命令，改为说明情况并建议从源码安装渠道更新。
- 查得到版本时行为与以前一致（已是最新照常提示，有新版照常执行对应包管理器的升级命令）。
- 推荐升级命令：uv tool 安装保持 `uv tool upgrade intellect-agent`；其余无法确认安装来源的情况推荐 `intellect update`（它会自行路由到正确路径），不再给出指向 PyPI 的裸命令。

错误路径：
- PyPI 查询失败/包不存在：退出码非零，不执行升级。
- 升级命令本身失败：退出码非零（与现状一致）。

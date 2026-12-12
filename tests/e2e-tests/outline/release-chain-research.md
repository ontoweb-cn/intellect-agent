# 发布链批次（release-chain）— 调研（步骤 1）

Date: 2026-12-12
Module: release-chain（RL-01 版本载体、RL-02 rc 发布门、RL-03 更新器兼容面）
Scope source: `docs/plans/2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md` §二 2.1、§3.3 门-1、§六 全部裁决。

## 目标范围

1. RL-01：`scripts/version_carriers.py`（载体表 + 一致性/发现检查 + 改写）、`scripts/release_semver.py` 的 `plan`/`apply`、`tests/scripts/test_version_carriers.py`。
2. RL-02：`release_semver.py` 的 `claim`/`status`/`abandon`/`mirror`、`.github/workflows/release-gate.yml`、`tests.yml` 与 `gitee-release.yml` 加 `workflow_call`、`tests/scripts/test_release_gate.py`。
3. RL-03：`scripts/audit_updater_surface.py`、`tests/fixtures/updater_surface.json`、`tests/ci/test_updater_surface.py`、`_cmd_update_pip` 与 `recommended_update_command_for_method("pip")` 修正。

## 代码定位（file:line）

### release.py 现有工具（RL-01/02 沿用其惯例，不改动它）

- `scripts/release.py:34-41`：`REPO_ROOT`、`PYPROJECT_FILE`、`ACP_REGISTRY_MANIFEST` 常量。
- `scripts/release.py:1419/1432`：`git()`/`git_result()` 帮手；`:1462` `get_current_version()`（tomllib 读 pyproject）；`:1476` `bump_version()`；`:2059-2072` 附注 tag + `push origin HEAD --tags`。
- `scripts/release.py:1498-1538`：`update_version_files` 只覆盖 4 类载体（pyproject、Cargo.toml、`_EXPECTED_RUST_CORE_VERSION`、ACP manifest）。CalVer 专用。
- 测试惯例：`tests/scripts/test_release_acp_registry.py:18-32` — `importlib.util.spec_from_file_location` + monkeypatch `REPO_ROOT` 到临时树。`tests/ci/` 不存在，本批新建。

### 版本载体（以发版提交 f870a6f 的 19 文件为准，归四类）

- Python/Rust：`pyproject.toml`、`rust-core/Cargo.toml`、`rust-core/Cargo.lock`（intellect-community-core 条目）、`uv.lock`（intellect-agent 条目）、`intellect_community_core/__init__.py`、`acp_registry/agent.json`（version 与 uvx 钉两处）。
- Node：根、`ui-tui/`、`website/` 三处 `package.json` + `package-lock.json`。
- 容器：`Dockerfile`、`docker-compose.yml`、`packaging/docker/docker-compose.example.yml`、`deploy/k8s/intellect-agent-allinone.yaml`、`deploy/k8s/intellect-agent-lyf.yaml`。
- 文档：`docs/packaging/docker.md`、`docs/architecture/rust-python-interaction.md`。
- `intellect_cli/__init__.py` 的 `__version__` 字面量不在发版提交里（运行时 auto-read pyproject），发现式检查会命中它 → 白名单处理。
- `docs/packaging/maintainer-release.md:11-17` 的载体表已过时（6 行 vs 实际 19 文件；列了 `intellect_cli/__init__.py` 与 `artifacts.yaml`——后者 v0.7.4 提交未动）。差异写进手册与报告。

### CI 复用点（RL-02）

- `tests.yml:83-181`：`build-rust-ext` → `test`（matrix slice 1-6，跑 `scripts/run_tests_parallel.py --slice N/6`，装 wheel 后 `sync_rust_extension.sh`）→ `save-durations`（`if: always() && github.ref == 'refs/heads/main'`，被 workflow_call 调用时自动跳过）。无 `workflow_call` 触发，需加。
- `gitee-release.yml:8-29`：`on.push.tags = ['v20*','v[0-9]*.*']` + `workflow_dispatch`；`env.RELEASE_TAG`（:29）；构建 job 用 `ref: ${{ env.RELEASE_TAG }}` 检出（:39）。`publish-github-release`（:182）发布 GitHub Release；`smoke-test`（:259）只消费 artifacts，可离发布运行；`smoke-test-release`（:321）依赖已发布的 Release，门禁里必须跳过。无 `workflow_call`，需加 `publish` 输入。
- `nix.yml:31-`：`./.github/actions/nix-setup`（cachix）+ `nix flake check` / `nix build`（Linux only，目前 `continue-on-error: true`——门禁版不能带）。
- `nix-lockfile-fix.yml:58-73`：App token 模式 — `actions/create-github-app-token@64ab729a`（v3.3.0）+ `secrets.APP_ID`/`APP_PRIVATE_KEY`，checkout 带 token，`git push origin HEAD:main`。晋级 job 照此推最终 tag（`GITHUB_TOKEN` 推的 tag 不触发下游 workflow）。
- `flake.nix` → `nix/packages.nix`、`nix/checks.nix`；`nix run .#fix-lockfiles -- --apply` 刷 `nix/tui.nix:7` 的 `fetchNpmDeps` 哈希。`nix/intellect-agent.nix:137` 版本直接读 pyproject。
- tag 触发面：`rc.1-v0.7.5` 不匹配 `v20*`、`v[0-9]*.*`、`v*`、`v20*`（fnmatch 验证进测试）。

### 更新器兼容面（RL-03）

- 五个入口：`intellect_cli/main.py` `cmd_update`、`_cmd_update_impl`、`_cmd_update_check`、`_cmd_update_pip`、`_update_via_zip`。自 v0.6.5 起位置未变（v0.5.0 时在别处）。
- 惰性导入来源四模块：`intellect_cli.config`（5 名）、`intellect_cli.banner`（`check_via_pypi`）、`intellect_cli.backup`（2 名）、`intellect_constants`（2 名）+ `intellect_cli.__version__`。
- 9 个 tag 的函数体内导入各 43 条、并集 43 条（AST 实测，见计划 §六 #10）；被调函数层未统计——审计脚本按计划走一层调用图。
- `_cmd_update_pip`（:9042-9124）：无 PyPI 可达性检查，直接跑升级命令并再升级 `intellect_community_core`。`check_via_pypi()`（`intellect_cli/banner.py:185`）返回 0/1/None。`recommended_update_command_for_method("pip")`（`intellect_cli/config.py:396-411`）无条件给 PyPI 命令。
- 相关测试：`tests/intellect_cli/test_uv_tool_update.py`（命令形状断言，:99-146 的 recommended 期望、:150-311 的 `_cmd_update_pip` 形状——修后需补 `check_via_pypi` patch）、`test_banner_pip_update.py`、`test_managed_installs.py`。

## 真实运行库 / UI 可观测面

- 本模块没有浏览器页面。用户等价操作面 = 本地脚本（`python scripts/release_semver.py …`）与 GitHub Actions 页面。
- 证据形式：脚本/探针的文本输出落 `results/`，workflow 的验证走静态 YAML 检查 + fnmatch 断言（真触发留到门-1 在测试远端演练，不在本批）。
- R6 注记：`apply` 的全载体改写只在临时克隆上演示验证，不在真仓库执行（发版动作用户保留）。

## 环境基线

- 分支 `feat/release-chain-batch1`（自 main `dc0370c` 切出）。
- `.venv` Python 3.12.13（与 CI 一致，3.14 首建后重建）；Rust 扩展 maturin develop --release 构建并 `sync_rust_extension.sh` 同步，导入验证通过。
- 本机无 nix、无 just；有 uv 0.11.8、cargo、maturin（homebrew）。uv index 走 aliyun（tuna 403 规避）。
- 测试：`scripts/run_tests.sh tests/scripts/... tests/ci/... tests/intellect_cli/...`。

## 风险与约束

- 真仓库上不执行 `apply`/`claim` 的破坏性路径（tag 只在临时克隆里验证）。
- `gitee-release.yml` 加 `workflow_call` 不得改变现有 tag-push 行为（`env.RELEASE_TAG` 兼容三种事件）。
- App token 能否触发下游 workflow 未实测（计划 §七 已登记）；门-1 演练时验证。
- 不新增依赖；全部 stdlib。

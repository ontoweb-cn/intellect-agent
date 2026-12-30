# post-release-ci-review-fixes — 项目记忆（评审整改）

- 日期：2026-12-30
- 评审报告：`tests/e2e-tests/reports/REVIEW-post-release-ci-gates-2026-12-30.md`
- 整改报告：`tests/e2e-tests/reports/REPORT-post-release-ci-review-fixes-2026-12-30.md`
- 整改提交：`20487e7`（代码/CI/测试/Cargo/文档/脱敏证据）；收尾为仅 `.md` 提交
- 基线：`8d5c4d5`；`v0.7.5` tag/Release/`stable` 未变

## 复跑口令

```bash
# Python 定向（7 文件，当前 107 tests）
scripts/run_tests.sh tests/ci/test_updater_surface.py tests/scripts/test_version_carriers.py \
  tests/scripts/test_release_gate.py tests/gateway/test_control_socket_hardening.py \
  tests/gateway/test_control_socket.py tests/gateway/test_control_socket_drain.py \
  tests/test_lint_config.py -- -q
git checkout -- test_durations.json

# 静态
.venv/bin/ruff check gateway/control_socket.py tests/gateway/test_control_socket_hardening.py \
  tests/ci/test_updater_surface.py tests/scripts/test_release_gate.py
.venv/bin/python scripts/check-windows-footguns.py --all
.venv/bin/python - <<'PY'  # YAML/bash 语法校验 release-gate step
import yaml, pathlib, subprocess
wf = yaml.safe_load(pathlib.Path('.github/workflows/release-gate.yml').read_text())
step = [s for s in wf['jobs']['promote']['steps'] if s.get('name') == 'Refresh updater surface fixture for the final tag'][0]
p = pathlib.Path('/tmp/refresh.sh'); p.write_text(step['run']); print(subprocess.run(['bash','-n',str(p)]).returncode)
PY

# Rust
cd rust-core && cargo metadata --locked --format-version 1 --no-deps >/dev/null \
  && cargo deny check \
  && cargo test --no-default-features -- --test-threads=1
# cargo audit 本地可复用 cargo-deny 缓存快照：-d ~/.cargo/advisory-dbs/advisory-db-* --no-fetch --stale
```

## 事实与陷阱

- **晋级后 fixture 自动刷新已内置**：`.github/workflows/release-gate.yml` 的 Promote job 在推 final tag/stable 后，fetch `origin/main --tags`、checkout `main`、运行 `python3 scripts/audit_updater_surface.py --write`（仅改 `tests/fixtures/updater_surface.json` 才提交，3 次 push 重试；App 未配置时输出 notice）。真实 rc 晋级首次执行尚待验证；失败时手工按手册 §3.2 刷新。
- **该步骤在 promote runner 用系统 python3**：没有项目 venv，`--write` 末尾的 current-tree 导入检查会打印导入失败（informational，退出码 0）；脚本把输出重定向并只 grep `support window|frozen|✓ wrote`；生成本身只用 stdlib + git。本地模拟必须提供 `GITHUB_SHA`（commit message 使用），Actions 环境天然有。
- **Tests 支持窗口检查必须显式抓 tags**：`tests.yml` 的 `test` job checkout 已加 `fetch-tags: true`（`fetch-depth` 仍为默认 1；`+refs/tags/*:refs/tags/*` 在浅拉下也可用，tag 的 tree 可 `git show`）；`test_updater_surface.py` 现对空窗口与最近 `min_tags` 个 tag 做断言，无 tag 会失败而非空通过。新增静态测试在 `tests/scripts/test_release_gate.py`。
- **`test_release_gate.py` 有一条硬约束**：`assert "continue-on-error" not in release-gate.yml`；给 release-gate 加步骤不能用 continue-on-error，否则该测试会失败。
- **控制 socket 边界未改**：`_peer_allowed` 在缺 `os.getuid` 或调用抛异常时仍 fail-open；Windows 上控制 socket 的保护依赖 `INTELLECT_HOME` 目录 ACL；手册 §4.4 已写明。Windows 实机验证仍待做。
- **`getuid()` 抛异常测试新增**：hardening 文件现 7 tests；控制 socket 三文件合计 50 tests（不再是最早的 49）。
- **`serde_json` 最低版本**：`rust-core/Cargo.toml` 现为 `serde_json = "1.0.157"`（Cargo caret），`Cargo.lock` 仍 1.0.157 未变；改 Cargo.toml 会触发 Rust CI。
- **证据日志脱敏**：`/Users/<user>` → `<HOME>`、`/opt/homebrew/bin/maturin` → `maturin`、`/opt/homebrew/bin/` → `<PATH>/`；共 41 份 `.log`（12 份既有被修改）。`.gitignore` 增加 `!tests/e2e-tests/results/post-release-ci-gates/*.log`，不再用 `git add -f`；`git check-ignore -v` 应显示 `!` 例外。
- **日志提交仍会触发 Tests/Lint**（`.log` 不在 `paths-ignore`）：本批合并为一次提交 `20487e7`；`.md` 收尾不触发三门禁。不要把 `.log` 更新拆成多次提交。
- **报告计数修正**：旧报告原写「共 23 条」实际 20（A4+B5+C6+D5）；D4 最终干净快照改用 `.md`（`post-D4-final-git-state.md`），旧 `.log` 仅作 `0dbad38` 历史快照。
- **报告链接/版本载体**：`docs/` 手册不能写当前版本字面量（会被 carrier discovery 误报）；`tests/e2e-tests/` 被跳过。本批 `docs/post-release-ci-gates-manual.md` 仍无当前版本字面量。

## 远端验收（`20487e7`）

- Tests `52760160508` success（6m38s，6 shards + 辅助 jobs）
- Lint `52760160575` success（41s，5/5 jobs）
- Rust CI `52760160578` success（3m30s，5/5 jobs）
- 最终干净状态：`20487e7`（快照 `post-D4-final-git-state.md`）；收尾仅 `.md` 提交不触发三门禁。

## 遗留

- Windows 控制 socket ACL/命名管道强化（P2-3 / R6-2）。
- `unsafe-libyaml`（RUSTSEC-2024-0449）迁移（P3-6）。
- 首次真实 rc 晋级验证 release-gate 自动刷新步骤（R6-1）。

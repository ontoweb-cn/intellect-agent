# 发布链批次 — 项目记忆（步骤 9）

- 日期：2026-12-12；分支 `feat/release-chain-batch1`（自 main `dc0370c`）
- 计划：`docs/plans/2026-12-12-intellect-improvement-plan-from-hermes-v1.0.2.md` 批次 1
- 报告：`tests/e2e-tests/reports/REPORT-release-chain-2026-12-12.md`

## 复跑口令（一句话回归）

```bash
scripts/run_tests.sh tests/scripts tests/ci tests/intellect_cli/test_pip_update_pypi_guard.py \
  tests/intellect_cli/test_uv_tool_update.py tests/intellect_cli/test_cmd_update.py \
  tests/intellect_cli/test_pip_install_detection.py tests/intellect_cli/test_managed_installs.py
```

## 事实与陷阱

- **CLI 语义**：`release_semver.py apply --bump` 每运行一次相对当前版本进一格；重跑安全的是 `apply --to X.Y.Z`（E2E 抓到的缺陷：初版手册把两者混为「幂等」）。
- **远端注解标签不可覆盖**：同名字标签的新注解对象 push 会被拒；E2E 演练时要先清 bare 远端旧标签，否则 abandon/claim 的 push 会「莫名失败」（回滚是干净的：本地标签自动删除）。
- **git refspec 不支持 `[]` 通配**：`refs/tags/v[0-9]*:refs/tags/v[0-9]*` 直接 fatal，只能 `refs/tags/v*`。
- **YAML 的 `on:` 被解析为布尔键** `True`（YAML 1.1）：测试里用 `_on(wf)` helper。
- **`pytest.raises(SystemExit, match=...)` 匹配的是退出码不是消息**：要断言 die() 文案得用 capsys。
- **同秒提交使 freshness 规则失效**：git 时间戳按秒；测试里用 `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` 钉到未来日期。
- **`from pkg import submodule` 型冻结项**：check 必须用 `__import__(m, fromlist=[attr])` 才会真正导入子模块并挂属性；`fromlist=["*"]` 不行。
- **`intellect_constants` 不能模块级 re-export gateway.restart 的常量**（环：gateway.restart → intellect_cli.config → intellect_constants）；用 PEP 562 模块 `__getattr__` 惰性 shim。
- **verify-promotion 会把远端 v* 标签 force 拉到本地**：演练机上残留的 final 标签会让 status 把 rc 判成已决——判定语义是「有同一提交的 final tag 即已决」，权威复核永远先同步远端。
- **环境**：`.venv` 必须 Python 3.12（`uv sync --frozen --extra all --python 3.12`）+ `cd rust-core && maturin develop --release` + `scripts/sync_rust_extension.sh`；uv index 用 aliyun（tuna 403）。
- **克隆 E2E 的假失败**：临时克隆只有已提交内容——新脚本/测试/workflow 要手动覆盖进去；gate 静态测试在克隆里失败 = workflow 文件未带过去，不是回归。
- **晋级后置步骤（v0.7.5 实例）**：final tag 生成后新 tag 进入 12 个月支持窗口，`tests/ci/test_updater_surface.py::test_fixture_covers_the_support_window` 会在 main 上失败；需 `scripts/audit_updater_surface.py --write` 刷新 `tests/fixtures/updater_surface.json` 并提交（详见 `post-release-ci-gates-memory.md`）。

## 未竟事项

- 门-1 演练（测试远端 + App token 触发链实测）未做，见报告 R6-1。
- `test_durations.json` 仍在跟踪（CI-04 处理）；本批运行更新了它的耗时条目。
- lint 存量 6 项（config.py f-string/MappingProxyType）非本批引入，未动。

# TC-RLC-08 — 推荐升级命令路由（RL-03）

目的：uv tool 安装保持 `uv tool upgrade intellect-agent`；其余 pip 分类返回 `intellect update`。前置：mock。优先级：P2；关联手册 §7 / D-RLC-08。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | test_uv_tool_update.py、test_pip_install_detection.py、test_pip_update_pypi_guard.py 的路由断言 | 全绿（含回归注记：旧期望 PyPI 命令系有意变更） | `results/release-chain/step8-regression.log` |

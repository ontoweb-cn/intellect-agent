# TC-HRH-A — R-06 二轮：owner 失效、后台任务、真实多进程

截图目录：无（CLI/gateway/多进程，日志归 `tests/e2e-tests/results/hermes-ref-hardening/`）。关联手册 §1；隔离：临时 INTELLECT_HOME、临时端口/进程；不触碰真实 `~/.intellect`/系统服务。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-A1 | marker 写 owner_pid 后分别模拟 owner 存活/死亡/SIGKILL；旧 marker 无 owner | 存活→draining；死亡→不活跃（可清理）；旧 marker 按原时间/epoch/max-age；死 owner 不阻止新 update drain | pytest |
| TC-HRH-A2 | update request / CLI / supervisor fan-out 带 owner | owner 透传并记录；参数非法错误；legacy 兼容 | pytest |
| TC-HRH-A3 | drain 活跃派发 `/background`、`/review` 等 | 新工作被拒绝；已有任务继续；查询/审批/stop 仍可用 | pytest |
| TC-HRH-A4 | 已运行后台工作任务 + shutdown/update drain | drain 等待后台任务完成（timeout 内），超时才取消；status 暴露活跃数量；现有 background 测试通过 | pytest |
| TC-HRH-A5 | 真实 gateway 子进程 + 真实 CLI drain/status/cancel | 真实 control socket 返回 via=control-socket；status 展示；gateway 进程存活；cancel 恢复 | 脚本日志 |
| TC-HRH-A6 | 真实两代 gateway 重启 + updater SIGKILL | 重启后新 gateway 不被 drain 卡住（正常清理）；强杀 updater 后 marker 自动失效，新 gateway 接受工作 | 脚本日志 |

> 执行结果见报告 §2；真实多进程脚本与输出归档于 `results/hermes-ref-hardening/`。

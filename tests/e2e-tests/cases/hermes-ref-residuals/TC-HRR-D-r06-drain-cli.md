# TC-HRR-D — R-06 残留：CLI/update drain 与 cron ticker 暂停

截图目录：无（CLI/gateway 协议，离线测试；不启动真实 gateway/服务）。关联手册 §4；隔离：tmp_path marker/control socket。

| 用例 | 前置/数据 | 操作 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-D1 | 临时 control socket（或 fake） | `gateway drain` → `gateway drain-cancel` | drain-request 生效，marker 活跃，输出/JSON 状态；cancel 清除恢复；幂等 | pytest |
| TC-HRR-D2 | 无 control socket | `gateway drain` / `gateway drain-cancel` | 回退 marker 读写并提示；不误报 | pytest |
| TC-HRR-D3 | 活跃/非活跃 marker | `gateway status` | 活跃显示 principal/reason/expires；非活跃保持原输出 | pytest |
| TC-HRR-D4 | fake running gateway/control socket；mock restart | update 重启前/后、已有 drain、gateway_mode、异常路径 | 请求 updater drain 并在 finally 清理；已有 drain 不误取消；gateway_mode 不写外部 marker；异常不阻断 | pytest |
| TC-HRR-D5 | 临时 marker；stop_event；mock `cron_tick` | 运行 cron ticker/可测试循环 | drain 活跃时不 tick；cancel 后恢复；stop 正常退出 | pytest |
| TC-HRR-D6 | 既有 R-06 测试 | 运行 `test_control_socket_drain.py` 等 | 15 条及 gateway 回归全绿 | pytest |

> 执行：`scripts/run_tests.sh tests/gateway/test_control_socket_drain.py tests/intellect_cli/test_gateway*.py ... -- -q`。

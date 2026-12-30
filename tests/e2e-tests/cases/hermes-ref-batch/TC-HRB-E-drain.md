# TC-HRB-E — R-06 control socket drain/status

截图目录：无（R6：本地 socket 协议/gateway，离线测试）。
前置依赖：临时 home/control socket 路径；`tests/gateway/test_control_socket_drain.py`。
隔离声明：临时目录；不启动真实外部平台。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-E1 | identify/status | 旧字段保留；status 新增 draining/drain_requested/drain | 单元测试 |
| TC-HRB-E2 | drain-request | 写 marker、幂等、新 turn 被拒；in-flight 完成 | 单元测试 |
| TC-HRB-E3 | drain-cancel | 清 marker、恢复接单；重复 cancel 幂等 | 单元测试 |
| TC-HRB-E4 | 预置/过期 marker、重建实例 | 新实例识别 draining；过期/epoch 不匹配失效；不永久锁死 | 单元测试 |
| TC-HRB-E5 | 缺参/未知 op/非法 JSON | 返回错误 JSON；状态不变 | 单元测试 |

> 执行：`scripts/run_tests.sh tests/gateway/test_control_socket_drain.py -- -q`，15 passed；gateway 回归 106 passed（agent 记录）。

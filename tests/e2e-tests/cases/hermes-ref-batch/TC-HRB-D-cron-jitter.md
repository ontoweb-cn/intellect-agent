# TC-HRB-D — R-05 cron jitter/spread

截图目录：无（R6：调度器后端，离线测试）。
前置依赖：临时 cron 目录；固定时间；`tests/cron/test_cron_jitter.py`。
隔离声明：`tmp_path`/临时 `INTELLECT_HOME`；不执行真实任务。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-D1 | 无 jitter/0 | 到点即 due，不延迟 | 单元测试 |
| TC-HRB-D2 | 设置 jitter，检查 offset 前后 | offset 前被 hold；offset 后到期 | 单元测试 |
| TC-HRB-D3 | 同 job/slot 重复扫描/重建 | 偏移相同（跨重启稳定） | 单元测试 |
| TC-HRB-D4 | overdue 与 grace 边界 | offset 不超过 catch-up 窗口，不被误判 missed | 单元测试 |
| TC-HRB-D5 | 手动 trigger、越界/非整数输入 | 手动不延迟；0..3600 之外拒绝 | 单元测试 |

> 执行：`scripts/run_tests.sh tests/cron/test_cron_jitter.py -- -q`，29 passed；cron 回归 451 passed（agent 记录）。

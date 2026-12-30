# TC-HRR-C — R-05 残留：`intellect cron` CLI `--jitter-seconds`

截图目录：无（CLI，离线 tmp home）。关联手册 §3；隔离：临时 `INTELLECT_HOME`。

| 用例 | 前置/数据 | 操作 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-C1 | 空 cron 目录 | `cron create "0 9 * * *" "digest" --jitter-seconds 300`（真实 parser/函数） | 成功；job `jitter_seconds=300`；输出含 Jitter/next run | pytest |
| TC-HRR-C2 | 已有 job | edit 300 → edit 0 → edit 省略 | 字段 300 → 清除 → 保持原值 | pytest |
| TC-HRR-C3 | 已有 job | `--jitter-seconds abc` / `-1` / `3601` | argparse 或工具校验报错，不落盘，原 job 不变 | pytest |
| TC-HRR-C4 | 默认创建 + cron list | 不带 flag 创建；list | 不写 jitter 字段；list 显示已设置 jitter；既有 cron 测试全绿 | pytest |

> 执行：`scripts/run_tests.sh tests/intellect_cli/test_cron.py tests/cron/test_cron_jitter.py ... -- -q`。

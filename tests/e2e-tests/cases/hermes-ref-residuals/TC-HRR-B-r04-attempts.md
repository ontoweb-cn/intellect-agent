# TC-HRR-B — R-04 残留：attempt fail-closed 与 blocked 分支

截图目录：无（后端执行器，离线测试）。关联手册 §2；隔离：fake agent/SessionDB（tmp_path）。

| 用例 | 前置/数据 | 操作 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-B1 | fake SessionDB，`record_tool_attempt` 抛错 | 真实顺序工具执行路径 | handler 未调用；返回“工具未启动/attempt 写入失败”错误 JSON；无未捕获异常 | 断言 |
| TC-HRR-B2 | 同上，真实并发路径 | `execute_tool_calls_concurrent` | handler 未调用；results 补齐；worker 清理正常；无悬挂 attempt | 断言 |
| TC-HRR-B3 | agent 无 `_session_db` | 正常工具调用 | 工具正常执行，不写 attempt，不报错 | 断言 |
| TC-HRR-B4 | plugin block / guardrail block / Tool Search probe | 真实顺序/并发执行路径 | 未执行、不写 attempt；正常调用写并完成 | 断言 DB 行数 |
| TC-HRR-B5 | 既有恢复提示/一次性通知 | 运行既有 `test_tool_attempts.py` 与邻近回归 | 全部通过；finish 失败只 warning | pytest |

> 执行：`scripts/run_tests.sh tests/agent/test_tool_attempts.py ... -- -q`（最终结果见报告）。

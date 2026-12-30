# TC-HRB-C — R-04 工具 attempt 与重试安全

截图目录：无（R6：SessionDB/gateway 后端，离线测试）。
前置依赖：临时 SessionDB；`tests/agent/test_tool_attempts.py`；既有 tool executor/resume 回归。
隔离声明：`tmp_path`；不调用真实工具服务。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-C1 | 记录 attempt → 查未解决 → 完成 | 状态 started/finished；完成后未解决为空；重复完成幂等 | 单元测试 |
| TC-HRB-C2 | 两会话 attempt；生成 resume note | 会话隔离；note 含工具名与“先检查再重试”；通知后不再重复 | 单元测试 |
| TC-HRB-C3 | 执行路径（代码位置） | 仅非 blocked 分支在 handler 前记录并在返回后完成；并发/顺序均覆盖 | 代码审阅 + 既有 executor 测试 |
| TC-HRB-C4 | 无 `_session_db` agent | helper 返回 None，不抛异常、不改变工具结果 | 单元测试 |
| TC-HRB-C5 | 既有 resume/executor/guardrail 回归 | 无 attempt 时原提示文本不变；87 个相关测试通过 | 回归 |

> 执行：`scripts/run_tests.sh tests/agent/test_tool_attempts.py -- -q`（5 passed）；相邻回归 4 文件 87 passed。

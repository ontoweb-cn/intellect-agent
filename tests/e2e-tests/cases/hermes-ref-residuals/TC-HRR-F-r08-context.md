# TC-HRR-F — R-08 残留：每 API 快照、第三方 summary、feasibility outcome

截图目录：无（context engine 契约，离线测试）。关联手册 §6；隔离：fake agent/RecordingEngine。

| 用例 | 前置/数据 | 操作 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-F1 | RecordingEngine + fake agent，无工具调用 | `run_conversation` | 1 次 snapshot：phase=turn_start、api_call_number=1；无 secrets | pytest |
| TC-HRR-F2 | fake agent 先 tool_call 再 final | 同一轮内工具循环 | 2 次 snapshot：turn_start + api_call（编号 1/2）；第二次 message_count 增加；hook 异常不影响循环 | pytest |
| TC-HRR-F3 | RecordingEngine 无 `_last_summary_text`，覆写 `get_last_compaction_summary`；异常/非字符串变体 | `compress_context` | outcome.summary/chars 正确；异常/非法回退；旧属性兼容 | pytest |
| TC-HRR-F4 | 强制 feasibility 非 ValueError 异常 | 首次 `compress_context` | 压缩仍成功；outcome.feasibility_error 脱敏有界；正常为 None；ValueError 仍抛出 | pytest |
| TC-HRR-F5 | 既有 26 条契约测试 + context/compression 回归 | 全跑 | 默认引擎零成本、既有 outcome 语义保持 | pytest |

> 执行：`scripts/run_tests.sh tests/agent/test_context_engine_contract.py ... -- -q`。

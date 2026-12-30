# TC-HRH-C — R-04 二轮：attempt 前移与直接调用覆盖

截图目录：无（执行器，离线测试）。关联手册 §3；隔离：fake agent/SessionDB，tmp_path。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-C1 | 顺序路径 attempt 写失败；正常调用 | 写失败：handler/回调/checkpoint/activity 均未发生，返回 tool not started；正常：attempt 先于回调/checkpoint | pytest |
| TC-HRH-C2 | 并发路径写失败/blocked | 写失败调用无 checkpoint/回调、返回错误、worker 清理正常；blocked/probe 不写 attempt | pytest |
| TC-HRH-C3 | execute_code 内嵌直接 `handle_function_call` | 每次嵌套调用写 attempt（真实底层工具名）；写失败该调用不执行；父 execute_code 不重复记录；blocked/校验失败不记录 | pytest |
| TC-HRH-C4 | 无 agent 上下文直接调用 + Tool Search 解包 + 邻近回归 | 无上下文不崩溃不记录；不重复记录；既有 106/91/27 回归全绿 | pytest |

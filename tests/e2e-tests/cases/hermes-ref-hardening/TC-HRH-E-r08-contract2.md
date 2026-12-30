# TC-HRH-E — R-08 二轮：retry/fallback 快照与 outcome 语义

截图目录：无（context engine，离线测试）。关联手册 §5；隔离：fake agent/RecordingEngine。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-E1 | 同一 API 调用触发 retry | 每次实际请求前发快照；attempt_number 递增、api_call_number 不变；未实际请求的 guard 不发 | pytest |
| TC-HRH-E2 | provider fallback 后实际请求 | fallback 后发快照，attempt_number 递增；hook 异常不影响重试/回退 | pytest |
| TC-HRH-E3 | feasibility 非致命异常 + 成功压缩 | compression 继续、performed=true、success=false、feasibility_error 脱敏有界；正常/abort/fallback 语义合理 | pytest |
| TC-HRH-E4 | feasibility ValueError | 仍 raise ValueError；抛出前发失败 outcome（performed=false/success=false/aborted=true/tokens/messages 不变）；hook 异常不掩盖 ValueError | pytest |
| TC-HRH-E5 | 既有 context/compression 回归 | 40+19+178 及压缩回归全绿 | pytest |

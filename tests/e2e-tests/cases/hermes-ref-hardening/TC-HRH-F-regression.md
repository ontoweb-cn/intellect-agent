# TC-HRH-F — 回归与总检

| 用例 | 操作/命令 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-F1 | 本批新增/修改 + 前置 R-02–R-08 相关回归合并 | 全部通过 | 报告 §2 |
| TC-HRH-F2 | R-06 真实多进程脚本、R-02 loopback 脚本、R-07 浏览器回归 | 通过并归档证据 | `results/hermes-ref-hardening/` |
| TC-HRH-F3 | `node --check`、`py_compile`、`git diff --check`、还原 `test_durations.json`、清理进程/临时文件 | 通过 | 报告 §4/§6 |

# TC-HRR-G — 回归与总检

截图目录：见 `tests/e2e-tests/results/hermes-ref-residuals/`。

| 用例 | 目的 | 操作/命令 | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-G1 | 各子任务新增/修改测试 | 见大纲组 A–F | 全部通过 | 报告 §3 |
| TC-HRR-G2 | 既有 R-02–R-08 与邻近回归 | 各子任务列出的回归 + 合并后重点回归 | 0 failed | 报告 §3 |
| TC-HRR-G3 | 语法检查 | `node --check webui/static/sessions.js`；Python 修改文件 `py_compile` | 通过 | 报告 |
| TC-HRR-G4 | 卫生与终检 | `git diff --check`；还原 `test_durations.json`；检查未提交/未动无关文件 | 通过 | 报告 §4 |

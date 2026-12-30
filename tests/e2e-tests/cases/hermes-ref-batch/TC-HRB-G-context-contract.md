# TC-HRB-G — R-08 context engine 快照/压缩结果契约

截图目录：无（R6：context engine 后端契约，离线测试）。
前置依赖：自定义 ContextEngine 子类记录调用；`tests/agent/test_context_engine_contract.py`。
隔离声明：临时会话/内存对象；不访问真实模型。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-G1 | 默认内置引擎运行压缩/对话 | 无行为变化、无额外构造开销（走 engine_overrides_hook 跳过） | 单元测试/回归 |
| TC-HRB-G2 | 自定义子类记录 `on_turn_snapshot` | 每轮 preflight 后/首个 API 前一次；字段完整、无原文/密钥 | 单元测试 |
| TC-HRB-G3 | 自定义子类记录 `on_compaction_outcome` | 成功/失败/abort/锁跳过均通知；字段含 performed/token/原因/trigger | 单元测试 |
| TC-HRB-G4 | 子类钩子抛异常 | 主流程正常；不改变后续上下文/压缩行为 | 单元测试 |

> 执行：`scripts/run_tests.sh tests/agent/test_context_engine_contract.py -- -q`，26 passed；直接相关回归 135 passed（agent 记录，个别环境超时已记入 R6）。

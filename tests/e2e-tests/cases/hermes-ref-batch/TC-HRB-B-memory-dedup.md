# TC-HRB-B — R-03 memory 去重与版本

截图目录：无（R6：后端 memory 工具/provider 桥，离线测试）。
前置依赖：临时 memory store；fake memory provider；`tests/agent/test_memory_write_bridge.py`。
隔离声明：`tmp_path`，不写真实 `~/.intellect`。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-B1 | 重复单 add | `success=True, unchanged=True`；provider 不收到第二次通知 | 单元测试 |
| TC-HRB-B2 | batch 混合重复 add / 新 add / replace | 整批成功；`unchanged_operations` 含重复索引；仅新变更通知 | 单元测试 |
| TC-HRB-B3 | 超限/失败/拒绝操作 | 不通知 provider | 单元测试 |
| TC-HRB-B4 | 同内容/不同内容写入 | `scope_version` 稳定 16 位哈希；metadata 保留 task/tool 字段 | 单元测试 |
| TC-HRB-B5 | 并发 helper 路径 `_invoke_tool_body` | 成功变更按目标 target 通知；重复/失败不通知 | 单元测试 |

> 执行：`scripts/run_tests.sh tests/agent/test_memory_write_bridge.py -- -q`，23 passed。

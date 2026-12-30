# TC-HRB-A — R-02 MCP OAuth server URL 绑定

截图目录：无（R6：后端接口，离线单元测试为证据）。
前置依赖：`.venv`；临时 `INTELLECT_HOME`；测试文件 `tests/tools/test_mcp_oauth_resource_binding.py`。
隔离声明：pytest `tmp_path`，不写真实 `~/.intellect`、不联网。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRB-A1 | 以 URL 构造 storage，写入/读取 token | token JSON 带 `intellect_resource`；同 URL 返回 token | 单元测试 |
| TC-HRB-A2 | 存入 URL1 后以 URL2 读取 | 返回 None、warning、文件保留；重新登录写入后可读 | 单元测试 |
| TC-HRB-A3 | 旧 token 文件（无 resource）首次读取 | 成功读取并就地补写当前 URL，保留过期字段/mtime 语义 | 单元测试 |
| TC-HRB-A4 | 大小写/默认端口/尾斜杠/fragment；无 URL 构造 | 规范化后等价；无 URL 保持旧行为 | 单元测试 |
| TC-HRB-A5 | `build_oauth_auth` / `_build_provider` 创建 storage | 传入 server_url（mock 验证） | 单元测试 |

> 执行：`scripts/run_tests.sh tests/tools/test_mcp_oauth_resource_binding.py -- -q`，35 passed。

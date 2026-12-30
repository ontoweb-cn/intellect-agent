# TC-HRR-A — R-02 残留：client/meta 绑定与 mcp_config 接线

截图目录：无（后端/CLI，离线测试）。关联手册 §1；隔离：临时 `INTELLECT_HOME`/`mcp-tokens`，不访问真实网络/OAuth。

| 用例 | 前置/数据 | 操作（pytest/真实函数） | 预期结果 | 输出 |
|---|---|---|---|---|
| TC-HRR-A1 | 临时 mcp-tokens；伪造 OAuthClientInformationFull | `set_client_info` → 同 URL `get_client_info` → 不同 URL `get_client_info` | 写 `intellect_resource`；同 URL 返回；不同 URL 返回 None + warning，文件保留 | 断言 + caplog |
| TC-HRR-A2 | 伪造 OAuthMetadata | `save_oauth_metadata` → 同/不同 URL `load_oauth_metadata` | 写 resource；不匹配返回 None 且文件保留 | 断言 |
| TC-HRR-A3 | 无 resource 旧 client/meta JSON；unbound storage；`_maybe_preregister_client` | 首次读取 adopt、损坏文件、unbound 读写、预注册 client 写入 | 旧文件补写 resource；损坏忽略；unbound 不写不 adopt 且兼容；预注册带 resource | 断言文件 |
| TC-HRR-A4 | 绑定 URL1 的 token 文件 | `_oauth_tokens_present(name, url)` 分别传 URL1/URL2/legacy | URL1 True、URL2 False、legacy True | 断言 |
| TC-HRR-A5 | mock probe；配置 URL2，token 绑定 URL1 | `cmd_mcp_login`；以及同 URL 真 token 场景 | URL2 不报 false success，提示未获取 token；URL1 正常成功 | stdout 断言 |
| TC-HRR-A6 | mock probe 成功/失败；mock token 存在/缺失 | `cmd_mcp_add --auth oauth` | 无匹配 token 的 false-success 不保存 `auth: oauth`；probe 失败“仍保存”且无 token 时去掉 `auth: oauth`；有 token 正常保存 | config/stdout 断言 |

> 执行：`scripts/run_tests.sh tests/tools/test_mcp_oauth_resource_binding.py tests/intellect_cli/test_mcp_config.py ... -- -q`（最终结果见报告）。

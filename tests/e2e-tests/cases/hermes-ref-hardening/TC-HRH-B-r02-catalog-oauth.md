# TC-HRH-B — R-02 二轮：catalog auth 时点、login 闭环、loopback OAuth

截图目录：无（CLI/OAuth，测试日志与脚本归 `results/hermes-ref-hardening/`）。关联手册 §2；隔离：tmp_path/loopback HTTP/临时端口，不访问公网/真实凭据。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-B1 | catalog OAuth 安装：probe 失败/无 tools/false-success/匹配 token/URL 不匹配 token | 无匹配 token 不持久化 `auth: oauth` 并提示 login；匹配 token 保留；后续其他 auth 路径不变 | pytest |
| TC-HRH-B2 | URL server 无 auth 标记执行 `mcp login`；失败/非 OAuth CLI 拒绝 | 成功取得匹配 token 后补写 `auth: oauth`；失败不写；不适用场景仍拒绝 | pytest |
| TC-HRH-B3 | loopback 真实 HTTP OAuth：metadata/DCR/authorize redirect/token/refresh；token 保存与 URL 变更 | 真实 HTTP 协议完成授权；token 带 `intellect_resource`；改 URL 后旧 token 不被复用；全部 loopback | 测试日志/脚本 |
| TC-HRH-B4 | MCP/OAuth 既有回归 | 资源绑定/client/meta/mcp_config/catalog 等回归全绿 | pytest |

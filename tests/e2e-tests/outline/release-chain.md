# 发布链 — 测试大纲（步骤 3/4）

- 结果目录：`tests/e2e-tests/results/release-chain/`
- 前置依赖：`.venv`（Python 3.12）、`scripts/run_tests.sh`、git（本仓库）。
- 隔离声明（R3/R5）：脚本级验证在 `mktemp -d` 临时克隆内做（含 e2e-release-chain 前缀），用后删除；真仓库只跑只读检查；不创建真实 rc/final 标签、不推送任何远端。
- 原生弹窗：无浏览器面，无弹窗（R6）。
- R6 口径：CI 门禁的真实触发（门-1 演练）不在本批执行——需要测试远端与 App token，属部署动作；以静态 YAML 检查 + fnmatch 断言替代，报告注明。

## 手册↔代码差异清单（步骤 3，即缺陷/改进项清单）

| ID | 手册条目 | 差异 | 级别 |
|---|---|---|---|
| D-RLC-01 | §1/§2 一条命令改载体 + 一致性测试 | 不存在。发版手改 19 文件；`release.py::update_version_files` 只盖 4 类且服务 CalVer；除 ACP manifest 外无任何一致性门禁 | P1 |
| D-RLC-02 | §3 认领/门禁/晋级 | 不存在。tag 手工创建、先发布后构建、发 tag 前无任何门 | P1 |
| D-RLC-03 | §3 nix 哈希结构检查 | 不存在。认领会落在 npm 文件比 `nix/tui.nix` 新的提交上（v0.7.4 即此形态），白跑门禁 | P1 |
| D-RLC-04 | §4 三条门禁 lane 与晋级 | 不存在。`tests.yml`/`gitee-release.yml` 均无 `workflow_call`，无法复用；`publish-github-release` 无条件执行 | P1 |
| D-RLC-05 | §5 mirror 子命令 | 不存在。gitee 镜像纯手工，无前置核对 | P2 |
| D-RLC-06 | §6 冻结清单 + 测试 | 不存在。更新入口的十余处惰性导入无任何保护 | P1 |
| D-RLC-07 | §7 pip 路径先查 PyPI | 不存在。`_cmd_update_pip` 无条件执行升级并再升级 rust 包；包不在 PyPI 上时命令必失败 | P1 |
| D-RLC-08 | §7 推荐命令路由 | `recommended_update_command_for_method("pip")` 无条件返回 PyPI 命令 | P2 |
| D-RLC-09 | 文档 | `docs/packaging/maintainer-release.md:11-17` 载体表与实际 19 文件不符（列了未动的 artifacts.yaml、漏 13 个文件） | P3 |

## 用例矩阵

| 用例 | 场景 | 类型 | 优先级 | 关联手册/差异 |
|---|---|---|---|---|
| TC-RLC-01 | 载体一致性 + 发现式检查在当前树上的基线 | 正常 | P1 | §2 / D-RLC-01 |
| TC-RLC-02 | plan/apply 在临时克隆上的幂等与原子性 | 边界 | P1 | §1 / D-RLC-01 |
| TC-RLC-03 | claim 四项校验与 rc 生命周期（临时克隆） | 错误/边界 | P1 | §3 / D-RLC-02、03 |
| TC-RLC-04 | rc 标签不匹配任何发布触发模式 | 配置 | P1 | §4 / D-RLC-02 |
| TC-RLC-05 | 门禁 workflow 的 lane 复用与晋级条件（静态） | 配置 | P1 | §4 / D-RLC-04 |
| TC-RLC-06 | 更新面审计：确定性、覆盖标签集、冻结测试 | 正常/边界 | P1 | §6 / D-RLC-06 |
| TC-RLC-07 | pip 路径：PyPI 不可达时不执行升级 | 错误 | P1 | §7 / D-RLC-07 |
| TC-RLC-08 | 推荐命令路由：uv tool 保持、裸 pip 改 `intellect update` | 边界 | P2 | §7 / D-RLC-08 |

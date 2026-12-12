# 门-1 演练 — 调研（步骤 1）

Date: 2026-12-12；Module: gate-1-drill（批次 1 出口门，发布链模块的收尾演练）
Scope: docs/plans/2026-12-12-improvement-plan §3.3 门-1 + 手册 docs/release-chain-manual.md §3-5。

## 前提事实（已核实）

- 远端 main 双端都在 dc0370c；分支 feat/release-chain-batch1 领先 4 个提交（9ecd635/7d1f5f4/84ce989/e3a39bd），无分叉。
- 两远端均无 v0.7.4/rc.* 残留标签；**stable 分支不存在**（晋级时新建）。
- 仓库级 secrets 只有 GPG 两项；APP_ID/CACHIX_AUTH_TOKEN 不在仓库级——可能是组织级（无权限核实）。**promote 走 App token 还是 fallback 只能运行时观察**，这正是门-1 要回答的问题。
- freshness 前提：nix/tui.nix（6aabfca）比 ui-tui/package-lock.json（f870a6f）新 ✓；合并提交不碰这两个文件 → claim 可过。
- pyproject 版本 0.7.4 且两远端从未打过 v0.7.4 → **本次演练的晋级就是补发 11-27 中断的 v0.7.4**。
- claim 的晋级 job 复核「提交 ∈ 远端 main」→ 演练必须先把分支合并进 main。
- nix bot 只在 npm 文件变化时触发；本分支不碰 npm 文件 → 不会抢推。
- 本机无 nix；nix lane 交由 CI。

## 演练序列

1. 分支推远端 → checkout main → merge --no-ff → 推双远端。
2. claim rc.1-v0.7.4 --commit HEAD --yes。
3. 立即 abandon rc.1（演练 abandon→重认领；其门禁 run 用 gh run cancel 取消，省算力；同时验证「已删除 rc 无法晋级」）。
4. 重认领 rc.2-v0.7.4 → 门禁（tests 6 分片 + nix + artifacts/smoke）跑满。
5. 全绿 → promote：观察 app-check 警告、verify-promotion 行、v0.7.4 附注 tag、stable 新建。
6. 实测下游：v0.7.4 tag push 是否触发 gitee-release.yml + docker-publish.yml（App token 答案）。fallback 时按 workflow 内置指引手动 dispatch gitee-release.yml 补链（非豁免——门禁已全绿，只是触发器的手动补路）。
7. mirror --tag v0.7.4 → gitee；核对 gitee tag。
8. 证据：run id、结论、promote 日志关键行、下游触发与否、mirror 输出 → results/gate-1/。

## 已知存量（与演练无关，不在本模块修）

- config.py 5 个本机存量测试失败（gateway_wsl/service_manager/model_catalog）——stash 基线复核确认先于本批存在；六分片 CI 才是权威。

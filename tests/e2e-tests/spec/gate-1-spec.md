# 门-1 演练 — Spec（步骤 5/6 门）

## 范围授权与后果声明

用户指令「调用九步交付技能实施：一、批次 1 收尾」。本模块 = 批次 1 出口门（计划 §3.3 门-1）。**演练在真实仓库进行，晋级即真实发布 v0.7.4**（GitHub Release、Docker 镜像、gitee 镜像）——这正是补发 11-27 发版提交 f870a6f 之后一直缺失的 tag；rollback 手段：删 tag + 删 Release + 删远端 stable（可逆但外显）。分支必须先合并进 main（claim 的祖先校验要求）。沿 2026-11-27 先例，spec 记录不阻塞执行。

## 已知未知（演练要回答的）

- Q1：APP_ID 不在仓库级 secrets（组织级无法核实）。promote 走 App token 还是 GITHUB_TOKEN fallback？fallback 时下游不触发，按 workflow 内置指引手动 dispatch gitee-release.yml 补链（门禁已全绿，非豁免）。
- Q2：三 lane 在真实仓库的首跑结论（tests/nix/artifacts 各自通过与否）。

## 验收（= 门-1 全项）

1. 认领、门禁、晋级在真实远端完整走通；abandon 后重新认领有证据。
2. 最终 tag 指向的 commit 上 nix build 通过（gate-nix lane 结论）。
3. 远端 stable 分支存在且指向同一 commit。
4. App token 触发问题有实测答案（触发或不触发，两者都算答案）。
5. v0.7.4 在 GitHub 与 gitee 均可见。

## 风险与回退

- 门禁某 lane 红 → 按不可豁免裁决：abandon、修 main、重认领（这正是流程设计的一部分，不视为演练失败）。
- fallback 补链的 dispatch 失败 → 记录 R6，release 保持「tag 已打、产物未建」状态并明示用户。
- artifacts 矩阵 ~45 分钟、tests ~30 分钟，nix ~30 分钟，总 wall time 预计 45-90 分钟。

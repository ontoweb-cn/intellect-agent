# TC-RLC-02 — plan/apply 在临时克隆上的幂等与原子性（RL-01）

目的：`plan` 不写文件；`apply --bump patch` 改完全部载体且幂等；一致性测试随后通过；`uv lock --check`、`cargo metadata --locked` 通过。
前置：`mktemp -d`（e2e-release-chain 前缀），本地克隆。优先级：P1；关联手册 §1。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | `git clone` 真仓库到临时目录；`release_semver.py plan --bump patch` | 打印 19 行新旧对照，退出 0，`git status` 干净 | `results/release-chain/TC-RLC-02.txt` |
| 2 | `apply --to 0.7.5`（无 nix → 提示跳过哈希刷新） | 全部载体 0.7.4→0.7.5；第三方同号条目不动 | 同上 |
| 3 | 重跑 `apply --to 0.7.5` | 报告 nothing to do，无二次改动；另验 `--bump patch` 每次相对当前版本进一格 | 同上 |
| 4 | 克隆内 `python -m pytest tests/scripts/test_version_carriers.py` | 全绿 | 同上 |
| 5 | `uv lock --check` 与 `cd rust-core && cargo metadata --locked` | 均通过 | 同上 |

> R6：真仓库从不执行 apply；发版动作用户保留。

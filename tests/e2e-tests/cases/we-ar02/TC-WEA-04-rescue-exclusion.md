# TC-WEA-04 — rescue 排除失效修复

目的：复现并修复 exclude 失效；keyed 主路径行为不变。
前置：monkeypatch registry。优先级：P1；关联手册 §1。

| # | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| 1 | 主路径 = firecrawl-keyless 视图失败 → rescue | rescue 非 firecrawl（复现测试先红后绿） | `test_keyless_pool.py` 新增 |
| 2 | 主路径 = keyed firecrawl 失败 → rescue | 非 firecrawl（现状保持） | 同上 |

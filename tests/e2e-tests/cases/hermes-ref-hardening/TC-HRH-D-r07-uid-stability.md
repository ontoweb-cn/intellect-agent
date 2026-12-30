# TC-HRH-D — R-07 二轮：sidecar UID 编辑稳定

截图目录：`results/hermes-ref-hardening/`（浏览器回归截图，如需）；关联手册 §4；隔离：合成会话。

| 用例 | 操作 | 预期结果 | 输出 |
|---|---|---|---|
| TC-HRH-D1 | 修改 sidecar 中间消息 content/timestamp/工具字段后重取 + 用旧 UID 向上翻页 | UID 不变；其他消息 UID 不变；旧 msg_before_uid 定位正确、无重无漏 | pytest |
| TC-HRH-D2 | 追加消息、重复请求、重复同内容消息 | 旧 UID/cursor 稳定；新消息追加不影响旧；重复内容不产生冲突或依赖 occurrence hash | pytest |
| TC-HRH-D3 | 混合 state.db/sidecar、显式 id、truncate/插入删除边界、错误参数 | state row id/显式 id 保持；窗口元数据一致；400/旧参数兼容；边界与文档一致 | pytest |
| TC-HRH-D4 | 既有 R-07 测试 + 75 消息浏览器加载（30→60→75） | 全绿；浏览器 UID 唯一、msg_before_uid 请求、按钮消失、顶栏更新 | pytest + 截图/JSON |

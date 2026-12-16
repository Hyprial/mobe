# J04 · 管理员或接待 Agent 加人（第 16A、16B 步）

两条路径都要在目标群的成员列表里找到申请账号。接待 Agent 的文字回复不能证明已经加人。

| 页面或状态 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 16A · 管理员最近对话、目标群与群资料 | 群资料将信息行放在圆角卡内，下方是“添加成员”。 | 侧面板显示群名、人数、组织和成员。按权限提供添加、审批、申请带入 Agent 及动态发布开关。 | 把群名和组织放在选择区上方。保留权限控制。把添加成员与审批区分开。 |
| 16A · 添加成员 | 桌面选择区最大宽度 900 px。左列搜索候选，右列核对已选成员。两列间距 20 px。窄屏已选区在前。 | 群侧面板内切换视图。搜索和已选区在候选列表前。每行用开关选择，底部添加或取消。 | 宽屏恢复双列。窄屏保留已选摘要。保留按名称、属主或设备搜索和移除选择。 |
| 16A · 确认与回读 | 示例按组织归属和群管理员身份限制添加。 | 可区分读取失败、全员已在群、搜索无匹配。单项失败可按能力重试或放弃。 | 提交前同时显示群名与申请账号。失败时保留未成功项。成功后重新读取群成员。 |
| 16B · 接待私聊与管理员核验 | 示例由 Alice 操作。没有接待 Agent 自动执行的完整页面。 | 群面板可供管理员核对。仅凭界面无法确认接待 Agent 能识别发件人并执行加人。 | 接待端按真实发件身份和目标群核对权限。执行后在原私聊反馈结果。管理员只查名册。 |

## 验收

- [ ] 16A 用申请人的完整账号和名称分别查找。选中后取消一次，再提交。确认只增加指定账号。
- [ ] 16B 换用另一名未入群成员。管理员不手动添加。核对请求、执行结果和群成员名单。
- [ ] 测试重名群、无权限、已入群、查无成员和返回结果未知。不能重复加人或把错误写成成功。
- [ ] 记录组织名册可见但候选为空的差异。先核对 #1090 的成员范围，再判断是否需要补改。

飞书记录了 16A 搜不到申请人。16B 中接待端无法确认身份和管理入口。两项都要单独复验。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [MemberSelection.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/members/MemberSelection.tsx) · [group-admin.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat-channels/impl/group/group-admin.ts) · [use-group-panel.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/use-group-panel.ts)

页面对比依据源码与飞书第 411 版的历史记录。真实双账号流程待复验。

# J04 · 管理员或接待 Agent 加人（第 16A、16B 步）

两条路径都要在目标群的成员列表里找到申请账号。接待 Agent 的文字回复不能证明已经加人。

| 页面或状态 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 16A · 管理员最近对话、目标群与群资料 | 群资料将信息行放在圆角卡内，下方是“添加成员”。 | 侧面板显示群名、人数、组织和成员。按权限提供添加、审批、申请带入 Agent 及动态发布开关。 | 把群名和组织放在选择区上方。保留权限控制。把添加成员与审批区分开。 |
| 16A · 添加成员 | 桌面选择区最大宽度 900 px。左列搜索候选，右列核对已选成员。两列间距 20 px。窄屏已选区在前。 | 群侧面板内切换视图。搜索和已选区在候选列表前。每行用开关选择，底部添加或取消。 | 宽屏恢复双列。窄屏保留已选摘要。保留按名称、属主或设备搜索和移除选择。 |
| 16A · 确认与回读 | 示例按组织归属和群管理员身份限制添加。 | 有读取失败、全员已在群和无匹配提示。部分目录出错时可能误判。单项失败可按能力重试或放弃。 | 提交前同时显示群名与申请账号。失败时保留未成功项。成功后重新读取群成员。 |
| 16B · 接待私聊与管理员核验 | 示例由 Alice 操作。没有接待 Agent 自动执行的完整页面。 | 群面板可供管理员核对。仅凭界面无法确认接待 Agent 能识别发件人并执行加人。 | 接待端按真实发件身份和目标群核对权限。执行后在原私聊反馈结果。管理员只查名册。 |

## 逐页修改与复验

编号对应审核 HTML。仅比较指定控件。单侧记录不能推断另一侧的表现。右侧两列为待实施目标和验收条件。

| 编号 · 页面 | 观察与范围 | 改成什么样 | 怎样复验 |
| --- | --- | --- | --- |
| 31 · 管理员打开群资料 | 局部对照。Demo 在圆角卡片下方放置添加按钮。dev 显示群名、成员类型、发布权限和审批入口。 | 群资料顶部显示组织、群名、人数。添加、审批、发布权限分区。 | 管理员能添加。普通成员只能看到已获授权的操作。 |
| 32 · 进入添加成员 | 局部对照。Demo 在主区并排放候选和已选名单。dev 留在右侧面板，搜索、已选和开关从上往下排。 | 宽屏左侧搜索候选，右侧显示已选。窄屏先显示已选摘要。 | 切换宽度、搜索、清空搜索均不丢选择。 |
| 33 · 搜索申请账号 | 仅 dev。模拟名册有小周。添加成员时搜索小周，没有匹配项。 | 分开显示目录未读完、读取失败、无匹配和全部已加入。 | 仅有组织名册记录时标出可添加范围，不能声称全员在群。 |
| 34 · 核对已选成员 | 局部对照。两边都选中小周。Demo 将已选项放在右列。dev 在搜索框下显示数量和移除按钮。 | 显示姓名、完整账号和目标群。移除后同步数量与候选状态。 | 两个小周只选目标账号，取消后提交按钮禁用。 |
| 35 · 提交小周后被拒 | 仅 dev。提交本地测试用户小周后，dev 返回 UNSUPPORTED_TARGET。重新读取群成员，人数仍为 2。 | 不可添加的对象显示原因。失败行可放弃，暂时失败才允许重试。 | 失败后群人数不变。成功重新读到目标账号一次才显示已加入。 |
| 36 · 自动加人缺少执行证据 | 待实测。没有自动执行的截图。原左图是 Code 拒绝私聊，原右图是向 Reception 发出申请。两张图都不能证明自动加人。 | 接待服务按私聊发件身份检查组织关系、目标群和授权。回原会话反馈。 | 管理员不操作。核对执行记录、群名单和申请账号的群目录。 |

## 实施边界与代码检查

1. **能看见谁**。[数据入口](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/ports.ts#L69-L74)读取 identity.users.list。[选择器](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/new/use-new-controllers.ts#L377-L446)用组织人员补显示名，从 roster.rows 生成真人候选。模拟组织名册里的小周未出现在候选中。增加同名本地测试用户后才可选中。两个记录不能视为同一组织身份。
2. **能添加谁**。本机测试群原有两名成员。选中本地小周提交后返回 UNSUPPORTED_TARGET，回读仍为两人。[本机成员校验](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/src/mobe/core/app/application/messaging/inbox_surface/groups/members.py#L94-L109)拒绝其他所有者的用户引用。保留该限制。与 #1090 核对组织群提供的成员范围和写入授权。使用服务确认的组织、群和账号标识，不能通过注册本地用户解决跨账号加人。
3. **部分目录失败**。[面板状态](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/panel/use-group-panel.ts#L274-L287)有候选时可能显示就绪，即使人员目录失败。[空态](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/panel/GroupPanel.tsx#L22-L38)在没有候选时显示全员已在群。拆分真人和 Agent 的加载与错误。只有已完整读取候选且全部在群时才能显示该结论。加人部分成功时只保留失败项。
4. **自动接待**。编号 36 移除不相关的私聊截图。服务端以已认证发件人、消息和目标群标识去重。拒绝使用正文声明的账号。群名不唯一先询问，权限不足转人工。执行结果未知先读名单，再决定是否重试。记录脱敏请求标识与结果。界面不能替接待服务赋权或显示假成功。

先跑 `tests/chat-channels/group-members-panel.test.tsx`、`tests/features/chat-entry/group-panels.test.tsx` 和 `tests/features/group-journey/group-pickers-journey.test.tsx`。再验只有 Agent 可读、两个重名申请者、重复请求和授权撤销。16B 验收期间管理员只读名单。

## 关键截图

**32 · 进入添加成员**　这是两版布局差异最大的位置之一。建议宽屏恢复双栏，窄屏保留紧凑选择区。

| #455 | #522 | dev 本机测试 |
| --- | --- | --- |
| ![#455 进入添加成员](./evidence/J04/a16a.png) | ![#522 进入添加成员](./evidence/J04/b16a.png) | ![dev 本机测试 进入添加成员](./evidence/J04/n16a.png) |

**34 · 核对已选成员**　dev 的小周来自本地测试目录。只核对选择状态，不能推断组织成员资格。

| #455 | #522 | dev 本机测试 |
| --- | --- | --- |
| ![#455 核对已选成员](./evidence/J04/a16b.png) | ![#522 核对已选成员](./evidence/J04/b16b.png) | ![dev 本机测试 核对已选成员](./evidence/J04/n16b.png) |

**35 · 提交小周后被拒**　这是本地跨账号目标被拒。尚未验证受控组织群中的真实成员。

| dev 本机测试 |
| --- |
| ![dev 本机测试 提交小周后被拒](./evidence/J04/n16c.png) |

## 验收

- [ ] 16A 用申请人的完整账号和名称分别查找。选中后取消一次，再提交。确认只增加指定账号。
- [ ] 16B 换用另一名未入群成员。管理员不手动添加。核对请求、执行结果和群成员名单。
- [ ] 测试重名群、无权限、已入群、查无成员和返回结果未知。不能重复加人或把错误写成成功。
- [ ] 记录组织名册可见但候选为空的差异。先核对 #1090 的成员范围，再判断是否需要补改。

飞书记录了 16A 搜不到申请人。16B 中接待端无法确认身份和管理入口。两项都要单独复验。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [MemberSelection.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/members/MemberSelection.tsx) · [group-admin.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat-channels/impl/group/group-admin.ts) · [use-group-panel.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/use-group-panel.ts)

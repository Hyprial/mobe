# J03 · 找到接待对象并发送申请（第 13–15 步）

第 13 步先确认身份。第 14 步以私聊出现申请为准。第 15 步还要在接收端核对。

| 页面或状态 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 13 · 搜索浮层 | 搜索提示覆盖对话、Agent、成员、动态和设置。 | “搜索对话”展示对话及“前往”入口。无匹配对话时可能还没有私聊记录。 | 首次找人时给出通讯录入口。区分没有历史对话与查无成员。 |
| 13 · 通讯录、组织名册 | 成员名册展示成员、角色和设备。联系人与 Agent 可按类型辨认。 | 通讯录分组，组织概览另有“成员与 Agent”。“发消息”与资料入口分开。 | 两处统一头像、姓名、身份副标题和右侧按钮。保留本机联系人和组织成员的区别。 |
| 13 · 成员资料、Agent 资料与选择对话对象页 | 侧面板用成组信息行展示身份。最近列表可直达已有对话。 | 真人面板有 48 px 头像、在线状态和组织标记。选择页单列列出可对话对象，头像 36 px。真人和远端 Agent 分开判断能否发消息。 | 资料页保留组织和身份信息。选择页区分真人与接待 Agent。同名时显示可核对的属主或账号。 |
| 14 · 私聊空状态、输入框与发件消息 | 消息区最大宽度 760 px。本人气泡内边距为上下 10 px、左右 18 px，圆角 22 px。 | 输入区最大宽度 720 px。本人气泡内边距为上下 8 px、左右 12 px，圆角 28 px。另有发送中、失败和结果未知。 | 按本卡尺寸提供共用消息样式。标题保留接待对象，正文保留完整群名。失败时保留原文，结果未知时先核对记录。 |
| 15 · 管理员收件会话与发件人资料 | #455 示例可展示申请正文，不能证明真实送达。 | 私聊和人员资料可用于核对。双机收发仍需复验，见 KP-463。 | 从申请打开资料，返回后仍定位到原消息。先核对发件账号和群名，再进入 J04。 |

## 逐页修改与复验

编号对应审核 HTML。仅比较指定控件。单侧记录不能推断另一侧的表现。右侧两列为待实施目标和验收条件。

| 编号 · 页面 | 观察与范围 | 改成什么样 | 怎样复验 |
| --- | --- | --- | --- |
| 15 · 寻找通讯录入口 | 仅 dev。Demo 从左上角加号进入通讯录。dev 要打开左下角账号菜单。 | 保留账号菜单的通讯录入口，返回时恢复原位置。 | 从账号菜单和加号均打开同一个通讯录。 |
| 16 · 展开新建菜单 | 局部对照。Demo 同时列出新对话、通讯录和邀请成员。dev 当前菜单只有创建 Agent 和新建群聊。 | 加号增加“通讯录”和“新对话”，保留建群和创建 Agent。 | 键盘可选。没有邀请权限时不出现邀请操作。 |
| 17 · 选择对话对象 | 仅 dev。Demo 直接打开“新对话”输入页。dev 空账号从最近列表进入选择页，提示没有可对话的对象。 | 无对象时按组织状态提供“加入组织”或“查找成员”。 | 目录加载中、加载失败与确实为空分别显示。 |
| 18 · 查看通讯录 | 局部对照。Demo 在中间窄列展示 Agent 和成员。dev 使用更宽的列表，另有本地用户和目录读取提示。 | 按组织成员、Agent、本地用户分组。行尾固定“发消息”。 | 同名跨组记录可区分。一个目录失败时其他组可用。 |
| 19 · 打开组织名册 | 仅 dev。Demo 只列姓名和组织角色。dev 在“成员”标签里显示人员和“发消息”按钮。 | 成员页保留角色和发消息按钮。资料与发送分成两个操作。 | 缺投递地址仍能看资料，不能错误进入其他会话。 |
| 20 · 搜索接待人 | 局部对照。Demo 中央搜索框返回成员和 Agent 等分组。dev 在左上角搜索对话，本次输入 Alice 没有匹配的对话。 | 无历史对话时显示“在通讯录查找 Alice”，保留关键词。 | 有成员无会话时能找到本人，无权读取目录时不泄露成员。 |
| 21 · 核对真人资料 | 局部对照。Demo 在右侧展示头像、部门和角色。dev 从通讯录打开资料，当前测试记录只有姓名和组织。 | 资料卡显示头像、组织、角色和可核对账号。缺字段就省略。 | 重名时不用显示名推断身份。 |
| 22 · 打开真人私聊 | 局部对照。Demo 用大头像和问句开场。dev 显示私聊标题、空状态和发送第一条消息的提示。 | 空会话用大头像和姓名开场。已核实对象后聚焦输入。 | 关闭再打开仍是同一账号，不自动发送。 |
| 23 · 成员不可联系 | 仅 dev。模拟名册缺少可投递地址。私聊显示读取失败和重试。 | 显示“暂时无法联系此成员”，提供刷新与返回名册。 | 投递目录恢复后重新校验身份，再允许发送。 |
| 24 · 打开接待 Agent 私聊 | 局部对照。两边都打开 Code 的空会话。dev 还显示会话标签与三条示例问题。 | 接待入口优先展示“申请加入服务群”草稿操作，保留通用快捷提问。 | 点选只填草稿。切换对象不沿用另一人的申请。 |
| 25 · 核对 Agent 资料 | 局部对照。Demo 使用大头像、分组卡片和底部操作。dev 在顶部紧排状态、配置和管理按钮。 | 资料分组展示属主、组织和设备。管理操作按权限显示。 | 远端 Agent 缺少本地配置时仍能看目录资料。 |
| 26 · 填写私聊申请 | 局部对照。Demo 的输入栏与大头像同时出现。dev 保留私聊空状态，输入栏旁有小结入口。 | 在输入框预填可编辑的完整群名。保留小结、附件和语音。 | 长群名换行不遮挡发送，清空后不能发送空申请。 |
| 27 · 向真人发送申请 | 仅 dev。模拟目录中的 Alice 无法实际收信。发送失败，原文留在输入栏。 | 失败时保留草稿和收件人。结果未知时先查记录。 | 恢复后重试仅有一条申请。收件端核对同一消息。 |
| 28 · 向接待 Agent 发送申请 | 仅 dev。本机向 Reception 发送了申请。Demo 的 Code 限制私聊，两者不能直接比较。 | 发送后显示申请与接待对象，提示等待处理。 | 有本机消息不等于已收件或已入群。 |
| 29 · 管理员收到申请 | 局部对照。两边都在头像旁显示申请正文。dev 在正文上方另列私聊标签和时间。 | 收件会话展示发件人和群名。最近列表有授权摘要时显示摘要。 | 真人收件端按消息标识核对正文和发送人，重开仍可见。 |
| 30 · 核对申请人资料 | 局部对照。Demo 在私聊上展开小周的资料。dev 从通讯录打开小周的资料，背后仍是成员列表。 | 申请消息点头像打开资料。返回保留原消息位置。 | 同名申请人按账号区分，传给加人页的是已核实的账号。 |

## 实施边界与代码检查

- [搜索](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat-search/impl/search-view-model.ts#L95-L124)匹配已有会话标题和真实摘要。没有历史对话时不应断言没有成员。先增加保留关键词的通讯录入口，继续使用受权限约束的目录。
- [名册](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/org/impl/domain/selectors.ts#L200-L208)只在 uidRef 合法时生成聊天地址。[私聊目标](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat-channels/impl/direct-targets.ts#L22-L42)校验可投递状态、身份一致性、重复地址和组织信息。用户目录读取异常会被转换为空数组，界面可能把失败当成没有联系人。保留错误状态并单独重试真人目录，不影响 Agent 列表。禁止根据显示名拼地址。
- [会话控制器](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/controller/use-chat-controller.ts#L464-L475)区分成员不可达和对象不存在。名册缺地址、地址冲突与网络暂时失败应分别提示。发信前重新校验目标。编号 24、25 重拍同名 Code，仅看开场和资料。编号 28 的 Reception 是独立本机对象。
- 编号 27 发送失败，29 是单独构造的收件记录。不能连成投递成功。用两个账号从通讯录与组织名册各发送一次，换接收设备后核对发件标识和原文。J03 负责私聊和群聊共用的气泡、输入框和发送状态，J05 负责提及与引用。

先跑 `tests/chat-channels/people-direct.test.tsx` 与 `tests/features/chat/chat-view.test.tsx`。补目录抛错、同名不同账号、缺少地址及结果未知的回归。

## 关键截图

**24 · 打开接待 Agent 私聊**　两边都是测试对象。接待场景可优先提示如何申请入群。

| #455 | #522 | dev 本机测试 |
| --- | --- | --- |
| ![#455 打开接待 Agent 私聊](./evidence/J03/a13a.png) | ![#522 打开接待 Agent 私聊](./evidence/J03/b13a.png) | ![dev 本机测试 打开接待 Agent 私聊](./evidence/J03/n13a.png) |

**26 · 填写私聊申请**　测试申请使用完整群名“设计评审群”。保留草稿与小结功能。

| #455 | #522 | dev 测试数据 |
| --- | --- | --- |
| ![#455 填写私聊申请](./evidence/J03/a14e.png) | ![#522 填写私聊申请](./evidence/J03/b14e.png) | ![dev 测试数据 填写私聊申请](./evidence/J03/f14e.png) |

**29 · 管理员收到申请**　右图使用模拟收件记录，独立于第 14 步的失败申请。不能当作跨账号送达证据。

| #455 | #522 | dev 测试数据 |
| --- | --- | --- |
| ![#455 管理员收到申请](./evidence/J03/a15.png) | ![#522 管理员收到申请](./evidence/J03/b15.png) | ![dev 测试数据 管理员收到申请](./evidence/J03/f15.png) |

## 验收

- [ ] 用没有个人 Agent 的账号分别找真人和接待 Agent。验证首次私聊与已有私聊都能打开正确对象。
- [ ] 发送“我已加入 Hyprial，请拉我进〈实际群名〉”。替换群名后，在接收端核对账号和正文。
- [ ] 分别验证目录加载失败、成员不可私聊、同名成员与切换组织。不能把申请发给其他对象。
- [ ] 接待 Agent 路径在第 16B 步核对真实身份和群名。缺少依据时停止加人。

先复查 #970 和 KP-463。飞书第 13–15 步记录了真人私聊受阻。把本机显示发出当作送达会漏掉这个问题。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/contacts/ContactsView.tsx) · [use-contacts-controller.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/contacts/use-contacts-controller.ts) · [OverviewTabs.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/overview/OverviewTabs.tsx) · [PersonPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/PersonPanel.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/new/ChatNewView.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/message/MessageRow.tsx) · [chat.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/chat.css)

# J03 · 找到接待对象并发送申请（第 13–15 步）

第 13 步先确认身份。第 14 步以私聊出现申请为准。第 15 步还要在接收端核对。

| 页面或状态 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 13 · 搜索浮层 | 搜索提示覆盖对话、Agent、成员、动态和设置。 | “搜索对话”展示对话及“前往”入口。无匹配对话时可能还没有私聊记录。 | 首次找人时给出通讯录入口。区分没有历史对话与查无成员。 |
| 13 · 通讯录、组织名册 | 成员名册展示成员、角色和设备。联系人与 Agent 可按类型辨认。 | 通讯录分组，组织概览另有“成员与 Agent”。“发消息”与资料入口分开。 | 两处统一头像、姓名、身份副标题和右侧按钮。保留本机联系人和组织成员的区别。 |
| 13 · 成员资料、Agent 资料与选择对话对象页 | 侧面板用成组信息行展示身份。最近列表可直达已有对话。 | 真人面板有 48 px 头像、在线状态和组织标记。选择页单列列出可对话对象，头像 36 px。真人和远端 Agent 分开判断能否发消息。 | 资料页保留组织和身份信息。选择页区分真人与接待 Agent。同名时显示可核对的属主或账号。 |
| 14 · 私聊空状态、输入框与发件消息 | 消息区最大宽度 760 px。本人气泡内边距为上下 10 px、左右 18 px，圆角 22 px。 | 输入区最大宽度 720 px。本人气泡内边距为上下 8 px、左右 12 px，圆角 28 px。另有发送中、失败和结果未知。 | 复用 J05 的消息样式。标题保留接待对象，正文保留完整群名。失败时保留原文，结果未知时先核对记录。 |
| 15 · 管理员收件会话与发件人资料 | #455 演示群内接力，没有完整的真人申请收件流程。 | 私聊和人员资料可用于核对。双机收发仍需复验，见 KP-463。 | 从申请打开资料，返回后仍定位到原消息。先核对发件账号和群名，再进入 J04。 |

## 验收

- [ ] 用没有个人 Agent 的账号分别找真人和接待 Agent。验证首次私聊与已有私聊都能打开正确对象。
- [ ] 发送“我已加入 Hyprial，请拉我进〈实际群名〉”。替换群名后，在接收端核对账号和正文。
- [ ] 分别验证目录加载失败、成员不可私聊、同名成员与切换组织。不能把申请发给其他对象。
- [ ] 接待 Agent 路径在第 16B 步核对真实身份和群名。缺少依据时停止加人。

先复查 #970 和 KP-463。飞书第 13–15 步记录了真人私聊受阻。把本机显示发出当作送达会漏掉这个问题。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/contacts/ContactsView.tsx) · [use-contacts-controller.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/contacts/use-contacts-controller.ts) · [OverviewTabs.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/org/impl/overview/OverviewTabs.tsx) · [PersonPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/PersonPanel.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/new/ChatNewView.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/message/MessageRow.tsx) · [chat.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/chat.css)

Chrome 已渲染选择对话对象页。其余判断依据源码与飞书第 411 版的历史记录。真实双账号流程待复验。

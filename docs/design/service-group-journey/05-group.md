# J05 · 找到服务群并核对回复（第 17–21 步）

申请人用群内已有的服务 Agent 提问。个人 AI 保持未接入。

| 步骤与页面 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 17 · 最近对话、搜索与未读 | 侧栏宽 300 px。最近行间距 2 px，头像 36 px。显示群名、时间、摘要和未读数。 | 最近行间距 4 px，头像同为 36 px。搜索和最近列表共用目录。另有未确认、加载失败和空列表。 | 恢复行距与摘要层级。已入群但没有消息时也能找到群。保留未读和读取失败重试。 |
| 18 · 群聊标题、群资料与成员资料 | 群信息在侧面板集中展示。小周入群后能进入群聊。 | 群面板显示人数、组织和成员类型。点击有资料的行可打开成员资料。 | 沿用 J04 的群面板。普通成员能核对自己与服务 Agent。关闭资料后回到原群。 |
| 19 · 输入框和 @ 候选 | 浮层宽 320 px，圆角 18 px。候选行最小高度 44 px，头像与文字间隔 10 px。 | 浮层最大宽度 320 px，圆角 28 px。候选间隔 8 px，列表最高 240 px。另有“提及成员”标题。 | 恢复候选行高度、间距和圆角。保留类型、键盘选中、无匹配、加载失败和重试。 |
| 20 · 编辑、发送与本人消息 | 输入条最大宽度 760 px，胶囊形。本人消息最大宽度为容器的 78%。 | 输入条最大宽度 720 px，圆角 40 px。本人消息桌面上限同为 78%，窄屏为 84%。 | 统一私聊和群聊的输入条与气泡。采用 J03 列出的 Demo 内边距和圆角。保留窄屏换行与发送状态。 |
| 21 · 回复、引用与原消息 | Research 按示例问题生成模拟回答。接力可引用原文。 | 消息行支持作者名、行内提及、引用摘要和定位原文。是否可回复取决于会话能力。 | 回复者与内容放在同一消息组。保留引用定位。没有引用时按同群、作者、时间和本次问题核对。 |

## 验收

- [ ] 分别从 16A 与 16B 回到申请账号。无需再次申请即可在最近列表和搜索找到目标群。
- [ ] 打开群资料核对群名、申请人、指定服务 Agent。切换组织后再返回，检查群与未读状态。
- [ ] 输入 @ 后用鼠标或键盘选择群内服务 Agent。核对同名候选，删除后重选。自由输入的文字不能冒充已选身份。
- [ ] 现场选两件物品，请按输入顺序编号。同一条本人消息必须包括提及对象和问题。
- [ ] 只计入指定 Agent 在原群对新问题的回复。核对两个编号和顺序。重开群后核对记录。
- [ ] 分别测试无回复、发送失败、结果未知和引用不可读。保留已有消息，避免重复发送。

飞书第 19–21 步只通过管理员对照。申请账号仍待验证。复用 #1090 的群成员与回复工作。

## 对照位置

[#455 Demo](https://github.com/Hyprial/mobe/blob/9f7d62bf2eec21708719ba89ad146e38870f51b5/docs/design/user-journey/recording/member-agent-handoff/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[RecentsView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/recents/RecentsView.tsx) · [recents.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/recents/recents.css) · [SearchView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat-search/impl/SearchView.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [MentionPopover.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/composer/MentionPopover.tsx) · [Composer.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/composer/Composer.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/message/MessageRow.tsx) · [chat.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/chat.css)

页面对比依据源码与飞书第 411 版的历史记录。真实双账号流程待复验。

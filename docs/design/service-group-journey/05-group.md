# J05 · 找到服务群并核对回复（第 17–21 步）

申请人用群内已有的服务 Agent 提问。个人 AI 保持未接入。

| 步骤与页面 | #455 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 17 · 最近对话、搜索与未读 | 侧栏宽 300 px。最近行间距 2 px，头像 36 px。显示群名、时间、摘要和未读数。 | 最近行间距 4 px，头像同为 36 px。搜索和最近列表共用目录。另有未确认、加载失败和空列表。 | 恢复行距与摘要层级。已入群但没有消息时也能找到群。保留未读和读取失败重试。 |
| 18 · 群聊标题、群资料与成员资料 | 群信息在侧面板集中展示。小周入群后能进入群聊。 | 群面板显示人数、组织和成员类型。点击有资料的行可打开成员资料。 | 沿用 J04 的群面板。普通成员能核对自己与服务 Agent。关闭资料后回到原群。 |
| 19 · 输入框和 @ 候选 | 浮层宽 320 px，圆角 18 px。候选行最小高度 44 px，头像与文字间隔 10 px。 | 浮层最大宽度 320 px，圆角 28 px。候选间隔 8 px，列表最高 240 px。另有“提及成员”标题。 | 恢复候选行高度、间距和圆角。保留类型、键盘选中、无匹配、加载失败和重试。 |
| 20 · 编辑、发送与本人消息 | 输入条最大宽度 760 px，胶囊形。本人消息最大宽度为容器的 78%。 | 输入条最大宽度 720 px，圆角 40 px。本人消息桌面上限同为 78%，窄屏为 84%。 | 统一私聊和群聊的输入条与气泡。采用 J03 列出的 Demo 内边距和圆角。保留窄屏换行与发送状态。 |
| 21 · 回复、引用与原消息 | Research 按示例问题生成模拟回答。接力可引用原文。 | 消息行支持作者名、行内提及、引用摘要和定位原文。是否可回复取决于会话能力。 | 回复者与内容放在同一消息组。保留引用定位。没有引用时按同群、作者、时间和本次问题核对。 |

## 逐页修改与复验

编号对应审核 HTML。仅比较指定控件。单侧记录不能推断另一侧的表现。右侧两列为待实施目标和验收条件。

| 编号 · 页面 | 观察与范围 | 改成什么样 | 怎样复验 |
| --- | --- | --- | --- |
| 37 · 申请账号查看最近列表 | 仅 dev。空账号未通过第 11 步，最近列表为空。 | 尚未确认入群时显示申请状态或核对指引。 | 组织加入失败不虚构群，重试回到上次失败步骤。 |
| 38 · 新增群聊的列表状态 | 局部对照。Demo 显示群头像、群名与空消息摘要，并打开群聊。dev 载入示例目录后显示群名，主区等待选择。 | 新增群进入最近列表。无消息照常显示群名，不强制切走当前对话。 | 另一端加人后刷新和重启均能找到群，未读数正确。 |
| 39 · 按群名搜索 | 局部对照。Demo 在中央弹窗列出分组结果。dev 在左上角的小弹窗显示匹配的群聊。 | 按群名搜到后显示组织副标题。点击按群标识进入。 | 同名群不串群，目录错误不能提示没有匹配。 |
| 40 · 打开群聊 | 仅 dev。模拟成员可打开群。读取历史失败，页面提供重试。 | 标题显示群名。历史读取失败保留重试，成功但无消息才展示开场。 | 重试不切群，不丢草稿。 |
| 41 · 核对本人和服务 Agent | 局部对照。Demo 成员卡展示 Alice、Research 和小周。dev 逐行显示类型和添加人，并提供申请带入 Agent 的操作。 | 成员列表标出本人、服务 Agent、类型和属主。 | 申请人能确认两个身份，普通成员不出现管理员操作。 |
| 42 · 查看服务 Agent 资料 | 局部对照。Demo 从 Research 会话打开资料。dev 从群成员行进入同名 Agent 面板。两侧可见的管理项排列不同。 | 群成员行打开资料。关闭后恢复原群和滚动位置。 | 没有本机管理记录时不误报对象被删除。 |
| 43 · 输入 @ 查看候选 | 局部对照。Demo 将 Alice 排在 Research 前。dev 示例先列 Research。两侧都标注成员类型。 | 输入 @ 在光标附近显示本群候选。键盘移动、回车选中、Esc 收起。 | 群外同名对象不能入选。失败可重试。 |
| 44 · 选中服务 Agent | 局部对照。Demo 在输入框里用绿色突出提及对象。dev 的已选对象显示在输入框左侧。 | 正文中突出已选名称，同时绑定成员标识和文本位置。 | 改名、删除、粘贴和同名前缀不保留错误提及。 |
| 45 · 输入现场问题 | 局部对照。两侧都在同一输入栏里显示 Research 和“雨伞、水杯”问题。dev 还提供小结和附件操作。 | 同一输入框容纳提及与问题。长文换行，工具按钮不遮挡正文。 | 发送前核对正文、群标识和唯一的目标成员标识。 |
| 46 · 申请账号尝试发送 | 仅 dev。模拟账号只有展示数据，提交后提示群不存在。 | 失败保留原问题与有效提及。失去群权限时说明原因并暂停发送。 | 恢复后重新校验成员。结果未知先查记录。 |
| 47 · 本机群发送成功 | 仅 dev。本机管理员在群内发出问题。气泡下有回复入口。 | 本人气泡靠右显示，显示发送状态，保留回复入口。 | 申请账号发送后重开群，仅一条完整问题。 |
| 48 · 查看群内回复 | 仅 dev。测试程序以 Research 身份返回固定答案。dev 展示引用和两行编号。 | 回复按头像、作者、引用、正文排列。不能把其他回答标为本题成功。 | 指定 Agent 在同群按当次两件物品的顺序编号，换题再验。 |
| 49 · 从回复定位问题 | 仅 dev。点击引用后，dev 高亮原问题。 | 引用可点击定位并短暂高亮。找不到原文时保留摘要并解释。 | 连续两次提问，分别点引用回到正确消息。 |
| 56 · Demo 的预设回答 | 仅 Demo。Demo 提及 Research 后出现预设回答，未按现场问题编号。 | 只复用 Demo 的气泡与作者布局。真实结果由群消息驱动。 | 预设回答、其他成员的回复和历史回答均不算通过。 |

## 实施边界与代码检查

- [最近摘要](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/recents/recents-view-model.ts#L76-L94)区分没有未读记录和记录中没有消息。群入口跟随授权目录。摘要缺失不能隐藏群，也不能据此宣称群内无消息。成员变化后更新最近和搜索共用的数据。切账号先清掉上个账号的结果。
- [提及保留逻辑](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/composer/mention-model.ts#L96-L102)使用字符串包含判断。[编辑时](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/controller/use-chat-controller.ts#L553-L564)据此筛选已选对象。直接调用函数复现了下表结果。没有向错误对象实际发信的证据。

| 原选择 | 编辑结果 | 当前返回 | 期望 |
| --- | --- | --- | --- |
| Research 对应 A | 改成 @Researcher | A | 清除旧绑定，重新选择后再提及 |
| 两个 Research 分别对应 A、B | 删除 B，只留 A 对应的文本 | A、B | 只留 A。无法确认来源时提示重选 |

选择时保存成员标识和文本范围。输入、粘贴、撤销、引用和恢复草稿时同步更新。手输同名文本不自动绑定。提交前再次检查群成员资格，失效时保留正文并要求重选。用 `tests/chat-channels/group-mention.test.tsx` 覆盖同名、前缀、中文标点、换群和退群。

编号 46 是模拟成员发送失败，47–49 是本机管理员与测试程序，56 是原型预设回复。验收用申请账号现场发送两轮不同顺序的物品，核对原群、目标作者、提及标识及答案顺序。有引用时核对消息标识。无引用且有多条可能对应的问题时保留待核对状态。

## 关键截图

**43 · 输入 @ 查看候选**　顺序受测试数据影响。重点核对浮层位置、间距和人物类型。

| #455 | #522 | dev 模拟成员 |
| --- | --- | --- |
| ![#455 输入 @ 查看候选](./evidence/J05/a19.png) | ![#522 输入 @ 查看候选](./evidence/J05/b19.png) | ![dev 模拟成员 输入 @ 查看候选](./evidence/J05/r19.png) |

**44 · 选中服务 Agent**　两侧均点击候选项选择 Research。可放大查看文字和输入光标。

| #455 | #522 | dev 模拟成员 |
| --- | --- | --- |
| ![#455 选中服务 Agent](./evidence/J05/a19s.png) | ![#522 选中服务 Agent](./evidence/J05/b19again.png) | ![dev 模拟成员 选中服务 Agent](./evidence/J05/r19s.png) |

**45 · 输入现场问题**　建议保留实际发送功能，统一输入栏宽度和提及样式。

| #455 | #522 | dev 模拟成员 |
| --- | --- | --- |
| ![#455 输入现场问题](./evidence/J05/a20.png) | ![#522 输入现场问题](./evidence/J05/b20.png) | ![dev 模拟成员 输入现场问题](./evidence/J05/r20.png) |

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

# 17–21 群内问答

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，未实测产品。

- [17-01 找到新群](./chat.md#17-01)　Alice · 从接待私聊转到正确的群
- [18-01 群聊和成员名册](./chat.md#18-01)　Alice · 核实本人、服务对象和入群结果
- [18-02 核对 Code 身份](./chat.md#18-02)　Alice · 区分同名 Agent
- [19-01 选择提及对象](./chat.md#19-01)　Alice · 把问题发给群内指定 Agent
- [20-01 发送现场问题](./chat.md#20-01)　Alice · 生成一条能当场核对的新问题
- [21-01 对照本次新回复](./chat.md#21-01)　Alice · 排除旧回复和固定答案

## 17-01

### 找到新群 · Alice

**目标**　从接待私聊转到正确的群

**进入条件**　已由任一路径加入

**页面内容**　打开群聊、最近会话、搜索

**操作与反馈**

1. 核对新出现的群名
2. 可点“打开群聊”或从最近会话进入
3. 另测搜索 Hyprial 服务群，选择同一条群记录

**异常与恢复**　未出现时先核实名册和同步状态。已是成员时不要重复申请

**验收**

- [ ] 两条路径都能找到原群
- [ ] 无历史消息也能打开
- [ ] 未获准时不能进入

**产品对照**　dev 需实测无消息群的发现和搜索索引同步，不能只测已有消息的群

[use-conversation-directory.ts](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/use-conversation-directory.ts) · [SearchView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat-search/impl/SearchView.tsx)

| Alice · 人工加入后 | Alice · 预批加入后 |
| --- | --- |
| [![Alice · 人工加入后](./shots/new.png)](./shots/new.png) | [![Alice · 预批加入后](./shots/newBot.png)](./shots/newBot.png) |

| Alice · 按群全名搜索 |
| --- |
| [![Alice · 按群全名搜索](./shots/search.png)](./shots/search.png) |


## 18-01

### 群聊和成员名册 · Alice

**目标**　核实本人、服务对象和入群结果

**进入条件**　已打开目标群

**页面内容**　群标题、群成员、添加记录、返回群聊

**操作与反馈**

1. 核对 Hyprial 服务群
2. 点“群成员”，查 Alice、小周、Code
3. 点 Code 看详情，或返回群聊去 19-01

**异常与恢复**　同名群按组织和成员核对。缺少 Code 时联系管理员，不替换成其他 Agent

**验收**

- [ ] 没有空白欢迎页
- [ ] 两条路径样例均为 3 位成员
- [ ] 返回保留原群

**产品对照**　原型添加记录用于说明路径，产品按真实名册验收，不要求新增记录接口

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx)

| Alice · 直接进入群聊 | Alice · 人工加入记录 |
| --- | --- |
| [![Alice · 直接进入群聊](./shots/group.png)](./shots/group.png) | [![Alice · 人工加入记录](./shots/list.png)](./shots/list.png) |

| Alice · 预批加入记录 |
| --- |
| [![Alice · 预批加入记录](./shots/listBot.png)](./shots/listBot.png) |


## 18-02

### 核对 Code 身份 · Alice

**目标**　区分同名 Agent

**进入条件**　在目标群成员列表

**页面内容**　Code、所有者、运行设备、Agent 标识

**操作与反馈**

1. 点 Code
2. 核对所有者小周和标识
3. 返回名册，再回原群

**异常与恢复**　身份不符停止提及。设备不可达时联系所有者

**验收**

- [ ] 不会打开个人 mobe 会话
- [ ] 查看详情不发送消息

**产品对照**　截图为问答完成后回查。设备信息是样例，产品按实际可见权限核对

[AgentPanelView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/agents/impl/panel/AgentPanelView.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| Alice · 问答后回查Code |
| --- |
| [![Alice · 问答后回查Code](./shots/card.png)](./shots/card.png) |


## 19-01

### 选择提及对象 · Alice

**目标**　把问题发给群内指定 Agent

**进入条件**　群内有 Code

**页面内容**　群输入框、提及成员候选、选中标记

**操作与反馈**

1. 输入 @
2. 从候选点 Code
3. 保留提及，继续写问题

**异常与恢复**　误选时删除标记重选。无候选时核对群名册

**验收**

- [ ] 选中前不发送
- [ ] 选中后绑定正确成员标识
- [ ] 纯文字同名不能算选中

**产品对照**　dev 需检查消息中的提及对象，截图只显示视觉状态

[MentionPopover.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/MentionPopover.tsx) · [Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx)

| Alice · 输入@ | Alice · 已选中Code |
| --- | --- |
| [![Alice · 输入@](./shots/mention.png)](./shots/mention.png) | [![Alice · 已选中Code](./shots/chosen.png)](./shots/chosen.png) |


## 20-01

### 发送现场问题 · Alice

**目标**　生成一条能当场核对的新问题

**进入条件**　已选中 Code

**页面内容**　提及标记、消息正文、发送

**操作与反馈**

1. 在标记后输入“请把松果、铅笔按这个顺序编号”
2. 按回车一次
3. 在本群核对发件人、对象和原文，再去 21-01

**异常与恢复**　发送失败保留原文和提及。回执未知时先查记录，避免重复

**验收**

- [ ] 只新增一条提问
- [ ] 没配置个人 AI 也能在群里提问

**产品对照**　产品用实际消息记录验证发送和提及，原型不能证明远端已收到

[Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx)

| Alice · 发送前草稿 |
| --- |
| [![Alice · 发送前草稿](./shots/question.png)](./shots/question.png) |


## 21-01

### 对照本次新回复 · Alice

**目标**　排除旧回复和固定答案

**进入条件**　本群已有刚才的提问

**页面内容**　原问题、回复者 Code、编号内容

**操作与反馈**

1. 核对 1. 松果和 2. 铅笔
2. 重新提及 Code，改问铅笔、松果
3. 核对新回复顺序也反转，实测再换两个现场物品

**异常与恢复**　超时先查发送状态和 Code 可用性。错人、错群、旧消息或顺序错均记录失败

**验收**

- [ ] 两次答案分别对应两次问题
- [ ] 回复者是 Code
- [ ] Alice 自己的 mobe 不代答

**产品对照**　原型用本地规则生成答案。产品需两台设备验证真实收发和执行

[MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx) · [AgentPanelView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/agents/impl/panel/AgentPanelView.tsx)

| Alice · 首次回答 | Alice · 交换顺序再问 |
| --- | --- |
| [![Alice · 首次回答](./shots/answer.png)](./shots/answer.png) | [![Alice · 交换顺序再问](./shots/reverse.png)](./shots/reverse.png) |

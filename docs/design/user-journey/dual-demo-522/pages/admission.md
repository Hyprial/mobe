# 13–16 申请与接待

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。原型版本为小周 bbef5d8c 和 Alice 3e288b40。历史 dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，当前 internal 版本待测。

- [13-01 从通讯录查找接待对象](./admission.md#13-01)　Alice · 按说明找到正确账号
- [13-02 打开普通私聊](./admission.md#13-02)　Alice · 确定消息发给谁
- [14-01 向真人说明意图](./admission.md#14-01)　Alice · 让小周收到普通消息
- [14-02 在接待 Agent 私聊确认](./admission.md#14-02)　Alice · 仅为明确目标请求一次授权
- [15-01 真人接收并回复](./admission.md#15-01)　小周 · 在普通私聊确认来人和目标群
- [15-02 创建者收到授权请求](./admission.md#15-02)　小周 · 核实申请人与本次操作
- [16A-01 从原群详情选择成员](./admission.md#16a-01)　小周 · 把正确账号加入已有群
- [16A-02 提交人工添加](./admission.md#16a-02)　小周 · 核实名册只新增 Alice
- [16B-01 群创建者授权一次](./admission.md#16b-01)　小周 · 只允许本次添加
- [16B-02 过期、拒绝或执行失败](./admission.md#16b-02)　Alice · 失败时避免误报和重复添加
- [16B-03 核实自动添加结果](./admission.md#16b-03)　Alice、小周 · 区分已授权、已执行和群可见

## 13-01

### 从通讯录查找接待对象 · Alice

**目标**　按说明找到正确账号

**进入条件**　当前组织是 Hyprial

**页面内容**　组织通讯录、姓名或账号、类型、归属和返回组织

**操作与反馈**

1. 从组织页打开通讯录
2. 输入 Mia 测无匹配
3. 清空后搜索 @zhou 或接待，核实账号及归属再打开私聊

**异常与恢复**　同名按账号区分。没有接待 Agent 时不得生成虚假联系人，改找邀请人核实

**验收**

- [ ] 不要求历史会话
- [ ] 联系人范围与当前组织一致
- [ ] 无匹配时不默认选择其他人

**产品对照**　使用通用组织名册和通讯录。接待人由邀请人说明，不能从群主身份自动推断

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/contacts/ContactsView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| Alice · 组织通讯录 | Alice · 无匹配 |
| --- | --- |
| [![Alice · 组织通讯录](./shots/contacts.png)](./shots/contacts.png) | [![Alice · 无匹配](./shots/none.png)](./shots/none.png) |

| Alice · 按账号搜索 | Alice · 接待Agent |
| --- | --- |
| [![Alice · 按账号搜索](./shots/find.png)](./shots/find.png) | [![Alice · 接待Agent](./shots/findBot.png)](./shots/findBot.png) |


## 13-02

### 打开普通私聊 · Alice

**目标**　确定消息发给谁

**进入条件**　已核实接待对象

**页面内容**　对话标题、普通消息框、发送

**操作与反馈**

1. 点小周或接待 Agent
2. 输入前核对会话标题和占位文字
3. 真人走 14-01，接待 Agent 走 14-02

**异常与恢复**　对象不符返回名册更正。不可达时说明原因

**验收**

- [ ] 打开私聊不会自动发送消息
- [ ] 没有预填的入群草稿或专用申请按钮
- [ ] 空会话可发言

**产品对照**　两条路线均从普通消息框起步，当前组织和会话接收者必须一致

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/contacts/ContactsView.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/ChatNewView.tsx) · [Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx)

| Alice · 小周私聊 | Alice · 接待Agent私聊 |
| --- | --- |
| [![Alice · 小周私聊](./shots/chatDM.png)](./shots/chatDM.png) | [![Alice · 接待Agent私聊](./shots/chatBot.png)](./shots/chatBot.png) |


## 14-01

### 向真人说明意图 · Alice

**目标**　让小周收到普通消息

**进入条件**　在与小周的私聊中

**页面内容**　消息框、发送、回复

**操作与反馈**

1. 输入“请拉我进 Hyprial 服务群”
2. 确认草稿未发出，按回车一次
3. 等小周阅读或追问，走 15-01

**异常与恢复**　发送失败保留原文，状态未知先看历史。测试问候、举例、引用和拒绝

**验收**

- [ ] 所有句式都只产生普通消息
- [ ] 没有入群待办、自动申请或自动加人
- [ ] 消息只在目标私聊出现一次

**产品对照**　私聊内容不产生授权，真人是否添加由有群权限的人决定

[Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx)

| Alice · 普通草稿 | Alice · 发送后的私聊 |
| --- | --- |
| [![Alice · 普通草稿](./shots/draftDM.png)](./shots/draftDM.png) | [![Alice · 发送后的私聊](./shots/pendingDM.png)](./shots/pendingDM.png) |


## 14-02

### 在接待 Agent 私聊确认 · Alice

**目标**　仅为明确目标请求一次授权

**进入条件**　已打开接待 Agent 私聊，尚未进群

**页面内容**　普通消息框、接待 Agent 回复、群全名和创建者账号

**操作与反馈**

1. 发“我想进群”
2. 收到追问后发“请拉我进 Hyprial 服务群”
3. 核对复述的组织、群和小周 @zhou
4. 在原私聊直接回复“确认”或“确认加入”，随后走 15-02

**异常与恢复**　确认前回复“取消”或否定，旧上下文失效。目标变更须重新复述。未确认时不能申请

**验收**

- [ ] 无额外确认页或专用按钮
- [ ] 取消、否定、引用、无目标和重复确认均不产生新的授权请求
- [ ] 只有本账号本会话的有效确认触发一次请求
- [ ] 确认后仍不是群成员

**产品对照**　历史 dev 有结构化申请入口。此处以原私聊交互为验收目标，后台仍需准确绑定组织、账号和群标识

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx)

| Alice · 目标不清时追问 | Alice · 复述群和创建者 |
| --- | --- |
| [![Alice · 目标不清时追问](./shots/ask.png)](./shots/ask.png) | [![Alice · 复述群和创建者](./shots/clarify.png)](./shots/clarify.png) |

| Alice · 取消后单独确认无效 | Alice · 同一私聊确认加入 |
| --- | --- |
| [![Alice · 取消后单独确认无效](./shots/cancel.png)](./shots/cancel.png) | [![Alice · 同一私聊确认加入](./shots/pendingBot.png)](./shots/pendingBot.png) |


## 15-01

### 真人接收并回复 · 小周

**目标**　在普通私聊确认来人和目标群

**进入条件**　Alice 发出消息

**页面内容**　最近会话、私聊历史、回复

**操作与反馈**

1. 点最近会话里的 Alice，核对账号和原文
2. 可追问、拒绝或回复“好的，我现在添加你。”
3. 需要添加时走 16A-01

**异常与恢复**　群名不全先问清楚。未核实账号或目标时不能加人

**验收**

- [ ] 双方收发无需手动刷新，最近会话同步更新
- [ ] 双方均不出现“某某发来一条消息”浮动提醒
- [ ] 只读或回复不会改变名册

**产品对照**　保留正常消息和会话更新。此项只约束普通真人私聊的收件浮动提醒

[MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx) · [use-conversation-directory.ts](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/use-conversation-directory.ts) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 最近会话出现Alice | 小周 · 收到原文 |
| --- | --- |
| [![小周 · 最近会话出现Alice](./shots/notice.png)](./shots/notice.png) | [![小周 · 收到原文](./shots/received.png)](./shots/received.png) |

| 小周 · 回复Alice |
| --- |
| [![小周 · 回复Alice](./shots/reply.png)](./shots/reply.png) |


## 15-02

### 创建者收到授权请求 · 小周

**目标**　核实申请人与本次操作

**进入条件**　Alice 已在接待 Agent 私聊明确确认

**页面内容**　接待 Agent 请求、查看授权

**操作与反馈**

1. 先核对 Alice 仅说出群名时无请求
2. Alice 确认后查看接待 Agent 请求
3. 进入 16B-01

**异常与恢复**　未收到先核对实际群创建者和确认消息。重复确认不能重复请求

**验收**

- [ ] 请求显示正确群和申请人
- [ ] 不同账号的接待私聊互不可见
- [ ] 未授权时名册不变

**产品对照**　核对群创建者身份和执行者。普通私聊不会进入此流程

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 收到一次授权请求 |
| --- |
| [![小周 · 收到一次授权请求](./shots/noticeBot.png)](./shots/noticeBot.png) |


## 16A-01

### 从原群详情选择成员 · 小周

**目标**　把正确账号加入已有群

**进入条件**　小周具有目标群添加权限

**页面内容**　顶部群名、群详情、群成员、＋ 添加成员、搜索、复选框、取消、确定

**操作与反馈**

1. 从最近会话打开 Hyprial 服务群
2. 点顶部群名，默认展示群成员
3. 点“＋ 添加成员”，搜索 Alice
4. 核对 @alice，勾选本人，确认已选 1 位

**异常与恢复**　无匹配先清除搜索，区分已在群、名册未同步和无权限。取消后名册不变

**验收**

- [ ] 聊天区不外露独立群成员按钮
- [ ] 不能误选 Alice 的 Agent
- [ ] 无权限账号看不到添加入口且无权提交
- [ ] 未确认时名册不变

**产品对照**　按目标群权限判断，不能只看组织所有者。选择使用复选框，保留服务端权限校验

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [GroupNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/GroupNewView.tsx)

| 小周 · 原群聊天 | 小周 · 群详情默认成员 |
| --- | --- |
| [![小周 · 原群聊天](./shots/before.png)](./shots/before.png) | [![小周 · 群详情默认成员](./shots/panel.png)](./shots/panel.png) |

| 小周 · 待选择 | 小周 · 仅选中Alice |
| --- | --- |
| [![小周 · 待选择](./shots/members.png)](./shots/members.png) | [![小周 · 仅选中Alice](./shots/selected.png)](./shots/selected.png) |


## 16A-02

### 提交人工添加 · 小周

**目标**　核实名册只新增 Alice

**进入条件**　已选 1 位，目标为原服务群

**页面内容**　确定、添加结果、群成员

**操作与反馈**

1. 点一次“确定”
2. 点原群顶部群名，核对新增账号和人数
3. Alice 从 17-01 查收

**异常与恢复**　超时先查名册。若已加入则同步显示，仍未加入才重试

**验收**

- [ ] 样例人数从 2 变 3
- [ ] 没有创建同名新群
- [ ] Alice 只出现一次

**产品对照**　产品以群成员记录为准，成功提示只是反馈

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx)

| 小周 · 添加成功 |
| --- |
| [![小周 · 添加成功](./shots/added.png)](./shots/added.png) |


## 16B-01

### 群创建者授权一次 · 小周

**目标**　只允许本次添加

**进入条件**　当前账号是该群创建者

**页面内容**　组织、加入者、群聊、群创建者、执行者、授权一次、拒绝

**操作与反馈**

1. 点“查看授权”，核对本次群和 @alice
2. 点“授权一次”后等待执行，去 16B-03
3. 另测拒绝或过期，去 16B-02

**异常与恢复**　信息不符时拒绝。过期或已使用的授权需要重新申请

**验收**

- [ ] 组织所有者不能仅凭组织身份代批
- [ ] 授权仅绑定本次请求、账号和群
- [ ] 点击授权时不能立即宣告入群成功

**产品对照**　原型使用 60 秒有效期。产品按实际授权时间验证，不能跨群复用

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 核对授权范围 |
| --- |
| [![小周 · 核对授权范围](./shots/approve.png)](./shots/approve.png) |


## 16B-02

### 过期、拒绝或执行失败 · Alice

**目标**　失败时避免误报和重复添加

**进入条件**　授权已过期、被拒绝或执行失败

**页面内容**　接待 Agent 的结果消息、普通输入框

**操作与反馈**

1. 在原私聊阅读原因并核对名册
2. 确认未加入后，必要时重新说明群名并确认
3. 创建者对新请求另行决定

**异常与恢复**　回执未知时先查群名册。已加入只需等待同步

**验收**

- [ ] 过期或拒绝均不执行
- [ ] 执行失败明确显示原因
- [ ] 旧授权不能复用
- [ ] 失败后单发确认不能重启旧请求

**产品对照**　用实际失效和拒绝结果验证。测试控制不是产品入口

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx)

| Alice · 授权过期 |
| --- |
| [![Alice · 授权过期](./shots/expired.png)](./shots/expired.png) |


## 16B-03

### 核实自动添加结果 · Alice、小周

**目标**　区分已授权、已执行和群可见

**进入条件**　群创建者已授权一次

**页面内容**　接待回复、添加结果、群名册

**操作与反馈**

1. Alice 看到正在添加，尚未视为完成
2. 小周等待执行结果，在群详情核对名册
3. Alice 从 17-01 独立确认

**异常与恢复**　回执未知先核实名册。成员已存在但会话延迟时等待同步

**验收**

- [ ] 只添加指定账号一次
- [ ] 其他群和其他成员不变
- [ ] 无需小周再次手动选人
- [ ] 成功反馈不代替申请方可见性

**产品对照**　原型通过本地计时分开状态。产品需要核实真实执行与许可消耗

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| Alice等待执行 | 小周收到执行结果 |
| --- | --- |
| [![Alice等待执行](./shots/executing.png)](./shots/executing.png) | [![小周收到执行结果](./shots/approved.png)](./shots/approved.png) |

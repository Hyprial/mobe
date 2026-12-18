# 13–16 申请与接待

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，未实测产品。

- [13-01 查找接待对象](./admission.md#13-01)　Alice · 找到邀请指定的联系人
- [13-02 打开指定私聊](./admission.md#13-02)　Alice · 确认申请会发给谁
- [14-01 私聊管理员申请入群](./admission.md#14-01)　Alice · 向小周发出明确申请
- [14-02 交给接待 Agent](./admission.md#14-02)　Alice · 向正确群提交可核实的申请
- [15-01 接待端核对申请](./admission.md#15-01)　小周 · 防止同名误加和加错群
- [16A-01 在已有群选择成员](./admission.md#16a-01)　小周 · 只选申请人本人
- [16A-02 提交人工添加](./admission.md#16a-02)　小周 · 核实名册只新增 Alice
- [16B-01 群创建者预批一次](./admission.md#16b-01)　小周 · 仅授权这一次添加
- [16B-02 过期后重新申请](./admission.md#16b-02)　Alice · 恢复失效申请
- [16B-03 核实自动添加结果](./admission.md#16b-03)　小周 · 确认接待 Agent 完成加人

## 13-01

### 查找接待对象 · Alice

**目标**　找到邀请指定的联系人

**进入条件**　当前组织为 Hyprial

**页面内容**　组织通讯录、姓名或账号、返回组织、目标群

**操作与反馈**

1. 输入 Mia 验证空结果
2. 清空，输入小周或接待
3. 按账号和类型选中目标，进入 13-02

**异常与恢复**　同名时核对账号或所有者。无结果先清除筛选，再检查组织和名册同步

**验收**

- [ ] 搜索只显示当前范围内的匹配项
- [ ] 未找到时不自动选择其他人

**产品对照**　原型突出接待对象。dev 通讯录需核对 Agent 是否可搜索及身份展示

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/contacts/ContactsView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| Alice · 组织通讯录 | Alice · 无匹配 |
| --- | --- |
| [![Alice · 组织通讯录](./shots/contacts.png)](./shots/contacts.png) | [![Alice · 无匹配](./shots/none.png)](./shots/none.png) |

| Alice · 查管理员 | Alice · 查接待Agent |
| --- | --- |
| [![Alice · 查管理员](./shots/find.png)](./shots/find.png) | [![Alice · 查接待Agent](./shots/findBot.png)](./shots/findBot.png) |


## 13-02

### 打开指定私聊 · Alice

**目标**　确认申请会发给谁

**进入条件**　已核实接待身份，不要求有历史消息

**页面内容**　会话标题、目标群名、填写申请、输入框

**操作与反馈**

1. 选择小周或接待 Agent
2. 核对标题和 Hyprial 服务群
3. 小周走 14-01，接待 Agent 走 14-02

**异常与恢复**　对象不对则返回名册。不能私聊时说明原因并允许改选

**验收**

- [ ] 打开会话不发消息
- [ ] 空会话可以开始输入

**产品对照**　原型有“填写申请”快捷操作。产品需区分私聊和正式申请入口

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/contacts/ContactsView.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/ChatNewView.tsx) · [Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx)

| Alice · 管理员私聊 | Alice · 接待Agent私聊 |
| --- | --- |
| [![Alice · 管理员私聊](./shots/chatDM.png)](./shots/chatDM.png) | [![Alice · 接待Agent私聊](./shots/chatBot.png)](./shots/chatBot.png) |


## 14-01

### 私聊管理员申请入群 · Alice

**目标**　向小周发出明确申请

**进入条件**　打开小周私聊

**页面内容**　填写申请、消息草稿、发送、查看申请

**操作与反馈**

1. 点“填写申请”
2. 核对“我已加入 Hyprial，请拉我进‘Hyprial 服务群’。”
3. 按回车发送一次，等待 15-01

**异常与恢复**　发送失败保留原文。结果未知先查会话再重试。发错群名先更正

**验收**

- [ ] 填入草稿时小周无通知
- [ ] 发送后原文只出现一次
- [ ] “不要拉我入群”不能触发加人

**产品对照**　普通私聊由管理员核实。原型识别文案模拟通知，不能把关键词当授权

[Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx) · [MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx)

| Alice · 待发送 | Alice · 等待管理员 |
| --- | --- |
| [![Alice · 待发送](./shots/draftDM.png)](./shots/draftDM.png) | [![Alice · 等待管理员](./shots/pendingDM.png)](./shots/pendingDM.png) |


## 14-02

### 交给接待 Agent · Alice

**目标**　向正确群提交可核实的申请

**进入条件**　接待 Agent 私聊已打开

**页面内容**　原型有填写申请和查看申请。产品还需完整群名、群编号

**操作与反馈**

1. 原型填写同一申请并发送
2. 产品点“申请加入服务群”，填完整群名和管理员提供的 g. 开头群编号
3. 核对申请，确认并发送，等待 15-01

**异常与恢复**　缺编号向管理员索取。名称和编号不符先更正，已经等待时不重复发起

**验收**

- [ ] 提交前可取消
- [ ] 提交后仍非成员
- [ ] 普通聊天不能替代正式申请

**产品对照**　dev 使用结构化申请。截图只验证原型私聊，产品必须另测编号校验和确认步骤

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [Composer.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/composer/Composer.tsx)

| Alice · 申请草稿 | Alice · 等待预批 |
| --- | --- |
| [![Alice · 申请草稿](./shots/draftBot.png)](./shots/draftBot.png) | [![Alice · 等待预批](./shots/pendingBot.png)](./shots/pendingBot.png) |


## 15-01

### 接待端核对申请 · 小周

**目标**　防止同名误加和加错群

**进入条件**　Alice 已发送，当前使用小周窗口

**页面内容**　核对申请、申请人、目标群、接待对象、原消息、查看私聊

**操作与反馈**

1. 打开通知，核对 Alice 和 @alice
2. 对照原文、群全名和目标群身份
3. 人工走 16A-01，接待 Agent 走 16B-01

**异常与恢复**　账号不符或群名不全时返回私聊询问。未收到时查发送状态和当前组织

**验收**

- [ ] 小周无需手动刷新
- [ ] 只查看信息不会增加成员

**产品对照**　原型合并展示核对信息。dev 人工路径看私聊，预批路径看正式申请

[MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx)

| 小周 · 收到申请 | 小周 · 查看私聊 |
| --- | --- |
| [![小周 · 收到申请](./shots/notice.png)](./shots/notice.png) | [![小周 · 查看私聊](./shots/received.png)](./shots/received.png) |

| 小周 · 核对原文 |
| --- |
| [![小周 · 核对原文](./shots/review.png)](./shots/review.png) |


## 16A-01

### 在已有群选择成员 · 小周

**目标**　只选申请人本人

**进入条件**　小周有该群加人权限

**页面内容**　添加成员、搜索联系人、复选框、已选数量、取消、确定

**操作与反馈**

1. 从核对页点“添加成员”或进入已有群资料
2. 搜索 Alice，核对账号，勾选本人
3. 取消勾选再选中，确认已选 1 位

**异常与恢复**　无匹配时清除筛选。分别提示已在群、名册未同步和权限不足。取消后返回原群

**验收**

- [ ] 不能选中已在群成员
- [ ] 不误选 Alice 的 Agent
- [ ] 未确认时名册不变

**产品对照**　dev 群资料和新建群仍用开关。目标用复选框表示待提交选择，保持添加权限不变

[GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx) · [GroupNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/GroupNewView.tsx)

| 小周 · 未选择 | 小周 · 选中Alice |
| --- | --- |
| [![小周 · 未选择](./shots/members.png)](./shots/members.png) | [![小周 · 选中Alice](./shots/selected.png)](./shots/selected.png) |


## 16A-02

### 提交人工添加 · 小周

**目标**　核实名册只新增 Alice

**进入条件**　已选 1 位，目标为原服务群

**页面内容**　确定、添加结果、群成员

**操作与反馈**

1. 点一次“确定”
2. 打开群成员，核对新增账号和人数
3. Alice 在 17-01 查收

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

### 群创建者预批一次 · 小周

**目标**　仅授权这一次添加

**进入条件**　当前为目标群创建者，已收到正式申请

**页面内容**　申请人、目标群、接待对象、预批一次、让申请过期

**操作与反馈**

1. 核对账号和群标识
2. 正常点“预批一次”去 16B-03
3. 异常测试点“让申请过期”去 16B-02

**异常与恢复**　信息不符不预批。授权尚未使用时验证撤销，刷新确认状态

**验收**

- [ ] 不手动选人
- [ ] 其他账号和其他群不能使用本次授权

**产品对照**　dev 有 60 秒预批有效期及撤销状态。原型过期按钮只用于测试

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 接待申请 | 小周 · 核对后预批 |
| --- | --- |
| [![小周 · 接待申请](./shots/noticeBot.png)](./shots/noticeBot.png) | [![小周 · 核对后预批](./shots/approve.png)](./shots/approve.png) |


## 16B-02

### 过期后重新申请 · Alice

**目标**　恢复失效申请

**进入条件**　旧申请已过期且 Alice 不在群里

**页面内容**　过期消息、填写申请、输入框

**操作与反馈**

1. 检查群列表确认尚未加入
2. 重新填写并发送一次
3. 小周只对新申请执行 16B-01

**异常与恢复**　状态未知先同步。若已在群里直接去 17-01

**验收**

- [ ] 旧申请不再执行
- [ ] 新申请须重新预批

**产品对照**　原型手动触发过期。产品需验证真实超时和撤销后旧授权均不能复用

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx)

| Alice · 已过期 |
| --- |
| [![Alice · 已过期](./shots/expired.png)](./shots/expired.png) |


## 16B-03

### 核实自动添加结果 · 小周

**目标**　确认接待 Agent 完成加人

**进入条件**　本次预批仍有效

**页面内容**　执行结果、群成员、成员数量

**操作与反馈**

1. 等执行返回
2. 打开原群名册核对 Alice
3. 请 Alice 在 17-01 核对可见性

**异常与恢复**　预批成功但执行失败时检查成员和授权状态，不能直接报告已加入

**验收**

- [ ] 一次授权只添加一个指定账号
- [ ] 重复执行不新增记录
- [ ] 群创建者无需再选人

**产品对照**　原型同步给出结果。产品分开验预批、执行和授权已消耗三个状态

[Admission.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/admission/Admission.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 执行后群聊 |
| --- |
| [![小周 · 执行后群聊](./shots/approved.png)](./shots/approved.png) |

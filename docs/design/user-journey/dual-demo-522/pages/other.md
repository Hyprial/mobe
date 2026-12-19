# X 其他入口

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。原型版本为小周 bbef5d8c 和 Alice 3e288b40。历史 dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，当前 internal 版本待测。

- [X01 新建与新对话](./other.md#x01)　小周 · 从主界面开始对话
- [X02 通讯录发消息](./other.md#x02)　小周 · 从通用入口发起私聊
- [X03 创建自定义 Agent](./other.md#x03)　小周 · 主动创建有独立职责的 Agent
- [X04 编辑自定义 Agent](./other.md#x04)　小周 · 调整已有 Agent
- [X05 新建群聊](./other.md#x05)　小周 · 另建一个群聊
- [X06 查看群成员资料](./other.md#x06)　小周 · 确认群成员身份
- [X07 动态](./other.md#x07)　小周 · 在左下角查看动态

## X01

### 新建与新对话 · 小周

**目标**　从主界面开始对话

**进入条件**　已登录

**页面内容**　新建、新对话、新建群聊、创建 Agent、通讯录、邀请成员

**操作与反馈**

1. 点“新建”
2. 选“新对话”，核对空白会话
3. 返回后可从同一菜单选择其他任务

**异常与恢复**　点空白关闭菜单，不产生会话

**验收**

- [ ] 未发送时无对外消息
- [ ] 各入口打开对应页面

**产品对照**　dev 新对话需核对真实可选对象，原型空会话仅示意入口

[Sidebar.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/shell/Sidebar.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/ChatNewView.tsx)

| 小周 · 新建菜单 | 小周 · 新对话 |
| --- | --- |
| [![小周 · 新建菜单](./shots/newMenu.png)](./shots/newMenu.png) | [![小周 · 新对话](./shots/direct.png)](./shots/direct.png) |


## X02

### 通讯录发消息 · 小周

**目标**　从通用入口发起私聊

**进入条件**　从新建菜单打开通讯录

**页面内容**　姓名或名称、账号、类型、Agent 归属

**操作与反馈**

1. 从“新建
2. 通讯录”进入组织通讯录
3. 核对接待 Agent 归属和 @desk
4. 点对应联系人，核对标题后返回

**异常与恢复**　对象不可达时说明原因。当前组织没有接待 Agent 时不展示该对象

**验收**

- [ ] 联系人和 Agent 类型可区分
- [ ] 不会自动发送消息

**产品对照**　原型可见对象为样例，产品保持 dev 入口和实际可达范围

[ContactsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/contacts/ContactsView.tsx) · [ChatNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/ChatNewView.tsx)

| 小周 · 通讯录列表 |
| --- |
| [![小周 · 通讯录列表](./shots/directory.png)](./shots/directory.png) |


## X03

### 创建自定义 Agent · 小周

**目标**　主动创建有独立职责的 Agent

**进入条件**　从新建菜单点创建 Agent

**页面内容**　名称、职责、添加引擎、运行方式、模型、创建后立即启动、创建、取消

**操作与反馈**

1. 填写排期助手和“按日期整理任务”
2. 点“＋ 添加引擎”，选择已接入的 Codex 和模型
3. 核对运行方式，再点创建

**异常与恢复**　无引擎时去设置配置。若允许稍后配置，不能显示已启动。必填缺失保留草稿

**验收**

- [ ] 不在创建页重复授权
- [ ] 取消不新增
- [ ] 只有主动创建才新增独立会话

**产品对照**　引擎、模型和启动条件以 dev 支持范围为准。此流程与首次启用 mobe 分开

[AgentEditView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/agents/impl/edit/AgentEditView.tsx) · [EngineSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/EngineSetup.tsx)

| 小周 · 未接入引擎 | 小周 · 已配置引擎 |
| --- | --- |
| [![小周 · 未接入引擎](./shots/createAgent.png)](./shots/createAgent.png) | [![小周 · 已配置引擎](./shots/agentEngine.png)](./shots/agentEngine.png) |

| 小周 · 填写完毕 |
| --- |
| [![小周 · 填写完毕](./shots/agentFilled.png)](./shots/agentFilled.png) |


## X04

### 编辑自定义 Agent · 小周

**目标**　调整已有 Agent

**进入条件**　已创建排期助手

**页面内容**　编辑、名称、职责、引擎、运行设置、保存、取消

**操作与反馈**

1. 在排期助手会话点编辑
2. 修改职责和已配置引擎，保存
3. 再打开核对

**异常与恢复**　模型不可用时保留原配置并提示重新选择。取消不覆盖旧值

**验收**

- [ ] 保存不新增同名 Agent
- [ ] 原 mobe 会话不受影响

**产品对照**　运行方式、模型和权限按 dev 实际能力验收，原型欢迎消息不代表启动成功

[AgentPanelView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/agents/impl/panel/AgentPanelView.tsx) · [AgentEditView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/agents/impl/edit/AgentEditView.tsx)

| 小周 · 创建后会话 | 小周 · 编辑页面 |
| --- | --- |
| [![小周 · 创建后会话](./shots/agentChat.png)](./shots/agentChat.png) | [![小周 · 编辑页面](./shots/agentEdit.png)](./shots/agentEdit.png) |


## X05

### 新建群聊 · 小周

**目标**　另建一个群聊

**进入条件**　此操作独立于加入已有服务群

**页面内容**　群名、成员搜索、复选框、已选成员、创建群聊

**操作与反馈**

1. 没有组织时先创建组织
2. 在已有组织新建群聊，输入未被占用的群名“晨会”，选 Code
3. 创建后核对新群和原有两个群

**异常与恢复**　无权限时说明申请条件。提交失败保留已选项并查重

**验收**

- [ ] 创建者自动加入且不重复
- [ ] 示例新群共 2 位，已有群和名册不变
- [ ] 取消不会建群

**产品对照**　dev 选择控件为开关，目标改成复选框。保留其他所有者的 Agent 所需审批

[GroupNewView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/new/GroupNewView.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 无组织 | 小周 · 已选Code |
| --- | --- |
| [![小周 · 无组织](./shots/newGroup.png)](./shots/newGroup.png) | [![小周 · 已选Code](./shots/createGroup.png)](./shots/createGroup.png) |

| 小周 · 建群后 |
| --- |
| [![小周 · 建群后](./shots/made.png)](./shots/made.png) |


## X06

### 查看群成员资料 · 小周

**目标**　确认群成员身份

**进入条件**　已打开晨会群

**页面内容**　顶部群名、群成员、成员详情、身份

**操作与反馈**

1. 点顶部群名打开群详情
2. 点成员详情，再点小周，核对身份为群创建者
3. 返回原群

**异常与恢复**　资料不可见时保留返回入口，不能错误展示其他成员信息

**验收**

- [ ] 详情与所选成员一致
- [ ] 查看不修改权限

**产品对照**　此图是群内资料，和 13-01 申请前查联系人分开验收

[PersonPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/PersonPanel.tsx) · [GroupPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/panel/GroupPanel.tsx)

| 小周 · 群内查看本人 |
| --- |
| [![小周 · 群内查看本人](./shots/person.png)](./shots/person.png) |


## X07

### 动态 · 小周

**目标**　在左下角查看动态

**进入条件**　已进入主界面

**页面内容**　动态、筛选、查看全部动态

**操作与反馈**

1. 点左下角“动态”
2. 打开筛选，检查无匹配时的提示
3. 点“查看全部动态”恢复列表

**异常与恢复**　加载失败提供重试。清空筛选后仍无记录时展示空状态

**验收**

- [ ] 入口可见
- [ ] 无匹配和加载失败可区分
- [ ] 清除筛选不删除内容

**产品对照**　原型展示空状态，真实数据和筛选范围须在 dev 有记录时验证

[Sidebar.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/shell/Sidebar.tsx) · [FeedBlockView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/feed/impl/blocks/view/FeedBlockView.tsx)

| 小周 · 筛选空结果 |
| --- |
| [![小周 · 筛选空结果](./shots/feed.png)](./shots/feed.png) |

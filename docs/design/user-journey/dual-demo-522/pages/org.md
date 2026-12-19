# 09–12 组织邀请与切换

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。原型版本为小周 bbef5d8c 和 Alice 3e288b40。历史 dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，当前 internal 版本待测。

- [09-01 核实已有组织与服务群](./org.md#09-01)　小周 · 确定接待的是哪个已有群
- [09-02 复制组织链接并另发说明](./org.md#09-02)　小周 · 让 Alice 知道加入哪个组织、入群联系谁、进群后问谁
- [10-01 输入并核对邀请](./org.md#10-01)　Alice · 提交前确认目标和当前身份
- [11-01 确认加入组织](./org.md#11-01)　Alice · 取得组织成员身份
- [12-01 已有成员切换组织](./org.md#12-01)　Alice · 无须再次加入即可找到接待人

## 09-01

### 核实已有组织与服务群 · 小周

**目标**　确定接待的是哪个已有群

**进入条件**　已在 Hyprial，有邀请权限。示例中小周是服务群创建者

**页面内容**　当前组织、组织通讯录、群名、邀请成员、新建群聊

**操作与反馈**

1. 打开 Hyprial，核对服务群与设计评审群是两个不同群
2. 进入服务群，点顶部群名，检查小周和 Code，确认 Alice 不在群内
3. 若独立测试建组织，从组织菜单点加入或创建组织，在创建页填名并提交

**异常与恢复**　重名先核实现有组织。无目标群时请邀请人核实，不能用另建同名群替代

**验收**

- [ ] 原服务群的标识和成员明确
- [ ] 建组织、建群、邀请分别执行，互不代办
- [ ] 两个已有群彼此独立

**产品对照**　预置数据仅用于复演。真实验收用实际群标识和有权限的账号

[OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx) · [OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgSwitcherView.tsx)

| 小周 · 已有组织和两个群 | 小周 · 另测创建组织 |
| --- | --- |
| [![小周 · 已有组织和两个群](./shots/org.png)](./shots/org.png) | [![小周 · 另测创建组织](./shots/createOrg.png)](./shots/createOrg.png) |


## 09-02

### 复制组织链接并另发说明 · 小周

**目标**　让 Alice 知道加入哪个组织、入群联系谁、进群后问谁

**进入条件**　邀请人已核实组织和群

**页面内容**　新建、邀请成员、复制链接、返回组织

**操作与反馈**

1. 从“新建
2. 邀请成员”复制链接
3. 单独发送“组织 Hyprial，群名 Hyprial 服务群，私聊小周 @zhou 或接待 Agent @desk，群内提及小周的 Code”
4. Alice 收到两部分后走 10-01

**异常与恢复**　复制失败可手动复制。旧链接失效时重新生成。缺说明向邀请人索取

**验收**

- [ ] 粘贴值只有本次组织链接
- [ ] 单人链接不能供第二位新成员使用
- [ ] 不预设收件人，不把群名或服务对象当作链接内容

**产品对照**　产品保留单人组织邀请。多人申请另见 #1209。另发说明由邀请人完成

[InviteDialog.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/dialogs/InviteDialog.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| 小周 · 单人组织邀请 | 小周 · 复制成功 |
| --- | --- |
| [![小周 · 单人组织邀请](./shots/invite.png)](./shots/invite.png) | [![小周 · 复制成功](./shots/copied.png)](./shots/copied.png) |


## 10-01

### 输入并核对邀请 · Alice

**目标**　提交前确认目标和当前身份

**进入条件**　已登录，已收到邀请。可未接入 AI

**页面内容**　加入 / 创建组织、加入、邀请码或邀请链接、加入组织

**操作与反馈**

1. 点“加入 / 创建组织”，在加入页先粘贴无效值
2. 替换为单人组织链接，核对 Hyprial 和 Alice @alice
3. 非成员走 11-01，已是成员走 12-01

**异常与恢复**　无效时留在输入页更正。无法确认组织名时退出核实，不盲目提交

**验收**

- [ ] 不会自动提交
- [ ] 无效输入不改变成员状态
- [ ] 预览不消耗链接，也不推断群名

**产品对照**　dev 区分邀请与申请。需核实真实邀请能否在提交前解析名称，原型能读取本地样例

[OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgSwitcherView.tsx)

| Alice · 手动打开 | Alice · 无效输入 |
| --- | --- |
| [![Alice · 手动打开](./shots/join.png)](./shots/join.png) | [![Alice · 无效输入](./shots/badLink.png)](./shots/badLink.png) |

| Alice · 提交前预览 |
| --- |
| [![Alice · 提交前预览](./shots/preview.png)](./shots/preview.png) |


## 11-01

### 确认加入组织 · Alice

**目标**　取得组织成员身份

**进入条件**　邀请有效且当前账号尚未加入

**页面内容**　加入组织、当前组织、本人、组织通讯录

**操作与反馈**

1. 点一次“加入组织”
2. 核对当前组织 Hyprial，Alice 标记为本人
3. 点“组织通讯录”去 13-01

**异常与恢复**　超时先查成员状态。已加入则同步，未加入且链接失效再索取新链接

**验收**

- [ ] 小周端邀请显示已使用
- [ ] Alice 出现在组织名册，尚未进入群聊

**产品对照**　dev 有等待和重试状态。需分别验证成员同步和邀请消耗，不能以关闭窗口为成功

[OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx) · [InviteDialog.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/dialogs/InviteDialog.tsx)

| Alice · 加入后名册 |
| --- |
| [![Alice · 加入后名册](./shots/joined.png)](./shots/joined.png) |


## 12-01

### 已有成员切换组织 · Alice

**目标**　无须再次加入即可找到接待人

**进入条件**　已在 Hyprial，当前位于另一组织，例如设计工作室

**页面内容**　当前组织下拉按钮、你所在的组织、组织列表

**操作与反馈**

1. 在原组织留一条未发的私聊草稿
2. 打开组织列表选择 Hyprial
3. 核对标题和名册，从组织通讯录走 13-01
4. 切回原组织核对草稿

**异常与恢复**　切换失败保留原组织和原名册，重试后再发送私聊

**验收**

- [ ] 已有成员不消耗新邀请
- [ ] 名册和会话随组织切换
- [ ] 切回原会话时草稿仍在

**产品对照**　已在目标组织时直接查名册。新成员加入与已有成员切换分开测试

[OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgSwitcherView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| Alice · 从另一组织切换 | Alice · 回到目标组织 |
| --- | --- |
| [![Alice · 从另一组织切换](./shots/switch.png)](./shots/switch.png) | [![Alice · 回到目标组织](./shots/switched.png)](./shots/switched.png) |

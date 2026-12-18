# 09–12 组织邀请与切换

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，未实测产品。

- [09-01 准备已有组织和服务群](./org.md#09-01)　小周 · 让邀请指向已有群
- [09-02 复制邀请和交代接待方式](./org.md#09-02)　小周 · 让 Alice 明确加入哪里、入群找谁、进群后问谁
- [10-01 输入并核对邀请](./org.md#10-01)　Alice · 提交前确认目标和当前身份
- [11-01 确认加入组织](./org.md#11-01)　Alice · 取得组织成员身份
- [12-01 已有成员切换组织](./org.md#12-01)　Alice · 无须再次加入即可找到接待人

## 09-01

### 准备已有组织和服务群 · 小周

**目标**　让邀请指向已有群

**进入条件**　已登录。有现成组织时直接切换，有群时不再建群

**页面内容**　加入 / 创建组织、创建、组织名称、组织通讯录、邀请成员

**操作与反馈**

1. 在“创建”填写 Hyprial
2. 点“创建组织”，核对自己是创建者
3. 原型点“准备示例服务群”，进入邀请页。产品核对已有群内有小周和 Code

**异常与恢复**　重名或无权创建时保留名称，改名或返回切换组织。缺少目标群时先联系群创建者

**验收**

- [ ] 已有组织无需重新创建
- [ ] 准备群后 Alice 尚未入群

**产品对照**　示例按钮仅用于布置原型数据。产品从组织管理和真实群名册确认

[OrgDialogView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgDialogView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx) · [OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgSwitcherView.tsx)

| 小周 · 创建组织 | 小周 · 创建成功 |
| --- | --- |
| [![小周 · 创建组织](./shots/createOrg.png)](./shots/createOrg.png) | [![小周 · 创建成功](./shots/org.png)](./shots/org.png) |


## 09-02

### 复制邀请和交代接待方式 · 小周

**目标**　让 Alice 明确加入哪里、入群找谁、进群后问谁

**进入条件**　有邀请权限，目标群为 Hyprial 服务群

**页面内容**　邀请链接、入群说明、复制链接、返回组织

**操作与反馈**

1. 点“邀请成员”或沿用准备后的邀请页
2. 复制链接，另附组织名、完整群名、私聊小周或接待 Agent、群内提及 @Code 的说明
3. 将信息交给 Alice，进入 10-01

**异常与恢复**　复制失败允许选取原文。已用或过期时生成新链接，旧链接不能再发给下一人

**验收**

- [ ] 粘贴值与本次链接一致
- [ ] 每条仅一人使用，界面不预填收件人

**产品对照**　dev 有生成和复制操作。原型把说明放在同页，复制链接不等于复制说明。多人申请另见 #1209

[InviteDialog.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/dialogs/InviteDialog.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| 小周 · 邀请说明 | 小周 · 复制成功 |
| --- | --- |
| [![小周 · 邀请说明](./shots/invite.png)](./shots/invite.png) | [![小周 · 复制成功](./shots/copied.png)](./shots/copied.png) |


## 10-01

### 输入并核对邀请 · Alice

**目标**　提交前确认目标和当前身份

**进入条件**　已登录，已收到邀请。可未接入 AI

**页面内容**　加入 / 创建组织、加入、邀请码或邀请链接、加入组织

**操作与反馈**

1. 主动打开“加入”，先粘贴 test-invalid
2. 替换为有效链接，核对 Hyprial、Alice 和目标群
3. 非成员走 11-01，已是成员走 12-01

**异常与恢复**　无效时留在输入页更正。无法确认组织名时退出核实，不盲目提交

**验收**

- [ ] 登录不自动弹窗
- [ ] 错误输入没有成员变更
- [ ] 预览不消耗链接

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

**页面内容**　加入组织、当前组织、本人、查找接待对象

**操作与反馈**

1. 点一次“加入组织”
2. 核对当前组织 Hyprial，Alice 标记为本人
3. 点“查找接待对象”去 13-01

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

**进入条件**　已经属于 Hyprial。原型另建“设计工作室”模拟当前在别处

**页面内容**　当前组织下拉按钮、你所在的组织、组织列表

**操作与反馈**

1. 打开组织列表，选择 Hyprial
2. 核对标题和名册，点“查找接待对象”
3. 若已在目标组织直接去 13-01

**异常与恢复**　切换失败保留原组织和原名册，重试后再发送私聊

**验收**

- [ ] 不消耗新邀请
- [ ] 不会把设计工作室的成员带入目标名册

**产品对照**　dev 从组织列表切换。另建组织只是测试准备，11 和 12 是两条分支

[OrgSwitcherView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/entry/OrgSwitcherView.tsx) · [OrgManageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/org/impl/manage/OrgManageView.tsx)

| Alice · 从另一组织切换 | Alice · 回到目标组织 |
| --- | --- |
| [![Alice · 从另一组织切换](./shots/switch.png)](./shots/switch.png) | [![Alice · 回到目标组织](./shots/switched.png)](./shots/switched.png) |

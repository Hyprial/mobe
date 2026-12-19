# S 用户设置与依赖

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。原型版本为小周 bbef5d8c 和 Alice 3e288b40。历史 dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，当前 internal 版本待测。

- [S01 用户设置入口](./settings.md#s01)　Alice · 按任务找到独立设置项
- [S02 显示名称](./settings.md#s02)　Alice · 更新对外显示名称
- [S03 更换头像](./settings.md#s03)　Alice · 让会话和账号显示同一头像
- [S04 外观](./settings.md#s04)　Alice · 调整配色
- [S05 语言与时区](./settings.md#s05)　Alice · 核对显示偏好
- [S06 账号与登录](./settings.md#s06)　Alice · 确认正在使用的账号和设备
- [S07 退出本机登录](./settings.md#s07)　Alice · 安全结束本机登录
- [S08 接入 AI 列表](./settings.md#s08)　Alice、小周 · 查看全部已接入引擎
- [S09 新增和复用引擎](./settings.md#s09)　Alice · 添加第二个引擎并保留第一个
- [S10 第三方依赖](./settings.md#s10)　Alice · 安装本机缺少的工具

## S01

### 用户设置入口 · Alice

**目标**　按任务找到独立设置项

**进入条件**　已登录

**页面内容**　左下角我的账号、设置、当前设备、个人资料、偏好、账号

**操作与反馈**

1. 点头像再点“设置”
2. 选择对应设置项，在当前区域展开或进入详情
3. 返回设置首页

**异常与恢复**　误入详情时返回。关闭后保持原会话

**验收**

- [ ] 首页不重复展示账号头像卡
- [ ] 接入 AI 先显示入口
- [ ] 不在这里加入组织

**产品对照**　dev 账号与设备组件分开，原型把入口归在同一设置页

[Sidebar.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/shell/Sidebar.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx) · [DeviceSettings.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/DeviceSettings.tsx)

| Alice · 账号菜单 | Alice · 设置首页 |
| --- | --- |
| [![Alice · 账号菜单](./shots/menu.png)](./shots/menu.png) | [![Alice · 设置首页](./shots/settings.png)](./shots/settings.png) |


## S02

### 显示名称 · Alice

**目标**　更新对外显示名称

**进入条件**　设置首页个人资料

**页面内容**　显示名称、保存

**操作与反馈**

1. 打开显示名称，修改为 Alice Chen
2. 保存，返回设置再打开核对

**异常与恢复**　空值时提示补全。保存失败保留输入，放弃时恢复原值

**验收**

- [ ] 保存后显示新名称
- [ ] 账号标识不变

**产品对照**　按 dev 账号资料校验，跨端同步须另测

[UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 编辑名称 |
| --- |
| [![Alice · 编辑名称](./shots/profile.png)](./shots/profile.png) |


## S03

### 更换头像 · Alice

**目标**　让会话和账号显示同一头像

**进入条件**　个人资料中点头像

**页面内容**　图片上传、形状、颜色、完成

**操作与反馈**

1. 选形状和颜色，核对预览
2. 另测上传合规图片
3. 点“完成”，返回检查左下角

**异常与恢复**　超限或格式不符时说明限制。取消保留旧头像

**验收**

- [ ] 有图片优先展示图片
- [ ] 无图片展示所选图形
- [ ] 错误文件不覆盖旧头像

**产品对照**　图片格式和大小以产品上传限制为准，原型预览不证明已上传

[AvatarPageView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/avatar/impl/page/AvatarPageView.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 头像编辑 |
| --- |
| [![Alice · 头像编辑](./shots/avatar.png)](./shots/avatar.png) |


## S04

### 外观 · Alice

**目标**　调整配色

**进入条件**　设置首页偏好

**页面内容**　浅色、深色、跟随系统

**操作与反馈**

1. 依次切换浅色和深色
2. 选择跟随系统，切换系统主题
3. 返回设置

**异常与恢复**　主题不可用时恢复上一次选择

**验收**

- [ ] 文字和按钮在两种主题均可读
- [ ] 切换后当前会话不丢失

**产品对照**　需实测系统主题联动和重启后的偏好

[UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 外观选项 |
| --- |
| [![Alice · 外观选项](./shots/appearance.png)](./shots/appearance.png) |


## S05

### 语言与时区 · Alice

**目标**　核对显示偏好

**进入条件**　设置首页偏好

**页面内容**　中文、English、时区

**操作与反馈**

1. 进入语言与时区
2. 切换语言和时区，再返回检查选项
3. 恢复初始选择

**异常与恢复**　不可用的选项保留原值并提示

**验收**

- [ ] 切换偏好不改变账号
- [ ] 选择结果与摘要一致

**产品对照**　原型展示候选项。dev 是否支持完整翻译和时区持久化待核实，不据此增加后端需求

[UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 语言与时区 |
| --- |
| [![Alice · 语言与时区](./shots/language.png)](./shots/language.png) |


## S06

### 账号与登录 · Alice

**目标**　确认正在使用的账号和设备

**进入条件**　已登录

**页面内容**　账号、登录方式、这台机器、退出本机登录

**操作与反馈**

1. 点“账号与登录”
2. 核对 Alice 和设备
3. 返回或选择退出

**异常与恢复**　身份不符先停止使用，再确认登录状态

**验收**

- [ ] 设备与当前会话一致
- [ ] 只查看不会退出

**产品对照**　产品以真实身份和设备状态为准

[UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx) · [LogoutConfirmView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/LogoutConfirmView.tsx)

| Alice · 本机登录信息 |
| --- |
| [![Alice · 本机登录信息](./shots/account.png)](./shots/account.png) |


## S07

### 退出本机登录 · Alice

**目标**　安全结束本机登录

**进入条件**　从账号菜单或账号与登录进入

**页面内容**　退出影响说明、退出登录

**操作与反馈**

1. 阅读本机后台服务与 Agent 的影响
2. 先取消核对会话仍在
3. 再次打开并确认，返回未登录入口

**异常与恢复**　失败时保留可重试状态，未确认不能退出

**验收**

- [ ] 取消无影响
- [ ] 确认后无法直接查看之前的聊天
- [ ] 不误停后台服务

**产品对照**　退出仅影响当前登录。后台服务与 Agent 运行情况需在真实产品核实

[LogoutConfirmView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/LogoutConfirmView.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 确认退出 |
| --- |
| [![Alice · 确认退出](./shots/logout.png)](./shots/logout.png) |


## S08

### 接入 AI 列表 · Alice、小周

**目标**　查看全部已接入引擎

**进入条件**　设置首页点接入 AI

**页面内容**　已接入引擎、＋ 添加、详情、返回列表

**操作与反馈**

1. 空列表点“＋ 添加”去 S09
2. 已有记录点 Codex，查看服务商、授权方式和模型
3. 返回列表

**异常与恢复**　加载失败时提供重试，不把请求失败展示为未配置

**验收**

- [ ] 进入列表不会自动开始新增
- [ ] 不展示完整密钥
- [ ] 不重复列出同一绑定

**产品对照**　dev 按已有绑定展示。详情只呈现能读到的字段，不能从引擎名称推断授权

[DeviceSettings.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/DeviceSettings.tsx) · [ProviderSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ProviderSetup.tsx)

| Alice空列表 | 小周已有引擎 |
| --- | --- |
| [![Alice空列表](./shots/engines.png)](./shots/engines.png) | [![小周已有引擎](./shots/enginesFull.png)](./shots/enginesFull.png) |

| 小周查看绑定 |
| --- |
| [![小周查看绑定](./shots/binding.png)](./shots/binding.png) |


## S09

### 新增和复用引擎 · Alice

**目标**　添加第二个引擎并保留第一个

**进入条件**　可从空列表开始，复用测试先接入 Claude Code

**页面内容**　＋ 添加、AI 引擎、授权方式、保存

**操作与反馈**

1. 点“＋ 添加”，按 05–06 选择 Codex 和 API Key
2. 已装 Magpie 时只补 Codex
3. 保存，返回列表核对 Claude Code 和 Codex

**异常与恢复**　取消返回原列表。授权失败仅重试新配置

**验收**

- [ ] 已有配置仍可用
- [ ] 没有额外的开始对话步骤
- [ ] 不创建第二个 mobe

**产品对照**　设置页新增与首次保存并启动分开验收，产品逐项核对可用组合

[DeviceSettings.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/DeviceSettings.tsx) · [EngineSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/EngineSetup.tsx) · [ProviderSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ProviderSetup.tsx)

| Alice · 新增引擎 | Alice · 仅补缺项 |
| --- | --- |
| [![Alice · 新增引擎](./shots/addEngine.png)](./shots/addEngine.png) | [![Alice · 仅补缺项](./shots/reuseTool.png)](./shots/reuseTool.png) |

| Alice · 两种引擎并存 |
| --- |
| [![Alice · 两种引擎并存](./shots/two.png)](./shots/two.png) |


## S10

### 第三方依赖 · Alice

**目标**　安装本机缺少的工具

**进入条件**　用户设置中点第三方依赖

**页面内容**　工具状态、安装、自动安装、手动安装、查看版本

**操作与反馈**

1. 选择 Magpie，点“安装”
2. 自动安装见 05-03，手动安装见 05-04
3. 返回列表点“查看版本”

**异常与恢复**　下载失败可重试或改手动。已安装但服务未就绪时提示启动或复检

**验收**

- [ ] 不随客户端强制安装
- [ ] 已可用项不重复下载
- [ ] 未安装也可加入组织和群聊

**产品对照**　原型模拟安装。产品须核实真实下载、校验、取消、安装、启动和版本检测

[DeviceTools.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/DeviceTools.tsx) · [ToolInstall.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ToolInstall.tsx)

| Alice · 依赖清单 | Alice · 安装方式 |
| --- | --- |
| [![Alice · 依赖清单](./shots/tools.png)](./shots/tools.png) | [![Alice · 安装方式](./shots/installMode.png)](./shots/installMode.png) |

| Alice · 已就绪 | Alice · 查看版本 |
| --- | --- |
| [![Alice · 已就绪](./shots/installed.png)](./shots/installed.png) | [![Alice · 查看版本](./shots/version.png)](./shots/version.png) |

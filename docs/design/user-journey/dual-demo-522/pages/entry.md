# 01–04 安装与登录

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，未实测产品。

- [01-01 下载桌面版](./entry.md#01-01)　Alice · 取得能在本机打开的安装包
- [02-01 安装并打开](./entry.md#02-01)　Alice · 首次启动 mobe
- [02-02 欢迎页](./entry.md#02-02)　Alice · 用一次操作进入账号页
- [03-01 登录或注册](./entry.md#03-01)　Alice、小周 · 区分新用户和已有账号
- [03-02 注册与邮箱验证](./entry.md#03-02)　Alice · 让新账号完成验证和设备授权
- [04-01 等待授权](./entry.md#04-01)　Alice · 把浏览器的授权结果交回正确的设备
- [04-02 首次进入 mobe](./entry.md#04-02)　Alice、小周 · 确认登录成功，选择个人使用或入群

## 01-01

### 下载桌面版 · Alice

**目标**　取得能在本机打开的安装包

**进入条件**　尚未安装，从下载页进入

**页面内容**　macOS、Windows、Linux 三选一。下载按钮随当前选择变化

**操作与反馈**

1. 选择 Windows，再切回 macOS
2. 核对下载按钮
3. 下载并打开对应文件，进入 02-01

**异常与恢复**　下载中断保留系统选择并提供重试。系统不匹配时回到平台选择

**验收**

- [ ] 切换系统后按钮和下载目标一致
- [ ] 下载失败不能显示已安装

**产品对照**　原型点击即进入模拟安装。dev 打包说明描述 macOS 安装方式，其他平台和真实下载须分别核包

[README.md](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/packaging/clients/README.md)

| Alice · 选择系统 |
| --- |
| [![Alice · 选择系统](./shots/download.png)](./shots/download.png) |


## 02-01

### 安装并打开 · Alice

**目标**　首次启动 mobe

**进入条件**　已选好系统

**页面内容**　安装并打开 mobe、返回下载页。显示所选桌面版

**操作与反馈**

1. 核对平台
2. 点“安装并打开 mobe”
3. 首次启动进入欢迎页

**异常与恢复**　返回时不创建账号。安装或初始化失败说明原因并允许原环境重试

**验收**

- [ ] 首次打开能看到立即加入
- [ ] 未装 AI 引擎也能启动到登录入口

**产品对照**　模拟一步完成。dev 的 macOS 安装包有离线启动资源，仍需测真实权限和干净设备

[README.md](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/packaging/clients/README.md)

| Alice · 安装确认 |
| --- |
| [![Alice · 安装确认](./shots/install.png)](./shots/install.png) |


## 02-02

### 欢迎页 · Alice

**目标**　用一次操作进入账号页

**进入条件**　未登录，安装完成

**页面内容**　仅展示问候、欢迎语和“立即加入”。不放代理或第二个登录按钮

**操作与反馈**

1. 点“立即加入”
2. 在新窗口打开 03-01，原窗口进入 04-01 等待

**异常与恢复**　弹窗被拦截时提供同页登录。取消后回此页

**验收**

- [ ] 一次点击就能看到登录或注册
- [ ] 不能再要求点一次“去登录”才能打开账号页

**产品对照**　原型直达。dev 仍有“立即加入”和“去登录”两个入口，前者先切到登录说明页。需合并入口

[FirstUseWelcome.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseWelcome.tsx)

| Alice · 首次启动 |
| --- |
| [![Alice · 首次启动](./shots/welcome.png)](./shots/welcome.png) |


## 03-01

### 登录或注册 · Alice、小周

**目标**　区分新用户和已有账号

**进入条件**　从欢迎页打开账号页

**页面内容**　显示对应示例身份、登录、注册示例账号、取消。两个文件各用自己的身份

**操作与反馈**

1. Alice 点“注册示例账号”进入 03-02
2. 小周已有账号直接登录，回到 04-02

**异常与恢复**　取消不保留已登录状态。身份不对时终止当前授权，重新选择账号

**验收**

- [ ] 小周无需重复注册
- [ ] Alice 注册完成后主窗口显示 Alice 的身份

**产品对照**　原型用固定身份。dev 客户端将登录注册交给浏览器。真实账号选择和跨窗口回调需联测

[AccountProgressPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/AccountProgressPanel.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice注册入口 | 小周已有账号 |
| --- | --- |
| [![Alice注册入口](./shots/login.png)](./shots/login.png) | [![小周已有账号](./shots/loginZ.png)](./shots/loginZ.png) |


## 03-02

### 注册与邮箱验证 · Alice

**目标**　让新账号完成验证和设备授权

**进入条件**　选择注册，尚无已验证身份

**页面内容**　示例邮箱可编辑。验证示例邮箱、重新发送验证邮件、返回登录。验证后显示注册并授权

**操作与反馈**

1. 检查邮箱格式
2. 未收到时点重发
3. 验证最新邮件
4. 核对授权对象后点“注册并授权”

**异常与恢复**　格式错误留在输入处。过期邮件换新邮件，重复点击不得重复注册

**验收**

- [ ] 格式错误不能进入授权
- [ ] 验证完成能返回原窗口，重发不会创建第二个账号

**产品对照**　原型只有本地校验与模拟重发。dev 进度面板只反映登录状态，真实邮件送达和失效规则需由账号服务验证

[AccountProgressPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/AccountProgressPanel.tsx)

| Alice · 示例邮箱 | Alice · 重新发送 |
| --- | --- |
| [![Alice · 示例邮箱](./shots/register.png)](./shots/register.png) | [![Alice · 重新发送](./shots/resend.png)](./shots/resend.png) |

| Alice · 邮箱验证完成 |
| --- |
| [![Alice · 邮箱验证完成](./shots/verify.png)](./shots/verify.png) |


## 04-01

### 等待授权 · Alice

**目标**　把浏览器的授权结果交回正确的设备

**进入条件**　外部账号窗口尚未完成

**页面内容**　等待登录、在此页登录、取消登录。等待中不显示已登录

**操作与反馈**

1. 保留原窗口
2. 切到外部页完成授权
3. 回读当前账号与设备状态，进入首页

**异常与恢复**　关闭外部窗口时可改用同页登录。取消后丢弃迟到的回调

**验收**

- [ ] 等待状态不能提前进入首页
- [ ] 取消后重新授权，只有本轮账号生效

**产品对照**　原型通过窗口消息返回。dev 还有确认中、未知状态、刷新和取消。需保留结果未确认的提示

[AccountProgressPanel.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/AccountProgressPanel.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/account/impl/settings/UserSettingsView.tsx)

| Alice · 原窗口等待 |
| --- |
| [![Alice · 原窗口等待](./shots/waiting.png)](./shots/waiting.png) |


## 04-02

### 首次进入 mobe · Alice、小周

**目标**　确认登录成功，选择个人使用或入群

**进入条件**　登录完成，当前设备尚未接入 AI

**页面内容**　主会话为 mobe。开始设置、暂时跳过、加入或创建组织。已有有效配置时省略引导

**操作与反馈**

1. 开始设置去 05-01
2. 只需入群时点暂时跳过，走 09-01 或 10-01
3. 后续仍可通过设置接入

**异常与恢复**　设备读取失败提供重试，不把未知状态当成无配置。账号不符时退出

**验收**

- [ ] 跳过后不自动弹出组织窗口
- [ ] 未配置 AI 仍可进入组织和群聊

**产品对照**　原型在原会话引导。dev 已允许先入群，并单独处理设备准备。需核对登录后是否重复引导

[FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx) · [MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx)

| Alice首次登录 | 小周暂时跳过 |
| --- | --- |
| [![Alice首次登录](./shots/home.png)](./shots/home.png) | [![小周暂时跳过](./shots/skip.png)](./shots/skip.png) |

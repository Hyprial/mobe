# 05–08 接入 AI 与首答

[全部页面](./README.md) · [旅程总览](../README.md)

截图来自小周和 Alice 两个 HTML 原型。每张图标明操作者和状态，点击可放大。勾选项是产品验收标准，默认未验收。原型版本为小周 bbef5d8c 和 Alice 3e288b40。历史 dev 对照来自 [f73a982](https://github.com/Hyprial/mobe/tree/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53) 的源码，当前 internal 版本待测。

- [05-00 个人 mobe 接入页](./ai.md#05-00)　Alice、小周 · 只在使用个人 mobe 时要求接入 AI
- [05-01 检测环境与选择引擎](./ai.md#05-01)　Alice · 只准备本次需要的工具
- [05-02 原生与网关接入](./ai.md#05-02)　Alice · 避免给原生路径多装一个网关
- [05-03 自动安装](./ai.md#05-03)　Alice · 经用户确认后补齐必要依赖
- [05-04 手动安装与复检](./ai.md#05-04)　Alice · 从官方指引返回并继续授权
- [06-01 输入 API Key](./ai.md#06-01)　Alice · 选择服务商后立即输入密钥
- [06-02 账号登录与服务商](./ai.md#06-02)　Alice · 在当前页确定唯一授权目标
- [06-03 外部授权窗口](./ai.md#06-03)　Alice、小周 · 让用户知道正在授权哪个账号和引擎
- [06-04 保存并启动](./ai.md#06-04)　Alice · 让 mobe 在原会话直接可用
- [06-05 启动失败与重试](./ai.md#06-05)　Alice · 只恢复失败的步骤
- [07-01 在原会话发首问](./ai.md#07-01)　Alice · 未加入组织就能向 mobe 发问
- [08-01 核对个人首答](./ai.md#08-01)　Alice · 确认模型确实可用

## 05-00

### 个人 mobe 接入页 · Alice、小周

**目标**　只在使用个人 mobe 时要求接入 AI

**进入条件**　客户端已登录，当前设备没有可用的个人 AI

**页面内容**　为 mobe 接入 AI、开始设置、暂时跳过。侧栏始终保留组织和已有会话入口

**操作与反馈**

1. 点“和 mobe 对话”
2. 要个人问答时点“开始设置”去 05-01
3. 只参与群聊时直接用侧栏走 09–21，或点“暂时跳过”进入当前组织或加入入口
4. 切回 mobe 核对状态

**异常与恢复**　读取失败显示原因和重试。取消配置或已有历史消息时也不显示未就绪的聊天输入框

**验收**

- [ ] 双方未接入时均只有接入引导，无普通问候、快捷提问、输入框或底部配置条
- [ ] 不点跳过也能使用组织、私聊和群聊
- [ ] 切回未接入的个人会话仍是接入页
- [ ] 成功启动后原会话才可提问

**产品对照**　同一设备分别测首次进入、过去跳过和授权失效。不得清空历史记录或影响其他会话

[FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx) · [MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx) · [Sidebar.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/shell/Sidebar.tsx)

| Alice未加入组织 | 小周已有组织 |
| --- | --- |
| [![Alice未加入组织](./shots/home.png)](./shots/home.png) | [![小周已有组织](./shots/zhou.png)](./shots/zhou.png) |


## 05-01

### 检测环境与选择引擎 · Alice

**目标**　只准备本次需要的工具

**进入条件**　从开始设置或设置中的添加进入

**页面内容**　新设备示例默认 Codex、API Key。可选 Codex、Claude Code、Pi、Antigravity。缺项列在下方

**操作与反馈**

1. 读取已装工具和运行状态
2. 网关可用且有一个兼容引擎时即可继续
3. 选择引擎，再选授权方式。缺项走 05-03，齐备走 06-01 或 06-02

**异常与恢复**　检测失败与未安装分开。只复检变化项。切换授权方式不能触发整机重查

**验收**

- [ ] 仅有 Magpie 和 Pi 时可继续
- [ ] 另两个引擎缺失不阻塞 Pi

**产品对照**　原型从本地记录判断。dev 按所选引擎和网关状态计算依赖，首次设置仍有独立的供应商操作。需对齐唯一可用项的默认选择

[DeviceTools.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/DeviceTools.tsx) · [FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx)

| Alice · 首次缺少工具 | Alice · Pi多服务商 |
| --- | --- |
| [![Alice · 首次缺少工具](./shots/setup.png)](./shots/setup.png) | [![Alice · Pi多服务商](./shots/multiple.png)](./shots/multiple.png) |

| Alice · Claude账号模式 |
| --- |
| [![Alice · Claude账号模式](./shots/claude.png)](./shots/claude.png) |


## 05-02

### 原生与网关接入 · Alice

**目标**　避免给原生路径多装一个网关

**进入条件**　在引擎选择中点 Antigravity

**页面内容**　原生、Magpie 两种接入方式。原生默认，服务商为 Google

**操作与反馈**

1. 选择原生
2. 核对只要求 Antigravity
3. 改选 Magpie，再比较缺项，按所选路径继续

**异常与恢复**　切回原生不应自动安装 Magpie。原生凭据缺失时提示对应授权

**验收**

- [ ] 原生路径无网关也可继续
- [ ] 网关授权不能冒充原生凭据

**产品对照**　dev 明确区分原生 Google 登录或自有密钥与另行授权 Magpie。原型仅模拟选择和结果，不验证凭据归属

[DeviceTools.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/DeviceTools.tsx) · [SetupChoices.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/SetupChoices.tsx)

| Alice · 原生接入 | Alice · 改选网关 |
| --- | --- |
| [![Alice · 原生接入](./shots/native.png)](./shots/native.png) | [![Alice · 改选网关](./shots/gateway.png)](./shots/gateway.png) |


## 05-03

### 自动安装 · Alice

**目标**　经用户确认后补齐必要依赖

**进入条件**　接入页列出缺项

**页面内容**　安装所需工具、查看安装指引、取消。进度显示本次工具和阶段

**操作与反馈**

1. 核对清单并点安装
2. 下载、校验、安装、复检
3. 返回原配置，沿用引擎、服务商和授权方式

**异常与恢复**　取消后可继续操作。校验失败不执行程序，部分失败只重试缺项。结果未知先检查本机

**验收**

- [ ] 未点安装不下载
- [ ] 取消不会把全部工具标成已安装
- [ ] 完成后不自动授权

**产品对照**　原型按计时器推进。dev 有下载确认、摘要校验、取消和未知状态。应保留安全确认并实测中断恢复

[ToolInstall.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ToolInstall.tsx) · [DeviceTools.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/DeviceTools.tsx)

| Alice · 安装进度 | Alice · 中途取消 |
| --- | --- |
| [![Alice · 安装进度](./shots/progress.png)](./shots/progress.png) | [![Alice · 中途取消](./shots/cancelInstall.png)](./shots/cancelInstall.png) |


## 05-04

### 手动安装与复检 · Alice

**目标**　从官方指引返回并继续授权

**进入条件**　已选 Pi、账号登录、Anthropic，工具缺失

**页面内容**　每种工具显示安装方法。有来源时显示官方链接。底部提供“我已安装，重新检测”和取消

**操作与反馈**

1. 查看对应工具
2. 完成安装后复检
3. 全部就绪返回 Pi，继续 Anthropic 登录

**异常与恢复**　仍缺工具时留在指引，仅列失败项。取消保留配置选择

**验收**

- [ ] 复检后仍是 Pi 和 Anthropic
- [ ] 复检成功不等于账号已授权

**产品对照**　原型只模拟复检。产品分别验证尚未安装、版本异常和服务未启动时的提示与恢复

[DeviceTools.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/DeviceTools.tsx) · [ToolInstall.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ToolInstall.tsx)

| Alice · 手动指引 | Alice · 复检 |
| --- | --- |
| [![Alice · 手动指引](./shots/manualGuide.png)](./shots/manualGuide.png) | [![Alice · 复检](./shots/checking.png)](./shots/checking.png) |

| Alice · 回到原选择 |
| --- |
| [![Alice · 回到原选择](./shots/piReady.png)](./shots/piReady.png) |


## 06-01

### 输入 API Key · Alice

**目标**　选择服务商后立即输入密钥

**进入条件**　选中 API Key，依赖就绪

**页面内容**　当前页展示服务商、遮蔽输入框、示例填充和确认密钥。已有授权可复用

**操作与反馈**

1. 选择 DeepSeek
2. 输入测试用密钥
3. 确认密钥，进入 06-04

**异常与恢复**　空值和 invalid 不提交。切换服务商清除旧输入。不得写入日志

**验收**

- [ ] 选 API Key 后不再点第二个入口
- [ ] 无效值留在当前页，改正后继续

**产品对照**　原型以示例输入判定。dev 按服务商目录和权限显示密钥框。需回读有效凭据，不能只按非空判成功

[ProviderSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ProviderSetup.tsx) · [SetupChoices.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/SetupChoices.tsx)

| Alice · 同页输入 | Alice · 示例密钥无效 |
| --- | --- |
| [![Alice · 同页输入](./shots/key.png)](./shots/key.png) | [![Alice · 示例密钥无效](./shots/invalid.png)](./shots/invalid.png) |


## 06-02

### 账号登录与服务商 · Alice

**目标**　在当前页确定唯一授权目标

**进入条件**　选择账号登录，工具已准备或正在补齐

**页面内容**　Codex 对应 OpenAI，Claude Code 对应 Anthropic，Pi 可选 OpenAI 或 Anthropic。仅一个服务商时直接显示登录按钮

**操作与反馈**

1. 单选路径点“使用 OpenAI 账号登录”
2. 多选路径留在当前页切换服务商再点对应登录按钮
3. 进入 06-03

**异常与恢复**　已有有效授权可复用。服务商变更时重新核对能力，不沿用错误账号

**验收**

- [ ] 单一服务商不出现独立选择页
- [ ] Pi 切换后按钮和授权目标同时改变

**产品对照**　原型直接给出登录按钮。dev 已有对应按钮，但首次设置卡仍展示“选择供应商登录”。需统一两个入口

[FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx) · [ProviderSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ProviderSetup.tsx) · [SetupChoices.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/SetupChoices.tsx)

| Alice · Codex直接登录 | Alice · Pi页内选择 |
| --- | --- |
| [![Alice · Codex直接登录](./shots/single.png)](./shots/single.png) | [![Alice · Pi页内选择](./shots/multiple.png)](./shots/multiple.png) |

| Alice · 选中Anthropic |
| --- |
| [![Alice · 选中Anthropic](./shots/piReady.png)](./shots/piReady.png) |


## 06-03

### 外部授权窗口 · Alice、小周

**目标**　让用户知道正在授权哪个账号和引擎

**进入条件**　点服务商登录，授权窗口已打开

**页面内容**　核对服务商、示例身份和引擎。继续并授权或取消

**操作与反馈**

1. 点继续并授权
2. 关闭授权窗口
3. 回到发起配置的页面并读取授权结果

**异常与恢复**　取消、窗口被拦截或超时均保留上一步选择。未授权时允许重新登录

**验收**

- [ ] 取消后不能进入启动成功态
- [ ] 再次授权仅更新所选引擎

**产品对照**　截图均为模拟授权页。dev 有独立订阅登录对话框，真实回调、超时和账号绑定需用测试账号核验

[SubscriptionLoginDialog.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/SubscriptionLoginDialog.tsx) · [ProviderSetup.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/model/impl/views/ProviderSetup.tsx)

| Alice与OpenAI | Alice与Anthropic |
| --- | --- |
| [![Alice与OpenAI](./shots/oauth.png)](./shots/oauth.png) | [![Alice与Anthropic](./shots/anthropic.png)](./shots/anthropic.png) |

| 小周与Google | Alice · 取消后返回 |
| --- | --- |
| [![小周与Google](./shots/google.png)](./shots/google.png) | [![Alice · 取消后返回](./shots/denied.png)](./shots/denied.png) |


## 06-04

### 保存并启动 · Alice

**目标**　让 mobe 在原会话直接可用

**进入条件**　引擎可用、授权有效且有兼容模型

**页面内容**　确认页显示引擎、授权、模型、保存并启动和返回配置

**操作与反馈**

1. 核对配置
2. 有多个模型且无有效默认值时先选择
3. 点一次保存并启动，锁定提交
4. 保存配置并启动，回读运行状态后返回 mobe

**异常与恢复**　返回时保留非敏感选择。无可用模型时回配置。保存失败保留输入，启动失败走 06-05

**验收**

- [ ] 连续提交只产生一份绑定
- [ ] 启动前不显示已就绪
- [ ] 原 mobe 会话和草稿保留，独立 Agent 数量不变

**产品对照**　原型显示示例模型并直接绑定 mobe。dev 有启动与对话入口，但仍可能要求选择接收 Agent。需验证默认模型、原会话和启动回读

[FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx) · [MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx)

| Alice · 密钥配置 | Alice · 账号配置 |
| --- | --- |
| [![Alice · 密钥配置](./shots/launch.png)](./shots/launch.png) | [![Alice · 账号配置](./shots/loginLaunch.png)](./shots/loginLaunch.png) |

| Alice · 正在启动 |
| --- |
| [![Alice · 正在启动](./shots/starting.png)](./shots/starting.png) |


## 06-05

### 启动失败与重试 · Alice

**目标**　只恢复失败的步骤

**进入条件**　已保存个人绑定，引擎未能启动或返回结果超时

**页面内容**　配置已保存、失败原因、重试启动、返回配置

**操作与反馈**

1. 核对失败信息
2. 保留原授权和引擎
3. 已知失败时只重试启动，状态未知时先查询
4. 在原会话确认已启动

**异常与恢复**　状态未知时先查引擎，已运行就直接返回。凭据失效只重做授权

**验收**

- [ ] 重试不再安装或创建助手
- [ ] 发送“请只回答 37 加 26 的结果”收到 63

**产品对照**　实际测试分别记录保存、运行状态查询和启动结果。重复保存不算恢复成功

[FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/app/first-use/FirstUseSetupCard.tsx) · [MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx)

| Alice · 已保存但启动失败 | Alice · 重试后回到原会话 |
| --- | --- |
| [![Alice · 已保存但启动失败](./shots/fail.png)](./shots/fail.png) | [![Alice · 重试后回到原会话](./shots/retry.png)](./shots/retry.png) |


## 07-01

### 在原会话发首问 · Alice

**目标**　未加入组织就能向 mobe 发问

**进入条件**　首次启动成功，仍在个人会话

**页面内容**　顶部仍是 mobe。显示当前引擎，底部输入框及发送按钮

**操作与反馈**

1. 输入“请把买菜、还书列成两条待办”
2. 按回车或点发送
3. 在原会话看到一条本人消息

**异常与恢复**　引擎不可用时保留草稿，配置后回原位置，不能重复转发

**验收**

- [ ] 无需先加入组织
- [ ] 发送不打开第二个对话或接收人选择器

**产品对照**　原型在原会话发送。dev 对话卡仍有写好问题后选择个人 Agent 和确认新草稿的路径。这是主流程差异

[MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx) · [QuestionPicker.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/assistant/QuestionPicker.tsx)

| Alice · 已启动 | Alice · 发送前草稿 |
| --- | --- |
| [![Alice · 已启动](./shots/started.png)](./shots/started.png) | [![Alice · 发送前草稿](./shots/firstQ.png)](./shots/firstQ.png) |


## 08-01

### 核对个人首答 · Alice

**目标**　确认模型确实可用

**进入条件**　第 07 步本人问题已出现

**页面内容**　同一会话的回复、可选创建待办助手和暂不创建

**操作与反馈**

1. 核对买菜、还书各一项
2. 点暂不创建
3. 更换问题再问一次，继续 09-01

**异常与恢复**　超时保留原问题。旧回复、其他会话的答案或固定欢迎语不算成功

**验收**

- [ ] 两项内容和顺序正确
- [ ] 未主动创建时最近会话没有额外助手

**产品对照**　原型按本地规则回复。dev 需用真实推理结果和同一会话标识验收，另选 Agent 的对照结果单独记录

[MessageRow.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/message/MessageRow.tsx) · [MobeCard.tsx](https://github.com/Hyprial/mobe/blob/f73a98283f6e02f42ccbd8f96ed694db9d5ffc53/gui/src/features/chat/impl/recents/MobeCard.tsx)

| Alice · 原会话回复 |
| --- |
| [![Alice · 原会话回复](./shots/firstA.png)](./shots/firstA.png) |

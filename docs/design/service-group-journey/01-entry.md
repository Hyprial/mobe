# J01 · 从下载到登录后返回邀请（第 1–4 步和第 9 步入口）

受邀者登录或注册后就能继续加入组织。账号已登录时直接进入 J02。
个人 AI 接入和首次个人对话都留到入群后，由用户主动选择。

| 页面或状态 | #522 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 欢迎页 | 居中卡片最大宽度 430 px，圆角 24 px。绿色形象占上半区。下方只有全宽的“立即加入”。 | 卡内靠左排列橙色头像和 24 px 标题。圆角 28 px。“请先登录”下有两个并排按钮。 | 恢复插画、居中标题与单个主按钮。保留已有账号的登录入口，改为次要文字。 |
| 登录与注册 | 卡片内可选示例登录或注册。注册页有“注册并授权”。 | “立即加入”进入带进度的登录说明。“去登录”转账号设置。说明把配置 AI 引擎写成下一步。 | 先说明浏览器会打开登录或注册页。用同一张卡展示返回位置。 |
| 浏览器验证与授权 | 示例按钮直接推进，不发验证邮件。 | 外部页面负责注册、邮箱验证和授权。客户端显示授权码、有效期和等待结果。 | 保留真实验证。返回客户端前保留邀请上下文。超时、取消、拒绝或账号不符时给出恢复入口。 |
| 账号设置、设备准备与首次设置卡 | 准备中显示进度，断网可重试。成功后进入工具选择。 | 账号状态未确认时可刷新。设备就绪后主按钮引导配置 AI 引擎。 | 保留设备就绪检查。受邀者的主操作改为继续加入组织。未就绪时指出失败项并允许重试。 |
| 登录后的会话首页 | 工具连接后进入聊天，协作引导卡提供组织入口。 | 协作卡依赖组织读取结果和权限。首次设置卡仍突出引擎配置。 | 邀请路径优先显示组织入口。组织读取中或失败时显示状态。保留原有个人设置入口。 |

## 逐页修改与复验

编号对应审核 HTML。仅比较指定控件。单侧记录不能推断另一侧的表现。右侧两列为待实施目标和验收条件。

| 编号 · 页面 | 观察与范围 | 改成什么样 | 怎样复验 |
| --- | --- | --- | --- |
| 50 · 下载桌面版 | 发布包。已下载 macOS arm64 稳定版 0.5.6.2，校验通过并只读打开磁盘映像。两份 Demo 都没有下载页。 | 下载按钮标明系统、架构和版本。不匹配时展示可选版本或说明暂不支持。 | 发布清单、文件长度、摘要和实际包一致。缺包或校验失败不能提示成功。 |
| 51 · 首次启动后的欢迎页 | 局部对照。#522 居中放置插画和全宽按钮。dev 欢迎组件内容靠左排列，提供立即加入和去登录。 | 安装完成启动后显示欢迎卡。初始化失败展示失败阶段、重试和复制脱敏诊断。 | 新系统和保留旧数据的系统分别启动。不得要求删目录。 |
| 52 · 注册入口 | 仅 Demo。#522 直接注册并授权。dev 由外部账号页面处理邮箱验证。 | 登录说明提供“注册账号”。浏览器显示收件地址、重发和更换邮箱。 | 未收信可恢复。旧链接过期有提示，验证成功返回原邀请。 |
| 53 · 登录说明 | 局部对照。#522 提供示例登录和注册。dev 转到账号设置，文案还要求配置 AI 引擎。 | 登录卡以“登录后继续加入组织”为主说明。保留代理入口和重新开始。 | 从未登录和已自动登录分别进入，后者不重复登录。 |
| 54 · 等待授权 | 仅 dev。dev 组件显示示例授权码、有效期、打开授权页和取消登录。 | 显示授权码、有效期和手动打开入口。过期隐藏旧码，提供重新授权。 | 模拟弹窗失败、拒绝、超时和取消，旧授权晚到不覆盖新会话。 |
| 55 · 确认登录账号 | 待实测。飞书记录了自动带入旧测试账号的情况。此次没有复现真实账号切换。 | 显示当前账号、设备准备结果、“切换账号”和“继续加入组织”。 | 旧账号自动登录时可以换号。确认前不提交，设备失败单独重试。 |
| 01 · 登录后的首页 | 局部对照。Demo 在侧栏头像下方放置组织入口。dev 还在空列表提供“选择对话对象”。 | 把“继续加入组织”放在侧栏组织区，空列表保留选人。 | 无组织、已有其他组织、组织读取失败时均能找到下一步。 |
| 02 · 首次设置与入群顺序 | 仅 Demo。#522 的受邀者要先选引擎才能看到邀请。dev 空账号可以直接点“加入或创建组织”。 | 邀请路径不展示接入引擎进度。设置里保留个人接入。 | 没有模型和密钥也能打开加入表单。 |

## 实施边界与代码检查

- **下载和安装**。读取[稳定版清单](https://dl.hyprial.com/release/stable.json)的 desktop 项，按系统、架构、包类型和签名状态选择。不要把命令行安装脚本当桌面包。[发布脚本](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/scripts/ci/desktop_mirror.py#L136-L158)生成清单。2026-12-16 下载 [v0.5.6.2](https://github.com/Hyprial/mobe/releases/tag/v0.5.6.2) 的 macOS arm64 包，共 132737783 字节。SHA-256 为 `953adfcc2b537764f075355bd5759fe521385d0c3945902f6eec806621f75405`。与发布清单相符。hdiutil 验证和只读挂载成功，codesign 深度严格验证通过。下载页自动识别和新机安装未测。
- **启动**。飞书 0.5.6.1 记录旧环境出现 RETRY_INIT。没有证据说明原因或新版已修复。桌面端应分别记录初始化、后台连接、登录页挂载的最后成功阶段。只有到达 [LoginRequiredPage](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/app/LoginRequiredPage.tsx) 才能由界面处理。保留已有数据和登录前网络代理。用空环境、旧环境和后台暂时不可达分别复验。
- **注册**。#522 的注册按钮是演示。真实邮箱验证由外部账号服务负责。沿用 #1064 核对重发冷却、旧链接状态和换邮箱。客户端等待页持续显示返回方法。飞书的首封未收到是历史记录，本次没有发送邮件。
- **授权与换号**。[等待面板](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/account/impl/AccountProgressPanel.tsx#L66-L88)在 30 秒和 90 秒更新提示，等待时间与授权码有效期分开。保留手动打开、取消和换号说明。结合 #1048 验证旧请求晚到时不能覆盖新账号。只在当前会话保留待处理邀请，退出或换号后重新核对，不在地址和日志写入原链接。
- **设备与首页**。[欢迎文案](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/app/first-use/FirstUseWelcome.tsx#L67-L92)和[设备页](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/app/routes/device.tsx#L218-L232)分别调整。只在受邀路径隐藏个人引擎进度。[协作卡](https://github.com/Hyprial/mobe/blob/a25257ec1e92a4237f684c6f88f3344e8eb074ef/gui/src/features/chat/impl/recents/guide/guide-model.ts#L85-L96)要求组织数据就绪且组织数为零。已有其他组织的用户也需要稳定入口。无邀请时保留普通首次设置。

回归先跑 `tests/features/first-use` 和 `tests/features/account`，再用真实邮件、外部授权和桌面启动补验。

## 关键截图

**51 · 首次启动后的欢迎页**　只核对欢迎组件。未在全新系统实装，不能据此判断启动问题已经解决。

| #522 | dev 组件 |
| --- | --- |
| ![#522 首次启动后的欢迎页](./evidence/J01/bWelcome.png) | ![dev 组件 首次启动后的欢迎页](./evidence/J01/uWelcome.png) |

**53 · 登录说明**　只看登录说明。受邀时应告知登录后返回邀请。

| #522 | dev 组件 |
| --- | --- |
| ![#522 登录说明](./evidence/J01/bLogin.png) | ![dev 组件 登录说明](./evidence/J01/uLogin.png) |

**54 · 等待授权**　使用模拟事件渲染。没有实际授权。换账号后要核对返回的账号。

| dev 组件 |
| --- |
| ![dev 组件 等待授权](./evidence/J01/uWait.png) |

## 验收

- [ ] 用无本机模型、密钥和个人 Agent 的新账号注册。确认账号后能打开加入组织弹窗。
- [ ] 分别验证已有账号、授权到期和中断后重试。返回时不重复提交邀请。
- [ ] 用户入群后仍能从设置接入个人 AI。关闭设置后能回到原群。

由 #1048 跟踪授权重试，由 #1064 跟踪邮件重发。J01 负责核对桌面安装包、启动恢复、客户端入口和返回路径。外部账号服务负责邮件验证。
外部注册页的样式未实测。现有引导文案不能证明系统强制接入 AI。

## 对照位置

[#522 Demo](https://github.com/Hyprial/mobe/blob/bcbd4d3a3218e392522f58603527f756d12e1398/docs/design/user-journey/first-conversation/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[FirstUseWelcome.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/FirstUseWelcome.tsx) · [FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/FirstUseSetupCard.tsx) · [first-use.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/first-use.css) · [AccountProgressPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/AccountProgressPanel.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/settings/UserSettingsView.tsx) · [guide-model.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/recents/guide/guide-model.ts)

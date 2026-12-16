# J01 · 从登录回到邀请（第 9 步前）

受邀者登录或注册后就能继续加入组织。账号已登录时直接进入 J02。
个人 AI 接入和首次个人对话都留到入群后，由用户主动选择。

| 页面或状态 | #522 Demo | dev | 修改目标 |
| --- | --- | --- | --- |
| 欢迎页 | 居中卡片最大宽度 430 px，圆角 24 px。绿色形象占上半区。下方只有全宽的“立即加入”。 | 卡内左排橙色头像和 24 px 标题。圆角 28 px。“请先登录”下有两个并排按钮。 | 恢复插画、居中标题与单个主按钮。保留已有账号的登录入口，改为次要文字。 |
| 登录与注册 | 卡片内可选示例登录或注册。注册页有“注册并授权”。 | “立即加入”进入带进度的登录说明。“去登录”转账号设置。说明把配置 AI 引擎写成下一步。 | 先说明浏览器会打开登录或注册页。用同一张卡展示返回位置。 |
| 浏览器验证与授权 | 示例按钮直接推进，不发验证邮件。 | 外部页面负责注册、邮箱验证和授权。客户端显示授权码、有效期和等待结果。 | 保留真实验证。返回客户端前保留邀请上下文。超时、取消、拒绝或账号不符时给出恢复入口。 |
| 账号设置、设备准备与首次设置卡 | 准备中显示进度，断网可重试。成功后进入工具选择。 | 账号状态未确认时可刷新。设备就绪后主按钮引导配置 AI 引擎。 | 保留设备就绪检查。受邀者的主操作改为继续加入组织。未就绪时指出失败项并允许重试。 |
| 登录后的会话首页 | 工具连接后进入聊天，协作引导卡提供组织入口。 | 协作卡依赖组织读取结果和权限。首次设置卡仍突出引擎配置。 | 邀请路径优先显示组织入口。组织读取中或失败时显示状态。保留原有个人设置入口。 |

## 验收

- [ ] 用无本机模型、密钥和个人 Agent 的新账号注册。确认账号后能打开加入组织弹窗。
- [ ] 分别验证已有账号、授权到期和中断后重试。返回时不重复提交邀请。
- [ ] 用户入群后仍能从设置接入个人 AI。关闭设置后能回到原群。

由 #1048 跟踪授权重试，由 #1064 跟踪邮件重发。J01 只负责入口和返回路径。
外部注册页的样式未实测。现有引导文案不能证明系统强制接入 AI。

## 对照位置

[#522 Demo](https://github.com/Hyprial/mobe/blob/bcbd4d3a3218e392522f58603527f756d12e1398/docs/design/user-journey/first-conversation/preview.html)。dev 取自 42cad686b。尺寸按桌面样式声明列出。

[FirstUseWelcome.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/FirstUseWelcome.tsx) · [FirstUseSetupCard.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/FirstUseSetupCard.tsx) · [first-use.css](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/app/first-use/first-use.css) · [AccountProgressPanel.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/AccountProgressPanel.tsx) · [UserSettingsView.tsx](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/account/impl/settings/UserSettingsView.tsx) · [guide-model.ts](https://github.com/Hyprial/mobe/blob/42cad686b27a05fa69bd79733fbc528ea55bba9e/gui/src/features/chat/impl/recents/guide/guide-model.ts)

Chrome 已渲染欢迎组件。其余判断依据源码与飞书第 411 版的历史记录。真实双账号流程待复验。

# GUI11 安装态双账号入组与登录问题

本卡对应 #536 的 GUI11、#436 的 ACC-2。两个角色分别用独立的 home、真实 daemon 和 Chrome 配置文件。下列时间为北京时间。请勿记录设备码、邀请链接、浏览器回调查询串或账号标识。

## 复跑与判定

1. 固定 macOS ARM wheel 的 SHA-256 和包内 sourceCommit。在两个私有 home 中指定 staging issuer，由已安装的 `mobe gui --json --port 0 --no-open --stdin-stop` 启动 daemon driver。先完成邀请者登录，再让加入者用另一个账号批准。
2. 在各自原 GUI 核对账号、进入聊天页、刷新并读回身份。分别核对本地 `settings.homeAccount` 的 issuer 与 userId，只报告同一 staging issuer 和两个 userId 是否不同。
3. 在邀请者 GUI 中创建临时组织。隔离模式只能建立本地组织，生成邀请返回 `MEMBERSHIP_NOT_INITIALIZED`。要实测入组，保留两个已登录的 home，使用 [E2E-025 专用回环拓扑](../../contract/e2e/25-tailcat-org-invite-join.md) 的本地 labrelay 和包内真实 sidecar，逐台验回环端点。用原组织名重新初始化网络。
4. 邀请者在组织页生成邀请，加入者在“用邀请链接加入”中接受。核对两次响应并刷新双方成员页。再通过各自隔离的 IPC 读取 `org.list` 和同一空间的 `orgfs.members`，精确比对两位成员。只记录是否一致。

## 实测记录

| 时间、安装包 | 观察结果 |
|---|---|
| 12-10 23:21–23:42，dev `c0a85c6bfa8028027a1201e64152d2bc9e952bdc`，wheel SHA-256 `0fa97e4ec61bb5af8ecd7bcafabf5a8b897b0b73422ff49ac22b44b53fd6e1c1` | 两个不同 staging 主体均在原 GUI 登录、刷新后读回。隔离模式建组织成功，邀请返回 HTTP 500 和可见的“组织网络尚未就绪”；切到本机中继，同一组织初始化网络、生成邀请、接受邀请均返回 HTTP 200。双方刷新成员页和独立 IPC 精确读回同一组织及两个成员。该 dev 包通过。 |
| 12-10 23:55–23:58，正式候选 nightly `01f81b0ec12c3183e1c22963bdc8f9b3f1a87dee`，wheel SHA-256 `7c76c978c4239fb8644fd7760edb6b966103b934f3e17fa7b88b1cd6278b2205` | 新安装、两个空 home。邀请者批准 HTTP 200，原窗口进入聊天页，重载仍为同一账号。加入者通过下述 GitHub 临时办法批准 HTTP 200 并读到本地绑定。该轮组织邀请、接受与成员读回另记。 |

## 鼠标操作中发现的认证问题

### GitHub 登录后返回登录页

12-10 23:25，加入者在设备页选择 GitHub。在同一隔离浏览器，GitHub 三次返回 staging 的 `/api/auth/callback/github`，随后停在 `/sign-in`。返回地址仍指向设备页；没有 OAuth 错误参数。重新打开原设备页后，页面认出了已登录的第二个账号并允许批准。旧请求在本机已为 `unknown/stopped`，网页批准 HTTP 200，本机未绑定，停止原因待查。用新请求完成了该账号的设备绑定。

23:57 正式候选复测中，测试脚本观察到同一回跳，随后在同一浏览器重新打开原设备页。加入者成功批准。本条记录覆盖临时办法；修复部署后须关闭脚本的自动重开，用新的设备请求验证用户可以自然回到设备页。

认证线确认成功回跳使用了登录页自身的地址。pi-betterauth 负责修订、合并与部署协调，cc-betterauth-review 为首审人。交接时修复尚未合并或部署。[认证调查 #29](https://code.hyprial.com/Infrastructure/hyprial-betterauth/issues/29) · [修复 PR #30](https://code.hyprial.com/Infrastructure/hyprial-betterauth/pulls/30)

### 微信登录在二维码前出错

12-10 22:59，加入者从 staging 设备页选微信。`open.weixin.qq.com/connect/qrconnect` 在二维码显示前拒绝回调域，操作者尚未扫码。认证线核对同一微信应用下生产回调正常，staging 回调域 `auth-staging.hyprial.com.cn` 未在微信开放平台白名单。此渠道为 BLOCKED；平台配置完成后，须复测出现二维码、登录返回设备页、批准后本地绑定。加入者可用另一个获准的 staging 身份继续验证组织流程。[微信配置工单 #31](https://code.hyprial.com/Infrastructure/hyprial-betterauth/issues/31)

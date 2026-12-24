# Staging 真实账号：E2E 共用的测试账号与 IMAP

状态：2026-12-10 起草。本文登记 staging 身份服务（BetterAuth）测试账号的存放位置与使用规则，
供所有需要真实 staging 账号的 E2E 复用。本文不含任何账号值。

## 存放位置

账号和 IMAP 凭据只存在两处，内容相同：

| 位置 | 名称 | 内容 |
|---|---|---|
| GitHub 仓库环境 `staging`（Deployment branches 仅 `dev`，无 Required reviewers） | secret `MOBE_STAGING_ACCOUNTS_JSON` | `origin`（staging 身份服务地址）与 `accounts` 数组，每项含 `username`、`email`、`password` |
| 同上 | secret `MOBE_STAGING_IMAP_JSON` | 测试邮箱的 IMAP `host`、`port`、`tls`、`mailboxes`、`app_password` 与 `registration_origin`，用于读取注册与验证邮件 |
| 同上 | variable `MOBE_STAGING_ISSUER`、`MOBE_PROD_ISSUER` | staging 与生产身份服务的 issuer URL，供脚本互相排斥校验 |
| 运维者本机私有目录（权限 0600，不入库） | `staging-accounts.json`、`imap.json` | 与上面两个 secret 同源；更新时两处同时更新 |

账号邮箱的本地部分形如 `tester-<n>`（`scripts/ci/staging-oidc-e2e.mjs` 只接受 `tester-1` 到
`tester-5`）。当前登记三个账号；需要更多账号时，在 staging 上注册并同时更新两处。

## 使用规则

- **复用，不复制。** 新的 staging E2E 工作流写 `environment: staging`，在需要的步骤里用
  `${{ secrets.MOBE_STAGING_ACCOUNTS_JSON }}` / `${{ secrets.MOBE_STAGING_IMAP_JSON }}`，不另建
  secret、不把值写进其他环境或文件。
- **只从 `dev` 派发。** 环境的分支策略只允许 `dev`；PR 与 fork 的工作流拿不到这些 secret。
- **只用于 staging。** 脚本须校验账号 `origin` 等于 `MOBE_STAGING_ISSUER` 且不等于
  `MOBE_PROD_ISSUER`（参照 `scripts/ci/staging-oidc-e2e.mjs`），任何账号值都不得发往生产身份服务。
- **不打印值。** 日志与证据只写邮箱本地部分（如 `tester-1`）或 uid 前缀；密码、完整邮箱、
  令牌、IMAP 应用密码一律不出现在日志、artifact、PR 或工单里。
- **用完复原。** 场景若修改账号状态（设备绑定、组织成员、授权），结束时撤销或恢复；
  `username` 与 `displayUsername` 在身份服务上不可修改，不要尝试。
- **在隔离环境里跑。** 本机运行时 `MOBE_HOME`、socket、端口与日常环境隔离，并用
  `mobe profile create --issuer <staging issuer> --client-id mobe` 建 staging profile；
  不在默认 home（指向生产身份服务）里登录测试账号。

## 现有消费者

- `.github/workflows/staging-oidc-e2e.yml`（`workflow_dispatch`）：discovery、设备登录与访问令牌校验，
  使用 `MOBE_STAGING_ACCOUNTS_JSON`。
- `.github/workflows/staging-org-network-e2e.yml`（`workflow_dispatch`）：E2E-034 网络成员隔离、加入与退组断网验收（N1a/N1b/N2），
  使用 `MOBE_STAGING_ACCOUNTS_JSON`。
- `.github/workflows/staging-user-dm-e2e.yml` 手动验收 KP-463 同组织站内私信。
  只从 `dev` 派发，与 E2E-034 共用并发组 `staging-org-network-e2e`。按 E2E-034 规则校验
  `MOBE_STAGING_ACCOUNTS_JSON`，只使用槽位 0 和 1。任一账号已有默认组织即以
  `DEFAULT_ORG_LEFTOVER` 阻断，保留原状态。派发前注意 [KP-462](../reference/known-problems.md)
  的滚动配额，并发互斥不能恢复配额。

- `.github/workflows/staging-acceptance.yml`：仅从 `dev` 手动派发，`ref` 填派发提交或其祖先的完整 40 位小写 SHA（不是分支名）。
  产品从 `ref` 构建，验收脚本来自派发提交。`macos-desktop-login` 在托管 Mac 上安装带离线种子的 DMG，
  通过桌面启动的 daemon 使用槽位 2 登录，核对服务、个人组织和重开后的登录状态。已有默认组织时阻断；结束时
  核对本次默认组织清理并登出。未验证登录按钮、浏览器自动打开、像素和服务端设备撤销。
  `two-account-webkit` 在托管 Linux 上用 Playwright WebKit 运行下述双账号流程，不代表 Safari 真机。
  `group-members` 用两个账号和 Chromium 走群成员管理：私聊、添加、另一端出现群、两次 @Agent、取消移除、确认移除。
  Agent 使用真实模型，模型密钥只进运行场景的那一步，再作为这个 Agent 自己的密钥保存在临时 home。
  页面上的账号名和邮箱换成虚构名。填写 `recording_certificate`（PEM 证书的 Base64）时才录屏，录像加密后上传；页面出现受保护内容则不保留录像。
  三者均使用 `staging` 环境的 `MOBE_STAGING_ACCOUNTS_JSON`，沿用上述并发组和配额限制。

新增消费者时在此表追加一行。

## KP-463 派发前检查

工作流在共享并发组内执行只读的 `--recover`。核验两个不同账号、默认组织缺失以及
注册表列表有效后，只要槽位 1 没有记录就可以继续。槽位 0 有存量时保留条数并记
`leftovers=UNKNOWN`，留给人工核对。槽位 1 有任何记录都停止，即使两边恰好看到同一个组。
登录前再次检查槽位 1。前置检查不移除成员或删除组织。

排查时看 `result.json` 的 `recovery.diagnostics`。`checks` 记录执行过的检查，
`false` 表示未通过。`notEvaluated` 标出没能执行的检查。`counts` 只记录首次查询两个槽位
各自返回的条目数，不证明其中任何一条属于本次验收。`httpClass` 按调用和槽位记录注册表
响应类别，例如 2 表示 2xx，4 表示 4xx，0 表示调用未取得有效状态码。未调用的项不写入。
默认组织查询的 404 表示该槽位没有默认组织。不能仅凭状态类别决定是否清理。

前置检查和登录分两个步骤，间隔 601 秒，避免 600 秒内超过 5 次设备授权。
只有同一次运行、同一次尝试和相同提交的检查回执能启动本次验收。

## KP-463 证据

`contract/e2e/run-staging-user-dm.py` 为两个账号分别登录隔离 home，创建一个临时组织。
新 home 的节点 ID 只生成一次。守护进程和 GUI 从同一份持久身份启动，不向 GUI 传递登录环境中的身份变量。
两端名册与可发送目标一致后，浏览器从名册发起私信。分别核对双方各一次发送和对方实际读到的消息。
保留两个 home，重启两个 daemon，核对设备与运行代次，再从新的 GUI 会话验证原文、作者和消息编号。
移除成员后检查 GUI 拒绝或目标不可用，再用独立标记向原收件人发送一次，要求 daemon 明确拒绝，
并复查两端收件、待发队列与历史。发送结果未知时停止，不重发。

只用本轮 `org.create` 明确新建的组织 ID 清理。成功路径先移除成员以验证撤权。
退出时若尚未移除，先核对本机权威、注册表创建者与成员状态，再移除本次加入的槽位 1。
确认仅创建者仍可见后才删除本组，最后核对两端都看不到该 ID。写入结果未知时不重复提交。
`ownedOrg` 保存本轮 ID 的 SHA-256、移除和删除结果。`httpClass` 记录每一步前后双槽
注册表读回的 HTTP 状态类别。移除和删除由 daemon 执行，IPC 回执不含 HTTP 状态。
存量组织不参与这套清理。本次登录新建的临时默认组织仍按 E2E-034 的独立流程回收。

只上传过滤后的 `result.json`。退出码 0、1、3 分别表示 `PASS`、`FAIL`、`BLOCKED`。
账号环境或浏览器缺失时查看 `code`。失败时也分别记录临时组、当次创建的默认组织、daemon 和中继的清理结果。
只有 `step=complete`、`status=PASS` 和 `cleanup=PASS` 同时成立才算验收成功。
若清理未确认，先核对 staging 状态，禁止盲目重跑或删除已有组织。隔离夹具结果和真实账号结果分别记录。

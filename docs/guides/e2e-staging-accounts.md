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

新增消费者时在此表追加一行。

## KP-463 派发前检查

工作流先在共享并发组内执行 `--recover`。两个专用槽都没有组织时，检查通过。
已有默认组织或个人组织时不做删除。对其他遗留状态，只允许处理
首次运行 `49740421905` 的单个临时组。
两个账号必须各自只看见该组，创建者必须是槽位 0，槽位 1 的成员视图须与之相符。
两次读取的组织 ID、签发方、加入地址和创建时间须一致，且创建时间必须落在
2026-12-16 UTC 07:07:04 至 07:10:25 的验收步骤内。无法证明时记录
`recovery.status=UNKNOWN`，停止并交人工核对。

排查时看 `result.json` 的 `recovery.diagnostics`。`checks` 记录执行过的检查，
`false` 表示未通过。`notEvaluated` 标出没能执行的检查。`counts` 只记录首次查询两个槽位
各自返回的条目数，不证明其中任何一条属于本次验收。`httpClass` 按调用和槽位记录注册表
响应类别，例如 2 表示 2xx，4 表示 4xx，0 表示调用未取得有效状态码。未调用的项不写入。
默认组织查询的 404 表示该槽位没有默认组织。不能仅凭状态类别决定是否清理。

确认后由创建者移除槽位 1，读回仅创建者可见，再删除临时组并读回两边都不可见。
任何一步没有确切回执或读回不符都停止。证据只保留组织 ID 的 SHA-256 和两个槽位
各阶段的可见数量。注册表没有完整名册，`memberCountBefore` 和 `memberCountAfter`
均为 `UNKNOWN`。清理和登录分两个步骤，间隔 601 秒，避免 600 秒内超过 5 次设备授权。
只有同一次运行、同一次尝试和相同提交的检查回执能启动本次验收。

## KP-463 证据

`contract/e2e/run-staging-user-dm.py` 为两个账号分别登录隔离 home，创建一个临时组织。
新 home 的节点 ID 只生成一次。守护进程和 GUI 从同一份持久身份启动，不向 GUI 传递登录环境中的身份变量。
两端名册与可发送目标一致后，浏览器从名册发起私信。分别核对双方各一次发送和对方实际读到的消息。
保留两个 home，重启两个 daemon，核对设备与运行代次，再从新的 GUI 会话验证原文、作者和消息编号。
移除成员后检查 GUI 拒绝或目标不可用，再用独立标记向原收件人发送一次，要求 daemon 明确拒绝，
并复查两端收件、待发队列与历史。发送结果未知时停止，不重发。

只上传过滤后的 `result.json`。退出码 0、1、3 分别表示 `PASS`、`FAIL`、`BLOCKED`。
账号环境或浏览器缺失时查看 `code`。失败时也分别记录临时组、当次创建的默认组织、daemon 和中继的清理结果。
只有 `step=complete`、`status=PASS` 和 `cleanup=PASS` 同时成立才算验收成功。
若清理未确认，先核对 staging 状态，禁止盲目重跑或删除已有组织。隔离夹具结果和真实账号结果分别记录。

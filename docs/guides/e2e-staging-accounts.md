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

新增消费者时在此表追加一行。

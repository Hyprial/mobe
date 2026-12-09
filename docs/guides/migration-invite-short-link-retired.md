# 迁移：托管邀请短链服务退役（2026-12-09）

运维侧已下线托管邀请短链服务（`/j/…`）。按 owner 2026-12-09 裁定，daemon、CLI 与 GUI 已移除对该服务的全部调用与字段。无迁移代码。

## 1. 变化内容

- **旧短链停止解析**：此前签发的托管 `/j/…` 邀请短链在服务端下线后将不再解析；需要加入组织的成员请由邀请人重新运行 `mobe org invite <org> --user <user>` 获取新的长链接。
- **长链接不受影响**：`org.invite` 签发且 `org.join` 消费的 `mobe://join#v2…` 长邀请链接继续照常工作。
- **接口与输出收窄**：
  - daemon `org.invite`（IPC 与 HTTP）应答移除 `short` 与 `shortLinkReason` 字段，结果 schema（`additionalProperties: false`）不再包含或接受这两个字段。
  - 移除 14 个 `SHORT_LINK_*` 原因码、环境变量 `MOBE_SHORTLINK_ENDPOINT` 与契约文档 `contract/wire/org-invite-short-link.md`。
  - CLI `mobe org invite` 只输出长链接与加入命令，不再写 `org.invite.short_link_unavailable` 到 stderr。
  - GUI 邀请结果弹窗只显示长链接与加入命令。

## 2. 仍保留的能力

- `org.join` 的成员证明签发（`mint_org_join_proof`）与登出吊销（`revoke_refresh_token`）继续共用刷新单飞与持久化 `refresh-intent.json` 机制，不受本次清理影响。

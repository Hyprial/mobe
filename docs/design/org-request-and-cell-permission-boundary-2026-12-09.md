# org.request：加入方申请、设备公钥绑定，以及 org-cell / user-cell 的权限边界

状态：已定方向，实施中（2026-12-09）。owner 裁定见第 1 节；技术细节由协调者定，实施中的偏差先报协调者。

## 1. owner 裁定（2026-12-09）

1. 现在就派出 `org.request` 的实现，加入本次发版（0.5.5.5）。
2. 加入时的身份证明改为 **`org.request` + 设备公钥绑定**，不依赖 OIDC。它取代 12-08 C 切片里“用 issuer 的 id_token 证明身份”的方案。
3. 本设计先以 WIP PR 发出，供 user-cell 线自查；同时建立 CI 检查，避免两条线在权限边界上打架。
4. `orgfs.invite` / `orgfs.remove_member` 继续作为公开接口：它们的参数已经指定了空间（`spaceId`）和用户（`user`）。

## 2. 现状（dev `d8e919b31d`）

- **加入分两步，由邀请方发起：**
  1. `org.invite <user>` 校验调用方有 invite 权限（casbin `owner`/`admin`），然后：
     - 向 Tailcat authority 申请入网邀请；
     - 把用户写进组织的目录空间（`rw`）和 ACL 空间（`ro`）的成员表；
     - 返回 `mobe://join#v2…`。
  2. 加入方运行 `org.join <link>`，兑换 Tailcat 邀请，并同步两个空间。
- **身份只是自报：** 加入方本机比对链接里的 owner 与本机登录名。Tailcat authority 在 `invite-redeem` 时比对的也只是 `Sender.Owner == Invite.Owner`（`sidecar/mobe-tailcat/internal/membership/operations.go`），不绑定设备。
- **OIDC 证明代码没接入：** `mint_org_join_proof`（user cell）和 `verify_org_join_proof`（org domain）已经在 dev 上，但没有任何加入流程调用它们。

## 3. 新流程

```
加入方 Alice                                    邀请方（owner/admin）
org.request <org>
  → 申请码 mobe-request:v1:<base64url JSON>
    {org, user, deviceId, masterPublic, createdAt, nonce}
  ── 经人工渠道（IM 等）交给邀请方 ──→
                                               org.invite --request <申请码>
                                                 · 校验申请码形状、org 一致、调用方有 invite 权限
                                                 · invite-create 带上 masterPublic（绑定设备）
                                                 · 照常写 OrgFS 两个空间的成员行，记录 deviceId
                                                 · 返回 mobe://join#v2…（链接里带绑定的设备）
  ←── 链接 ──
org.join <link>
  · 本机先核对：本机 deviceId/masterPublic 与链接绑定的设备一致，否则 INVITE_INVALID（尽早失败）
  · invite-redeem：authority 核对 Sender.MasterPublic == Invite.MasterPublic，否则拒绝（这才是真正的执行点）
```

**要点：**
- **身份由谁担保：** 申请码由邀请方亲眼收到并确认，所以身份由邀请方的确认担保。设备持有私钥这件事，由 Tailcat 握手证明：sender 的 `MasterPublic` 来自已认证的传输层。不需要访问 issuer，也不需要 OIDC。
- **执行点在 authority 一侧：** 绑定必须在 Tailcat authority 的 `invite-redeem` 上强制检查。加入方本机的核对只是为了尽早失败，不能作为唯一检查。
- **sidecar 的改动：** `invite-create` 的参数增加可选的 `masterPublic`，`Invite` 记录它；`invite-redeem` 在它非空时要求 `s.MasterPublic` 与它相等。错误码优先复用 sidecar 已有、而且语义如实的码。
- **不带申请码的 `org.invite <user>`：** 本次发版保留，行为不变，CLI 和 E2E 现有用法不受影响。发版后由 owner 决定是否改为必须带申请码。
- **没有新的托管服务：** 申请码和链接都走带外渠道传递。
- **daemon 方法：**
  - 新增 `org.request`，audience 为 `local-operator`；
  - `org.invite` 的参数增加可选的 `request`，与 `user` 二选一。

  两者都同步 `contract/`、OpenAPI、请求声明和 GUI 生成客户端，并在 PR 正文写 Contract-Impact。GUI 入口由 GUI 重构线在发版后接入。
- **OIDC 证明代码：** 本 PR 不接入，也不删除。它随死代码清理 PR #505 在发版后删除；凡是只为它服务的代码，都要先确认没有调用方再删。

## 4. 权限边界：org-cell 管“谁有权写”，user-cell 管“怎么写”

| | org-cell | user-cell |
|---|---|---|
| 负责 | 成员表、空间模式（`ro`/`rw`）、角色（owner/admin/member）、受保护段的归属与作者、准入快照、Tailcat 成员 | 在已被授权的范围内读写内容，例如自己的 service grant；使用本人的登录凭据和设备密钥 |
| 方法 | `org.request`、`org.invite`、`org.remove`、`org.leave`，以及准入快照的安装 | `orgfs.read` / `orgfs.write` 等内容操作，和自己名下的文档 |
| 执行点 | 规则写进 OrgFS，由 OrgFS 存储层强制执行 | 只调用 OrgFS 的读写接口 |

- **没有加入任何组织的用户：** 逻辑上有一个“个人伪组织”，自己是 owner，对自己用 `orgfs.create` 建的空间有全部权限。这个伪组织不一定在实现中出现。
- **`orgfs.invite` / `orgfs.remove_member`：** 保留为公开接口，参数为 `spaceId` + `user`（`invite` 另有 `mode`）。但如果目标空间已经绑定到某个组织（目录空间或 ACL 空间），它们必须拒绝，并给出如实的错误，要求改用 `org.invite` / `org.remove`。否则就会出现绕过 org-cell 的成员：有 OrgFS 成员行，却没有 Tailcat 成员和邀请记录。个人空间不受这个限制。

## 5. CI：权限边界检查

新增 `scripts/ci/check_cell_permission_boundary.py`，接入 gate 的 static job（owner 2026-12-09 同意建立）：

- **扫描范围：** user cell 的源码，即 `src/mobe/core/domain/cells/kinds/user/**`，以及只服务于 user cell 的 app/edge 模块（清单写在脚本里）。
- **禁止调用的写成员或写策略的接口：**
  - OrgFS facade 的 `invite`、`remove_member`、`install_admission_snapshot`；
  - org policy 的 `update_roles`；
  - org network service 的 `invite` / `remove`。
- **禁止导入的模块：** 实现上述接口的 org 模块。
- **判定方式：** 基于 AST，区分注释和字符串。负对照至少覆盖“新加一处调用”和“新加一处导入”，都必须报错。
- **初始基线：** 必须为 0。若 dev 上已有违规，先列出来报协调者，由协调者转 owner 决定，不得自行建立基线。

## 6. 验收

- **测试（都先红后绿）：**
  - 带申请码邀请后，别的设备持同一链接 `org.join` 会被 authority 拒绝；本人设备加入成功；
  - 不带申请码的 `org.invite <user>` 行为不变；
  - `orgfs.invite` 对组织空间拒绝，对个人空间照常；
  - sidecar 的 Go 测试覆盖 `invite-create` 和 `invite-redeem` 的绑定。
- **静态门：** 生成器 `--check`、契约影响和契约 diff、结构门、模块边界门、行内注释门，以及第 5 节的新检查及其负对照。
- **真实多节点 E2E：** 在隔离 home 上跑两个节点：申请 → 邀请 → 加入成功；另一台设备持同一链接被拒。结果按 PASS / FAIL / BLOCKED 写进 PR 正文。
- **合入时间：** 目标是 2026-12-10 06:00Z 合入截止前进 dev。赶不上就发版后合，不为赶时间牺牲质量。

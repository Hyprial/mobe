# org.request：加入方申请、设备公钥绑定，以及 org-cell / user-cell 的权限边界

2026-12-09 发布范围已定。0.5.5.5 推进 P1 一次性邀请。P2 自动申请延至发版后，独立申请入口设计草案见 §3.2，待审。

## 1. owner 裁定（2026-12-09）

1. 现在就派出 `org.request` 的实现，加入本次发版（0.5.5.5）。
2. 加入时的身份证明改为 **`org.request` + 设备公钥绑定**，不依赖 OIDC。它取代 12-08 C 切片里“用 issuer 的 id_token 证明身份”的方案。
3. 本设计先以 WIP PR 发出，供 user-cell 线自查；同时建立 CI 检查，避免两条线在权限边界上打架。
4. `orgfs.invite` / `orgfs.remove_member` 继续作为公开接口：它们的参数已经指定了空间（`spaceId`）和用户（`user`）。
5. **第二次裁定（同日，取代第 2 项里“申请码交给邀请方”的做法）：**
   - 只保留不限制用户名的一次性链接，删除 `org.invite <用户>`。
   - `org.request` 的目的是自动化：组织开启“接受申请”后，有兴趣的人凭组织地址自行加入，不需要管理员逐个发链接。
   - 申请走 Tailcat membership 通道，不用任何中心服务（BetterAuth 不参与，云端不存组织名与寻址信息）。
   - 原计划拆两个 PR，P1 无用户名链接，P2 自动申请。
6. **拨号实测后的裁定（同日）。** P1 继续按 2026-12-10 06:00Z 目标交付。P2 移出 0.5.5.5，独立申请入口经设计评审后再实施。公开组织地址只携带公开材料，见 §3.2。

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

**身份的事实：** Tailcat 请求里的 `Sender.Owner` 和 `Sender.MasterPublic` 都是请求方自报的。authority 唯一认证过的身份是 `peer`，也就是请求方按该 authority 的 `ServerPublic` 派生出的客户端公钥（HKDF，单向）。下文的“设备”一律指这把派生公钥。

### 3.1 P1：不限制用户名的一次性链接

```
管理员                                        任何持链接者
org.invite {org}  → mobe://join#v3…
  （TTL ≤ 1h，不含用户名）
                     ── 带外渠道 ──→          org.join <link>
                                               invite-redeem（非成员 op）
authority sidecar：
  ① 链接未兑换：先经回调请本机 daemon 准入（见下），成功后提交：
     记成员，invite.State=redeemed，绑定 DeviceID 与 peer
  ② 已被同一 peer 兑换：重放原回执
  ③ 已被另一个 peer 兑换：INVITE_CONSUMED
                                               加入两个 OrgFS 空间，announce（不变）
```

- **删除用户名比对：**
  - sidecar `invite-redeem` 删除 `p.Invite.Owner != invite.Owner` 与 `s.Owner != invite.Owner`；`invite-create` 不再收 `owner`，`Invite` 记录不再存它。
  - 链接线格式升为 `InviteV3`，去掉 `owner`。旧的 v2 链接一律 `INVITE_INVALID`，nextSteps 为“请管理员重新生成链接”（链接最长 1 小时，升级后旧链接本来也很快失效）。
  - `_validate_join` 删除“链接 owner 必须等于本机登录名”；保留“本机设备记录必须与登录身份一致”。
- **OrgFS 成员行改到兑换时写（P1 中唯一不是纯删除的部分）：** 现在 `org.invite` 在发链接时就把用户写进目录空间（`rw`）和 ACL 空间（`ro`）。没有用户名之后，只能在兑换时写。
  - 做法复用已有的 `org-admission-read` 回调模式：authority 的 sidecar 在提交兑换之前，向本机 daemon 发同步事件 `org-member-admit {tailnetId, inviteId, owner, deviceId}`，daemon 的 org cell 写两个空间的成员行（幂等）后回 `ok`，sidecar 再提交。
  - daemon 拒绝、超时或不在线：不提交，链接保持未兑换，可以重试。码分别为 `MEMBER_CONFLICT`（见下一条）与 sidecar 已有的不可用码。
  - 子组织的链接：现在 `walk_parent_chain(member_uri=…)` 在发链接时检查“被邀请人是父组织成员”，改为在这一步、拿到 `owner` 之后检查。
- **冒名防护（新增约束，需协调者确认）：** 用户名是自报的，所以无用户名链接相当于一张“以一个**新**用户名入组”的凭证。daemon 准入时，如果 `owner` 已是该组织的成员（OrgFS 成员行、Tailcat 成员行或角色表中任意一处有它），一律拒绝，回 `MEMBER_CONFLICT`。否则持链接的人可以自称 owner/admin，拿到对方的角色。
  - **代价：** 已有成员的第二台设备不能再用链接加入（dev 上可以：对同一用户再发一次 `org.invite <user>`）。建议本次发版接受这一退化，登记为已知问题；发版后由已有设备担保新设备（另行设计）。
- **`org.invite` 的结果：** 删除 `user`、`member`、`aclMember`；保留 `org`、`spaceId`、`aclSpaceId`、`link`、`deepLink`、`command`、`invite`、`expiresAt`。传 `user` 时以 `INVALID_PARAMS` 拒绝（参数表不允许多余字段）。`store_org_invite` 的记录在兑换时补上用户名。

### 3.2 P2 自动申请推迟至发版后

**隔离拨号实测（2026-12-09）。** 使用一次性 authority 和本地测试中继。仅提供 `ServerPublic` 时，Tailcat 在握手前报告缺少独立的 disco 公钥。补上 DERP 区域后仍在同一处被拒。对照组使用完整 Tailcat 地址，在该实验配置的控制端口上拨号成功。现有服务端启用随机 WireGuard 预共享密钥（PSK），完整地址携带该密钥，控制端口也可配置。完整地址不适合发到公开讨论组；任何编码、示例、日志和错误信息均不得带出传输秘密。前两次拨号没有到达握手，因此不据此声称实测了单独移除 PSK 的效果。

**独立申请入口草案（待审）。** 新增仅服务成员申请的监听端点，与现有 authority 的 Tailcat 传输分开部署。公开 `org.address` 采用字段白名单，仅包含组织标识、所属 Tailnet 标识、authority 身份公钥和新端点所需的公开寻址信息。申请者直接连接该端点，无中心目录查询。地址版本和具体路由字段在独立传输原型验证后定稿。

1. 通过已有、经审查的双向公钥认证协议建立加密连接。申请者固定地址中的 authority 公钥，证明持有面向该 authority 派生的设备私钥。服务端以握手认证的 peer 作为申请主体。握手须绑定协议用途和目标 authority，防止跨入口重放。传输库对现有密钥类型和用途隔离的支持须先做原型验证。
2. 新监听器只接收 `join-request`。authority 按 `(tailnetId, org)` 定位目标 org cell，核对入口归属和组织策略。`org.request_policy.set {org, accept}` 沿用签发邀请的授权，默认关闭，`org.network` 显示每个组织的 `acceptRequests`。关闭时返回 `ORG_REQUESTS_CLOSED` 及联系管理员的提示，两端均无持久写入。
3. 开启时，在写成员行之前执行 P1 的 uid 冲突、撤销、父组织和原设备检查。用 `(tailnetId, org, peer)` 关联一次持久准入，同时处理并发加入、撤销和中断续做。完成后经认证连接返回该设备加入所需的数据；`org.request {address}` 最终返回 `org.join` 的完成结果。同设备重试先复核当前授权，再恢复进度或读取回执。整个过程不分发可转交的邀请链接。
4. 每个 Tailnet 按每分钟 6 次、突发 6 次限制新准入，另设滚动 24 小时 50 个新成员的内存额度。并发申请预留额度，拒绝后释放，已完成的同设备重试不重复计数。超限返回 `RATE_LIMITED` 与正整数 `retryAfterMs`。超时或一般不可达使用相应连接错误；只有已确定 authority 公钥变更才返回 `ORG_REQUEST_AUTHORITY_CHANGED`，引导重新获取地址。

**发版后原型验收。** 用两个从未共享传输秘密的隔离 home，仅凭公开地址完成握手及一次申请；替换寻址目标时公钥校验必须拒绝，申请端点不得提供 roster 或业务服务。再实测策略关闭零写入、设备重试、重启恢复、并发限流与撤销，以及公开地址和诊断的字段白名单。协议选型和原型证据提交评审后再接入产品。本版本交付 §3.1 的邀请流程。

### 3.3 删除与保留

| 项 | 处理 |
|---|---|
| `org.invite` 的 `user` 参数，结果里的 `user`/`member`/`aclMember` | P1 删除 |
| sidecar `invite-create.owner`、`Invite.Owner`、两处 Owner 比对，`InviteV2` | P1 删除，链接升 v3 |
| `_validate_join` 的 owner 比对 | P1 删除 |
| CLI `mobe org invite <org> <user>` | P1 改为 `mobe org invite <org>` |
| GUI 旧邀请界面（调 `org.invite({org,user})`） | GUI 重构线叠在 P1 上改，与 P1 同时合入；本线不改展示层 |
| WIP 方案 A 的申请码 `mobe-request:v1`、`org.invite --request` / `request` 参数 | 不进任何 PR |
| `org.address`、`network/request` 包（地址格式、authority 辅助函数） | P2 复用 |
| `ORG_REQUEST_AUTHORITY_CHANGED` | P2 保留，含义如上 |
| `invite-create.boundClientPublic`（提交 `555f8971bc`）与“先比 bound key 再查回执”的重放修复 | P2 复用：`join-request` 生成的邀请即绑定 `peer` |
| OIDC 证明代码 | 不接入，不删除；随 #505 在发版后删除 |

**迁移说明（随 P1 写进 `docs/guides/`）：**
- 升级前发出的链接在升级后失效，需要重新生成。
- 邀请方和加入方都要升级：旧客户端会因链接里没有 owner 而拒绝 v3 链接。
- 调用 `org.invite {org, user}` 的脚本改为 `{org}`，结果里不再有成员行。
- 已有成员的第二台设备暂时不能用链接加入（见 3.1“冒名防护”）。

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
  - P1：无用户名链接由首个设备兑换成功；另一设备持同一链接得 `INVITE_CONSUMED`；同一设备重放得原回执；自称已有成员的兑换得 `MEMBER_CONFLICT` 且不提交；`org.invite {org, user}` 得 `INVALID_PARAMS`；v2 链接得 `INVITE_INVALID`；
  - P2：开关关闭时 `join-request` 被拒且 authority 无状态写入；开启时一步加入；同一 peer 重复申请结果相同；超限得 `RATE_LIMITED`；
  - `orgfs.invite` 对组织空间拒绝，对个人空间照常（#513）；
  - sidecar 的 Go 测试覆盖非成员 op 集合、兑换绑定、准入回调失败不提交、`join-request` 幂等与限流。
- **静态门：** 生成器 `--check`、契约影响和契约 diff、结构门、模块边界门、行内注释门，以及第 5 节的新检查及其负对照。
- **真实多节点 E2E：** 在隔离 home 上跑多个节点。P1：生成链接 → 加入成功，另一台设备持同一链接被拒。P2：开启开关 → 凭地址申请并加入成功，关闭后被拒。结果按 PASS / FAIL / BLOCKED 写进 PR 正文。
- **合入时间。** P1 的 dev 截止为 2026-12-10 06:00Z。P2 的验收安排在 0.5.5.5 发版后。

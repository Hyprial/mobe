# 组织旧成员身份核验与 UID 绑定

跟踪 [#1308](https://github.com/Hyprial/mobe/issues/1308)，并收敛
[#1136](https://github.com/Hyprial/mobe/issues/1136)、
[#1254](https://github.com/Hyprial/mobe/issues/1254) 和
[#1310](https://github.com/Hyprial/mobe/issues/1310) 中相同的身份缺口。

## 问题

V3 或备用邀请可以把第二个账号写入组织目录和 ACL。旧成员因此能在双方名册中出现，
但旧路径只保存 `user:<username>`，没有当前登录账号的 `u.<uid>` 绑定。新版名册、真人私聊
和建群入口只接受已核验的 UID，所以再次使用账号核验邀请时，权威端会把没有 UID 绑定的
旧成员视为冲突并返回 `member_conflict`。继续轮询不能改变这个状态，直接放宽读取或投递
会绕过身份核验。

## 目标与非目标

目标是给已经存在的、用户名唯一且仍有效的旧成员增加一条带证明的迁移路径。迁移完成后，
组织 cell、名册投影、真人私聊和建群共用同一个 UID 绑定。

本设计不允许按昵称猜人，不改变普通邀请的权限，不把用户名记录直接当作真人身份，不为
未核验成员开放私聊或建群，也不改变新成员的当前邀请流程。

## 权威条件

只有组织权威端处理迁移，并且必须同时满足以下条件：

1. 当前请求来自新版账号核验邀请，`verified_sub`、issuer、设备证明和邀请代次都已通过
   现有验证。
2. 目标用户名在目录空间和 ACL 空间各有一个 active 行，两个行的 principal 都是同一个
   `user:<username>`，且该用户名不是组织所有者。
3. 组织 cell 中不存在另一个 UID 已绑定到该用户名，也不存在该 `verified_sub` 已属于
   另一个用户名或另一个组织成员。
4. 当前组织及其父组织的拓扑、authority cell、tailnet 和 ACL 仍然有效。子组织还必须在
   每个父组织找到同一用户名的已确认成员，不能只在子组织局部绑定。
5. 目标用户名、issuer、UID 和设备证明在同一份核验请求内保持一致。请求重放、邀请代次
   变化、登录代次变化或任何一项快照变化都返回冲突并要求重新开始。

## 绑定操作

权威端在完成上述检查后执行一个有锁的、可重入的迁移操作。锁的顺序沿用现有
`(spaceId, uid)` admission 锁，且与已有 redemption 记录共用序列化边界。

1. 读取当前 org cell 和目录/ACL 快照，保存 revision、目录 addedAt、ACL addedAt、现有
   设备列表和邀请代次摘要。
2. 在 org cell 中以 `u.<verified_sub>` 建立唯一 member 记录，username 保留原目录用户名，
   role、invitedBy、joinedAtMs 和已有设备数据按原记录保留。不能清空或重新签发已有设备。
3. 写入一条与 `(spaceId, inviteId, generation, username, verified_sub, issuer, device)`
   绑定的持久迁移记录。重复执行同一请求必须返回同一结果，不得产生第二个成员或第二个
   device row。
4. 重新读取目录、ACL、cell revision 和当前登录身份。所有摘要仍相同才提交迁移结果，
   否则回滚本次 cell 写入并返回 `MEMBER_CONFLICT` 或 `INVITE_BINDING_CHANGED`。
5. 迁移成功后，现有 seat-version、roster-fetch 和 member listing 继续走现有 UID 校验。
   不增加以 username 作为真人目标的回退分支。

迁移记录必须区分 `pending`、`completed` 和 `withdrawn`。写入失败或进程重启时，重试只
能恢复同一记录，不能根据用户名重新选择目标。撤回邀请时，撤回迁移记录并移除本次新增
的 UID cell 行，但不能删除迁移前已经存在的目录、ACL 或设备记录。

## 失败语义

- 没有唯一用户名行、存在多个候选、UID 或 issuer 冲突，返回 `MEMBER_CONFLICT`。
- 权威 cell、目录、ACL、父链或登录状态不可读，返回 `AUTHORITY_UNREACHABLE`，不写入。
- 邀请过期、代次不匹配、设备证明不匹配，沿用现有邀请错误码，不写入。
- 迁移已经完成且摘要相同，返回幂等成功，重新读取结果必须显示同一个 UID。
- 迁移已完成但摘要不同，返回冲突，不覆盖旧绑定。

## 影响面

实现应复用现有 `verified_seat_version`、`admit_org_member`、org cell writer 和
`member_listing` 的公共边界。需要新增一个只允许权威端调用的 legacy-binding helper，不能
让 GUI 或普通 CLI 自报 UID，也不能把绑定逻辑放到浏览器或 tailnet 客户端。

现有新账号邀请、同账号第二设备邀请和普通组织加入的行为保持不变。只有在旧成员明确
通过新版账号核验邀请后，才允许从用户名记录迁移到 UID 记录。

## 验收与回归

先补失败测试，再补实现和通过测试，至少覆盖：

1. 旧成员只有 username、没有 UID，核验前真人名册不可投递，核验后出现唯一 UID 并能发起
   真人私聊。
2. 两个用户名行、同一 UID 已绑定其他成员、issuer 不同、设备证明不同、邀请代次变化，
   都拒绝且不改变原目录/ACL/cell。
3. 迁移写入中断、进程重启、重复请求和并发请求只产生一条迁移记录与一个 UID 成员。
4. 子组织父链缺少同名成员时拒绝，父链全部确认后才允许绑定。
5. 迁移后联系人选择器和创建群页面只显示规范 UID 目标，未核验旧成员仍显示不可用提示。
6. 新账号邀请、普通 V3 加入、撤回邀请和同账号第二设备路径回归通过。
7. 真实验收使用两台独立设备、两个已登录 staging 账号和当前 internal 构建。记录邀请签发、
   加入、重新核验、名册 UID、真人私聊收发和重开页面结果。缺少任一条件记为 BLOCKED，
   不以 CLI 或同机模拟替代双机 GUI 验收。

## 交付拆分

设计 PR 合入 `dev` 后，再在 `intg/org-invite-device` 上分步实现。实现 PR 必须引用本设计
PR 和 #1308，并在每个阶段同步本机 kanban、GitHub Project、Issue 和真实验收证据。

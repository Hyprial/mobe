# mesh 接口逐项核对
当前状态：未实现

基线 `741ae8a4384e4db740d1bf7710754275ac7ed505`。以下是静态核对与迁移建议。行号均相对该提交，#2145 另据并行提交 `6a93ace43a` 的 `contract/sidecar-tailcat/org-read-local-v1.md` 草稿。目标接口名只用于说明，不新增 CLI、IPC、网络操作或公开字段。

## 1. 十个窄端口的 36 项

路径省略 `src/mobe/core/`。`P` 为 `runtime/ports/tailnet/ports.py`，`D` 为同目录 `departure.py`。`N` 为 `domain/cells/kinds/org/network/`，`T` 为 `N/tailnet/__init__.py`。`A` 为 `app/application/`，`R` 为 `A/netendpoints/reconciliation/`，`F` 为 `A/netendpoints/forwarding.py`。`L` 为 `edge/services/tailnet/lifecycle/`，`S` 为 `L/service.py`。表内同一行列出代表性产品调用点，含必要的边车内部调用，不把定义当调用。

`P:162–174` 的 `TailnetPort` 只组合九个窄端口，未包含 `TailnetDeviceKeyPort`，自身不声明方法。`P` 有 26 项，`D` 有 10 项。每个旧接口只列一次。去向指旧入口，拆出的执行动作写在末列。核对依据为 `docs/reference/decisions.md` 的 `d-orgfs-over-zenoh`、`d-roster-signing-keys`、`d-v3-invite-projection`、`d-org-invite-direct`、`d-org-rejoin`、`d-join-roster-unavailable`、`d-sync-roster-unavailable` 和 `d-zenoh-rust`，以及 `contract/org-network/invite-preview.md`、`contract/sidecar-tailcat/README.md`。

| 旧端口与位置 | 成员 | 实际调用方 | 去向和兼容约束 |
| --- | --- | --- | --- |
| DeviceKey P40 | `read_device_identity` | `app/composition/tailnet/startup.py:55`，`L/create.py:170` | 移到本机设备密钥接口。读本机公开身份、代次和公开键，缺记录与损坏分开处理。 |
| DeviceKey P42 | `read_own_address` | `L/create.py:176`、`L/join.py:535`，`S:680` 传函数 | 留在 mesh。读本机连接地址，替换 `N/ipc.py:185–191` 的直接读文件。地址保密，保留缺值。 |
| Bind P48 | `bind` | `T:63,99,109`，`R/dm_roster.py:273`，其余见下文 | 移回组织管理。父链和共享关系由组织计算，`L/bind.py:23–60` 的纯校验收进公共值类型，适配器只接已核验的绑定。 |
| Status P54 | `status` | `T:87`，`A/messaging/orgfs_bridge.py:383`，`R/dm_roster.py:275` | 留在 mesh。全机或单根网快照，含修订、角色、有效租期、活动设备及墓碑。不可用不能当空表。 |
| Status P60 | `candidates` | `T:319`，`N/ipc.py:876` | 由通用代码推导。按根网取或排除候选，保留单侧拨号、复制对端及尽力读取语义。只允许后台发现吞掉失败。 |
| Status P69 | `owner_for_key` | `N/ipc.py:592` | 由通用代码推导。按本机服务端对应的连接键查唯一设备归属，歧义、主键及服务端键均不匹配。 |
| Status P76 | `readiness` | `F:387,397` | 删除网口，诊断逻辑平移。app 把原当前观测与 zenoh、OrgFS 状态合成原诊断，沿用 `S:636–648` 的观测来源，不为诊断增加一次查表。 |
| Create P87 | `allow_replica` | `N/authorities/sync.py:143` | 删除独立入口。Tailcat 在准备授权设备时只登记已核验的待复制对端，返回固定授权信息。 |
| Create P89 | `offer_replica` | `N/authorities/sync.py:66` | 删除独立入口。Tailcat 由持有副本的提供方向等待方发起连接并发送快照，保留原方向、超时与身份校验。 |
| Create P91 | `set_authorities` | `N/authorities/__init__.py:141`、`sync.py:94` | 留在 mesh，保留 `set_authorities`。组织定名单，根网执行，核对返回集合。保留子组织禁止改根网的校验。 |
| Create P93 | `create` | `T:119`，`N/authorities/login.py:72` | 留在 mesh。组织从原 owner cell 选择初始设备，执行端只收已选设备和根网，保留 `create-<spaceId>`、原迁移回执及继承时零调用。 |
| Invite P104 | `invite` | `N/service.py:349`，`N/request/issuer.py:197` | 留在 mesh，收窄为 `issue`。给已批准的作用域发一次性凭据。绑定主体、用户名和派生连接公钥必须齐全或全无，不改变原有效期与既有席位限制。 |
| Invite P112 | `invite_preview_capable`（属性） | `N/preview/__init__.py:151`、`N/service.py:393`、`N/preview/session.py:76–77` 同步换探测对象 | 删除公开属性。适配器把原能力折成可选的绑定支持，签发端在写预览记录前判断支持性。保持旧边车跳过、显式不支持照旧拒绝。 |
| Invite P114 | `project_invitation` | `N/preview/__init__.py:50` | 移回组织管理。组织定名称、ACL、摘要与失效顺序。mesh 的 `bind_grant` 只按代次和期望修订安装或失效已给定绑定，原投影和失效两种报文不变。 |
| Invite P116 | `preview_invitation` | `N/preview/session.py:76–88` | 移回组织管理。组织核对展示对象、当前身份和期限。入网前由 `check_grant` 取原已认证绑定与证明，全分支只读，不依赖 zenoh。 |
| Invite P118 | `confirm_invitation` | `T:268–278` | 移回组织管理。一次性取走引用并复验，执行用 `join` 的携证明分支，仍发 `invite-confirm-v1`。失败不能退到普通兑换。 |
| Invite P122 | `invitation_decisions` | `N/preview/__init__.py:106`、`N/tailnet/seat_fence.py:21`、`R/__init__.py:233` | 留在 mesh，改读 `receipts`。保留已签发、已兑换、已撤回、读时到期、代次、实际对端、修订及游标校验。组织判定是否入席。 |
| Invite P126 | `withdraw_invitation` | `N/request/issuer.py:414`，`R/__init__.py:192,224` | 删除。`S:521–522` 只丢弃下一个方法的返回值。`withdraw` 保留实现内原校验。签发恢复仍传原操作号作代次，对账两处传原 generation，均不新增回执比对。`seat_fence.py:91–97` 保留额外比对。 |
| Invite P128 | `withdraw_invitation_receipt` | `N/tailnet/seat_fence.py:91`，`S:522` | 留在 mesh，收为 `withdraw`。组织先作撤回决定，执行端以根网、邀请号、代次执行原幂等撤回，返回消费绑定。 |
| Invite P130 | `revoke_withdrawn_device` | `R/__init__.py:172`、`N/tailnet/seat_fence.py:59` | 仅删除 `S:557–573` 的封装。两处原位改调 `revoke_devices`，保留各自条件、单设备、确认值、当前修订、`invite-withdrawn` 原因和 1 秒期限。操作号分别沿用 `withdraw-<redemption_key>-<revision>` 和 `seat-revoke-<generation>-<revision>`。 |
| Join P138 | `join` | `T:229,249` | 留在 mesh。普通兑换、凭确认绑定兑换、按回执恢复为互斥输入，分别执行原路径。原回执不能续租或更换固定授权设备，恢复须另取当前网络名册。 |
| Join P145 | `announce_join` | `T:282`，`L/join.py:518` | 留在 mesh。新加入须在组织端本机令牌消费后公告，恢复路径保留原公告选项，不能提前合入兑换。 |
| Admission P153 | `fetch_dm_roster` | `R/dm_roster.py:274` | 不再改经 zenoh，由[签名的组织名单](../signed-org-roster-2026-12-24.md)取代（t1rd 2026-12-24）。旧方法和旧的 `roster-fetch` 名单读取保留到 R3 切换后由 #2148 删除，不计为本次删行。 |
| Admission P155 | `set_signing_key` | `R/signing_keys.py:75` | 移到本机设备密钥接口。仅交接设备 UID 和签名公钥，校验回显，保持独立附表和修订算法。 |
| Admission P157 | `dm_seal` | `A/messaging/direct_users/peer.py:302` | 移到本机设备密钥接口。保留私信用途、设备绑定和原字节，禁止拿私信操作代替名册密封。 |
| Admission P159 | `dm_open` | `A/messaging/direct_users/peer.py:297` | 移到本机设备密钥接口。本机核验资格与用途后解封，保留原错误及超时。 |
| Leave D331 | `leave` | `N/lifecycle/leave.py:255,272`、`deletion.py:629,640` | 留在 mesh。仅执行本机忘记，区分主动退出与组织删除。共享、继承和无根网不发忘记命令。 |
| Leave D341 | `authority_pin` | `N/lifecycle/leave.py:92`，`F:560`，`R/dm_roster.py:276` | 移到本机记录读取。读保存的固定授权设备号，断网也能读，不以本轮在线名单替代。 |
| Leave D343 | `clear_local_redemption` | `N/lifecycle/leave.py:299`，`F:564` | 移到本机回执清理。检查本机剩余引用后清理独占回执与降级进度，保留分阶段退出恢复入口。 |
| Revoke D353 | `revoke_devices` | `T:442`，`S:560`，`L/departure/journal.py:775` 直调实现 | 留在 mesh。仅接已确认的精确集合和修订，执行原 `member-revoke`。最后一处改走端口，继承网或空集合保持零写。 |
| Revoke D360 | `prepare_revoke` | `T:515` | 移回组织管理。选设备、核席位、留确认记录和修订冲突证明，继续使用同一把锁、同一文件。 |
| Revoke D376 | `commit_revoke` | `T:572` | 移回组织管理。先记上层已写或保席，再发精确撤销，沿原日志补记结果。 |
| Revoke D388 | `mark_revoke_projected` | `T:547,595` | 移回组织管理。原席位及身份复核通过才记投影完成，网络不读 cell。 |
| Revoke D399 | `pending_self_leaves` | `T:337` | 移回组织管理。只查原移除日志可续阶段，不另设队列。 |
| Revoke D401 | `forget_removals` | `N/lifecycle/deletion.py:525` | 移回组织管理。仅按删除流程的目标和阶段清原日志，不能清网络墓碑。 |
| Destroy D441 | `destroy` | `N/lifecycle/deletion.py:466,490,507` | 留在 mesh。根网按确认及修订关闭，保留关闭记录。继承和缺失分支不发命令。关闭与本机忘记分开。 |

<a id="minimum"></a>

## 2. 第二种网络最少要实现什么

选择点是 `app/composition/tailnet/startup.py:18–23`。沿用现有 `core/runtime/ports`、`TailnetService`、supervisor 和控制器。domain 和 edge 依赖公共值与窄接口，app 组装时只给各方需要的那部分。不给组织通用 `request(op, params)`，不另建逐方法转发层。

| 范围 | 需要提供的操作 | 可否省略 |
| --- | --- | --- |
| 必需 · 本机与设备表 2 | `read_own_address`、`status` | 连接材料在建网前也要能取，不能从已入网名单推断。设备表支持全机、单根网及原有显式刷新，区分不存在、已撤销和暂不可用。 |
| 必需 · 生命周期 5 | `create`、`set_authorities`、`leave`、`revoke_devices`、`destroy` | 建网、变更授权集合、本机退出、精确断开设备与关闭整网都有独立执行结果。 |
| 必需 · 凭据 5 | `issue`、`receipts`、`withdraw`、`join`、`announce_join` | 执行端持有唯一消费记录。公告涉及真实 `member-announce`，必须在本机令牌消费后才能执行。 |
| 必需 · 原端口外接线 | 提供能交给 zenoh 的本机端点，接通成员变化通知 | 两项都要验收。若由既有接线提供，不重复实现。 |
| 可选 · 预览 2 | `bind_grant`、`check_grant`，以及 `join` 的确认分支 | 仅在完全不承接此类邀请、无未完成预览且产品允许不提供时成对声明不支持。不能把预览降为直接兑换。 |
| 通用 · 状态投影 2 | `candidates`、`owner_for_key` | `L/projection.py:193–232` 从设备状态和本机公开身份计算。适配器给出有效对端、连接材料、拨号顺序依据、受限同步目标及归属绑定。保留排除项、单向拨号、唯一匹配和歧义拒绝。无同类键且无调用者才可明确不支持反查。 |
| 通用 · 本机记录 2 | `authority_pin`、`clear_local_redemption` | `L/departure/leave.py:41–69` 离线读原设置、按其他引用清原回执，不新增网络操作。只能读当前实现有效的固定记录，不能以在线查询替换。 |
| 独立 · 本机设备密钥 4 | `read_device_identity`、`set_signing_key`、`dm_seal`、`dm_open` | 复用本机实现，单独注入，不重新生成设备身份。授权来源见第 3 节。 |

**口径。** 上表 36 项逐项只有一种去向：留在 mesh 的必需操作 12 项；移回组织管理的 9 项，即绑定 1、预览 3、移除日志 5；删除 4 项，即无返回值的撤回封装、撤回已兑设备的封装、能力属性和就绪端口；交给通用代码或本机记录的 4 项；归本机设备密钥的 4 项；收进 Tailcat 适配器的复制准备 2 项；改经 zenoh 的业务名册 1 项。12 + 9 + 4 + 4 + 4 + 2 + 1 = 36。预览的 `bind_grant`、`check_grant` 不在 36 项的旧名字里，由 `project_invitation`、`preview_invitation` 改名而来，算作 2 项可选。这是十个旧端口内的比较，不是整机能力清单。基本接入还须满足端点和通知两项要求。旧名册在 #2148 前保留。以下各功能仍按原产品支持范围验收，当前实现不缩减能力。

- **zenoh 接线**需要本机可拨端点和变化通知。通用代码筛选出的对端由适配器映射或释放，app 通过 `list_reachable_endpoints()` 交付本机端点。成员变化接回 `F:830` 的 `_request_forwarding_reconcile`，重新读取当前状态再更新端点。通知只触发重读，不授予权限。无槽位的网络直接提供等价入口和失效通知。OrgFS 只消费同步和应用给的归属提示。
- **组织管理**使用表中生命周期、凭据和设备状态，触发同步由 app 接线。#2145 的 `org-roster-evidence` 是独立本机读，要求当前范围内一致的公开证据，不能由几次普通 `status` 拼出。换网络要提供等价的授权、租期、绑定和签名公钥来源。#2146 启用新读前必须具备。`org-roster-seal/open` 是另外两个限定用途的本机设备密钥操作，与私信互不替代。仍由可信本机执行端核对当时的授权和公钥，组织不能指定替代公钥。更换网络可以复用原密钥和算法，但须接上新网络的实时资格核验，不能继续查已停用的旧成员表。
- **手机与服务转发**在提供对应功能时必须实现下表的配对、开关端口、设备限制、映射和解除。没有该功能才可明确声明不支持。信箱交付、诊断和启动恢复沿现有接线分别保留。缺少当前产品依赖的任何能力都不能上线替换。

### 一个授权意图如何在两种网络上执行

组织提出一个意图“让这些设备成为根组织授权设备”。**只有 `set_authorities` 写入最终授权集合**。准备同步与生效是不同阶段，不跨设备合为一次调用。准备由适配器在原信箱的两个独立事件上接线，只有需要复制的实现才提供这两个处理函数。各自使用本机锁，等待信箱或 OrgFS 期间不持锁。组织核验申请和政策，适配器解释复制内容，任何准备结果都不能当作名单已生效。

| 旧动作 | Tailcat 的触发点和方向 | 单中心实现 |
| --- | --- | --- |
| `allow_replica` | 等待同步的本机授权端在 `poll_waiting` 核验双方请求和登录身份后登记 `(owner, peer)`，10 秒。只记等待对象，不拨号。固定信息与证明按原格式密封后经信箱送给提供方。 | 无需登记复制对端的 RPC。必须有等价的受限同步条件，不能空报已准备。 |
| `offer_replica` | 收到信箱回复、已有副本的提供方在 `supply` 核实证明、归属、根网和政策后主动连接，30 秒。快照从提供方送往等待方，等待方在 `acceptReplica` 核对预登记身份后合并。按原顺序触发端点重算。 | 无需对等复制 RPC。中心要能证明确实可同步，未满足就保持未完成。 |
| `set_authorities` | `_finish` 取得目录与 ACL 后复验身份、所有者、活动状态和 AUTO 策略，更新 ACL，再在根网授权端提交完整集合。也保留 `N/authorities/__init__.py:141` 直接名单变更。校验根网所有权、排序、写入及精确回显，10 秒。 | 必须落实完整授权并核实实际生效集合。仅验证已一致时可免写，不得将申请成功等同于授权完成。 |

授权覆盖凭据签发与撤回、设备准入与撤销、关网、续租、授权名册证据和签名公钥接收，各操作保留原额外条件。按 `contract/sidecar-tailcat/README.md` 的根组织授权设备规则，`authorityDeviceIds` 是集合，`authorityDeviceId` 是本机选定路由。旧表缺集合时沿用原单个固定设备，邀请仍绑定原签发者。拒绝空集、重复项、无效设备及回显不符。被撤下的本机须重新取租。中断沿原等待条件、信箱证明、目录与当前授权记录复查，未就绪不得发布成功。

**调用契约。** 组织传 `spaceId`、根网标识、是否拥有根网及受限操作意图。根网标识在兼容编码中仍叫 `tailnetId`。变更复用 `Op` 的原操作号与剩余秒数，遇到重复调用核对原参数，不扩大超时。快照为不可变值，设备标识、账号、状态、修订、有效性、授权设备、公开身份与对端绑定可验证。地址和凭据用不可解释的原值，具体键格式、派生和匹配由适配器完成。审计中已有的身份摘要按原字段顺序和字节生成，保留旧日志的比较结果。原操作不支持操作号时不凭空承诺重放。`membership/runtime.go` 的 `checkInviteAdmitPreconditions` 和 `inviteClaimsConflict` 仍在提交侧检查同账号活动设备、撤销后重入绑定、子组织重复声明及现有成员主体冲突，禁止移除或在组织侧提前判断后跳过。保留错误码、详情、先后次序和诊断文案。

- `issue(绑定, 已批准条件, Op)` 返回邀请号、原截止时间和不透明凭据。`bind_grant` 以同一邀请、代次、预期修订和组织提供的目标原文执行条件写或失效。沿用 `DecisionStore.Project`，必须匹配空间、代次及预期修订，已绑定账号或已有成员的邀请拒绝投影。发布要求已签发、未到期、无活动投影，旧摘要和 ACL 若存在须一致。`check_grant` 返回可验证的目标、证明和期限。成功、拒绝、取消、超时及重复核对均无持久写入、预留、配额、席位、设备、回执变化或通知。这条保证按第 6 节验收：每个分支调用前后，对边车成员表文件、操作回执表、组织的 `issuances/` 和 `invitations/` 逐字节比较，并比对目录、ACL 与通知。证明只用于本轮挑战、原邀请、当前设备与已核验目标，缺能力或结果未知不能改走普通兑换。`join(绑定, 普通凭据 | 已核验凭据及证明 | 已存回执, Op)` 返回设备、修订和实际阶段。适配器可执行原 v3 挑战、核验和失效屏障，不能挑选组织、决定准入政策或代用户确认。
- `receipts(根网, 游标)` 按邀请号升序从排他 `after` 读至多 64 条，按编码字节上限提前截断，单条超限报 `MEMBERSHIP_LIMIT_EXCEEDED`，`next` 为空表示末页。`issued`、`redeemed`、`withdrawn` 沿用原记录，未消费且到期时只在读取时投影为 `expired`，不写盘，消费身份仍为空，代次不变。`withdraw(根网, 邀请号, 代次)` 由实现按 `S:524–555` 从这三项确定性派生原操作号，重试取同一回执，调用方不另传编号。撤回只改邀请记录并返回消费身份，设备撤销由组织另行发起。`revoke_devices(绑定, 已确认设备集, Op)` 保留原条件写和冲突返回。原移除日志的执行逻辑只通过 `status` 与 `revoke_devices` 访问网络。`L/departure/journal.py:106–111,207–218` 需要保留原非授权端刷新分支，用显式要求先刷新该根网的读模式执行原 `roster-fetch` 再取快照，普通读不刷新。查询失败、无该网、身份变化分别保持原错。
- `L/departure/journal.py:30–46,70–98` 的文件锁、原子替换和父目录同步全部原位保留。装配从原 `departure` 出口绑定 home 并注入日志操作，替换 `S:355–435` 的逐项转发。日志依赖窄的状态和精确撤销入口，移除其直接 RPC 依赖。计划和回执共享字段及序列化实现，保持不同类型和 `commit` 只收计划的检查。`L/create.py:35–105` 中读取组织名册形状的投影移到组织或装配，网络只对已选设备检查可执行性。禁止边车在控制连接中等待组织 actor 作决定。

**绑定调用方。** 第 4 步同批迁移 `T:63,99,109`、`org/cell_actor/{sub_org.py:393,sync.py:765}`、`N/request/worker.py:827`、`N/authorities/{sync.py:191,login.py:69}`、`N/tailnet/seat_fence.py:33`、`F:560,565`、`R/__init__.py:137,195,238`、`R/dm_roster.py:273`。即使调用者丢弃结果，也保留对子组织根网提示的校验。与 #2146 重叠的一处由该线按同一公共值类型改接，避免同时编辑。

### 十个端口之外的调用

| 消费者和现址 | 最小能力及迁移 |
| --- | --- |
| `A/netendpoints/endpoints.py:541,584,602–604`、`F:520,587–589`、`edge/services/forwarding/slots/reconcile.py:87,134,175–184` | app 取候选，原映射与解除映射函数留在适配器。用注入的候选读取替代从转发层反向导入组织。保留固定槽位、排除退出根网、已连接端点不动及原重拨等待。`T:294–306` 改为发起连接请求，app 调现有 `attach`，回传已映射设备清单。 |
| `A/messaging/orgfs_bridge.py:111–115,173–191,382–383`、`edge/adapters/storage/replicated_spaces/composition/state/sync.py:301–317` | 用端口的活动设备投影替换对 `edge.services.tailnet.active_members` 的导入，保留复制对端、归属冲突拒绝和 `(principal, unavailable)`。不把业务名册读取或授权策略塞进 OrgFS，不因读不到表而放行。 |
| `N/request/issuer.py:79–100,417`、`N/authorities/sync.py:147`、`app/daemon_wiring/onboarding/org_mailbox.py:251–252` | 装配分别给签发者 `mailbox_seal`，申请者 `derive_client_key` 和 `mailbox_open`。组织核验申请与签发条件。申请者的实际派生来源是 `org_mailbox.py:251` 的 `supervisor.derive_client_key`，与 `N/ipc.py:193–201` 中只传入未读取字段的闭包分开。旧凭据交付仍走信箱，设备私钥持有证明由现有连接完成。`domain/cells/kinds/org/cell_actor/sub_org.py:411–412` 的启动判断交给装配。 |
| `F:248–307` | 手机只取当前配对介绍、服务公钥及 `mobile_expose/mobile_unexpose`。地址格式和能力探测在适配器，原配对、独立端口、替换和撤销顺序不动。 |
| `domain/cells/service_grants/enforcement/{enforcer.py:621,674,roster.py:74–139,wiring.py:75}`、`edge/api/ipc/router.py:462,475,524,579`、`edge/services/service_connect/manager.py:360,616,698,760` | 服务端只取可准入设备、按授权解析连接键和 `expose/ensure_exposure/unexpose`，连接端只取 `map_service/unmap_service`，诊断保留 `peer_key` 和已有状态读。适配器封装键格式、上限、控制器及暴露记录读取。服务授权仍由上层筛选，边车只接派生准入集合，不接授权文档或服务凭据。 |

## 3. 谁保管什么，哪里可以续做

1. **账号核验邀请。** `N/request/invitations/ledger.py:123–153` 在 `state/org/request-mailbox/invitations/` 以邀请验证值定位，仅在检查通过后预留同一申请号与 nonce 的摘要。只准原申请继续。`N/request/store.py:36–49,247–263,300–305` 和 `issuer.py:324–368,392–417` 用原空间锁和 `issuances/` 文件，在发证前固定操作号、主体、用户名、派生设备公钥、席位版本、期限，取得回执后补邀请号、登记和密封回复。恢复复验原申请与席位，按原操作号重取，已关闭则撤回指定代次。此账本裁定哪份申请占用链接，实际入网仍由授权边车裁定。
2. **普通 v3。** `N/service.py:316–409` 先校验权限和父链，再以随机操作号发证，随后 `N/binding.py:101–106` 登记邀请。`N/preview/__init__.py:47–99,144–181` 保存组织目标和修订，变更前先失效。`N/preview/session.py:62–109` 只在内存保存当前身份与一次性引用。保留原支持范围，未交付前中断没有可恢复的组织签发意图，不能据此重发或延长有效期。`sidecar/mobe-tailcat/internal/membership/store.go:822–858` 只执行组织给出的版本条件与原绑定。
3. **一次兑换。** 下文 Go 路径省略 `sidecar/mobe-tailcat/internal/`。`membership/operations.go:813–923,926–979` 在证明后重核代次，按同一存储锁串行化消费与撤回，原 `membershipStore` 一次写入消费身份、实际连接对端、必要的根网设备变更和操作回执。子组织不增加根网成员。普通重放须同设备同对端同操作、身份仍有效。凡原协议允许重放，均重新证明，取原回执后另行 `roster-fetch` 并 `ApplyRoster`（`membership/operations.go:223–249`）。按本次拉取起点算租约，拉取或安装失败不能以旧回执报恢复成功。确认分支已兑即拒绝，不能用普通重放替代。`R/__init__.py:157–266` 按执行事实、当前绑定与席位对账，保留两处条件写；已撤回、已换代或身份不符不可拿旧决定恢复席位。
4. **接收端。** `L/join.py:248–282,295–366` 在普通兑换前写 `tailnet/migration/<根网摘要>.json` 的 pending 及 `redeem-<inviteId>`，沿原 pin、参数和回执续做。`L/join.py:414–446` 的预览确认先发请求，成功才在无旧记录时写 complete，并不产生普通 redemption 数据。若结果不明，只按原路径查组织和已提交记录。`N/join/__init__.py:33–70,79–130` 的本地令牌账本防本机重用，`org/join-attempts/` 只允许同一邀请与设备、相同入席时间和离开状态、已入目录而 ACL 未入的普通路径续做。KP-171 所述消费后尚无部分凭证的窗口仍可能拒绝重试。不得承诺全程自动恢复。
5. **撤权。** `N/tailnet/seat_fence.py:31–103` 对原代次先记撤回中，再比对实际消费设备、主体、对端与当前修订。撤回先提交则不可兑，兑换先提交时仅根网邀请且当前设备精确匹配才按回执撤对应设备，不能以用户名批量推断。子组织只结算本组织目录与 ACL，保留独立根网资格和其他合法授权。最后一台根网设备撤销时，边车原子关闭其未消费的绑定批准。`T:514–605` 和 `L/departure/journal.py:748–851` 继续使用 `tailnet/removals/`。组织通过 `T:515` 的 `prepare_revoke` 按原操作号重读计划，核验后执行或保留上层变更，`T:572` 以原计划和上层回执调用 `commit_revoke`，仅在需要时由 `journal.py:775` 调 `revoke_devices`。`T:547,595` 的 `mark_revoke_projected` 在投影完成后补记。`pending_self_leaves` 和 `forget_removals` 仍读或清同一日志。唯一写入方始终为 `L/departure/journal.py`，domain 不写文件、不加第二条执行路径。保留 `pending-confirmation` 和 `pending-authority` 两个等待条件。按原 `orgfs-pending → tailnet-pending → complete` 续作，保席时保留原上层回执，待投影时复验再补投影。仅有明确未提交证明才走 `revision-conflict → revision-confirmation`，超时不更换操作号。
6. **断开与退出。** `membership/operations.go:483–516` 提交墓碑并清地址和连接键。`engine/clients.go:258–259,449–485` 按当前有效授权关闭失去准入的已有入站、受限暴露连接，解除出站和服务映射。保留其他根网、复制或独立授权仍允许的连接。未收到更新的普通成员只在原租约内有效，`membership/types.go:36`、`store.go:356–416` 定为 300 秒，授权设备同步须另验。不得把目录删除、撤回成功或诊断字段当断连证据。退出按 `N/lifecycle/leave.py:211–305` 先发布退出并丢本地副本，再脱离 zenoh，最后忘记独占根网；保留离线发布和冲突的既有边界（KP-373、KP-374）。

**私钥与签名。** 只有 `read_device_identity` 可脱离网络离线读。私信与名册加解密均从当前网络取有效资格与设备键绑定，操作前和交付前复核，变化时不交付。`set_signing_key` 只向当前有效授权设备交接公钥。切换后不得用停用网络的成员表、授权端或租约。 `edge/adapters/transport/network/tailcat/keys.py:257–303` 让边车生成并保管网络私钥，只回传公开记录。证明、派生、私信、信箱及 #2145 密封解封在持钥端执行，业务层不能传入任意私钥、选替代公钥或发起任意签名。区分另一套设备签名身份。`app/composition/cell_delivery/owner.py:59–66` 已用本地身份为群条目作限定用途签名，只返回公钥与签名；`R/signing_keys.py:75` 经本机设备密钥接口只交 UID 与签名公钥，现有边车核对回显。维持原签名存储与调用者，不把签名私钥复制给边车，组织端不接触两类私钥。

## 4. 13 个文件与旧数据

`git grep -ilF tailcat -- src/mobe/core/domain` 得 13 个文件，改用 `-inF` 得 27 个命中行，含注释、文案及路径。对 `src/mobe/core/edge/adapters/storage/replicated_spaces` 同查为零。另查 `tailnet` 命中 53 个 domain 文件，两词并集 58 个，复制存储两词均为零。文字计数无法覆盖所有转发调用和键格式。下表 `U` 为 `domain/cells/kinds/user/`，`O` 为 `domain/cells/kinds/org/org_directory/`。

| 文件与现有行 | 替换及原数据处理 |
| --- | --- |
| `N/ipc.py:145` | 删具体映射闭包，app 注入连接动作及读地址能力。原槽位、超时、错误由适配器保持。 |
| `N/lifecycle/leave.py:212` | 文档改称忘记设备网络，保留原顺序与回执。 |
| `N/request/issuer.py:260` | 缺地址走中性错误，原 `DEVICE_ADDRESS_UNAVAILABLE` 对应文案由兼容边界原样提供。 |
| `N/service.py:332,483,815` | 同一缺地址错误按原场景保留两种文案。退出说明改为释放设备网络。通过注入读取公开设备与地址。 |
| `N/state.py:5,55,299` | 去除实现名。退出记录仍读写 `state/tailcat/left-orgs.json`，把 `:45` 的 edge 导入移到装配或公共存储函数，ACL 与创建意图仍在 `state/org/`。 |
| `O/invite.py:10` | 邀请地址与入网凭据原样携带。兼容编解码器保留 `inviterAddress`、`tailnet`、嵌套授权地址、字段集合和规范字节。 |
| `O/models.py:190` | 目录中 `address` 保持同字段原值，上层只传递，交给网络解析。 |
| `U/device/machine_binding.py:5,22` | 机器绑定路径由兼容存储布局提供，仍读 `state/tailcat/machine-binding.json`，保留指纹、首次发布与换机判断。 |
| `U/device/models.py:4,23` | 只描述设备公开记录，区分设备公钥、连接地址及独立凭据。 |
| `U/device/store.py:1,38,40,43–45,63` | 旧布局读取下述四项；密钥路径只供生成、存在性检查和边车启动使用。 |
| `U/device/transport_credential.py:474` | 说明仅删除本地传输凭据，保留设备网络密钥和原清理范围。 |
| `U/onboarding/home_binding.py:39–41` | 兼容布局提供原三个状态文件的存在性探测，仍仅查元数据，不能把旧 home 判空。 |
| `U/onboarding/logout.py:15` | 明确保留设备网络材料，登出不遍历或删除这些文件。 |

**读取与回退。** 物理路径只在网络适配器或共用的旧布局实现中出现，启动前的离线身份检查不依赖正在运行的网络。`U/device/store.py:67–99` 先读 `state/tailcat/device.json`，再按存在性合并 `device-identity.json`。主记录缺失沿用缺失语义，附表缺失保留旧记录，损坏照旧拒绝。`state/tailcat/address` 独立按需读，缺失仍未就绪。`secrets/tailcat/device-key.json` 不复制、不重签、不导出。`edge/services/tailnet/maintenance/settings.py:43–70` 继续尊重 `forwarding.tailnet.membershipStore` 覆盖及 `authorities`，默认 `tailnet/membership.json`。保留旧文件权限、原子写入、目录同步、旧字段和回执。无探测式双读、双写或迁移。升级与回退都用原文件。

**兼容编码。** `O/invite.py:115–178,233–300`、`O/tailnet_invite.py:12–45` 的 v3 严格校验移到兼容编解码边界，公共值只给空间、授权设备标识、有效期及不可解释的连接材料。保留 `mobe-invite:v3:` 与深链两种表示、原规范化摘要、父根对应及原拒绝规则。`N/request/address.py:84–149`、`request/invitations/voucher.py:25–52` 和 `request/requester/__init__.py:375–398` 的 v4、内含的 v2 地址、密封回复中的凭据、固定授权公钥及内外期限比较全部保留。具体 `nodekey:` 格式和 `clientPublicByServer` 的解释留在网络实现，不能仅替换文件中的名称。地址、链接、证明不进日志。

## 5. 混版、相邻工作与验收

“旧”指基线支持当前协议的版本，“新”只加入本次重构。下表的本机组合与跨机组合是两组独立试验。跨机先用各版本自带的边车，再交换发出方，验证有效旧邀请在升级后仍有效、已入网设备无需重加。

| 版本 | 本机 daemon / 边车 | 跨机普通 v3 签发 / 加入 | 跨机账号核验 v4 签发 / 加入 | 名册读者 / 固定授权端 |
| --- | --- | --- | --- | --- |
| 旧 / 旧 | 原 stdio v8 对照 | 原预览、确认或受支持的普通兑换 | 原申请、核验和设备绑定 | 原读取 |
| 旧 / 新 | 忽略可选能力 | 已发未到期邀请升级后照常核对 | 复验原地址、授权键、期限和内嵌凭据 | 旧读者沿旧路 |
| 新 / 旧 | 根据实际握手逐项判断。缺预览能力跳过旧投影，显式请求写前报 `SERVICE_UNAVAILABLE`。缺签名公钥或 #2145 能力，显式对应请求写前报 `PEER_UPGRADE_REQUIRED` | 保留旧格式、摘要和拒绝条件 | 同基线支持 v4 的旧端实测新发旧收，保留原格式与身份、期限检查 | 保持旧读，不向未就绪端切换 |
| 新 / 新 | 原能力加 #2145 本机操作 | 原协议，另测确认丢回执 | 原申请和重入路径，另测不同邀请的旧回复 | 默认旧路，#2146 显式启用后验新路、自读及回滚 |

旧端本来就不支持的邀请类型不扩大支持。新读者误启用对旧端或未就绪端按既有设计失败关闭，先切读者回旧路，再停订阅。超时、撤销、资格拒绝均不能触发自动降级。#2148 后旧读者与新授权端将失去旧路，#1773 公开 v3 退役也与继续兑换旧 v3 不能同时成立。两项均不得借本次改造提前执行。若目标仍含受影响旧端，切换前由协调方处理版本范围冲突。

| 只读核对的事项 | 接口与文件交接 |
| --- | --- |
| #2145 → #2146 | #2145 原样继续，分层门改动在其后合入。#2146 等 #2144。`org-read-local-v1` 的 `org-roster-evidence`、`org-roster-seal`、`org-roster-open` 全用，只限本机。#2146 在现有 app 名册读写位置接入，独占 `R/dm_roster.py`、`F:200–217` 和旧 `S:449–456` 路径。mesh 先定窄口，不搬动旧入口。成员仍用 `status` 全表复核，授权证据只提供 `query` 和独立签名公钥表等输入。保留 `R/dm_roster.py:183–268` 的席位、两次读取和本机校验。 |
| #1610 与 #2146 | #1610 负责 Rust 传输。最终方向按 `d-zenoh-rust`。会话打开、端点校验和重建归传输线；本线只改 `endpoints.py:602–604` 候选来源，错开同文件合入。#2146 负责两种 `KeySpace` 键和 Rust 键族登记。启用前核验有界 `put`、#1852 第二步及所选传输真实互通，不能从 PR 状态推断具备能力。 |
| #2147 → #2148 | 目标四台升级并就绪，验两个方向、最大真实名册、缺能力、重建、互查及回滚，独立改默认。在既定首个发布切点处理旧路径及开关。旧路预算消费者先迁，不新设 mesh 开关。 |
| #2222、#2223 | #2296 已在基线给 `N/request/requester/__init__.py:375–381` 增加 `earlierRequest`。保留原等待、同设备替换及身份复核，不由网络代替决定。`N/request/worker.py:574–591,723–758`、`N/authorities/polling.py` 的节奏和退避由 #2223 独占。本线只动装配和签发能力；同文件先接申请线再换凭据访问。 |
| #2281 | 涉及 `N/create/claim.py`、`O/models.py`、`runtime/ports/interface.py`、`replicated_spaces/composition/state/{runtime,sync}.py`。前两步可并行，公共导出与目录说明在其后合。原 UUID 和创建结果未知由存储继续处理，网络不重新初始化空间。 |
| #1773 | 重新加入策略和旧决定取代关系归该线，特别是 `R/__init__.py` 和 Go `membership/operations.go`。先接其已落地的判定，再合并调用点，禁止以旧授权重入或把尚未实现的重入算成本线通过。 |

## 6. 行数预算与验证方法

按物理行估计，含空行、门禁和测试，不含设计文档、其他线、生成物。搬移与等量改名净零。减项是基线里拟替换的完整行段，加项是重写或新增预算，均非实测 diff。各步修正以实际 `git diff --numstat` 为准，保持仓库结构和模块边界，若累计预计净增立即报告。

| 步骤 | 产品新增 / 删除 | 产品净计 | 测试净计 | 门禁净计 | 合计 | 合入前验收 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 1 扩展分层门 | 0 / 0 | 0 | +25 | +60 | +85 | 同一基线正反对照，原扫描不退化 |
| 2 先接替身 | 0 / 0 | 0 | +130 | 0 | +130 | 测试装配接旧端口，原上层完成建组至撤销 |
| 3 组织决定、原日志续做 | 78 / 228 | −150 | +17 | 0 | −133 | 断点恢复、修订冲突、实际断流及 `test_tailnet_no_divergence.py` |
| 4 收窄接口 | 169 / 251 | −82 | +20 | 0 | −62 | 替身与真实实现用同一上层，核对调用、授权方向与错误 |
| 5 收拢路径和端点 | 79 / 93 | −14 | +15 | 0 | +1 | 旧文件、回退、混版、重新加入 |
| 合计 | 326 / 572 | **−246** | **+207** | **+60** | **+21** | 用各步实际差异修正估算 |

- 第 3 步替换 `S:355–435` 81 行，`D:360–401,247–327,102–125` 147 行。78 行新增预算含日志接线、`journal.py:775` 改走端口和原错误转换。保留 `RevokePlan`、`RevokeReceipt` 的类型和检查，共用字段、冻结与显式公开字段选择。日志原位，不向 `T` 堆入实现，不放宽守卫或新增写入豁免。
- 第 4 步替换 `P:37–189` 153 行，`runtime/ports/{__init__.py,interface.py,tailnet/__init__.py}` 各 11 个名字导入和导出共 66 行，`S:201–203,484–487,502–506,521–523,557–573` 32 行。重写含新导出、绑定调用、预览探测和授权准备。诊断平移和测试等量改名按净零估算。
- 第 5 步替换 `N/ipc.py:161–171,185–192,193–201,202–212,263–265,869–881` 55 行，`N/service.py:155–157,210–212,874–896` 29 行，`T:308–312,336–339` 9 行。只移除组织构造器中未读取的 `_unmap_peer`、`_derive_client_key`、`_local_server_public` 及对应接线。保留实际信箱派生、解绑、地址读取、映射、重拨和诊断功能。
- `_connect_join_peers`、`_connect_org_peers` 和 `_pending_self_leave_owners` 只有 `N/service.py:714,727,595` 三处生产调用。把目标解析留给调用点，保留执行函数，将 `test_tailnet_join_callers.py:120,125` 迁到实际调用链。`S:204–208` 可由装配直接委托，未计入减项。保留 `T:314–325` 的启动、期限和错误转换。每步核查 7 文件与 1000 行门，不能靠删检查或预支 #2148 维持数字。

- **门禁。** 扩展 `scripts/ci/check_orgfs_layering.py:63–138` 的现有扫描和完整 base SHA 差集，在 domain 与 `replicated_spaces` 两个根下，按路径和语句或文本逐处记 `tailcat`（大小写不敏感，含注释、路径）及具体网络导入、控制器、槽位、直接 RPC、已知动态属性访问。该规则在现有 `NETWORK` 过滤之前计数，合法网络 op 也不能绕层调用。保留原 Go 扫描和缺源失败。测试扩入 `tests/tooling/architecture/network/test_orgfs_layering.py`，新增同名、删甲加乙、别名导入、动态直接调用均失败，删除和中性端口通过。原检测不做跨函数数据流证明。不得靠改名或移动旧 `dm-roster` 的受检调用压低基数。
- **替身。** 在唯一装配点换成严格的内存 mesh，使用非 Tailcat 形态的地址，不加载生产适配器或借 `FakeMembershipSidecar.membership_request` 翻译旧 op。让两个隔离实例使用原组织服务、真实 OrgFS 及已有内存传输，跑创建、邀请、兑换、目录与 ACL 入席、双向同步、撤销。断言所有调用及实参、旧连接停止和重连被拒。现有 `tests/support/tailnet_membership.py:69,185` 只适合适配器对照，不能用自动补席位证明上层流程。
- **真实验证。** 在隔离 home、网络、端口、缓存和禁服务自装环境，逐项记录版本、方向和结果。覆盖存量文件升级及回退、重启保持原身份、两人争兑、未提交和已提交丢回复、错代次、撤回抢先与兑换抢先、移除各阶段中断、共享根网退出、已有流停止及新流拒绝、其他获准设备持续可用、租约到期、旧链接不得复活、新核验邀请重新加入。替身和真实边车均测子组织已兑撤回后根网连接仍可用。另测回执已提交但丢回复后重试时修订变化或设备已撤销，到期前后及重启后读回执比对原文件字节，预览每一分支前后逐字节比较成员表、操作回执、`issuances/`、`invitations/`，核对目录、ACL 和通知。已兑根网邀请撤回时分开观察撤回回执、精确撤销与断流。让新旧两份测试状态的授权结论相反，私信、名册和公钥交接只认当前来源，首次核验后、交付前撤销不得交付。#2145 的请求 16 KiB、回复 512 KiB、最终行 1 MiB 含换行及外一字节沿该线向量验证。#2146 另验名册摘要、`Route.pin` 与签名表等价、迟到回复、互查重配、误启用失败。未实测均为 UNKNOWN，先失败再通过。每步独立合入，保留上一步的测试。准入和密钥改动须有两次独立复核。

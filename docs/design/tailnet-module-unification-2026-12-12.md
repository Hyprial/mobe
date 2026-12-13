# Tailnet 生命周期归一计划

待评审。读码基线 `22a12f7ed2`。2026-12-12 的裁定把本计划排在个人 Tailnet P0 之前。建议把 daemon 的 Tailnet 实现收在 `src/mobe/core/edge/services/tailnet/`，由组合层向组织和用户注入同一个内部模块，按调用者授予读取、签发、加入或管理能力。Go sidecar 继续持有传输名册与操作回执，OrgFS 在引导完成后决定成员关系。公开入口仍是 `org.*`、`user.device.*`。本次交付为设计，分片须在计划评审后开始。

## 1. 基线调用路径与归属

下表的路径相对 `src/mobe/`。为便于查找，`O/` 代表 `core/domain/cells/kinds/org/network/`，`U/` 代表 `core/domain/cells/kinds/user/device/tailnet/`，`F/` 代表 `core/edge/services/forwarding/`，`A/` 代表 `core/app/application/`。行号按上述提交。范围栏的“个人凭据”表示现有的按网设备凭据功能；当前没有按 user cell 建网的生产调用。

| 路径 | 谁调用，当前做什么 | 使用方与迁移归属 |
| --- | --- | --- |
| `O/ipc.py:116`、`:330`，`O/service.py:242`、`:316`，`O/create/recovery.py:61`，`O/tailnet/__init__.py:44`、`:81` | `org.create` / repair 读取创建意图、空间、owner cell 和设备资料，枚举已有网，按空间 id 执行 `membership-init` 并 announce | 根。空间、意图、种子资料由 org 提供；初始化、回执与 announce 进 `create` |
| `O/create/sub_org.py:62`、`:93`、`:260`、`:377`、`:503`、`:726`、`:774`、`:886`，`core/domain/cells/kinds/org/cell_actor/sub_org.py:413` | 创建、修复、验邀请、状态探测沿父链取得根 id，验证继承的网可用 | 子。父链、权限、目录元数据在 org；`bind` 消费已验证的根 id |
| `O/service.py:374`、`:404`，`core/domain/cells/kinds/org/org_directory/tailnet_invite.py:12`，`O/request/operations/__init__.py:84`、`O/request/issuer.py:170`、`:266`，`O/request/requester/__init__.py:271` | `org.invite`、`org.request` 签发、兑换前检查绑定与有效期，组装和解析组织邀请 | 根、子。org 保留组织授权、信箱、链接及 scope；签发传输邀请走 `invite`，子邀请分别携带子空间与根网 id |
| `F/authority.py:639`，`F/mailbox/adapter.py:123`、`F/mailbox/wire.py:163`、`:480`，`O/request/policy.py:136`、`:321`、`O/request/worker.py:811` | 请求签发路径使用绑定邀请和名册观测；多条 adapter 可以送同一 `invite-create` | 根、子。封装发令与名册解码；保留原 mailbox 的认证与加密边界 |
| `O/ipc.py:392`，`O/join/__init__.py:54`、`:106`，`O/service.py:497`、`:726`，`O/tailnet/__init__.py:197`、`:214`、`:236`，`O/tailnet/budget.py:1` | `org.join` / 请求返回链接后复用 join；消费 token，按原步骤兑换、announce、映射和 redial，等目录及 ACL 副本；部分成功从原收据续做 | 根、子。目标网取链接中的根 id。首次通过子邀请抵达根网仍需 bootstrap，不能把这个 join 按子组织退出的空操作处理 |
| `F/membership/impl/network.py:82`、`:141`、`:208`、`:275` | #631 的 `resolve/attach/detach/revoke` 被 org mixin 与 removal journal 调用 | 根、子、个人占位。分别拆入 `bind/join/leave/revoke`，见第 2 节；原导出移除 |
| `O/lifecycle/leave.py:64`、`:144`、`:171`、`:203`，`O/tailnet/__init__.py:135`、`:154`，`A/netendpoints/forwarding.py:554`、`:867` | 本人确认退出后发布 leave 记录、丢本机副本，排入现有 cadence，排除目标网并重建 Zenoh，再 `tailnet-forget(left=true)` | 根最后一个本机引用触发 `leave(Local)`；子或仍有引用时不动共享连接及名册 |
| `O/service.py:534`、`:599`，`O/tailnet/__init__.py:279`、`:284`，`O/create/sub_org.py:808`，`F/membership/removal.py:58`、`:87`、`:261` | `org.remove` / authority sweep 预览、确认、处理 admitted leave，先写 OrgFS，再按原选择的设备撤销；journal 可续做 | 根用 `revoke`；子只移除该子空间席位。把 `upper`、`member_seat`、设备投影的调用权移回上层 |
| `O/lifecycle/deletion.py:132`、`:222`、`:282`、`:363`、`:472`，`O/lifecycle/authority.py:39`、`:76` | `org.delete` 确认后先提交组织删除标记，再 shutdown；成员观察到删除后可 forget。authority 保留 closed roster 供迟到成员读取 | 根 `destroy`、成员 `leave(Deleted)`；子 `destroy` 只结束子关联。保留活跃子组织检查及确认时的 revision、authority、设备集合 |
| `A/wiring/transport.py:383`，`F/membership/migration.py:60`、`:102`、`:158`、`:230`、`:404`、`:491`，`F/membership/hardening/spaces.py:21`、`F/membership/hardening/authority.py:38`、`F/membership/settings.py:35` | serving 启动、既有格式初始化、兑换恢复与 degraded 重试，区分已退出、继承网与可初始化的本机空间 | 根、子过滤。搬既有回执读写、硬化与重放，保持磁盘路径、格式、时限；准备输入时由上层读取空间 |
| `F/membership/wire.py:32`、`:129`、`:165`、`:237`、`:273`，`kernel/impl/contracts/channels/forwarding.py:48`、`F/supervisor.py:476`，`F/authority.py:518` | supervisor/controller 发帧、关联请求与应答，处理读准入描述和兑现邀请两个入站事件 | 组织传输。Tailnet 命令编码、校验及结果归新模块；通用 sidecar 进程、stdio 与转发端口管理留 forwarding |
| `A/netendpoints/org_admission.py:246`、`:280`、`:824`、`:867` | 固定 authority 读已提交的描述，持有邀请的对端请求兑现。当前 daemon 在 admission handler 内做 OrgFS 写入 | 根、子。写入与 snapshot 的所有者仍是 org；拆开请求/完成的方向见第 3 节 |
| `F/membership/projection.py:10`、`:21`、`:38`、`:47`、`:67`、`:99`，`O/status/view.py:56`、`O/status/__init__.py:95`，`O/service.py:666`、`O/lifecycle/binding.py:123` | `org.network`、preview、转发槽位使用 bounded status、active candidates、authority 及 owner 投影 | 根、子、跨网。所有状态读取由同一只读投影来源提供；保留各调用点的 timeout 和 unavailable 结果 |
| `O/ipc.py:194`、`:781`，`O/device_key/__init__.py:70`、`:82`、`O/device_key/cache.py:23`、`O/device_key/pair.py:52`，`A/onboarding/provisioning.py:68`、`A/netendpoints/forwarding.py:172`，`core/edge/adapters/transport/network/tailcat/keys.py:42`、`:116`、`:224` | 首登及 forwarding 初始化确保本机设备密钥；org 目录发布、请求与服务端绑定使用不同的 master/server/派生公钥 | 根、子、个人共用设备身份。保留设备记录与 genkey 的唯一写者；新模块按 typed key port 取现有值。org 的目录发布与缓存保留各自所有者 |
| `core/domain/cells/kinds/org/cell_actor/sync.py:765`，`core/domain/cells/service_grants/enforcement/enforcer.py:673`，`A/messaging/orgfs_bridge.py:84`、`:325`，`A/netendpoints/endpoints.py:597` | cell 同步、服务授权、OrgFS supplier gate 按 active roster 映射 owner；daemon 状态另有公开视图 | 现有组织及跨网读者。注入只读观测，保留不可用和歧义行为；不能从目录设备行反推传输已准入 |
| `A/netendpoints/forwarding.py:498`、`:554`、`:663`、`:797`、`:909`，`core/edge/adapters/transport/network/routing/session_route_coordinator.py:95` | cadence 按候选调度 redial；普通候选减少与显式 detach 的重建条件不同。通用 route coordinator 管会话路由 | 共用。Tailnet 负责按网剔除候选，Zenoh 执行会话变更；通用 routing 不持有成员判定 |
| `core/edge/adapters/storage/replicated_spaces/membership/admission.py:107`、`core/edge/adapters/storage/replicated_spaces/network/supplier_health.py:84` | 存储写入准入、同步供方健康各自服务复制层 | 组织 / 空间。保留存储准入与同步策略，网络层接收已提交的值，不 import 存储实现 |
| `cli/commands/org/maintenance.py:29`、`F/membership/maintenance.py:85`、`:139` | 离线维护走 prepare/confirmed commit 做 authority repin | 现有运维入口。复用模块私有维护后端，保留离线锁与双阶段确认；普通 cell 的 `bind` 无权换 pin |
| `U/workflow.py:56`、`:103`、`:257`、`:284`，`U/ports.py:66`、`U/guards.py:26`，`U/runtime/__init__.py:12`、`U/runtime/workflow.py:194`、`:246`、`:303`，`U/runtime/journal.py:9`、`U/runtime/slot.py:60` | 凭据 enrol/renew/retire，基于调用方提供的 membership、authority、dial；slot/journal 支持校验和恢复 | 个人凭据，当前不生产个人 roster。Tailnet 专用工作流、staging、guards、runtime、authority 子树整体归新目录；设备 TLS/通用存储仍由身份层持有 |
| `U/authority/http.py:16`、`U/authority/service.py:32`、`U/authority/issuer.py:44`、`U/authority/store.py:20`，`identity/interface.py:471`、`:479`，`core/app/identity_facade/types.py:57` | 凭据 authority 的签发、事务回执、transport API 与 lazy Python 导出 | 个人凭据。已有身份公共名称直接映射到新实现，保留 `contract/tailnet-credentials/` 行为；清掉旧实现路径及内部反向依赖 |

**Go 边界。** 以下路径相对 `sidecar/mobe-tailcat/internal/`。`membership/validation.go:354` 起校验命令；`membership/operations.go:44` 分派本地或权威操作。`:355` 初始化，`:421` 撤销，`:467` 签发，`:489` 兑换，`:516` shutdown，`:555` forget。`membership/store.go:167` 计算 readiness；`membership/runtime.go:471` 服务对端兑换；`serve/org_admission.go:47`、`:142` 接两类 authority 回调。daemon 搬迁不复制 Go 的名册、租约、pin、幂等回执或对端身份校验。既有 `roster-fetch`、`member-announce`、`authority-repin` 都经同一命令后端。个人无租约模式等到 P1 才修改 Go。

复核入口覆盖时，分别搜索单/双引号命令、变量传递的 `membership_request`、`_tailnet_(raw_)?call`，以及 `TailnetCredentialWorkflow|TailnetCredentials|candidates_for_app|ensure_device_key`。按调用者区分发令、只读投影、上层编排和线协议；只搜文件名会漏掉 org-admission、service grants、mailbox 和离线维护。

## 2. 从调用者和副作用推导内部操作

组合层按 home 实例化 `edge/services/tailnet/` 的实现，同一实例服务所有 cell。`core/runtime/ports/` 只声明 Protocol 和跨层不可变值；通过现有 ports 公共面导出。org/user 不 import edge。目标是把一个网的生命周期集中起来，Zenoh、OrgFS、身份和 Go 分别继续持有各自资源。

以下为拟定的类型签名；`Op` 带现有操作 id 和调用方的 deadline，`Binding` 是不可变值，结果携带目标、已执行阶段及当前入口需要的回执字段。

| 签名 | 语义、重放与错误 |
| --- | --- |
| `bind(scope: RootSpace \| SubSpace \| UserCell) -> Binding` | 由可信的已提交元数据得到 `(kind, localScopeId, networkOwnerId, tailnetId, ownsNetwork)`。根的网 id 等于目录空间 id；子的 localScopeId 是自己的空间，网 id 是已解析父链的根空间 id，`ownsNetwork=false`；个人的归属为由 uid 决定的 user cellId。关联的持久依据在 cell/空间元数据，同一输入得同一结果，不建第二张映射表。没有 sidecar I/O、准入、密钥签发或隐式重绑。组织侧继续按原入口拒绝缺失或冲突的父链。个人可表达目标，P0 之前没有生产入口触发个人建网。 |
| `create(target: Binding, seed: AuthoritySeed, op: Op) -> CreateReceipt` | 在有网络所有权的目标上确保本地网存在。沿用原设备身份、初始化回执与稳定操作 id；已初始化不重复建网或重发邀请。子只绑定继承网。资料缺失、冲突、authority 不可达沿原路径返回 `MEMBER_CONFLICT`、`AUTHORITY_UNREACHABLE` 等。 |
| `status(selection: AllLocal \| Binding, deadline) -> MembershipSnapshot` | 转发需要所有网，预览、准入与诊断需要单网。只读，一次观测含来源、ready、角色、revision 和名册。候选、owner 映射以及公开视图均派生自该快照。过滤查询的 `MEMBERSHIP_NOT_INITIALIZED`、无侧车、超时与合法空集合分别处理，不缓存失败为成功。 |
| `invite(target: Binding, grant: InviteGrant, op: Op) -> InviteReceipt` | 仅经授权的签发方可以调用，输入固定 space、有效期与现有设备约束，输出既有邀请。重复提交沿用相同请求的回执、到期时间与绑定，不能为相同 operationId 换设备；保留 `AUTHORITY_REQUIRED`、`OPERATION_CONFLICT`。接受者持有邀请并不拥有签发能力。 |
| `join(target: Binding, entry: RedeemInvite \| ResumeReceipt, op: Op) -> JoinReceipt` | 接受者兑换或恢复同一邀请。`ResumeReceipt` 必须匹配已有阶段，不能再消费邀请。子空间的 bootstrap 对有效根网执行，关联仍指向子空间。上层收到网络阶段回执后才连接 Zenoh、取得 OrgFS。保留 `INVITE_EXPIRED`、`INVITE_CONSUMED`、`AUTHORITY_PIN_MISMATCH` 及原错误数据。 |
| `leave(target: Binding, reason: Local \| Deleted, references, op: Op) -> LeaveReceipt` | 仅改变本机参与状态。`Local` 核对本机其他引用，最后一个拥有网的引用才忘记；`Deleted` 使用原删除依据及 `orgDeleted`。子离开与共享网保留 `tailnetUnchanged`。仅 forget 的“已不存在”视为完成；失败的状态读取不可据此当作已离开。 |
| `revoke(target: Binding, selection: ConfirmedDevices, op: Op) -> RevokeReceipt` | authority 依据已确认的设备集合、原因、expectedRevision 撤销别的设备，本机可以继续在网。子组织移除只处理子空间席位。沿用 `REVISION_CONFLICT`、`REMOVAL_CONFIRMATION_STALE`；同一操作重试不能扩大集合，操作者与 self-leave 的冲突处理遵循原 journal。 |
| `destroy(target: Binding, confirmation: DeleteConfirmation, op: Op) -> DestroyReceipt` | 根由 authority 在已提交 tombstone 后 shutdown，保留 closed roster 供离线成员取终态；成员的本机清理由 `leave(Deleted)` 完成。子只结束自己的关联，禁止对根 shutdown/forget。沿用原 revision/pin/设备集校验、`AUTHORITY_REQUIRED` 和同一 operationId 的回执。个人设备移除分别走 `revoke` 与 `leave`；本计划不赋予任一设备销毁整个账号网络的产品能力。 |

**操作取舍。** `create` 分配一个网，`bind` 只确定哪个 cell 使用哪个网，`join` 使本设备加入，`leave` 结束本机参与，`destroy` 关闭整个网。这五者的作用对象和权限各不相同。另有三个独立调用需求：`status` 服务无写权限的消费者，`invite` 归签发方，`revoke` 归有权撤销他人设备的 authority。组合层给读者只注入 `status`；签发方与管理方按已有权限取得相应能力。操作总数由这些调用路径决定。

| 其他候选 | 处置及依据 |
| --- | --- |
| resolve、attach、redeem、announce | 纯 scope 解析并入 `bind`；兑换/恢复/入网 announce 是同一参与者 `join` 的阶段，分别保留原成功边界。attach 后的 Zenoh 映射和 redial 交还上层。周期 announce 由内部维护使用同一后端。 |
| detach、forget、shutdown | detach 包含跨层排序；上层先处理 OrgFS 和 Zenoh，`leave` 私下以 `left` 或 `orgDeleted` 对应原 forget 原因。向业务层单独提供 forget 会绕过最后引用和删除条件。shutdown 属于 `destroy`；保留 authority 的 closed roster 是该操作的成功结果。 |
| roster-fetch、设备候选、readiness | 刷新使用既有预算和维护时机；`status` 消费观测，投影是纯计算。读视图不得隐式触发兑换、签发或重拨。 |
| 设备密钥轮换、凭据续签 | `core/edge/adapters/transport/network/tailcat/keys.py:116` 的 reissue 针对**整台设备**，同一身份可服务多个网；`U/workflow.py:164` 的 renew 针对指定网的凭据，两者影响范围不同。设备密钥由原身份/transport adapter 重签，模块取新一代的公开资料，旧 pin 仍须检查；凭据 runtime 单独保留原分阶段、校验和回执。二者均不因调用 `bind` 或 `join` 自动执行。 |
| authority repin | 确有独立运维调用，保留受维护锁保护的 `prepare`、`commit(confirmed)` 能力，由同一模块私有实现服务 CLI。在线 cell 不取得该能力。 |

内部参数错误沿调用者现有异常映射返回。`O/ipc.py:312`、sidecar 的命令校验及 `contract/org-network/` 是逐入口错误码与数据的核对依据。未声明码继续由现有入口处理。

## 3. 顺序、回执和等待方向

- **加入。** 上层核对邀请与作用域 → `bind` → `join` 的 Tailcat 阶段 → 按原时限连接/重拨 Zenoh → 加入目录及 ACL。上层在与现有 `on_redeemed` 相同的成功边界记录 token 已消费，后续失败从原收据恢复。把 `before_announce` 的预算和所需种子作为值传入。上层可以等待下层；forwarding reconcile 不回到占用中的 org actor。仍区分 `FORWARDING_RECONCILE_TIMEOUT` 与 `FORWARDING_RECONCILE_FAILED`。
- **退出。** leave 的上层编排先完成 OrgFS 写入和本机副本处置，向既有 forwarding cadence 提交一个串行工作项。工作项先按目标剔除候选、重建 Zenoh，再调用 `leave(Local)` 的 Tailcat 阶段。两步之间不允许 tick 重新绑回端点。根仍被引用或目标为子时，两步均跳过；普通候选减少也不触发强制重建。批量移除、sweep 和删除沿原回执阶段执行，记录上层写入的只有 cell。确认后重新校验已固定的目标，重放不能扩大设备集合。
- **权威端兑换是实际存在的反向等待。** `membership/runtime.go:695` 当前在提交最终名册前等待 `admit`，daemon 的 `A/netendpoints/org_admission.py:867` 可能写 OrgFS。只把回调挪到另一个线程仍会等待上层。建议将协调权交给 authority 侧应用编排：底层核验并持久化原有 claimed 状态后交还该阶段；上层消费已固定的 claim，提交既有 admission 写入，再驱动底层完成或按既有规则释放。底层完成时复验 claim、pin、peer、revision；中断或写入结果未知走原 claim 恢复。在 commit 成功前不能返回已准入或发布 active roster。远端仍只看到原兑换结果和错误。对 `org-admission-read`，由上层在提交/失效时提供已提交的不可变描述；无法证明新鲜度必须沿用读取失败结果。评审须分别确认旧节点互通、重启后首读和私有 daemon–sidecar 帧方案。需要私有协议变化时单独提交契约/golden，与两端同步交付。
- **去除上层回调。** `RemovalJournal` 的 `upper/member_seat/project_devices` 和初始化所需的空间读取移到 cell/app 的明确阶段。网络模块接收不可变输入；它不读 OrgFS，不调用 cell actor，不持锁等 Zenoh、签发者或目录发布。先用故障注入钉住旧 journal 各阶段，再搬所有者。沿用原有 home 路径与磁盘格式，不创建迁移任务、新队列或兼容转发函数。

## 4. 分片与完成条件

每行一个独立 PR，从当时的 dev 读基线。每片的红测是应先在旧实现或引入缺陷的对照上观察到的失败；已有行为正确时，红测针对缺失的新入口或现存绕过路径，不能把既有绿测写成先红。每片均在正常公开调用路径补跑行为对照。

| 分片 | 先写的失败测试与绿验 | 实现与删除 |
| --- | --- | --- |
| 1. bind、观测、create | 表驱动校验根、祖孙、个人 cellId；子网元数据不完整不得初始化；创建中断后相同 id 重放只产生一个网。通过 `org.create`、repair、`org.network` 对比原回执及探测上限 | 建 runtime protocol 与一个 edge 实例，改 create/sub-org 及只读消费者；集中 initialization、projection、设备取钥和启动读旧回执，删除旧 resolve/建网分支。现有凭据格式可读 |
| 2. join 与 authority 引导 | 先验证 authority 的 claim 在没有上层应答时已结束下层工作；中断于 claim 前后、OrgFS 已写而回复丢失、不同 peer 重放、旧节点组合均不得产生额外席位。`org.invite` 与请求签发均经 invite；直接加入、子邀请及 ACL 部分成功恢复均经 join | 移动签发、redeem/announce 和恢复；由上层编排 claim 与 admission。清除普通/信箱对 `invite` 的旁路和 `_attach_tailnet` 回调。需要变更线协议时先验证兼容矩阵；若既有 peer 契约无法保留，回到评审 |
| 3. leave 与 authority 移除 | 记录顺序与调用数：根最后引用必须先丢副本再重建再 forget；子及共享根的网络写入数为零。拆开 journal 后在上层已写、revision 冲突、重启时重放；过时预览被拒，sweep 只撤销选定设备 | 把本机 detach 与 authority revoke 接到两个独立端口；移除 `TailnetLifecycle._detach_tailnet` 和旧 `revoke` 导出。继续用原 cadence，跑 KP-370、KP-372、KP-373/374 的现有边界用例 |
| 4. destroy 与运维 | 活子组织阻止删除；子成功删除时根网可用；根 shutdown 后离线成员可取得 closed roster；原确认绑定过期报冲突。maintenance 的未确认 repin 不能改变 pin | 切换 `lifecycle/deletion`、offline repin、启动/维护剩余发令者，删除直接 RPC 捷径，释放旧 membership 入口 |
| 5. 个人凭据与收口 | 同一身份公共导入能恢复老 slot/journal、拒绝不匹配 pin；普通登录本阶段仍不创建个人网。结构测试逐个检查生产调用方只有一个生命周期写端口；用一个直发命令的负控验证扫描器 | 整体搬 `U/` 的 Tailnet 专用实现，直接更正已发布 Python 导出的目标，删除旧目录、mixin 和无调用的内部别名。通用密钥、路由、OrgFS 以及 Go 实现仍归原所有者。跑身份、架构 inventory 及受影响导入者 |

**焦点用例落点。** 第 1 片从 `tests/daemon/forwarding/membership/surface/test_network_membership.py` 和 `hardening/test_migration_skip.py` 起；第 2 片从同一目录树的 `redemption/test_degraded_redemption.py` 及 `tests/daemon/ipc/contracts/org_join/test_org_join_reconcile_errors.py` 起，并用 Go membershiptest 做 base 对照；第 3 片覆盖 `tests/daemon/org/network/lifecycle/departure/test_leave_orchestration.py` 及 `tests/daemon/forwarding/membership/test_confirmation.py`；第 4 片覆盖 `tests/daemon/org/network/lifecycle/test_org_deletion_safety.py`、`tests/daemon/forwarding/membership/test_maintenance.py`；第 5 片覆盖 `tests/identity/devices/tailnet/runtime/test_replay.py` 与 `tests/daemon/network/tailcat/test_identity_binding.py`。每个搬迁 PR 同步切换全部直接消费者，删除旧导出前检查静态导入、lazy 字符串映射和 native resident 清单。

**结构与合并验收。** 新目录根只放公共入口和实现子目录，私有实现按 lifecycle、sidecar、已有回执、credentials 分包；credentials 的 authority/runtime 沿用小目录。runtime/ports 根通过新子包挂载类型，不在已满目录添加第八个直接文件。每个代码目录最多 7 个直接文件，每个代码文件最多 1000 行；不要把 org service、移除 journal、Go manager 拼成单个文件。机械移动使用仓库 LibCST manifest，更新 resident inventory、生成物输入以及 `scripts/ci/module_boundaries_rules.py:90` 对旧面的登记。按完整 base SHA 运行结构、边界、`actor_turn_waits.py ast` 和 `ledger`、contract impact、聚焦用例及受影响的架构测试；边界基线仅按生成器剪除旧行。实现 PR 正文逐项写 Architecture（模块与公共面、边界账本、生成物、契约影响、actor turn 等待），gate、actor-turn-waits、architecture-review 全通过后才可合入。

**契约验收。** 归一前后比较 daemon MethodSpec、OpenAPI、生成客户端、CLI JSON，以及现有磁盘回执重放；没有公开 `tailnet.*` 方法，无公开契约变化预期。私有 sidecar 若有变动，明确列出影响、配对 golden 及测试，不能按“纯搬迁”放行。真实环境验证按 `contract/e2e/` 的 E2E-034 在隔离环境核对 N1b、N2；该验证和每片的红绿记录均为后续实施项。

## 5. 个人 Tailnet 如何接入

归一合入后再启动原设计第 8 节。个人提供 scope、已提交的设备投影与授权材料，使用与组织相同的端口。P-1 至 P-4 裁定继续有效。

| 片 | 在新模块上的工作 |
| --- | --- |
| P0 | 用两台隔离 daemon 建立未互通、KP-365、担保证明被拒的基线，核对目录设备签名公钥来源。 |
| P1 | 为同一 Go 后端实现个人模式：每台设备本机 authority，无租约；用 golden、membershiptest 与 base 对照。 |
| P2 | user cell 产生担保、撤销保留集与可信设备投影。编码和冲突规则在 user cell；网络层只接收投影。 |
| P3 | 登录提交、relogin 和 serving 恢复后 `bind(UserCell)`、`create`，用统一 join 路径接入候选。重复触发不得再建网。 |
| P4 | 任一有权设备经按 uid 分键的信箱处理请求，提供 `invite` 签发数据及 `join` 兑换数据，扩展 `user.device.list`。此片前报负责人协调 BetterAuth。 |
| P5 | `user.device.remove` 正式声明预览/确认，先提交撤销文档，再更新 Zenoh 并执行 `revoke`；被移除者走 `leave(Local)`。 |
| P6 | 组织验证并逐代确认担保设备行，将批准的设备送入同一网络实现。按原第 8.7 节六项条件关闭 KP-365，届时撤掉 N1a 的已知失败豁免。 |
| P7 | 同步个人功能带来的公开字段、方法与文档。此片前报负责人安排 staging N3、N4，记录真实结果。 |

评审入口：[组织网络成员设计及个人 P0–P7](org-network-membership-2026-12-11.md) · [模块依赖规则](module-structure-target-2026-12-03.md) · [已知问题及关闭条件](../reference/known-problems.md)。

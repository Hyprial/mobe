# Tailnet 生命周期归一设计（现行离开、撤销与销毁端口）

基线：`6e808e37236bf0cfc89b639abfad3c70cd61ebb6`（N10 v8 激活 `#846`、N11 旧路径退场 `#851`、N12 验收 `#852` 之后；分片 1–2 已合入 `dev`）。按 2026-12-12 裁定，daemon 对根组织、子组织与个人只使用同一个内部 Tailnet 模块（`src/mobe/core/runtime/ports/tailnet/` 声明窄 Protocol 与不可变值，`src/mobe/core/edge/services/tailnet/` 持有单一每 home 实例，由组合层按最小权限注入）。Go sidecar 继续持有传输名册、租约、pin、幂等回执与 v8 邀请决定；OrgFS 在引导完成后继续保有成员关系权威。公开 CLI 与 daemon request 契约（`org.*`、`user.device.*`、`mobe org repin/pin-authority/migration-status`、`mobe doctor`）保持不变，不新增 `tailnet.*` 公开方法。

本设计 PR 打开后即可立即按**快速策略加安全底线**启动剩余分片（分片 3–5）实施：聚焦测试、静态门、PR 卫生、构建与 actor turn 安全为合入门；计划评审、全量 pytest 分片、architecture-review 与 E2E 不作为启动或快速合入本批分片的前置条件。

## 1. 基线现状与待迁调用清单

下表路径相对 `src/mobe/`，行号全部核对自 `6e808e37236bf0cfc89b639abfad3c70cd61ebb6`。缩写：`P/` = `core/runtime/ports/tailnet/`，`T/` = `core/edge/services/tailnet/`，`O/` = `core/domain/cells/kinds/org/network/`，`U/` = `core/domain/cells/kinds/user/device/tailnet/`，`F/` = `core/edge/services/forwarding/`，`A/` = `core/app/application/`。

### 1.1 已落地且须保留的现行模块与调用方（分片 1–2 + v8）

| 路径 | 现行职责 | 切流约束 |
| --- | --- | --- |
| `P/types.py:45-387`、`P/ports.py:30-132`、`P/__init__.py:1-75` | 已声明 `Binding`、`Scope`（`RootSpace \| SubSpace \| UserCell`）、`Op`、`TailnetError`、`AuthoritySeed`、`CreateReceipt`、`StatusSelection`、`MembershipSnapshot`、`InviteGrant`、`InviteReceipt`、`JoinEntry`、`JoinReceipt`，以及 `TailnetDeviceKeyPort`、`TailnetBindPort`、`TailnetStatusPort`、`TailnetCreatePort`、`TailnetInvitePort`、`TailnetJoinPort`、`TailnetPort` | 剩余离开、撤销、销毁端口直接复构建在这些精确类型与窄 Protocol 之上；`core/runtime/ports/` 根已有 7 个直接文件，新增类型放 `P/` 内（当前 3 个直接文件） |
| `T/__init__.py:8-60`、`T/lifecycle/{bind.py:20,create.py,invite.py:112,join.py:413,projection.py,service.py:113-418}`、`T/receipts/{initialization.py,startup.py}`、`T/sidecar/{rpc.py:44,keys.py}` | 单一 `TailnetService` 已实现 `bind`、`status`/`candidates`/`owner_for_key`/`readiness`、`create`、`invite`、`join`/`announce_join`/`retry_degraded_redemption`、v8 `invitation_decisions`/`withdraw_invitation`/`revoke_withdrawn_device`，以及启动旧回执规划与重放 | `T/lifecycle/` 已有 **7 个直接文件**（达到硬限）；新增离开/撤销/销毁实现必须放在 `T/lifecycle/departure/` 子包，不得在 `T/lifecycle/` 根再加文件 |
| `core/app/composition/tailnet/startup.py:20-81`、`A/__init__.py:419`、`A/netendpoints/forwarding.py:338-400`、`:616-655`、`A/wiring/transport.py:381-383` | 每 home 构造一次 `TailnetService` 挂在 `app._tailnet_service`，并在传输启动前由 app 准备 `PreparedSpaceImport` 调用 `plan_startup_imports`/`replay_startup_receipts`；`org-maintenance` cadence 驱动 `retry_degraded_redemption` | 保持单实例注入与“上层准备不可变输入、下层不读 OrgFS”的方向 |
| `O/service.py:251`、`:372`、`:383`、`:476`、`:681`、`:737`，`O/create/recovery.py:61`，`O/create/sub_org.py:94`、`:776`、`:910`，`O/join/__init__.py:54`、`:106`，`O/request/issuer.py:188`、`O/request/worker.py:828`，`O/status/{__init__.py:95,view.py:56}` | `org.create`、`org.repair`、`org.invite`、`org.request` 签发、`org.join`、只读网络视图与 `directory_peers` 均已走 `TailnetPort` | 保留 `org.join` 在 `redeem` 与 `announce_join` 之间提交 token 消费检查点、预算扣减与子组织首次 bootstrap 不折为空操作的语义 |
| `core/domain/cells/kinds/org/cell_actor/sync.py:759-767`、`core/domain/cells/service_grants/enforcement/{enforcer.py:674,wiring.py:76}`、`A/messaging/orgfs_bridge.py:328`、`A/netendpoints/endpoints.py:597`、`O/ipc.py:140-150`、`:523-528`、`:801-811`、`F/slots/reconcile.py:161` | cell 同步、service grants、OrgFS supplier gate、daemon 状态投影、`org.network(peerKey)` 与槽位候选读取均消费 `TailnetStatusPort` 只读视图 | 保持最小权限（仅注入只读状态/绑定），保留 timeout/unavailable/歧义语义；不从目录设备行反推传输已准入 |
| `A/netendpoints/reconciliation/__init__.py:120-209`、`A/netendpoints/org_admission.py:246-307` | v8 有界邀请对账器拉取 `invite-decisions` 分页并仅在权威本机写 OrgFS 目录 `rw` / ACL `ro` 或执行 `invite-withdraw` + `revoke_withdrawn_device`；`serve_org_admission`/`refresh_org_admission` 服务已提交描述读取 | 保持“描述读取与成员准入分离”及“零 actor mailbox 调用、零下层等上层” |
| `core/edge/adapters/transport/network/tailcat/keys.py:42`、`:116`，`core/edge/adapters/transport/network/routing/session_route_coordinator.py:95`，`core/edge/adapters/storage/replicated_spaces/{membership/admission.py:119,network/supplier_health.py:105}` | 设备密钥生成/重签（整台设备范围）、通用会话路由、复制存储准入与供方健康 | 原所有者不变；Tailnet 模块只经 `TailnetDeviceKeyPort` 读取现有密钥，不 import 存储或路由实现 |

### 1.2 待迁离开、撤销、销毁、维护与个人凭据路径

| 路径 | 现行行为与调用链 | 归属与退场目标 |
| --- | --- | --- |
| `O/ipc.py:443-466`、`core/domain/cells/kinds/org/cell_actor/actor.py:364-392`、`O/service.py:531-548`、`O/lifecycle/leave.py:64-290`、`O/tailnet/__init__.py:166-261` | `org.leave` 三段执行：`leave_prepare`（actor turn 内校验权限/已删 org/本机 authority pin/共享引用并写 `state/org/member-leave/<sha256>.json`）→ `leave_settle`（**turn 外**：写并 flush 自发 leave 请求、丢本机副本、记 `leftOrgs`、排入 `forwarding-reconcile` cadence 执行 Zenoh 剔除重建与 `tailnet-forget{left:true}`）→ `leave_complete`（turn 内置 `complete` 并清独占 redemption）。`leave.py:83` 仍走 `_tailnet_call("membership-status")` | **分片 3**：Tailcat 侧 `tailnet-forget`、authority pin 查询与独占本地回执清理迁入 `TailnetLeavePort`；`O/tailnet/__init__.py:219` `_detach_tailnet` 移除，改由上层在 `_run_forwarding_detach` 内顺序执行 `_detach_zenoh_tailnet` → `tailnet.leave(...)` |
| `F/membership/impl/network.py:56-196`、`F/membership/__init__.py:5-27`、`F/membership/removal.py:433-453`、`F/supervisor.py:30`、`:260`、`A/netendpoints/forwarding.py:559-614`、`:855-936` | 过渡 `detach`（`impl/network.py:85`）把 Zenoh rebuild 与 `tailnet-forget` 混在 `forwarding/membership`；过渡 `revoke`（`:152`）直发 `member-revoke`；`ForwardingOrgLeaveMixin`（`removal.py:433`）挂在 `ForwardingSidecarSupervisor` 提供 `org_leave_authority_pin`/`org_leave_clear_redemption`；`forwarding.py:565,855-936` 持有 `_detach_zenoh_tailnet` 与 `_run_forwarding_detach` 串行动作队列 | **分片 3**：移除 `detach`/`revoke`、`DetachReceipt`/`RevokeReceipt` 与 `ForwardingOrgLeaveMixin`；保留 `forwarding.py` 的 `_detach_zenoh_tailnet` 与 `_run_forwarding_detach` 串行 cadence 机制。注：`impl/network.py:56` `attach` 受 `actor-turn-waits-baseline.json:126-132` 约束，见第 4.4 节 |
| `O/ipc.py:468-487`、`:774-799`，`core/domain/cells/kinds/org/cell_actor/actor.py:394-460`，`O/service.py:549-586`、`:614-679`，`O/tailnet/__init__.py:363-485`，`O/create/sub_org.py:810-885`，`F/membership/removal.py:45-430`，`A/netendpoints/forwarding.py:490-508`、`:543-558` | `org.remove` 与 `org-maintenance` 触发的 `process_leave_requests` sweep：根组织调用 `RemovalJournal.remove(...)`（`removal.py:59`），在 `edge` 内反向回调上层 `upper`/`can_replay_upper`/`member_seat`/`project_devices`，并在 `revision-conflict` 时发 `roster-fetch`（`:150`）、`membership-status`（`:151`）与重确认；子组织走 `sub_org_removal`（`sub_org.py:810`）仅移除子空间席位。`actor.py:432` `_remove_revoked_roster_devices` 按 `targetIdentityDigests` 裁剪 owner cell 设备投影 | **分片 3**：拆掉 `RemovalJournal` 全部 4 个上层回调，将确认/修订/设备身份摘要日志、`member-revoke`、`roster-fetch` 刷新、`pending_self_leaves` 与 `forget_removals` 迁入 `TailnetRevokePort`（`T/lifecycle/departure/{revoke,journal}.py`）；OrgFS 写入、席位快照与 owner cell 设备投影留在 `org/network` 与 `OrgCellActor`。删除 `F/membership/removal.py` |
| `O/ipc.py:489-509`、`core/domain/cells/kinds/org/cell_actor/actor.py:461-477`、`O/service.py:588-593`、`O/lifecycle/deletion.py:132-552`、`O/lifecycle/sub_orgs.py:36-139` | `org.delete` 确认后先校验无活跃子组织（`sub_orgs.py:86`）及 revision/authority/deviceIds 绑定，先写 OrgFS `deleted` tombstone，再对根网直调 `_tailnet_call("tailnet-shutdown")`（`deletion.py:400`）并 `RemovalJournal.forget_tailnet`（`:424`）；子组织仅 `revoke_sub_org_members`（`sub_orgs.py:113`）与 `clear_sub_org_removals`（`:131`），报告 `tailnetPhase="inherited"`、`tailnetClosed=false`。已删组织离开（`depart_deleted_org:472`）对根网直调 `_tailnet_call("tailnet-forget", {orgDeleted: true})`（`:226`），authority 仍开网时以 `LAST_AUTHORITY_REFUSED` 拒绝 | **分片 3** 先切 `O/lifecycle/deletion.py:370,424` 的待定撤销日志清理至 `TailnetRevokePort.forget_removals(...)`（使 `F/membership/removal.py` 无任何残留生产调用方）；**分片 4** 切根网 `tailnet-shutdown` 至 `TailnetDestroyPort.destroy(...)`、已删组织遗忘至 `TailnetLeavePort.leave(..., reason="deleted", ...)` 及状态探测至 `TailnetStatusPort.status(...)` |
| `O/lifecycle/authority.py:39`、`:76`，`O/lifecycle/binding.py:123`，`O/request/policy.py:136`、`:318-321`，`O/tailnet/__init__.py:72-95`，`O/ipc.py:125-136`、`:282`，`A/netendpoints/org_admission.py:292`，`F/authority.py:612-639`，`F/mailbox/{adapter.py:96-123,wire.py:153,452-480,__init__.py:13}` | 残留 `_tailnet_call` / `_tailnet_raw_call` 读 `membership-status`、`org_admission.py:292` 直调 `supervisor.membership_request("org-admission-fetch", ...)`，以及 4 处已无调用方的 `create_bound_invite`/`validate_bound_invite_params` 包装 | **分片 4**：状态读者统一切到 `TailnetStatusPort`；`org-admission-fetch` 经 `TailnetService` 窄方法发令；删去 `O/tailnet/__init__.py` 的 `_tailnet_raw_call`/`_tailnet_call`、`O/ipc.py:125-136,282` 的原始 `membership_request` 注入与 4 处废弃 `create_bound_invite` 包装 |
| `F/membership/wire.py:30-35`、`:109-205`、`F/supervisor.py:470-479`、`F/authority.py:369`、`:518`、`kernel/impl/contracts/channels/forwarding.py:48-61` | 通用 stdio v8 帧收发、请求关联、`org-admission-read` 描述应答与操作预算表 | 通用 sidecar 进程监督、stdio 帧关联与端口转发留在 `forwarding`；业务发令与语义校验统一经 `T/sidecar/rpc.py` |
| `cli/commands/org/maintenance.py:23-40`、`F/membership/maintenance.py:30-168`、`cli/commands/org/authority.py:13-83`、`F/membership/hardening/offline.py:32-130`、`F/membership/settings.py:17-72`、`F/membership/hardening/{authority,left_orgs,rows,spaces,store}.py`、`core/app/configuration/impl/forwarding_config.py:105`、`A/wiring/transport.py:373`、`core/edge/api/facade/types.py:95-96`、`daemon/interface.py:120-121`、`cli/commands/doctor/checks/redemption.py:19-24` | 离线 `mobe org repin`（`TailnetMaintenance`：双阶段 `prepare`/`commit`、daemon 停止围栏、`authority-repin`、备份校验与设置覆写）、`mobe org pin-authority`/`migration-status`（`OfflineMembership`）、以及 `settings.py` / `hardening/*` 共享工具（`read_left_orgs` 被 5 个模块直接导入） | **分片 4**：`settings.py` 与 `hardening/*` 工具收拢到 `T/` 私有子包并消除跨模块 `public-face-bypass`；离线 repin / pin-authority 核心引擎迁入 `T/maintenance/`，在线 `TailnetPort` 不暴露换 pin 能力。`TailnetMaintenance` 与 `OfflineMembership` 的门禁边界约束见第 4.4 节 |
| `U/{workflow.py:30,56; ports.py:12-83; guards.py:22-161; staging.py}`、`U/runtime/{__init__.py:12; workflow.py:25; journal.py:9; slot.py:60; ports.py; schema.py}`、`U/authority/{http.py:16; service.py:32; issuer.py:44; store.py:20; profile.py}`、`core/domain/cells/kinds/user/device/__init__.py:62-70`、`core/app/identity_facade/types.py:57-66`、`identity/interface.py:470-479` | 既有按网设备凭据工作流、staging、slot/journal 恢复与本地 authority HTTP/issuer/store；当前尚无按 user cell 建网的生产触发 | **分片 5**：整体迁入 `T/credentials/`（保留 `authority/` 与 `runtime/` 小子包及 `contract/tailnet-credentials/` 磁盘路径与行为），`identity/interface.py:470-479` 与 `identity_facade/types.py:57-66` 改指 `mobe.core.edge.services.tailnet` 公共面，删除 `U/`；11 条对 `user/device` 兄弟模块的内部导入改经公共面（见第 4.4 节） |

**Go sidecar v8 边界（`sidecar/mobe-tailcat/internal/`，基线 `6e808e37236bf0cfc89b639abfad3c70cd61ebb6`）：**
- `membership/validation.go:158-468`、`:558-638`：v8 请求与结果校验（`verifyRedemption:369`、`validInvitationRecords:342`、`validDecisionReceipt:407`、`IsOp:558`、`Parse:565`）。
- `membership/operations.go:47`（`Execute` 分派 `invite-create:54`、`invite-decisions:62`、`invite-withdraw:66`）、`:291`（`localLocked` 处理 `membership-init:380`、`roster-fetch:408`、`member-announce:413`、`member-revoke:446`、`invite-redeem:492`、`authority-repin:494`、`tailnet-shutdown:519`、`tailnet-forget:558`）；`DecisionStore` 持有 `Decisions:704`、`admissionLocked:753`、`redeem:780`、`consumeLocked:827`、`Create:886`、`Withdraw:917`。
- `membership/store.go:193`（`readinessLocked`）、`:203`（`statusLocked`）、`:271`（`InvitationRecords.Decisions`）。
- `membership/runtime.go:58`（`ServeControl`）、`:125`（`fetchAdmissionDescription`）、`:149`（`serveAdmissionDescription`）、`:186`（`ExchangeRedemption`）、`:200`（`DecisionStore.ServeRedemption`：authority 本机认证兑换与持有性证明，**不回调 daemon 写 OrgFS**）。
- `serve/org_admission.go:27`、`:60`：`admissionDescriptionBroker` 仅服务已授权的 `org-admission-read` / `org-admission-description` 描述读取，与准入写入完全分离。
- 原 `F/membership/migration.py`、`serve/org_member_admit_test.go`、`org-member-admit` / `org-member-admitted` 与旧 `claimed` 状态已在 N11（`#851`）退役。分片 3–5 **不修改 Go sidecar**；个人无租约模式留待个人 P1 再改 Go。

复核剩余绕过路径时，统一搜索 `membership_request`、`_tailnet_(raw_)?call`、`RemovalJournal`、`ForwardingOrgLeaveMixin`、`TailnetMaintenance`、`OfflineMembership`、`forwarding\.membership`、`user\.device\.tailnet` 及具体命令字面量（`tailnet-forget`、`tailnet-shutdown`、`member-revoke`、`authority-repin`、`org-admission-fetch`、`roster-fetch`、`invite-create`）。

## 2. 窄类型操作、子包布局与三类 Scope 路由

### 2.1 目录与结构限额布局

仓库硬限为**每含代码目录最多 7 个直接文件、每代码文件最多 1000 行**。基于现行树直接文件数，布局定为：

| 目录 | 现行直接文件数 | 变更后布局 |
| --- | --- | --- |
| `core/runtime/ports/` | 7（已满） | 不新增直接文件；仅在 `__init__.py` 与 `interface.py` 追加 re-export |
| `core/runtime/ports/tailnet/` | 3（`__init__.py`、`ports.py`、`types.py`） | 新增 `departure.py`（共 **4** 个直接文件），放离开/撤销/销毁不可变类型与 3 个窄 Protocol，再由 `__init__.py` 统一导出 |
| `core/edge/services/tailnet/` | 1（`__init__.py`） | 根仅留公共入口 `__init__.py` 与子包 `lifecycle/`、`receipts/`、`sidecar/`、新增 `maintenance/`、`credentials/` |
| `core/edge/services/tailnet/lifecycle/` | **7（已满）** | 不增直接文件；新增子包 **`lifecycle/departure/`**（`__init__.py`、`leave.py`、`revoke.py`、`destroy.py`、`journal.py`，共 **5** 个直接文件），由 `lifecycle/service.py` 委托实现 |
| `core/edge/services/tailnet/maintenance/` | 新建 | `settings.py`、`left_orgs.py`、`store.py`、`repin.py`、`offline.py`、`__init__.py`（共 **6** 个直接文件；不暴露于在线 `TailnetPort`） |
| `core/edge/services/tailnet/credentials/` | 新建 | 整体承接 `U/` 现有 3 个小子包（根 5 文件、`runtime/` 6 文件、`authority/` 6 文件，均 ≤ 7） |

### 2.2 现行与新增窄 Protocol 及精确签名

全部操作复用现有 `Scope = RootSpace | SubSpace | UserCell`、`Binding(kind, local_scope_id, network_owner_id, tailnet_id, owns_network)`、`Op(operation_id, deadline)` 与 `TailnetError`。已落地的 `TailnetDeviceKeyPort`、`TailnetBindPort`、`TailnetStatusPort`、`TailnetCreatePort`、`TailnetInvitePort`、`TailnetJoinPort` 保持签名不变；在 `core/runtime/ports/tailnet/departure.py` 新增以下三个窄 Protocol 并合入 `TailnetPort`（另为 `org-admission-fetch` 提供窄只读方法 `fetch_admission_description(target: Binding, space_id: str, deadline: float | None = None) -> Mapping[str, Any]`，或归入 `TailnetAdmissionPort` 仅注入 `org_admission.py`）：

| Protocol 与方法签名 | 不可变输入 / 结果类型 | 语义、重放与错误约束 |
| --- | --- | --- |
| **`TailnetLeavePort`**<br>`leave(target: Binding, reason: LeaveReason, references: LocalReferences, op: Op, *, clear_local_state: bool = True) -> LeaveReceipt`<br>`authority_pin(target: Binding) -> str \| None`<br>`clear_local_redemption(target: Binding, references: LocalReferences) -> bool` | `LeaveReason = Literal["local", "deleted"]`<br>`LocalReferences(other_tailnet_ids: tuple[str, ...] = ())`<br>`LeaveReceipt(target: Binding, operation_id: str, reason: LeaveReason, tailnet_unchanged: bool, tailnet_forgotten: bool, absent: bool = False, cleared_local_state: bool = False, result: Mapping[str, Any] \| None = None)` | 仅执行本机 Tailcat 离开阶段（**绝不反向调用 OrgFS 或 Zenoh**）。`target.owns_network is False`（子组织）或 `target.tailnet_id in references.other_tailnet_ids`（仍有其他本机引用）时，零 sidecar RPC 直接返回 `LeaveReceipt(tailnet_unchanged=True, tailnet_forgotten=False)`。仅当独占持有最后本机引用时发送 `tailnet-forget`：`reason="local"` 传 `{"operationId": op.operation_id, "tailnetId": target.tailnet_id, "left": True}`；`reason="deleted"` 传 `{"operationId": op.operation_id, "tailnetId": target.tailnet_id, "orgDeleted": True}`。仅 sidecar 明确回答 `MEMBERSHIP_NOT_INITIALIZED`（已不存在）时视作 `tailnet_forgotten=True, absent=True`；上游状态读取失败绝不据此视作已离开。独占成功后按 `clear_local_state` 清理本机 migration receipt 与 `redemption-degraded.json`。保留原错误码（含 `LAST_AUTHORITY_REFUSED` 由上层在准备阶段判定）。 |
| **`TailnetRevokePort`**<br>`revoke_devices(target: Binding, selection: ConfirmedDevices, op: Op) -> RevokeReceipt`<br>`prepare_revoke(target: Binding, request: RevokeRequest, *, confirmed: bool, operation_id: str \| None, device_ids: tuple[str, ...] \| None, seat_snapshot: Mapping[str, Mapping[str, Any]] \| None, local_device: str, operator: str) -> RevokePlan`<br>`commit_revoke(target: Binding, operation_id: str, *, upper_receipt: Literal["committed", "preserved"], local_device: str, operator: str, deadline: float \| None = None) -> RevokeReceipt`<br>`mark_revoke_projected(target: Binding, operation_id: str, *, seat_snapshot: Mapping[str, Mapping[str, Any]], local_device: str, operator: str) -> RevokeReceipt`<br>`pending_self_leaves(target: Binding) -> tuple[str, ...]`<br>`forget_removals(target: Binding) -> int` | `ConfirmedDevices(device_ids: tuple[str, ...], expected_revision: int, authority_device_id: str, target_identity_digests: Mapping[str, str], target_key_digests: tuple[str, ...], reason: str = "operator-removal", confirmed: bool = True)`<br>`RevokeRequest(owner: str, only_device: str \| None = None, selected_device_ids: tuple[str, ...] \| None = None, reason: str = "operator-removal", document_confirmed: bool = False)`<br>`RevokePlan` / `RevokeReceipt`（不可变，携带 `target`、`operation_id`、`owner`、`phase`、`confirmed`、`device_ids`、`expected_revision`、`authority_device_id`、`role`、`reason`、`tailnet_unchanged`、`target_identity_digests`、`target_key_digests`、`selected_device_ids`、`remaining_device_ids`、`membership_action`、`revision_refresh`、`revision_audit`、`result`、`pending_projection`、`needs_upper_write`） | **彻底消除 `edge` 对上层的 4 个回调**（`upper`/`can_replay_upper`/`member_seat`/`project_devices`）。`target.owns_network is False`（子组织）一律零 RPC 返回 `tailnet_unchanged=True`。根网直接撤销（如 `reconciliation` 的 `invite-withdrawn`）或日志执行阶段调用 `member-revoke`；`prepare_revoke` / `commit_revoke` / `mark_revoke_projected` 沿用原路径 `<home>/tailnet/removals/<sha256>.json` 与 `.lock`、全部阶段（`pending-confirmation`、`pending-authority`、`orgfs-pending`、`tailnet-pending`、`revision-conflict`、`revision-confirmation`、`complete`）、`LAST_AUTHORITY_REFUSED`、`SELF_REVOKE_REFUSED`、`DEVICE_NOT_FOUND`、`REMOVAL_CONFIRMATION_STALE`、`REVISION_CONFLICT`、`MEMBER_CONFLICT`（替换 incarnation 检测）、`document_confirmed=True` 自退 sweep 语义及 `revisionConflictProof="authority-rejected-before-commit"`。同一 `operationId` 重放绝不扩大目标设备集。 |
| **`TailnetDestroyPort`**<br>`destroy(target: Binding, confirmation: DeleteConfirmation \| None, op: Op) -> DestroyReceipt` | `DeleteConfirmation(expected_revision: int, authority_device_id: str, device_ids: tuple[str, ...], reason: str = "org-delete", confirmed: bool = True)`<br>`DestroyReceipt(target: Binding, operation_id: str, tailnet_phase: Literal["shutdown", "inherited", "absent"], tailnet_closed: bool, tailnet_forgotten: bool = False, result: Mapping[str, Any] \| None = None)` | 根网（`kind == "root" and owns_network`）：`confirmation is None`（网络隔离或本地无表）返回 `tailnet_phase="absent", tailnet_closed=False`；有确认时发送 `tailnet-shutdown`（`{operationId, tailnetId, expectedRevision, confirmed: True, reason}`），authority 保留 closed roster 供迟到/离线成员读取（`tailnet_closed=True, tailnet_forgotten=False`），传播 `REVISION_CONFLICT` / `AUTHORITY_REQUIRED`。子网（`owns_network is False`）：拒绝 shutdown/forget，零 RPC 返回 `tailnet_phase="inherited", tailnet_closed=False`。个人（`kind == "personal"`）：本设计不授予任一设备销毁整个账号网络的能力，统一失败关闭。 |

**权限最小化注入：**
- 只读消费者（`service_grants`、`orgfs_bridge`、`cell_actor/sync`、`endpoints`、`org.network` 投影）仅注入 `TailnetStatusPort`（及必要的 `TailnetBindPort`）。
- 邀请对账器（`reconciliation/__init__.py`）仅依赖 `TailnetBindPort`、`TailnetStatusPort`、`TailnetInvitePort`、`TailnetRevokePort`（可用 `revoke_devices` 替代或统一 `revoke_withdrawn_device`）。
- 组织管理入口（`OrgNetworkService`）注入组合后的 `TailnetPort`。
- 离线维护（`mobe org repin`、`mobe org pin-authority`、`mobe org migration-status`）只访问独立维护入口，在线 cell 永不取得 `authority-repin` 能力。

### 2.3 根组织、子组织与个人如何经同一模块路由

| 操作 | 根组织（`RootSpace(space_id)`） | 子/孙组织（`SubSpace(space_id, root_space_id)`） | 个人（`UserCell(uid)`） |
| --- | --- | --- | --- |
| `bind` | `kind="root"`, `tailnet_id=space_id`, `owns_network=True` | `kind="sub"`, `local_scope_id=space_id`, `tailnet_id=root_space_id`, `owns_network=False` | `kind="personal"`, `tailnet_id=subject_cell_id("user", "u.<uid>")`, `owns_network=True` |
| `status` | 查 `tailnet_id` 或 `AllLocal()` | 查继承的 `root_space_id` | 查个人 `cell_id` 或 `AllLocal()`（P0–P3 前无表） |
| `create` | 独占建网（`membership-init` + announce） | 仅绑定继承网，不建新网 | 复用同一 `create`（生产触发留待 P3） |
| `invite` / `join` | `tailnetId=space_id`, `spaceId=space_id` | `tailnetId=root_space_id`, `spaceId=space_id`（首次到达仍 bootstrap 根网） | 复用同一 `invite`/`join`（生产触发留待 P3–P4） |
| `leave` | 仅当 `other_tailnet_ids` 不含 `tailnet_id` 时先 Zenoh 重建再 `tailnet-forget(left)`；已删组织走 `leave(Deleted)` | `owns_network=False` → 零侧车写入，`tailnet_unchanged=True`；绝不遗忘继承根网 | 复用同一 `leave(Local)` 结束本设备参与（产品入口留待 P5） |
| `revoke` | authority 按已确认 `ConfirmedDevices` / 日志执行 `member-revoke` | `owns_network=False` → 零侧车写入，`tailnet_unchanged=True`；仅移子空间 OrgFS 席位 | 复用同一 `revoke` 撤销目标设备（产品入口留待 P5） |
| `destroy` | authority 在已提交 OrgFS tombstone 后执行 `tailnet-shutdown`，保留 closed roster | `owns_network=False` → 零侧车写入，`tailnetPhase="inherited"`；绝不 shutdown 根网 | 不开放整网销毁（单设备无权销毁账号网络） |
| `credentials` | `T/credentials/` 按 `tailnet_id` 提供既有凭据工作流与 runtime | 同左（按生效 `tailnet_id`） | 保留既有按网凭据行为与 `mobe.identity` 导出，不在本阶段新增个人自动建网 |

## 3. v8 方向纪律、阶段顺序与 Cadence 约束

### 3.1 现行 v8 激活模型（替代旧 `claimed` / 同步回调方案）

旧版同步准入回调（`org-member-admit` / `org-member-admitted`）与 `claimed` 协议已随 N10/N11/N12 彻底废弃，现行已验收的 v8 模型（见 [migration-sidecar-protocol-v8.md](../guides/migration-sidecar-protocol-v8.md) 与 [tailnet-v8-acceptance-2026-12-13.md](../evidence/tailnet-v8-acceptance-2026-12-13.md)）严格满足以下边界：

1. **Authority 本地认证兑换：** `DecisionStore.ServeRedemption` 在 Go sidecar 内完成每条连接的持有性证明（PoP）与 `boundOwner`/`boundSubject`/`boundClientPublic` 校验，原子写入单一持久消费记录（固定 `generation` 与同 `operationId` 回执）并提交名册；**绝不向 daemon 发起同步准入回调**。
2. **有界对账器：** `A/netendpoints/reconciliation/__init__.py:120-209` 在 `org-maintenance` cadence 上按每 authority 每次一页拉取 `invite-decisions`，核对本机签发记录与 active 名册后调用 `admit_org_member`（`org_admission.py`）以 CAS 写入目录 `rw` 与 ACL `ro`（不进 `OrgCellActor` 邮箱）；遇确定性 `NO_WRITE_*` 业务拒绝或已移除席位冲突时调用 `withdraw_invitation` 与 `revoke_withdrawn_device`。
3. **描述读取与准入分离：** `org-admission-read` / `org-admission-description` / `org-admission-fetch`（`serve/org_admission.go:27,60`、`F/membership/wire.py:128-162`、`org_admission.py:246-307`）仅做已提交不可变描述的授权读取与新鲜度核对，与成员准入完全分离。
4. **单向分层与零反向等待：**
   - **加入方向：** `Tailnet → Zenoh → OrgFS`（上层核对邀请 → `bind` → `join` 兑换并在原 `on_redeemed` 边界持久化 token 消费 → `announce_join` → 映射候选与有界 redial → 加入目录与 ACL 空间，遇对账延迟时按原预算重试）。
   - **离开/移除/删除方向：** `OrgFS → Zenoh → Tailnet`。下层（`core/edge/services/tailnet`、`forwarding`、Go sidecar）**永不调用、导入或等待**上层（OrgFS、`OrgCellActor`、`app` 编排器）。

### 3.2 离开、移除、删除的精确编排与 Cadence 保持

- **本人离开（`org.leave`）：** 严格保持 `OrgCellActor.org_leave`（`actor.py:364-392`）的三段切分与 actor turn 安全：
  1. `leave_prepare`（org actor turn 内）：校验权限、`depart_deleted_org`（已删组织转 `leave(Deleted)`）、绑定 cell、经 `TailnetStatusPort` 与 `TailnetLeavePort.authority_pin` 核对非本机 authority 及一致性、计算 `other_tailnet_ids`、持久化 `state/org/member-leave/<sha256>.json`（`pending-confirmation` → `orgfs-pending`）。
  2. `leave_settle`（**org actor turn 外**，避免 KP-213 阻塞）：写并 flush 自发 leave 请求 → `_discard_member_replicas` 丢弃本机目录/ACL 副本 → 写 `leftOrgs` → 若为独占根网最后引用，经 `forwarding._run_forwarding_detach` 向现有 `forwarding-reconcile` `BoundedCadence` 提交单一串行动作：先 `_detach_zenoh_tailnet(tailnet_id)` 剔除候选并强制重建 Zenoh，再紧接调用 `tailnet.leave(target, "local", LocalReferences(other_tailnet_ids), Op(operation_id), clear_local_state=True)` 发送 `tailnet-forget{left:true}`，并在 `tailnet-forget` 成功（或明确返回 `MEMBERSHIP_NOT_INITIALIZED` `absent=True`）**之后**立即清理一次本机独占 redemption 状态（`cleared_local_state=True`；若 `tailnet-forget` 报 `LAST_AUTHORITY_REFUSED` 等错误则不得清理）。两步之间 cadence 不执行 tick reconcile，杜绝端点被重新绑回；子组织或仍有其他引用时跳过 cadence 与侧车写入（`tailnetUnchanged=True, cleared_local_state=False`），不清理本地 redemption，普通候选减少也不触发强制重建。
  3. `leave_complete`（org actor turn 内）：记 `leftOrgs`、落盘 `phase="complete"` 并退休 actor。保留既定清理顺序且**避免与 `leave_settle` 重复清理**：若 `leave_settle` 已完成独占根网遗忘与清理（`receipt["tailnetUnchanged"] is False`），`leave_complete` 不再重复调用 `clear_local_redemption`；仅当 `receipt["tailnetUnchanged"] is True`（例如根组织早先已离开、最后一个剩余子组织离开时 `leave_settle` 跳过 `tailnet-forget` 且本机已无任何组织引用该 `tailnet_id`）时，才在 `leave_complete` 调一次 `tailnet.clear_local_redemption(target, LocalReferences(other_tailnet_ids))`。
- **权限撤销与自退 Sweep（`org.remove` / `process_leave_requests`）：** 保持 `org-maintenance` cadence（`forwarding.py:490-508`）独立于 `forwarding-reconcile` cadence（保留 KP-370 拆环）。将原 `RemovalJournal` 回调拆为上层显式四步，**不新建队列、定时器或兼容转发层**：
  1. 上层（`O/tailnet/__init__.py`）采集当前 `seat_snapshot`（纯数据 dict），调用 `tailnet.prepare_revoke(...)`；未确认、缺 authority、或 `revision-conflict` 转 `revision-confirmation` 时直接返回预览，不写 OrgFS。
  2. `prepare_revoke` 落盘 `orgfs-pending` 后，由上层在 `selected_device_ids is None` 时执行 `_remove_orgfs_member(org, space_id, user)`；部分写入中断重放时，上层继续传入最新 `seat_snapshot`，下层按与现行 `_same_seat` 等价的子集规则校验。
  3. 上层调用 `tailnet.commit_revoke(target, operation_id, upper_receipt=...)` 推进 `tailnet-pending` 并发送 `member-revoke`（保留 `REVISION_CONFLICT` → `revisionConflictProof="authority-rejected-before-commit"`）；同一 `operationId` 重试冻结 `confirmed`、`authorityDeviceId`、`expectedRevision`、`targetIdentityDigests`、`targetKeyDigests`、`deviceIds`，绝不扩大设备集。
  4. 若选择性移除设备返回 `pending_projection=True`，上层按返回的 `target_identity_digests` 在 `OrgCellActor._remove_revoked_roster_devices` 裁剪 owner cell 设备投影，再调用 `tailnet.mark_revoke_projected(...)` 落盘 `_cellProjection="complete"`；全员移除完成则按原逻辑执行 `remove_owner_org_member_by_username`。
  - 子组织移除继续仅校验继承 authority 并走 `sub_org_removal`（零 `member-revoke`）；根组织自退 sweep 继续以 `document_confirmed=True, reason="self-leave"` 复用同一日志，经 `tailnet.pending_self_leaves(target)` 续做中断条目（保留 KP-373、KP-374 既有边界）。
- **组织销毁（`org.delete`）与已删组织离开（`depart_deleted_org`）：** 保持 `@serialized_create` 串行与叶子优先（`live_sub_orgs` 阻止删除未删子组织）。确认后按既定日志（`state/org/deletions/<org>.json`）先提交 OrgFS `deleted` tombstone（保留成员行与 leave 记录供同步），再对根网调用 `tailnet.destroy(target, DeleteConfirmation(...), Op(operation_id))` 执行 `tailnet-shutdown`（保留 closed roster），调用 `tailnet.forget_removals(target)` 清待定撤销日志并写 `deleted-orgs/<org>.json`；子组织调用 `tailnet.destroy(sub_binding, None, ...)` 零侧车写入，改为 `revoke_sub_org_members` + `clear_sub_org_removals`。成员或 owner 后续在观察到 `deleted` 标记或 closed roster 后运行 `org.leave`，由 `depart_deleted_org` 经 `tailnet.leave(target, "deleted", LocalReferences(()), Op("forget-" + ...))` 完成本地遗忘（authority 仍开网时保持 `LAST_AUTHORITY_REFUSED`）。

## 4. 独立分片、先红测试、阻塞项与快速合并策略

分片 1（`bind`/`status`/`create`/启动旧回执）与分片 2（`invite`/`join`/退化重试/v8 决定分页与撤回）**已合入 `dev`**。剩余工作拆为 3 个独立 PR（分片 3–5），每片均以当前 `dev` 为基线、同步切换全部直接消费者、零公开契约漂移。每片先写失败测试（红测针对缺失的新端口/新边界或未清理的旧绕过路径，再切实现转绿），同时覆盖**内部端口单测**与**公开入口测试**。

### 4.1 分片 3：离开与撤销端口（`TailnetLeavePort` + `TailnetRevokePort`）

- **实现内容：**
  - 新增 `P/departure.py` 声明 `TailnetLeavePort`、`TailnetRevokePort` 及其不可变值类型，并在 `P/__init__.py`、`core/runtime/ports/{__init__.py,interface.py}` 导出；合入 `TailnetPort`。
  - 新增 `T/lifecycle/departure/{__init__.py,leave.py,revoke.py,journal.py}`，在 `T/lifecycle/service.py` 暴露对应方法（不增加 `T/lifecycle/` 直接文件数）。
  - 切流 `O/lifecycle/leave.py`（保持 `OrgFS → Zenoh → tailnet-forget → 清理本地 redemption` 顺序，且 `leave_settle` 已清独占状态时 `leave_complete` 不重复清理）、`O/lifecycle/deletion.py:370,424`（`RemovalJournal(...).forget_tailnet(space_id)` 切到 `tailnet.forget_removals(bind(RootSpace(space_id)))`）、`O/tailnet/__init__.py`、`O/service.py`、`core/domain/cells/kinds/org/cell_actor/actor.py`、`A/netendpoints/forwarding.py:559-564`（`_org_leave_authority_pin` / `_org_leave_clear_redemption` 改委派 `self._tailnet_service`）与 `A/netendpoints/reconciliation/__init__.py:131`。
- **消失的旧路径：**
  - 删除 `F/membership/removal.py`（含 `RemovalJournal` 与 `ForwardingOrgLeaveMixin`；确认全部生产调用方 `F/membership/__init__.py:13`、`F/supervisor.py:30,260`、`O/tailnet/__init__.py:26,364,400` 与 `O/lifecycle/deletion.py:370,424` 已在本片全部切离）；`F/supervisor.py:30,260` 移除 `ForwardingOrgLeaveMixin` 继承。
  - 从 `F/membership/impl/network.py` 与 `F/membership/__init__.py` 移除 `detach`、`revoke`、`DetachReceipt`、`RevokeReceipt`（`attach` 按第 4.4 节处理）。
  - 删除 `O/tailnet/__init__.py:219` `_detach_tailnet` 与 `O/tailnet/__init__.py`、`O/lifecycle/deletion.py` 对 `RemovalJournal`/`detach`/`revoke` 的直接导入。
- **先红后绿测试：**
  - **内部端口测试（新增于 `tests/daemon/forwarding/membership/departure/` 或 `surface/`）：**
    - `TailnetLeavePort`：根网独占最后引用发 `tailnet-forget{left:true}` 并在 `tailnet-forget` 成功（或 `MEMBERSHIP_NOT_INITIALIZED` `absent=True`）后清一次本地 receipt（`tailnet-forget` 报 `LAST_AUTHORITY_REFUSED` 等失败时不清理）；根网存在 `other_tailnet_ids` 共享引用、或 `SubSpace`（`owns_network=False`）时零 RPC 且 `tailnet_unchanged=True, cleared_local_state=False`；`reason="deleted"` 发 `tailnet-forget{orgDeleted:true}`；状态读取失败不误判已离开；`leave_settle` 已清理独占状态时 `leave_complete` 不重复清理（仅在 `tailnetUnchanged=True` 且已无本机引用时清理一次）；`UserCell`（`owns_network=True`）复用同一路径。
    - `TailnetRevokePort`：无上层回调的四阶段流转（预览 → 确认 `orgfs-pending` → `commit_revoke` → `mark_revoke_projected`）；`SubSpace` 零 RPC；`REVISION_CONFLICT` 冻结 `revisionConflictProof` 且重确认不扩大 `deviceIds`；替换 incarnation 触发 `MEMBER_CONFLICT`；`document_confirmed=True` 自退 sweep 覆盖未确认预览并通过 `pending_self_leaves` 续做中断条目；`forget_removals(target)` 清理指定网待定日志；`UserCell` 接收 `ConfirmedDevices` 路由同一路径。
  - **公开入口聚焦回归：** `tests/daemon/org/network/lifecycle/departure/test_leave_orchestration.py`、`test_self_leave.py`、`tests/daemon/org/network/lifecycle/test_org_deletion.py`（核对 `forget_removals` 切流）、`tests/daemon/forwarding/membership/test_confirmation.py`、`tests/daemon/forwarding/membership/budgets/test_shutdown_and_forget.py`、`tests/daemon/org/network/records/test_leave_request_sweep.py`、`tests/daemon/org/network/status/test_device_removal.py`、`test_removal_recovery.py`、`tests/daemon/ipc/contracts/org/test_org_removal_specs.py`（覆盖 KP-370、KP-372、KP-373/374 边界与三段 actor turn 外执行断言）。

### 4.2 分片 4：销毁端口（`TailnetDestroyPort`）、残余原始 RPC 清理与离线维护收拢

- **实现内容：**
  - 在 `P/departure.py` 增补 `TailnetDestroyPort`（及 `fetch_admission_description` 窄读方法），在 `T/lifecycle/departure/destroy.py` 与 `T/lifecycle/service.py` 实现。
  - 切流 `O/lifecycle/deletion.py` 剩余直调（`tailnet-shutdown` → `destroy`、`depart_deleted_org` → `leave("deleted")`、状态探测 → `status`；`forget_removals` 已在分片 3 切离）。
  - 切流残余 `_tailnet_call("membership-status")` 与原始 RPC 读者：`O/lifecycle/authority.py:39,76`、`O/lifecycle/binding.py:123`、`O/request/policy.py:136,318`、`A/netendpoints/org_admission.py:292`。
  - 收拢 `F/membership/settings.py` 与 `F/membership/hardening/{authority,left_orgs,rows,spaces,store}.py` 到 `T/maintenance/`（经 `T/__init__.py` 供 `app`/内部消费，`read_left_orgs` 供 org 经允许面读取以消除 `public-face-bypass`）；将离线 repin 核心引擎与 `OfflineMembership` 逻辑迁入 `T/maintenance/{repin.py,offline.py}`（遵循第 4.4 节门禁约束）。
- **消失的旧路径：**
  - 删除 `O/tailnet/__init__.py:72-95` `_tailnet_raw_call` / `_tailnet_call` 与 `O/ipc.py:125-136,282` 的原始 `membership_request` 注入。
  - 删除 4 处已废弃的 `create_bound_invite` / `validate_bound_invite_params` 包装（`F/authority.py:612-639`、`F/mailbox/{adapter.py:96-123,wire.py:153,452-480,__init__.py:13}`）。
  - 删除 `F/membership/settings.py` 与 `F/membership/hardening/` 下已无消费者的模块（`maintenance.py` 壳层受第 4.4 节约束）。
- **先红后绿测试：**
  - **内部端口测试：** `TailnetDestroyPort` 根网确认后发 `tailnet-shutdown` 且 `tailnet_closed=True, tailnet_forgotten=False`；`REVISION_CONFLICT` / `AUTHORITY_REQUIRED` 原样透传；`SubSpace` 零 RPC 且 `tailnet_phase="inherited"`；`UserCell` 失败关闭拒绝整网销毁；离线 repin 未确认返回 `CONFIRMATION_REQUIRED` 且不改 `settings.json` pin、备份缺失报 `MEMBERSHIP_BACKUP_FAILED`、修订冲突归档 `.conflict.json`。
  - **公开入口聚焦回归：** `tests/daemon/org/network/lifecycle/test_org_deletion.py`、`test_org_deletion_safety.py`、`test_org_roster_authority.py`、`test_org_unbound.py`、`tests/daemon/forwarding/membership/test_maintenance.py`、`tests/daemon/forwarding/membership/hardening/test_offline_pin_authority.py`、`tests/daemon/org/cell_actor/member_admit/test_pending_v8_maintenance.py`。

### 4.3 分片 5：个人凭据迁入与结构收口

- **实现内容：**
  - 将 `U/`（`workflow.py`、`ports.py`、`guards.py`、`staging.py`、`runtime/`、`authority/`）整体迁至 `T/credentials/`（保留磁盘 slot/journal/receipt 路径与 `contract/tailnet-credentials/` 行为；通用设备 TLS 与 `read_device_record` 留在原身份层，11 条原兄弟模块相对导入改走 `mobe.identity` / `core/domain/cells/kinds/user/interface.py` 与 `mobe.kernel` 公共面）。
  - 在 `T/__init__.py` 导出 10 个既有公开凭据符号，将 `identity/interface.py:470-479` 与 `core/app/identity_facade/types.py:57-66` 直接改指 `mobe.core.edge.services.tailnet`；移除 `core/domain/cells/kinds/user/device/__init__.py:62-70` 冗余转发（确认无外部调用方）。
  - 视第 4.4 节阻塞解除情况，移除 `F/membership/impl/` 与 `scripts/ci/module_boundaries_rules.py:90` 的旧面登记 `mobe.core.edge.services.forwarding.membership`。
  - 新增结构守卫测试：静态扫描生产调用方，断言除 `T/sidecar/rpc.py`、`T/maintenance/`、通用 `F/` 传输层外不再存在直接 `membership_request(...)` 业务发令，并用一个临时直发命令负控样本验证扫描器能报红。
- **消失的旧路径：**
  - 删除整个 `src/mobe/core/domain/cells/kinds/user/device/tailnet/` 目录及无调用的内部别名。
- **先红后绿测试：**
  - **内部与结构测试：** `mobe.identity` 公开导入能直接恢复既有磁盘 slot/journal、拒绝不匹配 pin；普通登录本阶段仍不创建个人网；结构测试对生产树绿灯且对直发 `membership_request` 负控必红。
  - **公开入口聚焦回归：** `tests/identity/devices/tailnet/` 全套（含 `runtime/test_replay.py`、`test_journal.py`、`test_slot.py`、`authority/test_receipt.py`、`test_stage_membership.py`、`test_commit_recovery.py`、`test_retire_recovery.py`）与 `tests/daemon/network/tailcat/test_identity_binding.py`。

### 4.4 已识别的门禁阻塞与工程规避（不改门禁规则）

核对当前仓库门禁源码后，确认以下 **3 处真实门禁约束**；任何分片均不得擅自修改门禁脚本或放宽账本：

1. **彻底删除 `F/membership/impl/network.py` 受 `actor-turn-waits-baseline.json:126-132` 阻塞：**
   - `scripts/ci/actor_turn_waits.py:13-21,297-299` 规定 `wiring` 行**只增不减**（`ledger` 拒绝删行），同时 `ast` 要求每条 `wiring` 行的 `module` 在当前树上可解析。该行记录了 `mobe.core.edge.services.forwarding.membership.impl.network` 的 `redial` 回调（指向 `O/ipc.py` `request_redial`，属 KP-213 A1）。
   - **处置：** 分片 3 删除 `detach` 与 `revoke` **不受阻塞**，仅保留 `attach(..., redial=...)`；彻底删除 `impl/network.py` 需等待以下二选一：(a) 通过带验证的 LibCST replay `symbol_mappings` 机械搬迁 `attach`（使 `translate_base_ledger` 映射该 `wiring` 行），或 (b) 由负责人批准随 KP-213 A1 清理一并退役该 `wiring` 行。
2. **直接把 `F/membership/maintenance.py` 原样搬进 `T/` 受 `M7/no-app-impl-import` 与 `M1/client-core` 双重阻塞：**
   - `F/membership/maintenance.py:19-20` 直接导入 `core/app/configuration/ownership:DaemonStateOwnershipFence` 与 `core/app/configuration/impl/forwarding_config:{FORWARDING_TARGET_ENV, daemon_forwarding_environment}`（在 `scripts/ci/module-boundary-baseline.json` 中按源模块 `mobe.core.edge.services.forwarding.membership.maintenance` 登记为 1 条 `M7/no-app-impl-import` + 3 条 `public-face-bypass`）。因边界账本**只剪不增**，把含这些导入的代码搬到 `T/` 下新路径会产生新违规；而若把 `TailnetMaintenance` 放到 `core/app` 再由 `daemon/interface.py` 转发，又会因 `cli/commands/org/maintenance.py` 在 `M1/client-core` 仅登记了 `forbidden="edge"`（未登记 `forbidden="app"`）而产生新 `M1` 违规。
   - 同理，`F/membership/hardening/offline.py:16` 直接导入 `replicated_spaces.runtime:OrgFsRuntime`（`public-face-bypass` 基线键在旧路径）。
   - **处置：** 分片 4 将 `TailnetMaintenance` 的纯 sidecar/plan/commit/backup/settings 引擎迁入 `T/maintenance/repin.py`（零 `app.impl` 导入）；若 `DaemonStateOwnershipFence` 与 `daemon_forwarding_environment` 尚未迁出 `app.impl`，则保留 `F/membership/maintenance.py` 作为仅注入围栏与启动环境的薄入口（不增任何新边界行，`mobe.daemon:TailnetMaintenance` 及 `import-ratchet-exceptions.json:126-132` 保持不变），待这两项脱离 `app.impl` 后再彻底删除该文件。`OfflineMembership` 则改经 `replicated_spaces.interface` 公共面（或只读空间快照注入）后安全迁入 `T/maintenance/offline.py`（保持 `forbidden="edge"` 身份不变，剪除旧 `public-face-bypass` 行）。
3. **搬迁 `U/` 至 `T/credentials/` 时须清理 11 条兄弟模块内部导入：**
   - `U/{guards.py:5-7,workflow.py:10-18,ports.py:8,staging.py:6,16,runtime/workflow.py:11,authority/profile.py:12}` 当前相对导入了 `user/device/{store,client,transport_credential,transport_storage,binding/jcs}`（含 `_read_local_device_file`、`_read_safe_optional_file_beneath`、`canonical_bytes`）。迁入 `edge` 后若直接跨模块导入内部路径会触发新的 `public-face-bypass`。
   - **处置：** 分片 5 先经 `core/domain/cells/kinds/user/interface.py`（或 `mobe.identity` / `mobe.kernel`）暴露或消费这些通用设备存储/客户端原语，再搬迁 `U/`，从而实现零新增违规并净剪除 `identity.interface` / `identity_facade.types` 的 20 条旧 `public-face-bypass` 行。

### 4.5 边界、生成物、契约影响与快速合并门

- **模块边界与账本影响：**
  - `scripts/ci/module-boundary-baseline.json`（已声明生成物，见 `scripts/ci/architecture-review-generated.json:32-42`）：每个分片只用 `uv run --no-project --python 3.12 python scripts/ci/check_module_boundaries.py --write-pruned-baseline --base-ref <PR base 完整 40 位 SHA>` 剪除已消失行，不手改。预计跨分片 3–5 净剪除约 35–42 条旧基线行（`M2` 下 `org.network.lifecycle.deletion -> removal`、`org.* -> hardening.left_orgs`，及 `public-face-bypass` 下 `identity.interface`/`identity_facade.types -> user.device.tailnet`、`forwarding.membership.settings` 等）。
  - `scripts/ci/module_boundaries_rules.py:90`：仅在 `mobe.core.edge.services.forwarding.membership` 下全部公共消费者退出后（且第 4.4 节第 1、2 项收口后）再从 `DECLARED_CORE_FACES` 移除该条目；`mobe.core.edge.services.tailnet` 已在 `:93` 登记。
  - `scripts/ci/import-ratchet-exceptions.json:118-132` 与 `scripts/ci/daemon-request-architecture-baseline.json:602,656`：继续经 `mobe.daemon` 导出 `TailnetMaintenance`、`OfflineMembership`，零改动。
- **其他生成物与契约影响：**
  - `contract/daemon-request/openapi.json`、`src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json`、`gui/src/client/generated/*`、`docs/reference/cli-command-inventory.json`、`contract/sidecar-tailcat/golden/invalid-commands.jsonl`：**预期零变更**（无新增 `tailnet.*` 公开方法、无 CLI 契约或 JSON 键变化、无 sidecar 线协议变化）。
  - 所有既有磁盘回执、日志与设置路径及 JSON 结构（`<home>/tailnet/{removals,migration,maintenance}/`、`<home>/tailnet/redemption-degraded.json`、`<home>/state/org/{member-leave,deletions,deleted-orgs,member-admit}/`、`<home>/state/sub-org-removal/`、`settings.json`）保持原样，不引入迁移任务或兼容转发函数。
  - 若机械搬迁采用 LibCST manifest，按仓库规范提供 `/architecture-review replay <manifest.json>`。
- **快速合并策略与安全底线（每分片必须通过）：**
  1. **聚焦测试：** 本分片先红后绿的内部端口测试 + 公开入口测试 + 全量受影响调用方测试（按 `grep` 选集），含 KP-370/372/373/374 与凭据重放/pin 安全回归。
  2. **静态门：** `check_structural_limits.py`、`check_module_boundaries.py --base-ref <40位SHA>`、`uv run ruff check .`、`check_inline_comments.py --strict`、`check_contract_impact.py`、`check_windows_portability.py`。
  3. **Actor turn 安全（强制保留）：** `scripts/ci/actor_turn_waits.py ast`、`scripts/ci/actor_turn_waits.py ledger --base-ref <40位SHA>`，并在触及的 org/forwarding 聚焦用例上以 `MOBE_TURN_GUARD=observe` 验证零新增 actor turn 阻塞等待；出现任何新 `override` 行一律停下转负责人确认。
  4. **PR 卫生：** `check_pr_hygiene.py`（PR 正文按模板填写 `## Architecture` 五项与验证实测；如触发契约扫描写明 `Contract-Impact`）。
  5. **构建：** Python 编译与 wheel/包导入校验（本批分片不改 Go，若触及 sidecar 须追加 Go `build`/`test -race -vet=all`）。
  - 全量 pytest 分片、独立 architecture-review 与 staging E2E（如 E2E-034）作为 `dev` 后续异步/发布验证，不阻断本批分片的启动或快速合入。

## 5. 个人 Tailnet：默认组织（原 P0–P7）

**2026-12-14 裁定，取代原个人 P0–P7 实施顺序（并取代前文第 1–4 节中为独立个人模式预留的 `UserCell`/`personal` 分支排期；前文第 1–4 节保留为分片 1–5 的历史实施依据）。** 组织只有一种普通组织模型：注册或登录后获得的默认组织使用已绑定账号 UID 生成初始名称（UUID UID 使用 `group-personal-<uid>`，其他受支持的 UID 遵循普通组织名称格式和长度限制）。提交后的 OrgFS 目录 `spaceId`（规范 UUID4）是不随显示名称变化的身份标识；子组织使用自身目录 UUID，同时继承根组织 Tailnet。CLI/GUI 公开改名不在本轮范围。默认组织与组组织共用普通根组织的单一 authority、名册租约及 OrgFS 成员文档，加入继续走手工邀请或 `org.request` 与 `org.join`。除已合入的 P0 清理（`#863`）外，下表其余阶段均属分阶段/未来目标行为，在对应分片合入并通过 staging 验收前不视为已上线能力。

| 顺序 | 状态 | 范围 |
| --- | --- | --- |
| 1. P0 清理 | 已合入 `dev`（`#863`） | 保留 KP-365 的实测回归基线，移除预期个人专用启动及担保准入路径的 `xfail`，修正仍依赖 POSIX 的测试标记。冻结的 P1、P2 分支不合入。 |
| 2. 源码守卫与中性绑定清理 | 分阶段进行中 | 检查 org 域、Tailnet 模块及 Go membership sidecar，防止重新引入按个人组织或 binding kind 分支的行为和并行的网络生命周期实现；先在现有分支上验证失败，再删除分支并验证通过。根与子空间仍通过网络归属约束共享网络的操作。 |
| 3. KP-365（同账号多设备加入） | 分阶段进行中 | 同账号的第二台设备可加入根或子组织，由现有 authority 审批（配合签发/移除围栏与同席位对账），保留原有账号席位、角色与组织权限。设备加入继续满足现有身份、传输绑定和租约检查；KP-365 在对应实现与 staging 验收完成前保持未关闭。 |
| 4. BetterAuth 组织登记与 `mobe-org:v2` 地址切换 | 服务端 PR `#33` 已合入，staging 迁移已核验；客户端验收单列 | 一张 `org` 表登记所有组织（`id` 规范 UUID4、`type` 为 `personal` 或 `group` 且部分唯一索引 `UNIQUE(creator) WHERE type = 'personal'`、不可变已验证 `creator` UID、UTC `created_at`、可空 `join_address` 严格匹配 `org.id` 的 `mobe-org:v2`）；另设 `org_member(org_id, member_uid)` 仅索引人类账号发现关系（带级联删除），agent 成员仅由 OrgFS 管理。OrgFS 保持成员、角色与访问权威；登记写入以账号认证，分类留在 BetterAuth 数据层。`mobe-org:v2:` 编码目录 UUID（含子组织）与 issuer/mailboxId/authorityServerPublic；组织改名不改变 `mobe-org:v2` 地址，仅在邮箱或 authority 密钥变化时替换；切换后 `v1` 地址在版本边界显式拒绝，需重新签发 `mobe-org:v2` 地址，按旧组织名封存的待处理 `org.request` 须重新发起，手工邀请链接保持原格式。 |
| 5. 登录发现与 OrgFS 优先索引维护 | 目标行为（待客户端集成与 staging 验收） | 登录读取已认证账号创建与人类成员索引的并集（按 UUID 去重），随后走普通 OrgFS 流程。`org.create` 统一先向 BetterAuth 申领 UUID（根组织作目录与 Tailnet ID，子组织作目录 ID 并继承根网）；并发默认组织申领在唯一索引下至多成功一次，落败方与后续登录设备读取胜出记录并经 KP-365 后的普通邀请或 `org.request`/`org.join` 加入。除创建申领外，成员变更一律先提交 OrgFS 再更新发现索引（仅保留席位的设备卸载/撤销保留该对；BetterAuth 不可达时报告失败，申领失败停在分配前，OrgFS 提交后索引写入失败时 OrgFS 仍为权威）。登录对账只用可读且已明确提交的 OrgFS 席位/移除记录修复**已登记**组织的人类索引，缺失或不可读副本按未知处理。确认销毁组织后删除登记行并级联清理索引（销毁期间清空加入地址、在确认删除前保留默认唯一占位；authority 销毁未完成时保留登记并清空地址）。mobe 组织及网络层只接收普通组织所需数据。 |

上线前的旧组织不会自动回填。是否以及何时选择人工补登既有 OrgFS UUID 或新建组织、以及 `v1` 待处理申请的替换步骤，见运维指南[组织登记上线后处理未登记的旧组织](../guides/operator-guide.md#组织登记上线后处理未登记的旧组织)与[组织地址切换（v1 到 mobe-org:v2）与待处理申请替换](../guides/operator-guide.md#组织地址切换v1-到-mobe-orgv2与待处理申请替换)。

[#838 个人邮箱契约](personal-tailnet-mailbox-contract-2026-12-13.md)已被取代。组织登记复用已发布的 `org.request` 邮箱和邀请路径。独立 BetterAuth 服务仓库的登记 PR `#33` 已合入，运维已核验 staging 的 `0008_org_registry.sql` 迁移；首次完整客户端 staging 场景中的已认证请求用于确认登记 API。验收覆盖同账号双设备加入根/子组织且席位与角色不变、并发首次默认申领仅产出一个根组织、创建与加入组织的发现、兑换前和兑换中移除、独立双账号对照。地址对名称变化的稳定性由 D4 用相同 UUID 与改变后的已认证显示元数据验证，staging 不执行公开改名。在授权运行前，真环境验收项保持 UNKNOWN 或 BLOCKED。

「任意符合条件的设备或账号可被指定为 authority」另有设计草稿 PR #866，实施安排在 0.5.6.1 之后，依次开展显式指定、权限控制及自动 authority 转移，不纳入本轮。

相关文档：[组织网络成员设计](org-network-membership-2026-12-11.md) · [先审批，后兑换（v8）](tailnet-store-only-redemption-2026-12-12.md) · [N12 v8 验收证据](../evidence/tailnet-v8-acceptance-2026-12-13.md) · [已知问题](../reference/known-problems.md) · [Sidecar v8 契约](../../contract/sidecar-tailcat/README.md)。

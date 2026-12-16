# 网络成员统一与退组断网设计（2026-12-11）

> **状态**　[个人专用邮箱和独立担保模型](../reference/decisions.md#d-personal)。个人专用网络和邮箱方案已被普通组织模型取代。

状态：第 1–7 节 2026-12-11 评审通过，裁定见第 7 节；第 8 节（个人 Tailnet，owner 2026-12-11 要求补充）同日评审通过，裁定见 8.10，**随后于 2026-12-14 被单一普通组织裁定取代**（不再实施无租约个人模式、User Cell 担保链、个人专用邮箱及原 P0–P7 分片，现行方案见[默认组织方案](tailnet-module-unification-2026-12-12.md#5-个人-tailnet默认组织原-p0p7)）。分片 0–5 已合入 dev（#631），实现中补充的裁定见第 7 节第 5–8 条；staging 验收 E2E-034 已在 dev `d7bfdfb4c5` 上执行（运行 `48870691560`）：N1b、N2 为 PASS，N1a 为预期的 `FAIL(KP-365)`，KP-372 已改为已修复（见第 5 节）。线的历史现状与原前置项见[线交接稿](org-network-membership-line-handoff-2026-12-11.md)。基线：dev `e666059adf`；第 8 节读码基于 dev `057dce8f6a`。

## 0. 依据与约束

owner 2026-12-11 裁定：

- 入网的依赖顺序保持 tailnet → zenoh → orgfs；退出与处理的顺序是 orgfs → zenoh → tailnet。
  两个方向都由 daemon 自上而下编排，下层不调用、也不等待上层。
- 网络准入以 OrgFS 文档为准。入网仍靠一次性邀请加 Tailcat 兑换引导；入网之后，谁在网里由文档决定，daemon 按文档修改网络。
- 不新增持久队列、重试或防御代码（12-06 规则）。

本稿回答五个问题：

1. 个人 tailnet 是否存在，同账号设备之间靠什么互通。
2. 统一的网络成员接口。
3. 本人退组的断网流程。
4. 与已放弃的 D3 有何不同。
5. KP-372 的关闭条件。

## 1. 现状核实

### 1.1 个人 tailnet（读码）

**结论：当前产品代码里没有个人 tailnet。**

- `core/domain/cells/kinds/user/device/tailnet/` 有一套严格的 tailnet 凭据工作流（`TailnetCredentialWorkflow`），但 `src/` 里没有任何地方构造它，只有身份测试和 `tests/daemon/network/test_network_profile.py` 在用。
- daemon 的 tailnet 状态输出 `_tailnet_status_json` 明确写着这一代没有 tailnet 状态的生产者。
- Tailcat 边车 store 里的 tailnet 只有两个来源：
  - `membership-init`，组织创建者作为 authority 时调用；
  - `invite-redeem`，成员兑换邀请时调用。
- 两者的 tailnet id 都等于根组织目录空间 id（见 `org-cell-2026-12-03.md`）。没有以用户或账号为键的 tailnet。

### 1.2 同账号设备之间靠什么互通（读码）

daemon 只有一个共享的 Zenoh 会话，它的连接集合由 `netendpoints/endpoints.py` 计算：`merge_endpoints(configured, forwarding, discovered)`。

| 来源 | 内容 | 默认 |
| --- | --- | --- |
| configured | `MOBE_ZENOH_CONNECT` 环境变量 | 空 |
| forwarding | Tailcat 边车的 `candidates`：所有 `memberReady` 的 tailnet 里的 active 成员，按 `(masterPublic, deviceId)` 定序过滤（`forwarding/membership/projection.py`） | 只有加入了组织才非空 |
| discovered | `MOBE_PEER_DISCOVERY_COMMAND` 的输出 | 空 |

此外：

- Zenoh 配置的 multicast scouting 和 gossip scouting 都默认关闭（`transport/zenoh/config.py`）。
- `mobe host list` 读的是 daemon 的 `hosts` 方法，只列出网络上已宣告的节点和它们是否在线（"Hosts are not delivery targets"），它不是一条连通路径。

**结论：同账号的两台设备只有三种方式能互通，否则互相看不到。**

- 两台都在同一个根组织 tailnet 里；
- 手工配置 `MOBE_ZENOH_CONNECT`；
- 配置了发现命令。

还有一个限制：设计上，现有成员的新设备不必重新申请，但 KP-365 使现有成员的第二台设备目前无法加入。所以"同账号经同一组织互通"在现状下也只对各自独立兑换过邀请的设备成立。

### 1.3 实测

| 场景 | 结果 | 说明 |
| --- | --- | --- |
| 隔离 home、未加入任何组织的单机 daemon：无已分配槽位、无候选、探测不可达 | 槽位与候选 PASS；探测不可达 UNKNOWN | 分片 0 实测（dev `d63d519239`，真实边车加本地 labrelay，隔离 home/socket/端口）：`org.list` 为空；不加过滤的 `membership-status` 返回 `tailnets: []`、`member=false`；候选 0 个；槽位 `poolSize=32, free=32, assigned=[]`。单机没有对端，"探测不可达"由 N1 第 1 步覆盖。判据原为"连接集合为空"，2026-12-11 改为现在这三项：未入组的 daemon 的 `ps.zenoh.connect` 也列出 32 个预留的本地 hold-mode 槽位 socket（`DEFAULT_SLOT_POOL_SIZE`，与成员关系无关），所以连接集合的长度不能作判据 |
| 同账号两台设备，未加入组织时互不可达；加入同一根组织后互通 | BLOCKED | 需要 staging 账号，只能经 dev 派发的 `staging` 环境使用；本机没有构建好的 Tailcat 边车（构建需受限的离线 Go 工具链）。列为验收场景 N1，由负责人排期 |

### 1.4 现有加入、退出与移除路径

| 路径 | 当前行为 | 与裁定的差距 |
| --- | --- | --- |
| 加入（`org.join` / `org.request`） | `_redeem_tailnet`（`invite-redeem`）→ forwarding reconcile/redial → OrgFS 副本 | 顺序已符合 |
| 本人退组（`lifecycle/leave.py`） | 预览和确认写本机 `state/org/member-leave/<sha>.json`；`_binding` 固定 `tailnetUnchanged: True`；`settle_leave` 可选发 `org-leave-notice`（authority 边车只记日志）并丢弃副本；`complete_leave` 记 `leftOrgs`，`_clear_exclusive_redemption` 只删兑换回执和 degraded 记录 | 不写 OrgFS leave 记录；不动 Zenoh；不清本机 Tailcat roster（即 KP-372）；authority 不撤销设备 |
| leave 记录 | `directory.put_leave_request`（`directory/leaves/<user>.json`）在 `src/` 中**没有调用方** | 需要补上写入方 |
| authority 处理 leave 记录（`service.process_leave_requests`，由 `forwarding.py` 节流调用） | 根组织：`_removal(confirmed=False)` → `RemovalJournal.remove(confirmed=False)` 只返回 `pending-confirmation` 预览，`phase != 'complete'` 被计为 skipped，**根组织的 leave 永远不会完成**（读码；实施分片 3 先写失败测试钉住）。子组织：`process_leave=True`，只动上层，返回 `tailnetUnchanged: True` | 根组织要改为按文档直接完成 |
| operator 移除（`RemovalJournal._remove`） | 已按 orgfs（`upper()`）→ Zenoh 标记（`zenohDeny='not-implemented-0.5.5.1'`）→ `member-revoke` 执行；是带锁的持久日志；拒绝移除 authority 和本机（`SELF_REVOKE_REFUSED`） | 顺序已符合；可复用 |
| 组织删除（`lifecycle/deletion.py`） | `tailnet-shutdown` / `tailnet-forget`（`orgDeleted: true`） | 不在本稿范围内 |

Zenoh 相关的现状：

- `_redial_forwarding` 只在出现新端点时才重建会话，单纯删除端点不会重建。这是有意的：测试 `test_a_pure_shrink_does_not_rebuild` 钉住“只少端点不应中断会话”，因为全部组织共用一个会话，候选抖动时重建会中断所有组织的流量。
- `readiness_for_app` 报告 `zenohAcl: 'not-implemented-0.5.5.1'`、`completeInterOrgIsolation: False`。

## 2. 统一的网络成员模块

### 2.1 解析：根空间 → 目标

网络成员关系一律以**根空间**为单位。个人、根组织和子组织之间的差别只体现在数据上，不体现为不同的代码路径：

```text
MembershipTarget
  rootSpaceId : str           # 根组织空间 id；子组织解析到其根
  kind        : "personal" | "root" | "sub"
  tailnetId   : str | None    # root/sub = 根 tailnet id（等于 rootSpaceId）；personal = None
  networkOwned: bool          # 只有 root 为 true：只有它的 attach/detach 动网络
```

- `kind="sub"` 时，`tailnetId` 指向根 tailnet，`networkOwned=false`，网络操作是空操作。这沿用现有的 `effective_tailnet_id` 和 `sub_org_binding`。
- `kind="personal"` 时，`tailnetId=None`，网络操作是空操作。由于 1.1 的结论（不存在个人 tailnet），退组断网阶段（分片 0–5）里这里只占位。owner 2026-12-11 要求统一提供个人 Tailnet，见第 8 节；下一阶段起 personal 不再是空操作。
- 引用判定：只有本机没有任何其他已加入的组织解析到同一个 `tailnetId` 时，detach 才真正断网。这沿用 `_clear_exclusive_redemption` 现有的判定，并以 OrgFS 中本机的组织列表为准。

### 2.2 接口（daemon 内部，不公开）

```text
resolve(org) -> MembershipTarget
attach(target, *, invite)          -> AttachReceipt   # tailnet 兑换 → zenoh redial
detach(target, *, operation_id)    -> DetachReceipt   # zenoh 移除端点并重建 → 本机 Tailcat 忘记该 tailnet
revoke(target, device_id, *, operation_id) -> RevokeReceipt  # authority 侧：member-revoke
```

- 模块只负责 zenoh 和 tailnet 两层，OrgFS 一步仍由 org 服务完成。
- 编排者是 org 生命周期，按顺序依次调用：
  - 入网：`attach` → OrgFS；
  - 退出：OrgFS → `detach`。
- 模块内部不读、不写 OrgFS，也不等待上层。
- 位置：公共面放在 forwarding/membership 现有域的 `interface.py`，实现放在 `impl/`；org 域只经公共面调用。目录文件数在实施时先跑结构门确认。
- **不新增 `tailnet.*` 公开方法。** 网络操作只在以下方法内部完成：
  - `org.create`：authority 的 `membership-init`；
  - `org.join` / `org.request`：`attach`；
  - `org.leave`：`detach`；
  - `org.remove` 和 leave 记录的处理：`revoke`。
- user-cell 设备加入：由于 1.1 的结论，目前**不适用**。现有成员的第二台设备（KP-365）修好之后，同样走 `attach(root target)`，仍不需要新的公开方法。
- 目前没有必须新增公开方法的场景。

## 3. 本人退组：orgfs → zenoh → tailnet

### 3.1 退出的成员本机（`org.leave` 确认之后）

1. **写 leave 记录并让它同步出去。**
   - 调用 `put_leave_request(org, user, {requestedAt, memberAddedAt, operationId})`。字段需满足 `leave_request_admitted` 的要求：作者恰好是本人，`memberAddedAt` 是当前这次加入的时间。
   - 写入后，OrgFS sync 层把更新向当前已连接的对端 publish 一次（`sync/space.py publish`）。
   - 本机只等 publish 返回，不等 authority 回执。
2. **丢弃本地副本。** 即现有的 `settle_leave` → `_discard_member_replicas`，然后记入 `leftOrgs`。
3. **断开 Zenoh 连接。** 调用 `detach` 的 zenoh 一步：从连接集合里去掉该 tailnet 的候选，然后**强制重建**共享会话。没有其他可用端点时，以空的 connect 集合重建：会话不带任何拨号目标，daemon 的本机服务照常运行，不关闭会话，也不拆本机服务。只有 `detach` 触发这次强制重建；普通 reconcile 中候选减少仍不重建，`test_a_pure_shrink_does_not_rebuild` 保持不变。
4. **清理本机的 Tailcat 成员关系。** 调用 `detach` 的 tailnet 一步，发 `tailnet-forget {operationId, tailnetId, left: true}`。

第 3、4 步作为一个动作排在既有的 forwarding cadence 上串行执行：两步之间不会插进一次 tick 把离开中的 tailnet 的对端重新绑回槽位。`org.leave` 的调用方等这个动作完成，所以 `org.leave` 声明 60 s 的调用期限（`timeoutSeconds`），CLI 与 IPC client 以方法声明的期限为默认期限。

- `left` 是新增参数：只允许非 authority 的成员使用，未关闭的 tailnet 也可以忘记。忘记后，store 删除该 tailnet 及其回执，同时删除租约、`suspended`、`codes` 和 `expanded`（与现有 forget 的收尾一致）。之后本机 roster 不存在，`memberReady=false`，原先登记的对端不再获准入。
- authority 发 `left: true` 仍以 `LAST_AUTHORITY_REFUSED` 拒绝，与现有 `_binding` 拒绝 authority 退组一致。
- 第 3、4 步只在 2.1 的引用判定成立时执行。子组织和 personal 走空操作，回执里 `tailnetUnchanged: true`。
- 删除 `org-leave-notice`：leave 记录经 OrgFS 送达后，它是一套重复的机制。随实现删除 daemon 的调用、边车的处理和 `contract/sidecar-tailcat` 中对应的 golden。

**中断与恢复**：沿用现有的 `orgfs-pending` 回执。同一个确认会从第一个未完成的步骤继续。每一步都是幂等的：

- leave 记录按用户名覆盖；
- 副本丢弃本来就可续；
- 重建会话无状态；
- `tailnet-forget` 遇到不存在的 tailnet 时按 `MEMBERSHIP_NOT_INITIALIZED` 视为已完成，与 `_forget_tailnet` 的现有处理一致。

不新增其他队列，也不加重试。

**残余情形（明确接受，不加防御）**：如果第 1 步 publish 时没有任何对端在线，第 2 步丢弃副本后这条记录就不会再从本机发出。这时本机已经断网，但 authority 端该设备仍是 active，即 KP-372 的"远端仍 active"那一半。规避办法是 authority 侧 `org.remove`。该情形登记为 KP-373（不修，按设计接受），并写进契约。

### 3.2 authority 设备

- `process_leave_requests` 遇到根组织的已准入 leave 记录时，**文档本身就是确认**。改为以 `reason='self-leave'` 直接完成 `RemovalJournal`：
  - OrgFS：删除成员行，删除 leave 记录；
  - Zenoh 标记；
  - `member-revoke`。
- 不再走 `confirmed=False` 预览。
- 子组织保持现有的 `process_leave=True`（只动上层，`tailnetUnchanged: true`）。
- authority 离线时，leave 记录留在当时在线的其他成员的 OrgFS 副本中。authority 上线并从它们同步到这条记录后，`forwarding.py` 的节流 sweep 照常读到它并补做，不需要额外机制。退出时没有任何成员在线，就是 3.1 的残余情形（KP-373）。
- `RemovalJournal` 是 operator 移除已有的持久日志，这里复用它，不新增。
- 本人设备的 `SELF_REVOKE_REFUSED` 不变：authority 不会处理自己发出的 leave。

实现时补充的四条规则（2026-12-11 评审裁定，测试见 `tests/daemon/org/network/records/test_leave_request_sweep.py`）：

1. **中断后续做。** sweep 在 OrgFS 步之后被打断时，leave 记录已经删除，下一轮读不到它。sweep 因此还会扫 `RemovalJournal` 中该 tailnet 下 `reason='self-leave'`、停在 `orgfs-pending`、`tailnet-pending`、`revision-conflict` 或 `revision-confirmation` 的条目，从持久化的条目续做。这是读已有日志，不是新队列。
2. **self-leave 遇 revision 冲突，下一轮 sweep 继续。** `member-revoke` 以 `REVISION_CONFLICT` 被拒时，条目停在 `revision-conflict`。下一轮 sweep 经既有的 `_refresh_revision` 进到 `revision-confirmation` 再撤销，证明不变：只撤销原目标，目标身份变了或设备换了代（replacement incarnation）仍然拦住。成员写 leave 记录时已经确认过，这里没有需要等待的操作者。
3. **操作者的 `org.remove` 不自动重试。** 同样的冲突下，操作者发起的移除仍停在 `revision-conflict`，要操作者重新预览并确认。
4. **遗留的操作者预览被替换。** authority 上若留有同一 tailnet、同一成员的未确认预览（`pending-confirmation` 或 `pending-authority`），sweep 用 self-leave 条目替换它。操作者之后再确认旧预览，会以 `REMOVAL_CONFIRMATION_STALE` 明确失败；重新预览得到的是已完成的回执。契约 `contract/org-network/README.md` 的 `org.remove` 一段写明了这两条，操作者由此知道确认为什么过期。

**接受的后果（KP-374）**：第 2 条只撤销原目标。离开者在冲突之后、下一轮 sweep 之前新登记的设备不在原目标内，sweep 完成后它仍是 active，移除日志的 `revisionAudit` 把它列在 `unselectedDeviceIds`。规避是 owner 对该成员执行 `org.remove`。不为它加防御代码。

### 3.3 契约影响（Contract-Impact）

| 文件 | 变化 |
| --- | --- |
| `contract/org-network/README.md` "Leave requests" | 改写为：退组会写 leave 记录、断开本机网络；预览和回执中的 `tailnetUnchanged` 反映实际是否断网——根组织且引用判定成立时为 `false`，子组织或该 tailnet 仍被本机其他组织使用时为 `true`；authority 按记录撤销设备；写明 3.1 的残余情形 |
| `contract/daemon-request/openapi.json`（7 处 `tailnetUnchanged`） | 更新 `org.leave` 的说明与示例；由 `request_catalog/org/removal_specs.py`、`management_examples/examples.py` 生成，改源头后重新生成 |
| `src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json` | 随声明同步 |
| `contract/sidecar-tailcat/golden/commands.jsonl` | `tailnet-forget` 增加 `left` 参数，并补充成功和拒绝两种 golden；删除 `org-leave-notice` |
| `contract/tailcat-admission/README.md` | 更新其中引用 `tailnetUnchanged` 的段落：退组后不再准入 |

字段名 `tailnetUnchanged` 保留，只改语义，所以属于"改变已发布字段语义"，须同步 `contract/`。

## 4. 与已放弃的 D3 的差异

D3 原保存在 `backup/org-d3-kp260`；该分支已于 2026-12-12 删除；KP-372 由 #631 与 E2E-034 关闭。它的专有提交是 `483289e193` 和 `8fffb0e51e`，约 1091 行，涉及 18 个文件。

| 方面 | D3 | 本设计 |
| --- | --- | --- |
| 本机断网的触发 | Go store 写 `.detach` 意图，启动时和每秒 tick 消费，留下已消费回执 | daemon 在确认流程中同步调用一次 `tailnet-forget left`，没有意图文件和 tick |
| 防护 | authority 指纹（6 个 pin 字段）、generation fence、兑换文件锁 | 不加；依靠现有 `orgfs-pending` 回执和幂等步骤（12-06 规则） |
| 新模块 | 新增 `forwarding/membership/detach/` | 统一的 attach/detach 接口，入网和退出共用 |
| OrgFS leave 记录 | 没有 | 有，并且是 authority 撤销的依据 |
| Zenoh 一步 | 没有 | 移除端点并强制重建 |
| authority 撤销 | 没有 | sweep 按文档执行 `member-revoke`，离线时上线后补做 |
| 重新加入 | 早于 12-09 的 `org.request` 模型 | 沿用当前的 `org.request`；`require_settled_departure` 不变 |
| 实测结论 | detach 后 `rosterPresent=false`、`memberReady=false`、`registeredPeerAdmitted=false` | 以同样三项作为验收探针（见第 5 节） |

D3 的测量方法保留下来复用；它的代码不移植。

## 5. KP-372 的关闭条件

KP-372 的条件全部满足、测试先失败后通过之后，状态改为"已修"，原条目保留。

1. 成员退出最后一个根组织并重启 daemon 后，本机 `rosterPresent=false`、`memberReady=false`、原先登记的对端 `registeredPeerAdmitted=false`。用 Go membershiptest 和 daemon 焦点测试验证，并以 base 作对照。
2. authority 在线时，在下一次 sweep 内，该设备在 authority 端从 active 变为 revoked，leave 记录被删除。
3. authority 离线、另有成员在线时，退出的成员照常完成；authority 上线并同步到 leave 记录后的 sweep 补做第 2 条。
4. 退出子组织、或该 tailnet 仍被本机其他组织使用时，网络不变（`tailnetUnchanged: true`），回归测试保持绿色。
5. 3.1 的残余情形（publish 时没有任何对端在线）不属于 KP-372 的关闭范围，已另登为 KP-373（不修，按设计接受），规避是 authority 执行 `org.remove`。
6. 3.2 的接受后果（冲突之后新登记的设备保持 active）同样不属于关闭范围，另登为 KP-374（不修，按设计接受），规避是 owner 执行 `org.remove`。

状态（2026-12-11）：第 1–4 条已由分片 1–4 的测试覆盖（#631）：Go membershiptest 与 base 对照；daemon 焦点测试先失败后通过。真实环境的部分由下面的 staging 验收给出：N1b、N2 均为 PASS，KP-372 已改为已修复，原条目保留。

真实环境的双设备验收 N1/N2（N2：退组后对端不可达，authority 端 revoked）在 staging 上执行，结果按 PASS / FAIL / BLOCKED 报告。

执行记录（2026-12-11）：工作流 `Staging Org Network E2E` 的运行 `48870691560`，dev `d7bfdfb4c5`，结论 success。

| 段 | RESULT 行 |
| --- | --- |
| N1a | `FAIL(KP-365)`，`code=MEMBER_CONFLICT`，`elapsed=108.95s`，`exit-code=unaffected revisit=P6`（预期，属于 KP-365） |
| N1b | `PASS`，`elapsed=113.02s`，`bidirectional=ok` |
| N2 | `PASS`，`elapsed=136.96s`，`offline-leg=ok online-leg=ok` |

## 6. 实施分片（批准后）

每一片都先写失败测试，再实现。

| 片 | 内容 |
| --- | --- |
| 0 | 隔离单机实测（1.3 第一行）；用失败测试钉住"根组织 leave 永不完成"。"detach 强制重建"依赖分片 2 的 `detach`，其失败测试在分片 3 开头先写 |
| 1 | 边车 `tailnet-forget left`：Go 实现、golden、membershiptest（与 base 对照） |
| 2 | 网络成员接口：`resolve` / `attach` / `detach` / `revoke`；把 join 与 operator 移除现有的网络步骤迁到该接口，行为不变 |
| 3 | 退组的四步编排与契约（3.1、3.3） |
| 4 | authority sweep 按文档完成根组织 leave（3.2） |
| 5 | KP-372 更新、KP-374 登记、本稿随实现修订；staging 验收 N1/N2 的 runner、工作流与场景文档（交接稿见 `org-network-staging-handoff-2026-12-11.md`），合入 dev 后由负责人派发 |

## 7. 评审裁定（2026-12-11）

1. 删除 `org-leave-notice`：leave 记录经 OrgFS 送达后，它是重复机制。
2. 3.1 的残余情形登记为 KP-373，状态"不修，按设计接受"，规避是 authority 执行 `org.remove`。
3. 新参数用 `tailnet-forget` 的 `left: true`，不做枚举。目前只有这一种含义，需要第二种时再改。
4. personal kind 在分片 0–5 中保持空操作。随后 owner 2026-12-11 要求统一提供个人 Tailnet，作为下一阶段写在第 8 节。
5. 1.3 第 1 行的判据改为"无已分配槽位、无候选、探测不可达"（原因见该行）。
6. 退组的 Zenoh 一步以空的 connect 集合重建会话，不拆 daemon 的本机服务；第 3、4 步排在 forwarding cadence 上串行执行；`org.leave` 声明 60 s 调用期限（3.1）。
7. 文档确认的 self-leave 遇 revision 冲突时，下一轮 sweep 经既有的 revision 刷新继续，证明不变；操作者的 `org.remove` 保持不自动重试；目标身份变化或设备换代仍然拦住（3.2）。
8. sweep 可以替换遗留的未确认操作者预览，旧确认以 `REMOVAL_CONFIRMATION_STALE` 明确失败。由此带来的后果（冲突之后新登记的设备保持 active）接受，登记为 KP-374，规避是 owner 执行 `org.remove`（3.2）。

## 8. 个人 Tailnet（下一阶段）

**历史设计（已被 2026-12-14 裁定取代）。** 2026-12-14 裁定以单一普通组织模型实现默认组织（初始名 `<personal-uid>`、名称可编辑、目录 UUID 不可变），并继续使用普通组织的单一 authority、名册租约、OrgFS 成员文档与 `org.request`。本节 §8.2–§8.10 中的无租约个人 Tailcat 模式、User Cell 担保链、`user.device.remove`、原 P0–P7 分片与 P-1～P-4 裁定不再实施；冻结的 P1/P2 分支不合入，[#838 个人邮箱契约](personal-tailnet-mailbox-contract-2026-12-13.md)同步作废。KP-365 改为由现有 authority 在普通组织邀请与对账路径上接纳同账号第二台设备并保留原席位与角色，在对应实现与 staging 验收完成前仍保持未关闭。现行分阶段目标方案（含 BetterAuth 组织登记 PR `#33` / 迁移 `0008`、已核验的 staging 运维迁移、`mobe-org:v2` 不可变 UUID 地址及登录发现）见[默认组织方案](tailnet-module-unification-2026-12-12.md#5-个人-tailnet默认组织原-p0p7)，未实测项记 UNKNOWN 或 BLOCKED。以下 §8.1–§8.10 仅作历史读码与决策证据保留。

owner 2026-12-11 要求统一提供个人 Tailnet。user-cell 相当于只有一个成员的 org-cell，用于两件事：

- 用户登录后看到自己的设备；
- 同账号设备之间同步个人空间。

实施排在退组断网（分片 0–5）之后，分片计划见 8.9。

### 8.1 现状（读码，dev `057dce8f6a`）

| 事实 | 依据 |
| --- | --- |
| 个人空间（owner-home）的 space id 是创建时随机生成的 uuid4，名为 `mobe-home`，成员只有 owner 本人。它在第一次写入时才创建，登录时不建。两台设备可能各建一个，读时取并集，写时选最小 id | `replicated_spaces/document/coordinator/spaces.py:179,190`；`composition/cells/spaces.py:11-15,52-53,160-187` |
| 第二台设备没有专门的个人副本路径。OrgFS 同步的供方门只接受能映射到当前成员的节点，映射来自组织目录的设备索引或 forwarding tailnet 名册，所以两台设备必须已经共处一个组织 | `composition/state/sync.py:266-333`；`messaging/orgfs_bridge.py:84-104` |
| user cell 的 cellId 由 uid 确定（`subject_cell_id("user", "u.<sub>")`），文档存在个人空间 | `cells/kinds/user/impl/records.py:64`；`codec.py:186-189` |
| 设备记录 `DeviceEvent` 包含 authority、issuer、device、generation、state（active/revoked）、keyId、publicKey、purpose、signature。它由**被登记设备自己的** Ed25519 用户密钥签名，同代不同钥即冲突 | `cells/kinds/user/impl/devices.py:18-71,207-216` |
| 读取时，复制来的设备历史必须等于本机批准过的记录加上配对名册。一台设备无法登记或撤销另一台设备 | `impl/records.py:104-106,171-177`；`cell_delivery/owner.py:47-52` |
| `user device pairing propose/confirm/join` 只在本机钉住一份由人工复制的名册，用于选择接收设备。它不登记设备，不复制空间，也不动网络 | `cells/kinds/user/pairing/records.py:191-195`；`cli/commands/user/device.py:90-130` |
| 首登只为 Tailcat 生成设备密钥（`genkey`）：`clientPublic` 即各处使用的 `masterPublic`。首登不启动边车，不加入 tailnet，也不建个人空间 | `onboarding/first_login/driver.py:315-338`；`edge/adapters/transport/network/tailcat/keys.py:178-272` |
| 公开方法有 `user.device.list/status/approve` 和配对相关方法，但没有移除另一台设备的方法 | `contract/daemon-request/openapi.json` |
| Tailcat 的非 authority 成员必须每 300 秒从唯一的 authority 续一次名册租约，否则 `memberReady=false`。`invite-create` 只能在 authority 本机执行 | `sidecar/mobe-tailcat/internal/membership/store.go:117-120,237`；`operations.go:470-472` |

最后一行决定了个人 Tailnet 不能照搬根组织的单 authority 模型。如果 authority 是第一台设备，它一离线（例如笔记本合上），同账号的其他设备在 5 分钟后就会互相断开；而且只有它能签发邀请，这与 owner 第 4 点“任一在网设备可签发”相冲突。

### 8.2 模型：每台设备按文档治理自己的名册

- **user-cell 文档是唯一依据。** 个人 Tailnet 的成员 = user-cell 投影中有效的设备（8.4）。
- **Tailcat 新增个人模式。** 每台设备在本机以自己为 authority 持有这个 tailnet（与 `membership-init` 相同，但不向他人发租约）。daemon 读到文档变化后，用本机的 `member-announce` / `member-revoke` 把投影写进本机名册。
  - 准入只看本机名册，不依赖其他设备在线，也没有租约。
  - 新增内容：一个模式参数、兑换时“把签发方加为成员而不是 authority”，以及对应的 golden。
- **zenoh 与 orgfs 照旧。** 个人 tailnet 的 active 成员进入 forwarding 候选；OrgFS 供方门按“tailnet 名册 → 同一 owner 主体”映射，接受同账号设备复制个人空间。
- **网络成员接口（第 2 节）。** `resolve` 对 personal 返回：
  - `kind="personal"`、`networkOwned=true`；
  - `tailnetId` 见 8.3；
  - 治理方式 `governance="document"`。根组织为 `"authority"`，子组织为空操作。
  
  `attach` / `detach` / `revoke` 的顺序与组织相同。

### 8.3 Tailnet id 与创建（owner 第 1、2 点）

owner 要求个人 tailnet id = user-cell 空间 id，与根组织一致。但 8.1 显示个人空间 id 是随机的，而且同一用户可能有多个；第二台设备入网前也无从得知第一台建的 id。

采用 **user cell 的 cellId**（由 uid 确定）作为个人 tailnet id（裁定 P-1）。它同样是“该 cell 自己的标识”；所有设备不经通信就能算出同一个值；两台设备各自登录形成的两个分区，一旦合并就自然是同一个 tailnet。改用空间 id 则需要“首台在登录时建空间并把 id 公布给后来者”的额外机制，以及分区合并时改 id 的流程，因此不采用。

创建：每台设备在登录成功（`auth.login` / `auth.relogin` 提交后）或 serving 启动时，确保本机存在个人 tailnet：

- 自己是唯一成员；
- 写入自签的 `DeviceEvent`，标记为“起点”。起点的含义见 8.4。

第一台设备就是只有自己的个人 tailnet，相当于 `org.create`。没有公开方法变化：创建在登录与首登流程内部完成。

### 8.4 签发资格与设备记录（owner 第 4 点）

新增**担保记录**（endorsement）：

- 由签发设备的 Ed25519 用户密钥签名；
- 内容绑定被担保设备的 `device`、`generation`、`keyId/publicKey`、Tailcat `masterPublic`，以及邮箱请求 id；
- 与被担保设备的自签 `DeviceEvent` 放在同一个个人空间里。

设备 D 在投影中**有效**，需同时满足：

1. D 的自签 `DeviceEvent` 为 active，且不处于冲突态（沿用现有规则）；
2. D 是起点，或者至少有一条担保记录的签发者在同一投影中有效。签发者只能在被撤销之前担保，撤销规则见下文；
3. 没有覆盖 D 当前代次的撤销记录。

**签发资格**：签发设备本身在本机投影中有效，并且本机 daemon 持有当前登录代次（未退出登录，旧代次被拒，沿用 user-cell 现有规则）。资格只由文档和本机登录状态判定，不另设角色。

**与现状不同**：这条“担保链”取代 8.1 中“必须本机批准过”的读取规则。`user.device.approve` 变成手工担保的一种入口。配对（pairing）只用于选择接收设备，本设计不改它。user-cell 设计里“设备成员身份不授予撤销他人设备的权限”一句，按 owner 裁定改为：有效设备可以签发和撤销同账号设备；签发服务授权（grant）的权限不变。

**并发签发**：

- 两台设备为同一台新设备签发：新设备只会兑换其中一份邀请。两条担保记录指向同一 `(device, generation, publicKey)`，合并后等价；未兑换的那份邀请按 TTL（≤ 3600 秒）过期。
- 为不同新设备并发签发：记录按设备分键，互不覆盖。
- 同一 device、同一代次、不同公钥：沿用现有冲突态，两者都不准入，直到更高代次修复。

**撤销之后**：

- 撤销记录由撤销方签名，覆盖被撤销设备的当前代次。同代内撤销优先，沿用现有规则。
- 撤销 X 时，撤销记录同时列出撤销方当时可见、由 X 担保、且决定保留的设备，即“保留集”。
- 由 X 担保但不在保留集里的设备变为无效，需要另一台有效设备重新担保。这样“X 被撤销前后签发了哪些设备”不依赖时钟，各设备得出同样的投影。
- X 已签发、尚未兑换的邀请：兑换方读到撤销后的投影里 X 无效，于是不接纳 X 担保的新设备。
- 互相撤销（A 撤销 B，同时 B 撤销 A）：两者都无效，其余设备不受影响。全部设备都被撤销后，下一次登录的设备成为新的起点。

### 8.5 同账号新设备入网（owner 第 3 点）

引导与 `org.request` 相同，按 tailnet → zenoh → orgfs 的顺序：

1. 新设备登录后，本机个人 tailnet 里只有自己。它经 BetterAuth 信箱发出请求：已核验的 uid 加设备公钥（`masterPublic`）。信箱按 uid 分键，组织请求按组织分键，这是**跨仓库依赖**，需要 BetterAuth 侧提供按 uid 的信箱。本稿不改任何 Cloudflare 资源。
2. 同账号任一有资格的在网设备（8.4）读到请求后：
   - 签发绑定该 `masterPublic` 与 uid 的一次性邀请；
   - 在个人空间写担保记录；
   - 在本机名册里预先登记新设备；
   - 用 `mailbox_seal` 回复。
   
   复用 `request/issuer.py` 的签发与幂等记录。
3. 新设备打开回复，向签发设备执行 Tailcat 兑换。个人模式下签发方被加为成员，不成为 authority。
4. zenoh：两台设备互为候选，redial。
5. orgfs：新设备复制个人空间，读到全部有效设备并写进本机名册。其他设备经 OrgFS 读到担保记录后各自登记新设备。新设备写入自签 `DeviceEvent`。

如果此时没有任何在网设备，请求不会有人应答。新设备保持为自己分区的起点，下次有在网设备时再合并。合并不需要额外机制：同一 tailnet id（P-1），个人空间取并集（现有规则）。

“登录后看到自己的设备”由现有的 `user.device.list` 返回投影中的设备及在线状态，不需要新方法。

### 8.6 移除设备（owner 第 5 点）：orgfs → zenoh → tailnet

- **执行移除的设备**：
  1. 写撤销记录，同步出去；
  2. 从连接集合去掉该设备的候选，并强制重建 Zenoh。与 `detach` 相同：只有显式移除才重建；
  3. 本机 `member-revoke`。
- **其他设备**：读到撤销记录后，各自按同样的顺序执行第 2、3 步。离线的设备上线后，读到文档再补做。不加队列，不加重试。
- **被移除的设备**：在线时读到撤销记录，按第 3.1 节执行 `detach`（丢弃个人空间副本、重建 Zenoh、`tailnet-forget left:true`）。离线则上线后补做。若它此后再也没有连上，其他设备已经不再接纳它，残余只在它本机。
- **公开方法**：现有方法里没有移除另一台设备的入口，所以本节**需要新增一个公开方法** `user.device.remove`（对应 CLI `mobe user device remove`）。理由：
  - 移除是用户主动的动作，必须经 daemon request 才能被 CLI 和 GUI 调用；
  - 现有的 `user.device.approve` 语义是批准，不是撤销，复用它会混淆；
  - 它是 `org.remove` 在 user-cell 上的对应物，仍然不涉及 `tailnet.*`。
  
  采用预览加确认，与 `org.remove` 相同。按 MethodSpec 正式声明（契约、错误码、生成物），不进旧方法账本（裁定 P-2）。

### 8.7 与 KP-365 的关系

KP-365：现有成员的第二台设备不能加入组织。

新路径是“设备先进个人 tailnet，组织再按 user-cell 设备记录逐代确认”：

1. 新设备 m2 经 8.5 进入成员 M 的个人 tailnet，从个人空间得知 M 已加入的组织及其公开地址。只用公开材料，不含 PSK（参见 KP-366）。
2. M 已在组织中的设备 m1 把 m2 的设备行写进组织目录（`directory/<M>/<m2>.json`），附带 m2 的自签 `DeviceEvent` 和担保链。现有作者规则已经允许 M 的主体写 M 路径下的设备行（`org_directory/models.py:338-380`）。
3. 组织 authority 的 sweep 按文档处理。M 是当前成员，设备行作者是 M，担保链能校验到 M 在本组织中已确认的设备；满足这些时，对 m2 当前代次执行 `member-announce`。不需要邀请，也不改变 M 的角色和 `addedAt`。
4. m2 从 authority 拉名册，然后 zenoh → orgfs 复制组织空间。
5. M 在个人空间撤销 m2 后，m1 更新组织目录里的设备行；authority sweep 对该代次执行 `member-revoke`。新代次（密钥轮换）需要重新确认。

组织 authority 看不到 M 的个人空间，所以第 2 步的设备行必须**自带可校验的证明**。组织目录目前是否收录各设备的 Ed25519 用户公钥，需要在实施分片 P0 读码确认；若没有，就补进成员设备行。这也是一项准入策略变化：组织准入从“仅凭邀请”扩展到“成员已确认设备的担保”（裁定 P-3）。

**KP-365 的关闭条件**（全部满足、测试先失败后通过之后改为已修，原条目保留）：

1. 现有成员 M 的设备 m1 已在根组织 O 中，M 在 m2 登录并经 m1 进入个人 tailnet。之后不需要邀请，在 m1 写入设备行后 authority 的下一次 sweep 内，m2 在 O 的根 tailnet 中成为 active。`MEMBER_CONFLICT` 不再出现，M 的角色和 `addedAt` 不变。
2. m2 能复制 O 的目录与 ACL 空间，并出现在 O 的成员设备列表中。
3. 在个人空间撤销 m2 后，O 的 authority 在下一次 sweep 内把 m2 撤销为 revoked，m1 不受影响。
4. authority 离线时，第 1、3 条在它上线后的第一次 sweep 内补做。
5. M 路径下由其他主体写入的设备行仍被拒绝，担保链校验不到 M 已确认设备的设备行不被准入。两者都有回归测试。
6. 子组织继承根组织的结果，不另行准入。

真实环境验收：

- N3：同账号两台设备，第二台登录后两边 `user.device.list` 都看到对方，个人空间双向同步；
- N4：上面 KP-365 的第 1、3 条。

两项都需要 staging 账号，到实施 P7 之前报负责人排期。

### 8.8 契约影响（实施时）

| 文件 | 变化 |
| --- | --- |
| `contract/sidecar-tailcat` | 个人模式参数；个人模式下兑换的行为；golden |
| `contract/daemon-request/openapi.json` 与声明 | 新增 `user.device.remove`（若 P-2 通过）；`user.device.list` 字段补充在线状态和来源（担保者） |
| `contract/org-network/README.md` | 现有成员设备经担保加入（8.7） |
| user-cell 存储与编解码向量（`docs/design/user-cell/storage-and-codec-vectors.md`） | 担保记录和撤销保留集的格式 |
| 跨仓库 | BetterAuth 按 uid 的信箱（8.5 第 1 步） |

### 8.9 分片计划（排在分片 0–5 之后）

每一片都先写失败测试，再实现；子会话一律用 agy。

| 片 | 内容 |
| --- | --- |
| P0 | 失败测试先行：两台隔离 daemon 同账号互不可见；KP-365 的 `MEMBER_CONFLICT`；担保记录在现规则下被拒。读码确认组织目录是否有设备 Ed25519 公钥（8.7） |
| P1 | Tailcat 个人模式：Go 实现、golden、membershiptest（与 base 对照） |
| P2 | user-cell 担保记录、撤销保留集、投影规则与编解码向量 |
| P3 | 登录时确保个人 tailnet；`resolve` 给出 personal 目标；`attach` 的个人路径 |
| P4 | 按 uid 的信箱请求、签发与兑换；`user.device.list` 补充字段。**前置项**：BetterAuth 侧提供按 uid 分键的信箱，实施到本片之前报负责人协调 |
| P5 | `user.device.remove` 与倒序移除，被移除设备的自我 `detach` |
| P6 | 组织按设备行逐代确认（8.7），关闭 KP-365 |
| P7 | 契约与文档收尾；staging 验收 N3、N4 先报负责人排期 |

### 8.10 评审裁定（2026-12-11）

- **P-1**：个人 tailnet id 用 user cell 的 cellId（由 uid 确定）。
- **P-2**：批准新增公开方法 `user.device.remove`，按 MethodSpec 正式声明（契约、错误码、生成物），不进旧方法账本。
- **P-3**：批准 8.7 的 KP-365 方案，按 8.7 的 6 条关闭。
- **P-4**：批准 Tailcat 个人模式（每台设备自为 authority，daemon 按 user-cell 投影本机 announce/revoke，无租约），这是“任一设备可签发”的直接推论；Go 侧改动先写失败测试。
- 第 3.1 节的修订（只有显式 `detach` 才强制重建 Zenoh）获同意。
- 按 uid 分键的 BetterAuth 信箱是 P4 的前置项，实施到 P4 之前报负责人协调。

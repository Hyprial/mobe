# 网络成员统一与退组断网设计（2026-12-11）

状态：2026-12-11 评审通过，方向与五点均已批准，裁定见第 7 节；本稿不含实现。基线：dev `e666059adf`。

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
| 隔离 home、未加入任何组织的单机 daemon：连接集合为空、`membership-status` 无 tailnet | UNKNOWN | 本稿阶段未执行；列为实施分片 0 的第一项（隔离 home/socket/端口，不碰日常 daemon） |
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

- `_redial_forwarding` 只在出现新端点时才重建会话，单纯删除端点不会重建。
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
- `kind="personal"` 时，`tailnetId=None`，网络操作是空操作。由于 1.1 的结论（不存在个人 tailnet），这里只占位。本设计不新建个人 tailnet；如果需要，另开设计，届时只需改解析数据。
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
3. **关闭 Zenoh 连接。** 调用 `detach` 的 zenoh 一步：从连接集合里去掉该 tailnet 的候选，然后**强制重建**共享会话。现状下删除端点不会重建，需要补上。连接集合变空时关闭会话。
4. **清理本机的 Tailcat 成员关系。** 调用 `detach` 的 tailnet 一步，发 `tailnet-forget {operationId, tailnetId, left: true}`。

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
- authority 离线时，leave 记录留在 OrgFS 中。authority 上线后，`forwarding.py` 的节流 sweep 照常读到它并补做，不需要额外机制。
- `RemovalJournal` 是 operator 移除已有的持久日志，这里复用它，不新增。
- 本人设备的 `SELF_REVOKE_REFUSED` 不变：authority 不会处理自己发出的 leave。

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

D3 保存在 `backup/org-d3-kp260`。它的专有提交是 `483289e193` 和 `8fffb0e51e`，约 1091 行，涉及 18 个文件。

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
3. authority 离线时，退出的成员照常完成；authority 上线后的第一次 sweep 补做第 2 条。
4. 退出子组织、或该 tailnet 仍被本机其他组织使用时，网络不变（`tailnetUnchanged: true`），回归测试保持绿色。
5. 3.1 的残余情形（publish 时没有任何对端在线）不属于 KP-372 的关闭范围，已另登为 KP-373（不修，按设计接受），规避是 authority 执行 `org.remove`。

真实环境的双设备验收 N1/N2（N2：退组后对端不可达，authority 端 revoked）在 staging 上执行，结果按 PASS / FAIL / BLOCKED 报告。

## 6. 实施分片（批准后）

每一片都先写失败测试，再实现。

| 片 | 内容 |
| --- | --- |
| 0 | 隔离单机实测（1.3 第一行）；用失败测试钉住"根组织 leave 永不完成"和"删除端点不会重建" |
| 1 | 边车 `tailnet-forget left`：Go 实现、golden、membershiptest（与 base 对照） |
| 2 | 网络成员接口：`resolve` / `attach` / `detach` / `revoke`；把 join 与 operator 移除现有的网络步骤迁到该接口，行为不变 |
| 3 | 退组的四步编排与契约（3.1、3.3） |
| 4 | authority sweep 按文档完成根组织 leave（3.2） |
| 5 | KP-372 更新；staging 验收 N1/N2 交给负责人排期，实施到本片之前先报排期 |

## 7. 评审裁定（2026-12-11）

1. 删除 `org-leave-notice`：leave 记录经 OrgFS 送达后，它是重复机制。
2. 3.1 的残余情形登记为 KP-373，状态"不修，按设计接受"，规避是 authority 执行 `org.remove`。
3. 新参数用 `tailnet-forget` 的 `left: true`，不做枚举。目前只有这一种含义，需要第二种时再改。
4. personal kind 保持空操作，本设计不新建个人 tailnet；如果需要，另开设计。

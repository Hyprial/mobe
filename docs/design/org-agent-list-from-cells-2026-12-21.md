# 组织的 Agent 清单以 agent cell 文档为准

当前状态：未实现

2026-12-21 · #1685（父议题 #1684）· 实现：S1 #1686、S2 #1687、S3 #1688、S4 #1689、S5 #1690 · 决策：[组织的 Agent 清单](../reference/decisions.md#d-org-agent-cells)

负责人 2026-12-21 裁定（协调者转达）：「以那组 Agent 文档为准，去掉单独发布的清单」。

本文的代码位置以 `dev@a263561f6dc` 为准。除 `docs/` 和 `gui/` 开头的以外，路径都相对于 `src/mobe/core/`。现状来自代码阅读，没有启动 daemon 复现；没有核实的事项列在 §9。

## 结论

- **清单是什么。**组织目录空间里的 `cells/agent/<c.id>.json`，每个 Agent 一份。`directory/people/<成员>/agents-<设备>.json`（下称旧清单）停用。
- **读者不改接口。**今天全部读者都经过同一个函数。只换它的数据来源，`targets` 的字段不变。
- **谁能写。**只有本机登记表里有这个 Agent 的设备，才能写入、撤下或退役它的 cell。
- **怎样相信别人的 cell。**从组织目录空间的 owner 出发，核验 owner 写的 org cell，由它得到「成员 uid → 写者」的对应关系。这个关系只在该空间内有效。
- **分两步发布。**版本 N 同时写 cell 和旧清单，以 cell 为准，旧清单只用来核对旧格式的 cell；以后的版本 M 停写旧清单，并把 agent cell 改存为 `atomic_json`。

## 1. 现状

同一件事有两份记录，由不同的代码在不同的时间写：

| | agent cell | 旧清单 |
|---|---|---|
| 写入 | 登记器 → cell 运行时，写到每个有效组织（`domain/cells/runtime/agents.py:172`，`runtime/mirror.py:124`） | 目录定期发布和排除设置变更时（`domain/cells/kinds/org/network/member_agents/__init__.py:178`） |
| 其他成员 | 用不上。写者绑定固定为空，结果是 `authority-unbound`（`app/composition/cells/wiring.py:196`、`:238`，`domain/cells/codec.py:181`）；即使有绑定，他人的 subject cell 也会被丢弃（`runtime/service.py:615`） | `targets`、群席位和私信准入都读它 |

旧清单按本机登记表和排除设置生成，cell 要成为清单，也必须遵守同样的条件（§2）。此外还有四点：

1. **cell 里缺少设备。**旧清单每行有 `agentId`、URI、名称、owner 和设备。cell 的设备只能从 `harness` 成员的 URI 看出，而用户 Agent 和已断开的外部 Agent 没有这个成员。
2. **同一 owner 的多台设备共用一个 authority。**它们会把彼此的 agent cell 当成本机的（`_merge` 在 `runtime/service.py:598`，`_requeue_missing_copies` 在 `:643`），而登记表和排除设置只在持有 Agent 的设备上。必须规定由谁写。
3. **已有的登记不会更新。**`ensure` 遇到已有的 cell 直接返回（`runtime/service.py:225`），新增的字段要另外补写。
4. **他人的 cell 不能放进现有索引。**适配器路由（`domain/cells/adapter_routing/index.py:173`）和发送目标（`app/application/messaging/inbox_surface/send_targets/user.py:193`）会遍历索引中的全部 agent cell，不看属于谁。

## 2. 文档内容与写者

### 2.1 字段

agent cell 新增参数 `agent.device`，值是持有该 Agent 的设备 id。现有解码器只拒绝 agent cell 中 `org.` 开头的参数，所以旧版本能读带有它的文档。

| 清单字段 | 来源 | 核对依据 |
|---|---|---|
| `agentId` | `binding` 的 subject 值 | 解码时重新派生 `c.id`，与文件名一致 |
| owner | 文档写者 | §3 的绑定，并且是该空间的当前成员 |
| 设备 | `agent.device`；旧版写的 cell 没有它，取 `harness` 成员 URI 或旧清单的行 | `directory/devices/<owner>/<设备>.json` 存在 |
| URI | 由 owner、设备和 `agentId` 拼出 | 有 `harness` 成员时，其 URI 必须相同 |
| 名称 | `name` | 只作显示 |

清单只向外给出这几个字段。用户 Agent 和主 Agent 与今天一样列出，不增不减。

### 2.2 只有持有设备能写

「持有」指本机 Agent 登记表里有这个 Agent；已由本机退役、还没有写出的 cell 也算本机持有，直到写完。cell 运行时按下表处理 agent cell：

| 情况 | 动作 |
|---|---|
| 本机持有 | 写入 §2.3 允许的空间。缺少 `agent.device` 或与登记记录不符时，以登记记录为准更新 |
| 同一 owner 的另一台设备持有 | 只读，不补写，不撤下，不退役 |
| 登记表读取失败 | 本轮不对 agent cell 做任何写入，稍后重试。读取失败不能当成「没有 Agent」 |

这条规则也保证每份 agent cell 同时只有一个写者。S5 选用 `atomic_json` 以此为前提。

### 2.3 排除设置

写入空间等于「本机所在的有效组织空间」减去「排除了该 Agent 的空间」。`OrgAgentExclusionStore` 已经按目录空间 id 记录排除设置，继续由它决定，不另建一份。

- **首次写入和补写都要核对。**新加入组织时的补写走同一判断。
- **设置排除后，撤下该空间里的文档，不写退役记录。**退役是整个 cell 的最终状态，而排除只针对一个组织，并且可以取消。取消后重新创建文档。
- **撤下只适用于本机持有、并且核验通过的文档。**现有规则「不删除、不改写不可采信的文档」不变。`CellMirror` 为此增加一个带版本条件的撤下操作，对应存储端口的永久删除。
- **排除设置读取失败时不写入**，保持待写状态并重试。
- **迁移落地时先有排除设置，再写 cell。**目标端先生成登记行，随后才采用随包带来的排除设置（`engine/transfer/landing/registry.py` 的 `_adopt_carried_org_exclusions`）。落地完成之前不得写这个 Agent 的 cell。
- **生效范围。**撤下会随同步传到各成员的设备。离线设备要到下次同步才更新。撤下不能收回成员此前已经读到或另存的内容，界面和文档都不应作此承诺。

### 2.4 销毁与退役

销毁成功后，持有设备退役该 cell。退役记录只保留身份、`agent.device`、修订号和 `retired`，清空成员和其他参数。

- **钩子放在登记表的变更处，**不放在各个调用点。今天的 IPC 销毁和 PAC 回收都经过 `_destroy_agent`（`app/application/actors/agents_admin/destroys.py:258`），迁移的源端清理和落地失败的回退则从别的路径到达登记表。
- **迁移不需要特殊处理。**目标端会生成新的 `agentId`，也就是一份新的 cell（`contract/agent-teleport/README.md`「铸造新 incarnation」）。源端清理按普通销毁退役旧 cell。
- **OrgFS 不可用时，**退役先进入本地缓存，恢复后写出。
- **中断后补做。**销毁已经提交、退役还没有记下时 daemon 可能退出。启动核对时，如果一份**尚未退役**的 cell 属于本机设备，而登记表里没有这个 Agent，就撤下它的文档，但不退役。登记表也可能是从较早的备份恢复的，撤下可以恢复，退役不能。
- **退役记录只写到已有该文档的空间，**不补写到新加入的组织。

## 3. 核验其他成员的 cell

### 3.1 绑定从哪里来

cell 的 authority 是 `user:u.<sub>`，文档写者是 `user:<username>`。读者需要知道二者的对应关系，而且不能采信 agent cell 自己的说法。对每个组织目录空间 S，按以下顺序得出：

1. 从本机的空间信息取得 S 的 owner。它决定谁是成员，是这条信任链的起点。
2. 在 S 中找到绑定该空间的 org cell。以下各项都必须成立：
   - 写者只有 S 的 owner；
   - `c.id` 能由它的 authority 和 S 的 id 重新派生，`org.directorySpace` 等于 S；
   - `org.issuer` 与本机相同；
   - `org.members` 中 authority 对应的用户名就是 S 的 owner；
   - 本机 uid 对应的用户名与本机登录身份一致。
3. 从 `org.members` 逐条取得「uid → 用户名」，只保留用户名在 S 当前成员表中的条目。

任何一项不成立，或者出现两份都符合的 org cell，S 就没有绑定。uid 与用户名必须一一对应。

`codec.py` 现在写明绑定「只来自本机事实，绝不来自文档」。本设计收窄这句话：绑定不得来自**待核验的文档**，可以来自只有 S 的 owner 写过的 org cell。

**为什么不用私信名册。**`read_dm_roster` 每次都要经网络向组织的权威设备读取，放进 5 秒一轮的核对或 `targets` 会让清单在权威设备离线时消失。私信准入仍照旧读取它，本设计不放松那里的检查。

### 3.2 绑定按空间划分

`WriterBindings` 今天是一张全局表。改为按空间查询：`writer_of(space_id, authority)`。这样，一个组织的 owner 只能影响自己组织里的对应关系；某人离开组织 A 但仍在组织 B 时，他在 A 中的 cell 不再通过核验。

绑定变化时，丢弃该空间已记住的拒绝结果并重新核验。沿用现有的 `forget_rejections` 做法，范围缩小到空间。

### 3.3 核验后的行单独存放

新增一份只读视图：空间 → Agent 行，包含本机和其他设备的 Agent。它在 cell 运行时扫描时更新，只存在内存中，重启后从本地副本重建。现有扫描会跳过版本未变的文档，所以重启后的第一轮必须为视图读一遍，不能沿用跳过规则。

- **他人的 cell 只进入这份视图，不进入 `CellRuntime.index()`。**适配器路由、发送目标和 cell actor 的行为因此不变。
- 视图按「空间 + 文档节点」记录。同一 `agentId` 出现两份都通过核验的行时，两份都不列出，该组织标为 `partial`，与今天对重复 id 的处理相同。
- 每次读取时重新查成员表和设备目录，不缓存。移除成员或设备后立即不再列出。
- cell 内容的变化最多晚一轮扫描（目前 5 秒）进入视图。

`_published`（`app/application/messaging/direct_users/peer.py:120`）用清单决定是否接受 Agent 私信，所以清单也是准入依据：空间扫描失败时该组织为 `unavailable`，不给出任何行，私信准入随之拒绝。

cell 运行时没有组成，或第一轮扫描还没有完成时，视图不可用。版本 N 按旧清单列出并标为 `partial`；版本 M 没有旧清单，组织为 `unavailable`。

### 3.4 写入归属

旧清单所在的 `directory/people/` 由复制层在应用更新时检查写入归属。清单改为 agent cell 之后，`cells/agent/` 采用同等强度的规则：文档及其目录项只接受原写者的改动，空间 owner 可以清理。归属有冲突时，持有设备仍能写入，读者仍能找到通过核验的那一份。

读者端的核验继续保留。尚未升级的设备不执行新的复制规则，只有读者端核验对它们有效。

## 4. 读者

读者都不直接读文件，而是经过 `chat_directory_for_app`（`member_agents/__init__.py:218`）。S1 替换它里面的 `MemberAgentDirectory.list`（`:100`）。

| 读者 | 位置 | 改动 |
|---|---|---|
| `targets` | `app/application/messaging/status/views.py:595`、`:630` | 换数据来源，字段不变 |
| 私信准入、收件人解析 | `app/application/messaging/direct_users/peer.py:120`、`:161`、`:292`、`:352` | 不改，经上一行得到新来源 |
| 本人设备间的历史修复 | `app/application/messaging/direct_users/owner_history.py:46`、`:49`、`:92`、`:119` | 不改 |
| 本人设备间的交换 | `app/application/messaging/direct_users/owner.py:103`、`:241`、`:284` | 不改 |
| 群席位 | `app/application/messaging/inbox_surface/groups/remote/seats.py:19`、`:85` | 不改，见 §8 |
| CLI `message targets` | `src/mobe/cli/commands/message/observe/targets.py:83` | 不改 |
| MCP | `edge/api/mcp/server.py:335` | 不改 |
| Lark 适配器 | `edge/adapters/platform/lark/worker/daemon_link.py:287` | 不改 |
| GUI 组织页、聊天目标 | `gui/src/features/org/impl/domain/live-source.ts:513`、`gui/src/app/capabilities.tsx:167` | 不改 |
| 手机入口 | `edge/api/request_catalog/mobile/admission.py:61` | 不改 |

`member_agents/__init__.py:271` 的 `chat_targets_for_app` 没有找到调用者，S1 删除。

旧清单的写入点在版本 M 全部删除：`member_agents/__init__.py:178`、`domain/cells/kinds/org/network/ipc.py:797`、`domain/cells/kinds/org/cell_actor/actor.py:668`（在 `:692` 和 `:717` 调用）。定期触发它的 `app/application/netendpoints/forwarding.py:713` 还负责发布设备记录，保留。

### `orgDirectoryStatus`

三个取值不变，判断依据改变：

| 值 | 条件 |
|---|---|
| `unavailable` | 空间、成员表、设备目录读取失败，cell 扫描失败，或版本 M 中视图不可用 |
| `partial` | 没有绑定；当前成员的文档未到齐或未通过核验；出现重复 id；某台设备一份 agent cell 都没有；没有其他在线副本可核对 |
| `ok` | 以上都没有 |

旧清单用空列表表示「这台设备没有 Agent」。改用 cell 后，「没有 Agent」和「还没有同步到」看起来一样，所以一律报 `partial`，不把未知当成空。每台设备通常都有用户 Agent，这种情况应当少见。代价是：一台设备对某组织排除了全部 Agent 时，该组织会一直显示 `partial`，今天则是 `ok`。

## 5. 文档格式

agent cell 今天按纯文本存储，两边同时修改时会按字符合并。CRDT 审计实测：两台设备同时把修订号从 6 改为 7，合并结果是 77，文档仍能通过解码和核验。

- **改用 `atomic_json`，不用逐字段的 map。**按 §2.2，一份 agent cell 只有一个写者，不需要合并两边的字段。`atomic_json` 整份取一边，不会拼出谁也没写过的内容。
- **持有设备要能纠正较低的修订号。**看到修订号低于自己的副本时要重新写入，不能像现在这样忽略。
- **分两步。**v0.5.6.2 读不了 `atomic_json`，存储层也不允许把它改回文本。版本 N 两种都能读，仍写文本；版本 M 才写 `atomic_json`。
- **转换由持有设备完成。**内容不变也要转换一次。只转换自己持有的 agent cell。

其他种类的 cell 不在本文范围，由 CRDT 审计的后续切片处理。两者都改 `runtime/mirror.py` 和 `runtime/service.py`，格式改动应由同一个 PR 或同一个负责人完成。

## 6. 迁移与新旧并存

### 6.1 版本 N：两份都写，以 cell 为准

不能简单地「有 cell 就用 cell」。旧版设备也写 cell，但没有执行 §2 的规则。读者也无法从文档看出是哪台设备写的：作者记录只到用户，不到设备，cell 里的参数又可能被同一 owner 的旧版设备原样带走。

能可靠区分的是**存储格式**：版本 M 之前的 daemon 都只以文本写 agent cell，存储层也不允许把 `atomic_json` 改回文本。所以：

- **文本格式的 cell** 可能来自旧版，要用该设备的旧清单核对。版本 N 及更早的设备都在写旧清单，核对总有依据；
- **`atomic_json` 格式的 cell** 只能来自版本 M，不需要旧清单。

对每个 Agent 依次判断：

| 看到的情况 | 是否列出 |
|---|---|
| cell 已退役 | 不列出，即使旧清单里还有 |
| cell 通过核验，`atomic_json` 格式 | 列出 |
| cell 通过核验，文本格式，旧清单里也有 | 列出 |
| cell 通过核验，文本格式，旧清单里没有 | 不列出。该设备的旧清单尚未到达时，状态为 `partial` |
| 没有通过核验的 cell，旧清单里有 | 按旧清单列出，状态为 `partial` |

因此在版本 N，新建的 Agent 要等 cell 和旧清单都到齐才算完整，时延与今天相同。最后一行保证升级期间清单不会变短，例如 org cell 尚未同步、无法得出绑定时。

读者需要知道文档的存储格式，S1 在 `read_text_snapshot` 的结果中增加这一项。

设备升级到版本 N 后，登记器首次核对时给本机持有的 cell 补上 `agent.device`，并按 §2 核对已有的文档。**S2 和 S3 必须随版本 N 发布**，否则版本 M 去掉旧清单后，没有别的依据可以核对。

### 6.2 版本 M：只剩 cell

前提是受支持的最低版本不低于 N。满足后，以下各项在同一版本完成：

1. agent cell 改写为 `atomic_json`；
2. 停止写旧清单，每台设备在自己的 cell 全部转换后删除自己的那一份。留下不再更新的清单，会让旧读者一直看到过期的结果；
3. 版本 M 仍按上表读取版本 N 设备的文本 cell 和旧清单。等受支持的最低版本不低于 M，再删除后三行的判断和旧清单的读取代码。

低于 N 的设备此后看不到新的清单，组织状态为 `partial`。

### 6.3 降级

- 从 N 退回旧版：旧清单一直在写，读者不受影响。旧版不执行 §2 的规则；再次升级后由首次核对恢复一致。
- 从 M 退回 N：N 能读 `atomic_json`，但以文本写入会被存储层拒绝，cell 停留在待写状态。因此 N 遇到已是 `atomic_json` 的 agent cell 时，要按原格式写回。

## 7. 契约与文档

| 项目 | 影响 |
|---|---|
| `targets` 的请求与响应字段 | 不变 |
| `orgDirectoryStatus` | 取值不变，`partial` 的条件变化。S1 同步请求目录说明、`contract/daemon-request/README.md` 和 OpenAPI |
| agent cell 文档 | 新增 `agent.device`，`schema` 仍为 `mobe-cell/v1`。S2 在 `contract/identity/` 新增 agent cell 契约，写明字段、写者和退役记录的形状 |
| `cells/agent/` 的写入归属 | S4 写入同一契约 |
| 旧清单 | 没有独立契约。版本 M 更新[原设计](org-member-agent-directory-2026-11-18.md)的状态行 |
| `GLOSSARY.md` | S2 增加「组织 Agent 清单」，写明它就是 agent cell 文档的集合 |

## 8. 切片与顺序

| 切片 | 内容 | 主要文件 | 依赖 |
|---|---|---|---|
| S1 #1686 | 按空间绑定、核验视图、读者切换（含 §6.1 的判断） | 新包 `domain/cells/org_agents/`；`member_agents/__init__.py`；`codec.py`、`ports.py`；`mirror.py`、`service.py` 的读取部分；`wiring.py` 的一处接线 | #1654 |
| S2 #1687 | `agent.device`、持有设备规则、排除与撤下 | `runtime/agents.py`；`mirror.py`、`service.py` 的写入部分；`app/composition/cells/agents.py`；`cell_actor/actor.py` 的排除操作 | S1、#1665 |
| S3 #1688 | 退役、中断后补做 | Agent actor 的销毁事件；`service.py` 的 `retire` | S2 |
| S4 #1689 | 写入归属规则 | `edge/adapters/storage/replicated_spaces/membership/`；`domain/cells/kinds/org/org_directory/models.py` | 可与 S1 并行；与 #1633、#1667 协调 |
| S5 #1690 | `atomic_json`，停写旧清单 | `mirror.py`、`service.py`；`member_agents/`；`network/ipc.py`、`cell_actor/actor.py` | 版本 N 已发布，且 §6.2 的前提成立 |

S1 可以单独合入：文本格式的 cell 仍要求旧清单里也有，结果不会比今天多。

**与登记器改造（#1665）不重叠的办法。**#1665 决定登记器**何时**处理**哪个** Agent，本设计决定处理时**写什么、写到哪里**。

- S1 不改 `app/composition/cells/agents.py`。#1654 也改 `wiring.py`，所以 S1 在它之后，只加一处接线。
- S2 和 S3 在 #1665 合入后开始。新逻辑放在 `domain/cells/runtime/` 和新包里，`agents.py` 只增加调用。`app/composition/cells/` 已有 7 个文件，达到目录上限，不能再加。
- #1665 会让 `destroy` 事件带上 Agent 名。S3 使用同一事件，不另设通知。
- #1665 用 `registration_key` 判断是否需要处理。S2 要把设备和排除设置的变化算进去，否则这些变化会被跳过。排除设置变更时直接点名该 Agent，不触发全量核对。

**与群的关系。**负责人 2026-12-21 裁定，跨 owner 的群成员改为对等的 CRDT 副本，由 #1681 设计。本文不设计群席位：

- #1681 合入前，`seats.py` 继续经 `targets` 读取，行为不变；
- #1681 若需要「某组织有哪些 Agent、属于谁、在哪台设备」，应使用 S1 的核验视图，不要再读旧清单，也不要另写一份核验；
- 群的空间不是组织目录空间，§3 的绑定不能直接用于群文档的写者。

## 9. 验收

每项都要有先失败再通过的测试。跨成员的场景使用两个以上真实的 `LocalOrgFs` 节点。

| # | 场景 | 期望 | 切片 |
|---|---|---|---|
| 1 | 成员 A 读成员 B 的 agent cell，B 的设备离线 | 列出 B 的 Agent | S1 |
| 2 | authority 没有绑定、写者不符、org cell 不是空间 owner 所写 | 不列出，状态 `partial` | S1 |
| 3 | 成员离开组织 A，仍在组织 B | A 中立即不再列出，B 中不变 | S1 |
| 4 | 读到他人的 agent cell | 适配器路由和发送目标的结果不变 | S1 |
| 5 | 同一份数据分别经旧清单和 cell 读取 | `targets` 的行逐字段相同，包括用户 Agent 和已断开的外部 Agent | S2 |
| 6 | 组织扫描失败、视图尚不可用时收到该组织的 Agent 私信 | 扫描失败时拒绝；视图不可用时按 §3.3 处理 | S1 |
| 7 | 创建前已排除；创建后再排除；取消排除；排除后加入新组织；带排除设置的 Agent 迁移落地 | 被排除的空间里没有该文档，对端同步后也没有；取消后恢复 | S2 |
| 8 | 排除设置读取失败、登记表读取失败 | 不写入，也不撤下或退役任何文档；恢复后补上 | S2 |
| 9 | 同一 owner 的第二台设备在另一个组织 | 不替第一台设备写入 | S2 |
| 10 | 销毁，分别经 IPC 和 PAC 回收 | 每个原有文档的空间都有退役记录，成员和参数已清空；新加入的组织没有 | S3 |
| 11 | 销毁时 OrgFS 不可用；销毁提交后 daemon 立即退出 | 恢复后不再列出 | S3 |
| 12 | 迁移成功；落地失败后回退 | 成功时源端 cell 退役，目标端是新的 cell；失败时目标端不留下可列出的 cell | S3 |
| 13 | agent cell 的写入归属不符或有冲突 | 不符的改动不被接受；持有设备仍能写入，读者仍能读到通过核验的一份 | S4 |
| 14 | 版本矩阵：旧版写 / N 读、N 写 / 旧版读、N 与 M 互读，以及同一 owner 的旧版设备与 N 设备并存 | 符合 §6，已排除或已销毁的 Agent 不因混用版本重新出现在 N 和 M 的清单里 | S2、S3、S5 |
| 15 | 文本文档转为 `atomic_json`；对端留下较低的修订号 | 内容不变；持有设备重新写入 | S5 |
| 16 | 10 个与 1000 个未变化的 agent cell | 空闲一轮读取的文档数都为 0 | S1 |

合入前运行 CI 的完整门。版本 N 发布前，用隔离的两个账号和真实 Tailcat 走一遍第 1、7、10、12 项。

### 尚未核实

- **永久删除在对端的效果。**代码会删除目录项和内容文档，但对端是否同时清除内容没有实测。S2 先写第 7 项测试；若对端仍保留内容，要先在存储层解决，不能只隐藏目录项。
- **已有组织的 org cell 是否都写有完整的 `org.members`。**缺失时，版本 N 由旧清单补足。进入版本 M 前必须查明，否则这些组织的清单会变短。
- **历史遗留文档的数量。**升级后首次核对会撤下已销毁 Agent 的旧文档，没有读取过真实 home，规模未知。
- **「`partial` 应当少见」是推断。**S1 用真实组织的数据形状确认。

## 10. 未采用的方案

- **把 Agent 写进 org cell 的 `members`。**该名单上限 64，只有组织 owner 能写，每次创建 Agent 都会变成 owner 的一次写入；设计也规定组织成员是人。
- **只按文档写者认定 owner，不查 uid。**与旧清单的强度相同，但 cell 声明的 authority 就没有人核对，以后用它作判断会出错。
- **排除时写退役记录。**会使该 Agent 在所有组织里失效，而且不能恢复。
- **用配置开关切换读取来源。**存储格式已经能逐份区分新旧写者，不需要开关。
- **用 `agent.device` 或修订号区分新旧写者。**同一 owner 的旧版设备会原样带走这些内容，不可靠。

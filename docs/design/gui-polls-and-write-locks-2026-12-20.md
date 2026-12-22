# GUI 剩余轮询改为订阅，会话写入去掉全局锁

当前状态：部分实现（#1542、#1543、#1544、#1545、#1546、#1547；未实现：§A.5 共用探测与 GUI host 锁外调用，负责人 2026-12-22 批准）

2026-12-20 · #1541（父议题 #1540）· 设计已合入（#1549），#1542、#1543、#1544、#1545、#1546、#1547 已实现，#1550 实现中（目录安全重读待验收后删除）；2026-12-21 按实现与实测修订，§A.3 随 #1655 再次修订，§B.5.1 提交结果规则由 #1550 新增（随 #1633 实现） · 决策：[轮询改订阅](../reference/decisions.md#d-gui-push-polls)、[会话写锁](../reference/decisions.md#d-conversation-write-lock)

负责人 2026-12-20：「三个轮询按你的建议去改，那两把锁看起来都可以按照 CRDT 的方法去掉？」本文先回答这个问题，再给出改法和切片。

## 结论

- **轮询：**session 状态 1 s、Agent 目录 2 s 两个浏览器轮询，以及 host 每请求一次的 `ping` 探测，都改为由现有 `daemon.subscribe` 流驱动。host 每 0.5 s 一次的 principal watcher ping 也在流健康时停止。新增一个公开帧类型 `agents`，不新增 `session` 帧，也不新增错误码。
- **两把锁不能都去掉。**CRDT 合并让写入**不需要排序**，但每个内存中的 pycrdt Doc 和每个 space 的提交日志仍然只能**一次一个写者**。
  - 全局 `_FILE_LOCK` 可以去掉，改为按会话的锁。
  - space 的单写者不能靠 CRDT 去掉。每条消息写入都同时改该 space 共享的 tree Doc，并经同一个 `batch.pending` 提交。另外，消息写本来就不在调用线程上取 `authority_lock`。
- **不同会话的并发写延迟不能靠换锁改善。**调用方采样显示，space 的唯一写者被调用线程上的读取饿住，其中大部分读取来自每条消息重复做的归属解析。先减少这些读取（G0、G5、G2），再换成按会话的锁，最后做批量提交（G1）。目标是数值：同一 space 内 N=20 的 p50 不超过 N=1 的 3 倍（§B.5）。只换锁达不到，实测还可能变慢（§B.6）。

## 现状证据

取自 2026-12-20 群聊延迟复测（`57ca22e4e7`，macOS arm64，reference-abi，隔离 home）：

- **空闲 90 s 可见页面：**`/daemon/session/status` 89 次（间隔 p50 1006 ms），`agent.list` 42 次（p50 2077 ms），`conversations.history` 0 次。
- **host 每请求探测：**host 侧 `refresh` 在发帖路径上 p50 3.6 ms。空闲窗口内 p50 26.5 / p95 550 ms（n=58，高负载）。
- **并发写（F）：**N 个 Agent 同时向**各自不同**的群 `message.send`，N=1/5/20 时 IPC 往返 p50 为 18.8 / 98.5 / 562 ms（load 26–36）。`GroupLog.append` p50 从 5.1 ms 升到 359 ms。
- **(F) 锁等待采样：**N=20 时在途样本 54.9% 停在 `_FILE_LOCK`，35.9% 停在 `document/model.py:287` 的 `authority_lock`，5.3% 停在 `space_state.py:489` 的 `waiter.done.wait()`。
- **native 后端（2026-12-20 补测，release 构建，load 19–61）：**N=20 的锁等待样本为 `_FILE_LOCK` 52.4%、`authority_lock` 38.5%、`done.wait` 6.0%，与 reference-abi 的 54.9 / 35.9 / 5.3 一致，排队点在 native 上复现。两种后端谁更快没有稳定结论：交换运行顺序后快慢反转（native 1054 与 473 ms，reference-abi 431 与 1267 ms）。
- **范围：**以上只覆盖 Agent 群消息，不含人类发帖与 1:1。机器负载会改变绝对值，所以本文只依赖量级和比例。

## A. 轮询改为订阅

### A.1 现在的四个轮询

| 轮询 | 位置 | 检测什么 |
|---|---|---|
| 浏览器 `session/status`，1 s | `gui/src/app/backend/session-watch.ts:76-113` | 会话失效（换绑、过期、别处登出）；同时承担延后的目录握手和恢复重试 |
| 浏览器 `agent.list`，2 s，每个使用方各一个 | `gui/src/features/agents/impl/api/use-agent-directory.ts:65-67` | Agent 增删改、启停、在线 |
| host 每请求 `ping{catalogReadiness}`，serving 时再加 `onboarding.status` | `request_http/server.py:477-489`，`kernel/impl/ipc/gui_host.py:389-434` | daemon 版本、节点、owner、epoch、阶段、就绪 |
| host principal watcher，0.5 s | `kernel/impl/ipc/gui_host.py:148,311-337`，`request_http/bootstrap/gui.py:198` | owner 变化（换绑） |

- 前两项 `session/status` 由 host 在内存中回答，不访问 daemon（`contract/gui-session/README.md:148`）。
- 后两项每次都是 IPC，并且在 `GuiRuntimeHost._lock` 里执行。这把 RLock 同时包住每个业务 IPC 调用，所以空闲轮询会排在慢业务调用后面。**推断：**这是空闲 `refresh` 长尾的候选原因，未拆分，记 UNKNOWN。

### A.2 会话监视（#1542，无契约变化）

已有的流已经覆盖要检测的事件：

- **daemon 重启：**流 EOF，浏览器约 250 ms 后重连，新 `reset(open)` 携带新 epoch，`observeCatalog` 触发过渡。
- **换绑：**request_http 在 0.25 s 内因绑定变化关闭流（`streams/__init__.py:139`）。重连时旧会话已被撤销，结果为 `refused`。
- **缺口：**`refused` 或流结束今天只通知聊天页（`connection.ts:238`），不通知 `session-watch`。

改法：

- `createHistoryWatcher` 增加 `ended(reason)` 回调。任何流结束（`refused`、`disconnected`、终止性 `catalog`）以及页面回到前台时，读一次 `session/status`。同一节拍内的多次触发合并为一次读取。
- **按状态结果决定下一步：**
  - `current:true`：流仍应存在，按现有退避（250 ms 起，上限 15 s）重开，`refused` 也一样。`refused` 可能来自容量已满或 host 暂时拒绝，不能让流就此停止。连续 `refused` 时每次重开前都先读一次状态，不超过退避节奏。
  - `current:false`：进入会话恢复，不再重开旧流。
  - 状态读取本身失败（网络错误、5xx、超时）：不判定会话失效，也不进入恢复；按 `disconnected` 处理，沿用同一退避重开流，并在下次重开前再读一次状态。连续失败一直按退避上限 15 s 重试，页面显示更新中断提示。
- `catalogChangePending` 的握手改为在触发请求的回执之后立即排队（0 ms 定时器），不再等下一个 1 s 节拍。这保留「先交付回执再握手」的顺序。
- 恢复期间（`recovery` 已设）保留 1 s 重试，截止时间仍为 30 s。会话过期原用 `expiresAt` 定时器；2026-12-21 起会话[不按时间过期](../reference/decisions.md#d-gui-session-no-expiry)，该定时器已删除。
- 没有流能力（`watchHistory` 缺失）时保留 1 s 轮询。[变更订阅设计](gui-sse-2026-12-18.md)只禁止为历史恢复两秒轮询，不涉及会话监视。

**不新增 `session` 帧。**换绑时必须先断旧流，旧主体不得收到新绑定的任何信息（[变更订阅设计](gui-sse-2026-12-18.md) §2）。关流加一次 `session/status` 读取已经给出同样的结果。

### A.3 `agents` 帧（#1543，契约变化）

`daemon.subscribe` 的结果 `oneOf` 增加第四种帧，字段与 `catalog` 相同，只是提示，不带行数据、Agent 标识或凭据：

```json
{"type":"agents","seq":3,"epoch":"e2","phase":"serving"}
```

- **不终止流**（`catalog` 终止并强制重握手，所以不能复用）。
- **合并：**每个订阅一个 `agents` 脏标记，像 `history` 一样在下一次唤醒时最多发一帧。
- **订阅方显式请求才发（2026-12-21 修订）：**`daemon.subscribe` 增加可选布尔参数 `agents`，默认 `false`。只有带 `agents: true`、且走可调用 `agent.list` 的桌面 IPC 路径的订阅收到该帧。host 的内部订阅只用帧判断流是否存活，有心跳就够，所以不请求 `agents`（2026-12-21 修订）。手机 `mobile/stream` 不论参数一律为 `false`，bootstrap（无 owner）的 hub 不接 Agent 变更源。
  - 原因：桌面 GUI 的解码器同样严格，遇到未知帧类型会断流；升级后仍在运行的旧页面也是如此。先由客户端声明能解码再发送，就没有合入顺序和版本错配问题。
  - #1543 只让解码器接受该帧，GUI 不请求；#1544 才发送 `agents: true`。
- **为什么手机要在 daemon 侧关掉：**旧手机 App 内置的 GUI 解码器严格校验帧类型，遇到未知类型会断开重连，并在每次 Agent 活动时反复提示「更新中断」。手机没有 `agent.list`（不在 `MOBILE_WHITELIST`）。在编码器里丢帧会造成 `seq` 缺口，同样被判为无效。以后手机需要时，在 hello 中协商新能力再开启。
- **唯一的目录修订号：**`agent.list` 的响应在读取时合成（`agents_registry.py:671-718`，`status/snapshots.py:80-115`）。
  - **拥有方：**`core/app/composition/agent_directory/` 中的 `AgentDirectoryRevision`（放进 `views.py` 会超过 1000 行上限）。它持有进程内单调修订号，并为每个 Agent 记一份**规范化行摘要**。摘要不含 `runState.lastActivityAtMs` 的数值，只保留它是否为空；顶层 `lastActiveAtMs` 在 GUI 中显示，保留数值。
  - **按需运行（2026-12-21 修订）：**没有 `agents` 订阅者时，通知只置脏，不重算，定时器不装。首个订阅者加入时，先取得基线再发它的 `reset` 帧。这次等待有上界；超时则先发 `reset`，基线完成后补发一帧 `agents`。
  - **端口：**`core/runtime/ports` 中的 `AgentDirectoryNotice`，一个带可选 actor 参数的回调。各层只依赖这个端口，由 `core/app` 组合根注入；`core/domain` 与 `core/runtime` 不导入 `core/app`。
  - **重算不在 actor 回合内：**通知常在 actor 回合内到达，此时只置脏并唤醒，由拥有方在回合外合并重算，最多排队一次；重算随 daemon 关闭而停止，等待都有上界。重算与 `agent.list` 共用同一段行合成代码，但不触发任何写入。
  - **收到通知后：**拥有方只重算受影响 Agent 的规范化行（不带 actor 时重算全部），摘要变化才把修订号加一，并调用 `SubscriptionHub.agents_changed()`。
  - **先上报，再唤醒等待方（2026-12-21 补入）：**写入方必须在答复或唤醒调用方之前上报。否则 `agent.reset` 可能在最后一条通知到达前关闭批次，多发一帧。
  - **心跳刷新不会刷屏：**心跳刷新、`changed=False` 的变更、只改连续字段的读取，都不产生帧。例外：此前心跳已过期或不存在时，`touch` 或相同绑定的重新 bind 使 Agent 从离线变为在线，即使写入以 `changed=False` 完成也须上报，恰好一帧。
  - **规范化行：**去掉随读取时间变化的字段，即 runState 的 `revision`、`observedAtMs`、`turnAgeMs`，以及 `heartbeatAgeSeconds`、`blockedAgeMs`、`idleAgeMs`，还有 `status` 文本中的年龄（`agents_registry.py:730-776`）。`status` 只保留类别，其余字段原样参与。

| 输入 | 写入点（上报位置） |
|---|---|
| Agent actor 的全部变更：创建、改名、配置、cell 能力、owner、阻断与解除、恢复处置、活动时间、心跳 bind/touch/release、共享凭据配置 | 已有钩子 `AgentSessionDomains.on_agent_mutation`（`core/app/composition/domains.py:119`）经 `AgentDirectoryFacade.on_mutation`（`views.py:188`）。注册表写入都经 `_generation_dispatch.py:120` 的 `_dispatch` 与 `_generation_ops.py:596` 的 `_completed` |
| 删除完成 `AgentDestroySettled` | 同一 `agent_event`（`domains.py:96-99`），今天不通知，补上 |
| cell 运行状态：cell actor 快照 | `CellActorSnapshotStore.publish`（`core/domain/cells/actor/snapshot.py:251`）。Agent cell 成员更新（`cell_admin/service.py:396`）与模型绑定改 cell（`model_binding/configure/cell.py:47`、`teleport.py:36`）也经这里生效 |
| cell 运行状态：headless 运行事实 | `ProcessOwner._settle`（`core/app/processes/process_owner.py:350`）；turn 运行时 `_start`、`_complete`、`_io_failed`、`_on_actor_event` 都只改 `in_flight`，在共享的 turn 投影上用一个钩子上报（`core/runtime/harness/turn_delivery/turn/turn_runtime.py:425,447,585,935`） |
| cell 运行状态：交互终端台账 | `RunLedger.record`、`confirm_completed`、`refresh`（`core/domain/cells/observability/projection.py:56,69,79`） |
| worker 是否在运行、进程表 | `HarnessProjection.publish`（`core/runtime/harness/actor/contracts.py:362`） |
| 启动失败与已完成的停止 | `LifecycleCoordinator` 的邮箱**应用**完成结果之处，不是 `_deliver` 之后：`_deliver` 只入队，此时重读可能早于变更（`core/app/lifecycle/lifecycle_coordinator.py:816`） |
| 恢复活动未知集合 | `_classify_activity_restore_specs` 修改集合之后（`core/app/application/restore.py:305,333,407`） |
| routine 绑定（`agent.list` 的 `agentsWithoutRoutine`，2026-12-21 补入） | routine 服务的绑定、解绑与删除写入 |
| 恢复阈值策略 | `RestorePolicyAuthority._receive`（`core/domain/cells/kinds/agent/state/worker_state.py:217`） |
| 期望状态（启动、停止、harness 失败、搁置、移除 harness） | `desired_state/store.py` 的 `save`、`mark_harness_*`、`shelve_*`、`remove_harness`；模型绑定 `bindings/store.py:20` 的 `_write` |

  - **跨阈值的时间变化**由下面的单一定时器上报。没有写入、只随时间跨过阈值的变化有：心跳 12 s TTL、turn 超预算、权限等待过长、5 s 无进程联系（`process_owner.py:456`）。
  - **daemon 外的变化**不由事件保证：共享凭据的链接与目标文件、Agent home 的修改时间（`activityHints.agentHomeMtimeMs`）。它们由操作者在文件系统中改动。GUI 在任何事件触发的读取、回到前台和显式刷新时得到新值，安全重读删除条件中的规范化比较也不包括这两项。
  - **一次 `agent.reset` 只发一帧：**reset 处理开始时在拥有方打开一个批次，期间的通知只记录受影响的 Agent，处理结束（含失败）时合并重算，最多加一次修订号、发一帧。位置是 `agents_admin/main_agent/reset.py` 的 `_reset_agent` 整个函数体（2026-12-21 与主 Agent 线核对）。批次可嵌套，只有最外层结束时发帧；重放的 reset 与预览过期的早退不改状态，不发帧。
  - **测试：**上表每一行一条测试，执行该写入后恰好一帧 `agents`；`changed=False` 与心跳刷新不发帧；一次 reset 只发一帧。实现时发现表外的输入，补进表和测试，不靠安全重读兜底。
- **心跳过期定时器：**交互式 Agent 12 s 无心跳就算离线，期间不写任何东西。daemon 用引擎已有的定时能力（`TimerService.send_after`，`core/engine/port/engine.py:20`）只保留**一个**定时器，指向所有阈值中最早的一个：各 Agent 的 `last_seen + ttl`、turn 超预算、权限等待过长、5 s 无进程联系。恢复状态不会只随时间改变，不占用阈值（2026-12-21 修订）。不按 Agent 开线程。定时器由持有心跳表的 `AgentActor` 拥有；turn、权限等待与进程联系的阈值由回合外的重算交给它；进程联系到期时，按最近一次联系时间重新设定，不重读该行。`touch` 只会推迟截止时间，所以不逐次重排，到期时按最新截止时间重新设定；出现比已设定时间更早的截止时间时立即提前重排。到期命令投递给该 actor，在其回合内比较并上报，不做阻塞等待，符合 KP-213 与 actor-turn-audit。测试用假时钟和假定时器，断言跨过 TTL 时恰好发出一帧 `agents`，到期前已被 `touch` 推迟时不发，出现更早的截止时间时按新时间发出。
- **安全重读是临时的：**GUI 在页面可见时保留 60 s 一次的安全重读，作为验收前的保险。删除条件：每种输入的测试都通过，并且真实 daemon 上按表逐项触发全部变更、持续 30 分钟的验收中，安全重读得到的目录与最近一次由事件触发的读取**规范化后从未不同**。规范化去掉随读取时间连续变化的字段：`heartbeatAgeSeconds`、`idleAgeMs`、`blockedAgeMs`、`runState.lastActivityAtMs` 的数值（仍比较是否为空），以及 `status` 文本中由这些年龄拼出的部分（改为比较不含年龄的状态类别），其余字段逐一比较。GUI 在测试构建中记录规范化后的差异，作为删除依据写入验收证据。满足后另开 PR 删除。删除前目录最长陈旧 60 s，删除后以事件延迟为准。
- **与主 Agent 线（#1534）的顺序：**生成的契约文件必然冲突。本切片在 #1534 合入后从 dev 重新生成。`agent.reset` 跨六个写入口（停止运行、移除 harness、清模型绑定、cell 更新、注册表保存、工作区），因此按上一条用批次合并为一帧。主 Agent 标记随注册表保存发出。

### A.4 GUI Agent 目录（#1544）

- 解码器接受四字段的 `agents` 帧，拒绝多余字段。
- 全页共享**一个**目录存储，取代每个使用方各开一个 2 s 定时器。收到 `agents` 帧或任何 `reset` 后合并重读一次 `agent.list`，这就是「重连后读一次」。
- 可见时 60 s 安全重读，删除条件见 A.3。没有流能力时保留 2 s 轮询。

### A.5 host 以自身订阅代替探测（#1545）

- host 为每个绑定持有**一条内部订阅**（owner 绑定用 `{"from": owner}`，bootstrap 用 `{}`）。它走独立连接，不进 `GuiRuntimeHost._lock`，换绑和关闭时停止。
- **名额：**`SubscriptionHub` 为内部订阅单列一类准入，另设 4 个名额，不占公开的 32 个。内部订阅仍打不开时，host 回到今天的每请求探测，并按退避（1 s 起，上限 30 s）重试开流。因此探测只是退化路径，不是常态。
- **状态交接只用一把锁：**request_http 现有的 `_refresh_lock` 保护流状态、视图和绑定代次。
  - 读流线程从不修改绑定。它只把「帧 `(epoch, phase)`」「EOF」两类事件连同开流时的绑定代次提交到 `_refresh_lock` 下。
  - 代次与当前不符的事件直接丢弃。换绑时在同一把锁下先加代次、再停流。
  - 请求准入在同一把锁下判断「流健康且代次一致」，满足才跳过探测。
  - 因此 EOF、视图过期、换绑与准入之间没有交错窗口。流线程不获取 `GuiRuntimeHost._lock`。
- **跳过探测的条件：**流健康，即 45 s 内收到过帧或心跳，最后一帧的 `(epoch, phase)` 与当前视图一致，而且没有结束。否则下一个请求照旧探测并在需要时重取目录。
- 共用探测（#1981，负责人 2026-12-22 批准）。流不能代替探测时，同一绑定、目录视图和订阅 session 下，请求可共用在它到达之后才开始的一次成功探测。无 owner 选择器的方法仍在派发前核对 owner。
- **就绪由推送送达：**同一 epoch、同一阶段内的就绪变化（如 Lark 客户端接入、onboarding host 注册）由就绪的拥有方经注入的回调端口调用 `SubscriptionHub.readiness_changed()`，与 `agents_changed()` 同一种端口。hub 只在收到推送后重读一次 `catalogReadiness`，与当前值比较，变化时发终止性 `catalog` 帧。帧字段不变。不在 hub 每次唤醒（约 0.1 s）时重读就绪，以免再加一个短超时空闲循环。
- `observe_catalog` 发现不一致时直接把视图标为过期，而不是只返回布尔值。
- **重启竞态：**请求可能在 host 得知 EOF 之前用旧视图发出，窗口从约 1 ms 变为流延迟（≤0.5 s）。daemon 已按自身状态回答 `DAEMON_UNAVAILABLE` 或 `DAEMON_RESTORING`，两者都是 `not-dispatched`。只有在请求尚未发出（连接即失败）或 daemon 回答 `DAEMON_RESTORING` 时，host 才强制刷新并**重试一次**（2026-12-21 收窄：daemon 已回答的 `DAEMON_UNAVAILABLE` 可能发生在副作用之后，不重发）。`unknown` 结果和已派发的写入从不重试，这与[目录刷新设计](gui-catalog-2026-12-18.md) §3 一致。另一种做法是让 IPC 信封携带 `expectedEpoch`、daemon 用新错误码拒绝。那需要改 kernel 信封并登记错误码，本设计不采用。
- **owner 核对改由什么承担：**
  - 探测里的 `onboarding.status` 用来发现 owner 变化。owner 只在登录、登出、重新登录时变化，这些都会先 `seal()` 全部订阅（`onboarding/__init__.py:189`），host 的内部流随即结束，下一个请求回到探测。
  - principal watcher 在流结束时立即醒来核对 owner。流健康时不再每 0.5 s ping。daemon 不可达时仍按 0.5 s 探测，直到流重新建立。
  - 窗口上界是「`seal()` 到 host 读到流 EOF」，同机 IPC 内为毫秒级。带 owner 选择器的方法，逐次授权仍由 daemon 按 host 注入的身份核验，不依赖这条流。
  - `agent.list`、`notifications.status`、`org.list` 等无 owner 选择器的普通方法保留调用前一次 `onboarding.status` 核对，不增加检查。由 daemon 逐次核对后再移除这层检查（#1597）。`targets` 保留读前、读后的 owner 核对。
  - **流以另一视图恢复（#1621）：**流只在最后一帧的 `(epoch, phase)` 等于已安装视图时算健康。重连后首帧显示另一 epoch 或阶段时，像 EOF 一样唤醒 watcher 核对 owner 并换绑。
- **流能证明什么，不能证明什么（验收条件）：**
  - 能：同一绑定下 daemon 的 epoch、阶段与就绪自流打开以来没有变化，所以静态目录仍然有效。
  - 不能：调用授权、主体身份、契约 pin。这些仍由逐次授权、响应头与 pin 核对承担。
  - 失效上界：流健康判定最长 45 s 无帧即失效；daemon 侧变化到 host 视图过期之间，只差一次帧送达。
- **验收：**空闲 100 个请求不产生 `ping` 调用；带 owner 选择器的方法也不产生 `onboarding.status`，无身份绑定的方法每请求一次。原来是 200 次 IPC。流 EOF 后的下一个请求会探测。同一 epoch 内就绪变化会引发目录重取。重启后 `not-dispatched` 重试一次成功，`unknown` 写入不重试。

**[GUI host 锁外调用](../reference/decisions.md#d-gui-host-call-fence)（负责人 2026-12-22 批准，由 #1984 实现）**

普通请求在 `GuiRuntimeHost._lock` 内只读取不可变的绑定快照和关闭标记。`targets` 所用的身份修订号仍在锁内更新和比较。所有 daemon 请求都在锁外发送和等待。
关闭后不再发起新调用，也不等待在途请求。登出时已发出的普通请求不受 host 影响，host 原样返回 daemon 的结果或错误。daemon 随登出停止时，可能断开仍未回执的请求（宽限 0.1 s），写入可能显示「结果未知」，不自动重发；负责人已接受这一后果，不为此增加等待。登出后，daemon 拒绝需要账号的新业务请求。

**#1984 的五项测试**

1. 两个普通请求能同时在途。
2. 登出期间，在途普通请求的回执原样返回。
3. 登出后，新业务请求被拒绝。
4. host 关闭后，新调用不发送 IPC。
5. `targets` 仍在订阅证明失效时重读一次，身份修订号变化时丢弃旧结果。

真实浏览器首屏耗时尚未验证。真实 daemon 的并发容量尚未验证。

### A.6 决策变更

- [目录按 epoch 核对](../reference/decisions.md#d-gui-catalog)保留「身份、就绪、契约与逐次授权检查保留」。本设计把其中「派发前探测」改为「流健康时由流代替」。原行保留，标注继任行，新增行写明替代范围。逐次授权、契约 pin 与响应头核对不变。
- [变更订阅设计](gui-sse-2026-12-18.md) §2 中「流不是调用授权或静态缓存的有效性证明」改为：流**仍不是**调用授权的证明，但 host 自己持有、且健康的流可以证明静态目录仍然有效。[目录刷新设计](gui-catalog-2026-12-18.md)「与 #1286 的分工」一节同样加注失效范围。两处都在本 PR 修改。

## B. 两把写锁

### B.1 `_FILE_LOCK` 为什么是全局的

- 它随 `record/blocks/__init__.py` 在 #767 引入（提交 `f57c6cad52`）。#787 在锁内加入 `stale-write` 重试，#806 为点赞加入 `retry=False`。
- 这些 PR 正文、评审、设计文档、决策表和已知问题中，都没有说明为什么要全局而不是按文件。[会话块设计](conversation-recap-blocks-2026-12-13.md)对并发只有一句：「并发依照文档原生 CRDT 规则收敛」。
- **它实际保护了四件事：**
  1. **本机写者之间不互相 `stale-write`：**块写入必须带 `expect_version`，每次本地写入都会推进版本，同一文件的两个本地写者会互相使旧版本失效。按会话的锁同样能保护。
  2. **成员准入与写入之间不插入成员变更：**子对话的追加和 `associate` 在回调里读根群（`groups/log.py:183-189,255-293,343-353`）检查成员与提及，然后写子对话。本机对根群的成员变更也走 `update_blocks`，全局锁让两者互斥。去掉全局锁后，被移除的成员可能在检查与写入之间继续追加。B.4 用提交时的根版本核对代替。远端对根群的变更从不取这把锁，按 CRDT 收敛，本设计不改变这一点。
  3. **顺带的准入控制：**一个进程同时最多一个 `update_blocks`，所以 space 命令队列（64）与 effect 预留（32）从未被消息写入触及。
  4. **回读：**按文档进行，不需要全局顺序（B.3）。
- 读缓存 `READ_CACHE_FILES` 不取这把锁，靠 OrgFS 版本号保持一致，不受影响。

### B.2 space 锁实际保护什么

- **消息写入不在调用线程上取 `authority_lock`。**
  - `write_text`、`mkdir` 等属于 `_SPACE_STATE_METHODS`（`document/model.py:70-83`），在构造 `authority_lock` 之前就转交给每个 space 唯一的 actor（`space_state.py:424-509`）。
  - actor 的 lane 只有一个 worker，提交时持有 `_space_lock(space)`。
  - 调用线程在 `space_state.py:489` 等待时，持有的是全局 `_FILE_LOCK`，不是 space 锁。
  - 走 `model.py:287` 的只有读取类方法：`read_text`、`read_text_snapshot`、`stat`、`space_meta`、`members` 等。调用方采样（B.6）显示这些读取约三分之二来自归属解析，约三分之一来自群文件预读，快照读与回读合计不到 2%。
- **一次消息写入改两份 Doc：**
  - 该文件的内容 Doc；
  - 该 space **共享**的 tree Doc（该文件行的 `required_content_frontier`、大小和摘要）。
  - 两者经一次 `_commit_many`（`operations/content.py:285-301`）提交。
- **提交日志按 space：**
  - 两文档批次先写**该 space 唯一**的 `batch.pending`，再逐文档追加并 fsync，最后删除 pending（`state/files.py:194-209`），每条消息约五次 fsync 级操作。
  - `FileStateStore` 无锁、无线程，按设计只由 space 的串行执行者调用。
- **远端更新：**`apply_remote` 同样是 space actor 上的命令。准入依赖 tree 行、准入快照和成员缓存。

### B.3 CRDT 能去掉什么

- **跨会话、跨副本的写入顺序：**能去掉。不同键、不同文件的更新可交换，远端更新从不经过 `_FILE_LOCK`。
- **同一 Doc 的单写者：**去不掉。实测（pycrdt 0.14.9，默认 `allow_multithreading=False`）：
  - 8 个不同 Doc 由 8 个线程并发修改，正常；
  - 4 个线程无锁改同一个 Doc，pyo3 报 `Transaction is unsendable`，200 个键丢了 100 个。
- **space 级的 tree Doc 与 `batch.pending`：**去不掉。不同会话的写入在这里汇合，要并行只能改存储格式（B.5 的 G4）。
- **回读规则：**只比较本次写入的键在本文档中的值，按文档串行即可。同键写者必然属于同一会话。

### B.4 目标锁集合（#1546）

由外到内：

1. **会话锁**（新），取代 `_FILE_LOCK`。
   - 范围不变：快照读、变更、带版本写、回读。
   - **按会话的锁表，引用计数回收：**每个会话 ID 一把 `RLock`。进入时先在表锁下取得或新建条目并加引用，**然后**才在该条目的锁上阻塞，所以等待者在阻塞前就已计入。退出、取消或异常时都在 `finally` 中减引用，归零才删除。持有者或等待者存在时条目不会被删除。不同会话从不共用一把锁，表的大小等于正在写入或等待的会话数。测试：一个线程持有、另一个线程在同一会话上等待时，持有者释放不会删除条目；等待者被取消后引用归零、条目删除。
   - **规则：最多同时持有两把会话锁，而且只能是一个子对话加它自己的根群，按会话 ID 顺序获取。**其他任何第二把锁都是缺陷。测试环境下记录每个线程持有的会话 ID，违反时断言失败。合并前逐个核对 `update_blocks` 调用方的 `change` 回调。（2026-12-21 修订：原规则为一次一把。实测守卫比较根群整份文档版本时，根群的普通消息也会使子对话写入失败，1 条子对话写入期间根群来 3 条即失败。持有根群锁后，本机根群写入不再与子对话写入交错。）
   - **成员准入改为提交时核对：**
     - 写子对话的回调读取根群时，记下根群在写入 space 中的版本。
     - 写命令带上「根群路径与版本」作为守卫，在 space actor 上提交前与当前版本比较，与内容写入在同一次持锁中完成。
     - 不一致时以 `stale-write` 失败，`update_blocks` 重读根群并重新检查成员后重试，计入 2 s 预算。
     - 本机的根群写入由根群锁排除，守卫只用于远端对根群的变更。
     - **守卫尽量收窄到成员状态：**若根群的成员与准入状态能在同一次持锁中按值比较（或有自己的修订号），守卫只比较它，远端的普通消息也不触发重试。做不到低成本时保留按文档版本比较，并在 PR 中写明原因。
     - 测试：根群与子对话大量交错写入，包括 1:3 的情况和根群持续繁忙的情况，每条子对话写入都成功、不饿死。
     - 子对话追加与 `associate` 两条路径各一条测试：在检查与提交之间插入根群成员移除，结果为拒绝或按新成员表重做，绝不写入。
2. **`_space_lock[space]`**，不变。它是 space 的 Doc 与提交日志的唯一写者互斥，写入只在 lane worker 上取。
3. 门面登记用的 `self._lock` 与 `BlockStore` 缓存锁，仍是叶子锁。

**死锁分析：**

- 调用方先取会话锁，再经门面取 space 锁或等待 space actor。lane worker 只取 space 锁，从不回调 `update_blocks`。
- `on_commit` 钩子在 `update_blocks` 返回后执行（`log.py:190,299`，`blocks/__init__.py:320`）。
- 因此不成环。

**合并前检查：**逐个核对 `update_blocks` 调用方的 `change` 回调。回调里读取别的会话 ID 的，一律改为同样的版本守卫。

**锁可能跨越 effect 等待：**`_wait_for_effect` 最长 60 s。今天这段等待持有全局锁，一个慢 effect 会卡住所有会话。改后只卡住一个会话。

**准入随锁一起改（同一切片，不作为后续）：**全局锁去掉后，N 个并行写者可能超过 space 命令队列 64 或 effect 预留 32，此时得到 `resource-exhausted`。

- **进程并发上限：**同时进行的 `update_blocks` 最多 16 个（`BoundedSemaphore`）。获取等待**不计入**下面的截止时间：它与今天在全局锁上排队等价，计入会把慢的突发写入变成失败（实测：真实存储、80 个并发写者、2 s 截止时 16 个超时）。等待期间 daemon 关闭或调用方取消时立即结束。16 小于 effect 预留 32 与命令队列 64，所以这些写者自身不会触发 `resource-exhausted`。
- **重试预算：**收到 `resource-exhausted` 时最多重试 4 次，退避 20、40、80、160 ms 加抖动。从调用开始算，总截止时间 2 s。
- **提前结束：**daemon 关闭（门面 `_effect_closed`）或调用方取消时立即停止重试。
- **超出预算：**仍以 `resource-exhausted` 失败，错误码不变，不新增错误码。
- **测试：**真实存储上 80 个并发写者全部成功；把容量调小后，超出预算的写者得到 `resource-exhausted`；重试中关闭 daemon，所有写线程在截止时间内退出。

### B.5 让不同会话真正并行（#1547、#1546、#1550）

以下都保持「每个 space 一个写者」，不改存储格式。顺序按 B.6 的调用方采样排定：

1. **G0 缓存归属解析（#1547）：**新增一个 space actor 读操作，在**一次**持锁中返回 kind、owner、成员集合和一个修订号，不再分别调用 `space_meta` 与 `members`。缓存按修订号失效，本机与远端的 meta 提交都推进修订号。测试覆盖两次读取之间插入成员提交的交错。原因：每条群消息的 `read_status`、`write_space`、`read_spaces` 都经 `home_spaces` → `_matches_home`（`app/composition/cells/spaces.py:135-160`），对每个 owner home space 读一次 `space_meta` 和 `members`，每条消息要读好几次。这些读取占全部处理中样本的 25–30%。缓存不能把写入路由到 owner 已不独占的 space。
2. **G5 每条命令只取一次 space 锁（#1547）：**lane worker 提交后为调用 `registry.end_command()` 再取一次 `_space_lock`（`coordinator/host.py:210-214`），这一次等待占 worker 样本的 22–25%。把它并入同一次持锁，或改为无锁解除钉住。
3. **G2 快照读不排队（#1547）：**每次提交后发布不可变的 `(version, text)` 文档快照，与现有向量表的做法相同。`read_text_snapshot`、`stat`、已提交文档的 `read_text` 与回读改从快照回答，不再取 `_space_lock`。这去掉剩余的读取队列和写者饥饿。
4. **会话锁（#1546，B.4）：**前三步去掉读压力之后才有收益。可以并行开发，但只在 #1547 合入后、交错复测不劣于基线时合入。
5. **G1 批量提交（#1550）：**space actor 一次取空邮箱中的全部写命令，各自做 Doc 操作，然后只提交**一次** `StateStore` 批次：一个 `batch.pending`。k 条消息的 fsync 级步骤从约 5k 次降到约 k+4 次。fsync 类工作约占 worker 忙时的 50–55%，所以 G1 最多省下约一半服务时间。批次失败时怎样答复、怎样恢复，见 [§B.5.1](#b51-提交结果规则15502026-12-21-修订)。
   - **远端更新不进批次（2026-12-21 修订）：**批次只收本机 `write_text`。`apply_remote` 提交失败时要转为待补依赖，存储损坏时要在该命令自己的路径上重开；合并提交无法保持这两种语义，所以远端更新在批次之间单独提交。
   - **批次内的失败隔离：**在改动 Doc 之前失败的命令（守卫、版本、校验）单独答复，不进批次；批次没有保存时该答复作废并重跑（§B.5.1）。Doc 操作中途失败时，尚未提交任何内容：重建该 space 的内存状态，把这一组命令逐条重跑一次，只有再次失败的命令得到错误。
   - **每批只做一次：**向量表更新、发布和压缩在持久提交之后每批执行一次。合并多条增量用 `pycrdt.merge_updates`，不能把缺少基线的增量应用到空 Doc。
6. **G3 少一次往返，保留持久回读（#1550）：**
   - space actor 在持久提交之后，从 `StateStore` 重新载入（或等价的物化读取）该文档，逐键核对本次写入的值，核对通过才答复命令。答复带回核对过的已存内容。
   - 该能力在 domain 依赖的公开存储端口中声明，由门面实现。没有声明该能力的实现，以及替换或覆盖了 `write_text` 的包装与子类，走原来的持久回读路径。
   - 调用方因此省去一次门面读取往返，但回读校验不省。「只有读回的确切内容才能放行投递正文」的规则不变。
   - 进程在持久提交后、答复前退出时，调用方得到 `unknown`；进程没有退出时按 §B.5.1 答复。重试用同一批条目 ID 幂等重写：已存在的键不覆盖，只核对。
7. **不采用 G4：**按文档拆 `batch.pending`，或让内容写入不取 space 锁。只有这样不同文件的提交才能在同一 space 内真正并行，但它改变 OrgFS 设计 §2.4，需要负责人另行决定。先测 G0–G3 的效果。

**数值目标（负责协调者裁定）：**同一 space 内 N 个不同会话并发写，#1550 之后在安静主机（1 分钟 load 不超过核数的 10%）上，native 满足 **N=20 的 p50 ≤ 3 × N=1 的 p50**。`reference-abi` 已[删除](native-only-actor-backend-2026-12-21.md)，不再作为目标。达不到时把 G4 提交负责人决定，本线不自行开始 G4。

**KP-213：**以上都不新增 actor 回合内的阻塞等待。`with lock:` 不在扫描范围内。G1 在已有的 space actor 内完成。按会话建 actor 会新增 `tell` 加等待，因此不采用。

#### B.5.1 提交结果规则（#1550，2026-12-21 修订）

**为什么修订：**#1633 原来用「重新载入后比较文档内容」判断一次抛出异常的提交是否已保存。评审注入故障后，出现过「成功但未保存」和「已保存却报失败」。dev 上也有同类问题（#1746）。改为由存储层说明它做到了哪一步。

**不变式**

- **成功**：内容和目录项都已落盘，并且之后的读取与版本检查都看到这次写入。
- **普通失败**：已证明没有写入，内存也已恢复到提交前。调用方可以重试。
- **其余一律为 `SUBMIT_OUTCOME_UNKNOWN`**：已证明保存但给不出答复时 `commitState=saved`，无法判定时 `commitState=unknown`。
- 只有已证明没有提交过的命令才能再次执行。

**存储层怎样报告结果**

`StateStore.commit` 只有三种离开方式：

1. 正常返回：已保存。
2. 抛出 `CommitNotWritten`（状态存储内部类型，不是公开错误码）：已证明没有留下任何内容，存储可以继续使用。
3. 抛出其他任何异常，包括 `KeyboardInterrupt` 和原生 panic：存储停用，必须关闭并重开。

存储在第一个落盘步骤**之前**就把自己标为停用，只在前两种离开方式时解除。所有调用点（本机提交与 `apply_remote`）因此都受保护，重放完成之前不会再有写入。标记之前只有对批次本身的校验，校验失败时什么都没写，按 `CommitNotWritten` 离开，存储照常可用。修复增量文件的残缺尾部（截断并 fsync）放在标记之后：它只去掉不完整的旧字节，失败时这一批还没写入，同样是 `CommitNotWritten`，下次提交会再修一次。这一点必须由存储层保证：已测到，遗留 `batch.pending` 时继续写入，重开后文件会从目录中消失。原因有两种：重用了待重放记录中的时钟，或者覆盖了那条记录而内存中的 Doc 已领先磁盘。

停用的存储保留两项事实：这一批 `batch.pending` 内容的摘要，以及「全部增量与删除是否都已应用」。重开后的存储给出它重放的那一批的摘要。**已应用，或摘要相同，即为已保存；否则为未知。**「没有重放」不能推出「没有保存」。

**各阶段的处理**

| 失败的步骤 | 磁盘上有什么 | 答复 | 内存 |
|---|---|---|---|
| 1. 准备：Doc 操作、合并增量 | 无 | 单条：普通失败。批次：重建后逐条重跑一次 | 从原存储重建 |
| 2. 写临时 `batch.pending`；或改名失败，且已确认临时文件仍在 | 无 | 普通失败（`unavailable`） | 从原存储重建 |
| 3. 单文档追加失败，回滚成功 | 无 | 普通失败（`unavailable`） | 从原存储重建 |
| 4. 单文档追加，以正常返回和 `CommitNotWritten` 以外的任何方式离开：回滚也失败，或根本没有回滚 | 不确定 | 未知 | 重开，并先压缩该文档 |
| 5. 改名之后（或无法确认改名是否生效）、全部应用之前 | `batch.pending`，部分增量 | 重开时重放了这一批：成功。否则：未知 | 重开 |
| 6. 全部应用之后，删除 `batch.pending` 或其目录 fsync 失败 | 全部内容 | 成功；若重开失败，`commitState=saved` | 重开 |
| 7. 保存之后，必需的内存步骤：暂存副本、覆盖标记、向量、版本 | 全部内容 | 重建后成功；重建失败则 `commitState=saved` | 从存储重建 |
| 8. 保存之后，可以丢的步骤：发布、通知、压缩 | 全部内容 | 成功，只记日志 | 不变；压缩中途失败时，命令结束前从存储重建；重建失败不改变答复，之后的调用答复 `unavailable` |
| 9. 生成答复 | 全部内容 | `commitState=saved`，不看内层错误码 | 不变 |

- **重建只有一种做法：**丢弃该 space 的全部 Doc、暂存副本、向量、快照、`base_texts` 和未确认的历史，从存储重新载入，再重算节点与版本，全部文档标为待核对，并把 `generation` 加一，让拉取循环知道内容可能变了。只在失败时执行，代价与 space 大小成正比，另外会丢掉内容缓存。实测 1,000 篇文档约 20 ms，5,000 篇约 100 ms，几乎全部用于重算节点。只重载被改的文档也要重算节点，所以省不下时间，不另设一条路径。磁盘写满时每次写入都付这个代价，与 dev 现状相同（5,000 篇约 110 ms）。
- **平常会走到第 1–3 行的错误有两类：**磁盘写满等 I/O 错误（第 2、3 行）；新建、移动、放入回收站等改动目录的命令被 `protected-path` 拒绝（第 1 行），因为这项检查现在在改动 Doc 之后才做。写入现有文档时，权限、大小、版本与类型都在改动 Doc 之前检查，被拒绝时不重建。实现时把新建文档的 `protected-path` 检查也提前，避免一条被拒绝的新建让整批重跑。
- **重建或重开失败：**停用该 space 并清空快照，读写都答复 `unavailable`，直到 daemon 重启。这与现状相同。
- **凡是没有重放这一批的重开，都先压缩这一批涉及的全部文档，在释放 space 锁之前完成；压缩失败按重开失败处理。**判断依据是存储怎样离开，不是「回滚是否失败」：中断或 panic 可能让回滚根本没有执行。不压缩就会说错：重开后内存里已有那段没有 fsync 的增量，调用方重发同一请求时内容相同，不再提交就答复成功。已用中断的 `restore` 复现：答复成功，步骤记录里没有任何 fsync。
- **以上都在释放 space 锁之前完成。**第 1–6 行不发布任何新内容给无锁读者。
- **从恢复中确认已保存的，按成功答复**，走与平时相同的答复代码。走不通就是第 9 行，不另写分支。`commit` 正常返回之后的回读核对（§B.5 第 6 点）若不一致，也是第 9 行（`commitState=saved`），不会成为普通失败。
- **中断不再从 worker 重新抛出。**effect lane 本来就捕获 `BaseException` 并继续运行，重新抛出不起作用，还要多一套先答复再抛出的代码。中断按所在行处理并记日志：第 2、3 行中，存储能证明没有写入时，同样以 `CommitNotWritten` 离开。

**重放必须真正落盘。**现在重放新文件时，如果增量文件已经存在，就不会再对目录做 fsync（步骤记录已测）。改为：删除 `batch.pending` 之前，先压缩每个重放过的文档，再对文档目录做一次 fsync。压缩会写出新的状态文件，也不再依赖曾经 fsync 失败的那段增量（这一条是推断，未做掉电测试）。

**批次中每条命令的答复**

| 批次结果 | 自己暂存过提交的命令 | 没有暂存提交的命令（被拒绝、内容未变） |
|---|---|---|
| 已保存 | 各自的答复 | 各自的答复 |
| 未写入 | 普通失败 | 原答复作废，重建后重跑一次 |
| 未知 | 未知 | 原答复作废，重建后重跑一次；space 已停用则为 `unavailable` |

后一列必须重跑：它们的答复可能依据同批次中没有保存的写入，例如 `stale-write`，或「内容相同，无需写入」。它们没有提交过，所以重跑是安全的。

**被同批次后一条覆盖的写入：**答复带自己的版本，不带文本，由调用方回读。现有的产品调用方总是带版本条件，第二条会得到 `stale-write`，所以不会遇到这种情况。

**同时等待的命令没有固定顺序：**批次会越过夹在中间的其他命令，所以较晚提交的写入可能先于较早提交的移动执行。这些命令的调用方彼此重叠，本来就没有先后保证；同一调用方得到答复后才会发出下一条，不受影响。

**变更历史：**`_events`、`watcher.events` 和 `_WatchNotification` 三处都先暂存，确认保存后才写出；丢弃批次时一起丢弃。每个已确认的写入恰好一行。永久删除在提交前就记下被删节点的信息，因此从恢复中确认的删除也恰好有一行。

**结果未知时，其他读者怎样得知：**重建成功后，与命令执行前比较，有变化就写一行历史并通知，没有变化就不写。因此留存下来的写入会被 `changes_since` 和 watch 看到，没有留存的不会出现。即使调用方得到的是未知，这些通知也要送出。本机命令与 `apply_remote` 都适用，比较的对象是：

| 提交 | 与什么比较 |
|---|---|
| 本机命令 | 这一批涉及的每个节点的版本 |
| 远端 tree 更新 | 全部节点。事先不知道哪些会变，用 `apply_remote` 应用更新前已经记下的节点状态、路径和行，包括新出现和消失的节点；正常路径不多记任何东西 |
| 远端内容 | 引用该文档 id 的节点。tree 行不变，版本也就不变，所以还要比较内容到达了多少：文档的状态向量，以及 `birth_pending` 等未到齐标记。首次到齐写 `created`，之后写 `content` |
| 远端 meta | 没有历史行；成员与 meta 的订阅者照常通知一次 |

内容取自重建后的状态；重建后已不存在的节点取命令执行前记下的行，与永久删除相同。

`apply_remote` 的历史行由正常路径的同一段投影代码（`_project_remote_tree`、`_project_remote_content`）写出，输入是应用前记下的状态，不另写一套比较。因此新文档的规则也相同：远端 tree 更新带来的文档先记入 `birth_pending`，内容到齐后才写 `created`，不会让订阅者看到一个还读不出内容的新文件。

- checkout 是唯一的 `facade.watch` 使用者。它收到任意一条通知就把整个投影标为待更新，所以一行就够。
- `orgfs.watch`（CLI 与 MCP）按版本增量查询，没有周期性重读，也没有「游标失效」的答复，所以必须依靠上面这一行。
- 重建失败时 space 停用，两者都得到 `unavailable`，直到 daemon 重启。历史只在内存中，重启后从头开始，旧游标查不到重启前的变化。这是现有限制，本规则不改变它。
- 结果未知但留存下来的本机写入不进入发布队列，其他副本在下一次拉取时得到它。

**远端更新：**`apply_remote` 使用同一个提交函数。已保存则继续投影并返回 `Accepted`；未写入或未知则返回 `Pending("dependency")`，由下一次拉取按状态向量补齐，重复应用是幂等的。重开不会丢失等待中的远端内容：缺少依赖的更新从不留在内存里，重开后所有文档都标为待核对，周期维护会再次拉取。下一次拉取补齐的只是数据，不是历史：留存下来的更新再次应用时没有新内容，`apply_remote` 直接返回 `Accepted`，不做投影。所以历史必须在重建时按上一节写出。已用目录、内容、新文档内容、永久删除四例复现，#1633 现在四例都少一行。其后的 frontier 修复是尽力而为，失败不改变已保存更新的答复，只记日志；内存按失败所在的行处理。

**一条命令只提交一次。**已逐个读过所有能到达 `_commit_many` 或直接调用 `StateStore.commit` 的命令，包括它们经 `_commit`、`_write_tree` 的路径：

| 命令 | 提交 |
|---|---|
| `create_space` | 一次，meta 与 tree 同批 |
| `write_text` 新建 | 一次，内容与 tree 同批；父目录必须已存在，不会顺带新建 |
| `write_text` 覆盖、三方合并、块写入 | 一次，内容与 tree 同批；内容相同时最多一次，只补 tree 行，随即返回 |
| `write_bytes`、`mkdir`、`move`、`remove`（放入回收站）、`restore` | 一次，只改 tree；目录的子孙、连带恢复的上级目录都在同一次里 |
| `remove(permanent=True)` | 一次，tree 与全部内容删除同批 |
| `invite`、`invite_if_member_row`、`remove_member`、`update_space_meta` | 一次，只改 meta |
| `repair_frontiers` | 至多一次，所有文档同一次 |
| `apply_remote` | 至多两次：更新本身，然后是上述 frontier 修复 |
| `load_space`、`blob_arrived`、准入快照安装 | 不经这条路径提交 |

命令内没有调用另一条写命令；`apply_remote` 中的文档观察者只发订阅通知，不写入。在存储测试套件中统计提交次数，结果一致。准入快照用自己的文件和 `replace_admission` 写入，不在本规则内。

**强制执行：**命令执行时记录本命令已保存的提交数。已有一次保存后，后一次提交无论因何失败（包括被拒绝），答复一律为 `SUBMIT_OUTCOME_UNKNOWN`、`commitState=unknown`，不会成为普通失败。`apply_remote` 自己处理修复失败，不受影响。

**重建放在最后。**命令自己的失败清理（例如 `mkdir` 失败时从内存移除新节点）先执行，然后才重建。否则已保存的节点会从内存中消失，已用故意提交两次的 `mkdir` 测到。

**旧的 `batch.pending` 不会盖过之后的写入。**目录 fsync 失败或断电后，已删除的 `batch.pending` 可能重新出现。重放旧增量是幂等的，重放旧的永久删除却不是：对端可以让同一个文档 id 回来，之后的内容走单文档追加，从不对 space 目录 fsync，此时旧记录重现就会删掉这些内容。所以每次重开在恢复完成之后、接受写入之前，对 space 目录做一次 fsync，失败则重开失败。这样旧记录只可能在没有后续写入时重现，那时重放它不改变任何内容。每次打开一次 fsync，正常提交不增加。已在存储层复现：删除后重写的文档，旧记录重现后读出为空。

**调用方收到什么。**这条规则让更多请求可能得到 `SUBMIT_OUTCOME_UNKNOWN`。#1633 只为写会话文档的方法声明了它；其余方法由紧随其后的 #1672 声明，因为请求目录现在由 #1653 改动。在 #1672 合入之前，各方法的实际答复如下（在真实处理函数的写入处换成未知结果后测得，标 † 的为读代码）：

| 方法 | #1672 之前调用方收到 | #1672 要做的 |
|---|---|---|
| `message.send`、`message.reply`、`conversations.{create,post,group.create,members.add,members.remove,members.publish.set,block.edit,read.mark}` | `SUBMIT_OUTCOME_UNKNOWN` 与 `commitState` | 无 |
| `orgfs.{create,mkdir}`，`orgfs.{write,move,remove,restore,import,invite,remove_member}`†，`org.{create,delete,invite,join,rename,authority.configure}`，`org.{leave,remove}`†，`feed.blocks.publish` | `DAEMON_ERROR`，消息为「handler raised an undeclared error code」，没有 `commitState` | 声明 |
| `feed.blocks.save.set`，`feed.blocks.{like.set,read}`†，`user.profile.set` | `DAEMON_UNAVAILABLE`，声明的说明是「retry the same call」 | 声明，并且不再把未知转成这个码 |
| `user.device.{approve,registerLocal}`，`user.device.{pairing.confirm,pairing.join,receiver.select,receiver.vote}`† | `DAEMON_UNAVAILABLE`，说明是「无法确认」，没有让人重试 | 同上 |
| `service.{grant,revoke}` | `SERVICE_UNAVAILABLE`，消息像是没有写入 | 同上 |

- 这些 `DAEMON_ERROR` 不得在文档、界面或 skill 中说成可以重试：写入可能已经保存。消息本身没有让人重试，所有这些方法的 `retry` 都是 `never`。
- **`DAEMON_UNAVAILABLE` 且说明为「retry the same call」的那一行现在就会让调用方重试一次可能已保存的写入。**这不是本规则引入的，dev 对任何存储错误都这样答复；这几个方法写的都是目标值，`user.profile.set` 另有版本条件。
- 尽力而为的写入不改变答复：`org.publish` 答复 `orgfsPublished: false`，此时内容可能已保存；`network.unexpose` 把撤销结果列入 `unrevoked`；cell 镜像稍后重写。
- 不经过本规则的提交：`org.acl.{grant,revoke}` 只写本机文件；`orgfs.space_purge` 删除整个 space 目录；`orgfs.join` 只载入 space，附带的 org-context 发布是尽力而为。

**从 #1633 删除：**`_contains`、`_settle_failed_commit` 中的内容比较与逐文档压缩、`_rebuild_after_commit`、`BatchStore.local` 与 `local_appends`（批次只含本机写入，发布内容就是合并后的批次）、`BatchStore.touched`（`DocRegistry.touched` 保留，快照发布依赖它），以及 `_absorb`、`_raise_interrupt`。

**没有采用：**

- 重载后继续使用同一个存储：跳过了重放，会丢文件。
- 换一个新的 Yjs client id：只避免时钟重用，不能补上从未落盘的时钟。
- 回滚失败后比较最后一条增量记录：能把部分「未知」变成确定答复，但多一条很少走到的分支。

**边界与代价：**不新增公开错误码，更多方法会用到已有的 `SUBMIT_OUTCOME_UNKNOWN`（见「调用方收到什么」，契约改动在 #1672），不改磁盘格式，不新增 actor 回合内的等待。正常提交只多算一次摘要，不增加 fsync；每次打开 space 增加一次目录 fsync。`FileOps` 增加一个步骤之后的钩子，只供测试注入「已生效但随后抛出」。`StateStore` 的全部实现（文件、内存、批次缓冲和测试替身）一起改。远端发帖丢失回执（#1745）不在本规则内。

**限制：**没有做过真实断电测试，相关结论来自步骤记录、放回旧文件和读代码；一次失败的 fsync 之后再次 fsync 是否可靠也没有测过，所以用压缩写出新文件。space 目录没有这样的替代办法：第 6 行中目录 fsync 失败后，重开时的 fsync 就是对同一目录的重试，「旧的 `batch.pending` 不会盖过之后的写入」依赖这次重试如实成功，没有测过。变更历史只在内存中，daemon 重启后丢失（现有限制）。

**评审答复。**2026-12-21 独立评审（提交 `dc619fffe9`）的结论是修改后通过：3 项 P1、7 项 P2。逐项答复，「章节」指本节的小标题：

| 意见 | 答复 | 章节 |
|---|---|---|
| P1-1 历史规则没有覆盖远端更新 | 成立，已用四个测试复现。规则同样适用于 `apply_remote`，并写明 tree、内容、meta 各与什么比较 | 结果未知时；远端更新 |
| P1-2 OrgFS 写方法没有声明 `SUBMIT_OUTCOME_UNKNOWN` | 成立，范围比评审所说更大：另有 `org.*`、`feed.*`、`user.*`、`service.*`。声明放在 #1672，此前的答复已逐个列出 | 调用方收到什么 |
| P1-3 第 4 行漏掉没有尝试回滚的离开方式 | 成立，已复现「没有 fsync 就答复成功」。改为以离开方式为准，没有重放的重开一律先压缩 | 各阶段的处理 |
| P2-1 旧的永久删除重现时会删掉后来的内容 | 成立，已复现。每次重开对 space 目录 fsync 一次，失败则重开失败 | 旧的 `batch.pending` 不会盖过之后的写入 |
| P2-2 只能在步骤之前注入故障 | 成立。`FileOps` 加步骤之后的钩子；无法确认临时文件仍在时，不算已证明没有写入 | 各阶段的处理；§B.7 |
| P2-3 标记之前的失败没有说明 | 成立。校验失败为 `CommitNotWritten`；修复残缺尾部放在标记之后 | 存储层怎样报告结果 |
| P2-4 重建清单不完整 | 成立。清空 `base_texts`，`generation` 加一 | 各阶段的处理 |
| P2-5 正常返回后的回读不一致没有对应的行 | 成立，归第 9 行 | 各阶段的处理 |
| P2-6 `touched` 指代不明 | 成立，写明是 `BatchStore.touched` | 从 #1633 删除 |
| P2-7 未知但留存的写入不会发布 | 成立，已写明由下一次拉取补上 | 结果未知时 |

**第二轮**（提交 `8832884afc`）：通过，十项都已解决，新增 3 项 P2，都成立。

| 意见 | 答复 | 章节 |
|---|---|---|
| N1 远端 tree 更新带来的新文件过早得到 `created` | 成立。历史行改由正常路径的投影代码写出，新文档规则随之适用；测试加一例 | 结果未知时；§B.7 |
| N2 重开时的目录 fsync 是失败后的重试 | 成立，已写入限制 | 限制 |
| N3 决策索引没有更新 | 成立。补上 #1672 的义务、重开时的目录 fsync，以及 #1633 可以先发布 | 决策索引 |

### B.6 原型实测

2026-12-20 在 `a39b140924` 上做了一个原型：把 `_FILE_LOCK` 换成按 `conversation_id` 的 `RLock`，其余不变。「内容写入不取 space 锁」没有做原型，因为 B.2、B.3 已经说明它在现有格式下不安全。

- **焦点测试：**原型下 560 个通过。其中 262 个来自块、群消息、文档、双节点与 recorder，298 个来自群、群请求、群共享与写入成本，包含同一 daemon 两个并发追加都落盘，以及 authority 锁持有不超过 250 ms 的上限。这些只能说明没有回退，都没有覆盖跨会话并行。native 后端未测。
- **(F) 复测：**reference-abi，隔离 home，每层 10 轮，按 基线、原型、基线、原型 交替运行，28 核主机的 1 分钟 load 在 35–88 之间。

| 运行 | load | N=1 p50 | N=5 p50 | N=20 p50 |
|---|---|---:|---:|---:|
| 基线 1 | 35–45 | 17.4 | 119.6 | 509.3 |
| 原型 1 | 48–56 | 24.8 | 93.1 | 367.2 |
| 基线 2 | 45–78 | 17.1 | 257.1 | 1268.6 |
| 原型 2 | 54–58 | 21.3 | 377.4 | 1868.0 |

单位为 ms，是 IPC 发出到收到回执的时间。

- **第一组结果：**每一次运行，N=20 都是 N=1 的 15–80 倍，原型没有让曲线变平。两组之间的差异小于负载波动，延迟差记 UNKNOWN。
- **排队点转移（原型加采样，N=20，17 649 个处理中样本）：**
  - `_FILE_LOCK` 处 0%，基线为 54.9%；
  - `space_state.py:489` 等待 space actor 唯一 worker 完成提交 53.1%；
  - `model.py:287` 调用线程上的读取等待该 worker 持有的 `_space_lock` 44.0%；
  - N=5 形状相同。
- **第二组：交错采样并记录调用方帧。**基线、原型、基线、原型，每层 10 轮，N=1 与 N=20。负载高时只比较占比和 makespan/N。

| 运行 | N=20 时 load | makespan/N（ms） |
|---|---:|---:|
| 基线 1 | 55 | 45.6 |
| 原型 1 | 100 | 75.1 |
| 基线 2 | 51 | 98.1 |
| 原型 2 | 71 | 121.8 |

两组配对中原型都更慢。原型运行时负载也更高，所以方向未证实，但与下面的写者饥饿一致。

| 处理中样本的等待点（N=20） | 基线 1 | 基线 2 | 原型 1 | 原型 2 |
|---|---:|---:|---:|---:|
| `_FILE_LOCK`（全部来自 `GroupLog._append`） | 51.5% | 52.8% | — | — |
| 写入等待 space actor（`space_state.py:489`） | 6.3% | 6.3% | 48.3% | 47.0% |
| `authority_lock`（`model.py:287`）合计 | 39.7% | 37.8% | 49.3% | 50.3% |
| 　其中归属解析 `_matches_home` | 26.0% | 25.3% | 29.7% | 30.4% |
| 　其中 `GroupLog._read_files` | 12.4% | 11.2% | 13.1% | 12.8% |
| 　其中快照读与回读 | 1.3% | 1.2% | 6.5% | 7.1% |

- **lane worker 自身（基线 / 原型）：**
  - 等待自己的 `_space_lock` 占 31% / 41–43%，其中提交后为 `end_command` 再次取锁占 22% / 25%；
  - `batch.pending` 写入、fsync、改名与目录 fsync 占 36–37% / 28%；
  - 增量追加与 fsync 占 14–15% / 12%；
  - 提交后 effect 占 9–11%；
  - Doc 操作、tree 行与登记约 3%。
- **结论：**`_space_lock` 是不公平的 `RLock`。去掉全局锁后，20 个线程同时读取，唯一写者等自己的锁更久。所以只换锁没有收益，甚至可能变慢。先做 G0、G5、G2 去掉读压力，再换锁，最后批量提交。
- **未测：**N=40 的准入检查在两组都因测量器连接被拒（`ECONNREFUSED`）失败，原因未查，记 BLOCKED。超过 32 个并发写者时是否会得到 `resource-exhausted`，记 UNKNOWN。
- 这组数字只用于判断排队点，不作为收益估计。每一步在安静主机或固定 CPU 上，只用 native 复测，与改动前的提交交替运行。

### B.7 测试

| 要证明 | 已有 | 新增（先失败） |
|---|---|---|
| 不同会话不互相阻塞 | 无 | 会话 B 的 `change` 回调停在 Event 上时，会话 A 的写入照常完成；非 CI 基准：(F) 测量器 N=1/5/20 |
| 同会话并发写不丢消息 | `groups/test_group_log.py:283`（两个线程写同一群） | 至少三个写者写同一会话，用屏障强制交错，消息 ID 各不相同；期间并发移除一名根群成员；在持久提交之后注入一次失败并重试。断言：每个预期的键都在，没有重复 ID，被移除成员的写入被拒，回读规则成立 |
| 不同会话从不共用锁 | 无 | 构造哈希相同或相近的会话 ID，持有一个时另一个照常写入；写完后锁表为空 |
| 成员准入原子 | 无 | 子对话追加与 `associate` 各一条：检查与提交之间插入根群成员移除，结果不写入 |
| 目录修订号 | 无 | A.3 表中每种输入一条：变更后恰好一帧 `agents` |
| 跨副本收敛 | `orgfs/contracts/multinode/test_convergence.py` 等 | G1：一次批量提交包含多个文件，同一 space 的远端更新在同一队列中单独提交，运行中与重开后两端都收敛 |
| G0 归属缓存不过期 | 无 | 本地与远端成员变更后，下一次写入按新成员表选择 space；缓存命中时不调用 `space_meta`、`members` |
| G5 单次持锁 | 无 | 一条写命令在 lane worker 上只取一次 `_space_lock` |
| G2 快照一致 | 无 | 提交后快照的版本与 `stat` 一致；并发读不进入 `model.py:287` |
| 提交结果不说错（§B.5.1） | `commit_outcome/test_fault_sweep.py` 随 #1633 重写 | 阶段表每行至少一例，分别用普通异常、中断和模拟 panic，覆盖单条、批次、新建、移动、永久删除和 `apply_remote`，只列适用的组合。**每例都断言故障确实触发以及触发时所在的阶段**，没有触发算失败。然后核对：答复、实际提交次数、当前读取、版本、历史行数、用新运行时打开副本后的内容、相同请求重试的结果 |
| 重放之前不再写入 | 无 | 在每个落盘步骤中断后，对同一 space 再写两次（单文档与多文档各一次），重开后所有文件都在 |
| 第二次提交失败不是普通失败 | 无 | 让 `mkdir` 故意提交两次，第二次分别遇到磁盘错误和被拒绝：答复为未知，第一次保存的目录仍可见 |
| 未知结果的历史 | 无 | 回滚失败后：写入留存则历史与通知各恰好一行，没有留存则没有。`apply_remote` 另加目录、内容、新文档内容、永久删除各一例，随后再次应用同一更新也不多一行；再加一例新文档的 tree 更新结果未知、随后内容才到达：恰好一行 `created`，且在内容到达之后 |
| 没有 fsync 就不答复成功 | 无 | 单文档追加中途分别遇到错误与中断，再发同一请求：第二次答复成功之前，步骤记录中必有该文档的增量或状态文件 fsync |
| 步骤已生效但随后抛出 | 无 | 改名、删除 `batch.pending` 各一例：答复成功，副本打开后内容在；检查临时文件是否仍在时再出错，答复不得是普通失败 |
| 标记之前的失败 | 无 | 批次校验失败、修复残缺尾部失败各一例：`CommitNotWritten`，随后的提交照常成功 |
| 旧记录重现 | 无 | 写入、新建、永久删除之后再做单文档写入，放回旧的 `batch.pending` 并重开：目录、版本、文本不变。被永久删除的文档 id 又有写入时，只有 space 目录没有 fsync 过才允许旧记录重现；重开时的目录 fsync 失败则重开失败 |
| 重放真正落盘 | 无 | 重放新文件时，步骤记录中删除 `batch.pending` 之前必有文档目录的 fsync |
| 未声明的未知结果不让人重试 | `commit_outcome/test_group_callers.py` | 上表第二行的每个方法：答复为 `DAEMON_ERROR` 与固定消息，`retry` 为 `never`；`orgfs.mkdir` 走真实路径一例。#1672 声明后改为断言原错误码与 `commitState` |
| 批次失败后的重跑 | 无 | 同批次中被拒绝的、内容未变的命令，在批次未写入与未知两种结果下重跑，且只重跑一次 |
| 重开不丢等待中的远端内容 | 无 | 内容未到达、缺少前驱各一例：重开后仍会请求并补齐 |

## 切片与顺序

| 议题 | 内容 | 依赖 | 主要文件 |
|---|---|---|---|
| #1542 | 会话监视流驱动 | 无 | `gui/src/app/backend/{session-watch,connection,types}.ts` |
| #1543 | `agents` 帧与目录修订号 | #1534 合入 | `subscription/{hub,__init__}.py`、`request_catalog/daemon/subscription.py`、`core/app/composition/{views,domains}.py`（修订号拥有方）、`core/runtime/ports`（`AgentDirectoryNotice`），以及 A.3 表中每个写入点所在文件：`cells/actor/snapshot.py`、`processes/process_owner.py`、`turn_delivery/turn/turn_runtime.py`、`cells/observability/projection.py`、`harness/actor/contracts.py`、`lifecycle/lifecycle_coordinator.py`、`application/restore.py`、`agent/state/worker_state.py`、`desired_state/store.py`、`desired_state/bindings/store.py`；生成的契约文件 |
| #1544 | GUI 目录由帧驱动 | #1543 | `gui/src/client/subscription.ts`、`connection.ts`（#1542 之后）、`capabilities.tsx`、`use-agent-directory.ts` |
| #1545 | host 订阅代替探测和 watcher ping | #1543（共用 `subscription/__init__.py`） | `request_http/server.py`、`request_http/streams/`、`kernel/impl/ipc/gui_host.py` |
| #1547 | 读取不排提交队列：G0、G5、G2；space actor 写入接受根版本守卫（供 #1546 使用） | 无 | `app/composition/cells/spaces.py`、`replicated_spaces/document/`（`coordinator/host.py`、`coordinator/registry.py`、`model.py`） |
| #1546 | 会话锁与准入 | 可并行开发，#1547 合入且复测不劣后再合入 | `record/blocks/__init__.py`、`groups/log.py` |
| #1550 | 批量提交与返回已存值：G1、G3 | #1547、#1546 | `replicated_spaces/document/space_state.py`、`state/files.py`、`coordinator/commit.py` |

- #1542、#1545、#1546、#1547 可以立即并行开发（每次最多三个）。#1546 在 #1547 之后合入，#1550 在两者之后，#1543 在 #1534 之后，#1544 在 #1543 之后。
- 每个切片：先写会失败的测试，跑焦点测试、结构与模块边界门（完整 40 位 `--base-ref`），全量 pytest 由 CI 分片完成。GUI 切片另跑 Vitest 与 `check_gui_*`，因为默认 gate 不跑它们。

## 验收

- **空闲 90 s 可见页面：**
  - `session/status` 0 次；
  - `agent.list` 不超过 2 次（安全重读）；
  - host 侧 `ping` 0 次；`onboarding.status` 不超过无身份绑定方法的请求数；
  - 发帖与入站延迟不劣于复测基线。
- **真实 daemon 场景：**重启、登录、登出、Agent 启停与离线都能在 DOM 中看到变化，逐项报告 PASS/FAIL。
- **(F) 复测：**每一步合入前后在同机交错运行（A-B-A-B），带调用方帧采样，记录 load，比较等待占比、worker 等锁占比与 makespan/N。各步通过线：
  - #1547：N=20 时 `_matches_home` 的等待占比低于 2%，worker 二次取锁消失（每条命令取锁一次），makespan/N 不劣于基线，并且对读语义变化的独立评审结论为无缺陷。
  - #1546：同会话无丢失测试通过。合入后在 dev 上与 #1547 之前的基线交错复测，两步合计的 makespan/N 不高于基线的 0.8 倍。
  - 规则变更（2026-12-21，协调者裁定）：原定 #1547 单独达到 0.8 倍。实测 #1547 为 0.85、0.81 倍，剩余等待 87% 在全局 `_FILE_LOCK` 上，正是 #1546 要去掉的，所以 0.8 倍改为两步合计判定。合计未达时，#1547 的剩余项重新打开。
  - #1550：安静主机上 native 的 N=20 p50 ≤ 3 × N=1 的 p50。达不到时 G4 交负责人决定。
- **手机兼容：**任何已发布的手机 App 版本都不会收到 `agents` 帧（daemon 对手机订阅不发）。以后要对手机发，先在 hello 中协商新能力，未协商的版本行为不变。
- **目录陈旧上限：**安全重读存在期间最长 60 s；删除后以事件延迟为准，验收时测量并报告 p95。
- native 后端、原生壳、手机分别报告，未测记 UNKNOWN。

## 契约与边界产物（#1543）

- **手写输入：**
  - `src/mobe/core/edge/api/request_catalog/daemon/subscription.py`：类型枚举加 `agents`，新增帧定义与可回放的 `agents` 示例；
  - `contract/daemon-request/README.md`、`contract/mobile-bridge/README.md`：手机不收 `agents`，以后按能力协商；
  - `contract/gui-session/README.md`：host 内部订阅与名额。
- **生成物（清单见 `scripts/ci/architecture-review-generated.json`）：**
  - `contract/daemon-request/openapi.json`，由 `scripts/verify/dump_daemon_openapi.py` 生成；
  - `src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json`，由 `scripts/verify/dump_daemon_request_declarations.py` 生成；
  - `gui/src/client/generated/{index,types}.ts`、`gui/src/dev/contract-mock/contract.generated.json`，由 `gui/scripts/generate-client.mjs` 与 `generate-reference-client.mjs` 生成；
  - `tests/daemon/golden/snapshots/*` 的声明快照与摘要。
- **边界：**
  - 新的回调端口放在被调方所在层的 `ports`，由 `core/app` 组合根注入；
  - `scripts/ci/module-boundary-baseline.json` 与 `scripts/ci/application-port-baseline.json` 只能剪除，不能新增行。
- **测试：**
  - GUI 解码器接受恰好四字段的 `agents`，拒绝五字段；
  - request_http 逐帧 schema 校验接受 `agents`；
  - 手机流不出现 `agents` 且 `seq` 连续；
  - Contract Mock 能回放 `agents` 示例。
- **声明：**错误码不变。PR 同步 `contract/`，正文写明 `Contract-Impact`。

## 不做 / UNKNOWN

- daemon 空闲 CPU 与线程数不在本设计范围，复测之后另议。订阅 hub 的约 0.1 s 唤醒与 0.5 s 重新授权也属于这类短超时循环，本设计不新增依赖它的逻辑，是否改为纯事件驱动随空闲 CPU 议题一起决定。
- 不新增 IPC epoch 栅栏和错误码。
- 手机不接收 `agents` 帧，以后按能力协商开启。
- **UNKNOWN：**
  - 空闲 `refresh` 长尾在 `GuiRuntimeHost._lock`、`_refresh_lock` 与 daemon 之间如何分配；
  - 持锁时间由 GIL、I/O 还是 actor 引擎决定；
  - 真实长跑 daemon 的就绪变化频率。

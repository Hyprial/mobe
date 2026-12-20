# GUI 剩余轮询改为订阅，会话写入去掉全局锁

2026-12-20 · #1541（父议题 #1540）· 设计提案待审，实现 #1542–#1547 未开始 · 决策：[轮询改订阅](../reference/decisions.md#d-gui-push-polls)、[会话写锁](../reference/decisions.md#d-conversation-write-lock)

负责人 2026-12-20：「三个轮询按你的建议去改，那两把锁看起来都可以按照 CRDT 的方法去掉？」本文先回答这个问题，再给出改法和切片。

## 结论

- **轮询：**session 状态 1 s、Agent 目录 2 s 两个浏览器轮询，以及 host 每请求一次的 `ping` 探测，都改为由现有 `daemon.subscribe` 流驱动。host 每 0.5 s 一次的 principal watcher ping 也在流健康时停止。新增一个公开帧类型 `agents`，不新增 `session` 帧，也不新增错误码。
- **两把锁不能都去掉。**CRDT 合并让写入**不需要排序**，但每个内存中的 pycrdt Doc 和每个 space 的提交日志仍然只能**一次一个写者**。
  - 全局 `_FILE_LOCK` 可以去掉，改为按会话的锁。
  - space 的单写者不能靠 CRDT 去掉。每条消息写入都同时改该 space 共享的 tree Doc，并经同一个 `batch.pending` 提交。另外，消息写本来就不在调用线程上取 `authority_lock`。
- **因此「不同会话并发写的延迟随 N 平坦」不能靠换锁得到。**调用方采样显示，space 的唯一写者被调用线程上的读取饿住，其中大部分读取来自每条消息重复做的归属解析。先减少这些读取（G0、G5、G2），再换成按会话的锁，最后做批量提交（G1）。只换锁不会变平，实测还可能变慢（§B.6）。

## 现状证据

取自 2026-12-20 群聊延迟复测（`57ca22e4e7`，macOS arm64，reference-abi，隔离 home）：

- **空闲 90 s 可见页面：**`/daemon/session/status` 89 次（间隔 p50 1006 ms），`agent.list` 42 次（p50 2077 ms），`conversations.history` 0 次。
- **host 每请求探测：**host 侧 `refresh` 在发帖路径上 p50 3.6 ms。空闲窗口内 p50 26.5 / p95 550 ms（n=58，高负载）。
- **并发写（F）：**N 个 Agent 同时向**各自不同**的群 `message.send`，N=1/5/20 时 IPC 往返 p50 为 18.8 / 98.5 / 562 ms（load 26–36）。`GroupLog.append` p50 从 5.1 ms 升到 359 ms。
- **(F) 锁等待采样：**N=20 时在途样本 54.9% 停在 `_FILE_LOCK`，35.9% 停在 `document/model.py:287` 的 `authority_lock`，5.3% 停在 `space_state.py:489` 的 `waiter.done.wait()`。
- **范围：**以上只覆盖 reference-abi 与 Agent 群消息，native 后端的 (F) 由另一测量线补测。机器负载会改变绝对值，所以本文只依赖量级和比例。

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

- `createHistoryWatcher` 增加 `ended(reason)` 回调。任何流结束（`refused`、`disconnected`、终止性 `catalog`）以及页面回到前台时，读一次 `session/status`。
- `catalogChangePending` 的握手改为在触发请求的回执之后立即排队（0 ms 定时器），不再等下一个 1 s 节拍。这保留「先交付回执再握手」的顺序。
- 恢复期间（`recovery` 已设）保留 1 s 重试，截止时间仍为 30 s。会话过期用 `expiresAt` 定时器。
- 没有流能力（`watchHistory` 缺失）时保留 1 s 轮询。[变更订阅设计](gui-sse-2026-12-18.md)只禁止为历史恢复两秒轮询，不涉及会话监视。

**不新增 `session` 帧。**换绑时必须先断旧流，旧主体不得收到新绑定的任何信息（[变更订阅设计](gui-sse-2026-12-18.md) §2）。关流加一次 `session/status` 读取已经给出同样的结果。

### A.3 `agents` 帧（#1543，契约变化）

`daemon.subscribe` 的结果 `oneOf` 增加第四种帧，字段与 `catalog` 相同，只是提示，不带行数据、Agent 标识或凭据：

```json
{"type":"agents","seq":3,"epoch":"e2","phase":"serving"}
```

- **不终止流**（`catalog` 终止并强制重握手，所以不能复用）。
- **合并：**每个订阅一个 `agents` 脏标记，像 `history` 一样在下一次唤醒时最多发一帧。
- **只发给可调用 `agent.list` 的订阅：**桌面 IPC 路径和 host 自身的订阅打开 `agents=True`。手机 `mobile/stream` 保持默认 `False`，bootstrap（无 owner）的 hub 不接 Agent 变更源。
- **为什么手机要在 daemon 侧关掉：**旧手机 App 内置的 GUI 解码器严格校验帧类型，遇到未知类型会断开重连，并在每次 Agent 活动时反复提示「更新中断」。手机没有 `agent.list`（不在 `MOBILE_WHITELIST`）。在编码器里丢帧会造成 `seq` 缺口，同样被判为无效。以后手机需要时，在 hello 中协商新能力再开启。
- **变更源。**目录行是读取时由注册表、期望状态、worker 快照、心跳和时钟合成的（`agents_registry.py:671-718`），没有单一写入点。daemon 以注入的回调端口通知 `SubscriptionHub.agents_changed()`，`core/domain` 不导入 `core/app`。回调挂在以下位置：
  - Agent 注册表写入：`registry/_records.py`、`registry/_lifecycle.py`，覆盖创建、改名、配置、删除、会话引用和阻断。
  - 期望状态提交：`runtime/agent/desired_state/store.py` 的 `save` 以及 `mark_harness_*`、`shelve_*`，覆盖启动、停止、重置和 harness 失败。
  - 心跳：`liveness.py` 的 `bind`、`release`，以及 `touch` 由陈旧转为新鲜的那一次。
  - 心跳过期：交互式 Agent 12 s 无心跳就算离线，期间不写任何东西。daemon 用引擎已有的定时能力（`TimerService.send_after`，`core/engine/port/engine.py:20`）只保留**一个**定时器，指向所有 Agent 中最早的 `last_seen + ttl`。每次 `touch` 时按需重排，不按 Agent 开线程。到期命令投递给持有心跳表的 actor，在其回合内比较并通知，不做阻塞等待，符合 KP-213 与 actor-turn-audit。实现时在 PR 中写明接收命令的是哪个 actor。测试用假时钟和假定时器，断言跨过 TTL 时恰好发出一帧 `agents`，提前重排时不发。
- **安全重读：**`runState` 与恢复投影来自时间和 actor 状态，没有写入钩子。GUI 在页面可见时保留 60 s 一次的安全重读，直到验收证明钩子完整、没有漏掉的迁移，再另行删除。
  - 模型绑定写入（`desired_state/bindings/store.py` 的 `ModelBindingStore._write`）与 Agent cell 成员更新（`cell_admin.update_agent_cell`），这两处不经上面的写入点。
- **与主 Agent 线（#1534）的顺序：**生成的契约文件必然冲突。本切片在 #1534 合入后从 dev 重新生成。`agent.reset` 跨六个写入口（停止运行、移除 harness、清模型绑定、cell 更新、注册表保存、工作区），因此在 reset 处理完成处再显式通知一次，位置在 #1534 合入后与该线核对。主 Agent 标记随注册表保存发出。

### A.4 GUI Agent 目录（#1544）

- 解码器接受四字段的 `agents` 帧，拒绝多余字段。
- 全页共享**一个**目录存储，取代每个使用方各开一个 2 s 定时器。收到 `agents` 帧或任何 `reset` 后合并重读一次 `agent.list`，这就是「重连后读一次」。
- 可见时 60 s 安全重读。没有流能力时保留 2 s 轮询。

### A.5 host 以自身订阅代替探测（#1545）

- host 为每个绑定持有**一条内部订阅**（owner 绑定用 `{"from": owner}`，bootstrap 用 `{}`）。它走独立连接，不进 `GuiRuntimeHost._lock`，占 daemon 32 条订阅名额中的 1 条，换绑和关闭时停止。
- **跳过探测的条件：**流健康，即 45 s 内收到过帧或心跳，最后一帧的 `(epoch, phase)` 与当前视图一致，而且没有结束。否则下一个请求照旧探测并在需要时重取目录。
- **就绪由推送送达：**同一 epoch、同一阶段内的就绪变化（如 Lark 客户端接入、onboarding host 注册）由就绪的拥有方经注入的回调端口调用 `SubscriptionHub.readiness_changed()`，与 `agents_changed()` 同一种端口。hub 只在收到推送后重读一次 `catalogReadiness`，与当前值比较，变化时发终止性 `catalog` 帧。帧字段不变。不在 hub 每次唤醒（约 0.1 s）时重读就绪，以免再加一个短超时空闲循环。
- `observe_catalog` 发现不一致时直接把视图标为过期，而不是只返回布尔值。
- **重启竞态：**请求可能在 host 得知 EOF 之前用旧视图发出，窗口从约 1 ms 变为流延迟（≤0.5 s）。daemon 已按自身状态回答 `DAEMON_UNAVAILABLE` 或 `DAEMON_RESTORING`，两者都是 `not-dispatched`。只有在 `not-dispatched` 时，host 才强制刷新并**重试一次**。`unknown` 结果和已派发的写入从不重试，这与[目录刷新设计](gui-catalog-2026-12-18.md) §3 一致。另一种做法是让 IPC 信封携带 `expectedEpoch`、daemon 用新错误码拒绝。那需要改 kernel 信封并登记错误码，本设计不采用。
- **owner 核对改由什么承担：**
  - 探测里的 `onboarding.status` 用来发现 owner 变化。owner 只在登录、登出、重新登录时变化，这些都会先 `seal()` 全部订阅（`onboarding/__init__.py:189`），host 的内部流随即结束，下一个请求回到探测。
  - principal watcher 在流结束时立即醒来核对 owner。流健康时不再每 0.5 s ping。daemon 不可达时仍按 0.5 s 探测，直到流重新建立。
  - 窗口上界是「`seal()` 到 host 读到流 EOF」，同机 IPC 内为毫秒级。业务请求的逐次授权仍由 daemon 按 host 注入的身份核验，不依赖这条流。
- **验收：**空闲 100 个请求不产生 `ping` 或 `onboarding.status` 调用，今天是 200 次 IPC。流 EOF 后的下一个请求会探测。同一 epoch 内就绪变化会引发目录重取。重启后 `not-dispatched` 重试一次成功，`unknown` 写入不重试。

### A.6 决策变更

- [目录按 epoch 核对](../reference/decisions.md#d-gui-catalog)保留「身份、就绪、契约与逐次授权检查保留」。本设计把其中「派发前探测」改为「流健康时由流代替」。原行保留，标注继任行，新增行写明替代范围。逐次授权、契约 pin 与响应头核对不变。
- [变更订阅设计](gui-sse-2026-12-18.md) §2 中「流不是调用授权或静态缓存的有效性证明」改为：流**仍不是**调用授权的证明，但 host 自己持有、且健康的流可以证明静态目录仍然有效。[目录刷新设计](gui-catalog-2026-12-18.md)「与 #1286 的分工」一节同样加注失效范围。两处都在本 PR 修改。

## B. 两把写锁

### B.1 `_FILE_LOCK` 为什么是全局的

- 它随 `record/blocks/__init__.py` 在 #767 引入（提交 `f57c6cad52`）。#787 在锁内加入 `stale-write` 重试，#806 为点赞加入 `retry=False`。
- 这些 PR 正文、评审、设计文档、决策表和已知问题中，都没有说明为什么要全局而不是按文件。[会话块设计](conversation-recap-blocks-2026-12-13.md)对并发只有一句：「并发依照文档原生 CRDT 规则收敛」。
- **它实际保护了四件事：**
  1. **本机写者之间不互相 `stale-write`：**块写入必须带 `expect_version`，每次本地写入都会推进版本，同一文件的两个本地写者会互相使旧版本失效。按会话的锁同样能保护。
  2. **回调里读别的文件：**`GroupLog.associate` 写子对话时读根群（`groups/log.py:183-189`）。这是全局锁顺带提供的跨文件一致性。远端更新从不取这把锁，所以它也只对本机写者成立。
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
   - 采用固定条带：64 个 `RLock`，按会话 ID 哈希选取。不用无界字典，保留可重入。
   - **规则：一次只持有一把会话锁。**两个会话可能落在同一条带上，`RLock` 会静默允许同线程再次进入，所以这条规则禁止的是「持有一个会话时再取另一个会话」，不论是否同条带。测试环境下记录每个线程当前持有的会话 ID，取第二个不同会话时断言失败。合并前评审逐个核对。`associate` 不再依赖锁读根群，改为把根群版本带进回调重新核对。这同时覆盖远端更新，旧的全局锁对远端更新从未生效。
2. **`_space_lock[space]`**，不变。它是 space 的 Doc 与提交日志的唯一写者互斥，写入只在 lane worker 上取。
3. 门面登记用的 `self._lock` 与 `BlockStore` 缓存锁，仍是叶子锁。

**死锁分析：**

- 调用方先取会话锁，再经门面取 space 锁或等待 space actor。lane worker 只取 space 锁，从不回调 `update_blocks`。
- `on_commit` 钩子在 `update_blocks` 返回后执行（`log.py:190,299`，`blocks/__init__.py:320`）。
- 因此不成环。

**合并前检查：**逐个核对 `update_blocks` 调用方的 `change` 回调，确认没有其他回调读取别的会话 ID。全局锁曾顺带保护这类读取。

**锁可能跨越 effect 等待：**`_wait_for_effect` 最长 60 s。今天这段等待持有全局锁，一个慢 effect 会卡住所有会话。改后只卡住一个会话。

**准入随锁一起改（同一切片，不作为后续）：**全局锁去掉后，N 个并行写者可能超过 space 命令队列 64 或 effect 预留 32，此时得到 `resource-exhausted`，不再排队。`update_blocks` 对它做有界退避重试，另加一个按进程的并发上限，具体值由测试定。测试必须用超过 64 个写者，N=20 测不出来。

### B.5 让不同会话真正并行（#1547、#1546、#1550）

以下都保持「每个 space 一个写者」，不改存储格式。顺序按 B.6 的调用方采样排定：

1. **G0 缓存归属解析（#1547）：**每条群消息的 `read_status`、`write_space`、`read_spaces` 都经 `home_spaces` → `_matches_home`（`app/composition/cells/spaces.py:135-160`），对每个 owner home space 读一次 `space_meta` 和 `members`，每条消息要读好几次。这些读取占全部处理中样本的 25–30%。改为按 meta 文档已提交版本失效的快照：本地与远端的成员变更都会推进该版本，避免把写入路由到 owner 已不独占的 space。
2. **G5 每条命令只取一次 space 锁（#1547）：**lane worker 提交后为调用 `registry.end_command()` 再取一次 `_space_lock`（`coordinator/host.py:210-214`），这一次等待占 worker 样本的 22–25%。把它并入同一次持锁，或改为无锁解除钉住。
3. **G2 快照读不排队（#1547）：**每次提交后发布不可变的 `(version, text)` 文档快照，与现有向量表的做法相同。`read_text_snapshot`、`stat`、已提交文档的 `read_text` 与回读改从快照回答，不再取 `_space_lock`。这去掉剩余的读取队列和写者饥饿。
4. **会话锁（#1546，B.4）：**前三步去掉读压力之后才有收益。可以并行开发，但只在 #1547 合入后、交错复测不劣于基线时合入。
5. **G1 批量提交（#1550）：**space actor 一次取空邮箱中的全部写命令，各自做 Doc 操作，然后只提交**一次** `StateStore` 批次：一个 `batch.pending`。k 条消息的 fsync 级步骤从约 5k 次降到约 k+4 次。fsync 类工作约占 worker 忙时的 50–55%，所以 G1 最多省下约一半服务时间。批次失败时其中每条写入都失败，由各自调用方按现有规则处理；失败恢复按批次进行，`StateStoreBroken` 仍丢弃该 space 的 Doc。
6. **G3 少一次往返（#1550）：**写命令返回它提交的值，回读改用这份结果。这仍是「读回已存的内容」，只是由存储它的 actor 回答。
7. **不采用 G4：**按文档拆 `batch.pending`，或让内容写入不取 space 锁。只有这样不同文件的提交才能在同一 space 内真正并行，但它改变 OrgFS 设计 §2.4，需要负责人另行决定。先测 G0–G3 的效果。

**KP-213：**以上都不新增 actor 回合内的阻塞等待。`with lock:` 不在扫描范围内。G1 在已有的 space actor 内完成。按会话建 actor 会新增 `tell` 加等待，因此不采用。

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
- 这组数字只用于判断排队点，不作为收益估计。每一步在安静主机或固定 CPU 上，用 reference-abi 和 native 交替复测。

### B.7 测试

| 要证明 | 已有 | 新增（先失败） |
|---|---|---|
| 不同会话不互相阻塞 | 无 | 会话 B 的 `change` 回调停在 Event 上时，会话 A 的写入照常完成；非 CI 基准：(F) 测量器 N=1/5/20 |
| 同会话并发写不丢消息 | `groups/test_group_log.py:283` 等 | M>2 线程跨两个会话，逐条核对不丢；`associate` 与根群成员变更并发 |
| 超过队列上限时不报错 | 无 | 超过 64 个并发写者，结果为有界等待而不是 `resource-exhausted` |
| 跨副本收敛 | `orgfs/contracts/multinode/test_convergence.py` 等 | G1：一次批量提交包含多个文件和一条远端更新，重开后收敛 |
| G0 归属缓存不过期 | 无 | 本地与远端成员变更后，下一次写入按新成员表选择 space；缓存命中时不调用 `space_meta`、`members` |
| G5 单次持锁 | 无 | 一条写命令在 lane worker 上只取一次 `_space_lock` |
| G2 快照一致 | 无 | 提交后快照的版本与 `stat` 一致；并发读不进入 `model.py:287` |

## 切片与顺序

| 议题 | 内容 | 依赖 | 主要文件 |
|---|---|---|---|
| #1542 | 会话监视流驱动 | 无 | `gui/src/app/backend/{session-watch,connection,types}.ts` |
| #1543 | `agents` 帧与变更源 | #1534 合入 | `subscription/{hub,__init__}.py`、`request_catalog/daemon/subscription.py`、`registry/{_records,_lifecycle}.py`、`desired_state/store.py`、`liveness.py`、生成的契约文件 |
| #1544 | GUI 目录由帧驱动 | #1543 | `gui/src/client/subscription.ts`、`connection.ts`（#1542 之后）、`capabilities.tsx`、`use-agent-directory.ts` |
| #1545 | host 订阅代替探测和 watcher ping | #1543（共用 `subscription/__init__.py`） | `request_http/server.py`、`request_http/streams/`、`kernel/impl/ipc/gui_host.py` |
| #1547 | 读取不排提交队列：G0、G5、G2 | 无 | `app/composition/cells/spaces.py`、`replicated_spaces/document/`（`coordinator/host.py`、`coordinator/registry.py`、`model.py`） |
| #1546 | 会话锁与准入 | 可并行开发，#1547 合入且复测不劣后再合入 | `record/blocks/__init__.py`、`groups/log.py` |
| #1550 | 批量提交与返回已存值：G1、G3 | #1547、#1546 | `replicated_spaces/document/space_state.py`、`state/files.py`、`coordinator/commit.py` |

- #1542、#1545、#1546、#1547 可以立即并行开发（每次最多三个）。#1546 在 #1547 之后合入，#1550 在两者之后，#1543 在 #1534 之后，#1544 在 #1543 之后。
- 每个切片：先写会失败的测试，跑焦点测试、结构与模块边界门（完整 40 位 `--base-ref`），全量 pytest 由 CI 分片完成。GUI 切片另跑 Vitest 与 `check_gui_*`，因为默认 gate 不跑它们。

## 验收

- **空闲 90 s 可见页面：**
  - `session/status` 0 次；
  - `agent.list` 不超过 2 次（安全重读）；
  - host 侧 `ping` 与 `onboarding.status` 0 次；
  - 发帖与入站延迟不劣于复测基线。
- **真实 daemon 场景：**重启、登录、登出、Agent 启停与离线都能在 DOM 中看到变化，逐项报告 PASS/FAIL。
- **(F) 复测：**每一步合入前后在同机交错运行（A-B-A-B），带调用方帧采样，记录 load，比较等待占比、worker 等锁占比与 makespan/N。
  - #1547 之后：`model.py:287` 的归属解析与 `end_command` 二次取锁消失，makespan/N 下降。
  - #1546 之后：不劣于 #1547 的结果。
  - #1550 之后：目标是不同会话的延迟随 N 基本平坦。若仍随 N 线性增长，据此决定是否提出 G4。
- native 后端、原生壳、手机分别报告，未测记 UNKNOWN。

## 不做 / UNKNOWN

- daemon 空闲 CPU 与线程数不在本设计范围，复测之后另议。订阅 hub 的约 0.1 s 唤醒与 0.5 s 重新授权也属于这类短超时循环，本设计不新增依赖它的逻辑，是否改为纯事件驱动随空闲 CPU 议题一起决定。
- 不新增 IPC epoch 栅栏和错误码。
- 手机不接收 `agents` 帧，以后按能力协商开启。
- **UNKNOWN：**
  - 空闲 `refresh` 长尾在 `GuiRuntimeHost._lock`、`_refresh_lock` 与 daemon 之间如何分配；
  - 持锁时间由 GIL、I/O 还是 actor 引擎决定；
  - native 后端下的 (F)；
  - 真实长跑 daemon 的就绪变化频率。

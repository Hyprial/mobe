# zenoh 搬进 Rust：会话、断线恢复与会话管理

当前状态：部分实现（S1 至 S4a 已由 #1610 合入 dev（`a6cc8988c0`，2026-12-24），#3536 完成 S5 中 `wiring/transport.py` 的会话打开结果拆分并补齐启动回滚，默认仍为 Python；未实现：S5 其余调用方切换与 presence 迁移、S6 测试与脚本、S4b 默认改为 Rust、内部版验证通过后紧接着 S7 与 S4c 删除 Python 实现）

#1556（父议题 #1555）· 2026-12-20（2026-12-21 按评审修订）· 已批准 · [决策](../reference/decisions.md#d-zenoh-rust)

负责人 2026-12-20：「现在就直接搬到 Rust（连带断线恢复和会话管理），这样对移动端的支持也有帮助，同时预防未来开发过程中滥用 zenoh 功能。请设计并规划并行实现。」

负责人 2026-12-23（t1rd 转达）：「zenoh 改用 Rust：我建议完成后就直接删去Python中的zenoh依赖，以免其他开发者误用重新引入，改为全部使用PyO3提供的业务调用接口」。这取代 PD-2「两套实现并存一个发布周期」，影响第 2.6、3、4、6、7、8 节，并新增 2.7 节。

本文以 dev `a512278fd7e` 为基线。「实测」指读源码、跑命令或查 CI 记录得到的结果，「推断」指据此得出的设计判断。第一轮评审（10 项）的处理见第 11 节。

## 1. 现状

### 1.1 Python 中的 zenoh

daemon 依赖 `eclipse-zenoh==1.9.0`（`pyproject.toml:30`）。直接 `import zenoh` 的共 8 处：

| 文件 | 作用 | 处置 |
|---|---|---|
| `core/edge/adapters/transport/transport/zenoh/config.py` | 由带类型配置生成 JSON5，`Config.from_json5` | S1 移入 Rust，S7 删除 |
| `core/edge/adapters/transport/transport/zenoh/transport.py` | 原生适配器：打开会话、数据操作、声明、诊断监听、重建、关闭 | S1/S2 移入 Rust，S7 删除 |
| `core/edge/adapters/transport/transport/session_recovery.py` | 闭会话重开、degraded 恢复、健康快照 | S2 移入 Rust，S7 删除 |
| `scripts/verify/zenoh-capability/{_common,liveliness,queryable,storage}.py` | 早期 P1 能力探针 | S6 删除 |
| `tests/daemon/transport/query/test_transport_query_payload.py` | 真实会话测试查询生命周期与全部应答 | S6 改为对两种实现参数化 |

另有使用 Python 原生适配器而不直接导入的：`tests/conftest.py` 的会话预热、`sidecar/e2e-zenoh-slots/run_slots_e2e.py`、`contract/e2e` 若干运行器、`core/domain/cells/kinds/org/mesh.py` 的 `isinstance(session, (ZenohTransport, TransportSessionAuthority))`、`netendpoints/endpoints.py` 的 `_open_transport`。

### 1.2 两层结构：authority 与原生适配器

```text
业务（inbox、OrgFS、teleport、presence、org mesh、direct users ……）
   │ TransportSession（数据面）+ 若干按 getattr 取用的控制方法
   ▼
TransportSessionAuthority（session_actor.py）   代数隔离、回调准入与 token FIFO、重建 hook、
   │                                            history 恢复、effect 通道、close 托管
   ▼
ZenohTransport（zenoh/transport.py 等）        zenoh 会话、原生回调通道、查询托管、重开与
                                                degraded 恢复、链路诊断、锁诊断
```

本线只替换下层。负责人裁定（t1rd，2026-12-21）：authority 继续负责代数隔离、回调准入和重建 hook，本线不承诺缩减 `session_actor.py`。

authority 对原生适配器要求的完整协议（`session_actor.py`、`session_recovery.py` 实测）：

| 方法 | 返回 | 用途 |
|---|---|---|
| `put`、`get`、`query`、`get_liveliness`、`subscribe`、`declare_queryable`、`declare_query_handler`、`declare_liveliness`、`observe_liveliness` | 同 `TransportSession`；`NativeTransport` 上 `subscribe`、`observe_liveliness`、`declare_queryable`、`declare_query_handler` 多一个关键字参数 `generation: int`（2.3 节） | 数据面，经 authority 的 data effect 通道调用 |
| `close(deadline: float \| None = None)` | `None`，超时抛 `TimeoutError` | `deadline` 是剩余秒数，`None` 取 5 秒；可重复调用，见 2.5 节 |
| `config`（属性） | 当前配置（`listen`、`connect` 等） | authority 投影；启动时读 `listen`（`wiring/transport.py:438-444`） |
| `callback_overflow_count()` | `int` | authority 投影：计数增加即标记 history 不完整并调度恢复（`session_actor.py:488-509`） |
| `reconfigure_connect(endpoints)` | `None`，失败抛出 | forwarding 重拨（`forwarding.py:623,718-756`） |
| `on_rebuild(hook)` | 撤销函数 | 原生重建（重开、重拨、degraded 恢复）安装新会话前调用，重建前清空 presence（`zenoh/presence.py:88`） |
| `on_rebuild_complete(hook)` | 撤销函数 | 原生重建重放完成后调用（presence `zenoh/presence.py:89-92`、OrgFS `directory.py:593-596`、`sync/space.py:180-183`） |
| `session_health()` | 1.4 节字段的 dict | `ps.zenoh.session`（`status/refresh.py:306-319`） |
| `set_endpoint_peers(peers)` | `None` | 链路归属映射，不触发重建（`forwarding.py:545-549,622-626`、`wiring/transport.py:435-437`） |
| `link_diagnostic_counters()` | `{"map_peer_remap", "zenoh_link_delete"}` | forwarding 状态（`forwarding.py:346-357`） |
| `lock_holder()` | 线程、角色、持有秒数、栈，或 `None` | 维护看门狗（`maintenance.py:92-94`） |
| `query_status()` | 查询托管投影 | 仅测试与诊断，不作为业务接口 |

两种 hook 的合同相同：登记返回撤销函数，撤销后不再调用；登记在原生重建中跨会话保留，不随声明重放而重复登记；hook 在重开锁之外、不持任何 Rust 锁时调用，hook 抛异常只计数并记事件，不影响重建结果；`close` 之后登记返回空操作撤销函数。authority 仍在自己的 control effect 里登记 hook 并按 token 撤销（`session_actor.py:945-951`），这部分不变。

authority 本身对外的控制面，今天按 `getattr` 取用：`session_health`、`link_diagnostic_counters`、`set_endpoint_peers`、`reconfigure_connect`、`lock_holder`、`on_rebuild`、`on_rebuild_complete`（`zenoh/presence.py:89-92`、OrgFS `composition/directory.py:593-596`、`sync/space.py:180-183`）和 `config`。

### 1.3 会话管理、恢复与关闭（必须保持）

逐条迁移的状态转移见 2.5 节。要点：原生回调只做有界非阻塞交接；已接收的查询句柄在应答或丢弃前一直持有；`session closed` 异常触发一次比较交换式重开；重拨先停收并排空查询，旧会话 close 抛错也继续开新会话，新配置失败退回旧配置，两者都失败进入 degraded 并按 1、2、4、8、16、30 秒退避；重放失败发 `zenoh.session.replay_failed` 且会话可用；close 失败可以重试，不留下已关闭的会话。

### 1.4 已发布的面（契约，不变）

- 状态：`ps.zenoh` 的 `listen`、`connect`、`session`、`isolated`、`isolation.*`；`session` 的 `state`（`open`、`closed`、`degraded`、`rebuilding`）、`rebuildingSinceMs`、`recoveryAttempts`、`recoveryLastError`、`generation`、`counters.zenoh_link_delete` 与刷新字段（`contract/daemon-lifecycle/storage-restart.md`）。本线只新增 `ps.zenoh.transport`（2.6 节）。
- 事件：`zenoh.session.{opened,closed,rebuilt,reopened,replay_failed}`、`zenoh.link.event`、`zenoh.forwarding.map_peer_remap`、`zenoh.diagnostic.unavailable`、`zenoh.diagnostic.dropped`、`zenoh.subscriber.overflow`、`zenoh.subscriber.callback_failed`、`zenoh.queryable.{overflow,callback_failed,drop_failed,retire_failed}`、`zenoh.lock.wait_exceeded`、`zenoh.put.slow`。
- 行为契约：`contract/e2e` 的 21、24、28 与半开重连运行器；`contract/daemon-lifecycle/network-link-observability.md`。
- doctor 的 `zenoh` 行（`cli/commands/doctor/zenoh.py`）。

### 1.5 键族（实测，27 族）

全部在 `mobe/v1/` 下。21 族由 `core/runtime/ports/transport/keys.py` 的 `KeySpace` 构造，6 族是业务模块自建的：

| 族（`mobe/v1/` 之后） | 操作 |
|---|---|
| `inbox/<actor>/<msg>`、`inbox/<actor>/**` | put、subscribe |
| `receipt/<sender>/<msg>`、`receipt/**` | get、queryable |
| `fetch-receipt/<sender>/<msg>`、`fetch-receipt/**` | put、queryable、subscribe |
| `custody/<mailbox>/<msg>`、`custody/<mailbox>/**` | put、subscribe |
| `custody-receipt/<sender>/<msg>`、`custody-receipt/**` | get、queryable |
| `system-notice/<node>/<msg>`、`…/<node>/**` | put、subscribe |
| `progress/<node>/<msg>`、`…/<node>/**` | put、subscribe |
| `liveliness/actor/<actor>`、`liveliness/actor/*` | liveliness 声明、观察、读 |
| `liveliness/mailbox/<node>`、`liveliness/mailbox/*` | liveliness 声明、观察、读 |
| `liveliness/daemon/<node>/<gen>`、`…/<node>/*` | liveliness 声明、观察 |
| `user/<owner>/<msg>`、`user/**` | put、subscribe |
| `user-receipt/<sender>/<msg>`、`user-receipt/**` | get、queryable |
| `user-status/<owner>/<sender>/<key>`、`user-status/**` | get、queryable |
| `org/context/<node>`、`org/context/*` | put、subscribe |
| `org/request/<node>`、`org/request/*` | queryable、get |
| `agent-teleport/<node>/<phase>/<op>`、`agent-teleport/<node>/**` | query、query handler |
| `org/fs/blob/<digest>`、`org/fs/blob/*` | query、query handler |
| `org/fs/announce/<node>`、`org/fs/announce/*` | put、subscribe |
| `org/fs3/sync/<space>/<node>` | query、query handler |
| `org/fs3/update/<space>` | put、subscribe |
| `msg/status/<sender>`、`msg/status/<sender>/<msg>`、`msg/status/**` | get、queryable |
| `feed-read/<device>`（`composition/feed_recovery/channel.py:117`） | query、query handler |
| `user-device/<owner>/<device>`（`composition/cell_delivery/peer.py:28`） | query、query handler |
| `owner-direct/v1/<device>`（`messaging/direct_users/owner.py:151`） | query、query handler |
| `dm/<device>`（`messaging/direct_users/peer.py:221`） | query、query handler |
| `group/v1/<device>`（`inbox_surface/groups/remote/channel.py:34`） | query、query handler |
| `pac-workflow/<issuer>/<node>/{request,reply/<token>,reply/*}`（`dispatch/remote/wire.py:16`） | put、subscribe |

另有 `registry/<actor>` 与 `receipt/<sender>/**` 两个已定义但无调用的构造器，不进允许列表。

### 1.6 端点（实测）

产品生成和文档中的端点只有 `tcp/` 与 `unixsock-stream/`。Windows 的 forwarding 槽用回环 TCP（zenoh 在 Windows 没有 unixsock-stream，`forwarding/slots/store.py:51-56`）。但今天有四条路可以把别的协议送进 zenoh 配置：

- 环境变量 `MOBE_ZENOH_LISTEN` / `MOBE_ZENOH_CONNECT`，以及 `mobe init --listen/--connect` 的单次覆盖；
- `MOBE_PEER_DISCOVERY_COMMAND` 输出的任意行（`app/bootstrap/discovery.py:282-317`）；
- 首次打开不调用 `_validate_endpoints`（`zenoh/transport.py:140-160`），只有重拨时校验，而该校验接受任意「协议/host:port」；
- desired-state 的 `zenoh` 字段接受任意字符串（文档字符串还提到 QUIC、UDP），但当前启动不读它（`wiring/transport.py:320-325`）。

### 1.7 线程、体积与移动端基线（实测）

- 线程（原生引擎、隔离模式、无对端，延迟复测）：zenoh 原生 3 条，Python 侧相关池 12–13 条，合计占全部线程 6–7%；空闲 CPU 0.00%；20 个 Agent 的 12 秒突发中原生线程仍 0.00%，调用 zenoh 的 Python 线程占全进程 GIL 等待 7–9%。有真实对端：UNKNOWN。性能只按「不变差」验收。
- wheel（Actions run `50535444629`）：28.7–30.0 MB，五个平台构建 158–352 秒。`eclipse-zenoh==1.9.0` 另行安装，wheel 9.1–19.9 MB。
- 手机不使用 zenoh：「手机 → Tailcat → PC 边车 → daemon 移动入口」，帧为长度前缀 JSON（`crates/mobe-client-core/src/wire/frame.rs`）；决策 [X1](../reference/decisions.md#d-phone-needs-computer)。

## 2. 目标结构

```text
业务  ──TransportSession + TransportControl（带类型）──▶  TransportSessionAuthority（Python，保留）
                                                           │ NativeTransport（带类型 Protocol）
                                                           ▼
                         src/mobe/core/edge/adapters/transport/transport/native/   Python 薄适配器
                                                           │ mobe._core.actors.transport
                                                           ▼
                         crates/mobe-py/src/transport/     绑定：回调与查询线程、GIL、异常映射
                                                           ▼
                         crates/mobe-transport/            唯一依赖 zenoh 的 crate，无 PyO3
```

### 2.1 `crates/mobe-transport`

不依赖 PyO3、Ractor 和 Python；公开签名不出现 `zenoh::` 类型。

- 依赖：`zenoh = "=1.9.0"`、`zenoh-runtime = "=1.9.0"`，`default-features = false`，features `transport_tcp`、`unstable`；`[target.'cfg(unix)'.dependencies]` 再为同一依赖加 `transport_unixsock-stream`。不开 `internal`、`shared-memory`、QUIC、TLS、UDP、WebSocket。`unstable` 只因传输与链路事件监听（spike 实测），这些 API 只允许出现在 `src/diagnostics/`。
- 模块：`config`（配置、JSON5、端点校验）、`session`（打开、操作、声明登记、代数）、`query`（查询托管）、`lanes`（原生回调通道）、`keys`（键族校验）、`recovery`（重开、重拨、degraded、重放）、`close`、`diagnostics`（链路、会话事件监听、计数器）、`events`。每目录最多 7 个文件，每文件最多 1000 行（`crates/` 不在结构门禁扫描根内，仍照此执行）。
- 配置：`mode=peer`、listen/connect、多播与 gossip 开关、lease 30 秒、keep-alive 4、重试 500 ms 起 8 秒封顶倍数 2.0、共享内存关闭；生成的 JSON5 与 Python `ZenohConfig.build()` 逐字节相同（黄金样例）。
- 端点校验（PD-1）：打开和重拨前都校验，失败返回 `ConfigInvalid`，不接触网络。只接受 `tcp/<host>:<port>` 与 `unixsock-stream/<绝对路径>`；后者在非 unix 目标上拒绝；带 `?`/`#` 选项的端点拒绝（产品不生成）。daemon 启动时由 Python 端点解析先做同样校验，给出可读错误（2.6 节）。
- 键族校验：允许列表由 1.5 节盘点生成，存为 `contract/transport-wire/families.json`，每族列出允许的操作。它是唯一来源：S3 的 `scripts/ci/gen_transport_families.py` 调用 `KeySpace` 的全部构造器和六个业务自建构造器（1.5 节所列文件），按样例身份生成键并归类，`--check` 模式在 `gate` 的 static job 运行，契约 JSON `contract/transport-wire/families.json` 和 Rust 常量表 `crates/mobe-transport/src/keys/families.rs` 都必须与各自的生成结果逐字节相同；任一构造器增删改键族而未更新盘点，或已生成文件不同，即失败。两份文件只由该生成器写出（S3 是唯一写入者）。`--check` 区分两种情况：`crates/mobe-transport/` 不存在（S1 合入前）时只比对契约文件并输出一行提示，结果通过；crate 目录存在而 Rust 源码缺失或内容不同时失败。Rust 校验直接使用常量表，原生构建摘要覆盖该源码，不手写第二份列表。Rust 按（键族, 操作）检查，列表外一律 `KeyRejected`，不做规范化或解码。键的构造仍由 Python 完成。
- 运行时：zenoh 公开 API 不能接收外部 Tokio 运行时（`zenoh::init(DynamicRuntime)` 在 `internal` 后面），所以不共享引擎运行时。进程入口在启动任何线程之前设置 `ZENOH_RUNTIME='(app:(worker_threads:2),acc:(handover:app),tx:(handover:app),rx:(handover:app),net:(handover:app))'`；外部已设置时保持不变。位置与 umask 相同：`cli/runtime/entry.py:main`（覆盖 `daemon run`）。crate 自己的任务跑在 `ZRuntime::Application` 上。spike：连上对端时 zenoh 线程从 7 条降到 3 条，互通 32/32。

### 2.2 绑定：`mobe._core.actors` 的 `transport` 子模块

负责人裁定：只有一个 cdylib。`crates/mobe-py/src/lib.rs` 的 `actors` 模块初始化时加子模块 `transport`，Python 用 `from mobe._core import actors; actors.transport`（属性访问，不依赖 `import mobe._core.actors.transport`）。随之修改：

- 子模块导出 `TRANSPORT_ABI_VERSION = 1`；`ENGINE_ABI_VERSION` 不变。
- 唯一加载点 `transport/native/loader.py`，失败即关闭（缺扩展、缺子模块、ABI 不符都抛 `TransportUnavailableError`，不退回 Python 实现）；`scripts/ci/check_module_boundaries.py` 的 `NATIVE_MODULE_IMPORTERS` 为该路径加一条许可。
- wheel 的原生导入检查（`build_native_engine.sh` 的导入步骤、`assemble_native_prebuilt.py` 的回执、`verify_tailcat_wheels.py`）增加 `TRANSPORT_ABI_VERSION == 1`。wheel 内文件不变（仍是 `mobe/_core/actors.abi3.so` / `actors.pyd`）。
- Rust 传输需要该扩展；缺失时按 2.6 节失败。

### 2.3 绑定合同（线程、队列、托管、GIL）

本节替代今天 `zenoh/dispatchers.py`、`query_actor.py`（`QueryIoOwner`）的职责；authority 层的回调池、token FIFO、代数检查与 history 恢复不变。Rust 查询准入的旧限额由[决策索引](../reference/decisions.md#d-zenoh-rust-query-admission)取代。

| 项 | 合同 |
|---|---|
| 订阅与 liveliness 观察 | 4 条通道，每条有界 4096（与今天的 `CALLBACK_LANES`、`DEFAULT_CALLBACK_QUEUE_CAPACITY` 相同）。声明时按轮转固定到一条通道，通道内 FIFO。zenoh 回调线程只复制样本并 `try_send`。 |
| 溢出 | 通道满即丢弃，按键表达式计数；第 1 次及每 100 次发 `zenoh.subscriber.overflow`；总数由 `callback_overflow_count()` 给 authority，authority 照旧标记不完整并调度 history 恢复。 |
| 通道线程 | Rust std 线程（不是 Tokio worker）。取出样本后 attach，调用声明时传入的 Python 可调用对象（即 authority 的准入包装，它只做非阻塞准入）；调用期间不持有任何 Rust 锁（GIL-01）。 |
| 回调异常 | 捕获，发 `zenoh.subscriber.callback_failed`，通道继续。authority 的包装自己处理业务回调失败（标记 rejected 并调度恢复）。 |
| 代数 | 只有一个权威代数：authority 的 `_generation`。每个声明方法多一个参数 `generation: int`，authority 传入声明时的代数（今天 `_declare_native(payload, generation)` 已在闭包中捕获，`session_actor.py:704-720`）。Rust 把它存在声明登记里，原样写入该声明产生的每个 `TransportSample.generation`；原生自行重建（重开、degraded 恢复）重放声明时沿用登记中的代数，不改写。authority 用自己的当前代数判断过期，与今天相同。原生会话计数只用于 `session_health().generation`（已发布的诊断字段），任何地方不拿它与 authority 代数比较。 |
| 查询准入 | Rust 会话共享 4 个 worker、512 个排队名额；每个声明的处理函数最多有 256 个未完成查询（排队与执行合计）。任一上限耗尽即丢弃，并沿用按键计数及 `zenoh.queryable.overflow`；不等待 worker。Python 已由 O2a（#2082）采用相同数值：4 个 worker、512 个排队名额、每个声明的处理函数 256 个未完成查询。仍有两处不同：Python 因单个处理函数满额而丢弃时不计数、不发 `zenoh.queryable.overflow`，Rust 会；Python 的 512 可用 `MOBE_ZENOH_QUERY_QUEUE_CAPACITY` 调整，Rust 固定。 |
| 查询托管 | `Query` 放进 Rust RAII 守卫。worker attach 调 Python 处理函数，返回后 detach，逐个应答（应答键规则见下），再 drop。处理函数抛异常时尽力 `reply_err(b"QUERY_HANDLER_FAILED")`，然后 drop。drop 失败保留清理记录并重试，不重跑处理函数。spike 实测：查询的最终响应在 drop 时发出，因此 drop 不得延后。 |
| 重拨前排空 | `reconfigure_connect` 先暂停查询准入并等在途清零（上限 5 秒）；超时恢复准入并抛 `TimeoutError`，会话不变。 |
| 同步操作 | put/get/query/liveliness 读由 Python 线程（authority 的 effect 通道）调用。绑定先 `py.detach`（GIL-02），再阻塞等待跑在 `ZRuntime::Application` 上的 future；等待期间不持有 Rust 锁。超时与锁等待上限同今天（`MOBE_ZENOH_LOCK_WAIT_SECONDS`）。 |
| 重入 | 回调或查询处理函数可以经 authority 调传输操作。不会死锁的原因：zenoh 回调线程从不等待 Python；通道和查询 worker 不是 zenoh 的运行时线程；同步操作不持锁等待；查询处理函数向本会话自己的 queryable 发查询时，由另一个查询 worker 处理，4 个都忙时新查询被 drop，发起方在自己的超时内返回空结果。S4 为这几种情形各写一个测试。 |
| 引擎 | 不经过引擎邮箱，不调 actor turn；authority 的 effect 通道照旧。S4、S5 运行 actor turn 审计，不新增阻塞等待账本行。 |
| 自由线程 | 只用 Rust 同步原语（FREE-01）；不同通道的回调可并行（FREE-02）；模块仍声明 `gil_used = false`（FREE-03）。S4 对上述路径跑 GIL-01、GIL-02、FREE-01–03 一致性测试。 |
| 进程退出 | 出口门关闭后，通道、查询和事件线程不得再进入 Python：样本丢弃，查询不应答，线程停在门外，不阻挡进程退出。#1610 尚未做到；由 #2269 的分支修复，是默认改为 Rust 的前置条件（#2149）。实测（2026-12-24，Linux，不关闭传输就退出且消息持续到达，每种 40 次）：修复前 Python 3.14.4 崩溃 39 次、3.12.16 崩溃 0 次；修复后两个版本都是 0 次。daemon 正常退出走 `os._exit`，绕过这个阶段（读代码得出）。macOS 与 Windows 未测。 |

应答键规则（今天 `zenoh/transport.py:836-843`、`query_actor.py:136-158`，spike 实测见 3 节）：

- `declare_queryable`（单结果）：应答键是查询选择器去掉 `?` 及其后参数后的键表达式原文。查询键是具体键时就是该具体键；是通配表达式（如 `…/**`）时原样用该通配表达式作应答键，zenoh 接受（spike 实测）。
- `declare_query_handler`（多结果）：处理函数给出的每个键必须与查询键表达式相交。Rust 在发送前用 zenoh 的相交判断检查；不相交即按处理函数失败处理：停止本查询的后续应答，计失败，发 `zenoh.queryable.callback_failed`，尽力 `reply_err(b"QUERY_HANDLER_FAILED")`，然后 drop。这与今天 zenoh 拒绝该应答时抛异常的路径结果相同。
- 测试（S1 Rust、S4 参数化）：具体查询键的单结果应答；通配查询键（`…/**`）的单结果与多结果应答；多结果处理函数给出不相交键时查询方只收到 `QUERY_HANDLER_FAILED` 错误应答，且之前已发出的应答仍到达。

错误映射：Rust `TransportError { Closed, Timeout, Overloaded, KeyRejected, ConfigInvalid, Native }` → 端口模块的 `TransportClosed(RuntimeError)`、`TransportTimeout(TimeoutError)`、`TransportOverloaded(RuntimeError)`、`TransportKeyRejected(ValueError)`、`TransportConfigInvalid(ValueError)`、`TransportNativeError(RuntimeError)`。基类与今天抛出的类型一致，现有 `except` 不变；闭会话异常的文本仍含 `session closed`，authority 的判断不变。都不跨线路，不新增 daemon 错误码。

### 2.4 Python 侧

- `core/runtime/ports/transport/api.py`：保留 `TransportSession`；新增 `NativeTransport` Protocol（1.2 节第一张表的全部方法）、`TransportControl` Protocol（authority 对外的控制面：`config`、`session_health`、`link_diagnostic_counters`、`set_endpoint_peers`、`reconfigure_connect`、`lock_holder`、`on_rebuild`、`on_rebuild_complete`）和 2.3 节的异常类。
- `transport/native/`：`loader.py`（2.2 节）、`selection.py`（2.6 节）、`adapter.py`（实现 `NativeTransport`，只做类型转换）、`python_impl.py`（N3 删除）。`transport/transport/` 已有 7 个直接文件（结构门禁上限），新文件一律放子目录；presence 移出后放 `transport/transport/presence/`。
- `TransportSessionAuthority` 只把原生对象的类型从 `ZenohTransport` 改为 `NativeTransport`，并声明实现 `TransportControl`。它今天继承的 `SessionRecoveryMixin`（`session_recovery.py:115-161`：`session_health`、`set_endpoint_peers`、`link_diagnostic_counters`、`_recovery_allowed`、`_replay_declarations`）不含 zenoh 调用，S4 把它留在 `session_recovery.py`（改为调用 `NativeTransport` 的方法，`_replay_declarations` 传代数参数），没有新建 `session_control.py`。该文件里的原生侧代码（`TransportRecoveryMixin`、`reopen_native_once`、`rebuild_failure` 等，只被 `zenoh/transport.py` 使用）随 S7 删除，会话控制部分保留。
- 调用方（S5）：`status/refresh.py`、`netendpoints/forwarding.py`、`messaging/maintenance.py`、`wiring/transport.py`、OrgFS `composition/directory.py` 与 `sync/space.py`、`org/mesh.py` 改为按 `TransportControl` 取用，不再用 `getattr` 或 `isinstance`。
- presence（`zenoh/presence.py`）只用端口方法，S5 把它移到 `transport/transport/presence/directory.py`。

迁移表：

| 面 | 今天 | 之后 | 迁移测试 |
|---|---|---|---|
| 数据面九个方法 | `ZenohTransport` | Rust `Transport` 经 `adapter.py` | `tests/daemon/transport/**` 对两种实现参数化 |
| 代数隔离、回调准入、token FIFO、history 恢复 | authority | authority（不变） | 过期回调、溢出后恢复：`test_transport_session_actor.py:339-482`、`test_transport_callback_pool.py` 对两种实现参数化 |
| 重建 hook | authority 登记，原生 `on_rebuild` 执行 | 同左，原生端为 Rust | presence 与 OrgFS 的 hook 在 Rust 重拨后按序触发 |
| `config` 投影 | 原生 `config` 属性 | Rust 返回只读配置对象（`listen`、`connect` 等） | `wiring/transport.py` 读 `listen` |
| 健康、计数器、端点映射、锁诊断 | 原生 Python | Rust | `test_zenoh_session_status.py`、`test_zenoh_transport_lock.py:421-570` |
| 闭会话重开、重拨、degraded、重放 | 原生 Python | Rust | `test_zenoh_reconfigure.py`、`test_zenoh_rebuild_failure.py` 改写为 Rust 测试加参数化测试 |
| 查询托管 | `QueryIoOwner` + `_QueryDispatcher` | Rust | `test_transport_query_payload.py` 参数化 |

### 2.5 关闭与恢复状态机

Rust 会话所有者持有状态 `Open(gen)`、`Rebuilding(since)`、`Degraded(attempts, last_error)`、`Closing`、`Closed`。不变量：任何时刻最多一个已安装的会话；`Degraded` 时没有会话句柄；`Closed` 后没有恢复任务；代数只在成功安装新会话时加一。

| 起点 | 事件 | 动作 | 终点 |
|---|---|---|---|
| Open | 操作返回 `session closed` | 持重开锁比较失败的会话是否仍是当前会话；是则按当前 connect 集重拨一次，否则直接用新会话重试 | Open(gen+1) 或 Degraded |
| Open | `reconfigure_connect(new)` | 端点校验；暂停查询并排空（5 秒）；标记 Rebuilding；关旧会话（抛错只记原因，继续）；开新配置 | 见下两行 |
| Rebuilding | 新配置打开成功 | 装诊断监听，安装会话，gen+1，重放声明与 hook，发 opened、rebuilt | Open |
| Rebuilding | 新配置失败 | 开旧配置；成功则安装、gen+1、重放，调用方得到新配置的错误 | Open（旧端点）或 Degraded |
| Rebuilding | 重放失败 | 会话保留，发 `zenoh.session.replay_failed`，清除 Rebuilding | Open |
| Degraded | 后台恢复（1、2、4、8、16、30 秒封顶） | 开旧配置，成功则安装、gen+1、重放，发 reopened | Open；失败记 `recoveryLastError`（≤300 字）留在 Degraded |
| 任意 | `close(deadline)` | 停止准入（新操作返回 `Closed`）；取消恢复任务；暂停查询并排空；关所有声明；关会话并发 closed；停通道与诊断线程 | Closed，或 Closing 并返回超时 |
| Closing | 原生 close 抛错 | 保留 Closing，已接收的托管不释放，调用方可重试 close | Closing |
| Closing / Closed | 再次 `close` | 前者重试未完成的步骤，后者立即返回，不重复发 closed | Closed |
| Rebuilding / Degraded | close 与恢复竞争 | 恢复在安装前再查状态；已 Closing 则立即关掉刚开的会话，原因记 `recovery-race-close` | Closed |

deadline：`NativeTransport.close(deadline: float | None = None)`，参数是剩余秒数，`None` 取 5 秒，覆盖排空、关闭和线程退出。authority 的 `close(timeout)` 先排空自己的回调池，再把剩余预算放进 `CloseSession` 命令（新增字段 `deadline`，单调时钟绝对值），control effect 执行时换算成剩余秒数传给原生 close；今天无参调用（`session_actor.py:841`）随之改掉。Rust 实现满足：超时抛 `TimeoutError`，状态停在 Closing，已接收的托管不释放，下一次 `close` 从未完成的步骤继续，不重复已完成的步骤、不重复发 closed；Python 实现（N3 删除）由 `native/python_impl.py` 包装 `ZenohTransport` 提供 `NativeTransport` 的全部签名，不改 `zenoh/transport.py`。四个声明方法接受 `generation=` 关键字，不传给 `ZenohTransport`，而是包住回调，把该代数写入交给 authority 的每个样本的 `generation` 字段（今天 authority 的闭包也是这样做的），原生重放时沿用。close：它保持今天按各步自身超时执行的行为，返回后若已超出预算再抛 `TimeoutError`，重复 close 的幂等性沿用今天（`test_zenoh_transport_lock.py:249-276`）；精确的预算测试只对 Rust 实现。测试：预算耗尽在排空查询时、在原生 close 时、在线程退出时各一个，每个之后再 close 成功且只发一次 closed；authority 剩余预算为 0 时原生 close 立即超时而不阻塞。

回退兼容测试（S4a）：`tests/daemon/transport/**` 的参数化夹具对 `python` 与 `rust` 两种实现都跑声明、样本代数、重放、关闭；N1（默认 `python`）与 N2（默认 `rust`，显式选 `python`）各跑一次，证明 Python 路径接受 `generation=` 且样本代数与 authority 一致。

代数竞争（S2 Rust 测试加 S4 参数化测试，用替身让样本卡在通道里再推进状态）：首次打开期间声明并收到样本；`RefreshCallbacks` 代数加一时通道中旧代数样本被丢弃并计入 `stale_callbacks`、不计 rejected；重拨后旧闭包样本被丢弃、新声明样本送达；degraded 恢复重放后样本仍带原 authority 代数并送达；close 之后到达的样本不调用业务回调；回调在 authority 代数前进之后才出队（迟到回调）时被丢弃。

故障注入：`session` 模块在内部经 `SessionFactory` trait 打开和关闭会话，测试替身可以让 open、close、声明按脚本失败。S2 必须先写失败的测试，覆盖：已接收查询时 close；原生 close 抛错后再 close；新配置失败、旧配置成功；两者都失败进入 Degraded 且不留会话；重放失败；重复 close；8 个并发 put 同时遇到闭会话只重开一次；恢复与 close 竞争。

### 2.6 实现开关 `MOBE_TRANSPORT_IMPL`

| 项 | 规定 |
|---|---|
| 取值 | `python`、`rust`，大小写敏感 |
| 未设置 | N1 阶段为 `python`，N2 起为 `rust`（`native/selection.py` 中一个常量，由 S4b 修改，见第 6 节） |
| 非法值 | daemon 拒绝启动，发 `zenoh.transport.impl_invalid`（含收到的值），退出码与其他启动配置错误相同 |
| 选 `rust` 但扩展或子模块不可用、ABI 不符 | 拒绝启动，发 `zenoh.transport.impl_unavailable`（含原因），不退回 Python |
| N3 之后 | 开关随 Python 实现一起删除，不再读取这个变量；残留的设置不起作用 |
| 读取位置 | `netendpoints/endpoints.py` 的 `_open_transport`，在打开会话之前 |
| 状态 | `ps.zenoh.transport = {"impl": "python"\|"rust", "source": "default"\|"env", "zenohVersion": "1.9.0", "runtime": <ZENOH_RUNTIME 或 null>}`；同步 `process_status` 声明与 `contract/daemon-lifecycle/storage-restart.md` |
| CLI | `cli/commands/common/daemon_start.py` 的启动失败事件表加入上述两个事件；doctor 的 `zenoh` 行附带 `impl`（只显示，不判定） |
| 端点校验错误 | 启动前的 Python 校验失败时同样拒绝启动，事件 `zenoh.endpoints.invalid`（含来源：env、discovery、flag） |

回退测试（S5）：N2 构建的 wheel 设 `MOBE_TRANSPORT_IMPL=python` 重启 daemon，与另一个旧版 daemon 互通，`ps.zenoh` 与 doctor JSON 显示 `impl=python`、`source=env`；非法值与缺扩展各有一个拒绝启动的测试。

### 2.7 Python 看到的接口

删除 Python 实现后，Python 只经 `TransportSession` 与 `TransportControl` 使用传输。2026-12-23 对 `5e91e3504e` 逐处核对，两个端口里没有 zenoh 类型，但仍有 zenoh 的概念漏给调用方：

| 漏出的概念 | 位置 | 处理 |
|---|---|---|
| 处理函数收到选择器原文（键加 `?` 参数），调用方自己切分 | `inbox/links/pull.py`、`inbox/links/zenoh_link.py`、`replicated_spaces/composition/node_queries/__init__.py` | 建议 S5 改：绑定去掉参数，只交出键 |
| 调用方手工拼键或通配符，不经 `KeySpace` | 构造：`direct_users/{owner,peer}.py`、`groups/remote/channel.py`、`cell_delivery/peer.py`、`feed_recovery/channel.py`、`replicated_spaces/composition/{directory,state/sync}.py`；解析前缀：`pull.py`、`zenoh_link.py` 与后两个文件 | 建议 S5 改：都移进 `KeySpace`，键族清单才能强制更新 |
| `core/app` 越过端口导入 `ZenohConfig` 与 `LivelinessDirectory` | `netendpoints/endpoints.py`、`wiring/transport.py`、`application/__init__.py`、`messaging/{maintenance,status/presence}.py` | S7 的前提：配置改为不带 zenoh 名字的类型，presence 改用 `PresenceView` 或 S5 移出后的公共面 |
| `all_replies`、传入列表收集错误的 `errors` | 端口签名 | 业务含义成立（要不要等所有设备回答、谁答错了），先保留 |
| 在线声明：`declare_liveliness`、`observe_liveliness(history=…)`，样本 `kind` 为 `put` 或 `delete` | 端口签名；`lifecycle_ops.py`、`route_registration/io.py`、`bridge.py`、`duplicate_watch.py`、`wiring/transport.py` | 粒度偏低。是否改成“宣布在线、观察上下线”另行裁定，不阻塞删除 |
| `NativeTransport.implementation*`、`zenoh_version` | 端口签名、`ps.zenoh.transport` | `implementation*` 随开关删除；版本只用于诊断，保留 |

有意保留的对外名称：环境变量 `MOBE_ZENOH_*`、`ps.zenoh`、doctor 的 `zenoh` 行、`zenoh.*` 事件。它们是运维契约，改名会影响用户。启动失败事件的 `errorType` 在 Python 下是 `ZError`，在 Rust 下是 `TransportNativeError` 等声明的异常名。

## 3. 线路兼容（混合机群）

- 协议：两边都是 zenoh 1.9.0。以后升级 zenoh，必须先通过第 3 节的互通测试。
- 键：逐字节相同，Rust 只校验。
- 载荷：字节原样透传；put 与查询应答的 encoding 为 `application/octet-stream`；带载荷的 get 不设 encoding（对端看到 zenoh 默认值，spike 实测），与今天的 Python 一致；不使用 attachment、QoS、拥塞控制、优先级、可靠性参数。
- 查询：`QueryTarget::All`；consolidation 为 `Auto`，`all_replies=True` 时为 `None`；无样本的错误应答只在调用方传入 `errors` 时记录；queryable 声明为 complete；单结果应答的键是查询键表达式原文（去掉参数，可为通配表达式），多结果应答的键须与查询键相交，否则按处理函数失败处理（细则见 2.3 节应答键规则）。
- liveliness：token 键相同，观察带 history。
- 配置 JSON5 逐字节相同。

证据与测试：

- spike（已入库，`docs/notes/repro/zenoh-rust-spike-2026-12-21/`）：抛弃式 cdylib 与 Python zenoh 1.9.0 两进程互通 32/32，含运行脚本与原始结果。
- S4 产品级互通测试 `tests/daemon/transport/interop/`：同一进程里一个 daemon 侧用 Python 实现、另一个用 Rust 实现，经 tcp 与 unixsock-stream 两种端点，走真实业务协议而不是合成键：inbox 投递与回执、user delivery 与 user-status、OrgFS 同步查询与 blob、teleport 分块（用该协议允许的最大块）、feed-read、user-device、owner-direct、dm、group、pac-workflow、presence liveliness、`msg/status`；包括处理函数抛异常（`QUERY_HANDLER_FAILED`）、`all_replies`、无应答超时、各协议的最大载荷，以及一端重拨或重启后的恢复。CI 的 pytest 运行到 Python 实现删除为止，删除后由下面两项代替。协议清单还包括即将加入的名册交换 `org/roster/v1/<device>/request` 与 `reply`（[设计](orgfs-over-zenoh-2026-12-22.md)）；这两个键经 `KeySpace` 构造，键族清单检查会强制更新。
- 固定向量（S6 录制，S7 起代替进程内的 Python 对端）：`contract/transport-wire/` 今天只有键族与键的样例。删除前用 Python 实现录下每个协议的一次往返：键、载荷字节、encoding、查询目标与合并方式、应答键、在线声明的历史样本。Rust 测试只读这些文件，不需要 `eclipse-zenoh`。Python 删除后无法再重新录制，所以录制并通过 Rust 测试是 S7 的前置条件。
- S7 黑盒混合机群 `contract/e2e/run-transport-mixed-fleet.py`：切换默认之前最后一个内部版的安装包（仍用 Python zenoh）与当前构建各起一个 daemon，互相收发、回执、presence、重启恢复。版本号与 sha256 写死在脚本里，不用“上一版”，因为再过一版它自己也只有 Rust。旧版装进自己的虚拟环境，依赖由它自己解析，不进入本仓库的依赖或锁文件。
- 对等测试 `tests/daemon/transport/parity/` 的期望值来自对 Python 实现的实测，删除后继续作为 Rust 的行为测试；只去掉 Python 参数和 `cross/` 中的混合用例。

链路事件稳定性规则（`unstable` API）：

- Rust 诊断逐条复现今天的语义：链路身份为 `(zid, src, dst)`；history 回放的 PUT 与实时 PUT 相同；DELETE 有对应 PUT 时用 PUT 时保存的归属并计算 `ageMs`；DELETE 无对应 PUT 时 `ageMs=null`、归属按当时映射推导，计数仍加一；重复 DELETE 每次都计数；重建后旧会话迟到的事件照常处理，原因取旧会话关闭时记下的 `closeReason`（`session_close:<reason>`），都没有时为 `native-cause-unavailable`；不按代数隔离；诊断队列有界 1024，满时丢弃并计数。
- 今天没有测试覆盖的六种组合（history 回放后 DELETE、无 PUT 的 DELETE、重复 DELETE、新旧会话事件交错、PUT 后映射变化再 DELETE、旧会话迟到事件的关闭原因）由 S2 先写成测试，先对 Python 实现跑通固定行为，再让 Rust 通过。
- 监听器声明失败时只发一次 `zenoh.diagnostic.unavailable`，会话照常可用，计数停在当前值。zenoh 版本升级若改动这组 API，诊断按此降级，升级须先过诊断测试与互通测试。

## 4. 门禁

- Python（S3 加入，S7 收零）：`scripts/ci/check_no_python_zenoh.py` 用 AST 扫描全部 `.py`（排除 `docs/notes`、`scripts/archived`），拒绝 `import zenoh`、`from zenoh …`、`importlib.import_module("zenoh…")`、`__import__("zenoh…")`，以及导入 `…transport.transport.zenoh`、`ZenohTransport`、`ZenohConfig`。账本起点为 1.1 节的现存位置，以 PR base 完整 SHA 为基线只减不增。`--final` 另查 `pyproject.toml` 与 `uv.lock` 中没有 `eclipse-zenoh`，S7 起在 CI 启用，账本清空并删除，规则改为零例外。#1610 合入后先用单独的小 PR 把现有检查接进 `gate`，不等 S7。
- Rust（S3）：`scripts/ci/check_rust_zenoh_deps.py` 读 `cargo metadata`：只有 `mobe-transport` 直接依赖 `zenoh*` 且为 `=1.9.0`；公开项签名不出现 `zenoh::`；`unstable` API 只在 `src/diagnostics/`。crate 不存在时检查通过（S1 合入前），规则本身用 `tests/tooling/ci/zenoh_guard/fixtures/` 下的样例 crate 测试，不依赖 S1。
- 现有门禁：`check_network_reachability.py` 的允许列表与基线随 S4、S7 用其生成器更新；模块边界账本只用 `--write-pruned-baseline` 剪除；`NATIVE_MODULE_IMPORTERS` 只加 2.2 节一条。

## 5. 打包与平台

- 构建后端仍是 Hatchling，`gui_build_hook.py` 构建 `mobe-py`，`mobe-transport` 静态链接进 `actors` 扩展。
- 目标条件：unixsock 只在 `cfg(unix)` 编译；Windows 上 unixsock 端点在打开前被拒绝（有测试）；Windows 的 forwarding 槽仍是回环 TCP。
- 跨平台检查（S1）：新增 path 过滤为 `crates/**` 的工作流，在 macOS arm64、macOS x86_64、Linux x86_64、Linux arm64、Windows x64 托管 runner 上跑 `cargo test -p mobe-transport --locked` 与 `cargo check -p mobe-py --locked`。
- wheel（S4、S7）：在临时分支上用推送触发的 wheel 矩阵构建五个平台，跑原生导入检查（含 `TRANSPORT_ABI_VERSION`）、安装 smoke 与 `verify_third_party_notices.py`；Linux 在 manylinux2014 容器内构建（spike 在新系统上直接构建的扩展要求 GLIBC 2.34）。Windows 结果只记为 GitHub 托管 runner。
- 许可：zenoh 为 EPL-2.0 OR Apache-2.0，按 `packaging/legal/about.toml` 的优先级取 Apache-2.0。改动 `crates/Cargo.lock` 的切片（S1）用 `scripts/ci/third_party_notices.py` 重新生成 `packaging/legal/manifest.json` 与 `packaging/legal/wheel/**`；`gate` 的 `check_third_party_notices` 与 wheel 发布的逐包校验照常执行。
- spike 实测（Linux x86_64，32 核）：无 `ring`、`aws-lc-*`、`rustls`、OpenSSL、QUIC；唯一带本地代码的依赖是 `psm`（汇编，经 `json5`）；冷构建 42 秒（CPU 321 秒），增量 2.7 秒；strip 后扩展增量 10,665,248 B，而 eclipse-zenoh 自己的模块 strip 后 23,323,056 B。推断：wheel 变大、安装总量下降；托管 runner 冷构建每平台约增加 1.5–3 分钟。S4、S7 用实测替换。

## 6. 切片、文件归属与验证

全部经 `intg/zenoh-rust`（从当时的 `origin/dev` 切出），各层本地门通过后由线主合入；节点 PR 进 dev。

| 切片 | 议题 | 文件（独占） | 依赖 |
|---|---|---|---|
| S1 crate 核心 | #1557 | `crates/mobe-transport/**`（除 `src/recovery/`、`src/close.rs`、`src/diagnostics/`）、`crates/Cargo.toml` members、`crates/Cargo.lock`、`packaging/legal/manifest.json`、`packaging/legal/wheel/**`、新工作流 `.github/workflows/transport-crate.yml` | 无；先合只含公开类型的骨架 |
| S2 恢复、关闭、诊断 | #1558 | `crates/mobe-transport/src/{recovery/**,close.rs,diagnostics/**}` 及对应 tests；`tests/daemon/transport/transport/test_link_diagnostics_matrix.py`（新，六种组合对 Python 实现） | S1 骨架 |
| S3 黄金样例与门禁 | #1560 | `contract/transport-wire/**`、`scripts/ci/gen_transport_families.py`、键族契约 JSON 与 `crates/mobe-transport/src/keys/families.rs`（S3 是唯一写入者；S1 合入后由 S3 的生成器补写 Rust 源码）、`scripts/ci/check_no_python_zenoh.py` 与账本、`scripts/ci/check_rust_zenoh_deps.py`、`tests/tooling/ci/zenoh_guard/**`、`gate.yml` static job 中新增一步 | 无（Rust 检查用样例 crate 测试） |
| S4 绑定、适配器、开关 | #1562 | `crates/mobe-py/src/transport/**`、`crates/mobe-py/src/lib.rs`（注册子模块）、`crates/mobe-py/Cargo.toml`、`runtime/ports/transport/api.py`、`transport/transport/native/**`（含 `selection.py` 的全部三次改动，分为 S4a、S4b、S4c 三个任务，见下方波次表）、`transport/transport/session_recovery.py`（会话控制部分改用 `NativeTransport`）、`transport/transport/session_actor.py`（只改原生类型与声明 `TransportControl`）、`netendpoints/endpoints.py`、`process_status/__init__.py` 的 zenoh 段、`contract/daemon-lifecycle/storage-restart.md`、`cli/commands/common/daemon_start.py` 事件表、`cli/commands/doctor/zenoh.py`（显示 impl）、`scripts/ci/check_module_boundaries.py`（`NATIVE_MODULE_IMPORTERS`）、`scripts/build/build_native_engine.sh` 导入检查、`scripts/ci/{assemble_native_prebuilt,verify_tailcat_wheels}.py`、`tests/daemon/transport/{native,interop}/**`、`tests/daemon/transport/conftest.py`（两种实现的参数化夹具） | S1、S2 |
| S5 调用方切换 | #1563 | `wiring/transport.py`（先拆分再改）、`netendpoints/forwarding.py`、`messaging/maintenance.py`、`messaging/status/refresh.py`、`cells/kinds/org/mesh.py`、`replicated_spaces/composition/directory.py`、`replicated_spaces/sync/space.py`、`transport/transport/zenoh/presence.py` → `transport/transport/presence/directory.py`（移动；同时改 `zenoh/__init__.py` 中重新导出 presence 的那一行）、`transport/transport/__init__.py`、`cli/runtime/entry.py`（`ZENOH_RUNTIME`） | S4；t329 #1338 与 t35p #1545 先合 |
| S6 测试与脚本 | #1565 | `tests/conftest.py` 预热段、`tests/daemon/transport/**` 中除 S2、S4 新文件外的测试（参数化）、`sidecar/e2e-zenoh-slots/**`、`contract/e2e/run-*.py` 中导入 Python 适配器的部分、`scripts/verify/zenoh-capability/**`（删除） | S4；与 S5 并行 |
| S7 删除与收尾 | #1566 | `transport/transport/zenoh/{__init__,config,dispatchers,link_diagnostics,locks,transport}.py`、`transport/transport/session_recovery.py` 的原生侧代码（会话控制部分保留）、`transport/transport/query_actor.py`（无其他使用者时）、`pyproject.toml` 第 30 行、`uv.lock`、门禁账本收零与 `--final` 启用、`docs/guides/{zenoh-two-machine,wheel-distribution,network-isolation}.md`、`docs/reference/known-problems.md`、`CHANGELOG.md`、`contract/e2e/run-transport-mixed-fleet.py` | S4、S5（presence 移出及 `zenoh/__init__.py` 的修改）、S6、S4b，且 S4b 在一个内部版上跑通；先改后删：S7 删除的每个文件，此前由其他切片做的修改都已合入 |

每个切片先写会失败的测试，再实现：

| 切片 | 先失败的测试 | 命令 | 证据 |
|---|---|---|---|
| S1 | 配置 JSON5 黄金样例；端点拒绝（quic、udp、ws、tls、带选项、Windows 上的 unixsock）；每个（键族, 操作）的接受与拒绝（读 crate 副本）；单结果与多结果应答键（具体、通配、不相交）；两会话 put/sub、query（含 all_replies 与错误应答）、liveliness、通道溢出、查询 drop 时机 | `cargo test -p mobe-transport --locked`（Linux 构建节点）；新工作流五平台 | PR 正文记录测试数与五平台结果；notice 重生成的 diff |
| S2 | 2.5 节故障注入清单与代数竞争清单；`close(deadline)` 的三个超时点；3 节六种链路组合（先对 Python 实现跑通） | `cargo test -p mobe-transport --locked`；`uv run pytest tests/daemon/transport/transport/test_link_diagnostics_matrix.py` | 同上 |
| S3 | 门禁自测：每种导入写法、账本加行、样例 crate 的违规；`gen_transport_families.py --check` 在改动一个构造器或 crate 副本后失败 | `uv run pytest tests/tooling/ci/zenoh_guard`；`uv run --no-project --python 3.12 python scripts/ci/check_no_python_zenoh.py --base-ref <完整 SHA>` | 门禁输出 |
| S4 | 加载失败即关闭；开关非法值与缺扩展拒绝启动；`ps.zenoh.transport`；2.3 节重入、自查询、过期代数、过载、回调失败（发布阻塞项）；会话控制改用 `NativeTransport` 后 `test_zenoh_session_status.py` 与 forwarding 计数测试不变；`close(deadline)` 预算传递；参数化后的 `tests/daemon/transport/**` 对 Rust 实现先红；互通测试 | `bash scripts/build/build_native_engine.sh` 后 `uv run pytest tests/daemon/transport tests/daemon/application/transport`；actor 一致性套件；actor turn 审计；静态门（结构、模块边界 `--base-ref`、ruff、inline `--strict`、contract-impact）；五平台 wheel 临时分支 | 测试输出、五平台 wheel 字节数与构建时长、notice 校验 |
| S5 | 调用方按 `TransportControl` 取用（替身缺方法即类型错误）；Rust 默认下 presence、OrgFS、forwarding、doctor 测试；回退测试（2.6 节） | 焦点测试按 `git grep` 调用方选取；`contract/e2e` 21、24、28 与半开重连在 Rust 默认下 | 两 daemon 线程数与 put/query p50/p99 前后对比 |
| S6 | 参数化后的旧测试对 Rust 实现通过；`sidecar/e2e-zenoh-slots` 改用适配器 | 焦点测试；`./contract/run-all.sh --isolated-only` 中受影响场景 | 测试输出 |
| S7 | `--final` 门禁先红后绿；固定向量；混合机群场景；装回上一版（第 8 节） | 全部静态门；五平台 wheel；混合机群 e2e | wheel 前后对比表；混合机群结果 |

并行波次与依赖（本机同时最多 3 个 worker，Rust 构建放 Linux 构建节点）：

| 波次 | 任务 | 依赖 | 节点 |
|---|---|---|---|
| ① | S1、S3；S1 骨架合入后 S2 | 设计批准 | N1 |
| ② | S4a：绑定、适配器、开关（`selection.py` 建立，默认 `python`） | S1、S2、S3；依赖 PD-1、PD-2 的部分等负责人裁定 | N1 |
| ③ | S5、S6 | S4a | N2 |
| ③′ | S4b：`selection.py` 默认改为 `rust` | S5、S6 合入且 Rust 默认下第 6 节 S5 测试通过 | N2 |
| ④ | S7 | #2149 的前置条件全部通过，S4b 已合入并在一个内部版上跑通一次；删除 PR 提前备好，变基后提交 | N3 |
| ④′ | S4c：删除 `selection.py` 的 `python` 分支与 `native/python_impl.py` | S7 删除 `zenoh/` 的 PR 同时合入 | N3 |

节点 PR：N1 = S1、S2、S3、S4a（Rust 路径在 wheel 中，默认 Python；唯一行为变化是 PD-1：不支持的端点拒绝启动）；N2 = S5、S6、S4b（默认 Rust）；N3 = S7、S4c，紧接着 N2 在内部版上跑通之后，不再等一个发布周期。

与其他线的共享文件：`pyproject.toml`（主 Agent 线在第 86 行后加两行，本线 S7 删第 30 行）；`wiring/transport.py`（#1338、#1545 先合，之后正好 1000 行，S5 先拆分）。与 daemon-concurrency 线（#1591）的重叠：`crates/mobe-py/src/lib.rs` 与 `process_status/__init__.py`（S4 先合）、`status/refresh.py`（对方已合）、`wiring/transport.py`（#1767 先合，S5 再拆分）、无界等待账本（S7 只删行，后合者变基）。

## 7. 待负责人裁定的产品决定

负责人 2026-12-21 按建议批准 PD-1 至 PD-4，已写入[决策行](../reference/decisions.md#d-zenoh-rust)。

- **PD-1 端点协议收窄**：只接受 `tcp/` 与 `unixsock-stream/`（后者仅 unix），在打开和重拨前校验，四条输入路径（1.6 节）都覆盖，各有拒绝测试，Windows 上拒绝 unixsock。今天这些路径能把其他协议送进 zenoh，但产品与文档只用这两种。建议：同意。
- **PD-2 一个发布周期内两套实现并存**：依赖 2.6 节的开关、状态与拒绝启动规则；N3 才移除 Python 实现。这段时间安装体积会增加 Rust zenoh 的部分。建议：同意。**2026-12-23 被负责人新裁定取代**（原话见文首）：开关、状态与拒绝启动规则只保留到 Python 实现删除为止。
- **PD-3 移动端**：重申 X1，手机不成为 zenoh peer；`mobe-transport` 不依赖 PyO3，可被将来的移动绑定复用，本线不做移动构建。建议：同意。
- **PD-4 actor 邮箱的 Rust 类型载荷**：推迟。后续设计的边界：今天原生通道线程把样本交给 authority 的准入包装（Python 对象），要直接进引擎邮箱需让邮箱条目接受 Rust 载荷，属于引擎 ABI 变更。建议：同意推迟，作为单独议题登记。

## 8. 灰度与回退

| 阶段 | 生效 | 回退 |
|---|---|---|
| N1 合入 | 默认仍为 Python；不支持的端点拒绝启动（PD-1） | 回滚 N1 |
| N2 发布 | 默认 Rust | `MOBE_TRANSPORT_IMPL=python` 并重启 daemon，不需重装 |
| N3 发布 | 只有 Rust，没有开关可退 | 装回上一版 |

daemon 之间没有需迁移的持久状态（声明在每次打开会话时重建），回退不涉及数据。传输本身如此，但装回上一版会连同其他模块一起回退，所以 N3 合入前要实际验证一次：

1. 用 N3 的构建在隔离的 home 里运行 daemon，收发消息，并留下一条未送达的消息。
2. 装回上一版，用同一个 home 启动；另一台 daemon 留在 N3。
3. 通过标准：daemon 正常启动，已有消息和联系人都在，未送达的消息送达，与 N3 的 daemon 双向收发正常。
4. 若失败来自其他模块的状态格式，交协调者处理，不算传输回退失败，但在解决之前不合入 N3。

S4b 合入前先用同样的步骤验证一次：从默认为 Rust 的构建装回切换之前的最后一个内部版。

## 9. 验收

见第 6 节每个切片的测试与证据。未实测的写 UNKNOWN 或 BLOCKED；托管 runner 结果不等于真机结果。

## 10. spike 结果

2026-12-21，Linux x86_64（32 核）、Rust 1.93.1、Python 3.12，抛弃式 pyo3 0.30 abi3 cdylib。运行脚本、报告与原始结果见 [`docs/notes/repro/zenoh-rust-spike-2026-12-21/`](../notes/repro/zenoh-rust-spike-2026-12-21/README.md)。

| 项 | 结果 |
|---|---|
| 互通（Rust ↔ Python eclipse-zenoh 1.9.0，两个进程） | tcp 与 unixsock-stream，双方各作监听方，8 类合成用例：32/32；默认运行时再重复 6 轮均 32/32；合池 32/32 |
| 只用稳定 API | 其余 28/28；只有传输与链路事件需要 `unstable` |
| 依赖 | 235 个包；无 `ring`、`aws-lc-*`、`rustls`、OpenSSL、native-tls、QUIC、`zenoh-shm` |
| 冷构建 | 42.1 秒（CPU 321 秒，峰值内存约 1.29 GB）；只有 pyo3 的基线 6.2 秒；增量 2.7 秒 |
| 体积（strip 后） | 扩展 11,066,928 B；zenoh 增量 10,665,248 B；eclipse-zenoh 自身模块 23,323,056 B |
| 线程（单会话，连上对端） | 默认 7 条 zenoh 线程，合池 3 条 |
| 行为发现 | 查询最终响应在 `Query` drop 时发出；带载荷的 get 默认 encoding 为 zenoh 默认值；应答键必须与查询键相交 |

spike 用的是合成键，不是产品级证据；产品级互通由 S4 的测试承担。

## 11. 第一轮评审的处理

| # | 问题 | 处理 |
|---|---|---|
| 1 | 绑定导入路径与单一 `actors` 扩展冲突 | 2.2 节：`actors` 的 `transport` 子模块，加载点、ABI、导入检查、模块边界许可 |
| 2 | 控制面少于 authority 需要的协议 | 1.2 节全表；authority 保留；2.4 节 `NativeTransport`、`TransportControl` 与迁移表 |
| 3 | 键允许列表遗漏现有键族 | 1.5 节 27 族盘点；按（键族, 操作）检查，每族每操作有测试 |
| 4 | 回调与查询的所有权不清 | 2.3 节绑定合同 |
| 5 | 互通证据不足、链路事件规则缺失 | spike 入库；S4 产品级互通测试；S7 混合机群；3 节链路事件规则与六种组合测试 |
| 6 | 开关只有文字 | 2.6 节 |
| 7 | 目标条件、跨平台检查、许可 | 2.1、5 节；S1 文件含 notice 与跨平台工作流 |
| 8 | 关闭与恢复的失败语义 | 2.5 节状态表、deadline 与故障注入清单 |
| 9 | S5/S7 归属冲突、S3 依赖、缺先失败测试 | 6 节：presence 归 S5、其余 `zenoh/` 文件归 S7；S3 用样例 crate；每切片测试与命令 |
| 10 | PD 待负责人裁定 | 7 节；裁定后更新决策行，S1 不先开工 |

第二轮评审（2026-12-21）的处理：

| # | 问题 | 处理 |
|---|---|---|
| 2 | 协议表缺 `on_rebuild_complete` | 1.2 节加入该行，两种 hook 的登记、撤销、重放与调用合同写在表后 |
| 3 | 盘点可能与构造器不一致 | 2.1 节：`gen_transport_families.py --check` 从 `KeySpace` 与六个业务构造器生成，与契约文件、crate 副本逐字节比对；S1 只读 crate 副本 |
| 9 | `native/selection.py` 两个切片都改 | 6 节：归 S4 一个切片，分三个 PR 随 N1、N2、N3 合入 |
| 10 | `SessionRecoveryMixin` 无人迁移 | 2.4 节：S4 把会话控制部分留在 `session_recovery.py`；S7 只删该文件的原生侧代码 |
| 11 | 两个代数 | 2.3 节：authority 代数是唯一权威，经声明参数传入并原样回写样本；原生计数只用于健康字段；2.5 节代数竞争测试 |
| 12 | close 签名不一致 | 1.2、2.5 节：`close(deadline: float \| None = None)`，authority 传剩余预算，可重试，三个超时点测试 |
| 13 | 通配查询的应答键 | 2.3 节应答键规则与三个测试 |

第三轮评审（2026-12-21）的处理：

| # | 问题 | 处理 |
|---|---|---|
| 8 | Python 回退不接受 `generation=` | 2.5 节：`python_impl.py` 接受并写入样本；N1、N2 参数化回退测试 |
| 9 | 两个切片写同一生成物 | 2.1、6 节：S3 是键族契约 JSON 与 Rust 常量表的唯一写入者；`--check` 区分 S1 前缺 crate（通过并提示）与 Rust 源码过期（失败） |
| 10 | S4 跨三个节点却只占一个波次 | 6 节波次表：S4a（N1）、S4b（N2）、S4c（N3）各有依赖 |
| 13 | 3 节线路摘要与应答键规则不一致 | 3 节已对齐 2.3 节 |

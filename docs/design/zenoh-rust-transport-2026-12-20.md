# zenoh 搬进 Rust：会话、断线恢复与会话管理

当前状态：未实现

#1556（父议题 #1555）· 2026-12-20 · 设计待评审 · [决策](../reference/decisions.md#d-zenoh-rust)

负责人 2026-12-20：「现在就直接搬到 Rust（连带断线恢复和会话管理），这样对移动端的支持也有帮助，同时预防未来开发过程中滥用 zenoh 功能。请设计并规划并行实现。」

本文以 dev `44000b64af` 为基线。「实测」指读源码、跑命令或查 CI 记录得到的结果，「推断」指据此得出的设计判断。

## 1. 现状

### 1.1 Python 中的 zenoh

daemon 依赖 `eclipse-zenoh==1.9.0`（`pyproject.toml:30`）。直接 `import zenoh` 的共 8 处：

| 文件 | 作用 | 本设计的处置 |
|---|---|---|
| `core/edge/adapters/transport/transport/zenoh/config.py` | 由带类型配置生成 JSON5，`Config.from_json5` | S1 移入 Rust，S7 删除 |
| `core/edge/adapters/transport/transport/zenoh/transport.py` | 打开会话、put/get/query、订阅、queryable、liveliness、诊断监听、关闭 | S1/S2 移入 Rust，S7 删除 |
| `core/edge/adapters/transport/transport/session_recovery.py` | 降级后重新打开会话 | S2 移入 Rust，S7 删除 |
| `scripts/verify/zenoh-capability/{_common,liveliness,queryable,storage}.py` | 早期 P1 能力探针（README 自称 spike） | S6 删除，结论已在 `RESULTS.md` 与本文第 5 节 |
| `tests/daemon/transport/query/test_transport_query_payload.py` | 真实会话测试查询生命周期与全部应答 | S6 改为 Rust 测试加绑定层测试 |

另有不直接导入、但使用 Python 原生适配器的地方：`tests/conftest.py` 的会话预热、`sidecar/e2e-zenoh-slots/run_slots_e2e.py`、`contract/e2e` 的若干运行器、`core/domain/cells/kinds/org/mesh.py` 的 `isinstance(session, (ZenohTransport, TransportSessionAuthority))`。

### 1.2 已有的窄端口与隐藏的控制面

`core/runtime/ports/transport/api.py` 的 `TransportSession` 已经是窄端口：`put`、`get`、`query`、`get_liveliness`、`subscribe`、`declare_queryable`、`declare_query_handler`、`declare_liveliness`、`observe_liveliness`、`close`，参数只有键字符串、字节和回调，返回 `TransportSample`（`key`、`payload`、`kind`、`generation`）。

端口之外，还有几个方法被 `getattr` 按名字取用，没有类型约束：

| 方法 | 调用方 |
|---|---|
| `session_health` | `core/app/application/messaging/status/refresh.py:311`（`ps.zenoh.session`） |
| `link_diagnostic_counters` | `core/app/application/netendpoints/forwarding.py:348` |
| `set_endpoint_peers` | `netendpoints/forwarding.py:546,624`、`wiring/transport.py` |
| `reconfigure_connect` | `netendpoints/forwarding.py`（槽池扩容） |
| `lock_holder` | `core/app/application/messaging/maintenance.py:93` |

`session_actor.py`（`TransportSessionAuthority`）在原生适配器上层负责代数隔离、重建与关闭的顺序以及 effect 通道。`zenoh/dispatchers.py` 把原生回调交给固定通道（每个订阅固定在一条通道上以保序），溢出时丢弃并发 `zenoh.subscriber.overflow` / `zenoh.queryable.overflow`。

### 1.3 会话管理与恢复的行为（必须保持）

- 原生回调只做有界的非阻塞入队，不等 Python、actor 锁或重建。
- 已接收的查询句柄在应答或丢弃之前一直持有。
- 异常文本含 `session closed` 时做一次比较交换式重开并重试该操作。
- `reconfigure_connect`：先停掉排空已接收的查询，关旧会话，开新会话，重放 hook 和全部声明；新配置打不开时退回旧配置，两者都失败则进入 degraded 并在后台按 1、2、4、8、16、30（封顶）秒重试。
- 恢复成功：代数加一，重放声明，清除 degraded，发 `zenoh.session.reopened`；重放失败时会话仍可用，发 `zenoh.session.replay_failed`。
- presence 重放前清空已物化的在线状态，用有界的 liveliness 读确认（5 次，每次 1 秒，间隔 0.4 秒）。
- 关闭：先停止接纳，再拆原生句柄，不留下看似可用的已关闭会话。

### 1.4 已发布的面（契约，不变）

- 状态：`ps.zenoh` 的 `listen`、`connect`、`session`、`isolated`、`isolation.*`；`session` 的 `state`（`open`、`closed`、`degraded`、`rebuilding`）、`rebuildingSinceMs`、`recoveryAttempts`、`recoveryLastError`、`generation`、`counters.zenoh_link_delete`，以及刷新字段（`contract/daemon-lifecycle/storage-restart.md`）。
- 事件：`zenoh.session.{opened,closed,rebuilt,reopened,replay_failed}`、`zenoh.link.event`（`contract/daemon-lifecycle/network-link-observability.md`）、`zenoh.subscriber.overflow`、`zenoh.queryable.overflow`、`zenoh.lock.wait_exceeded`；forwarding 的 `zenoh.forwarding.*` 由 Python 发出，不在本线范围内。
- 行为契约：`contract/e2e` 的 21（槽池扩容重拨）、24（对端重启重新学习，不重建会话）、28（远端断开不重建）与半开重连运行器。
- doctor 的 `zenoh` 行按上述字段判定（`cli/commands/doctor/zenoh.py`）。

### 1.5 线程与体积基线（实测）

- 线程（原生引擎、`MOBE_NETWORK_ISOLATED=1`、空闲 20 秒，来自并行的延迟复测）：zenoh 原生线程 3 条（`app-0`、`net-0`、`acc-0`）；Python 侧相关线程 12–13 条（`mobe-zenoh-callback-N` 3–4 条、`transport-data-N` 4 条、`transport-callback-N` 4 条、`mobe-zenoh-events` 1 条）；合计占全部线程的 6–7%，空闲 CPU 0.00%。同一隔离条件下 20 个 Agent 的 12 秒突发：原生线程 CPU 仍为 0.00%；调用 zenoh 的 Python 线程平均 0.50–0.65 条在等 GIL，占全进程 GIL 等待的 7–9%；put 走网络 effect 通道，请求不等它。有真实对端时的数字：UNKNOWN。
- 结论：在本机隔离条件下，zenoh 不是有意义的性能成本。本线的主要收益是负责人列出的其他目标：Python 无法触及任意 zenoh 功能，去掉自由线程的导入阻碍，传输核心可被移动端复用。性能只按「不变差」验收（第 2.4、9 节）。
- wheel（Actions run `50535444629`，nightly）：macOS arm64 28,728,907 B，macOS x86_64 29,715,184 B，Linux aarch64 28,662,441 B，Linux x86_64 30,032,737 B，Windows amd64 29,520,306 B。构建时长 158–352 秒（macOS x86_64 最慢）。
- PyPI 上 `eclipse-zenoh==1.9.0` 的 wheel：Linux x86_64 10,537,556 B，Linux aarch64 10,721,249 B，macOS x86_64 10,225,694 B，macOS universal2 19,942,168 B，Windows amd64 9,124,510 B。我们的 wheel 不内含它，安装时另行下载。

### 1.6 移动端（实测）

手机不使用 zenoh。路径是「手机 → 用户态 Tailcat → PC 上的 Go 边车 → daemon 移动入口 → daemon request」，传的是 `u32` 大端长度前缀的 JSON 帧（`crates/mobe-client-core/src/wire/frame.rs`）。共享核 `mobe-client-core` 是纯 Rust，`mobile-guard` 禁止移动可达的 crate 依赖 `pyo3` 与 `mobe-py`。决策 [X1](../reference/decisions.md#d-phone-needs-computer) 规定手机离不开电脑，所有读写经已配对电脑上的 daemon。

## 2. 目标结构

```text
Python 业务（inbox、OrgFS、teleport、presence、org mesh ……）
   │  TransportSession（数据面，不变） + TransportControl（新，带类型的控制面）
   ▼
src/mobe/core/edge/adapters/transport/transport/native/   ← Python 薄适配器，无 zenoh
   │  mobe._core.transport（PyO3）
   ▼
crates/mobe-py/src/transport/                              ← 绑定：类型转换、回调通道、异常映射
   │
   ▼
crates/mobe-transport/                                     ← 唯一依赖 zenoh 的 crate，无 PyO3
   config · session · ops · declarations · recovery · diagnostics · keys
```

### 2.1 `crates/mobe-transport`

独立 crate，不依赖 PyO3、Ractor 和 Python。公开类型里不出现 `zenoh::` 类型。

- `TransportConfig`：`mode=peer`、`listen`、`connect`、多播与 gossip 开关、lease（默认 30 秒）、keep-alive（默认 4）、连接重试（500 ms 起、8 秒封顶、倍数 2.0）、共享内存关闭。由它生成的 JSON5 与 Python `ZenohConfig.build()` 的结果逐字节相同（S3 黄金样例）。端点只接受 `tcp/<host>:<port>` 与 `unixsock-stream/<绝对路径>`（后者仅 unix），见第 7 节 PD-1。
- `Transport`：`open`、`put`、`get`、`query`、`get_liveliness`、`subscribe`、`declare_queryable`、`declare_query_handler`、`declare_liveliness`、`observe_liveliness`、`reconfigure_connect`、`set_endpoint_peers`、`health`、`link_counters`、`close`。同步调用阻塞在 crate 内部的 future 上；绑定层在等待期间释放 GIL（GIL-02）。
- 声明登记表：每个声明记下类型、键表达式和交付目标；重建时按登记表重放。
- 恢复状态机：照搬 1.3 节的行为，包括比较交换式重开、退回旧配置、degraded 退避、代数、重放失败事件。
- 事件流：带类型的 `TransportEvent`，名称与 1.4 节的事件名一一对应，经有界通道交给绑定层；溢出只计数，不阻塞 zenoh 线程。
- 键族校验：所有键与键表达式必须以 `mobe/v1/` 开头，第一段属于封闭列表（`inbox`、`receipt`、`fetch-receipt`、`custody`、`custody-receipt`、`system-notice`、`progress`、`registry`、`liveliness`、`user`、`user-receipt`、`user-status`、`org`、`agent-teleport`、`msg`）。列表外的键返回 `KeyRejected`。这只是本机检查，不改线路。键的构造仍由 Python `KeySpace` 负责。
- zenoh 版本钉死 `zenoh = "=1.9.0"`、`zenoh-runtime = "=1.9.0"`，`default-features = false`，只开 `transport_tcp`、`transport_unixsock-stream`（cfg unix）和 `unstable`。不开 `internal`、`shared-memory`、QUIC、TLS、UDP、WebSocket。spike 实测，产品用到的 API 里只有传输与链路事件监听（`SessionInfo::transport_events_listener`、`link_events_listener` 及其事件访问器）在 `unstable` 后面，它们支撑已发布的 `zenoh.link.event` 与 `zenoh_link_delete`。规则：`unstable` API 只允许出现在 `src/diagnostics/`，S3 的 Rust 门禁检查这一点；版本钉死，升级时重跑互通。
- 文件结构：`crates/` 不在结构门禁的扫描根内，本 crate 仍按每目录最多 7 个文件、每文件最多 1000 行组织。

### 2.2 绑定层 `crates/mobe-py/src/transport/`

`mobe-py/src` 已有 16 个文件，新代码放子目录。`lib.rs` 只加一行子模块注册。

- 订阅与 liveliness 回调：zenoh 回调线程只做 `try_send` 到固定数量的 Rust 通道线程（每个注册固定在一条通道上，保持顺序）。通道线程 attach 一次后调用 Python 回调，调用时不持有任何 Rust 锁（GIL-01）。这样就去掉了现在「zenoh 线程 → Python 队列 → Python 工作线程」的一次 GIL 往返和 Python 侧的 `mobe-zenoh-callback-N` 线程池。
- 查询处理：Rust 持有 zenoh 的 `Query`，直到 Python 处理函数返回、应答发出，然后立即 drop。spike 实测：查询的最终响应在 `Query` 被 drop 时才发出，持有不放会让对端一直等到超时（300 ms 的处理变成 1.5 秒加一个 `Timeout` 错误应答）。应答键用查询的具体键（去掉参数），与现在相同；zenoh 拒绝与查询键不相交的应答键，拒绝只在应答方报错。
- 事件：一个 Rust 事件线程把 `TransportEvent` 交给 Python 注入的事件接收函数，写入 daemon 事件日志。
- 异常：Rust 的 `TransportError { Closed, Timeout, Overloaded, KeyRejected, ConfigInvalid, Native }` 映射为端口模块声明的 Python 异常 `TransportClosed`（`RuntimeError` 子类）、`TransportTimeout`（`TimeoutError` 子类）、`TransportOverloaded`、`TransportKeyRejected`（`ValueError` 子类）、`TransportConfigInvalid`、`TransportNativeError`。基类沿用现有类型，现有的 `except` 不变。这些都不跨线路，不新增 daemon 错误码。
- FREE-01/FREE-03：绑定只用 Rust 同步原语；模块继续声明 `gil_used = false`。去掉 Python zenoh 后，daemon 导入链中这个重新打开 GIL 的阻碍消失（自由线程发行包仍是另一件事）。

### 2.3 Python 侧

- `core/runtime/ports/transport/api.py`：保留 `TransportSession`；新增 `TransportControl` Protocol（`session_health`、`link_diagnostic_counters`、`set_endpoint_peers`、`reconfigure_connect`、`lock_holder`）和上面的异常类。
- `transport/native/`：实现两个端口的薄适配器，只调 `mobe._core.transport`。
- 调用方：`status/refresh.py`、`netendpoints/forwarding.py`、`messaging/maintenance.py`、`wiring/transport.py` 改为按 `TransportControl` 取用，不再用 `getattr`。`org/mesh.py` 的 `isinstance` 改为按端口判断。
- presence（`zenoh/presence.py`、`presence_actor.py`）只用端口方法，留在 Python，S5 把它移出 `zenoh/` 目录。
- `session_actor.py` 的代数隔离与重建顺序由 Rust 承担。S5 把它缩成只保留 actor 宿主登记与 effect 通道的部分，或在不再需要时删除（以 actor turn 等待账本为准，不新增阻塞等待）。

### 2.4 线程池与 Tokio 运行时（目标 4）

实测（zenoh-runtime 1.9.0 源码）：zenoh 有 `app`、`acc`、`tx`、`rx`、`net` 五个静态池，参数只能由进程环境变量 `ZENOH_RUNTIME`（RON）在第一次使用前给出，`handover` 只能交给 zenoh 自己的另一个池。公开 API 不能接收外部 Tokio `Runtime` 或 `Handle`；`zenoh::init(DynamicRuntime)` 在 `internal` feature 后面，不是稳定接口。

决定：

- 不共享引擎的 Tokio 运行时，不开 `internal`。
- 把五个池合成一个：`ZENOH_RUNTIME='(app:(worker_threads:2),acc:(handover:app),tx:(handover:app),rx:(handover:app),net:(handover:app))'`。由 daemon 入口在启动任何线程之前写入进程环境（S5）；外部已设置时保持不变。实际取值写入 `ps.zenoh.runtime`（只增字段，见 Contract-Impact）。
- `mobe-transport` 自己的异步任务（恢复、重放、事件）跑在 `ZRuntime::Application` 上，不占用引擎池，也让 crate 在移动端可单独使用。
- spike 实测（单会话，Linux）：默认池在连上对端后有 7 条 zenoh 线程（`app-0`、`net-0`、`net-1`、`tx-0`、`rx-0..2`），合池后 3 条（`app-0..2`）；合池下 32 项互通全部通过。
- 验收：S5 在有对端的两 daemon 测试中记录合并前后的线程数，以及 put 与 query 的 p50/p99。合并池后 p99 明显变差时，回到默认池参数，并在 PR 中记录。

不经过 Python 对象、直接投递到 actor 邮箱，需要邮箱条目支持 Rust 类型载荷（现为 `Py<PyAny>`），这会改变引擎 ABI。本线不做，列为 PD-4。

## 3. 线路兼容（混合机群）

旧的 Python zenoh daemon 与新的 Rust daemon 必须互通：

- 协议：两边都是 zenoh 1.9.0（Python 包内嵌的就是 zenoh Rust 1.9.0）。以后升级 zenoh 版本，必须先通过与上一发布版的互通测试。
- 键：逐字节相同。键仍由 Python `KeySpace` 构造，Rust 只做校验，不做规范化或解码。
- 载荷：字节原样透传；put 与查询应答的 encoding 固定为 `application/octet-stream`；带载荷的 get 与现在的 Python 一样不设 encoding（对端看到 zenoh 默认值 `zenoh/bytes`，spike 实测），S3 黄金样例逐个操作记录 encoding；不使用 attachment，不设 QoS、拥塞控制、优先级或可靠性参数（与现状相同）。
- 查询：`QueryTarget::All`，consolidation 为 `Auto`（默认）或 `None`（`all_replies=True`），超时语义相同；queryable 声明为 complete，应答键是具体键。
- liveliness：token 键相同；订阅带 history。
- 配置：生成的 JSON5 与 Python 版逐字节相同（S3 黄金样例覆盖默认值和各开关组合）。

验证：

- S4 起：pytest 中的互通测试，同一进程里一端用旧 Python 适配器、另一端用 Rust 适配器，跑 put/订阅、带载荷查询、liveliness 出现与消失，经 tcp 与 unixsock-stream 两种端点。
- S7 删除 Python 实现后：`contract/e2e` 新增混合机群场景，用上一发布版 wheel（仍含 Python zenoh）起一个 daemon、当前构建起另一个，黑盒验证收发与回执。此场景保留两个发布周期后退役。

## 4. 门禁

- Python（S3 加入，S7 收零）：`scripts/ci/check_no_python_zenoh.py` 用 AST 扫描全部 `.py`（排除 `docs/notes`、`scripts/archived`），拒绝 `import zenoh`、`from zenoh ...`、`importlib.import_module("zenoh...")`、`__import__("zenoh...")`，也拒绝从 `transport.transport.zenoh` 导入原生适配器。账本起点为 1.1 节的现存位置，只减不增，与基线分支比较；S7 时账本为空，同时检查 `pyproject.toml` 与 `uv.lock` 中不再出现 `eclipse-zenoh`。规则形式与 W020（AF_UNIX）一致。
- Rust（S3）：`cargo metadata` 检查，只有 `mobe-transport` 直接依赖 `zenoh*`，版本为 `=1.9.0`；`mobe-transport` 的公开项签名中不出现 `zenoh::`；`unstable` 才有的 API（传输与链路事件）只出现在 `src/diagnostics/`。
- 现有门禁：`check_network_reachability.py` 的允许列表与 `network-reachability-baseline.json` 随 S5、S7 用其生成器更新；模块边界账本只用 `--write-pruned-baseline` 剪除。

## 5. 打包

- 根构建后端仍是 Hatchling，`gui_build_hook.py` 构建 `mobe-py`。`mobe-transport` 作为其依赖被静态链接进 `mobe/_core/actors.abi3.so`（Windows `.pyd`），不新增 wheel 内文件。
- 五个平台：macOS arm64/x86_64、Linux x86_64/aarch64（manylinux2014）、Windows amd64。所选 feature 不引入 C 加密库；唯一带本地代码的依赖是 `psm`（汇编，经 `json5` 进入 `zenoh-config`），Windows MSVC 由 S4 的 wheel 构建验证。Linux 必须在 manylinux 容器内构建：spike 在新系统上直接构建的扩展要求 GLIBC 2.34。
- 删除 `eclipse-zenoh` 后，安装时不再下载约 9–20 MB 的 zenoh wheel；我们的 wheel 会因静态链接 zenoh 而变大。S7 在五个平台上记录前后的 wheel 字节数、冷构建与缓存构建时长。

spike 实测（Linux x86_64，单机，抛弃式 cdylib）：见 [spike 结果](#spike-结果)。

## 6. 切片、文件归属与合入顺序

全部经集成分支 `intg/zenoh-rust`（从当时的 `origin/dev` 切出），各层本地门通过后由线主合入；节点 PR 进 dev。

| 切片 | 议题 | 文件（独占） | 依赖 |
|---|---|---|---|
| S1 核心 | #1557 | `crates/mobe-transport/**`（除 `src/recovery/`、`src/diagnostics/`）、`crates/Cargo.toml` 的 members、`crates/Cargo.lock` | 无；先合一个只含公开类型的骨架提交 |
| S2 恢复与诊断 | #1558 | `crates/mobe-transport/src/recovery/**`、`src/diagnostics/**` | S1 骨架 |
| S3 黄金样例与门禁 | #1560 | `contract/transport-wire/**`、`scripts/ci/check_no_python_zenoh.py` 及其账本、`scripts/ci/check_rust_zenoh_deps.py`、`tests/tooling/ci/zenoh_guard/**`、`.github/workflows/gate.yml` 中新增的一步 | 无 |
| S4 绑定与适配器 | #1562 | `crates/mobe-py/src/transport/**`、`crates/mobe-py/src/lib.rs`（一行）、`crates/mobe-py/Cargo.toml`、`src/mobe/core/runtime/ports/transport/api.py`、`src/mobe/core/edge/adapters/transport/transport/native/**`、`tests/daemon/transport/native/**` | S1、S2 |
| S5 daemon 切换 | #1563 | `core/app/application/wiring/transport.py`、`netendpoints/{endpoints,forwarding}.py`、`messaging/maintenance.py`、`messaging/status/refresh.py`、`core/domain/cells/kinds/org/mesh.py`、`transport/transport/{__init__,session_actor,presence_actor}.py`、`transport/transport/zenoh/presence.py`（移出）、daemon 入口一处（`ZENOH_RUNTIME`） | S4；t329 的 #1338 先合（只改 `wiring/transport.py` 的 import，约 8 行）。#1545 合入后 `wiring/transport.py` 正好 1000 行，S5 若有净增行须先拆分该文件 |
| S6 测试与脚本 | #1565 | `tests/conftest.py` 预热段、`tests/daemon/transport/**`（除 `native/`）、`sidecar/e2e-zenoh-slots/**`、`contract/e2e/run-*.py` 中导入 Python 适配器的部分、`scripts/verify/zenoh-capability/**`（删除） | S4；与 S5 并行 |
| S7 删除与收尾 | #1566 | `transport/transport/zenoh/**`、`session_recovery.py`、`pyproject.toml` 第 30 行、`uv.lock`、门禁账本收零、`docs/guides/{zenoh-two-machine,wheel-distribution}.md`、`docs/reference/known-problems.md`、`CHANGELOG.md`、`contract/e2e` 混合机群场景 | S5、S6，以及 N2 已随一个发布版运行 |

并行波次（本机同时最多 3 个 worker，Rust 构建与重测试放 Linux 构建节点）：

1. S1、S3 同时开始；S1 骨架合入后 S2 开始。
2. S4。
3. S5、S6 同时。
4. S7。

节点 PR：

- N1 = S1–S4：Rust 路径在 wheel 中，默认仍用 Python 实现，行为不变。
- N2 = S5–S6：默认切到 Rust；内部开关 `MOBE_TRANSPORT_IMPL=python` 可退回。
- N3 = S7：在含 N2 的发布版运行至少一个发布周期后才合入。

与其他线的共享文件：

- `pyproject.toml`：主 Agent 线的 S6 在第 86 行后加 `force-include` 两行，本线 S7 删第 30 行依赖，互不冲突，谁后合谁 rebase。
- `wiring/transport.py`：t329 的 #1338（import 改写，约 8 行）与 daemon-concurrency 线的 #1545（inbox 接入处加一行就绪通知）预计都先合，S5 在其上 rebase。
- daemon-concurrency 线（#1540）的其余文件与本线不重叠。

## 7. 待负责人裁定的产品决定

- **PD-1 端点协议收窄**：配置只接受 `tcp/` 与 `unixsock-stream/`（后者仅 unix），其他协议在配置校验时拒绝，与今天格式不对的端点一样报 `ValueError("not a zenoh endpoint: ...")`，在接触网络之前失败。现在的校验（`zenoh/config.py` 的 `_validate_endpoints`）接受任意「协议/host:port」，但产品代码与指南只用这两种。建议：同意。
- **PD-2 一个发布周期内两套实现并存**：N2 的发布版同时带 Python zenoh（仍从 PyPI 安装）和 Rust zenoh（静态链接），以便用 `MOBE_TRANSPORT_IMPL=python` 回退；N3 才移除。这段时间安装体积会增加 Rust zenoh 的部分。建议：同意。
- **PD-3 移动端**：重申 X1，手机不成为 zenoh peer。本线只保证 `mobe-transport` 不依赖 PyO3、可被将来的移动绑定（UniFFI 或现有 C ABI 方式）复用，不做移动构建，不加移动 CI。手机直入 mesh 需要另行设计（ACL 主体、撤销、OrgFS holder）。建议：同意。
- **PD-4 actor 邮箱的 Rust 类型载荷**：推迟，单独设计；本线只去掉 Python 侧的回调转手。建议：同意推迟。

不需要裁定、已按现有规则处理的：状态、事件、doctor 字段与键都不变；`ps.zenoh.runtime` 是只增字段。

## 8. 灰度与回退

| 阶段 | 生效 | 回退 |
|---|---|---|
| N1 合入 | 无行为变化 | 回滚 N1 |
| N2 发布 | 默认 Rust | daemon 环境设 `MOBE_TRANSPORT_IMPL=python` 并重启 daemon；不需要重新安装 |
| N3 发布 | 只有 Rust | 回到上一发布版 |

混合机群在各阶段都按第 3 节互通。daemon 之间没有需要迁移的持久状态（声明在每次打开会话时重建），回退不涉及数据。

## 9. 验收

- S1/S2：Rust 单测与同进程两会话集成测试（tcp、unixsock-stream），覆盖恢复状态机、退回旧配置、degraded 退避、重放、代数、关闭顺序、回调溢出。
- S3：黄金样例在 Python 与 Rust 两侧都通过；门禁自测。
- S4：互通测试；actor 一致性套件（GIL-01/02、FREE-01/02/03）。
- S5/S6：现有 transport、presence、forwarding、doctor 测试，加上 `contract/e2e` 21、24、28 与半开重连场景，都在默认 Rust 下通过；线程数与延迟记录。
- S7：门禁收零；五个平台 wheel 构建与 smoke（GitHub 托管 runner，Windows 结果只记为托管 runner）；体积与构建时长前后对比；混合机群场景。
- 未实测的项写 UNKNOWN 或 BLOCKED。

## spike 结果

2026-12-21，Linux x86_64（32 核）、Rust 1.93.1、Python 3.12，抛弃式 pyo3 0.30 abi3 cdylib，feature 同 2.1 节。实测：

| 项 | 结果 |
|---|---|
| 互通（Rust ↔ Python eclipse-zenoh 1.9.0，两个进程） | tcp 与 unixsock-stream，双方各作监听方，8 类用例（订阅、发布、queryable、查询、liveliness 声明/观察/history、传输与链路事件）：32/32 通过；默认池再重复 6 轮均 32/32；合池 32/32 |
| 只用稳定 API（去掉 `unstable`，事件监听改为桩） | 其余 28/28 通过 |
| 依赖 | 235 个包；无 `ring`、`aws-lc-*`、`rustls`、OpenSSL、native-tls、QUIC、`zenoh-shm` |
| 冷构建 | 42.1 秒墙钟（用户态 CPU 321 秒，峰值内存约 1.29 GB）；只有 pyo3 的基线 6.2 秒；改一个源文件后增量 2.7 秒 |
| 扩展体积（strip 后） | 11,066,928 B；只有 pyo3 的基线 401,680 B，zenoh 增量 10,665,248 B（约 10.2 MiB）。对照：eclipse-zenoh 的 `zenoh.abi3.so` strip 后 23,323,056 B |
| 线程（单会话，连上对端） | 默认 7 条 zenoh 线程，合池 3 条 |

推断：

- 我们的 wheel 变大，压缩后增量预计远小于 10 MiB；安装总量下降，因为不再下载约 9–20 MB 的 eclipse-zenoh wheel。S7 在五个平台实测后替换此推断。
- 托管 runner 核数少，冷构建按 321 秒 CPU 时间估计，每个平台约增加 1.5–3 分钟，有 Cargo 缓存时接近零。S4 首次 wheel 构建记录实测值。
- 未测：Windows MSVC 与 macOS 构建、manylinux 容器构建、lease 与重连的长时间故障场景、连接重试。这些由 S2、S4、S5 的验收覆盖。

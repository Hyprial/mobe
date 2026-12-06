# 跨端非驻留 mobe-client-core 与 Tauri 双端架构及实施台账

2026-12-06 · WIP · 产品边界已定，实施与运行时验收待完成。源码和契约以 `dev@a088c17b0608d2a02e34dbb550cd6ad024cffeb0` 为基准。相对 #303 的合并提交 `eeab4e32a8`，#151 仅更新 PyPI 发布设计、指南和文档索引。下文仓内路径均相对该基准，两个尚未合入的 PR 另注明版本。

- **边界。** 现有目录不足以划出部署边界。`mobe-client-core` 只承担进程被回收后可重建的工作，目标 host 的 daemon 持有业务状态并持续执行。
- **完整性。** 已有 OIDC、UC06 和本机请求。仍缺逐 PC 配对与撤销、受限远端准入，以及断线后回原 PC 续读和查回执的闭环。
- **并行。** `user-cell` 提供设备身份与撤销向量，`org-cell` 提供席位与 grant 投影。两线可并行，个人配对可独立验收。
- **GUI v4。** #272 的页面与窄屏交互可复用。生产入口须接认证窄桥，分开选 PC 与选组织，按目标能力显示动作。
- **落地顺序。** 先冻结契约并验证 daemon 受限 IPC，再跑通手机发送、丢应答、查回执和撤销。桌面本机等价验收通过后才退出壳内 Python GUI 中转。

**术语。** 沿用[词汇表](../../GLOSSARY.md)中 `host`（一个 mobe home 及其 daemon）和 `daemon`（持有持久状态的常驻进程）的定义。以下为本文设计暂名（design-only names），实施切片落地前先将相应用法与真实锚点登记到 `GLOSSARY.md`：

| 设计暂名或角色用法 | 本文含义 |
|---|---|
| `mobe-client-core` | 桌面与手机共享的跨端非驻留核。现存 `crates/mobe-core` 是 actor 策略库，`src/mobe/core/` 是 Python 节点包。 |
| `host` 的“常驻服务宿主”角色 | 指为客户端提供服务的 PC 上的 host。角色称呼是暂名，`host` 本身沿用词汇表定义。 |
| `remote-client` | 目标 daemon 据以限制远端请求方法与资源的 audience。 |
| `mobe-identity-protocol`、`mobe-client`、`mobe-remote-edge` | 拟建子库，分别承载身份协议、客户端请求与恢复、PC 端远端准入。 |

## 1. 部署与状态所有权

移动进程可能在一次发送后、收到应答前被系统回收。恢复时，手机必须能重新证明身份、选回原 PC、查到同一笔操作的结果。这个条件决定了共同核的边界。能在进程内完成、可取消、可凭少量本地状态重建的能力进入跨端核。需要常驻、托管第三方程序或持续提交业务状态的能力由目标 host 的 daemon 持有。语言和厂商 SDK 影响迁移成本。

| 部署单元 | 职责 | 持久状态和权威 |
|---|---|---|
| 跨端 `mobe-client-core` | 桌面、iOS、Android Tauri 装载同源 Rust 核，向同一套 `gui/` 提供身份、连接、请求及恢复接口。按需验证设备和组织证据，读取历史、发送消息和查回执。 | 设备签名句柄、目标绑定、草稿、历史游标、待查操作键。重连时向目标 PC 重新取证和追赶。 |
| `host` 上的 daemon | 桌面安装包带 daemon，无 GUI 的服务器也可提供服务。运行 actor、PAC、Harness、开发工具链、终端、OrgFS holder、平台长连接及模型接入。 | daemon 提交 home 绑定、配对与撤销、durable inbox、回执与业务状态。客户端退出后，已接纳的任务继续执行。 |

桌面 GUI 经共同核和本机 IPC，手机或另一台获准的 PC 经共同核和远端认证入口，最终都到目标 daemon 的 Daemon Request 和领域准入。两条路径共享契约，各自获得与来源和资源匹配的权限。外部浏览器继续经 `mobe gui` 的 loopback 会话 host。

两个 Tauri 目标在各自的组合根装配同一 `mobe-client-core`。现有 Python 节点分层与 actor 策略库的职责见 `docs/design/module-structure-target-2026-12-03.md:23-82`、`crates/mobe-core/src/lib.rs:13-47`。

## 2. 七项产品与打包裁决

| 项 | 裁决 | 交付判据 |
|---|---|---|
| 1. PC 安装 | 桌面包自带 daemon，可开箱登录、建组，引导按需安装外部 Harness、配置模型和平台。 | 无模型订阅也可完成账号初始化。安装矩阵按实际打包平台记录。 |
| 2. 手机安装 | 同一套静态 Web GUI 加原生远程连接层。 | 移动包的依赖闭包排除 Python、daemon、Harness 和 OrgFS 副本。业务数据从获准的目标 PC 读取。 |
| 3. 配对 | 同账号逐设备、逐 PC 配对。首次由已登录目标 PC 显式确认，个人使用可从零组织开始。 | 同账号、有效设备记录及该 PC 的配对决议分别可验证。 |
| 4. 网络 | 首发覆盖异地和蜂窝，移动端嵌入 Tailcat 客户端能力并支持 DERP。 | LAN 门先行，异网真机与强制中继各自留证。 |
| 5. 能力 | 手机可看状态、读历史、发消息、查回执。创建或销毁 Agent、管理本机 Harness 和凭据归 PC。 | daemon 拒绝远程终端输入、模型 Key 导入及任意文件或命令，即使绕过页面也同样拒绝。 |
| 6. 多 PC 和断线 | 一次一台活动 PC，顶部显式切换。草稿保留，已发操作回原 PC 查。 | A 的迟到应答不能写入 B 的视图，断开连接不能触发目标 PC 的 `auth.logout`。 |
| 7. GUI v4 首版 | 优先对话、群聊、连接与 Harness 引导。动态、收藏、资料库按已交付能力显示。 | “发起群聊”和“创建组织”分别操作。conversation 记录交互，cell 表达实体组织。见 `GLOSSARY.md:88-106`。 |

例如，飞书短时且可恢复的 OpenAPI 调用，在有双端需求时可实现为 Rust 适配器。当前由 daemon 监督的 Lark 事件接收 worker 需长期在线，即使改写为 Rust 仍属节点服务。依赖外部 CLI 的能力同理。见 `src/mobe/core/edge/adapters/platform/lark/outbound/stream.py:17-32`。

## 3. 已有能力与 Core 缺口

| 边界 | 基准树上的事实 | 需要交付的契约或行为 |
|---|---|---|
| OIDC → 账号 | #166（`89893c635a`）已合入。生产 issuer 取自 [DEFAULT_PROFILE.issuer 的固定定义](../../src/mobe/core/app/configuration/network_profile.py#L126)，公共客户端为 `mobe`。设备授权、轮询、UserInfo 已有实现，旧 Casdoor home 有迁移指南。见 `src/mobe/core/app/configuration/network_profile.py:124-129`、`src/mobe/core/app/login/oidc.py:374-455`、`docs/guides/migration-casdoor-to-oidc.md:1-17`。 | 两端以受信 issuer 和不可变 sub 比对身份（`uid=u.<sub>`）。手机独立证明自己的账号。PC 登录由服务该 home 的 daemon 提交。 |
| User Cell → 配对 | #256 UC06（`ceefb763c5`）已合入。同一 `(uid, deviceUid)` 的签名记录绑定 issuer、authority、用途与公钥。高代次优先，同代同钥撤销优先，同代异钥为冲突且无活动成员，可由更高已验证代次修复。零成员合法，`replication` 与 `deviceReady` 独立。见 `contract/identity/user-cell.md:3-87`、`src/mobe/core/domain/cells/kinds/user/impl/devices.py:112-229`。 | 注册与合并原语之外，须接入持久化和读取投影。首配须把账号证明、双方设备和目标、双向挑战、PC 人工确认与传输键关联。PC daemon 单写配对、撤销和代次。自签记录、URL 或 OTP 单独不足以首配。User Cell 的空 `permissions` 保持原义。 |
| 发现 → 可达 | Go Tailcat 已处理 DERP、可选 STUN、peer 和按 member/nodekey 的流准入。见 `contract/sidecar-tailcat/README.md:9-29`、`sidecar/mobe-tailcat/internal/exposuregate/gate.go:89-97`。 | 无组织时也要能通过带外方式可信引介 PC，经受限 rendezvous 建立会话。应用设备键与 Tailcat nodekey 要有可验证的绑定。首配期间保持端口和对端范围受限。 |
| 专用传输 → 请求 | Zenoh 提供 presence 与专用 user delivery 查询和回执。OrgFS 提供文档、版本、holder 的同步端口。见 `src/mobe/core/edge/adapters/transport/user_delivery/transport.py:54-79`、`src/mobe/core/edge/adapters/storage/replicated_spaces/sync/interface.py:67-103`。 | 在线探测、同步成功只证明相应层可用。通用请求另经配对和领域授权。手机无需成为 Zenoh 复制 peer 或 OrgFS holder。 |
| 组织与服务 → 资源 | `service grant` 位于授权方组织目录。具体接收者须有当前成员席位及合格设备，暴露端按有效设备键求交集。OrgFS Web 已有先取连接身份、再查指定空间的先例。见 `contract/service-grants/README.md:39-109`、`src/mobe/core/domain/cells/service_grants/enforcement/derive.py:121-149`。 | 个人访问以配对为基础。访问组织或分享服务再叠加相应席位、设备、grant、代次和有效期检查。根组织管设备，子组织管席位，撤销最后一台设备可保留席位。核只验证有明确来源的投影，节点在提交时最终授权。 |
| 本机 IPC → 远端准入 | daemon 监听本机 IPC，GUI host 只绑 loopback，进程内 `RequestHttpServer` 以 `listen=False` 经 ASGI 调用。独立 HTTP 服务也限本机。普通私有 IPC 信任 OS 访问，HTTP catalog 筛 `local-operator`。见 `src/mobe/core/edge/api/ipc/server.py:137-145`、`src/mobe/gui/host/__main__.py:113-124`、`src/mobe/gui/host/local/__init__.py:87-106`、`src/mobe/core/edge/api/request_http/config.py:315-343`、`src/mobe/core/edge/api/request_http/catalog.py:248-291`。 | 缺少以手机身份逐次授权的通用网络入口。先交付受限 IPC、可信来源传递与按资源裁剪的目录，再开放网络监听。loopback 绑定、本机 bearer、cookie 和原有 operator IPC 均保留各自的信任范围。 |
| 本机 TTY → 会话视图 | #297（`54601109bc`）、#300（`899911a7a6`）、#303（`eeab4e32a8`）依次交付本机 operator TTY 交接、Claude 和 Pi 交互成员。`agent.tui.attach` 是 unary 本机操作，`http_exposed=False`。JSON 或重定向返回状态和本机命令。见 `skills/mobe/references/agents.md:37-43`、`src/mobe/core/edge/api/request_catalog/agent/tui/__init__.py:14-75`。 | 手机看获准的状态、历史和消息，欠缺的状态用窄只读投影补齐。返回体排除 terminal 路径和 attach 命令。增量输出另需有界游标、脱敏、代次与续读。PTY 输入和接管另行裁决。 |
| 写后断线 → 查回执 | `message.send` 用 `retry=never`，结果未知走 `message.send.key_lookup`。单聊已有标签页存键，群聊 post 有独立的 unknown 处理。见 `contract/daemon-request/README.md:163-170`、`gui/src/features/chat-channels/impl/daemon-api/chat-send.ts:390-415`、`gui/src/features/chat-channels/impl/daemon-api/group-post.ts:175-198`。 | 发送前可靠保存待查键，回原目标按原方法契约查证。回执表明节点已接纳，送达和回复需各自的证据。无权威查询的操作保留未知，禁止自动重发。 |

## 4. Rust 交付边界与依赖方向

### 4.1 继承 native engine 与 Tailcat 的既有决定

10 月 native 迁移按 S0 确定资源权威、顺序、容量和故障域，S1 交付可安装共享底座与薄绑定，S2 按资源替换生产路径并删除旧实现。沿用同仓 `crates/`、pure core 独立于 CPython、Hatch/Cargo 同 wheel、Tauri workspace 和锁独立的分发决定。双端复用 Rust 源，分别构建 wheel 和原生包。旧 `app/` 已退役。见 `docs/design/actor-rustify-implementation-plan-2026-10-24.md:42-58`、`docs/design/actor-rustify-build-distribution-adr-2026-10-24.md:7-20`、`docs/design/gui-retirement-restore-ledger-2026-10-27.md:158-172`。

11 月 ABI v1 允许 Rust 调 Python handler，消息对 engine 不透明。Ractor 组合监督、死信、定时器和工作池；FIFO、generation、custody、ask 服从已有 ABI，网络、持久化和序列化在其外。native factory 注入限测试。P1 规格、P2 端口、P3 一致性及 P6/P9 解锁原生实施，P4/P5 和各资源切片收敛持有者，P7 每进程共享引擎，P8 清理旧引擎。基准树默认 native，`reference-abi` 须显式选择。新增身份协议的版本化数据接口独立于 `mobe._core.actors`。见 `docs/design/actor-engine-native-abi-spec-2026-11-01.md:14-66`、`docs/design/actor-engine-native-abi-spec-clarifications-2026-11-03.md:17-23`、`docs/design/actor-rustify-python-line-handoff-2026-11-07.md:54-87`、`src/mobe/core/engine/port/engine.py:37-55`、`crates/mobe-py/src/lib.rs:27-52`。

PC 保留 Go Tailcat sidecar。手机先用 iOS/Android 打包探针验证可取消、可关闭、能报告 peer/key 的最小 Go 客户端库。Rust 侧封装它，DERP、打洞、租约和成员控制面继续归既有网络引擎。保持 OrgFS → Zenoh → Tailcat 的依赖方向，网络层不回调上层业务准入。首条旅程使用认证安全流；若专用查询需要 Rust Zenoh，再验证 wire/version、发现、撤销互通。参见 `docs/design/tailcat-engine-layering-2026-10-21.md:1-27`、`sidecar/mobe-tailcat/internal/engine/clients.go:66-82,265-275`。

### 4.2 A · mobe-identity-protocol

纯 Rust 库接收协议数据、单调时钟、网络、浏览器和签名端口。抽取 discovery 与 issuer/同源端点校验、设备授权、pending/slow_down、取消、超时、UserInfo 和稳定 uid。UC06 共用规范序列化（UTF-16 键排序、安全整数、长度限制）、签名域分隔、严格 base64、Ed25519 验签、keyId 和合并规则。密码算法用成熟实现。PC daemon 经 `mobe-py` 新增版本化薄绑定消费同一实现，手机直接链接。现有协议入口见 `src/mobe/core/domain/cells/kinds/user/onboarding/credentials/oidc.py:155-220,275-325,332-391`、`src/mobe/core/app/login/oidc.py:152-193,213-231,402-455`，设备向量见 `tests/daemon/cells/user/devices/test_registry.py:26-73`。

桌面发起 daemon 的 `auth.login.begin`，由 daemon 完成唯一的 home 登录事务。手机独立执行设备码流程，系统浏览器办理授权；界面可显示验证 URI 与 user code，device code secret、token 和私钥停留在原生可信侧。每台设备只有一个签名托管者，PC GUI 与 daemon 复用同一设备身份。OS 密钥容器须分别证明签名用途和无人值守重启能力，既有 PC 凭据留在 PC。验收覆盖双端与 Python binding 的字节级正负向量、错 issuer/目标/钥、同代冲突、撤销、记录持久化、重启恢复及 FFI/日志保密。见 `contract/identity/user-key.md:3-8,53-65`。

### 4.3 B · mobe-client

两个 Tauri 目标使用同一请求核。窄桥只接受已确认目标的连接、会话描述读取、已准入请求和断开。描述符包含方法/结果版本、catalog digest、可调用集、verifiedWrites、generation 和确认上下文。目录从 Daemon Request 契约生成或校验，再与目标 PC 当前授权取交集。缺目录即拒绝。现有 `createBackendConnection` 可接收仅带 `invoke` 的 transport，也有省略 methods 的兼容路径；原生组合根须显式收紧。见 `gui/src/app/backend/connection.ts:12-32,54-97`。

**远端版本偏斜。** 应用商店延迟发版或目标 PC 延迟升级时，每次建连和重连都按双方当前描述符协商：

| 握手结果 | 客户端行为 | 目标 daemon 准入 |
|---|---|---|
| `interfaceVersion` 主版本不兼容 | 拒绝建立远端会话。可判别的握手错误携带客户端与 daemon 双方协议版本，界面指出应升级手机 App 还是目标 PC daemon。 | 握手即返回版本不兼容错误，不签发会话，不分派业务请求。 |
| 主版本兼容，`catalogDigest` 或单方法修订不同 | 在授权范围内按兼容投影读状态、对话列表和历史游标，未知扩展态显示为只读“未知”。逐方法比对名称、请求修订和回执修订，仅启用三者精确匹配且获准的写动作。失配动作不可用，顶部给出非阻断升级提示，可继续浏览。 | 在效果提交前按当前方法名及请求、回执契约修订复核。缺失、未知或过期的写修订均拒绝且无业务效果；目录摘要差异不影响已验证匹配的方法。 |

- **PC 本机。** 现壳用 `ui` 作为 frontendDist，监督 `mobe gui --no-open --json --port 0 --stdin-stop` 并导航至 launch URL。目标是内置 `gui/dist`，仅可信本地页面可调用受限 IPC adapter。保留 OS 私有端点、bootstrap、同进程换绑、会话代次、确认、读写范围与失败恢复。浏览器和原生运行同一领域旅程，分别验证同源/CSRF/一次性 grant 和窄桥/可信来源/代次。手机首条读写、查回执与撤销旅程通过后，且本机等价门通过，方可退出桌面壳专用的 Python GUI 中转。外部浏览器及其开发工具隔离继续使用原 host，关窗后 daemon 继续运行。见 `clients/native/src-tauri/tauri.conf.json:6-10`、`clients/native/launcher/src/child.rs:51`、`clients/native/src-tauri/src/main.rs:176-195`、`contract/gui-session/README.md:39-68,98-135`。
- **手机远端。** 换用认证安全流 transport。设备 pin、撤销、换网、应用挂起及冷启动由原生侧处理，对页面维持同一 `invoke`、目录、错误和生命周期。桥排除任意 URL、socket 路径、文件、shell 和通用原生 HTTP。两端共用 UI、桥和协议，管理权限随目标及来源变化。
- **写入恢复。** 发前持久写 `(issuer/uid, targetPc, method, operationKey, resource, state)` 和原授权上下文，不存 token。业务键跨会话有效，临时 generation 在重连时更新。存键失败则停止发送；发送一次后丢应答即记未知。回原 PC 重新准入，核对查询目标与回执，方可结清。查询未知、过期或方法没有查询契约，继续显示未知。群聊 post 不能套用单聊 lookup，客户端不能生成业务回执。
- **读取恢复。** 节点持有执行和事件源，提供限定资源的快照与可取消的有界增量。核区分暂无变化、游标过期需重取快照、撤销须清除受保护视图。仅持久保存必要游标，恢复先认证、核对目标再补齐。已有聊天 after 游标可复用。见 `gui/src/features/chat-channels/impl/history-progress.ts:32-54`。

### 4.4 C · mobe-remote-edge

PC 单独装配并监督最小权限的 Rust 网关。Tailcat 提供已验证传输对端；加密会话内完成双方挑战和设备/目标/输运键绑定；按当前配对代次和适用 grant 投影目录；由受限 IPC 把来源带到 daemon，最后按方法和具体资源准入、提交、出回执。网关承担帧大小、并发、流量、超时和停机预算，可用 Tokio 及有明确顺序的中间件。请求体不能自报 principal 或 operator。

先交付独立受限 IPC 端点，或由 daemon 签发并绑定网关实例和连接的不可伪造会话能力。网关仅消费有时效的投影，拒绝重放、超范围方法、未知版本及无法验证的快照。daemon 单写配对与 ACL，在效果提交边界复核。换绑、设备撤销/冲突、grant 失效时，结束相应会话、已开流及未提交的确认动作，保留已提交效果的权威回执。网关重启或策略来源失联时关闭准入。若无法证明网关 OS 隔离和 IPC 最小权限，远端上线 **BLOCKED**。

组织权限证明须定义信任根、作用域、资源、时效和代次。现有部分 OrgFS/grant 文档没有可离线验证的签名，不能把 UC06 公钥直接用于证实这些数据。证据缺失时收回相应能力；最终授权由节点基于最新名册决定。见 `docs/design/org-cell-phase-one-2026-12-04.md:5-11,24-28`、`contract/service-grants/README.md:119-141`。

### 4.5 迁移成本与中期边界

| 当前范围 | 依赖与取舍 | 启动下一步的条件 |
|---|---|---|
| 外部平台与 Harness | `lark-oapi`、`typesafe-sdk`、可选钉钉、Matrix/vodozemac、WeCom 和现有 MCP SDK 继续由 PC adapter/worker 使用。 | 有双端需求且协议调用可取消、可重建时，才抽对应 OpenAPI 片段。长连接和第三方进程生命周期留在节点。 |
| 内部机制 | `cryptography` 对应的签名协议先抽。Zenoh、pycrdt、jsonschema、pycasbin、filelock、Windows 条件 pywin32 和标准库 SQLite 保持各自权威。 | 安全目录、原子写、锁和 IPC 先证 Unix 私有权限与 Windows ACL、链接防护、崩溃释放等价。OrgFS 向量编解码、有限 SQLite 操作、Rust Zenoh 或 engine 热点须有第二消费者或测得瓶颈，并证明单 writer、CRDT 字节互通、崩溃/回放语义。 |
| 服务和工具 | `httpx`、WebSocket、FastAPI/uvicorn/httptools、packaging、PyYAML、Typer 和 Rich 服务于现有节点、浏览器 host、CLI 及构建。 | 首版保留 PC onboarding/home 提交、Agent/Harness 生命周期、PAC、conversation/inbox、外部连接器和浏览器 host。测试 extra 和 Hatch 构建依赖不进入手机包。 |

直接依赖见 `pyproject.toml:17-38,43-55`。固定基准的 Python `core` 源码按 app/engine/domain/runtime/edge 分别有 362/62/460/111/576 个文件。M1–M7 账本分别记录 128/149/34/175/5/8/153 个违规身份，另有 public-face-bypass 4,618 个身份（4,673 次）、reverse-domain 6 个（6 次）。这些数字量化现有边界债务。每次迁移以真实调用者、互操作向量和运行证据决定范围。

## 5. GUI v4 复用与 PC 三步引导

PR #272 的固定 head `57df78fb90` 与基准的共同祖先为 `63cf173227`。11 个变更文件均属设计、交接和离线原型。两树的 `clients/native/`、`packaging/clients/`、`src/mobe/gui/` 相同，手写前端及 API 投影已有差异。`gui/src/client/generated/index.ts:1-4` 在 dev 有 126 个投影方法，digest 前缀 `9a44dfb3`；原型分支有 127 个，前缀 `1b2e9109`。实现从目标契约生成目录，运行时按获准子集显示能力。

复用窄屏单栏与返回、对话详情及引导交互。生产组合根连接现有 App、页面与状态控制器，遵循 `gui/docs/shared-ui-entry.zh-CN.md:9-21`。按 390px 宽度、触区、键盘、安全区、断开和撤销分别验收。切 PC 的入口独立于切组织，清理旧代次的受保护数据。原型里的假登录、浏览器本地私钥、附件和资料库占位停留在原型。原型动作和差距见 #272 固定版本的 `docs/design/gui-v4-handoff-2026-12-05/actions.md:45-72` 与同目录 `gaps.md:17-54`。

1. **本机 daemon 与账号。** 引导用户确认服务就绪、完成设备码登录、建组。模型服务可在后续配置。手机配对与模型订阅分别确认。
2. **外部 Harness。** 按 daemon 的 PATH 探测选定的可执行程序。收到 `HARNESS_BINARY_MISSING` 后显示安装指导，安装后由用户重新检查。见 `contract/daemon-request/README.md:90-103`。
3. **模型与平台。** 目标 PC 的 daemon 接本机 Magpie。自有账号或 Key 直接在 Magpie 配置；共享服务走 `service grant → 本机映射 → 接收方 Magpie 自定义 provider`，到期或撤销时清理。按实际目录选 `group/...` 等逻辑模型，mobe/agent 不保存上游 Key。Lark 等平台由各自 adapter 单独引导。手机只展示与获准任务有关的目标 PC 状态。

PR #281 在 `5c91ac138e` 为草稿，其切片删除旧会员网关、部分 Harness/probe 分支、GUI 会员选项与专用校验。dev 仍可见旧选项。新引导沿用 Magpie 方向，实际启动、grant 撤销及各 Harness 需分别验证。模型服务网关与远控请求网关有不同的信任范围。见 `docs/design/provider-magpie-2026-11-27.md:10-33` 和 #281 固定版本的 `docs/reference/harness-model-providers.md:222-224`。

#272 provider v4.1 可以复用四项回退规则。没有状态原因就显示通用不可用；没有动态 provider 清单就不列候选；缺 grant 来源证据就保持只读；没有模型目录就不能宣称可启动。“本机”明确指当前目标 PC。Windows 单列模型服务能力，手机排除导入、删除、订阅登录。见 #272 固定版本的 `docs/design/gui-v4-handoff-2026-12-05/provider-settings.md:180-187`。

## 6. 并行工作包与合流顺序

先冻结主体、目标、资源、代次、游标和回执的协议向量。各线用合成数据并行验证成功、拒绝和未知状态。每个请求方法的 MethodSpec、OpenAPI、生成客户端和 mock 由同一实施包同步更新。首个纵向交付是手机向一台 PC 发消息、丢应答后查回执、撤销后被拒。其通过与本地等价门共同决定桌面中转退出时间。

- [ ] **WP1 · User Cell / 身份协议。** `user-cell` 线拥有 OIDC/UC06 向量、设备事实、首配与撤销提交。交付 A 的 Rust 与 Python 两个入口，同一输入逐字节等价；重启后同代冲突与撤销仍生效。
- [ ] **WP2 · Org Cell / 组织投影。** `org-cell` 线拥有根组织设备、子组织席位和 grant 来源，提供有效、撤销、未知及代次样例。与 WP1 并行；个人无组织路径可独立通过。缺证据或权限过期的组织访问须被拒。
- [ ] **WP3 · 节点准入。** 待指派（unassigned，尚无现成业务线）。交付受限 IPC、方法/资源准入、可恢复会话视图和 C；用 WP1/2 的正负向量先验 daemon 再开监听。即使调用者直接提交请求也无法取得本机 operator 权限。
- [ ] **WP4 · 客户端及原生打包。** 待指派（unassigned，尚无现成业务线）。交付 B、Tauri 窄桥、草稿和待查索引、共享 GUI 组合根及 PC 三步引导。与 WP3 依同一描述符并行。区分发出、已接纳、送达、未知；切机与重启保持原键和目标。
- [ ] **WP5 · Tailcat 移动接入。** 待指派（unassigned，尚无现成业务线）。复用 Go 引擎，先在 iOS 和 Android 证明库可装载、可停止、可读到验证后的 peer/key，再合流 WP3/4。记录体积、前后台资源及蜂窝耗电。若移动绑定或密钥托管探针失败，记 BLOCKED 并保留首发网络要求。

### 验收门与证据

每个门记录平台、固定提交、目标、步骤、服务端回执或拒绝和最终状态。静态文档核查不足以勾选运行时门。

- [ ] **G1 · 本机双端承载。** 验桌面安装包、wheel 和两个移动包的实际依赖闭包。桌面以正式 `gui/dist` 完成 bootstrap/恢复、登录/重绑、目录、发送、查回执、关窗后继续执行。浏览器和原生给出相同领域结果，跨源浏览器请求和非内置页面桥调用均被拒。移动包缺扩展或信任材料时明确失败。现有打包资料仅覆盖 macOS arm64，见 `packaging/clients/README.md:1-14`。
- [ ] **G2 · 同账号双机 LAN。** 手机与 PC A 首配，能读历史、发消息和查回执。再用 PC B 切机，再用另一台已配设备做撤销对照。A 写出后断网，切 B 不重发、不串草稿，回 A 重认证后原键只有一份回执。不同账号、未确认、同代异钥、过期、撤销和超范围方法均被 daemon 拒绝。覆盖 PC 重启/换绑、撤销与在途提交竞争，区分已提交与未提交结果。
  - 分别让 App、daemon 落后一版。`interfaceVersion` 主版本不兼容时，两种方向均拒绝建连；核对错误携带双方版本、界面提示升级落后端。
  - 主版本兼容时分别制造目录摘要差异、请求修订差异和回执修订差异。核对获准的状态、对话列表、历史游标可读，未知扩展态显示为只读未知，升级提示不阻断浏览。以精确匹配的授权写成功为对照；失配写在界面不可用，直接提交过期或未知修订也被 daemon 拒绝，业务状态保持原值。
- [ ] **G3 · 异地蜂窝与 DERP 真机发版门。** iOS、Android 分别以真机连接异网 PC，记录 Wi-Fi 与蜂窝切换、强制 DERP 的路径证据、PC 离线/重启、手机前后台与冷启动恢复、撤销后旧流和新流均拒绝。`contract/e2e/33-service-grant.md:19-27,93-99` 的本机 labrelay 只验证其端口场景。每个平台独立给出 PASS / FAIL / BLOCKED。

截至本设计基准，新桥、受限 IPC、移动配对/撤销、Magpie 完整旅程、LAN/WAN 真机与功耗均为 **UNKNOWN**。若首配、隔离、安全存储、移动传输无法满足对应门，记下具体阻塞。只有改变七项产品边界才需重新裁决，例如开放远端终端输入、要求先建组织、取消蜂窝/DERP 或允许手机离线独立执行。

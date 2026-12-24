# 跨端非驻留 mobe-client-core 与 Tauri 双端架构及实施台账

2026-12-06 · WIP · 按产品最终裁决修订 #309。下列源码行号、依赖统计和原型对照沿用原调研基准 `a088c17b06`；当前实施与真机验收待完成。

**已定（负责人 2026-12-21，#1636）**　本文下列说法已改：手输短码不再是用户的备用路径，扫码失败时复制配对链接（[d-pairing-qr-link](../reference/decisions.md#d-pairing-qr-link)）；PC 上的「允许」也可由电脑上的 Agent 问过用户后执行（[d-pairing-allow-on-computer](../reference/decisions.md#d-pairing-allow-on-computer)）；手机版本落后时只读并显示更新横幅，不再拒绝连接（[d-phone-behind-readonly](../reference/decisions.md#d-phone-behind-readonly)；2026-12-24 起，协议相通时只停用不相容的操作，见 [d-phone-incompatible-only](../reference/decisions.md#d-phone-incompatible-only)）。

- **部署。** 手机打包用户态 Tailcat，手动打开 App 后按需连回目标 host。对话、代码、图片和文件都走这条业务通道。
- **后台。** v1 接受锁屏或挂起后冻结断线、无系统推送。回前台重连，按 `afterCursor` 补读并更新应用内通知与未读；写结果未知时回原 PC 按 `operationKey` 查回执。
- **配对。** 已登录 PC 展示一次性二维码或短码并由用户在 PC 确认，手机把独立可撤销 Bearer 存入系统安全存储。
- **准入。** PC daemon 经本机 Go Tailcat sidecar 接入，以确认绑定和固定方法白名单逐资源授权。跨端 OIDC/UC06 核、多钥挑战、独立网关与受限 IPC 属后续加固。
- **交付。** v1 全部业务依赖移动端 Tailcat，先做 WP5 的双端 App 装载与握手探针 G0。G0 通过后再全面实施 WP3、WP4，验收共享 GUI 的前台扫码、读写、恢复与撤销。只有 owner 明确指定才可并行实施；若 G0 失败，须由 owner 重新裁决是否改走云端业务转发。v2 再独立部署仅发 `<1KB` 提醒的 APNs/FCM 推送桥，点击后复用 v1 同步。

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
| 跨端 `mobe-client-core` | 两个 Tauri 目标向同一套 `gui/` 提供连接、请求及恢复接口。手机进程内按需启动用户态 Tailcat。 | 原生系统安全存储保管配对 Bearer；草稿、游标和待查键按账号作用域、目标和资源分区。 |
| `host` 上的 daemon | 桌面安装包带 daemon，无 GUI 的服务器也可提供服务。运行 actor、PAC、Harness、开发工具链、终端、OrgFS holder、平台长连接及模型接入。 | daemon 提交 home 绑定、配对与撤销、durable inbox、回执与业务状态。客户端退出后，已接纳的任务继续执行。 |

v1 手机 → 用户态 Tailcat → 目标 PC 的 Go sidecar → daemon 移动接入层 → Daemon Request 领域实现。直连表示业务对端是目标 PC；底层允许经 DERP 到达该对端。v1 不建云端业务转发服务，不接 APNs/FCM。App 挂起期间由 daemon 持续提交；用户手动回前台后重新认证并补读。桌面目标路径为共同核和本机 IPC，外部浏览器继续经 `mobe gui` 的 loopback 会话 host。

v2 出现后台提醒需求时，在海外或香港独立部署单节点 TLS 443 推送桥。PC 提交已授权的提醒，桥经 APNs（`.p8`）或 FCM（先覆盖 GMS，国内厂商推送后置）发可见提醒或短摘要及不透明导航线索，整个通知载荷 `<1KB`，用户可关闭锁屏预览。桥不存历史、不转业务流量。点击仅唤醒 App 并提示目标，正文与富媒体仍经 v1 通道向原 PC 鉴权读取。

两个 Tauri 目标在各自的组合根装配同一 `mobe-client-core`。现有 Python 节点分层与 actor 策略库的职责见 `docs/design/module-structure-target-2026-12-03.md:23-82`、`crates/mobe-core/src/lib.rs:13-47`。

## 2. 七项产品与打包裁决

| 项 | 裁决 | 交付判据 |
|---|---|---|
| 1. PC 安装 | 桌面包自带 daemon，可开箱登录、建组，引导按需安装外部 Harness、配置模型和平台。 | 无模型订阅也可完成账号初始化。安装矩阵按实际打包平台记录。 |
| 2. 手机安装 | 同一套静态 Web GUI 加原生远程连接层。 | 移动包的依赖闭包排除 Python、daemon、Harness 和 OrgFS 副本。业务数据从获准的目标 PC 读取。 |
| 3. 配对 | 已登录目标 PC 开启移动访问，用户扫码或输入一次性短码，在 PC 显式确认该安装。 | 每个 PC 独立签发并可撤销该安装的 Bearer；个人路径无需组织或手机独立 OIDC 设备码登录。 |
| 4. 网络与通知 | v1 仅前台按需 Tailcat，接受锁屏冻结、断线和无系统推送；v2 只新增 `<1KB` 云端敲门。 | LAN 首切、异网蜂窝与 DERP 分别留证；回前台从原 PC 补齐，二期点通知复用同一路径。 |
| 5. 能力 | 服务端固定白名单仅含状态、历史、授权附件读取、发送消息及查回执。 | daemon 拒绝远端终端输入、凭据管理、任意宿主文件与命令，移动绑定严禁映射为本机 operator。 |
| 6. 多 PC 和断线 | 一次一台活动 PC，顶部显式切换。草稿保留，已发操作回原 PC 查。 | A 的迟到应答不能写入 B 的视图，断开连接不能触发目标 PC 的 `auth.logout`。 |
| 7. GUI v4 首版 | 优先对话、群聊、连接与 Harness 引导。动态、收藏、资料库按已交付能力显示。 | “发起群聊”和“创建组织”分别操作。conversation 记录交互，cell 表达实体组织。见 `GLOSSARY.md:88-106`。 |

例如，飞书短时且可恢复的 OpenAPI 调用，在有双端需求时可实现为 Rust 适配器。当前由 daemon 监督的 Lark 事件接收 worker 需长期在线，即使改写为 Rust 仍属节点服务。依赖外部 CLI 的能力同理。见 `src/mobe/core/edge/adapters/platform/lark/outbound/stream.py:17-32`。

## 3. 已有能力与 Core 缺口

| 边界 | 基准树上的事实 | 需要交付的契约或行为 |
|---|---|---|
| OIDC → 账号 | #166（`89893c635a`）已合入。生产 issuer 取自 [DEFAULT_PROFILE.issuer 的固定定义](../../src/mobe/core/app/configuration/network_profile.py#L126)，公共客户端为 `mobe`。设备授权、轮询、UserInfo 已有实现，旧 Casdoor home 有迁移指南。见 `src/mobe/core/app/configuration/network_profile.py:124-129`、`src/mobe/core/app/login/oidc.py:374-455`、`docs/guides/migration-casdoor-to-oidc.md:1-17`。 | PC 登录由其 daemon 提交。v1 手机凭 PC 所有者授权的逐安装绑定访问；独立设备码登录归后续加固。 |
| User Cell → 配对 | #256 UC06（`ceefb763c5`）已合入。同一 `(uid, deviceUid)` 的签名记录绑定 issuer、authority、用途与公钥。高代次优先，同代同钥撤销优先，同代异钥为冲突且无活动成员，可由更高已验证代次修复。零成员合法，`replication` 与 `deviceReady` 独立。见 `contract/identity/user-cell.md:3-87`、`src/mobe/core/domain/cells/kinds/user/impl/devices.py:112-229`。 | v1 由 PC daemon 单写配对和撤销。后续独立身份加固复用 UC06 向量、持久投影及设备挑战。 |
| 发现 → 可达 | Go Tailcat 已处理 DERP、可选 STUN、peer 和按 member/nodekey 的流准入。见 `contract/sidecar-tailcat/README.md:9-29`、`sidecar/mobe-tailcat/internal/exposuregate/gate.go:89-97`。 | 二维码携带目标 Tailcat 对端引介信息与短时高熵配对 secret；短码只索引同一条限时记录，限制尝试。受限配对流仅可申请绑定，PC 确认后一次性消费并给该手机发独立高熵 Bearer。 |
| 专用传输 → 请求 | Zenoh 提供 presence 与专用 user delivery 查询和回执。OrgFS 提供文档、版本、holder 的同步端口。见 `src/mobe/core/edge/adapters/transport/user_delivery/transport.py:54-79`、`src/mobe/core/edge/adapters/storage/replicated_spaces/sync/interface.py:67-103`。 | 在线探测、同步成功只证明相应层可用。通用请求另经配对和领域授权。手机无需成为 Zenoh 复制 peer 或 OrgFS holder。 |
| 组织与服务 → 资源 | `service grant` 位于授权方组织目录。具体接收者须有当前成员席位及合格设备，暴露端按有效设备键求交集。OrgFS Web 已有先取连接身份、再查指定空间的先例。见 `contract/service-grants/README.md:39-109`、`src/mobe/core/domain/cells/service_grants/enforcement/derive.py:121-149`。 | 个人访问以配对为基础。访问组织或分享服务再叠加相应席位、设备、grant、代次和有效期检查。根组织管设备，子组织管席位，撤销最后一台设备可保留席位。核只验证有明确来源的投影，节点在提交时最终授权。 |
| 本机 IPC → 远端准入 | daemon 监听本机 IPC，GUI host 只绑 loopback，进程内 `RequestHttpServer` 以 `listen=False` 经 ASGI 调用。独立 HTTP 服务也限本机。普通私有 IPC 信任 OS 访问，HTTP catalog 筛 `local-operator`。见 `src/mobe/core/edge/api/ipc/server.py:137-145`、`src/mobe/gui/host/__main__.py:113-124`、`src/mobe/gui/host/local/__init__.py:87-106`、`src/mobe/core/edge/api/request_http/config.py:315-343`、`src/mobe/core/edge/api/request_http/catalog.py:248-291`。 | v1 daemon 内置移动接入层经本机 sidecar 收流。按 Bearer 解析已确认绑定并校验当前 owner、目标、方法和资源；本机 IPC、operator bearer、cookie 均不对手机开放。 |
| 本机 TTY → 会话视图 | #297（`54601109bc`）、#300（`899911a7a6`）、#303（`eeab4e32a8`）依次交付本机 operator TTY 交接、Claude 和 Pi 交互成员。`agent.tui.attach` 是 unary 本机操作，`http_exposed=False`。JSON 或重定向返回状态和本机命令。见 `skills/mobe/references/agents.md:37-43`、`src/mobe/core/edge/api/request_catalog/agent/tui/__init__.py:14-75`。 | 手机看获准的状态、历史和消息，欠缺的状态用窄只读投影补齐。返回体排除 terminal 路径和 attach 命令。增量输出另需有界游标、脱敏、代次与续读。PTY 输入和接管另行裁决。 |
| 写后断线 → 查回执 | `message.send` 用 `retry=never`，结果未知走 `message.send.key_lookup`。单聊已有标签页存键，群聊 post 有独立的 unknown 处理。见 `contract/daemon-request/README.md:163-170`、`gui/src/features/chat-channels/impl/daemon-api/chat-send.ts:390-415`、`gui/src/features/chat-channels/impl/daemon-api/group-post.ts:175-198`。 | 发送前可靠保存待查键，回原目标按原方法契约查证。回执表明节点已接纳，送达和回复需各自的证据。无权威查询的操作保留未知，禁止自动重发。 |

## 4. Rust 交付边界与依赖方向

### 4.1 继承 native engine 与 Tailcat 的既有决定

10 月 native 迁移按 S0 确定资源权威、顺序、容量和故障域，S1 交付可安装共享底座与薄绑定，S2 按资源替换生产路径并删除旧实现。沿用同仓 `crates/`、pure core 独立于 CPython、Hatch/Cargo 同 wheel、Tauri workspace 和锁独立的分发决定。双端复用 Rust 源，分别构建 wheel 和原生包。旧 `app/` 已退役。见 `docs/design/actor-rustify-implementation-plan-2026-10-24.md:42-58`、`docs/design/actor-rustify-build-distribution-adr-2026-10-24.md:7-20`、`docs/design/gui-retirement-restore-ledger-2026-10-27.md:158-172`。

11 月 ABI v1 允许 Rust 调 Python handler，消息对 engine 不透明。Ractor 组合监督、死信、定时器和工作池；FIFO、generation、custody、ask 服从已有 ABI，网络、持久化和序列化在其外。native factory 注入限测试。P1 规格、P2 端口、P3 一致性及 P6/P9 解锁原生实施，P4/P5 和各资源切片收敛持有者，P7 每进程共享引擎，P8 清理旧引擎。基准树默认 native，`reference-abi` 须显式选择。新增身份协议的版本化数据接口独立于 `mobe._core.actors`。见 `docs/design/actor-engine-native-abi-spec-2026-11-01.md:14-66`、`docs/design/actor-engine-native-abi-spec-clarifications-2026-11-03.md:17-23`、`docs/design/actor-rustify-python-line-handoff-2026-11-07.md:54-87`、`src/mobe/core/engine/port/engine.py:37-55`、`crates/mobe-py/src/lib.rs:27-52`。

PC 保留 Go Tailcat sidecar，移动包内嵌最小 Go 客户端库，由 Rust 管理启停与句柄。锁定版用 `wgengine.NewUserspaceEngine` 与 gVisor `netstack` 承载 App 自身流量，无需 iOS Network Extension。DERP、打洞和成员控制面归网络引擎，OrgFS → Zenoh → Tailcat 的依赖方向不变。见 `sidecar/mobe-tailcat/internal/engine/clients.go` 与 `contract/sidecar-tailcat/README.md`。

前期 G0 隔离短探针在 `darwin/arm64` 以 C 宿主完成回环 DERP 下的 WireGuard TCP echo，未获准 peer 被拒。前期 G0 的 iOS 托管 arm64 模拟器已实际装载 App 和 Go 库，完成握手、双端公钥校验、双向流、TCP half-close/EOF 与客户端关闭；停 relay 的未建连负对照通过，iPhone 真机未测。前期 G0 的 Android 以 NDK `c-shared` 构建的已签名 `arm64-v8a` APK 已在 macOS HVF 原生 `arm64-v8a` Android 34 模拟器以普通 App UID、SELinux Enforcing 实际装载并通过同类验证，Android 真机未测。强制 DERP 的 receive 从 11 增至 29、send 从 7 增至 25；停 relay 后 Ping 失败且成功会话数保持 1。上述前期 G0 回环探针仅证明装载与握手可行性，不构成 WP5 当前源冻结的正式验收证据，也不代表 LAN 或公网全场景验收；WP5 各端正式结论均以绑定当前源冻结 SHA-256 的实测为准。

移动 `Open` 比较引介固定的目标公钥、派生每服务端客户端私钥，并在实时 `Ping` 后返回该固定公钥；`Ping` 本身不是对端身份认证。身份认证由 `DialTCPPort` 使用该固定公钥完成 WireGuard 隧道握手来建立。错误引介在无 relay 流量时本地返回 key mismatch；引介正确但派生客户端未获准入则是 relay 交互后的超时拒绝，两种证据不得混用。

Android stock 路径的 `NETLINK_ROUTE` 被拒，出现 `netlinkrib: permission denied`。WP5 使用公开的 `netmon.RegisterInterfaceGetter` 适配：普通 App UID 通过 Java `NetworkInterface` 获取进程可读的接口快照，经 JNI 和 C ABI 同步复制为顶层 JSON 数组；只需要 `ACCESS_NETWORK_STATE` 级权限，不改路由、不提权，也不查询固定公网地址来猜测接口。Go 视图始终先返回合成 `lo`（`127.0.0.1/8`、`::1/128`、`UP|LOOPBACK`），再追加实际可用的 IPv4/IPv6 LAN 地址。未注入快照时明确降级为 loopback-only，不能把它表述成真实 LAN 发现。LAN 无默认路由、IPv6-only 与无 LAN 分别留真实平台证据；不可构造的拓扑记 **BLOCKED**，解析器 fixture 不代替平台验收。测试宿主早期的 `tailcat.Server.Close` 卡住由 KP-260 / #345 独立修复，服务端 `CLOSED` 日志仍不证明移动客户端关闭。

### 4.2 A · 后续安全加固的 mobe-identity-protocol

纯 Rust 库接收协议数据、单调时钟、网络、浏览器和签名端口。抽取 discovery 与 issuer/同源端点校验、设备授权、pending/slow_down、取消、超时、UserInfo 和稳定 uid。UC06 共用规范序列化（UTF-16 键排序、安全整数、长度限制）、签名域分隔、严格 base64、Ed25519 验签、keyId 和合并规则。密码算法用成熟实现。PC daemon 经 `mobe-py` 新增版本化薄绑定消费同一实现，手机直接链接。现有协议入口见 `src/mobe/core/domain/cells/kinds/user/onboarding/credentials/oidc.py:155-220,275-325,332-391`、`src/mobe/core/app/login/oidc.py:152-193,213-231,402-455`，设备向量见 `tests/daemon/cells/user/devices/test_device_registry.py:26-73`。

跨语言加固包实施时，桌面继续由 daemon 完成 home 登录，手机才独立执行设备码流程并验证稳定账号。按两端和 Python binding 的字节级正负向量、错 issuer/钥、同代冲突、撤销、重启及 FFI/日志保密验收。既有 PC 凭据留在 PC。见 `contract/identity/user-key.md:3-8,53-65`。

### 4.3 B · mobe-client

两个 Tauri 目标使用同一请求核。窄桥只接受已确认目标的连接、会话描述读取、已准入请求和断开。描述符包含方法/结果版本、catalog digest、可调用集、verifiedWrites、generation 和确认上下文。目录从 Daemon Request 契约生成或校验，再与目标 PC 当前授权取交集。缺目录即拒绝。现有 `createBackendConnection` 可接收仅带 `invoke` 的 transport，也有省略 methods 的兼容路径；原生组合根须显式收紧。见 `gui/src/app/backend/connection.ts:12-32,54-97`。

**远端版本偏斜。** 应用商店延迟发版或目标 PC 延迟升级时，每次建连和重连都按双方当前描述符协商：

| 握手结果 | 客户端行为 | 目标 daemon 准入 |
|---|---|---|
| `interfaceVersion` 主版本不兼容 | 拒绝建立远端会话。可判别的握手错误携带客户端与 daemon 双方协议版本，界面指出应升级手机 App 还是目标 PC daemon。 | 握手即返回版本不兼容错误，不签发会话，不分派业务请求。 |
| 主版本兼容，`catalogDigest` 或单方法修订不同 | 在授权范围内按兼容投影读状态、对话列表和历史游标，未知扩展态显示为只读“未知”。逐方法比对名称、请求修订和回执修订，仅启用三者精确匹配且获准的写动作。失配动作不可用，顶部给出非阻断升级提示，可继续浏览。 | 在效果提交前按当前方法名及请求、回执契约修订复核。缺失、未知或过期的写修订均拒绝且无业务效果；目录摘要差异不影响已验证匹配的方法。 |

- **PC 本机。** 现壳用 `ui` 作为 frontendDist，监督 `mobe gui --no-open --json --port 0 --stdin-stop` 并导航至 launch URL。目标是内置 `gui/dist`，仅可信本地页面可调用受限 IPC adapter。保留 OS 私有端点、bootstrap、同进程换绑、会话代次、确认、读写范围与失败恢复。浏览器和原生运行同一领域旅程，分别验证同源/CSRF/一次性 grant 和窄桥/可信来源/代次。手机首条读写、查回执与撤销旅程通过后，且本机等价门通过，方可退出桌面壳专用的 Python GUI 中转。外部浏览器及其开发工具隔离继续使用原 host，关窗后 daemon 继续运行。见 `clients/native/src-tauri/tauri.conf.json:6-10`、`clients/native/launcher/src/child.rs:51`、`clients/native/src-tauri/src/main.rs:176-195`、`contract/gui-session/README.md:39-68,98-135`。
- **手机远端。** v1 由原生侧从系统安全存储取得对应 PC 的 Bearer，通过已引介的 Tailcat 对端建立受限会话。回前台或冷启动时核对目标和绑定，旧连接失效即重建；页面复用 `invoke`，不接触 Bearer、任意 URL、socket、文件或 shell。
- **写入恢复。** 发前持久写 `(issuer/uid, targetPc, method, operationKey, resource, state)` 和原授权上下文，不存 token。业务键跨会话有效，临时 generation 在重连时更新。存键失败则停止发送；发送一次后丢应答即记未知。回原 PC 重新准入，核对查询目标与回执，方可结清。查询未知、过期或方法没有查询契约，继续显示未知。群聊 post 不能套用单聊 lookup，客户端不能生成业务回执。
- **读取恢复。** daemon 提供按授权资源限定的快照和有界增量。用最近已应用的 `afterCursor` 续读（`conversations.history` 传 `mode=after` 和 `cursor`），按稳定记录 ID 去重，合并成功后推进游标并更新应用内通知与未读。游标过期或冷启动无可展示快照时重取；撤销清理受保护视图。见 `gui/src/features/chat-channels/impl/history-progress.ts`。

### 4.4 C · 目标 daemon 的移动准入与后续隔离

v1 由 daemon 内置接入层直接承接本机 Go sidecar 的移动流。配对申请与业务调用分开。用户在已登录 PC 确认后，daemon 将 Bearer 绑定到该 owner、目标 host 和手机安装；过期、已消费的配对码失效。按服务端固定白名单分派，检查资源归属（含附件、回执）、输入大小、并发与超时，在效果提交前复核绑定。未知方法、请求体自报 principal 或 operator、越权访问均拒绝。禁止终端输入、凭据管理和任意宿主文件命令。

PC 可单独撤销绑定。撤销或换绑时结束旧流、拒绝后续请求和未提交的确认，已提交的效果及回执仍归原 daemon。后续安全加固包单独验证双向多钥挑战、跨端 Rust/Python OIDC/UC06 核、OS 隔离的 `mobe-remote-edge` 网关进程与独立受限 IPC 端点；这些交付均不阻塞 v1 实施和上线。

组织权限证明须定义信任根、作用域、资源、时效和代次。现有部分 OrgFS/grant 文档没有可离线验证的签名，不能把 UC06 公钥直接用于证实这些数据。证据缺失时收回相应能力；最终授权由节点基于最新名册决定。见 `docs/design/org-cell-phase-one-2026-12-04.md:5-11,24-28`、`contract/service-grants/README.md:119-141`。

### 4.5 迁移成本与中期边界

| 当前范围 | 依赖与取舍 | 启动下一步的条件 |
|---|---|---|
| 外部平台与 Harness | `lark-oapi`、`typesafe-sdk`、可选钉钉、Matrix/vodozemac、WeCom 和现有 MCP SDK 继续由 PC adapter/worker 使用。 | 有双端需求且协议调用可取消、可重建时，才抽对应 OpenAPI 片段。长连接和第三方进程生命周期留在节点。 |
| 内部机制 | `cryptography` 对应的签名协议在后续身份加固包抽取。Zenoh、pycrdt、jsonschema、pycasbin、filelock、Windows 条件 pywin32 和标准库 SQLite 保持各自权威。 | 安全目录、原子写、锁和 IPC 先证 Unix 私有权限与 Windows ACL、链接防护、崩溃释放等价。OrgFS 向量编解码、有限 SQLite 操作、Rust Zenoh 或 engine 热点须有第二消费者或测得瓶颈，并证明单 writer、CRDT 字节互通、崩溃/回放语义。 |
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

WP5 短探针 G0 已在 iOS 和 Android 模拟器上通过，WP5 放行；可按既定安排开展 WP3、WP4，与 WP5 合流交付第一纵切。只有 owner 明确指定，WP3、WP4 才可与探针并行。若 G0 失败，将失败证据报给 owner，由 owner 重新裁决是否采用此前调研的云端业务转发路线；未经裁决不得切换。G0 只验证移动 App 装载、握手与客户端干净关闭，不能代替产品闭环或真机验收。

第一纵切可独立于组织、云服务和后续安全加固包验收。实施前先对齐目标绑定、固定方法和授权资源、游标、写键及回执语义；涉及方法契约的实施包同步 MethodSpec、OpenAPI、生成客户端和 mock。

- [ ] **WP3 · PC 移动接入（待指派）。** PC 本机启用与扫码确认、逐安装 Bearer 签发和撤销、sidecar 接入与 daemon 白名单分派。交付历史/授权附件读取、发送和原 PC 回执查询及越权拒绝。
- [ ] **WP4 · 客户端（待指派）。** `mobe-client-core` 接共享 GUI 和原生安全存储，按目标持久化草稿、游标及待查键。交付前台读写、切机、重启和丢应答查回执。
- [ ] **WP5 · 移动传输（实施中）。** 在两端打包 Go 库，接前台按需连接、失效重建、DERP 及关闭，实测包体、切网和功耗。按 §4.1 实施 Android 公开接口适配；另验证已建立连接断网或停 relay 后移动 `Client.Close()` 有界返回且不留相关 goroutine。G0 的停 relay 负对照在建连前执行，未覆盖此关闭场景。
- [ ] **WP1 / WP2 · 后续身份与组织加固。** `user-cell` 线负责 A、双向挑战及设备撤销向量，`org-cell` 线负责席位与 grant 投影。PC 接入线另验 OS 隔离的网关与受限 IPC。组织能力只在相应授权齐备后开放。
- [ ] **WP6 · 二期推送桥（待指派）。** 实施 §1 单节点部署，接 APNs/FCM、地址轮换和冷暖点击。独立验收载荷 `<1KB`、关闭锁屏预览、重复/丢失/拒权、点开回原 PC 取正文与附件。桥停机时 v1 前台读写照常。

### 验收门与证据

每个门记录平台、固定提交、目标、步骤、服务端回执或拒绝和最终状态。静态文档核查不足以勾选运行时门。

- [x] **G0 · 移动端 Tailcat 装载与握手探针（WP5 先行门）。** 对回环或局域网（LAN）DERP 分别运行以下探针，两项实测均通过。
  - iOS 模拟器或真机 App 实际装载 Tailcat 库，完成握手并干净关闭。
  - Android 以 NDK `c-shared` 链接 Tailcat 库，在模拟器或真机运行 APK，实际装载该库，完成握手并干净关闭。
- [ ] **G1 · v1 前台扫码与读写（LAN 第一纵切）。** iOS、Android App 各自在前台用 Tailcat 配对已登录 PC A，验证 PC 确认、Bearer 安全存储、读取状态/历史/授权附件、发送一次。故意丢提交后应答，回 A 用原 `operationKey`（发送时的 `idempotencyKey`）经 `message.send.key_lookup` 取得唯一回执，服务端只有一笔效果。对照过期/重用码、未确认、撤销后旧流及越权方法/附件均拒绝。
  - 已建立连接断网或停 relay 后，双端移动 `Client.Close()` 有界返回且不留相关 goroutine；分别记录实测结果。
- [ ] **G2 · 切机、冻结与恢复。** A 发出后切 B，A 的迟到应答不串视图；回 A 以原键查证。让手机锁屏冻结时 PC 新增记录，期间无系统通知，手动打开 App 后重新连接、按游标补齐、更新应用内通知与未读；再验冷启动、PC 重启/换绑及撤销与提交竞争。
  - 分别让 App、daemon 落后一版。`interfaceVersion` 主版本不兼容时，两种方向均拒绝建连；核对错误携带双方版本、界面提示升级落后端。
  - 主版本兼容时分别制造目录摘要差异、请求修订差异和回执修订差异。核对获准的状态、对话列表、历史游标可读，未知扩展态显示为只读未知，升级提示不阻断浏览。以精确匹配的授权写成功为对照；失配写在界面不可用，直接提交过期或未知修订也被 daemon 拒绝，业务状态保持原值。
- [ ] **G3 · v1 异地实机。** iOS、Android 分别验证异地 Wi-Fi/蜂窝切换、强制 DERP 的路径证据、冻结后前台重连、PC 离线和撤销，记录时延与耗电。双端逐项给出 PASS / FAIL / BLOCKED。

桌面中转退出仍须独立证明 §4.3 本机等价：安装包和 wheel、bootstrap/换绑、发送与回执、关窗后继续执行，浏览器跨源与非内置页面调用被拒。二期 WP6 单独验真实 provider 投递与点击；身份、网关和 IPC 加固各按 §4.2、§4.4 验收。

**前期 G0 短探针证据（历史先行门，非 WP5 当前冻结结论）。** 前期 G0 短探针双端移动客户端 **PASS**：iOS GitHub 托管 arm64 模拟器历史 run `47675904120` 实测 App 装载、双方公钥、握手、双向流、half-close/EOF、客户端关闭及停 relay 负对照（iPhone 真机未测）；Android 在 macOS HVF 原生 `arm64-v8a` Android 34 模拟器以普通 UID、SELinux Enforcing 运行已签名 APK，完成 §4.1 所述正负对照（Android 真机未测）。早先的 Android ARM64 启动阻塞已由该轮 G0 复验解除；Android 测试宿主服务端进程退出失败另由 KP-260 独立修复，未宣称由探针修复。以上均为前期 G0 短探针结论，**不作为 WP5 当前源冻结的各端正式验收证据**；WP5 host、Rust、Android 与 iOS 各端正式结论一律以绑定当前源冻结与产物 SHA-256 的独立实测为准。G1–G3 产品闭环、桌面等价、实际功耗及二期推送均为 **UNKNOWN**。

**WP5 实施证据与边界。** 每轮 host、Rust、Android 与 iOS 结果必须绑定该轮源冻结和产物 SHA-256；源字节变化后不得沿用旧轮 PASS。真实 ABI 提供 `MobeTailcatDiagnosticPing` 与 `MobeTailcatDiagnosticRecord`：移动 runner 在 App 进程内依次记录 `open`、`dial`、`close_before`、`close_after` 四阶段 JSONL，包含 registry client/stream 计数与移除所有调用参数值后的 Go 栈；保留 goroutine ID/状态、函数名和源码位置。受支持 Unix 平台使用 no-follow 打开、基于描述符的常规文件检查与 `0600` 权限，其他平台显式返回不支持。Close 验收须有 pending Read 的栈内证据和 `open ∪ close_before` 引擎 goroutine 正向对照，再比较 Close 后同 ID 引擎是否消失，并以 Dial-only 负对照证明检查器会失败；父 Go 进程或宿主线程日志不能替代移动进程观测。`/proc/<pid>/stat` 与 meminfo 仅为点采样，不证明持续负载、功耗或所有资源零泄漏。真实 LAN-without-default-route、IPv6-only 和无 LAN 拓扑在相应平台不可构造时记 **BLOCKED**，解析器测试不代替这些平台结论。真机、蜂窝切换、G1/G3 与功耗仍须独立实测。

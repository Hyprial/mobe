# sidecar-tailcat — 协议 v8 契约样例

`mobe-tailcat` 边车的 stdio JSON 协议 v8 的 golden 样例。子命令与 key 文件格式见
[tailnet-cutover-architecture-2026-10-03.md §3.1–§3.2](../../docs/design/tailnet-cutover-architecture-2026-10-03.md)，
forward 基线见同文档 [§3.3](../../docs/design/tailnet-cutover-architecture-2026-10-03.md)，
service-connect-v1 扩展以 [service-connect baseline-C contract](../service-connect/README.md)
及其 `fixtures.json` 为准。

## 组织名册的本机操作

可选能力 [`org-read-local-v1`](org-read-local-v1.md) 在本机读取名册证据、密封请求与回复、解封对端数据。远端控制连接拒绝这三个操作。默认读取仍用 [`dm-roster`](dm-roster.md)，旧命令和旧回复均不增加字段。

daemon 可只读 `<membershipStore>` 中每个网络的 `revision` 和状态为 `tombstone` 的设备。只在边车尚未答复或读取失败时用于设备移除核对，不得用来准入设备；边车的答复始终优先。文件格式不变，仍只由边车写入。

## 签名名单

可选能力 [`signed-roster-v1`](signed-roster-v1.md) 保存所有者签名的设备名单，在两台设备之间传递它，并当场证明连接公钥。`golden/signed-roster.jsonl` 和 `golden/invalid-signed-roster.jsonl` 是它的正例和负例。

## 根组织授权设备

daemon 通过仅限本地 stdio 的 `authority-set {tailnetId, deviceIds}` 投影根组织 ACL 的授权设备列表。
成功返回同一网络和排序后的 ID。空集返回 `LAST_AUTHORITY_REFUSED`，重复 ID 被拒，目标须是
当前 active 且有有效地址的设备。远端不能使用此操作。旧表缺列表时沿用原单个 pin。

`membership-status` 的 `authorityDeviceIds` 列出设备，`authorityDeviceId` 仍表示本机选用的
单个路由。授权设备选自己并免租，撤下本机后必须重新取得租约。移除授权设备前先在组织中撤权。
普通成员按本机已知集合依次尝试获取名册，共用一次请求预算，从请求发起时间计算最多 300 秒。
验证响应所绑定的网络、设备和公钥，保留名册修订及身份检查。邀请仍绑定具体签发设备。
每台设备每 60 秒向管理设备取一次成员表，所以移除一台设备后，连得上管理设备的其他设备最长约一分钟得知。0.5.6.2 也一样。

复归授权方缺少新授权设备的成员记录时，本次 `authority-set` 仍返回 `DEVICE_NOT_FOUND`。
边车在已有刷新循环中向同一根网络仍受信的在线授权方发送 `roster-fetch`。各授权方用
`member-announce` 通告自身针对不同服务器派生的公钥。候选记录必须活动、地址有效且包含对本机的绑定。
下一次本地投影仍要求同一集合时，才补入所缺记录，生成反向绑定并一起提交。不得仅凭远端名册增加授权、
覆盖已有记录或给普通成员续租。

## 一次性组织邀请

`invite-create` 接受 `operationId`、`tailnetId`、目标目录 `spaceId` 和 `expiresAtMs`。返回的 v3 邀请最多有效一小时。子组织使用根组织的 `tailnetId` 和自己的 `spaceId`。签发时只在 authority 的 membership store 中登记邀请。

审批设备时，组织核验签发方的 JWT，将 `boundOwner`、`boundSubject` 和 `boundClientPublic` 一起下推。无限制链接省略这三个字段。`operationId` 是稳定的 `generation`。签发结果持久化后才能交付。

本地 stdio 使用 v8，握手声明 `tailnet-control-v2`。对端控制帧使用 v2。固定 authority 读取自己的存储，通过同一条已认证连接回复 `invite-challenge`，其中包含 `proofKey`、`spaceId`、`generation` 和新鲜的 `nonce`。加入端在同一连接回复 `invite-proof`，关联原 `requestId`，携带 `mac`。两项二进制值均为 32 字节，使用无填充的规范 base64url。设备绑定模式为 `device`，要求认证 `peer` 等于受批的派生公钥。一次性链接模式为 `master`。见[证明及向量](../tailcat-admission/redeem-proof.md)。

验证后在锁内复核同一决定，一次提交消费、设备绑定、必要的名册变更和操作收据。原设备以同一操作重试时需重新证明，成功后读取原收据并单独刷新名册。其他设备和更换操作标识的重复消费均遭拒绝。旧控制帧返回 `PEER_UPGRADE_REQUIRED`。边车不再请求组织层决定是否兑换。

本机 authority 支持两个下行操作，均使用 `membership-result`。`invite-decisions` 接受 `tailnetId` 和可选的排他游标 `after`，按邀请标识升序返回至多 64 个 `decisions` 和 `next`，空串表示末页。每行含网络、目标空间、邀请、代次和状态（`issued`、`redeemed`、`withdrawn`），设备审批另含 `boundSubject`。消费后保留 `owner`、`deviceId`、`peer`、`masterPublic`、`serverPublic`。未消费时这五项为空串。列表不含邀请令牌、挑战或收据内容。

`invite-withdraw` 接受 `operationId`、`tailnetId`、`inviteId` 和 `generation`，返回 `withdrawn`、`consumed` 及原决定标识和消费信息。先撤回则拒绝兑换，先兑换则保留消费身份供组织层对账。组织维护任务核对当前名册，按代次写入目录和 ACL 或撤销对应授权。升级前请阅读 [v8 指南](../../docs/guides/migration-sidecar-protocol-v8.md)。

权威端本机 stdio 的 `invite-create.params.existingMember` 为可选布尔字段。省略等同于 `false`，沿用普通准入；`true` 要求同时提供有效的 `boundOwner`、`boundSubject` 和 `boundClientPublic`。权威核验签发方证明和设备公钥，将已验证的账号绑定到当前目录和 ACL 席位（隐式 owner 席位绑定到已提交的权威身份），再签发邀请。兑换只添加设备，保留原席位和角色。同一 `operationId` 重放时切换模式返回 `OPERATION_CONFLICT`；字段类型无效或绑定不完整返回 `BAD_REQUEST`。启用调用端前需要部署支持此字段的 sidecar。

未绑定的普通邀请仍在同名设备活动或留下墓碑时返回 `MEMBER_CONFLICT`。新编号仅凭账号和设备均已核验的批准才能忽略同名墓碑。已核验的保留席位可暂时没有活动设备。原编号（包括墓碑）仍被拒绝，活动设备的公钥仍查重。子组织兑换仍要求该设备已是根网活动成员并通过已绑定的 peer 验证，同一设备不能重复获得同一子组织的授权。

权威在撤销账号最后一台活动根网设备的同一次提交中，撤回该账号尚未消费的已绑定批准。仍有其他活动设备时，已有批准继续有效。正确绑定的未消费批准被撤回后，兑换返回 `INVITE_WITHDRAWN`，需要新邀请。重开存储保留已记录的批准状态，移除后新签发的批准按正常有效期处理。对于升级前已移除的账号，升级前签发的邀请和单设备绑定批准沿用原有效期，最长一小时。启用这项行为只需升级权威 sidecar，原存储与对端协议格式兼容。

邀请链接按用户名关闭，登录服务禁止修改已有用户名。

移除席位前，权威按邀请 ID 和代次撤回该席位签发的设备邀请。若兑换先完成，权威处理回执中记录的设备授权后才完成移除。子组织撤回保留独立根网成员资格。撤回未能确认时席位保持原样。sidecar 超时返回 `MEMBERSHIP_SIDECAR_TIMEOUT`，可用同一移除确认重试。

未消费的邀请到期后，读取结果为 `expired`，存储不变，消费身份必须为空。

## 地址变化通知（默认关闭）

本节的行为和[签名名单](signed-roster-v1.md)用同一个开关：`up` 可带 `signedRoster: true`，省略等于 `false`。它由 daemon 决定，不是用户设置，不进入命令、界面或用户文档。没有打开时，拨号次序和拒绝结果都与没有本节时相同。邀请和加入在打开后也不变：邀请仍写记录的地址，加入时仍要求地址与记录的相同。

设备的身份是成员表里的设备编号和两把公钥。地址只说明怎样连上它。有多台管理设备时，换过地址的那台记录的是自己原来的地址，其他设备的成员表里已是新地址。所以打开后，核对名单来自哪台管理设备时不看地址，所有者、设备编号、两把公钥和控制端口仍须全部相同。记录的管理设备地址不改。

边车启动时把本机地址与上次启动时的比较，有任何不同（包括变回成员表里记录的地址）就通知所有在用的成员。新地址和编号先存盘再通知。文件暂时读不了或写不进时保留原文件，不通知也不接受通知，每秒从重新读取开始再试；只有内容损坏时才从空的开始。未得到确认的通知在重启后继续发送。管理设备等自己那一行更新后再通知。通知走控制连接，版本为 3：

| 方向 | 帧 | 内容 |
|---|---|---|
| 换了地址的设备 | `op: address-notice` | `tailnetId`、`deviceId`、`address`、`number` |
| 收到通知的设备 | `event: address-challenge` | `nonce`，32 字节 |
| 换了地址的设备 | `op: address-proof` | `answer`，按[连接证明](../fixtures/connection-proof/examples.json)计算，32 字节 |
| 收到通知的设备 | `event: address-saved` 或 `event: error` | 无；拒绝一律为 `MEMBER_CONFLICT` |

`number` 由换了地址的设备编排，每次变化都变大。收到通知的设备只在下列各项都成立时保存地址，否则原来保存的内容不变：证明与本机成员表里该设备在用的一行相符；地址里的服务器公钥就是那一行的公钥；`number` 大于已保存的编号；按新地址能连上该设备。编号和地址都与已保存的相同时直接确认。网络租期已过不影响通知。

学到的地址存在成员表旁的 `<membershipStore>.addresses`，成员表格式不变，旧版本仍能读取。启动时丢掉不再在用的设备，以及地址里的服务器公钥与设备不符的条目。拨号时先试学到的地址，再试记录的地址，上次连通的在前，两次共用调用方的时限。

## HTTP proxy underlay (0.5.5.4)

At launch the daemon resolves `MOBE_PROXY` for the selected home. The sidecar
receives an immutable snapshot of `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`
in both cases. Direct mode omits the scheme variables. Tailcat checks that
the route and scheme values agree. An unavailable policy or inconsistent
snapshot fails the launch within the existing restart budget.

On managed launches a bare exclusion matches just that host and a leading
dot matches subdomains. Loopback and localhost names stay direct. Saving a
setting leaves the running sidecar and its streams alone. The next launch
reads the updated setting.

Offline maintenance uses its own proxy environment without the daemon
marker. Standalone launches retain uppercase precedence and HTTPS falls back
to HTTP when unset. The daemon still excludes `ALL_PROXY`, `all_proxy` and
ambient `TS_*` from the child. Proxy addresses and credentials stay out of logs.

DERP map HTTPS and DERP TCP use this policy. DERP CONNECT targets use the map's
hostname, never its IPv4/IPv6 hint; the port defaults to 443. NO_PROXY applies
before proxy selection. A proxy rejection does not fall back to direct TCP.
STUN is optional: unavailable UDP does not invalidate a working DERP route.
Invite redemption and registration use encrypted Tailcat streams over this
underlay, not a separate HTTP registration endpoint.

Diagnostic observations never cancel a control dial. Single-node and optional
netcheck failures are non-terminal while another path can work. Embedded regions
are tried deterministically, closing the preceding transport before reusing the
same derived client key; registration success pins that transport for its lifetime.
An engine-local healthy-region hint survives final lease release, not the
transport. The key combines authority server public key and canonical DERP-map
digest. The hint expires after ten minutes, is never persisted, and is bounded
to 128 entries. A new client tries the hint first, then the remaining regions in
sorted order. Ping or TCP dial failure clears the matching hint; engine startup
resets the cache and prevents an old generation from repopulating it.
Initial regional handshakes share the remaining thirty-second startup/caller
budget across untried regions, reserving up to ten seconds (one third of the
initial available budget) for healthy handshake/control work. The last region
retains the remaining context; the upstream ten-second Ping cap also applies.
Unused time is available to the next region when Ping returns early. Tailcat itself
retries meow delivery after send errors. On the checked-in unpatched
`tailscale.com` dependency there is no typed exhaustion notification: a rejected
or hanging region consumes its whole share before the next region is tried, so
three rejected regions cost about fifteen seconds per exchange. Each proxied node of a
multi-node region becomes a single-node candidate, so a hanging first proxied node
consumes only its own share and a healthy later node in the same region is still
reached. Direct nodes (no effective proxy, `NO_PROXY` honoured) keep the original
grouped candidate, so behaviour without a proxy is unchanged.
Faster per-node failure needs the candidate patch (see
[`patches/README.md`](../../sidecar/mobe-tailcat/patches/README.md) and KP-001 in
`docs/reference/known-problems.md`).
No new wire field represents any internal notification. No diagnostic drives cancellation.
Four-region fallback is the validated scope. Larger maps or a healthy cold start
slower than its remaining share can still exhaust the request.

The candidate patch additionally bounds each proxied DERP node TCP/proxy-TLS/CONNECT
attempt at the same 1500 ms as a direct node dial and adds the typed
region-exhaustion notification. **It is not activated** by the checked-in module;
the nofork checkout ships neither the bound nor the notification. The candidate
remains the input for the cloud-PC fork decision.

Observations cover only the current control dial on its authority-client
instance, including optional netcheck activity, not stale prior requests. After
actual control failure, missing node causes may be supplemented by singleton TLS
probes within the remaining exchange budget (at most four concurrently). These
probes do not register a DERP identity or control fallback. They are not proof of
the original dial's cause. Unattempted nodes are not fabricated as failures.
A longer exchange or queued request can still reach `MEMBERSHIP_SIDECAR_TIMEOUT`;
its data follows the locally attributed `operation`/`leg`/`budgetSeconds` rule
below and is not evidence of a specific network cause.

## Membership transport diagnostic byte counts (0.5.5.3)

A correlated v8 membership `error` may carry a `data` diagnostic object.
The Python consumer validates the complete object before copying any of it
into IPC error data. Required closed fields:

- `stage`: `control`, `derp`, or `sidecar`.
- `cause`: `proxy-rejected`, `connection-refused`, `dns-failed`, `tls-failed`,
  `deadline-exceeded`, `transport-failed`, or `response-timeout`.
- `proxy`: `configured` or `not-configured`; configuration is not proof of use.

Optional `attempts` contains objects with `node` (DNS/IP host plus TCP port),
`cause` from the same vocabulary, and optional `source:"diagnostic-probe"`.
IPv6 hosts are bracketed. URLs, credentials and arbitrary prose are not valid
node values. Only these keys and the optional `bytesReceived` key are allowed.

`bytesReceived` is an integer count of bytes read before an incomplete control
response fails, never the bytes themselves. Go emits it with `stage:"control"`
and `cause:"deadline-exceeded"` or `"transport-failed"`; the Python consumer
requires that context whenever the key is present. Zero is meaningful;
absence means the producer did not supply a count. The accepted range is
**0 through 1,048,577 inclusive**: the 1 MiB control frame limit plus one
bounded overflow-detection byte, matching Go's `Detail.Valid` and bounded
control-frame reader. Negative values, larger values, booleans, strings,
floats, null and other non-integers invalidate the entire diagnostic object.
The Python consumer discards invalid diagnostics without changing the error
code or copying remote message text.

Valid counts survive wire → org error → IPC error `data` for
`AUTHORITY_UNREACHABLE` and `MEMBERSHIP_SIDECAR_TIMEOUT`. The latter also includes
locally attributed `operation`, `leg`, and `budgetSeconds`; these cannot be
supplied or overwritten by the remote diagnostic. A locally expired wire wait
has no observed byte count and does not fabricate one. No response payload,
invite credential, proxy URL or remote prose is included in the diagnostic.

## 布局

- `golden/commands.jsonl`：合法命令（daemon → 边车，每行一个 JSON 对象，`{"v":8,"op":…}`）。
- `golden/events.jsonl`：合法事件（边车 → daemon，`{"v":8,"event":…}`）。
- `golden/invalid-commands.jsonl` 收录必须被解析器拒绝（`BAD_REQUEST`）的命令行。
  在仓库根目录运行 `uv run python -I scripts/verify/generate_tailcat_invalid_commands.py` 核对内容，
  `dm-roster` 缺少 `spaceId` 的负例从 `golden/commands.jsonl` 的名册请求生成。修改正例或生成器后加 `--write` 重新生成。

## PROXY v2 target admission (2026-10-30)

For `expose` with `proxyProtocol: "v2"`, the sidecar requires a `unix:` target
with a clean absolute path. Its immediate parent must exist, must not be a
symlink, must have mode 0700, and must belong to the current user. The stdio
parser and service-host configuration validator enforce the same check.
TCP loopback targets remain valid only with an empty `proxyProtocol`.
Non-v2 target validation is unchanged. Rejected stdio commands return
`BAD_REQUEST`; Windows named-pipe support is a separate work item.

The positive Unix golden target `/run/mobe/app.sock` is a fixture path:
the Go golden runner replaces it with a socket path inside a test-owned 0700
directory before parsing. Invalid TCP v2 golden commands need no filesystem
fixture. Tests for mode, owner, symlink, and missing-directory rejection use
isolated directories in both validator packages.

This is an admission-time check. It does not pin directory descriptors or
prevent a later filesystem replacement between validation and backend dialing.

## 校验

`sidecar/mobe-tailcat/internal/contracttest` 的 Go 测试逐行校验 golden：
正例行必须被 `proto.ParseCommand` / `proto.ParseEvent` 接受，`invalid-` 前缀文件的
每一行必须被拒绝。改动协议字段语义时须同步本目录并在 PR 正文说明 `Contract-Impact`。

## v5：按目标服务端派生客户端身份

v5（2026-10-21）增加 `client-key-derivation-v1` capability、
`derive-client-key` 命令与 `client-key-derived` 事件。命令只接收目标
`serverPublic`；边车读取现有 master `ClientPrivate`，按
`HKDF-SHA256(master, salt=empty,
info="mobe-tailcat/client-per-server/v1\\x00" || serverPublic.raw)` 派生 X25519 私钥，仅返回其
`nodekey:` 公钥。私钥不落盘、不进入事件。每个 Tailcat client 仍绑定一个服务端地址，
但 pool 以地址内的 server public key（也是派生输入）为键；同 master、同 server 的结果
跨重启稳定，不同 server 的结果不同。相同 server public key 的地址或 PSK 变化触发单
代际交接：先同步关闭旧 client，再把全部存活 mesh/service lease 迁到新 client，之后才
允许新地址拨号；同一派生 key 不得有两条同时在线的 DERP client 连接。单次 stream 或
remote-port dial 失败不触发换代。

组织目录发布 `clientPublicByServer` 映射；服务端只准入以自身 `serverPublic` 为键的值。
任何映射值等于 master `clientPublic`、映射值之间重复、其他服务端的派生 key 或缺少映射
的旧记录均不得进入 allow 集。
v4 与 v5 是 fail-closed flag-day 边界：v5 daemon 不接受 v4 sidecar。

## v4：expose 按服务准入（admission）

v4（2026-10-08，orgfs requester-authentication 设计 §3.3）在 `expose` 命令上新增可选
`admission` 字段：`"allow"`（默认，仅放行 allow 集内的 key）或 `"any"`（放行任意已认证
key，用于加入端点）。`exposed` 事件总是回显 `admission`。封闭线格式下该字段为新增，
故协议版本由 3 升为 4：`v` 不为 4 的命令一律拒绝（见 invalid golden）。配套语义变化：
节点级握手放行所有 key，allow 集改在每条入站连接上执行（zenoh 入站与 allow 策略的
exposure）；撤销 key 只关闭该 key 的受限连接，any 服务上的连接保留。

## 秘密纪律提醒

`map-peer` 的 `address`（Tailcat 地址，内含 PSK）只经 stdin 传入，绝不出现在事件、
日志或 argv 中；`up` 的地址只写入 `addressFile`（0600）。golden 中的 `address`、
`nodekey:` 均为占位符，不是真实密钥。

## forwarding-request-id-v1

新边车在 `hello.capabilities` 宣告 `forwarding-request-id-v1`。daemon 随后为
`status`、peer、allow 与 exposure 操作发送唯一 `requestId`，成功事件和 `error`
回显同一 ID。未宣告该 capability 的兼容边车继续使用无 ID 形状；daemon 将无 ID
错误只归给当前串行 forwarding 操作，绝不归给并发 service 请求。
无编号的 `membership-changed` 与 `readiness` 只报告状态变化，等待操作回执时忽略这两类通知。
兼容边车的操作若超时，原等待者继续接收这次答复。下个操作在自身时限内先丢弃迟到的
原答复，才能发出新请求。若仍未收到或收到不相符的事件，控制连接已无法可靠配对，
由监督器恢复该实例。带请求编号的操作仍按编号独立匹配。

## derp-map-v1

新边车在 `hello.capabilities` 宣告 `derp-map-v1`。`up` 可带 `derpMapURL`
（必须是 HTTPS）和 `derpMapCacheDir`（绝对路径）；两者都设置时，Tailcat 以
region auto 从该 map 选路，并把最后一次成功 map 缓存在 sidecar 状态目录
（owner-only 0600/0700）。map 暂时不可用时使用缓存；没有缓存则 `up` 失败并
在 status 中可见。取 relay 清单（配置的或默认的）受 8 秒总时限约束，早于 daemon
等 Running 的 10 秒。因连不上、域名解析失败、超时或服务器暂时不可用（HTTP 408、429、
500、502、503、504）而取不到时，`up` 的 `error` 事件用 `RELAY_MAP_UNREACHABLE`：daemon
不计入重启次数，间隔从 5 秒加倍到 60 秒一直重试，`forwarding.state` 为
`waiting-network`。服务器证书不通过（过期、未生效、签发方不认识、主机名不符），或 https
请求得到的不是 TLS 应答时，用 `RELAY_MAP_UNTRUSTED`：重试方式相同，`forwarding.network`
由 `waiting` 改为 `untrusted`；上网登录页没通过、本机时间不准都会这样。这两种 `error`
事件都带 `relayMapHost`：清单服务器的主机名，不含端口、路径、查询串和凭据；它们的 `message`
也不含清单地址。daemon 收到 hello 后重新计 10 秒等 Running。地址写错、其他
HTTP 状态和清单内容不合格不用这两个码，仍是 `START_FAILED`。`status` 的 Running 事件带 `derpMapURL` 与
`derpMapSource`（`configured`/`override`/`default`）。这些字段可选：Running
事件不带 `derpMapURL` 时，daemon 按默认 map 处理。这不是旧版本兼容路径：旧版本
边车在上文 flag-day 边界被整体拒绝（daemon `forwarding/controller.py` 与
`internal/proto/message.go` 都只接受当前协议版本 v8）。
`mobe-tailcat-labrelay` 输出的 `{"v": 3, "derp": …}` 是它自己的 relay 配置信封，
版本号与边车协议无关。

## connection-telemetry-v1

新边车在 `hello.capabilities` 宣告 `connection-telemetry-v1`。`status` 的 Running
`state` 事件可附加 `connectionTelemetry`：每个 `map-peer` 固定槽位保留最近 16 条
连接关闭记录和累计错误类别计数。每个槽位报告 `dialAttempts`、`dialFailures`、
`dialFailureReasons`、`splicesEstablished`、`closedCount` 与 `closeReasons`；
`dialFailureReasons` 的键闭集固定为 `timeout/refused/neterr/other`。`lastDialAtMs`
记录最近拨号结果的 Unix 毫秒，`lastDialError` 只在有失败时报告最近类别。
兼容字段 `dialFailureCount` 等于 `dialFailures`。daemon 继续接受旧边车仅含
`dialFailureCount`/`lastDialError` 的形状。所有错误分类均不含原始错误文本、地址或密钥。
v4 槽位与记录包含权威 `slot`；关闭记录还包含 peer、
`mapPort`、双向字节数、时长、
`closeSide`，以及 peer→local (`errors.in`) 和 local→peer (`errors.out`) 的归一化
`io.Copy` 结果。错误闭集为 `eof/reset/timeout/canceled/other:<type>`；`other` 不包含
原始错误文本、地址或密钥。TCP 槽位的 `mapPort` 是槽位端口；Unix socket 槽位没有
数值端口，固定报告 `null`。daemon 兼容旧 telemetry 的纯数值 `mapPort` 身份；但
`mapPort:null` 只有与非空字符串 `slot` 同时出现才合法，其他类型与空 slot 都 fail closed。
它是有界状态快照，不产生逐包或逐连接日志。未宣告该 capability 的边车可省略该字段，
daemon 将其视为 telemetry 不可用，而非空历史：daemon status 的
`forwarding.connectionTelemetry` 固定为 `{"state":"unavailable","reason":"capability-absent"}`；
`slots: []` 仍表示“有 capability、历史为空”。doctor 的 zenoh check 始终输出
`metrics.connectionTelemetry`，没有 forwarding 段时输出
`{"state":"unavailable","reason":"forwarding-absent"}`。

## service-connect-v1

`hello.capabilities` 增加 `service-connect-v1`。扩展请求均带非空且唯一的 `requestId`：
`map-service`、`unmap-service`、`service-status`；响应使用同一 ID 的
`service-mapped`、`service-unmapped`、`service-status` 或非致命
`service-failed`。请求/响应字段集合严格闭合。

service listener 与 peer mapping 分属两个 namespace。`map-service` 的 Tailcat address
只存在于输入与内存；输出 observation 不含 address/server key。边车先解码 address 并核对
`serverPublic`，再绑定 literal `127.0.0.1`；`localPort=0` 由 OS 分配，固定端口必须在
1024..65535。listener ready 不代表上游健康：初始 path/dial 均为 unknown，只有新的本地
连接会更新 dial duration/state/error；没有权威 path 数据时保持 unknown/null。

Engine 按远端 server public key 对 mesh/service listener 共用引用计数 Tailcat client。
卸载一个 service 不得关闭同远端 peer 或其他 service；`down` 取消拨号并关闭 listener、
stream 与最终 transport lease。同 server 的 address/PSK 变化执行上述关闭旧 generation、
迁移 lease、再发布新 generation 的交接。该 pooling 不构成同 caller key 连接多个同
DERP server 的证明；那一能力必须通过独立、确定性的双 server 并发与撤销/恢复测试。

## n-a2-envelope-vectors（预留接入点，尚未落向量）

> 2026-11-14：Python 侧 N-A2 信封实现、下文所述消费测试与静态向量已随 mobile 配对适配一并删除
> （`docs/design/gui-single-launch-2026-11-14.md` 第 4 节）。本节保留为接入点的历史说明；当前没有消费方。

N-A2 请求信封的**正式跨语言一致性向量**将落于本目录
`golden/n-a2-envelope-vectors-*.json`（每文件形如
`{"schema": "mobe-n-a2-envelope-vectors/v1", "vectors": [...]}`，每个向量含
`derive`（role/peer/key_base64）、`request`（帧体去 auth）、`auth`（deviceId/ts/nonce）
与 `expected`（digest/mac_text/mac））。Python 侧消费测试
`tests/shell/gui/adapter/test_app_n_a2_seams.py` 会扫描本目录：向量文件到达即自动校验，
无需改代码；今天的静态同形向量在 `tests/fixtures/network/n_a2_envelope_vectors.json`
（以 fake sidecar 的确定性 derive 键与冻结规则生成）。key 均为占位/确定性测试值，
不含真实密钥。

## peer-slots-v1（协议 v4）

v4 引入固定槽位池（design-stable-zenoh-session-slots-2026-10-08 §4），
`hello.capabilities` 宣告 `peer-slots-v1`：

- 槽位 wire id 有两种形态：绝对 socket 路径（unix 传输，默认），或
  `tcp:<loopback-ip>:<port>`（tcp 传输——Windows 方案：zenoh 1.9.0 在 Windows 不编译
  unixsock-stream，见 notes/windows-unixsock-2026-10-08.md）。`tcp:127.0.0.1:0` 是
  grow spec：请求内核分配端口的新监听。
- `up` 可选 `slots`（wire id 列表；除可重复的 grow spec 外互不重复）：边车在 up 时即监听
  全部槽位，未绑定的槽位工作在 hold 模式——接受连接但不读，让拨号方的首个握手报文停在
  内核缓冲区；可选 `slotHoldMs`（默认 10000，对应 zenoh 的 open timeout）限定挂住时长，
  超时即丢弃，拨号方自行重拨。`slotHoldMs` 不带 `slots` 时拒绝。
- `map-peer` 必带 `slot`：把该槽位绑到 peer 的 Tailcat 地址，已挂住的连接与之后的新连接
  都转发过去；成功事件 `peer-mapped` 携带 `slot`（解析后的 wire id）。
  未在 up 声明的槽位按扩容契约懒绑定：unix 路径须落在某个已监听 unix 槽位的同一目录且
  符合 `slot-NN` 命名规则；tcp 只接受 grow spec（应答携带新分配的解析 id）。其余未知槽位
  拒绝（BAD_REQUEST）。同一 peer、同一地址、同一槽位重复调用幂等；换 peer 或换地址的
  改绑先关闭旧连接。不带 `slot` 的 `map-peer`（旧自分配 `127.0.0.1:0`、`localPort` 形状）
  曾作为 N1→N2 过渡短暂保留，随 `MOBE_ZENOH_SLOTS=0` 回滚阀一起退役：现在解析即拒绝
  （missing slot），`peer-mapped` 与 `state.peers` 均无 `localPort` 键
  （golden `invalid-commands.jsonl` / `invalid-events.jsonl` 钉住退役形状）。
- `unmap-peer` 不变：关闭该槽位上的现有连接，槽位回到 hold 模式（监听不关闭）。
- `state` 事件的 `peers` 条目只有 `{peer, slot}` 形状；带槽位的 up 后，`state` 另携带
  `slots`（解析后的 wire id，up 顺序在前、扩容追加）——tcp 传输下 daemon 以此获知
  内核分配的端口并组装 connect set。
- `allow` 不变：入站准入与出站槽位是两件事。

## expose key-set admission（协议 v8）

v8 要求每条 `expose` 命令**显式提供** `admission`（`"allow"` 或 `"keys"`；缺省直接拒绝并返回 `BAD_REQUEST`，不再默认 `"allow"`），并在 `admission: "keys"` 时新增 `keys` 数组：

- `keys` 编码与上限：仅在 `admission: "keys"` 时出现且不得为 `null`；每项必须是规范写法（小写 `nodekey:` 前缀 + 64 位小写十六进制非零公钥，与成员表公钥写法一致），拒绝大写十六进制、无前缀写法、零值公钥与重复项；数组上限为 **4096** 项，超限时返回带 `requestId` 的 `BAD_REQUEST` 且边车不退出。4097 项超限用例不在 `golden/invalid-commands.jsonl` 存字面大行，而由 `sidecar/mobe-tailcat/internal/contracttest/golden_test.go` 确定性重建并校验 4096/4097 边界。
- 准入语义：对端必须先通过 tailnet 成员准入，且其连接本机 server 时出示的每 server 派生客户端公钥（本边车成员名册中该成员的 `clientPublicByServer[本机 serverPublic]`，daemon 经 `membership-status` 读取；不取自目录设备行）必须命中该端口的 `keys` 集合；未命中的连接在 accept 或入池复查阶段直接关闭并计入 `deniedCount`，不触达本地后端。
- 空集合（`"keys": []`）拒绝所有对端（包括在册成员），不回退到 `allow`。
- 边车在 `hello` 声明 `expose-expiry-v1` 后，`keys` 模式的命令可携带与 `keys` 等长、按位置对应的 `keyExpiresAtMs` 数组。元素是非负 int64 毫秒时间戳，0 表示该设备有不限时的授权。省略数组时沿用不限时准入。其他模式、空值、长度不符或类型错误均拒绝。回执仍只返回数量。
- 以暴露端的时钟为准。拨号前按当前准入规则登记该设备的在途连接，拨号返回后在发送首个 PROXY v2 头或业务字节前再次核对。撤销或到期会取消该设备的在途拨号，拒绝新连接，并终止已有连接的双向读写。更新截止时间时同步更新在途拨号和已建连接，包括续期和解除期限。撤销后重新授权须重新连接。旧边车未声明此能力时，daemon 仅向其发送有不限时授权的设备公钥。
- 对同一端口、同一 `target` 与 `proxyProtocol` 再次发送 `expose` 时，在原监听上就地替换准入规则（支持 `keys` 集合增删以及 `keys` ↔ `allow` 切换），并关闭已建连接中不再被新规则放行的连接；仍被放行的连接不受影响。
- `exposed` 事件回显 `admission`（`"allow"` 或 `"keys"`），仅在 `keys` 模式下附带整型 `keyCount`（`0..4096`），永不回显完整 `keys` 数组（含 `keys`、或 `keys` 模式缺 `keyCount`、或 `allow` 模式带 `keyCount` 的事件均在 `invalid-events.jsonl` 中被拒绝）。
- daemon 对用户暴露端口只下发 `admission: "keys"`：集合由服务授权推导（含 `@members` 授权，展开为该 org 成员设备的公钥），没有授权时为空集合；`"allow"` 仍是协议的合法值，但 daemon 不再对用户暴露使用它。推导规则与日志事件见 [service-grants 契约](../service-grants/README.md)。
- 协议为封闭格式，v7 及更早版本一律返回 `SIDECAR_PROTOCOL_MISMATCH`；升级步骤见 [migration-sidecar-protocol-v8.md](../../docs/guides/migration-sidecar-protocol-v8.md)。

## mobile-expose-v1

`mobile-expose-v1` 用于将移动端专属端口（默认 `7449`）转发到本机 daemon 的私有移动入口。`mobile-local-v1` 是新增的可选 `hello.capabilities` 项，表示边车同时支持统一目标和首字节前的服务端身份核验，协议版本仍为 v8。新 daemon 仅在同时见到这两项能力时发布目标，不回退到旧边车的无核验转发。

- `mobile-expose` 严格接受 `v`、`op`、`requestId`、`port`（`1024..=65535`）、`target`。新目标必须整串匹配 `local:[0-9a-f]{32}`，见[共享向量](mobile-local-v1.json)。不接受 TCP（包括回环）、任意管道名或路径转义；普通 `expose` 不接受 `local:`。
- Linux 映射到 `/tmp/mobe-mobile-<euid>-<nonce>/s`，macOS 映射到 `/private/tmp/mobe-mobile-<euid>-<nonce>/s`。边车检查系统所有的真实 sticky 根、当前用户 `0700` 真实子目录和 `0600` socket。Windows 映射到 `\\.\pipe\mobe-mobile-<nonce>`，由 daemon 独占创建、仅对当前 TokenUser 开放，并禁止远端访问。无需读取提示文件或继承临时目录的环境配置。
- 兼容旧 daemon 时，仅 Linux 与 macOS 仍接受清洁绝对 `unix:` 路径：直接父目录须通过原 `privatefs.ProxyTarget` 校验，且拨号时核对私有 socket。旧路径也必须进行同样的服务端核验。
- `mobile-unexpose` 严格接受 `v`、`op`、`requestId`、`port`（`1024..=65535`）。`mobile-exposed` 回显 `v`、`event`、`requestId`、`port`、`target`、`proxyProtocol: "v2"`；`mobile-unexposed` 回显 `v`、`event`、`requestId`、`port`。`mobile-exposed` 只确认已注册监听。与 `peerPort`、`controlPort` 或普通暴露冲突返回 `PORT_IN_USE`。同端口同目标重复暴露幂等，不同目标冲突。
- 启用 `membership` 时仍可独立运行。对每条入站连接，先通过 `inboundPeerKey` 获取经 Tailcat 认证的非零对端公钥，再对已连接的本机端点读取内核提供的服务端 PID（POSIX 同时核对 UID）。它必须是仍然存活、由操作系统在启动时确定的父 daemon；校验失败关闭，发出零字节。校验通过后才完整写入带有对端 `nodekey:` 的 PROXY v2 `0xE0` TLV 并双向转发，配对与 Bearer 鉴权仍由 daemon 移动准入层执行。
- `mobile-unexpose`、`down` 和父控制通道关闭取消拨号、关闭监听和连接（包括正在写头的连接）并回收转发任务；失效的暴露不交付迟到的流。

## 设备签名公钥

边车在 `hello.capabilities` 宣告 `member-signing-key-v1`。设备把自己的签名公钥交给每台授权设备，
授权设备只在带 `signingKeys` 的 [dm-roster](dm-roster.md#signing-keys) 中发布。没有这项声明时 daemon 不调用以下操作。

```json
{"v":8,"op":"signing-key-set","requestId":"k1","params":{"deviceUid":"<32 位小写十六进制>","publicKey":"<44 字符 base64>"}}
{"v":2,"op":"member-signing-key","requestId":"k2","params":{"tailnetId":"root","deviceUid":"…","publicKey":"…"},"sender":{}}
```

- `signing-key-set` 只能从本机 stdio 调用，结果回显 `deviceUid` 和 `publicKey`。边车只把公钥放在内存里，不读密钥文件。重启后由 daemon 再交，同一把公钥可能交到两次；公钥不变时边车不再提交。
- 上例的 `sender` 只是示意，实际必须填写完整的发送设备描述，空对象会被拒绝。
- `member-signing-key` 是边车之间的控制操作，不能从 stdio 调用，结果回显 `deviceId`、`deviceUid`、`publicKey`。准入与远端 `dm-roster` 的成员检查相同：发送设备有效，两把节点公钥一致，实际连接的对端公钥等于成员行中已登记的那一把。不查邀请记录。没有成员行时返回 `MEMBER_UNKNOWN`，已撤销时返回 `MEMBER_REVOKED`。
- 两种值都只接受一种写法：`deviceUid` 为 32 位小写十六进制，`publicKey` 为 32 字节的规范带填充 base64。

授权设备把公钥存入 `<membershipStore>.signing-keys`，权限 0600，原子替换，内容相同时不写。提交不改变成员表和网络修订号，也不发出 `membership-changed`：

```json
{"schemaVersion":1,"tailnets":{"root":{"<deviceId>":{"deviceUid":"…","publicKey":"…","owner":"…","masterPublic":"…","serverPublic":"…"}}}}
```

- 每台设备一条，新的取代旧的。授权设备自己的公钥由本机边车直接写入。
- 每条记下提交它的成员：`owner` 和两把节点公钥。只有这三项与当前成员行完全相同时，这条公钥才发布、才参与下面的重复检查。因此重建网络或重用 `deviceId` 后，不会出现别的成员的公钥；设备换了节点公钥时，要重新提交才会再出现。同一台设备原样回到重建的网络时，保留原来的公钥。
- 另一台有效设备已用同一个 `deviceUid` 或公钥时，比较两者成员行的 `owner`：相同则新提交接管并删除旧的那条，不同则返回 `MEMBER_CONFLICT` 并保留原有的。发布的内容不含 `owner`。
- 文件缺失当作空，不记日志。文件损坏（包括重复的字段名和 `null`）也当作空，并在 stderr 记一行，边车照常启动。遗忘的网络、已撤销的设备和不再对应成员行的记录在下次写文件时去掉。
- 写文件失败时返回 `MEMBERSHIP_STORE_INVALID`。此后文件内容视为不确定，下一次提交必须真正写成功才答复成功，内容相同也不例外。名册读取不受影响。

提交附在已有的名册刷新之后，没有新的定时器：

- 从未提交、公钥变了，或距上次已满 60 次成功的刷新（约 1 小时）时提交。任何答复都算一次，包括拒绝。
- 连不上时隔 1、2、4……次刷新再试，最多隔 60 次。每个网络的一轮提交最多 10 秒，各授权设备平分。
- 公钥刚交到边车时，由已有的每秒检查立即提交。带参数的名册缺少本机当前的公钥，而该授权设备上次接受的正是这一把时，也立即重交，每次刷新最多一次。
- 遗忘或离开网络时，清除该网络的提交记录和「对方是旧版本」的记录，之后才到的旧答复不再计入。再次加入是新的网络实例，从空记录开始。加入子空间不影响这些记录。
- 拒绝不记为该网络的错误，不影响私聊名册。旧授权设备返回 `BAD_REQUEST`，升级后在 1 小时内自动补上。

## 首次副本同步

本地 `replica-allow {tailnetId, owner, peer}` 绑定核验申请中的账号与派生公钥，返回本机授权设备描述。
持有方以 `replica-offer {tailnetId, authority}` 发起控制连接，控制帧携带名册及修订，接收方核对实测
peer 与申请绑定。双方临时的 `replicaPeer` 仅用于建立同步连接，最长 300 秒，不给过期持有方续租，
不加入普通服务映射。上层读回组织目录与 ACL 后用 `authority-set` 安装经确认的投影。

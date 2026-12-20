# GUI 方法目录随 daemon 的 epoch 和阶段刷新

讨论见 #1287，测量见 #1284，订阅通道见 #1286。本文修订 [H-01](daemon-request/http-entry-design-2026-10-30.md) §8 的刷新条件和相应预算表。先交付不依赖订阅的请求检查与响应头，再在同一入口接收流通知。

## 为什么要在派发前核对

在 `036f262084` 的隔离本机群聊中，28 次错开发送的样本里有 11 次重取目录。这组 `refresh` 耗时中位数 155.63 ms，包含 `daemon.catalog` 处理约 70 ms 和 `build_view` 约 29 ms。另 17 次命中缓存。样本按是否实际重取分组，不能推算日常命中率。原来 POST 快照只保留 1 秒，历史读取相隔约 2 秒，`/readyz` 和目录 GET 还会分别强制重取。

只看上一条响应或等待 SSE 都会漏掉两次请求间的重启。写入一旦发出，事后看到新 epoch 也不能安全重发。因此每次需要目录的请求都先向当前绑定的 daemon 做轻量核对。没有流、流断开或通知迟到时，第一条请求仍能发现变化。浏览器、桌面壳都沿用同源会话 host → 进程内 `request_http` → 本机 IPC，页面和开发工具不另开通道。

## 缓存与权威

- `RequestHttpServer` 在启动、换绑或需要重握手时拉 `ping` 和 `daemon.catalog`，完整校验包版本、节点、主体、声明摘要、HTTP 摘要、方法配对和投影。按绑定在内存复用已验证的 `CatalogView`，包括声明、schema、`httpBinding`、路由与摘要。时间流逝不触发重取。换绑即使碰巧同 epoch 也必须重新握手，旧 bearer、旧视图和旧请求都不能借用新主体。
- 对外只传同一次探测的 `epoch` 与 `phase`。前者为 daemon 的不透明非空字符串，只比相等。后者取原始 `ping.phase`，允许 `bootstrap`、`restoring`、`serving`、`reconciled`。保留 `GuiRuntimeHost` 对接入身份的 bootstrap/serving 分类，单独保留原始阶段。浏览器会话的 `bootstrap`/`ready` 及 generation 继续表示会话状态。
- 阶段还决定方法的 `state/callable/reason`。`daemon/catalog.py` 另读恢复标志、onboarding 注册状态和 `READINESS_PROBES`。为防止同一阶段内服务失效，给本机 serving 端 `ping` 增加可选 `catalogReadiness`，用同源内存探针的布尔值核对可用性，不返回业务数据。bootstrap 的投影固定于绑定。GUI 继续向 `onboarding.status` 核对已提交 owner，拒绝与绑定不符的结果。可用性改变按阶段内方法状态改变处理。缺少可信状态时走完整校验，不得无限沿用上一次的可调用性。旧端仍受版本与声明摘要检查。
- 目录只说明能否路由。每次仍核对 session、view、generation、pin、写入 CSRF、请求 schema、可信身份及当前绑定。daemon 在执行时检查业务授权、恢复门、资源版本与成员资格。缓存不保存授权决定，客户端无法提供上述探测值来选择后端或提升权限。

## 一次请求

1. 以入场绑定进入现有刷新锁。在锁内对目录 GET、`/readyz` 和方法 POST 做轻量探测。核对版本、节点、owner、epoch、原始阶段和就绪状态。绑定相同且状态一致就复用同一份视图，不加载本地声明，不调用 `daemon.catalog` 或 `build_view`。`/healthz` 仍只表示入口存活。
2. 变化时在同一锁内重握手，再按新状态决定可否派发。并发请求看到安装后的视图，不各自拉一份。前后探测和目录 epoch 不一致时有界重试，最多三次。重握手期间不发布半份视图。变化影响方法可用性时同步失效 OpenAPI 缓存。新 epoch 且同身份、同版本、同摘要才可原地恢复。换主体交给既有 watcher 和 `rebind`，不由提示换绑。
3. 守住原有失败路径。探测不可达拒绝派发，身份或契约漂移按原有 `CATALOG_MISMATCH`、`CATALOG_STALE` 或换绑拒绝处理。显式强校验、stale、IPC 结果未知后的重握手仍可绕过缓存。旧请求须通过 `_still`。检查后发生的竞态沿用 daemon 实时校验和原有 `dispatch` 语义，不承诺跨 IPC 原子性，不重试写入。

## 响应头和会话

`request_http` 在经核对的 `/readyz`、目录 GET、方法 POST 成功和失败响应上成对设置 `X-Mobe-Backend-Epoch`、`X-Mobe-Backend-Phase`。从该请求使用的快照取值，不能用响应完成时另一绑定的值。无可信快照的早期拒绝、静态资源和存活探针不编造值。保留 `X-Mobe-Catalog-Digest` 检查。只允许安全单值，按原 CORS 策略暴露。会话 host 在响应白名单中转发这对头，不转发浏览器同名请求头。

会话握手核对 ready 和目录的一致性，在 `catalog.backendEpoch` 旁给出可选 `backendPhase`。`HttpTransport.observeCatalog(epoch, phase)` 对照当前握手。只有不同才通知现有会话观察器刷新一次，重新取得目录、generation 和 CSRF，保持原 view 和固定到期时间。同主体重启不必等到登录换绑。合并重复提示，忽略退役连接的迟到结果。变化提示不能覆盖本次业务回执或触发自动重发。旧 host 缺整对头时维持原会话观察，畸形值不得作为新的权威。Contract Mock 保持原契约示例路径，不虚构 daemon 状态。

## 与 #1286 的分工

2026-12-20 起，派发前探测在 host 自持订阅流健康时由流代替，见[轮询改订阅](../reference/decisions.md#d-gui-push-polls)。身份、就绪、契约与逐次授权检查仍保留，就绪变化改由流上的终止性 `catalog` 帧送达。

`daemon.subscribe` 的 `event: catalog` 使用下面的扁平数据，`event` 与 `type` 一致，`seq` 是本连接内的正整数。

```json
{"type":"catalog","seq":2,"epoch":"e2","phase":"serving"}
```

初连、重连从 `seq=1` 的 `reset` 开始，携带同一对值和重置原因。同一绑定下发生变化时发送 `catalog` 后停流重验。换绑直接停止旧流，旧主体收不到新绑定信息。提示不携带方法表、身份、凭据或消息，不推进历史游标。缺口与溢出由 #1286 走 reset 恢复。

#1286 负责从 daemon 生命周期发布、组帧、停流、重连及在流消费处调用核对入口。#1287 提供响应头与两个共用入口。`RequestHttpServer.observe_catalog(epoch, phase, *, binding)` 核对开流时 `_admit` 返回的绑定，仅提示下一次请求复核，不从流安装目录。浏览器复用 `HttpTransport.observeCatalog`。收到过期提示时以当前探测和新握手为准。流等待不持有刷新锁或写入锁。接入流后继续保留响应头与派发前检查。

## 交付与验收

第一步同步 `contract/daemon-request`、`contract/gui-session` 和受影响的生成物。第二步由 #1286 在同一路径接线，重新生成其流契约所需的客户端与 mock。两步可分别验证，未接流时不声称推送已通过。

| 场景 | 可观测结果 |
|---|---|
| 冷启动后间隔超过原 TTL，交错业务请求、目录 GET、ready 和并发调用 | 统计 `daemon.catalog` 和 `build_view`，稳定状态均新增 0 次。轻量探测仍发生 |
| 同 owner 静默重启、恢复完成、服务就绪变化 | 无需先收到通知，下一次请求先发现变化。并发同一变化只成功安装一次，旧不可用状态能恢复 |
| 探测超时、握手中重启、版本或摘要漂移、换绑、旧 bearer、伪造头 | 不借旧权限派发，按原错误与派发标记拒绝。已派发的未知结果不重放 |
| 响应头、同值重复通知、迟到通知、reset、断流 | 头与握手取值一致，重复值不刷新，变化合并，旧绑定不污染新会话。断流后只靠请求也能恢复 |
| 性能复测 | 沿用 #1284 隔离 home、真实 daemon 和同机浏览器分段口径，分别记录命中与变化组耗时及目录调用数。原生壳、跨设备和未运行的真实场景单列 UNKNOWN |

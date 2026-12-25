# 平台接入的公共接口与飞书验证
当前状态：负责人 2026-12-24 批准第 1、2 步，未实现

总议题 #2305 · 本设计 #2306 · 邮件设计 #2307 · 实现 #2308 · 2026-12-23

## 给负责人看的部分

**建议先让飞书走通同一套收发接口，再接其他平台。** 平台做不到的操作，调用时直接返回「不支持」。

现在，agent 只能把文件发给本机绑定的用户。给飞书群这类预先配置好的地址发消息，没有可用的命令。改后，agent 和命令行都用现有的发送命令，加上地址名即可：

```text
mobe message send --route 项目群 "季度报告好了" --file 季度报告.pdf
mobe message send --route 项目群 --file 季度报告.pdf
```

这是在 agent 会话里的写法；在普通终端里另加 `--from`。第二行只发文件，不写正文；聊天里会先出现一行「转述自 某 agent」，说明是谁发的。agent 在自己的会话里只能用自己的名义发，也只能附自己有权读取的文件。用你的账号在本机直接运行的命令，仍按你本人处理，与现在相同。发到一半出错时，结果会写明哪些已送出、哪些没发、哪些不确定；连结果都没收到时，只提示「不确定，先看聊天」。系统不自动重发。

### 先交什么

**首批两步，约 370–590 行。** 第一步，发文字改走公共接口，用起来与现在一样。第二步，开放上面的命令。两步做完，就能在真实飞书上每天使用公共接口。

**第二批一步，约 120–200 行。** 回复和告警也改走公共接口，重试方式与现在相同。

**第三批一步，约 320–550 行，紧接第二批。** 收到的文件改由后台服务下载。QQ 和邮件要取附件都等它，做完就接 QQ。在这之前，下载文件仍用现在的办法。

**以后再说的两项，约 240–440 行。** 提前显示每个地址能做什么、清理旧代码。

### 已定的事

t1rd 裁定：可以只发文件；以后取文件统一经后台服务；后台下载排在回复和告警之后，随后接 QQ。
负责人 2026-12-24 已批准（第 2 步）：本机 agent 与命令行都能给预先配置的地址发文字和文件。代价是 agent 往这些地址发消息前，不会有人逐条确认。

行数是估计，没有实现，也没有测试过。

---

## 实现者附录

现状基线 `b3b40671f9`。下文 `A/`、`L/`、`N/`、`P/`、`Q/`、`I/` 分别指 `src/mobe/core/` 下的 `app/`、`edge/adapters/platform/lark/`、`edge/adapters/transport/network/`、`runtime/ports/platform/`、`edge/api/request_catalog/`、`domain/messaging/inbox/`。建议项尚未实施。

### 1. 公共边界

`runtime/ports` 定义端口和冻结值，`edge/adapters` 实现，`core/app` 组合根选择并注入。`edge/api` 经 `edge/api/ports/node/adapter.py:13-114` 的应用端口请求 app。CLI、GUI 不导入实现。只启用飞书（`runtime/ports/adapter_spec.py:17-18`）。

- 出站 `PlatformMessaging.send(SendRequest) → SendReceipt 或 OperationFailure`。输入含 `operationId, instance, sender, purpose, content` 和互斥的 `target` 或 `replyTo`。daemon 固定身份、代次、目标与用途。回复和已有告警使用受信关联，不允许外部指定告警。`content` 含可选正文和有序附件。`target/content` 可按平台扩展有类型分支，由 #2307 定义。
- 第一步只实现单聊天文字和 `confirmed / not-sent / unknown`，不建空方法。第二步每目标按正文、附件序号记录 `state, nativeMessageId?, reason?`，增加 `unattempted`。全确认才成功；部分确认记 `partial`，另保留不明项。无可靠证明允许无 ID 且不明。多项可共用一次原生提交。外层只汇总一次。邮件启用时另加「已交接、待结果」，不算平台已确认（#2307）。
- 入站只用第 3 节的 `message.send` 线路，不设第二层入站类型。取回用 `fetch(ref, maxBytes)`，只给 daemon 受限流。能力由平台静态声明。主管 `AdapterSupervisor` 仅有按名 start/stop、reload、read、begin/finish removal、close。节拍、健康排空和回复在线判断留飞书内部。
- `L/runtime/runtime.py:142` 的多实例主管改名 `LarkAdapterSupervisor`。`P/driver.py:463` 同名的单连接协议未找到实际调用者，删除而不另取过渡名。拟在 [GLOSSARY](../../GLOSSARY.md) 登记平台接入主管、平台消息收发和附件句柄。保持平台接入、平台绑定、route 与 conversation 现义。

### 2. 飞书路径与状态

1. **收。** worker 收 SDK 事件，actor 认领，效果线程先查追问关系，再按私聊、群 @ 查绑定（`L/inbound/pipeline.py:433-569,611-635`）。冻结后经本机 IPC 提交 daemon inbox。只扩附件投影。
2. **回。** `message.reply` 入 outbox 不 ACK 原件。`I/actor/worker.py:301-311` 的投递效果经主管和控制通道交 worker 回复线程。第三步在桥处调用 `send(replyTo)`，保留 `settle=False`，原生成功且写入追问关系才确认（`L/inbound/delivery.py:20-79`）。
3. **主动发。** `N/route_push.py:319-322,418-422` 命名路由与副本共用 `:272`，第一步全部替换为每个已准入聊天一次 `send`。选路、逐目标键及汇总不变，仍由 daemon 的 `L/outbound/gateway.py:89-186` I/O actor 调 SDK，不依赖 worker 在线。
4. **告警。** `A/composition/ports.py:199-255` 两种关联改经 `send` 发原控制帧。不写追问关系，不改 worker 本地通知与节流。
5. **文件。** 当前副本在正文后逐件上传、发消息（`L/outbound/sdk.py:429-569`）。入站给引用，CLI 直连下载（`src/mobe/cli/commands/adapter/data.py:165-220`）。第二、四步分别改发和取。
6. **恢复。** `L/worker/sweep.py:63-186` 合并重连，仅一次在跑、一次尾随。原补扫线程重放冻结请求、补历史，不让实时消息超车。完整且无未决才推进检查点。主管隔离旧代。
7. **接入。** GUI 请求登记、创建、授权及启停。daemon 管理辅助进程和监视线程（`A/application/actors/agents_admin/adapters.py:61-187`），主管效果池拉起 worker。授权、登录、绑定仍分开。

保留 `L/contracts/wire.py:261-320` 内部接口及 `L/worker/process.py:432-535,697-715` 的 ready 管道、单行 JSON 控制帧。只认匹配 deliveryId、`ok=true` 和非空 nativeMessageId。通用 worker 使用另一套长度帧，不迁移。

**不接 ChannelStore 或 DeliveryStore**，避免重建入站与投递记录。`state/adapters.sqlite3` 按实例分区（`L/state/schema.py:120-292`）。

| 记录 | 唯一权威 |
|---|---|
| `meta, pending_inbound_submissions, seen_events, seen_messages` | worker 冻结、重放、去重 |
| `request_correlations, reply_routes` | worker 原件与追问关联，daemon 仅迁移 URI |
| `dead_letters, dead_letter_alerts, alarm_throttle` | worker 死信及节流 |
| `chat_observations, chat_reconciliations, chat_types, retired_chats` | worker 补扫与退出，daemon 读候选 |
| `conversation_timezones, pending_command_responses` | worker 命令与待发回应 |
| `identities` | worker、daemon、旧 CLI 共用身份库 |
| `reaction-effects.sqlite3` | worker 的 OnIt 与补偿 |
| `channels.json` | 配置事务管路由，Agent cell 管绑定 |
| `lifecycle-operations.sqlite3` | daemon 期望状态与移除事务 |
| `inbox.sqlite3` | daemon 投递、死信、回执及 `inbox_arrival_sequence`（`I/service/core.py:141-355,580`） |

### 3. 线路、能力和附件

**能力（第五步，可延后）。** 只读 `adapter.capabilities({name})`。静态声明操作、内容、目标组合、单件上限。daemon 验身份后合并现有授权和所需通路状态，依次判定 `action=unsupported / authorize / offline / unconfirmed / enabled`。查询失败非缺权。执行前重验，CLI、GUI 只显示。不加缓存、时效或探测。

**失败。** 平台声明不支持的内容，端口在外发前返回 `OperationFailure(kind=unsupported)`。首批沿用 `adapter.routes.send` 已有失败码，只为它新增 `ADAPTER_OPERATION_FAILED`，`OperationFailure` 投影为 `data={operation,kind,reason,retryable}`。`kind=unsupported` 不重试，另分 `permission-missing / offline / unconfirmed / not-available / expired / too-large / invalid-handle / refused`。不用 `UNSUPPORTED_CAPABILITY`，因 CLI 会与方法不存在合并（`src/mobe/cli/commands/daemon/proxy/__init__.py:353-360`）。登记 `error/codes.py` 和 `ipc_errors.py`，逐方法声明 `MethodError` 及 `data_schema`，同步生成物、HTTP 映射和 mock，否则会折成 `DAEMON_ERROR`（`Q/registry.py:320-335`）。

旧码不变。第五步的展示动作由 daemon 按组合判断，客户端不得按错误码猜。

| 请求组合 | 现有拒绝 | 含义 |
|---|---|---|
| `message.send` 带 `replyTo` 和资源 | `INVALID_ARGUMENT` | 不支持 |
| `message.send` 给非本机绑定目标带资源 | `UNSUPPORTED_TARGET` | 不支持 |
| `message.reply` 带资源 | `MESSAGE_REPLY_RESOURCES_UNSUPPORTED` | 不支持 |
| `adapter.routes.send` 带文件或主题 | 旧 schema 拒绝额外参数 | 第二步前不支持；之后飞书可发文件，主题字段由 #2307 加 |

见 `A/application/messaging/inbox_surface/send.py:297-321`、`reply/__init__.py:123-131`、`Q/adapter/routes/__init__.py:77-92`。

**第二步：按名发送。**

1. **命令。** 扩展 `mobe message send`（`src/mobe/cli/commands/message/send.py:309-383`），加 `--route NAME` 和可选 `--adapter NAME`，沿用 `--from`、`--on-behalf-of`、`--file`、`--image`、`--json`。上面的示例用于 agent 会话内；会话外须写 `--from`。仅在带 `--route` 时放宽：不要求 `--to` 与 `--summary`，正文与文件至少一项。同时给 `--to`、`--conversation`、`--reply-to`、`--mention` 或 `--topic` 则拒绝；没有 `--route` 却给 `--adapter` 也拒绝。附件沿用现有顺序，先文件后图片。结果是 `posts` 而非 `deliveries`，另加渲染。
2. **请求。** 底层仍是 `adapter.routes.send`，不给 `message.send` 加分支：后者会入箱、建对话、过派单门，且 `route:` 地址已退役（`A/application/messaging/delivery/sends.py:38-46`，GLOSSARY「route」），不恢复。新形式带 `from / sessionRef / onBehalfOf`（同 `message.send`）、`route`、`adapter?`、`message?`、`resourcePaths?`；旧形式只有 `route, message, sender`。两种形式互斥，混用拒绝。受众加 `bound-agent`，仍为 `retry=never`，不经 HTTP。省略 `adapter` 时按名唯一查找，重名照旧拒绝（`N/route_push.py:296-322`）。agent 查地址名用 `adapter.routes.list`，只给这一个只读请求加受众，不改与增删共用的声明；它返回该接入的应用标识、地址名和平台聊天标识；不放开受限的 worker 中继。
3. **身份。** 复用 `_authenticated_message_caller`（`A/application/messaging/visibility.py:341-452`）。带会话的 agent 只能署自己；操作者可用 `--on-behalf-of` 署 agent，daemon 再验它在本机注册。新形式只接受 `session` 与 `operator`，其余返回 `SENDER_NOT_AUTHENTICATED`。**边界：** 本机同一账号下不带会话、自称操作者的进程按操作者处理（`edge/api/ipc/router.py:201-227`），附件范围也按操作者。这与 `message.send` 相同，符合「本机 Agent 以用户身份行事」，本设计不加强。旧形式供续期通知使用，不证明调用来源，能力与现在相同：只发文字，署名须为本机 agent。**2026-12-25 更新：** 按名发送不再接受 `onBehalfOf`，操作者只能署自己，命令 `--route` 与 `--on-behalf-of` 不能同用；续期通知改以本机用户自己的名义发出，旧形式已删除（#2992）。本节与第 1、2 条中相反的写法以此为准。
4. **附件。** 复用 `_attachment_policy` 与 `parse_route_resources`（`send.py:706-735`、`N/route_delivery.py:51-60,151-244`），全部预检后才发。授权读字节与飞书的大小、后缀检查分开，后者归飞书：单件文件 30 MiB、图片 10 MiB。端口一次收下原始正文、文件和发送者，署名由平台渲染，不预先拼进正文。飞书内部复用现有逐件逻辑，路由层不再另发附件，避免双发。飞书有正文时加转述头并先发正文；只有文件时先发一条仅含「转述自 …」的文字，该条计入回执。依序用 `:resource:<index>` 作键，失败停止该聊天余项。
5. **结果。** 纯文字的 `posts` 不变。带文件时另给逐项结果。部分失败在原码的可选数据中附各项结果，请求目录逐码声明数据结构，并补 `message.send` 已有的身份与附件错误（`Q/message/send/specs.py:319-349`）。用户副本**落盘形状不变**。
6. **等待。** 客户端默认只等 15 秒，声明上限 300 秒（`src/mobe/kernel/impl/ipc/client.py:62-69,111-136`），而飞书单次可等 65 秒（`L/outbound/gateway.py:69-76`）。等待时间按方法名声明，改声明会连续期通知一起变长，所以声明不动，只由新命令在调用时显式传 300 秒。命令没收到回执时整体报 `SUBMIT_OUTCOME_UNKNOWN`，不列逐项，不重发。
7. 主题字段、旧通知只限飞书，在启用第二个平台时由 #2307 承担。

**第四步：收取。**

1. 入站 `message.send {actor,to,message,summary,conversationId,providerMetadata,idempotencyKey}` 新增 `providerMetadata.attachments={version:1,items:[{handle,index,kind,name?,mediaType?,sizeBytes?,expiresAtMs?}]}`，缺省为空。仅受信本机来源，更新 `A/application/messaging/visibility.py:97-130` 和持久投影。HTTP 禁传元数据和路径。
2. 本机 `adapter.media.get({name,ref})` 沿用 `ref:<message>/<key>` 或 `ref:<shell>/<child>/<key>`，不建表。缓存命中也验调用者、接入和原消息归属，向平台核对资源及转发子项。换绑或无法证明拒绝。不跟随跳转，不收任意 URL。QQ 隐藏源链接，Matrix 不降明文，iMessage 未落地不同于过期。
3. daemon 请求线程交专用下载执行器，不占发送 actor。建议单并发，满载拒绝，30 秒超时关流。绕开 `L/outbound/sdk.py:753-758` 全量读取，在传输端禁预缓冲，单件 30 MiB 加一字节即拒绝。应用文件缓冲仅一块 64 KiB，不含协议栈。临时文件校验后原子发布，失败清理。未证有界不切换，真实飞书通过前保留旧 CLI，不自动回落。

### 4. 崩溃与重放

入站按 `lark-inbound:<actor>:<原生消息>` 重交同一冻结请求。daemon 去重，worker 校验操作、会话、消息标识和唯一交付，再同事务写关联和两种 seen（`L/state/store.py:532-567`）。主动路由沿用 `N/route_push.py:254-293,333-360,444-483` 的未发和不明判断，不自动重发。用户副本先按 `local-copy:<messageId>` 及内容指纹预留，同键读旧结果，异内容拒绝，证据缺失报不明（`A/application/messaging/inbox_surface/send_targets/user.py:262-347`）。

**首批不改回复的可靠性规则，行为与现在相同。** 重试间隔、默认十二小时到期（`I/links/pull.py:66,159-189`）、转 `dlq` 与到期告警（`I/service/delivery/retry.py:783-802`）、成功后才结清原件，都不动，不加列、不加状态。

**以后可选，不在本设计交付内：** 区分「没发出」和「结果不明」，并限制结果不明时的自动重投。飞书[回复文档](https://open.feishu.cn/document/server-docs/im-v1/message/reply)（2026-12-23 查阅）只保证同一 `uuid` 一小时内至多成功一次，现有重试可超过一小时，所以现在就存在少量重复发出的可能，首批不改善也不加重。要做时另写设计。

### 5. 草稿方法取舍

| `P/driver.py:451-517` | 首版处置 | 依据 |
|---|---|---|
| `IngressSink.stage` | 草稿私用，生产只认入站线路 | `L/worker/daemon_link.py:104-149` |
| `AdapterCodec.normalize` | 留平台内部 | `L/contracts/messages.py:429-475` |
| `render` | 留平台内部 | `L/outbound/sdk.py:384-569` |
| `AdapterRuntime.start` | 主管按名启动 | `A/composition/ports.py:89` |
| `next_ingress` | 删公共轮询 | `L/outbound/stream.py:51-141` |
| `accept_callback` | 仅企业微信自建应用私有处理 | `edge/adapters/platform/wecom/application.py:259` |
| `commit_checkpoint` | 留平台恢复事务 | `L/inbound/reconcile.py:382-432` |
| `hydrate` | 留原生引用读取 | `L/contracts/wire.py:272-289` |
| `history` | 留补扫 | `L/outbound/sdk.py:780-815` |
| `resolve` | 改为已准入目标 | `N/route_delivery.py:247-301` |
| `submit` | 改 `send` | `N/route_push.py:272` |
| `reconcile` | 删公共重试 | `I/actor/custody/retry.py:90-155` |
| `reconnect` | 留平台内部 | `L/worker/sweep.py:63-186` |
| `health` | 只读主管投影 | `L/ports/ports.py:207-210` |
| `close` | 主管整体关闭 | `L/runtime/runtime.py:760` |
| `AdapterOnboarding.inspect` | 留管理预检 | `A/bootstrap/adapter_registration.py:308-342` |
| `authenticate` | 留分步管理 | `L/credentials/onboard/service.py:62-102` |
| `fingerprint` | 留配置校验 | `A/application/messaging/delivery/lark.py:30-104` |
| `probe_capabilities` | 改为声明合并已有观测 | `L/credentials/authorization/inventory.py:15-74` |
| `AdapterMedia.fetch` | 保留有界取回 | `L/media/media.py:199-266` |
| `upload` | 并入发送 | `L/outbound/sdk.py:429-569` |

### 6. 交付、回退与验收

| 步 | 内容 | 性质 | 产品代码（估计） |
|---|---|---|---|
| 1 | 文字发送走公共接口 | 必须，首批 | +80–140 / −10–30 |
| 2 | `message send --route` 发文字和文件，含统一的不支持 | 必须，首批 | +290–450 / −10–30 |
| 3 | 回复与告警走公共接口 | 必须，第二批 | +120–200 / −30–80 |
| 4 | 收件附件格式（+80–140）与 daemon 下载（+240–410） | 第三批，紧接第 3 步，之后接 QQ；邮件显示附件清单须先有格式，取附件须有下载 | +320–550 / −40–100 |
| 5 | 能力查询与界面显示 | 顺手改进，可延后 | +140–250 / −20–50 |
| 6 | 主管改名、草稿协议删除 | 顺手改进，可延后 | +100–190 / −110–210 |

首批合计 +370–590，前三步合计 +490–790，前四步合计 +810–1340，第 5、6 步合计 +240–440、以后再说。第 1、2 步不依赖其余各步。第 5 步延后期间界面没有发送前提示，不支持在调用时返回。QQ 须等第 4 步两部分；附件格式可以单独先交，让 QQ 先做入站。

管理、旧转发和存储清理归 [#1334](core-boundary-burndown-2026-12-19.md) 及后续子议题，纯重构不带行为变化。本线只做必要改名和无调用草稿协议删除，保留仍有消费者的类型。遵守[决定](../reference/decisions.md) `d-uid`；`d-agent-user-delivery` 是待实现方向。不恢复已退役的 `d-adapter-twin`、`d-route`、`d-channel`、`d-pin`、`d-identity`、`d-lark-proof`。

`wc -l`：`A/application/wiring/transport.py` 1000、`A/application/__init__.py` 998、`I/service/core.py` 999、`L/state/store.py` 930、`L/runtime/handler.py` 912、`L/inbound/reconcile.py` 874、`L/outbound/sdk.py` 835。均不加行。`runtime/ports/`、`P/`、`N/`、`L/{contracts,outbound,worker,inbound,runtime,state}/` 已各七文件，用现有文件或新子包。各步估算仅产品手写增删。

1. 新 `runtime/ports/platform_messaging/`、`L/outbound/messaging/`，从 `A/application/messaging/delivery/lark.py` 注入，替换 `N/route_push.py:272`。回退此调用及注入。`route_once` 从真实请求到网关，单群、多群、副本每聊天一次。仅阻断该入口时对应文字零外发，无旧路径绕行；资源路径和副本旧断言不变。
2. 行数：命令行 80–120，请求目录 40–70，处理函数与身份 70–100，路由层与端口的文件和逐项结果 60–100，统一失败码 40–60。首批只登记用得到的失败种类，下载专用的随第四步加。同步 `skills/mobe/references/messages.md`、`lark.md`、`src/mobe/skills/mobe-agent`、CLI 帮助与界面快照、请求契约生成物和变更片段。回退时先撤命令，再恢复三字段目录。`route_files` 验只给文件、空内容、混合顺序、部分失败；`route_identity` 验会话内冒用他名、非操作者的无会话声明、混用新旧字段、代发非本机 agent、附无权文件均零外发；会话内的命令在 Claude、Codex、Pi 的真实交互终端里各跑一次。Claude 交互终端曾同时带两种会话引用，身份检查会拒绝；#2329 已修复，只留文件引用，检查没有放宽；`route_slow` 用真实命令验超过 15 秒仍成功、断链报不确定且不重发；`route_unsupported` 用不收文件的替身平台验零外发及新码穿透；续期通知旧用例原样通过；`reserve_crash` 验副本同键不重发、新旧记录互读。
3. 在 `L/contracts/reply_bridge.py`、`A/composition/ports.py` 接入。回退原组合，不换帧或存储。`reply_custody` 验排队未 ACK、追问重启有效；`alarm_isolation` 验不写追问关系；`reconnect_fence` 验旧代无效。另验重试间隔、到期和结清与改前一致。
4. `L/inbound/pipeline.py`、`L/worker/daemon_link.py`、来源投影、新 `L/media/download.py` 和 `Q/adapter/media/`、原 CLI。先读后写。回退恢复旧 CLI 下载并停写新字段。`ingress_replay` 直接断言线路、错回执不推进、重放只入箱一次；`fetch_scope/limit` 验跨实例、跳转、缓存重验、上限加一和超时无残件。
5. 新 `Q/adapter/capabilities/`、应用端口与客户端。先 daemon 和命令行，再 GUI，回退相反。`capability_matrix` 验五种动作与上表各组合。
6. 主管原位改名，`P/driver.py` 删无消费者协议。纯重构，回退符号即可。

第一步前及各步后查结构、完整 base SHA 边界、actor turn 与 `scripts/ci/check_unbounded_waits.py`，账本不增。仅 native actor，turn 不新增等待。保留所有飞书测试，行为先红后绿，真实组合做反向对照。按仓库规则跑焦点测试、静态门、契约、CLI 和适用 GUI 验收。

真实验证仅走 `.github/workflows/e2e-lark-credentialed.yml:61-80,163-207` 和 `.agents/skills/mobe-e2e/SKILL.md:898` 的受保护 E2E-004，使用指定测试应用及 dev 祖先完整 SHA。保留往返、OnIt、追问和恢复。扩 `contract/e2e/feishu/flow.py:499-556,571-682` 的 A12/A13 为真实取回，A16 补出站图片、混合附件及按名只发文件。首批只需 A16 的扩展，A12/A13 随第四步。核文件字节、图片尺寸和图案、顺序与次数。未执行为 UNKNOWN，缺条件为 BLOCKED，断言失败为 FAIL，断言及证据检查都通过才为 PASS。

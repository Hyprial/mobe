# 外部 Agent 本人通信协议 v1

适用于 [#3152 的通信设计](../../docs/design/external-harness-connector-2026-12-27.md)、[安装和绑定读回](../../docs/design/external-connector-installation-2027-01-01.md)与 #3145 的联调候选。协议名为 `mobe.external.v1`。**未通过联合验收的宿主默认不可用。** 发布配置尚无通过验收的宿主。不要把下面的命令当成现有插件的开箱使用说明。

## 1. 一次接入时谁做什么

1. 宿主选择仍可达的外部主体。插件只传本机的非敏感引用。宿主的受信组件保管安装私钥，能区分已授权入口、该主体的其他入口、当前执行和已结束的执行。插件从服务端收到的文字、模型自述、进程名及同一系统账号均不能代替此证据。
2. Mobe 核对本机用户、设备、普通成员、实际终端和独立取得的安装公钥。用户先看两端身份、所属组织、旧程序及未决提醒，再明确确认。只启动一个由私有 hc 管理的固定通信程序。插件和宿主都无权指定命令、工作区、原生参数、模型或环境变量。
3. 固定程序在受限本机 IPC 上接收连接，daemon 通过本机对端信息以及 hc 针对本次启动的记录核对固定程序。无法核对时拒绝本次连接。hc 的终端句柄只在 Mobe 内部使用。宿主独立核验每次操作并签名。模型没有签名工具，也拿不到 `sessionRef`、操作者权限、终端参数或通用 worker 入口。
4. 宿主运行、暂停和唤醒 Bot。插件只在授权保持有效时转接请求。普通成员的站内私信、原群回复、回执和记录仍由 daemon 按原规则办理。接入不增加组织成员资格、通讯录、文件、算力、工作流或服务授权。需要移交可接管的原有会话时另见 [adopt 设计](../../docs/design/adopt-hc-session-2026-12-25.md)。

## 2. 本机操作者的控制面

下表是 CLI 与本机操作员 IPC 的对应关系。`prepare` 读取一个 UTF-8 JSON 宿主提案，`--connector-stdin` 读取一个确认或恢复对象，均从管道输入，最多 16 KiB，拒绝重复键。`--json` 下的短期挑战及本机地址只交给受信组件，不进终端参数、日志、群消息或模型上下文。GUI 和普通 HTTP 客户端没有这些授权操作。

| CLI | IPC 与字段 | 作用 |
| --- | --- | --- |
| `mobe agent connector prepare NAME --operation OP [--binding-version V] --json` | `agent.connector.prepare`，`name,operation,host[,version]` | `host` 为完整提案。新建省略版本，替换须带当前版本。未确认前不启动、不改身份或模型 |
| `mobe agent start external --name NAME --connector-stdin --json` | `agent.start`，`name,harness=external,connector` | `connector` 是确认对象或恢复对象。显式请求生效，不接受附加启动选项 |
| `mobe agent connector status NAME [--operation OP] --json` | `agent.connector.status`，`name[,operation]` | 当前状态或原操作的最后结果，只读。只有当前有效通信程序才给本机 `endpoint` |
| `mobe agent connector release NAME --operation OP --binding-version V --json` | `agent.connector.release`，`name,operation,version` | 撤销指定绑定，按唯一句柄停止通信程序。保留外部 Bot、成员身份、来信和历史 |
| `mobe agent start claude --name NAME --model GROUP/MODEL --connector-stdin --json` | `agent.start`，`name,harness,model,connector` | 同机交还原生。可选 `claude`、`codex`、`pi`，使用已保存且通过预检的模型 |

### 安装证据和分配结果

以下两项仅对本机操作者 IPC 声明，调用者直接使用 daemon request。普通工具、v1 本人动作和 HTTP 均不提供它们。插件应从同一次 `daemon.catalog` 按 `agent.connector.prepare`、`agent.connector.release`、`agent.connector.status`、`agent.start`、`agent.connector.installation`、`agent.connector.assignment` 核对完整六行，拒绝缺项、重复、混用服务实例或权限变化。五个 connector 方法的 `declared=true, state=disabled, callable=false, reason=null` 描述 HTTP 投影。本机 IPC 仍逐次检查。`agent.start` 的其他启动方式可以有 HTTP 投影，外部通信启动仍限本机操作者。

**`agent.connector.installation`** 使用 `{statement,signature}`。提交通用签发方的安装或撤销声明时不传成员名。形状以 [OpenAPI 的 x-mobe-methods](openapi.json) 为准。`statement` 只含以下字段。

| 字段 | 约束 |
| --- | --- |
| `purpose,protocol,state` | `mobe.external.installation.v1`、`mobe.external.v1`，状态为 `active` 或 `revoked` |
| `signer,keyId,host` | Mobe 发布策略中获准的签发方、签发密钥编号、稳定安装实例引用。重装或换实例钥匙必须另用新引用 |
| `hostRelease,pluginRelease` | 每个对象含 `publisher,package,version,digest`，摘要为 64 位小写十六进制。核对完整获批组合，版本号或用户审批指纹不足以区分安装 |
| `publicKey,issuer,account,device` | 实例的 32 字节 Ed25519 公钥用规范 Base64，另外三项须匹配本机正式登录的签发者、UID 与设备。实例私钥由受信宿主保管 |
| `sequence,issuedAtMs,expiresAtMs` | 正整数序号、非负 UTC 毫秒整数，限 JSON 安全整数。启用须在签发策略允许的有效期内，截止时即失效 |

拒绝重复字段。签发方以 `wire_bytes(statement)` 为原文签名，使用 UTF-8、按键名排序、保留非 ASCII 字符、紧凑分隔符和严格 JSON。外层 `signature` 为 64 字节 Ed25519 签名的规范 Base64。成功返回 `ok,host,fingerprint,sequence,expiresAtMs,state`，`fingerprint` 是实例公钥字节的 SHA-256 小写十六进制值。提交声明只写安装证据。未知签发者即使提供格式正确的声明仍被拒绝。

相同序号和相同规范声明可核对原记录，不延长有效期。较旧或同号冲突的启用声明不能覆盖现有记录。可信撤销即使在过期后送达仍永久停用该实例。冲突的有效撤销也先停用并保留最高序号，再报告拒绝。拒绝结果不能证明授权仍在。正常的同钥同发布物续签可保留会话。发布物变更或授权中断后要重新握手。每个 Bot 的选择与整个安装的有效性分开核对。

daemon 在核验安装时单独持久记录本机已观察到的最高时间。检测到时钟回拨后，即使重启或时钟追平，签发时间早于或等于该界限的旧启用声明也失效。校准时间后，受信组件须取得签发时间晚于该界限、序号更高的新证明。时钟记录无法可靠读取或保存时暂停准入。只读查询只核对现有授权，时钟记录的更新不会改变绑定、声明序号、有效期或收件状态。

**`agent.connector.assignment`** 在本人已批准、`agent.start` 已提交绑定后，按原接入操作号与版本查实际分配。例如 `{"name":"alpha","operation":"first-alpha","version":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}`。返回 `ok,issuer,account,owner,device,agent,entity,member,source,host,subject,context,authorization,operation,version,fingerprint`，其中 `source` 是原批准记录中的完整来源摘要。核对当前登录、成员实体、绑定、安装和权限。读回不创建成员、不启动、不续期、不取信。首次固定地址与实体后不得追随同名新成员。当前 `execution` 必须由宿主重新核实。

- `offline` 且原操作与当前 `status` 返回相同版本和可用端点时，核对 `assignment` 后用新挑战 `open`。暂时断开不要求重批。仅浏览名片不能创建初次分配。
- `unknown`、`needs-recovery` 或缺少端点时先只读查证。`stopped` 需走原显式恢复。`revoked` 或 `superseded` 时原号不能恢复资格。主人仍可通过本机状态查询和明确的解除绑定操作清理失效安装留下的绑定。
- 字段错误为 `INVALID_ARGUMENT`。非本机操作者来源到达管理方法，返回 `LOCAL_OPERATOR_REQUIRED`。原号或版本不匹配、失去安装信任或授权时返回 `CALLER_NOT_AUTHORIZED`。依赖无法可靠核对时返回 `SERVICE_UNAVAILABLE`。v1 通信流没有上述动作，试图从流调用将被协议层拒绝。

### 申请与控制

**准备。** 下面是示例提案，不含公钥。`host` 指宿主安装实例，`subject` 指外部主体，`context` 指唯一获准入口，`execution` 指该入口当前可执行实例，`authorization` 是该授权的版本。各引用为 1 到 256 个可打印字符，两端无空白。宿主保证标识真实、换代不混用。能力表限 32 项，必须包含下列六项。旧协议、能力不齐、安装不可核实、主成员、当前设备或账号不符均拒绝。

```json
{"protocol":"mobe.external.v1","host":"lab-one","subject":"alpha","context":"alpha-entry","execution":"run","authorization":"1","capabilities":["accept","call","invalidate","lookup","route","untrusted-content"]}
```

**确认。** 用户核对 `account/device/agent/member/create/legacy/orgs/currentHarness/stopsMember`、宿主和主体、权限范围、`fingerprint` 以及 `attempts.accepted/uncertain`。新成员的最终地址以确认后的读回为准。宿主解码 `challenge`，验证用途 `purpose=confirm`、协议、所需能力、宿主五项、账号及设备、成员及实体、操作号、源快照、预期旧版本、`binding=version` 和 `nonce=approval`，仅在用户批准后对原始字节签 Ed25519。将如下对象通过管道送入 `agent.start`。`signature` 为 64 字节签名的标准 Base64，不对 Base64 文本签名。挑战 120 秒有效，一次使用，daemon 重启作废。

```json
{"approval":"<本次批准号>","operation":"start-alpha","version":"<提案绑定版本>","signature":"<本次签名>","confirm":true}
```

早期 `custody=external` 登记按 #3124 办理。先停此前独立运行的旧进程并明确给出 `oldStopped:true`。此项只能由操作者确认，Mobe 无法证明旧的非受管进程已停。当前宿主继续管理的 Bot 无需交权。日常重启通信程序可传 `{"resume":true,"version":"<当前版本>"}`，仍须重新证明可达。转到原生程序使用 `{"operation":"transfer","version":"<当前版本>","replace":true,"bindingRevision":1}`，最后一项取实际模型配置版本。准备时发现模型不可用应保持当前连接。先停后启，旧终端停止未确认时不得启动第二个。外部程序启动本身保留原有模型配置和版本。

`accepted` 表示 daemon 接纳了启动操作。`running` 表示受管程序运行情况。只有 `status.state=online` 表示当前有可用的本人会话。`offline` 可保有通信端点，`stopped` 表示程序已停。`stopping`、`needs-recovery`、`unknown` 均须先按原操作号查询。`revoked`、`superseded` 和 `native` 不再允许该旧绑定续期。`unbound` 表示尚无绑定。不要用换号重试来处理超时，不要借用用户名义绕过拒绝。

首次从原生程序切换时，一进入 `stopping` 就暂停该成员的原生提醒、旧会话和自动恢复。新信照常入箱。交接暂停与该成员的终端提醒、重试授权互斥。写入固定提示前，daemon 复核该终端仍属于当前启动，且成员仍允许原生派发。若正在派发，交接可能返回 `SERVICE_UNAVAILABLE`，先按原号查证。其他成员仍可收信。

交回原生程序使用上表的 `agent.start` 和已批准的模型，不传 `mode`。原生终端收到提示后通过 `harness_read` 主动取信。已向外部宿主预留的投递，无论是否已经确认接纳，都从原生终端的提醒和读取范围排除。原信与尝试记录保留，可按原号核对。其余待收的新信仍会触发提示。

普通重启保留未用的单次重试授权。交接时只清除该成员未使用的授权，原投递和尝试编号保留为 `unknown`。交回同一原生程序也不会自动重投。操作者须先查证，再决定是否接受重复风险并重新授权。

若清点或停机中断，重启后仍按原操作和版本查证。只允许停止原先确认的终端，遇到换代或无法核实的终端时保持暂停。核实旧终端已停止、原启动记录已退役后，若目标安装被撤销、换钥或无法核实，原操作返回 `needs-recovery`。每次显式恢复都重新核验安装，包括曾经成功启动过的版本。进入恢复、建立通道前和 hc 返回启动回执时，任何一次安装核验失败都要求重新批准。旧会话和失效的提案均不能通过 `resume` 生效，即使安装恢复也必须重新批准。先查原操作，再用返回的版本作 `--binding-version` 重新准备、签名和确认另一个目标，也可明确移交已配置的原生程序或撤销。若安装验证通过，仅程序启动失败，仍可用已批准版本显式恢复。启动恢复期间也可能短暂显示 `needs-recovery`，缺少端点时应先只读复查，不能据此自动改绑。

通信程序自行退出后，`stopped` 可能暂时早于 daemon 的结束确认。确认前，准备、恢复、撤销和移交会返回 `SERVICE_UNAVAILABLE`。先只读核对原操作和版本。若确认结束后仍保留同一成员、同一绑定版本的停止记录，显式恢复时安装核验失败也会进入 `needs-recovery`。此时旧批准失效。没有未决操作或存活终端且能核实该记录时，操作者可重新批准、撤销或切回已配置的原生程序。

若恢复已进入启动流程，通信程序启动失败后须等回滚完成。若程序已启动，后续路由配置失败，还须确认这次启动的程序已经停妥。两种情况都要核对原停止记录和本次操作。安装资格仍有效时，可用原版本显式恢复。安装核验失败时，仍须重新批准、撤销或切回原生。缺少原记录、记录不符或结束未确认时，不能推断回滚成功。

恢复过程中 daemon 重启时，若无法核实旧终端，成员保持 `needs-recovery`。若补偿超时，原操作仍是失败。即使终端管理器未能接收失败结算，下次启动 daemon 时也会按原操作的启动记录暂停该次启动的自动恢复。daemon 开始提供服务后，在后台核对原操作、成员、版本和终端。核实期间其他请求可正常处理，新一代启动不受旧操作影响。只有确认终端不存在，或找到这次启动的确切终端、将它停止并重新查空，成员才恢复到 `stopped`，由操作者重新决定下一步。此过程不会自动重启外部 Bot、重新授权或重发消息。

通信绑定操作只允许本机直接 IPC。桌面页面和配对设备的 `agent.start` 不接受 `connector` 参数或 `harness=external`，在派发前返回 `INVALID_ARGUMENT`。原生启动仍沿用原有权限。

`prepare` 和 `release` 在写入前检查成员与本机终端。遇到 `TERMINAL_SOCKET_PATH_TOO_LONG` 请缩短测试或安装目录，`TERMINAL_HOST_UNAVAILABLE` 请先检查终端宿主，`AGENT_EXISTS` 表示该名称正在删除。以上拒绝均不会提交新绑定或解除现有绑定。

## 3. 受信宿主连接通信程序

宿主通过 `status` 给出的本机端点接入。字段名区分大小写。每帧包含 4 字节无符号大端长度和同等字节数的 UTF-8 JSON 对象，正文最多 8 MiB，不允许重复键。一问一答，完成一次签名和结果前不发下一条。示例中的操作号由宿主在发请求前分配并持久化，限 `[A-Za-z0-9_.-]{1,128}`。

```json
{"action":"open","operation":"open-01","params":{},"protocol":"mobe.external.v1","execution":"run","capabilities":["accept","call","invalidate","lookup","route","untrusted-content"]}
```

1. 首帧须为 `open`。此后每次请求只带 `action,operation,params`。`renew`、`close` 和 `open` 的 `params` 都是空对象。每个请求各做一次挑战。
2. 收到 `{"kind":"challenge","data":"<Base64>"}` 后解码。受信宿主要校验 `protocol,requires,host,subject,context,authorization,owner,device,agent,entity,member,binding,execution`，确认授权入口及当前执行仍有效。核对 `epoch,launch,connection` 在这条连接上不变，`nonce` 新鲜，`action,operation,digest` 对应本次调用。`requires` 为排序的协议必需能力。`digest` 是 `params` 的规范 UTF-8 字节的 SHA-256 小写十六进制。规范编码等同于 `json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("utf-8")`。不得签署任意传入内容。
3. 在 5 秒内按安装身份签署挑战原始字节并发送 `{"signature":"<Base64>"}`。普通成功帧为 `{"kind":"result","result":{},"checkInbox":true}`，其中 `result` 内容按动作变化。连接或续期成功返回 `connected=true,leaseSeconds=30,renewSeconds=10`。关闭返回 `connected=false`，无收件提示。错误帧为 `{"kind":"error","code":"DENIED"}`、`REFUSED` 或 `UNKNOWN`，也可能直接断开。签名失败、连接断开均须停止沿用本次会话。涉及写入的结果不明时先查证。
4. 宿主对空箱也要持续做无唤醒的路由检查。仅当指定执行仍获准且可达时才每 10 秒续期。普通调用不延期。暂停、换入口、换执行、撤权或退出时立即停止签名和投递，主动关闭连接。daemon 以单调时钟在 30 秒到期，拒绝迟到续期。新连接从 `open` 开始，不继承旧连接的证明。进程存活、最近曾经送达或聊天仍开放都不能代替可达性核验。
5. `checkInbox` 仅提醒查信，可合并。连接成功后及收到提示时，从第一页开始按本人的可见投递重扫。宿主按自己的策略定期补查。固定提醒不包含正文、作者或可执行内容。收件、取件、宿主接纳、业务回复和完成确认分别记录，互不代替。

## 4. 本人能做什么

八个动作在 `COMMUNICATION_REGISTRY` 中各有 `agent.connector.<动作>` 的 MethodSpec。登记表只接收已验证的会话和被签名的参数。普通 daemon IPC、浏览器、操作员和通用 worker 请求不能通过传方法名进入此表。所有内容都是不可信输入，宿主须禁止来信改变工具权限、模型配置或签名范围。

| `action` | `params` | `result` 与语义 |
| --- | --- | --- |
| `list` | `{}` 或 `{"cursor":"<上一页游标>"}` | `deliveries` 每页最多 50 条，`cursor=null` 结束。游标失效从头扫。只含本人的待处理私信或真实群提及 |
| `preview` | `deliveryId` | `deliveryId,conversationId,to,kind,from,intent,untrusted=true,message`。群内另有 `groupMessageId`。只读当前允许看的正文，群内重验本人本次入群资格和原帖。不会取件或确认 |
| `send` | `to,message[,summary]` | 一个稳定的 Agent 地址或真人 UID 地址。成功为 `accepted` 加 `messageId,conversationId`。沿用收件方原有准入，不能代人发信 |
| `reply` | `deliveryId,message[,summary]` | `replied` 加 `messageId,replyMessageId`。由 daemon 找到原私聊或原群，不能重定向 |
| `ack` | `deliveryId` | `acknowledged` 加 `messageId`。只在应确认的来信上显式调用，阅读不触发 |
| `result` | `operation` | 只读查同一调用者的原 `send/reply/ack`。未落结果时仅对有业务键的 `send` 追加只读查询。无法证明则 `status=unknown` |
| `wake` | `deliveryId` | 首次获准为 `status=submit` 加 `operation,prompt`。仅这一结果允许向授权入口交付一次固定提示。其余返回提醒状态 |
| `acceptance` | `deliveryId,status[,receipt]` | 外层沿用该次 `wake` 的操作号。宿主证实接纳时用 `accepted` 和不含秘密的回执引用，未知时用 `unknown` 并省略回执。返回提醒状态 |

发送、回复和确认的表中成功值均在 `status` 字段。保留原操作号和相同参数。超时、未知、丢回执时只查证，不换操作号重试。不能把 `accepted` 当作读过、答复或任务完成。以下两帧分别是一次预览请求和一次列表的结果示意，省略中间的挑战和签名。

```json
{"action":"preview","operation":"peek-1","params":{"deliveryId":"d1"}}
{"kind":"result","checkInbox":false,"result":{"deliveries":[{"deliveryId":"d1","conversationId":"dc.example","to":"<A 的地址>","kind":"direct","reminder":{"status":"available"}},{"deliveryId":"d2","conversationId":"<群>","to":"<A 的地址>","kind":"mention","groupMessageId":"p2","reminder":{"status":"unknown","operation":"wake-2"}}],"cursor":null}}
```

### 提醒和查漏

原生程序已预留一批投递时，批内每条消息都不可再次提醒，包括尚未取件的非首条。此时仍可预览本人待收。新的、未占用的投递可独立提醒。

- `deliveryId` 是目标收到的站内消息编号。`groupMessageId` 是群原帖编号。以稳定收件空间、目标成员和 `deliveryId` 去重，跨入口、进程及重启保存。相同文字的两次真实提及是两次独立投递。手打同名普通消息没有投递，不唤醒 A 或 B。
- `available` 可按宿主策略请求 `wake`。先保存操作号，再申请。daemon 持久占位后才给 `submit`。宿主在实际接纳时原子复核授权入口、当前执行和授权版本，并能按原号只查接纳。送入模型的提示固定为 `Check your Mobe inbox.`，不拼接来信。宿主通过本人 `preview` 读取实际内容。
- `unknown` 只能查证。即使宿主尚未收到提示，也不能在丢失响应后猜测未接纳。查到确实接纳再用同号 `acceptance` 回填。`accepted` 不再唤醒。`unavailable` 不可申请。`retry_authorized` 须先有独立的重试授权才能另号申请，本协议不提供授予权限的动作。换绑不继承旧调用者的回执权。未结来信留给本人处理，不因重启或原生接管自动重投。
- 没有纯查询能力、不能分清当前执行、不能撤销旧执行或无法把外来内容与可信指令分开的宿主不具备接入条件。测试宿主见 [隔离互通样例](../../tests/daemon/harnesses/external/trial/host.py)，涵盖签名、续租和授权上下文。样例密钥仅在隔离进程中临时生成，禁止作为发布配置。

单独查询原业务号 `result` 时不能根据附带的 `checkInbox` 启动新提醒。把查信提示留给正常的续租或显式查信。宿主接纳、回合完成和 Mobe 端业务结果分别查证。缺宿主请求号或查不到可靠证据时保持未知。

## 5. 验收边界

[可执行场景](../../tests/daemon/harnesses/external/trial/) 以本机两个独立安装身份、受控执行和隔离 daemon 演练。使用与测试平台匹配且由仓库锁定的 hc 归档，在隔离网络与临时 home 中运行下列命令。

```sh
MOBE_NETWORK_ISOLATED=1 uv run --no-sync python -m tests.daemon.harnesses.external.trial --archive "$HC_ARCHIVE"
```

只跑签发对照并输出完整六行时，给上面的命令追加 `--case installation --catalog-out "$OUTPUT"`，目标为尚不存在的文件。试验使用临时签发方、同一安装中的两名成员和真实的本机 IPC。依次检查未知签发方拒绝、首次握手前读回、临时断开与重连、单成员解绑、整个安装撤销以及重启后的持久拒绝和主人清理。导出来自同一轮服务，前后用 `ping` 核对 `epoch`、运行状态、恢复完成与隔离标志。每次联调须重新核对当前目录，不能把固定版本采样当作安装许可。

`tests.daemon.harnesses.external.trial.installation.SignedTrial` 仅在隔离试验内提供临时发布者。它沿用 `trial.driver` 的临时账号、受限套接字、真实 daemon 和锁定 hc。用 `trial.statement(installation)` 取得测试声明，经 `trial.rpc("agent.connector.installation", **proof)` 提交，再由受信操作者准备并确认。`trial.enroll_assigned(name)` 展示如何在首次 `open` 前从已批准的操作读回地址和实体。正式 daemon 无测试密钥、环境变量或试验签发开关。

此命令不启动实际外部宿主。上线前仍须确认生产信任来源、真实宿主的调用与接纳约束、退出与断流、双 Bot 和独立账号设备的收发。另行验收的跨机迁移及托管服务不可据此启用。

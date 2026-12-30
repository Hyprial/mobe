# 外部 Agent 本人通信协议 v1

适用于 [#3152 的通信设计](../../docs/design/external-harness-connector-2026-12-27.md) 与 #3145 的联调候选。协议名为 `mobe.external.v1`。**未通过联合验收的宿主默认不可用。** 发布配置尚无通过验收的宿主。不要把下面的命令当成现有插件的开箱使用说明。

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
| `mobe agent start external --name NAME --connector-stdin --json` | `agent.start`，`name,harness=external,mode=interactive,connector` | `connector` 是确认对象或恢复对象。显式请求生效，不接受附加启动选项 |
| `mobe agent connector status NAME [--operation OP] --json` | `agent.connector.status`，`name[,operation]` | 当前状态或原操作的最后结果，只读。只有当前有效通信程序才给本机 `endpoint` |
| `mobe agent connector release NAME --operation OP --binding-version V --json` | `agent.connector.release`，`name,operation,version` | 撤销指定绑定，按唯一句柄停止通信程序。保留外部 Bot、成员身份、来信和历史 |
| `mobe agent start claude --name NAME --model GROUP/MODEL --connector-stdin --json` | `agent.start`，`name,harness,mode=interactive,model,connector` | 同机交还原生。可选 `claude`、`codex`、`pi`，使用已保存且通过预检的模型 |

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

首次从原生程序切换时，一进入 `stopping` 就暂停该成员的原生派发、旧会话和自动恢复。新信照常入箱。Codex 预留投递和实际发送 `turn/start` 前分别复核许可。交接暂停与该成员的预留、发帧和重试授权互斥。若正在处理其中一项，交接可能返回 `SERVICE_UNAVAILABLE`，先按原号查证。暂停后不再发起新尝试，已发出的请求仍可按原尝试确认。

同一成员的不同投递号可并行。旧信的重试授权不打断新信。同一投递的过期请求也不会中断已预留的新尝试。写帧前，收件箱记录必须仍属本次启动和本次尝试，且状态为 `unknown`。从开始预留到确认或本次调用退出，对该尝试申请重试会返回 `SERVICE_UNAVAILABLE`。发帧结束后即允许暂停，无须等待回执。编码、等待写入、发帧和等待回执共用一次 RPC 期限。写帧超时先终止写入并断开该连接，随后允许交接。结果未明保留原投递号和尝试次数，不能据此认定对方没有接收。

普通重启保留未用的单次重试授权。交接时只清除该成员未使用的授权，原投递和尝试编号保留为 `unknown`。交回同一原生程序也不会自动重投。操作者须先查证，再决定是否接受重复风险并重新授权。

若清点或停机中断，重启后仍按原操作和版本查证。只允许停止原先确认的终端，遇到换代或无法核实的终端时保持暂停。核实旧终端已停止、原启动记录已退役后，若目标安装被撤销、换钥或无法核实，原操作返回 `needs-recovery`。每次显式恢复都重新核验安装，包括曾经成功启动过的版本。进入恢复、建立通道前和 hc 返回启动回执时，任何一次安装核验失败都要求重新批准。旧会话和失效的提案均不能通过 `resume` 生效，即使安装恢复也必须重新批准。先查原操作，再用返回的版本作 `--binding-version` 重新准备、签名和确认另一个目标，也可明确移交已配置的原生程序或撤销。若安装验证通过，仅程序启动失败，仍可用已批准版本显式恢复。启动恢复期间也可能短暂显示 `needs-recovery`，缺少端点时应先只读复查，不能据此自动改绑。

通信程序自行退出后，`stopped` 可能暂时早于 daemon 的结束确认。确认前，准备、恢复、撤销和移交会返回 `SERVICE_UNAVAILABLE`。先只读核对原操作和版本。若确认结束后仍保留同一成员、同一绑定版本的停止记录，显式恢复时安装核验失败也会进入 `needs-recovery`。此时旧批准失效。没有未决操作或存活终端且能核实该记录时，操作者可重新批准、撤销或切回已配置的原生程序。

若恢复已进入启动流程，通信程序启动失败后须等回滚完成。若程序已启动，后续路由配置失败，还须确认这次启动的程序已经停妥。两种情况都要核对原停止记录和本次操作。安装资格仍有效时，可用原版本显式恢复。安装核验失败时，仍须重新批准、撤销或切回原生。缺少原记录、记录不符或结束未确认时，不能推断回滚成功。

恢复过程中 daemon 重启时，若无法核实旧终端，成员保持 `needs-recovery`。若补偿超时，原操作仍是失败。下次启动 daemon 时会再次核对原操作、成员、版本和启动记录。只有确认终端不存在，或找到这次启动的确切终端、将它停止并重新查空，成员才恢复到 `stopped`，由操作者重新决定下一步。此过程不会自动重启外部 Bot、重新授权或重发消息。

通信绑定操作只允许本机直接 IPC。桌面页面和配对设备的 `agent.start` 不接受 `connector` 参数或 `harness=external`，在派发前返回 `INVALID_ARGUMENT`。原生启动仍沿用原有权限。

`prepare` 和 `release` 在写入前检查成员与本机终端。遇到 `TERMINAL_SOCKET_PATH_TOO_LONG` 请缩短测试或安装目录，`TERMINAL_HOST_UNAVAILABLE` 请先检查终端宿主，`MODEL_COMBINATION_UNSUPPORTED` 且 `phase=admission`、`reason=mode` 表示宿主不支持所需模式，`AGENT_EXISTS` 表示该名称正在删除。以上拒绝均不会提交新绑定或解除现有绑定。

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

## 5. 验收边界

[可执行场景](../../tests/daemon/harnesses/external/trial/) 以本机两个独立安装身份、受控执行和隔离 daemon 演练。使用与测试平台匹配且由仓库锁定的 hc 归档，在隔离网络与临时 home 中运行下列命令。

```sh
MOBE_NETWORK_ISOLATED=1 uv run --no-sync python -m tests.daemon.harnesses.external.trial --archive "$HC_ARCHIVE"
```

此命令不启动实际外部宿主。上线前仍须确认生产信任来源、真实宿主的调用与接纳约束、退出与断流、双 Bot 和独立账号设备的收发。另行验收的跨机迁移及托管服务不可据此启用。

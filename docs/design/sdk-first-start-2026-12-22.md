# 首次启动后台 Claude Agent 时准备 SDK

当前状态：负责人 2026-12-22 批准，未实现

父议题 #1952，设计 #1953，实现 #1954。见[决策索引](../reference/decisions.md#d-sdk-first-start)和[配置与启动旅程](user-journey/agent-config/journey.md)。第四稿，现状和依据见附录。

## 1. 用户只启动一次

点「保存并启动」或执行 `mobe agent start claude --name <名字> --headless` 后，先显示保存结果。需要准备 SDK 时，daemon 立即返回启动操作 ID，在后台检查、下载和验证，完成后自动启动。关页、断开请求或退出 CLI 不会取消。重开页面或用 `mobe agent list` 找回进度。本代已验证的热缓存同步启动，uv 仍带 `--offline`，无准备回执和轮询。

| 场景 | GUI 和 CLI 显示的示例 |
|---|---|
| 检查或共用 | 正在检查 Claude SDK。加入已有任务时显示「正共用进行中的 Claude SDK 下载，当前第 2 次尝试」 |
| 慢网 | 正在下载 Claude SDK（包大小约 143 MiB）· 已用 3 分 10 秒。单包完成前无法显示百分比，取消后未完成的包可能重下 |
| 断网 | 网络中断，30 秒后自动重试（第 1/2 次） |
| 空间不足 | SDK 所在磁盘可用 420 MiB，下载前至少需要 1 GiB。请释放空间后重试。Agent、设置和待收消息已保留，完整依赖会复用，未完成的包可能重下 |
| 进度查询失败 | 暂时无法获取进度，后台可能仍在继续。请稍后刷新，勿重复启动 |
| 验证通过 | 正在启动 Claude。若返回 `running=false`，显示「已提交启动，正在确认运行状态，请查看 Agent 列表」 |

GUI「取消启动」和拟增命令 `mobe agent start-cancel <operation-id>` 只撤销这一位的准备，无新进程，保留设置、会话和待收消息。其他等待者和现役成员继续运行。进入启动后用「停止 Agent」或 `mobe agent stop <名字>`。停机未完成时显示「正在停止」和停机 ID，无需重复停止。删除或重置遇此情况提示「正在停止，数据没有删除，停妥后请重新确认」。准备中改模型或 harness，保存后提示「设置已变更，原启动已取消，请按新设置启动」。已进入启动则拒绝修改，提示「启动进行中，请稍后再改或先停止」。只改显示名不取消。所有准备失败都说明原因、下一步及缓存复用规则。

## 2. 下载规则

**范围。** 先接入 `agent.start` 的后台 Claude，包括显式恢复会话。异步验证后的续启和同代已验证的同步热启均强制 `--offline`。尚未接入的启动、唤醒和重连保留原联网行为。交互 Claude、Codex、Pi、agy、Jev、有效 `MOBE_BUNDLED_SDK_BOOTSTRAP` 均直接走原流程，非法 bootstrap 仍拒绝。

**同键共用。** `core/app` 在同一临界区按 home、SDK 版本、Python 可执行文件身份及 ABI、系统架构、uv 版本、包源和代理策略修订登记任务。每次尝试只有一个联网 uv，检查、退避和验证也共享。同一 home 的准备进程串行，其他 home 独立。正常源下同键并发只下一份，断流重传、不同键及未接入入口除外。旧入口并发可能重复下载、挤占磁盘和带宽。uv 支持并发读写，遇中断或重叠刷新仍可能有单项失效。只经 uv 使用缓存，不直接删改，离线校验失败不能当作命中。

**执行。** app 经 `core/runtime/ports` 调用 `core/edge/adapters/harness/agent_sdk`。沿用 #1919 的 `--cache-dir <MOBE_HOME>/state/xdg/cache/uv` 和 `uv run --isolated --no-project --with claude-agent-sdk==<pin> --python <解释器>`。先 `--offline` 导入、核对版本，确认缺包才检查空间、联网准备，最后用相同条件再离线验证。所有步骤共用同一源和解释器。只缓存本 daemon 这代同键的验证结果。换键重验。缓存丢失则清除本代验证标记、明确失败，本次不转联网，下次重试重新异步准备。离线只约束 uv 解析依赖，不影响模型连接。

**进度。** 只从 uv 的可靠目标包事件读取阶段和总大小。未知大小就省略，无法辨认时保留已知阶段。临时目录混有解压、链接和其他进程写入，布局也会变，不据此估算已下载字节或百分比。两分钟无阶段变化追加慢提示，保留大小和已用时间。手动准备无总限，满 30 分钟只提示「仍在准备，可继续等待，取消后未完成的包可能重下」。uv 默认连接超时 10 秒、读超时 30 秒、HTTP 重试 3 次。等待读取时完全断流会超时，持续偶尔收到少量数据可能一直不超时。磁盘阻塞也不受网络计时保护。手动任务可一直等到用户取消，不用日志静默判断断流。

**重试。** uv 退出并确认是临时网络错误后，daemon 最多再试两次，分别等 30 秒、120 秒，每次先离线检查。网络恢复后由当前传输或下一次重试继续，不轮询网络。代理拒绝、证书、权限、空间、缺工具、校验和未知错误直接结束。新加入者共用当次尝试和剩余次数。耗尽后不重试该操作，原休眠唤醒独立。点「重试启动」或重跑原命令会按最新配置取得新 ID 和预算，只复用完整包。

**磁盘。** 冷缓存联网前查当前用户在缓存卷的可用量，低于 1 GiB 拒绝，热命中免检。该阈值留了解包余量，不能保证足够。读不到空间时提示并继续。写入仍检查空间、配额和权限，提示盘符或卷类别及已知可用量。仅清理自己拥有的临时文件。

### 2.1 包源和代理

包源沿用运行 daemon 的用户自己的 uv 设置，配在用户级或系统级的镜像无需迁移：

| 顺序 | 来源 | 传给 uv 的方式 |
|---|---|---|
| 1 | daemon 启动环境里的 `UV_DEFAULT_INDEX`（兼容 `UV_INDEX_URL`，两者都有时以前者为准），或隔离测试注入的回环源 | `--no-config`，统一经子进程环境变量 `UV_DEFAULT_INDEX` 传入，不进命令行。不加 `--no-config` 时用户级的额外包源仍会被查询 |
| 2 | 用户级 `uv.toml`，再到系统级 `uv.toml` | 由 uv 自己发现并合并，用户级优先，daemon 不解析也不另定合并规则 |
| 3 | 都没有 | uv 默认的 PyPI |

**不使用项目配置。** 同一份下载由多个 Agent 共用，不能取决于某个项目。uv 会从工作目录向上找 `uv.toml` 和 `pyproject.toml`，且优先于用户级配置。因此准备和启动都在 daemon 私有的工作目录里运行 uv，目录里放一个空的 `uv.toml` 和一个只含空 `[tool.uv]` 的 `pyproject.toml`，挡住上级目录。只放空 `uv.toml` 挡不住上级带 `[project]` 的 `pyproject.toml`。升级说明和首次联网前提示：项目目录里的镜像设置不再使用，请写到用户级 `uv.toml`。

**启动时必须用同一份设置。** uv 的缓存按包源区分。经镜像下载的包，换成没有该镜像设置的环境离线启动会报找不到。P2 Agent 的 `XDG_CONFIG_HOME` 是私有的，所以检查、联网、验证和离线启动四步都给 uv 传同样的配置位置：Linux/macOS 为 daemon 用户的 `XDG_CONFIG_HOME`（未设时为其 `~/.config`）和 `XDG_CONFIG_DIRS`，Windows 为 `APPDATA` 和 `PROGRAMDATA`。Windows 上改这两个变量是否影响 uv 的查找尚未验证。

这些变量和工作目录会传给 uv 启动的 worker，所以 worker 要先恢复 Agent 自己的环境：

- 只覆盖上述配置变量，不改 `HOME`。在 `_validated_claude_launch_environment` 校验之后、创建子进程之前覆盖，并把原值交给 worker。原来没有的变量，恢复时要删除，不能留下空值。
- 恢复写在 `_agent_sdk_worker.py` 最前面，早于顶层的 SDK 导入。Python 加 `-s`，启动时不读用户目录。
- 同时删掉第 1 行传入的地址，并离开私有工作目录。没有指定工作目录时改用 Agent 的 home。
- 恢复失败就不启动，不能让 Agent 用到 daemon 用户的配置目录。有效 bootstrap 不经 uv，不覆盖也不恢复。

- 下载键计入所用来源、显式地址的摘要，以及用户级和系统级文件的路径、存在性、`mtime_ns`、大小和 inode。系统级只计 `XDG_CONFIG_DIRS` 里首个存在的文件。每次请求重算，文件变化只影响新请求，不打断进行中的下载。格式错误由 uv 报错。用户级文件不可读时 uv 会静默跳过，所以 daemon 先检查能否打开，打不开就失败。两种情况都提示检查哪个文件，不改用其他源。
- 传给 uv 的环境先清掉其余 `UV_*`（如 `UV_EXTRA_INDEX_URL`、`UV_INDEX`、`UV_CONFIG_FILE`），再设 `--no-python-downloads`、`UV_KEYRING_PROVIDER=disabled`。检查、联网和验证时关闭标准输入；正式启动时标准输入是 worker 的控制通道，照常保留。
- 不为自定义源另加限制。写在 uv 设置或显式地址里的凭据由 uv 自己使用，daemon 不读取，uv 不得等待交互输入。只靠 `~/.netrc` 或 keyring 认证的源首版不支持，失败时提示改写到 uv 设置。地址里的凭据不写进日志、回执、错误信息和命令行。界面和 Agent 不能选源。
- 尚未接入的启动入口与现在相同：P2 Agent 用私有设置，看不到用户级镜像，旧式 Agent 能看到。它们与准备任务的包源可能不同，会各下一份。
- 采用 daemon 的 `ProxySnapshot.child_environment(..., opt_in=True)`，不可用则拒绝，禁止擅自直连。有效代理或绕过列表变化均升修订。新请求不接旧任务，旧准备失效并提示按新设置重试，确认回收后再启动新任务。键与回执只存无凭据的修订号。
- 准备用私有工作目录、HOME、同卷临时目录、绝对工具路径及最小系统环境，配置位置按上文传入。Windows 保留必要 `SystemRoot`、系统路径和证书加载条件，不改宿主 profile。不组装真实 worker 授权环境，不读模型密钥，不记录含凭据的地址、环境和原始 stderr。离线 worker 保留原授权流程。

## 3. 启动、停止和变更的先后顺序

1. 保留权限、参数、模型、可执行文件、会话、移交和已有成员检查。首次先登记 Agent 和 persona 路由，受理时已有收件地址，不提前写 `running`。已有绑定和现役进程保持原样。按 home、Agent ID、`entity_token`、成员 ref 记录操作 ID、启动代次、配置修订和来源。相同授权请求复用操作，冲突沿用 `AGENT_LAUNCH_IN_PROGRESS`，队列满在受理前报 `PORT_OVERLOADED`。
2. 冷、热启动共用成员协调记录。锁内重验原实体、权限、修订及代次后认领 `starting`，保留到结算。续启一律经 `agent.create(existing="reuse")` 传原 `resume_token`，重读当前实体并按该版本条件更新能力、绑定、provider、model 和 cwd，缺失或换代即拒绝。核验与快照解耦，只有显式 `sessionRef` 才设 `includeResumeSnapshot=true`、取快照并在失败时回滚会话。普通失败保留已保存配置。确认原 persona 路由，缺失先按原实体补声明，失败不启动。向 `_ipc_lifecycle_start` 及后续操作传原 `expected_entity_token`，走 `LifecycleOperation.resume`。移交、补偿和回调同样校验原代，禁止复活或接管同名新 Agent。
3. 权限和版本检查后，停止与变更共用成员锁。`agent.model.configure`、`agent.cell.update` 等启动配置写在准备中撤销旧操作并写入，已认领 `starting` 则立即拒绝，相关方法声明 `AGENT_LAUNCH_IN_PROGRESS`，不排队、不代停。`lifecycle_down` 和删除、重置的 `_stop_agent_runtime` 立即封住目标的新认领，持久化停机意图、原实体、范围和停机 ID 后才确认受理。覆盖协调记录和 desired 行的并集，包括 `down({all:true,agentsOnly:true})`。准备中撤销，已认领置 `abort_requested`。
4. 提交与撤销在同一锁内决定先后。撤销先到则中止并确认未提交。提交先到则先持久化唯一生命周期 ID 和提交中状态，再锁外提交一次。按 ID 等原代启动结算并停妥。仅在本次确认仍有效且预算内停妥时执行删除或重置。成功停止后旧操作不得再启动，`removed` 只列实际停止项。
5. 按 ID 取消只到 `starting` 之前。最后一位退出时取消定时器，旧任务进入内部 `cancelling`，请求进程组退出，2 秒后仍在则强制回收。新请求另排队显示 `checking`，不能加入旧任务。确认退出后放行，仅强制回收仍无法确认才进入 `cleanup_failed`，拒绝重叠进程并告警。只凭 PID 不得杀进程。

停机未决时在调用预算内提前返回，留出传输时间。撤销本次删除或重置确认，回滚销毁预留和会话变更，旧确认不得复用。断线、超时或重启后**只续办停机**，不自动删改数据。停妥后须重新预览并确认。可续办删除另由 #1903 对应设计负责，落地后以其删除计划为准。

封锁绑定生命周期 ID，结算事件推进停机并解封，命中时也查 `result(id)`。正常关闭先拒绝新提交并排空提交任务，再放 `daemon.lock`。崩溃不经排空，由系统在进程结束后释放锁。接管同一状态目录并核对恢复日志后，查无启动 ID（`KeyError`）才判未提交、标中断并解启动封锁。有记录等结算，读取失败或同进程仍可能迟交时保留封锁。停妥后再开放目标。

磁盘、管道、进程和结算等待放入有界后台通道，actor turn 只收发事件，不持锁等 I/O，空闲不轮询。受理前持久化最小回执，任意参数只留内存。重启核对进程归属，手动准备中断提示重试，不重放启动。终态回执保留 24 小时，读写或启动时惰性清理，不清未决记录。

## 4. 请求契约与兼容

CLI 写前经本机 IPC 读目标 `daemon.catalog`，audience 从 `internal` 增准 `local-operator` 只读，不开放 HTTP。GUI 用已校验的网关能力。检查 start/list 声明布尔 `observeStart`/`includeStarts`，启动查询和取消已声明。停止、删除、重置另探测 `agent.stop.get` 和未决错误的 `dataSchema`。各自所需方法均须声明且非 `disabled`、`unsupported`。`not-ready` 仍支持，不看 `callable`。`RESTORE_IN_PROGRESS` 保留新参数和原 120 秒恢复等待。仅确认缺能力才提示并发一次旧请求。读目录、身份或契约校验失败仍拒绝，未知结果或 `INVALID_ARGUMENT` 不重发。写 `retry=never`，读 `retry=safe`。

**停机回执。** `agent.stop`、`down`、`agent.destroy`、`agent.reset` 为 `LIFECYCLE_OPERATION_UNSETTLED` 声明可选 `data`。仅确认已受理且仍在停机时必带 `{operationId,stage:"stopping"}`。ID 是非空停机 ID，与启动、生命周期和预览 ID 分开。缺数据沿用结果未知，不重发。

`agent.stop.get({operationId})` 只读，限同一 home 的原主体且仍有目标范围权限。不存在、过期或不可见统一报 `TARGET_NOT_FOUND`。返回 `{ok:true,operationId,stage}`。`stopping` 无附加字段，终态 `stopped` 附 `removed` 字符串数组，`failed` 附脱敏 `error:{code,message,nextStep}`。停妥只证明停机完成。

旧 CLI 遇未决退出 1，旧界面显示「结果未知」。新界面显示停机进度。新 CLI 收到 `stopping` 后每 2 秒查到终态，不重复写。停止成功退出 0，确证失败退出 1。仍未决则到原命令等待上限（停止共 90 秒）才退出 1，附 ID 并提示「daemon 仍在继续停止」。删除或重置确认已撤销时，即使停妥也提示重新确认，不报删除或重置成功。

`agent.start({…,observeStart:true})` 仅在异步准备时增加以下字段。无 `operationId` 直接消费旧结果。缺省或 false 严守原响应，准备时仅返回 `ok:true, accepted:true, running:false` 加 `warnings` 说明完成后自动启动。旧 CLI 立即退出 0，只表示受理，单看 `running:false` 区分不了准备与运行待确认。

```json
{"ok":true,"accepted":true,"running":false,"operationId":"start-5ac9","progress":{"stage":"checking","message":"正在准备 Claude SDK","elapsedMs":0,"attempt":0,"canCancel":true}}
```

- `agent.startup.get({operationId})` 返回 `{ok:true,operationId,agentId,member,source,progress}`。`source` 为 `manual`、`restore` 或 `internal`，后两者随接入开放。未登记的内部工作由原操作报告。`agent.startup.cancel({operationId})` 返回该操作取消快照，重复取消返回原快照。核对 home、主体、实体及授权范围，ID 不授权，浏览器不自报身份。
- **仅 `includeStarts === true` 时** `agent.list` 行带 `starts`，无项为 `[]`，否则必须省略键。按成员给授权可见的进行中或本代最近未过期快照。应答丢失先查列表，空读不重发。`runState` 仍是唯一运行状态，准备失败不冒充已补偿的 `startupFailure`。
- `progress` 必含 `stage`、daemon 生成的 `message`、从本成员受理起的非负 `elapsedMs`、共用任务的 `attempt`（联网前 0，之后 1–3）和 `canCancel`。可选正数 `approxSizeMiB` 是目标包总大小。可取消阶段为 `checking`、`downloading`、`retry_wait`、`verifying`。仅 `retry_wait` 另带 `retryAfterMs` 和 `reasonCode`。`starting` 及终态不能取消。
- `succeeded` 附原启动 `result`，`failed`、`cancelled`、`unknown` 附 `error:{code,message,nextStep}`，终态冻结耗时。启动后沿用原错误及可选脱敏 `data`。`SUBMIT_OUTCOME_UNKNOWN` 保留内层 `data.operationId`，`LIFECYCLE_OPERATION_UNSETTLED` 的新快照从提交关联补入，不解析文本。`unknown` 仅凭确切结算更正。外层 ID 始终属于该成员操作。

| 首版新增线路码（共 8 个） | 处理 |
|---|---|
| `AGENT_START_NOT_FOUND`、`AGENT_START_TOO_LATE` | get/cancel 不可见、不存在或过期，或取消已太迟。刷新列表或停止 Agent |
| `SDK_NETWORK_ERROR`、`SDK_PROXY_ERROR`、`SDK_DISK_FULL` | 确认临时网络错误才退避。代理拒绝提示改代理，磁盘或配额不足提示释放空间 |
| `SDK_PREPARATION_INTERRUPTED`、`AGENT_START_CANCELLED` | 非用户中断，或用户撤销、目标变更。说明原因，按当前配置重试 |
| `SDK_PREPARATION_FAILED` | 其余失败。证书、权限、工具、缓存失效和自动恢复超时按确证事实给修复提示。识别不了只报安全摘要，不猜网络或代理 |

GUI 在原启动处展示，CLI 前台等终态，按 ID 每 2 秒读一次，隐藏或退出停止观察。Ctrl+C 只中止观察，提示取消命令。进度和 ID 走 stderr，`--json` 的 stdout 只有一个对象，成功给原结果及可用的 ID，失败、取消或未知给 `ok:false`、错误和可用的 ID，退出 1。`core/edge/api` 和 `src/mobe/error` 同步声明封闭对象、可选分支及错误，更新契约样例、OpenAPI、生成客户端、GUI contract-mock 和 `skills/mobe/`。预览、Web 与桌面共用展示。

## 5. 准备期间收到的消息

已登记地址照常收件。直达成功返回 `messageId`、`accepted:true, queued:false`，说明接收端 durable inbox 已保管，不能推断已读或执行。远端暂不可达时 `queued:true` 可表示仍在发送方 outbox。未注册的命名地址不保证可达。鉴权、容量和去重规则不变。

无可用入口就保持 pending，其他入口照常投递。就绪后沿用原调度、流控与认领，不另建队列或重放。默认地址同一模型批次按 `human → request → workflow → system`，同类按接收端 `arrival_ordinal`。命名成员按各自收件键逐条投递，机制钩子和通知沿用原通道。失败、取消、重启不代为 ack，不改变 TTL、去重和在途结果，不消耗模型重试次数。下次启动处理仍有效的消息。确认销毁按原规则清理，同名新 Agent 不接旧消息。

## 6. 分步实现和验收

三步可分别合入，后一步复跑前一步条件。以下均为待实施验收，当前 **UNKNOWN**。先留下旧版失败对照。真实 uv 与组件注入分别报告，不能互相替代。各步确认 actor turn 无新增阻塞等待、无空闲短轮询、无生产配置和凭据读写。

### 第一步　手动后台 Claude

实现第 1–5 节手动路径，离线许可只到就绪，重连仍走原行为。`_wake_dormant_agent` 入口与手动认领互斥，同一实体成员正手动准备时跳过本次收件或扫描唤醒，保留 `restore_disposition` 和 pending。手动续启按原流程清标记。准备失败或按 ID 取消即解除跳过，下一次消息或扫描仍可正常唤醒，显式停止优先。其他旧入口保留原准入，续启前重查运行证据，避免重复拉起。

- **真实 uv + 回环源。** 按附录 A 分别验证持续传输超过 180 秒，健康本机 15 秒内受理，跨启动时限仍下载，完成只启动一次。三成员同键并发加重复请求只传一份完整包，同成员同 ID。并跑一个旧入口单记额外流量，双方结束后验证缓存。热启无请求、无回执，换 pin 重新准备。中途断开、保持连接停发、持续滴流、允许或拒绝 Range 分测，区分 uv 内部重试和 daemon 进程。明确网络错误覆盖默认 30/120 秒、恢复后继续、耗尽后手动重试。中断后重启复用完整包，半包可重下，首次意图不复活。
- **真实浏览器与 CLI。** 核对同一快照、晚加入、关页重开、分别取消一位和最后一位、无孤儿进程。准备期间给新旧 Agent 发同类和不同类消息，查回执、入库、成功顺序、失败或取消后保留、重启、去重、过期、远端暂留、命名地址逐条投递及销毁重建。验证项目镜像提示及代理修订。休眠成员手动准备中收件及时返回，无第二个 uv，失败或取消后新消息能唤醒。
- **包源与热启。** 两版 uv 分别验证：显式源压过用户级和系统级；用户级优先并与系统级合并；项目目录及上级的 `uv.toml` 和 `pyproject.toml`（含 workspace）不生效；用户级额外包源与系统级默认源合并；四步用同一设置，经用户级镜像下载后离线启动成功，去掉该设置则失败（对照）；worker 和 Claude 看到的是 Agent 自己的 HOME、XDG 和工作目录；带凭据的地址不出现在日志、回执和进程列表；文件改删换键，损坏或拒读（含用户级不可读）不改用其他源；原来没有的变量恢复后不存在，未指定工作目录时不留在私有目录。Windows 另测 `APPDATA`、`PROGRAMDATA` 路径。热启清缓存后确认 `--offline`、零联网、清标记，下次异步准备。
- **组件与契约。** 假 uv 注入无输出、拆行、乱序、无大小、误导性 ZIP 错误、坏包、缺工具、证书及缓存丢失。假时钟跨 2/30 分钟只提示。注入低于 1 GiB 时冷缓存零联网、热命中放行，另测读不到空间、ENOSPC、EDQUOT、Windows 磁盘满及权限拒绝。用诱饵确认不读模型和平台凭据、不泄漏日志。覆盖新旧 GUI/CLI 与 daemon 组合、列表键缺省/false/true、旧 CLI 退出码、未授权 ID、未知结果不重发、单 JSON、bootstrap 和其他 harness 不变。
- **确定性交错。** 在认领前后、提交中、已受理未写 desired、已启动未回执处分别暂停，交错按 ID 取消、停止、全部停止、删除同名重建、重置、改模型与 Cell、崩溃和迟到回调。断言旧代零误启、无误写、成功停止后无迟启动、未决不能报成功。最后一人取消后立即再启应排队，强制回收失败才拒绝。
- **续启和兼容。** 普通续启带 token 不取快照，失败保留设置，显式恢复才回滚。缺 persona 先补路由，换代拒绝。目录按 audience 鉴权，恢复中 `callable=false` 仍走新契约，测 120 秒内恢复及超时。
- **停机回执。** 配置写准备中成功、认领后立即拒绝。验证能力探测、四个写请求的可选错误数据经 IPC/HTTP 适用通道透传、跨主体或过期 ID 拒绝。旧 CLI 退出 1、旧界面显示结果未知。新 CLI 收到停机 ID 继续查，覆盖停妥、失败和到期仍在停止，核对退出码与提示。
- **确认与接管。** 未停妥即回滚删除或重置确认，断线、重启只停机，停妥后数据仍在，旧确认不能执行。测事件解封、命中补查、放锁前排空、持锁拒绝第二实例、崩溃后接管及日志有记录、无记录、读失败三种结果。GitHub 托管 Windows runner 强制结束隔离持锁进程，验证新进程能重新取锁，未实测记 UNKNOWN。

### 第二步　开机恢复和休眠唤醒

仅原先成功且仍符合条件的 `running` 行可恢复。显示「正在恢复 · 正在准备 Claude SDK」。同一批只登记一次，保留应有的 readiness 报告，每个暂缓者报一次 `deferred` 即退出 pending，不占启动位。独立保留恢复来源、原实体和本轮命名路由租约，阻止 reconcile 抢启。准备完成后只唤醒原成员，按原并发宽度启动一次，不重放整批。休眠成员收到消息或扫描命中时异步挂接准备，不阻塞发送，成功后才按原 disposition token 清标记。

自动恢复每次 daemon 会话从受理起限 **2 小时**，含排队、退避和验证。用单调计时，不按墙钟跳变扣时。超限提示「自动恢复已超时，请手动启动，手动准备没有总时限」。只移除到期者，不杀手动共用的下载。跨重启只为 `(实体,成员,desired_generation)` 持久化已用联网次数和禁重试标记。联网或加入在途尝试前逐员扣次，崩溃不退。重启先验缓存，未命中才按同批同键合格者剩余次数最小值继续，最多三次，不续旧退避和墙钟截止时间。已耗尽者单独结算。取消先持久停用该意图。

手动请求不继承自动预算。首次手动加入自动任务时，共用的这次传输算手动第 1 次，之后加入的手动请求沿用手动轮次。混合任务分别投影手动和自动的 `attempt`，不重置任何已有轮次。到达一方上限只结算该方。若目标是同一成员，显式启动在准备阶段原子接替恢复等待者，旧代失效，保留共用进程，只能续启一次。已进入 `starting` 则提示正在启动，不再提交。

准备终败或恢复启动失败均终止本代，包括 `failure_budget=0`。保留独立单次恢复标记，启动前持久阻止不明结果被重放，成功确认后解除。失败用独立于批次的 `MARK_HARNESS_FAILED` 提交和完成回调，校验原实体、desired 代次、操作 ID 和已提交快照。未确认保留禁重试并告警。仅回收确认失败且未运行的原租约，按资源 token 删除，不动后继租约。显式启动可另行准入。

- **真实 uv。** 多个合格成员同时恢复只下一份，期间可收件、查询、启动无关成员。反复重启不退次数，耗尽或取消不复活，手动启动仍可用。休眠收件及时返回，唤醒只启动一次。
- **组件。** 全批暂缓仍结算一次。注入准备失败、worker 失败、写入未确认、旧代回调与租约替换。核对零预算也不循环、禁止重试不随回执过期。模拟休眠、墙钟回拨、两小时到期、第三次联网崩溃和手动共用，核对时间、次数及唤醒标记。

### 第三步　策略和内部启动

在 `_on_ensure` 改记录、关闭旧绑定前和 reconcile 启动前查准备。Cell 应用策略和自有成员替换须在停旧前核对目标与回滚版本，未就绪保留现役，挂接一次后由原调谐循环继续，不扣崩溃预算。routine、PAC 创建及重启、teleport 源端回滚先经原所有者暂缓，复核期限、代次、取消和操作 ID 再提交。保留原成功条件，不能用准备回执冒充已运行的 actor。无人值守准备受两小时和原操作期限中较短者约束，终败锁定该代，避免周期重试。重连先取得准备许可，离线缓存失效时在建连阶段标记 `permanent_start_failure`，退出重连循环，主管记录失败并提示重新准备。

- **真实 uv。** 冷缓存依次触发上述入口并与手动并发，核对同键共用、原 actor 身份、重连及回滚结果。切换策略准备失败时旧成员持续可用。
- **组件。** 暂缓时不关闭旧绑定、不清故障计数。覆盖回滚依赖缺失、过期、取消、旧完成事件及离线缓存丢失。不得提前停旧、重复提交、误报成功或无限重连。

## 附录 A　验收环境

预置只读 `<fixtures>/uv/<版本>/<平台>/uv`（Windows 为 `uv.exe`），校验摘要及 `--version`，分别跑 0.11.7 和 0.13.8。macOS ARM、Linux 和 GitHub 托管 Windows x64 runner 分列，缺输入记 **BLOCKED**。Windows 另核实证书、动态库加载和进程树回收，真机交互另报。隔离 HOME、XDG、MOBE_HOME、缓存、临时目录、socket、端口及代理。先校准限速、断流和计数器，记录相对时间、进程、阶段、实际包体字节和范围，分开 HEAD、元数据、完整 GET 和 Range。默认退避至少实测一轮，其余可缩短。

本地 simple 源提供固定版本、足够大的测试 wheel 及依赖。导出 `ClaudeAgentOptions`、`ClaudeSDKClient`、`ResultMessage`，支持 `setting_sources`、`strict_mcp_config`、`resume`、`session_id`、`disallowed_tools`、`max_buffer_size` 及实际传入参数。配套兼容 CLI 版本信息、异步连接、收发和退出的假模型端。保留真实 uv、worker 及 ready 链，不用 bootstrap。假包结果不能替代正式 SDK 验收。

## 附录 B　选择依据和现场口径

- 仅延长生命周期时限仍会撞上 launcher 的 60 秒。现场 macOS ARM 两次约 62 秒中断，与停止链吻合，因果未独立复现。Linux uv 0.13.8 冷启一次 57 秒，单次缓存 385564796 字节（约 386 MB，368 MiB），并发只见一份。macOS uv 0.11.7 并发各下一份，缓存约 1418 MB，单次约 718 MB。来自 #1952、#1919 和协调者补测，目录大小不能代表下载量、峰值或每个 Agent 增量。
- [uv 缓存说明](https://docs.astral.sh/uv/concepts/cache/#cache-safety)允许并发读写。[0.13.8 下载实现](https://github.com/astral-sh/uv/blob/0.13.8/crates/uv-distribution/src/distribution_database.rs#L1334-L1402)可在同进程校验 Range 后续传。现场中断再跑时其他完整依赖复用，143.3 MiB SDK 重下。不管理跨进程残片。进度依据为 [0.11.7](https://github.com/astral-sh/uv/blob/0.11.7/crates/uv/src/commands/reporters.rs#L266-L331) 和 [0.13.8](https://github.com/astral-sh/uv/blob/0.13.8/crates/uv-command-support/src/progress.rs#L241-L331) 的非终端报告器。
- [网络默认值](https://docs.astral.sh/uv/reference/environment/)和两个版本的客户端 [0.11.7](https://github.com/astral-sh/uv/blob/0.11.7/crates/uv-client/src/base_client.rs#L527-L528)、[0.13.8](https://github.com/astral-sh/uv/blob/0.13.8/crates/uv-client/src/base_client.rs#L618-L619)均按读计时。0.11.7 隔离回环小实验把读超时设为 1 秒、HTTP 重试设为 0。返回不完整的合成 wheel 并保持连接，停发约 1.01 秒退出。每 0.4 秒补一字节共六次，约 3.50 秒退出，距末字节约 1.04 秒。两次只见 ZIP 读取失败，不能凭此分类网络故障。未测默认时长或另一版本的实传。
- [0.11.7](https://github.com/astral-sh/uv/blob/0.11.7/crates/uv/src/lib.rs#L188-L262) 和 [0.13.8](https://github.com/astral-sh/uv/blob/0.13.8/crates/uv/src/lib.rs#L258-L347) 中 `run --isolated` 不关闭配置发现。旧环境可见范围见附录 C。2026-12-22 在 Linux 上用两个版本实测（隔离目录、回环包源和合成 wheel，由审查者独立重做），结果一致：用户级默认源压过系统级；用户级没有写包源时系统级生效；用户级额外包源与系统级默认源按先后合并；`--no-config` 加 `UV_DEFAULT_INDEX` 或 `UV_INDEX_URL` 只查显式源；空 `uv.toml` 加含 `[tool.uv]` 的 `pyproject.toml` 能挡住上级配置，只放空 `uv.toml` 不能；经用户级镜像下载后，换成没有该设置的环境离线运行失败，用同一设置则成功；系统级不可读和格式损坏会报错，用户级不可读被静默跳过。macOS 和 Windows 未测。
- 没有选用另一种做法：准备时用 `uv venv` 和 `uv pip install` 建好固定环境，启动直接用其中的 Python。它不需要恢复环境，也少一层 uv 进程，但要另做环境的原子发布和清理，且偏离 #1919。实现中若恢复环境难以可靠完成，再改用它。
- 预取留作以后优化。安装或升级未必知道目标 home 和代理，可由新 daemon 就绪后按需调用同一入口，失败不阻断安装，不创建启动意图。不随包附带 SDK。[PyPI 0.2.178](https://pypi.org/pypi/claude-agent-sdk/0.2.178/json) 压缩 wheel 在 macOS arm64/x64 为 131.8/138.8 MiB，Linux arm64/x64 为 143.0/143.3 MiB，Windows x64 为 144.9 MiB，无 Windows ARM64 原生 wheel。以 80 KiB/s 下载 144.9 MiB 就需约 30.9 分钟。随包还须处理依赖、签名和更新。元数据标 MIT，说明另列商业条款和组件例外，所含 Claude Code CLI 的再分发许可 **UNKNOWN**。

## 附录 C　源码定位

基线 `69535ea17e8`，`core/`、`kernel/`、`cli/` 相对 `src/mobe/`。共享缓存按 #1919 `0c2a392c8d18` 计入。

| 核对点 | 依据 |
|---|---|
| 启动和环境 | #1919 `core/edge/adapters/harness/agent_sdk/__init__.py:266-309,364-374` 选择 bootstrap、解释器和共享缓存。基线同文件 `:128-154,424-436,469-490` 传完整环境。`core/runtime/ports/agent_runtime/environment.py:37-81,264-277`、`core/runtime/agent/home/environment.py:332-378`、`core/domain/cells/kinds/agent/runtime/context.py:254-272` 筛变量并覆盖 HOME/XDG。`core/app/configuration/daemon_proxy/policy.py:82-136` 投影代理 |
| 安装和平台 | `install.sh:273-277,386-446`、`install.ps1:29-42` 缺 uv 时未钉版本。`scripts/build/package-macos-shell.sh:144`、`scripts/build/package-linux-shell.sh:39`、`scripts/build/package-windows-shell.ps1:44` 采用 0.11.7。`packaging/clients/README.md:4-18`、`packaging/clients/offline_seed/inputs.py:95-106,598` 排除 SDK。`cli/commands/init/init.py:236-302`、`cli/commands/upgrade/commands.py:227-237,290-355` 未预取 |
| GUI 与 CLI 等待 | `gui/src/client/transport.ts:22,211-214,683`、`src/mobe/gui/host/config.py:43`、`src/mobe/gui/request/request_http/config.py:73`、同目录 `server.py:814-856` 三层 15 秒重叠，派发后超时结果未知。`cli/commands/agent/runtime/start.py:289-323` 等 180 秒，`kernel/impl/ipc/client.py:56,229-248` 对 restoring 另有 120 秒重试窗口 |
| 真正停止路径 | `core/app/processes/supervisor.py:40-48`、`kernel/impl/contracts/execution/readiness_budget.py:22`、`core/runtime/harness/actor/behaviors/delivery/__init__.py:526-543` 主管默认 60 秒作废代次。`core/runtime/harness/runtime/launcher.py:203-213,419-428` 独立等 ready 60 秒再 stop，`core/runtime/harness/streaming/process.py:93,435-469` 通常等 2 秒再强制回收。`core/edge/adapters/harness/agent_sdk/__init__.py:341,517,546-559,810-829` 父端 300 秒，`core/edge/adapters/harness/agent_sdk/_agent_sdk_worker.py:21-53,114-170,483-488,574-593` 检查 SDK，下载后连 CLI 限 90 秒 |
| 生命周期 | `kernel/impl/contracts/daemon/lifecycle_budgets.py:22-31`、`core/app/lifecycle/lifecycle_coordinator.py:206,340-390,492-494`、`core/app/application/actors/lifecycle_ops.py:309-311,371-384,665-743,747-763,840,863-918` 操作及补偿各 70 秒，未决确认 5 秒，外层等 80 秒，恢复会话确认 10 秒，一般就绪观察 1 秒。现有 token 还参与 create/resume 选择，停止只查 desired。`core/app/lifecycle_manager/steps.py:83-107,145-155` 的 resume 跳过实体和 persona 创建 |
| 身份与变更 | `core/app/application/actors/agent_start/__init__.py:109-120,198-213,310-312`、同目录 `orchestrator.py:41-61,87-132` 普通启动缺少恢复路径的 token。`core/app/application/actors/agents_admin/registry_ops.py:268-325,345-359` 查 token 和登记路由，同目录 `destroys.py:226-253,335-342`、`main_agent/reset.py:105-115` 共用停止。`core/app/application/model_binding/configure/cell.py:40-54`、`core/app/application/actors/cell_admin/service.py:396-460` 更新配置。`cli/commands/agent/runtime/down.py:52-70` 走 down |
| 续启前提 | `core/app/application/actors/agents_admin/registry_ops.py:318-325,345-362,384-391` 只为新身份声明 persona，原 token 校验依赖快照。`core/app/application/actors/lifecycle_ops.py:408-420` 只有 create 和 transfer 补做 `_ensure_agent` |
| 同一状态目录的排他权 | `kernel/impl/configuration/ownership.py:52-101`、`core/app/application/startup.py:189-203,239-240,642-662` 接收或获取 `daemon.lock`。`core/app/application/shutdown.py:630-634,793-808` 先排空生命周期，再放锁，之后仍有关闭工作。`core/app/configuration/home_guard.py:550-577` 心跳可过期，不能单凭它判断进程死亡 |
| 崩溃释放 | `kernel/impl/manysys/fs/file_lock.py:1-24,85-119,138-150` 的 `ProcessFileLock` 使用 `filelock.FileLock`（POSIX flock，Windows LockFileEx），禁用软锁回退并保留锁文件。以取得锁为准，不能看文件是否消失。Windows 崩溃释放待实测 |
| 停机契约与确认 | `core/edge/api/request_catalog/agent/lifecycle.py:591-596`、同目录 `destroy/specs.py:33-35`、`reset/specs.py:33-35` 现未声明未决数据。`core/edge/api/request_catalog/maintenance/controls.py:133-145` 复用停止错误，`src/mobe/gui/request/request_http/server.py:990-997` 过滤未声明数据。`core/app/application/actors/agents_admin/destroys.py:335-378` 回滚预留和会话，同目录 `main_agent/reset.py:83-113` 终结失败确认 |
| 停止和接管 | `cli/commands/agent/runtime/down.py:68-75` 等 90 秒。`core/app/lifecycle/lifecycle_coordinator.py:621-658,675-680,718-746,829-855` 受理可能未决，关闭时拒绝新提交，恢复异步执行。`core/app/lifecycle_manager/store.py:604-618` 查无记录抛 `KeyError`，不能与读失败混同 |
| 兼容 | `core/edge/api/ipc/router.py:30,70`、`core/edge/api/request_catalog/daemon/catalog.py:121-144,217-233,260-277,288-308` 目录当前仅供内部使用，恢复中可读声明。`core/edge/api/request_catalog/agent/start.py:157-190,285-308,451-465`、同目录 `lifecycle.py:460,591-596`、`__init__.py:108-115`、`entity.py:348-359,418-423` 分别限定启动、错误与列表，HTTP 返回多字段会触发 502 |
| 消息接收 | `core/app/application/actors/address_admission.py:189-215`、`core/app/application/messaging/inbox_surface/send.py:592-595,612-666` 先提交再唤醒。`core/domain/messaging/inbox/service/delivery/receive.py:125-141,158-215` 写消息和去重，`core/domain/messaging/inbox/actor/custody/outcomes.py:51-64,114-116` 区分直达和暂留。见[无 harness 的请求契约](../../contract/daemon-request/README.md#main-agent-and-agent-reset) |
| 投递与销毁 | `core/app/runtime/reconcile.py:280-299,470-505,625-645,650-693` 排除命名成员进入模型批次。`core/domain/messaging/inbox/batch/contract.py:56-66`、`core/domain/messaging/inbox/batch/snapshot.py:25-37,55-62` 定义顺序。`core/app/application/actors/agents_admin/destroys.py:509-552` 清理未送达消息 |
| 恢复 | `core/app/application/restore.py:473-607,636-660,711-769` 唤醒、清租约和分类。`core/runtime/harness/actor/behaviors/lifecycle.py:487-571,587-610,615-695` 暂缓、排队及 ensure。`core/runtime/harness/actor/behaviors/process_events.py:242-315,372-394` 单次失败与提交依赖批次，`core/runtime/harness/actor/behaviors/desired.py:231-278` 非批次回调为空，原恢复回调也依赖 pending |
| 内部入口 | `core/runtime/harness/actor/behaviors/reconcile.py:279-316`、`core/app/composition/cells/reconcile.py:649-713`、`core/app/composition/cells/own_member/effects.py:409-468` 要在停旧前检查。`core/app/application/actors/routines.py:402-418` 要求实际 actor。`core/domain/pac/actors/daemon.py:183-201`、`core/engine/teleport/wiring/source_ops.py:129-137` 直接提交。`core/runtime/harness/streaming/process.py:482-495,862-882`、`core/edge/adapters/harness/agent_sdk/__init__.py:871-883` 重建客户端，建连永久失败才退出重试 |

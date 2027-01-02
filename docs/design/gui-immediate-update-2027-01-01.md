# 本机桌面检查并立即更新

当前状态：未实现

2027-01-01 [负责人决定](../reference/decisions.md#d-gui-immediate-update)闭合[更新旅程](user-journey/updates/blueprint.md)的 UP-Q2 和 UP-G4 设计问题。先交付脚本安装的 daemon 与 wheel。用户可以一次点击开始查新和安装，**另行确认何时重启**。退回旧版本仍走现有命令。本文给出实施契约和验收条件，未增加可调用的方法。

## 用户会看到什么

在「设置 → 应用设置 → 更新」显示运行版本、安装轨道和自动升级开关。安装影响共用这份安装的所有配置目录，本次重启只切换当前配置目录的后台服务。设备页的「服务更新与迁移记录」保持只读。

| 操作 | 行为和反馈 |
| --- | --- |
| 刷新 | 只读调度、运行版本和本机更新快照，不联网。打开页面、重新连接也只补读。 |
| 检查更新 | 沿用 `autoupdate.check({})`。只查轨道清单，显示新版、同版、低版或失败。失败清除旧结论。没有下载、安装、设置写入或调度副作用。 |
| 检查并立即更新 | 按钮旁说明「有新版将下载并安装，重启前会再次询问」。直接提交一次 `autoupdate.install`。无需先点检查。 |
| 立即更新 | 检查发现新版后替换上述主按钮，显示目标版本。提交时带上所见版本作为前置条件，后台重查，目标变化请重新检查。两种入口都不修改 `autoUpgradeEnabled`，关闭自动升级仍可手动更新。 |
| 已装好，等待重启 | 同时显示当前运行版本与已装目标。自动打开一次确认框，留在页面或下次打开可再次点「重启以应用更新」。不重复安装。 |
| 开发者安装 | 源码、editable、索引或 VCS 等 `developer-*` 显示「当前为开发者安装。请按原安装方式手动更新。」不显示安装或重启操作。脚本回执缺失、损坏或归属不明不能推定为可更新。 |

查新要求 `installKind=script`、已知轨道及可读的 `daemon.status.version`。检查返回的 `track` 或 `currentVersion` 与当前视图不符就作废，先补读。运行与安装不一致优先核对待重启记录，无法解释时提示重开并诊断。设置写入中、结果未知、操作进行中禁用冲突按钮。换轨后清空旧结论，提示 stable 为正式版、nightly 为每日版、internal 跟随开发进度且可能未过完整验证。换轨不自动降级。

## 哪些连接可以操作

遵守 [A10](../reference/decisions.md#d-gui-a10) 与统一桌面和浏览器决定 `d-unified-desktop-browser`（同期 U0 设计提交 `d62c28f8f609b80d1612528c4b7e232f8ba40cf0` 的 `docs/design/unified-desktop-browser-spa-2027-01-01.md`，本设计基线尚未纳入）。T0 解冻须明确授权，desktop-direct 在 U2 后另行推进，U8 另定旧宿主退役。整合决策索引时，`d-paired-app-is-user` 保留原状态，与 U0 的受限浏览器绑定及审批范围、本决定的本机更新例外各自保留链接。

1. **过渡期的受信本机 HTTP 与本机 IPC**。两条现行路径继续提供 [#3317 的只读 `autoupdate.check`](installation-and-update-check-2026-12-29.md#f3301f3305--用户点击才查新)。`request_http` 保留既有同源、会话目录及适用的 CSRF 检查，保留原目录、路由和查新失败后重查的正例。旧安装版壳仍经此宿主使用「检查更新」。普通本机 IPC 保留原只读契约。两条路径均不提供新增四法。
2. **desktop-direct 本机桌面**。四法只随获准的桌面直连接入开放。内置顶层页面经原生桥和同用户本机 IPC，宿主持有窗口与 `page.open` 长连接。daemon 在每个 v2 调用核 `same_user_peer`、有效的本地 `PageSession`、窗口、登录账号、home、代次、兼容性、就绪目录和 `local-operator`。`page.methods`、写能力和派发共用过滤，失效会话或握手失败时也不授予读取。端型由服务端接入确定，请求参数、地址、User-Agent 或 `!hostLink` 均不能赋权。此路径也提供原只读查新。
3. **配对手机、配对远程桌面**。即使按[已配对 app 规则](../reference/decisions.md#d-paired-app-is-user)视同用户，仍从目录、`verifiedWrites` 和派发过滤 `autoupdate.check` 及新增四法。`ipc/page/paired.py` 当前复用本地目录和标记为 `ipc` 的 `_page_handle`，仅检查 `audience` 或 `require_local_operator` 会误放行。`paired_page_methods()` 按 `PairedWindow` 通道收窄，`request_catalog/mobile/paired` 的 hello、逐次调用和开流共用；`run_page_call` 与业务准入复核服务端会话来源。直调、旧修订和深链均不得绕过。
4. **受邀 HTTPS 浏览器和 PWA**。同机也按受限远程身份，只保留统一设计准许的会话读取与订阅子集。过滤同一组五个方法，拒绝更新状态、完整 `daemon.status` 探活及 IPC 专用调用。手机兼容协商、重连、撤权前缓存或旧 HTTP 入口均不赋权。普通转发、组织对端及 worker 同样无权。
5. **投影与运行时分开**。四法在 `MethodSpec` 声明 `http_exposed=True`、`HttpBinding(IdentityBinding("none"))`，供 `PageMethod.from_catalog` 和生成器投影。旧 `request_http/catalog.py::build_view` 在核对完整声明摘要后、构造路由前，仅排除由 kernel 共享集合标识的四个新增方法，保留 `autoupdate.check`。A10 冻结旧 FastAPI GUI 宿主的新增业务路由。普通 IPC 没有四法要求的逐窗上下文，换旧修订同样拒绝。实施 PR 声明配对目录收窄的兼容性影响。现有 `autoupdate.configure` 和调度读的独立权限不赋予新能力。禁止新增通用 IPC、后台命令执行口或 HTTP 转发层。

这沿用[本机操作者信任模型](../../contract/daemon-request/README.md#local-operator-topology)。同一系统用户能运行自己的本机程序，页面握手不提供可执行文件身份证明。跨端隔离由接入层和 daemon 共同保证。

在 desktop-direct 本机 IPC 接入前，现行安装版壳的新四法均不可达，安装版立即更新验收为 BLOCKED，原查新仍可用。Slice 2 仅消费已获准的 `BackendConnection` 和生成客户端。桌面直连、原生桥、目录传输与跨版握手由统一接入线交付。旧网页及 mock 不作为桌面直连验收证据。

## 复用升级链路与单飞

[现有查新](../../src/mobe/core/app/updates/__init__.py)的 `_checking` 只挡并发查清单。[调度 actor](../../src/mobe/core/app/autoupdate/actor.py) 的 `_reserved` 只管本 daemon，`autoupdate.trigger` 是 IPC 专用且仍看开关。[安装锁](../../src/mobe/core/app/updates/receipt.py) `.upgrade.lock` 在下载、uv 暂存之后才取得。这三者单独使用都不能阻止两个 home 同时下载和安装。也不能直接调用公开 CLI 默认路径，它会立即重启。

### 责任与互斥边界

- `request_catalog/maintenance` 通过 `MaintenancePort` 进入 `core/app/autoupdate`。为手动意图设置独立命令类型，和日历、补试、内部触发共用 `AutoUpdateAuthority` 的非阻塞预约。禁止按外部 `reason` 字符串绕开策略。仅手动意图跳过自动开关，不建自动补试、不覆盖调度的 `lastRun`、`retryAt` 或 `nextRunAt`。后台照旧使用 `RetryJournal`。关闭自动更新不取消已受理的手动任务。
- actor turn 只接收消息、预约、投递 effect、归并带 `jobId` 和代次的完成消息。队列拒收、关闭、异常及过期回包都要释放对应预约或忽略旧代次。文件锁、持久化、活动探测、网络、子进程、超时和退出等待全部在 turn 外。RPC 在非 actor 的请求执行器上只等有界的受理回执。禁止 actor 内 `join`、`wait`、`Future.result`、同步文件 I/O 或新增 `actor_turn_waits` 账本行。
- `core/app/updates` 在安装回执旁提供跨进程 `ProcessFileLock`（拟 `.upgrade-flight.lock`，`timeout=0`）。手动、定时、补试、公开 CLI 升级和 apply 在同一安装争用。实际执行的子进程从查清单前持锁到安装、pending 与结果落盘，父进程不得代持再让子进程重入。持锁前不下载。公开 CLI 直接运行时由该进程持锁。抢占失败不排队、不消耗手动请求做自动补试。后台记录跳过，已有补试按原期限重新判断。只读检查保留独立限流，不参与安装。
- 固定锁序为单飞锁 → 现有 `installation_lock` → 所属 home 的 `restart_state_lock`。获取子集时顺序相同。内层锁只用于发布、核验和状态提交，禁止持锁等待停启、监督交接、启动核销或任何会取得相关锁的进程。唯一的子进程等待例外是仅持安装锁（可同时持单飞锁）、尚未取得 home 锁时，执行发布事务内有时限且不反取这三把锁的候选与活动入口自检，详见下节。任何锁内都不等待用户。所有轨道写入入口（含直接写回执的 CLI）与 apply 取得单飞锁后，须在内层临界区重读持久占用。待确认或恢复中的手动占用拒绝冲突换轨，沿用 `SERVICE_UNAVAILABLE`。自动开关按 home 独立，携带冲突 `track` 的组合写入整体拒绝。外部脚本仍可能只拿 `.upgrade.lock`，发布前保留 `require_idle_install` 和完整回执复核，后续每道关口也重新核验。
- 安装级私有原子记录保存所属 home 的非公开标识、任务、来源、安装身份、原工具与原回执的可验证指纹、目标、摘要、回执代次、旧 daemon 代次、确认策略和执行阶段。联网前登记执行者的受管身份，发布前写目标意图，安装提交后与所属 home 的显式 pending 对账。`install.json` 是安装事实。`ready_to_restart` 释放文件锁并保留手动占用，其他 home 只得忙；本 home 的定时、补试、CLI 和任何延迟 apply 也必须取锁复查归属与许可。不得靠超时抢占或清理。
- 预览、实际停机前、替代启动前及启动核销均核同一安装身份、实际工具存在及归属、回执代次、轨道、完整版本与摘要，并分别核对预期旧或新 daemon 代次。发现卸载、替换或同版异摘要重装即使旧许可失效；能证实替换时标记旧任务失效，无法证明归属时保留现场并转本机诊断。需要结束暂缓或清理失效占用时，按下段显式操作。
- 「稍后重启」保留任务。设置页引导用户用拟新增的本机 `mobe daemon upgrade cancel` 显式取消待重启并释放占用。该命令由 CLI 调 `core/app/updates` 的结算逻辑，向当前 home 的操作者说明已装 wheel 保留、当前 daemon 不重启、今后正常启动将采用届时有效安装。确认后按固定锁序核任务及回执，在 home 锁内先持久记录取消、作废所有预览和许可，再只释放匹配的安装级占用。已有核销证据则按核销结算；已发停机或退出未判定时拒绝取消，先对账。取消记录优先于未清的显式 pending，定时、补试和 CLI apply 都不能接手旧任务。下一次独立安装可在持锁下归档已取消的记录，另建任务。释放后其他 home 可以独立更新或换轨。
- 所属 home 已不存在或安装已替换时，同一命令的显式 `--orphaned` 诊断路径由本机操作者确认清理。`core/app/updates` 须核实旧占用的标识、执行者已结束、无未决停机、旧 home 已不存在或安装身份已明确替换。记录旧任务终止后只释放该占用，保留可访问的旧证据，不写新安装的回执或 pending。任一归属未知就保持占用，输出所缺证据与诊断路径。重入按同一任务幂等，禁止把删锁文件当作释放。

### 只有一个安装器

1. 复用调度的 `_child_environment`、daemon 代理快照、固定解释器与隐藏 `daemon upgrade run --json` 的解析和执行外壳；手动、正常受管定时与受管补试三种派生统一固定使用 `mobe daemon upgrade run --managed-attempt-id <attemptId> --json`，不得回退或改写为无此选项的 `run`。手动的 `attemptId` 是服务端创建的 `jobId`，定时和补试使用 `RetryJournal` 已登记的 `runId`，登记不可用则不派生。旧 CLI 必须在参数解析期以未知选项拒绝，不能进入业务动作；支持版只在选项、真实受管标记与私有登记同时匹配时进入受管执行，受管标记存在而选项缺失或不匹配也须在业务动作前拒绝。支持版在共用执行函数前核对私有任务或调度 attempt、来源与安装身份，取得单飞锁并登记执行者后才允许联网。该选项只用于关联，不是授权凭据；手动任务仅凭私有任务跳过自动开关，调度与补试仍核自动开关及预约。为受管子进程增加受理回执，采用受控父子通道通知受理与进度，子进程负责原子写快照。断开 GUI 不取消安装。模式、文件路径、URL 或环境内容均不能由 GUI 自报，`core` 不导入 CLI、GUI 或 Typer。外部非受管旧定时器仍调用无选项的 `run --json`，只能走下述 daemon 触发分支，与三种受管派生分开。
2. [升级命令](../../src/mobe/cli/commands/upgrade/commands.py)复用 `_perform_upgrade_and_report` → `_perform_upgrade(force=False, allow_downgrade=False, restart=False, awaiting_confirmation=True)`。在同一次 `_resolve_channel_target` / `channel_decision` 内重读真实安装、轨道和平台清单，核前置条件和运行代次。仅 `upgrade` 继续。`current` 仍须查 pending，`downgrade` 保留新版。确认旧 daemon 身份和 `uv_tool_dir_guard` 后才允许发布。`before is None` 时现有分支可能不写 pending，手动路径须在提交前拒绝无法识别的旧代次。
3. [安装函数](../../src/mobe/cli/commands/common/pending_restart.py#L155-L192) `_install_channel_wheel` 继续使用 `staging_directory`、[download_wheel](../../src/mobe/core/app/updates/channel.py)、`_run_uv_install`、`staging.activate` 和 `_record_install`。向原函数注入阶段回调，不解析日志、不另下一个包。`--no-restart` 单独使用不能保证写 pending。下载和 uv 暂存在安装锁外。`_install_channel_wheel` 在安装锁内复核回执，随后 `activate` [依次自检暂存入口与切换后的活动入口](../../src/mobe/core/app/updates/staging.py#L759-L768)。每个入口的[自检](../../src/mobe/core/app/updates/staging.py#L632-L655)只做[本机版本命令](../../src/mobe/cli/commands/meta/commands.py#L65-L74) `mobe version --json`（[默认 30 秒](../../src/mobe/core/app/autoupdate/alert.py#L304-L328)）及原生库导入（60 秒）；此例外不得包含 daemon 启动、IPC 或取得上述锁的操作。超时须收束自检进程后按发布失败处理。安装锁持到 `install.json` 原子替换提交，或失败后回滚或保全备份。切换后自检失败沿用 [提交前回滚](../../src/mobe/core/app/updates/staging.py#L729-L747)，换轨和启动核销均不得在提交前把候选视为有效安装。
4. 在所属 home 用独立私有文件 `autoupdate-explicit-pending-restart.json` 保存显式 pending，格式含修订、`jobId`、`restartPolicy=explicit`、安装身份和回执代次，保留 `before/track/version/wheel/sha256/resolved/installedAt`，其中 `before` 必含旧 epoch。显式记录绝不写入、映射或回退到旧 `autoupdate-pending-restart.json`。发布前须在 home 锁内确认没有未了的旧 pending，有则按旧协议先处理，旧文件不可读或无从判定时拒绝发布。基线 [pending 读取器](../../src/mobe/core/app/updates/pending.py#L14-L45)只认旧文件，旧[定时尾段](../../src/mobe/cli/commands/upgrade/auto_restart.py#L55-L68)据此决定是否派生。旧[公开 apply](../../src/mobe/cli/commands/upgrade/autoupdate.py#L274-L325)无旧 pending 时不会读取显式记录，也不会由显式 pending 触发停启、替代启动或核销，但仍会经 `_run_upgrade_steps` 尝试 `upgrade.steps.run({apply:true})` 写请求；daemon 可用且接受时可执行可重复迁移并写步骤标记，零重启不等于零写入。残留旧定时器的非受管 `run --json` [只提交调度触发](../../src/mobe/cli/commands/upgrade/autoupdate.py#L393-L427)，支持协议的 daemon 按安装占用拦截。手动安装写入并读回后跳过定时尾段。后台只认明确归属调度的 pending，活动完整且无在途回合、无排队消息才切换；遇忙、活动未知或手动占用即跳过。后台派生 apply 前释放父锁，子进程重取并复查预期任务和空闲。自动任务已在进行时显示后台正在更新，不能转成手动或承诺已暂缓。
5. 手动发布的最低门槛是运行中的 daemon、安装/停机执行者、目标解释器上的专用显式入口和新 daemon 均支持上述显式 pending 格式及单飞、许可和启动核销协议。通过受信的本地构建能力与暂存候选核验，不能只比较显示版本或由客户端声明。发布前还须确认共享安装下未参与协议的旧定时器已停用、旧 daemon 或残留 apply 不会执行，已派生的旧执行者已退出。不能证明时拒绝发布。已兼容但迟到的 apply 也必须取锁复核，旧任务、未知格式或无许可即退出。专用入口与独立文件还保护发布后被外部替换的窗口，见重启派生规则。

## daemon-request 契约

[现有契约](../../contract/daemon-request/README.md)中的 `autoupdate.status` 是调度状态，`pending` 代表调度预约。`daemon.status` 提供运行版本，`autoupdate.check` 继续以十秒预算返回 `currentVersion/availableVersion/track/availableDecision`。不扩充自由结构的 `lastRun` 来传进度。`daemon.restart`、`autoupdate.history` 在此基线仅声明，不作为实现依赖。`autoupdate.trigger` 保持 `http_exposed=False`。

新增下表四个 unary 方法，owner 为 `daemon.autoupdate`，audience 仅 `local-operator`。所有对象关闭额外键，列出的字段必填，`?` 表示值可为 null。版本为非空完整构建字符串，轨道为 `stable | nightly | internal`。ID 为不透明非空字符串，时间为 Unix 毫秒非负整数。读方法 `mutates=false, retry=safe`，写方法 `mutates=true, retry=never`，幂等策略同 retry，scope 为各自方法名。普通方法 `confirmation=none`。RPC 预算各 5 秒，只覆盖受理或读取。

| 方法 | 参数 | 结果与语义 |
| --- | --- | --- |
| `autoupdate.install` 写 | `{expectedTrack, expectedCurrentVersion, expectedAvailableVersion}`，末项为 `string?` | `{jobId}`，单飞成功且任务已持久登记为 `checking` 才返回。一次点击查装传 null，已查出新版传展示值。三个值只作相等比较，不能选择来源或版本。 |
| `autoupdate.progress` 读 | `{}` | 当前 home 的 `Snapshot`，无记录返回 `idle`。不访问更新源、不写文件、不启动任何任务，可在刷新、丢回包、重开页面时找回任务。 |
| `autoupdate.apply.preview` 读 | `{jobId}` | `{operationId, expiresAt, summary, jobId, targetVersion, activity}`，`summary` 为非空安全摘要。仅针对可核实的本机手动 pending。`confirmation=preview`，无重启副作用。 |
| `autoupdate.apply` 写 | `{operationId}` | `{jobId, accepted:true}` 表示确认已登记，尚未证明重启。`confirmation=execute`，`preview_of=autoupdate.apply.preview`。禁止附加 `force`、`yes` 或目标覆盖。 |

`expectedTrack` 为轨道枚举，`expectedCurrentVersion` 为运行版本字符串。`jobId` 标识整次任务，`operationId` 只标识一次重启预览，二者不可互换。`Snapshot` 是下列字段的封闭对象。每次只返回一份一致快照，正在处理或待确认的任务优先于最近终态。调度记录不顶掉未完成的手动结果。未拿到 `jobId` 就断线时只显示当前任务实况，无法关联时保留「上次提交结果未知」，不将别的窗口或调度的结果归给这次点击。

| 字段 | 类型与约束 |
| --- | --- |
| `jobId`, `source`, `revision`, `updatedAt` | `string?`、`manual`、`scheduled` 或 null、非负整数、毫秒或 null。空闲为 null、null、0、null。每个任务从 1 开始，阶段和结果原子递增。 |
| `phase` | `idle`、`checking`、`downloading`、`verifying`、`staging`、`installing`、`ready_to_restart`、`restarting`、`up_to_date`、`failed`、`cancelled`。 |
| `track`, `runningVersion`, `installedVersion`, `targetVersion` | 轨道或 null，后三者为 `string?`。分别取当前进程、有效安装回执和本次候选。无法证明则为 null，不能彼此代填。 |
| `decision`, `restartRequired`, `restartPolicy` | 决策为 `upgrade`、`current`、`downgrade` 或 null。重启需求为 `boolean?`，策略为 `explicit`、`when_idle` 或 null。未判清是否要重启用 null。只有显式策略的手动任务可发起本确认。 |
| `activity` | `Activity?`。待重启时每次新采样，采样有自己的 `observedAt`，不靠阶段修订号更新计数。其他阶段为 null。 |
| `failureCode`, `failedPhase` | 仅失败时非空，分别为下文枚举与出错的非终态阶段。其他时候均为 null。 |

`Activity = {observedAt, activeAgents, activeSessions, activeTurns, pendingCount, complete, queuedMessagesDurable}`。计数为非负整数或 null，`complete` 为布尔，`queuedMessagesDurable` 为 `boolean?`，队列确认为空时为 true。缺证据的项显示「未知」，禁止补零。`activeTurns` 是可核实的在途回合数，`activeAgents` 可以包含只有排队消息的 Agent，界面分别标明。安全投影只出汇总，不出会话名、Agent 标识、消息、原始回执、路径、URL、代理、异常或子进程输出。

### 阶段与错误

- `idle → checking → downloading → verifying → staging → installing → ready_to_restart → restarting → up_to_date`。`checking` 从子进程核安装与解析清单开始，`downloading` 从请求 wheel 开始，边读边算 SHA-256，EOF 后实际比较摘要时才是 `verifying`。`staging` 对应私有 uv 安装，`installing` 对应候选验证、切换、回执与 pending 落盘。写完且核对通过才可报待重启。短阶段可以被轮询跳过，不补动画、百分比、估计时间或假进度条。
- 查无升级且无 pending，`checking → up_to_date`，低版分支以 `decision=downgrade` 显示「保留当前版本」。同版且存在有效手动 pending 时优先对账，无需再次下载。任一执行阶段可到 `failed`。拒绝确认或预览过期留在待重启。已受理后只有证明尚未发停机或退出请求未被接受、原代次仍在服务且 pending 相同，才可回到待确认，须重新预览。显式取消后投影 `cancelled`，保留所读运行和安装版本，`restartRequired` 继续反映能核实的版本状态。历史取消任务不得恢复成待确认或报成功。
- 准入与参数错误用 `METHOD_NOT_FOUND`（被过滤）、`CALLER_NOT_AUTHORIZED`（非同用户页面）、`LOCAL_OPERATOR_REQUIRED`（来源不符）、`INVALID_ARGUMENT`（形状错误或跨窗执行）、`DAEMON_NOT_READY`、`DAEMON_RESTORING`。安装类型不支持用 `UNSUPPORTED_CAPABILITY`。锁或任务冲突用 `OPERATION_IN_PROGRESS`，补读状态，不排队。前置条件已改变用 `PREVIEW_STALE`。资源不可读或无法安全启动用 `SERVICE_UNAVAILABLE`，内部未分类错误用 `DAEMON_ERROR`。
- 预览和执行另声明 `PREVIEW_UNKNOWN`、`PREVIEW_EXPIRED`、`PREVIEW_STALE`、`RATE_LIMITED`。活动不完整或不能证明排队消息可恢复时返回 `SERVICE_UNAVAILABLE`。完整活动集合或任务前置条件变化时返回 `PREVIEW_STALE`，重新预览；仅 `observedAt` 更新不使预览失效。写入已可能受理却无法证明结果用 `SUBMIT_OUTCOME_UNKNOWN`。连接断开也按未知处理。只补读，不重放写入。方法的 `errors` 与示例须列出实际可达码，未声明的内部信息不透传。
- 受理后用 `failureCode`，不把 CLI 本地码直接充作线路异常。`CHECK_FAILED`、`TARGET_CHANGED` 重新检查，`DOWNLOAD_FAILED`、`VERIFY_FAILED` 结束本次并提示核验来源后手动重试，`STAGE_FAILED`、`INSTALL_FAILED` 检查安装环境，`INTERRUPTED` 先对账，`RECOVERY_REQUIRED` 走本机诊断，`RESTART_FAILED`、`VERSION_MISMATCH` 依下节处理。失败不触发自动强装、降级或无限重试。

## 重启确认、断线与恢复

1. **实时核对影响**。更新页在任务活跃及确认框打开时每秒至多一次 `progress`，单请求在途，切后台暂停，恢复立即补读。预览显示「将从 A 切换到 B，后台服务将重启，界面会短暂断开」，并显示活跃 Agent、会话、在途回合和排队消息数。`top.snapshot` 的 `openTurnStartedAtMs/pendingCount` 与 `ps.connectors[].inFlight` 只提供部分证据。daemon 在 actor turn 外从这些投影的源、受管 worker 投递和交互成员终端的当前代次活动记录汇总，覆盖主 Agent 及交互成员，核对排队消息的持久化提交及重启后恢复保证。Agent 按有工作或排队的 actor 去重，会话按在途会话的稳定标识去重，回合按所属代次和稳定回合标识去重。连接数、进程数或历史对话数不能代替这些计数。[KP-427](../reference/known-problems.md) 记录既有自动路径的交互回合漏报；新确认需完整证据，无法关联、代次不齐、读取失败或采样超过 3 秒即 `complete=false`。
2. **手动按活动确认**。下表仅用于这个安装任务。后台仍严格空闲才切换。「稍后重启」、关闭、Esc、离页只丢弃本窗预览，手动占用及确认要求继续有效；窗口重开或定时空闲都不代为同意。用户另行正常停止并启动后台服务时，匹配目标的自然启动也走同一核销。GUI 关窗不会停止后台服务。「立即重启更新」只重启后台服务并重连界面，原生壳不退出或替换。需要结束暂缓时用前述显式取消。
3. **绑定所见活动**。复用 [preview 协议](../../src/mobe/core/edge/api/request_catalog/preview.py)，30 秒有效，绑定 caller、method、paramsDigest、expiry、daemon epoch、账号、home、本窗会话、jobId、pending 完整指纹及服务端的活动集合快照。快照含活动代次、稳定的 Agent / 会话 / 回合标识及已证实可恢复的队列范围，由 daemon 保留，仅投影计数。完整且新鲜的相同集合可继续确认，仅刷新 `observedAt` 不使许可失效；集合变化（含同数换人）或过期均需新预览和重新确认。只接受本窗 `operationId`，同一任务原子领取一次。执行器先冻结新回合、投递和交互工作的准入，再复核完整活动、队列持久性及目标。无法建立保护、状态未知或集合已变即中止，本次许可不可重用。已明确确认的在途集合可进入优雅停机，无适用于其他任务的 `force` 或 `yes`。

| 活动状态 | 用户操作 |
| --- | --- |
| 空闲，或只有已持久化且确认重启后可恢复的排队消息 | 显示保留的排队消息数，可直接在确认框选「立即重启更新」或「稍后重启」。 |
| 有可核实的在途 Agent 回合，排队消息均可恢复 | 展示精确的在途回合、涉及 Agent 和会话数，明确正在回答的回合（包括主 Agent）可能被中断。选择立即重启后须在当前预览上第二次明确确认「立即优雅重启」，也可选稍后。只有这次明确确认发出 `autoupdate.apply`。 |
| 活动未知、证据不全或排队消息不能证明可恢复 | 禁用重启，拒发可执行许可。提示用 `mobe daemon status --json`、`mobe doctor --json` 检查未就绪或不可识别的工作源，恢复相关 Agent 或服务后重新预览；也可稍后或显式取消。 |

### 安全停机与替代启动

保存任务、目标与一次性执行意图后返回受理。复用 [`spawn_pending_restart` 的脱离派生方式](../../src/mobe/core/app/updates/installation.py#L357-L374)，显式 effect 固定调用磁盘解释器的隐藏入口 `mobe daemon upgrade apply-explicit --job-id <jobId> --json`。旧 CLI 必须在命令解析时以未知子命令拒绝，进入不了业务动作。即使确认复核后至子进程加载前被换成同版异摘要旧构建，也绝不回退到公开 `apply`。内部入口在共用 `_restart_daemon_onto_install` 的显式分支前重取单飞锁，核对私有执行意图、任务、目标指纹、旧进程身份与代次、准入保护及有效许可。`jobId` 仅用于关联。公开 apply 及旧定时器只能读旧文件，支持协议的公开 apply 遇显式占用须拒绝。旧入口拒绝、入口不受支持或安装指纹改变时，停机和核销均为零；保留显式记录、安装占用和结果供诊断。若证实未请求退出，可解除准入保护。经归属复核前不签发新许可。

停机动作本身通过有代次和许可约束的本机停机路径，在旧 daemon 接受退出时原子复核并消费许可，同时保留可对账的停机意图。仅在派生前校验不足。无法保证有界优雅退出、监督器交接或阻止替代实例抢先启动的平台，须在发停机前拒绝。手动分支不得落回[普通重启的残留后继续启动分支](../../src/mobe/cli/commands/common/pending_restart.py#L429-L489)，也不得用 `launchctl kickstart -k`、信号升级或强杀 Agent。

| 持久交接状态 | 行为与恢复 |
| --- | --- |
| 尚未发停机 | 派生失败、许可过期或平台不支持时，若仍能核实原代次在服务且未收到退出请求，则撤销许可、解除准入保护，留 pending，重新预览后可重试。 |
| 已请求退出或请求可能送达，退出未知 | 请求发出前先持久登记可能送达，丢回包、超时、`DAEMON_STOP_SURVIVOR` 与执行者失联均按未知处理。保留保护、任务及证据，不承诺旧服务继续，不启动替代实例，不重发停机。有界核对旧进程身份与监督归属；证实请求未被接受且旧代次仍服务才可回到上一态。其余先诊断，可能的迟退纳入对账。 |
| 已证实退出 | 用受管的进程退出证据与监督归属确认旧代次已退且无替代实例在途。再次核安装身份、工具、回执和交接意图，按锁序先持久登记本次启动尝试的唯一 nonce 与监督归属，释放内层锁后由获准的监督器或已支持的本机路径按该身份启动一次。带登记但派生结果不明也视为在途待查。监督归属、安装或工具已变化就保留证据并停止交接。 |
| 替代启动失败 | 旧代次已退且替代启动经证据判定失败时，保留 pending 和失败原因，给出有界本机恢复路径。启动结果本身不明时先核实际实例及监督器，禁止重复派生。只有确认无存活或在途实例、安装身份有效且监督归属可用，用户才可明确授权恢复启动。 |

首次替代启动 A 已登记但未持久写入核销证据时，若 A 已到 `serving` 后退出，也按「替代启动失败」处理。获准恢复者先取得单飞锁、安装锁和 home 锁，重读任务、安装指纹和证据，确认旧代次与 A 均已退出、原派生者不会再执行、监督归属一致且不会补发 A、没有存活或在途实例。无证据时在同一次原子状态提交结束 A、使其 nonce 失效，并登记新的 B；释放内层锁后才派生 B。新的启动核销须匹配 B 的 nonce 和实际 epoch，A 的迟到结果一律拒收。未知或 A 尚存活时保留 A，由 A 的同代次启动 effect 补核销。若 A 已写证据，保持原核销代次，只按该证据补齐快照和结算；获准启动的后继须核实自身的安装和服务身份，无权改写原证据。

### 恢复连接与启动核销

收到受理或写回包丢失时保留目标和 jobId，显示「正在重启，等待重新连接」或「正在核对更新结果」。由获准的连接所有者 `retire()` 旧连接，取消旧读，按 1、2、4、8 秒后最多每 8 秒重试，前台累计 120 秒后停止并提供「重新连接」。同目标重做 `page.open` 和目录，核对账号、home、代次及能力，失败握手、撤权、身份变化立即停止并清空旧视图。旧窗口迟到的请求、不同任务和更低修订不得覆盖当前状态。重连后重读 `daemon.status`、`autoupdate.status`、`progress`，必要时读 `upgrade.steps.status`，无需页面流。握手不兼容提示更新桌面客户端。刷新或重开也从 daemon 恢复。

1. **`serving`**：新进程可响应服务探活，只证明进程已经提供服务。进程启动路径是显式任务唯一核销者，包括自然启动。复用 `running_target_matches` 和 [`reconcile_serving_restart`](../../src/mobe/core/app/autoupdate/__init__.py#L536-L563) 的比对入口，显式分支验证安装身份、实际工具、回执代次及摘要、完整版本（含 `+g<sha>`）和与旧 epoch 不同的当前 epoch。登记过替代启动时只认可当前有效的启动 nonce 及对应的 epoch。自然启动只在没有登记的替代启动且能证实旧代次已退、没有替代实例在途时，用当前受管启动身份及 epoch 核销。新显式记录不允许 PID 回退。
2. **`reconciled`**：新进程按 `installation_lock` → `restart_state_lock` 取锁。在 home 锁内复读同一显式 pending、确认未取消，先原子持久写入包含 jobId、pending 指纹、安装身份、回执代次、摘要、目标、启动 nonce 和新旧 epoch 的核销证据，再按指纹清除该 pending，持久化核销后的 home 快照。证据写失败就保留 pending；已写证据未清理时重试同一提交；已清但快照未落盘时由启动核销根据同一证据补齐。再次崩溃后的继任进程可复用先前的持久证据，但须重新核实当前进程在同一安装及目标上服务，保留证据内原核销代次。apply 和通用 restart 只观察此结果，不独立清除显式任务或写成功证据。启动核销不取单飞锁，apply 不得持内层锁等新服务。

启动路径在发布 `serving` 后投递本进程、同任务同 epoch 的核销 effect。基线[启动点](../../src/mobe/core/app/application/startup.py#L821-L828)只尝试一次，失败只记日志，[安装锁](../../src/mobe/core/app/updates/receipt.py#L201-L206)不等待，旧核销在无旧 pending 时直接返回。显式 effect 遇暂时锁冲突或落盘失败时，释放所有锁后按 1、2、4、8 秒间隔重试，含首次最多五次、累计最多 30 秒。每次复读身份和任务，匹配失败立即停止。超限后保留记录与诊断，不自动重启或无限补做。若仍是同一服务代次，可由本机操作者显式要求该启动路径再执行一轮有界核销。若进程退出，则按启动接替规则或沿已写证据恢复。所有等待在 actor turn 外。

自然启动早于显式 pending 补写时，启动 effect 从本 home 的安装占用和发布意图区分「待补写」与「无任务」，在本代次登记待核销任务，发起独立的发布对账 effect。对账者持单飞锁补写并读回后释放所持锁，按 home、任务和目标通知当前启动路径复查。以持久 pending 为待处理事实，启动路径按同一有界节奏复读；补写完成通知须等所属 daemon 确认已投递核销，未确认按有界节奏补送，重复通知按任务及 epoch 合并。待补写的复读额度与 pending 可读后核销的额度各只启动一次，即使补写前的复读额度已用完，补写完成仍可唤醒同一代次。通知、读取均耗尽时保留 pending，由后续启动或获准的本机同代次补核销接续。进程换代时由新启动路径重新核实。对账者不代写核销，`progress` 不触发任一 effect。

**安装级结算**。持单飞锁的执行者，或其退出后取得单飞锁的恢复者，按完整锁序读 home 核销证据与结果，并只释放匹配的安装级占用。自然启动按同一协议先完成 home 核销，释放内层锁后再由独立恢复执行结算。已清 pending 但占用未释放时重做结算，不能凭记录消失、超时或 `serving` 清账。目标已被外部替换时按失效诊断处理，不能把旧任务核销写入新安装。

**前端可报成功**。同一连接代次读回同一 jobId 已 `reconciled` 且安装级结算完成的终态 `up_to_date`、`restartRequired=false`，同时 `daemon.status.version = installedVersion = targetVersion`，才报「已更新到 B」。升级步骤尚未完成单独提示修复。断线、进程退出码、pending 消失或仅 CLI 版本变化均不足以报成功。

### 发布前占用与发布中断对账

手动安装执行者退出时，由所属 daemon 的子进程完成处理投递对账 effect。所属 daemon 恢复时从持久占用投递同一 effect；下一次安装、换轨或 apply 取得单飞锁发现遗留占用时，也可在自身请求执行器对账。跨 home 只在能核验并访问原记录时替其对账，结果仍归原 home。原任务尚存活、取锁失败或证据暂缺时返回忙或诊断；可在受管进程退出事件或下一次写操作重查。手动任务独立于 [RetryJournal 的调度恢复](../../src/mobe/core/app/autoupdate/retry.py#L134-L164)，不补试下载，不修改调度记录。

对账者按单飞锁 → 安装锁 → 所属 home 锁重读占用和进度。联网前登记包含受管执行者身份；后续启动暂存或可能发布的子进程前登记启动意图和受管身份，未确认派生结果也计入待查。确认原执行者及可能暂存或发布的子进程均已结束或确定未启动，原工具和回执指纹未变，且无发布或停机意图、无待重启记录，才认定为发布前中断。仅持单飞锁、PID 消失或运行时限到达均不足为证。保留可靠证据前不清理私有暂存或释放占用。

符合上述条件且尚未有终态时，先在所属 home 按任务及代次原子持久化 `phase=failed`、`failureCode=INTERRUPTED`，`failedPhase` 为最后持久记录的非终态阶段，再只释放匹配的安装级占用。查无升级且无 pending 时落 `up_to_date`（含保留当前版本的低版结果），前置条件或展示目标变化落 `TARGET_CHANGED`，发布前查新、下载、校验、暂存等失败按实际阶段落相应失败码。正常结束由持单飞锁的执行者按同一锁序先记终态再释放，确认不再有可能发布的子进程及未了意图。若原执行者在记终态后、释放前退出，由对账者复核同一终态与原安装证据后只补做释放，保持已记录的结果。落盘失败、归属不明或状态矛盾时保留占用，不把已发布待重启的任务按发布前终态清理。释放后新的写请求可继续按自身条件受理，其他 home 不继承旧任务。

| 中断点 | 保留状态与恢复动作 |
| --- | --- |
| 联网、下载或私有暂存中退出 | 按上述证据落 `INTERRUPTED` 再释放。确认本任务私有暂存已无使用者后才清理；子进程仍在或身份不明时保留。 |
| 已写发布意图，随后切换异常或崩溃 | 沿用 `staging.activate` 的异常回滚。回滚失败保留原工具备份，提示恢复，不声称已回退。执行者及相关子进程确认结束后，由对账者在固定锁序内核预写意图、实际工具、旧代次、原回执与目标摘要。证实未提交或完整回滚到原安装且未停机时，沿用已落失败终态或记 `INTERRUPTED`，再释放匹配占用。损坏、混合状态或归属未知时留现场和占用，转 `RECOVERY_REQUIRED`。 |
| 已提交安装但未写显式 pending | 对账者在同一锁序内唯一确认目标工具、同一安装、回执与摘要、任务和旧代次后补写显式 pending，并按自然启动规则通知所属 home 的服务。保留待确认占用。 |
| 已提交但停启无法完成 | 保留 pending 和已安装新版，按上表区分尚未发停机、退出未知、已证退出与替代启动失败。用 `mobe daemon upgrade status --json`、`mobe daemon status --json`、`mobe doctor --json` 核对任务、服务与安装归属。仅证实旧代次正常服务且未进入停机时提示重新确认。 |
| 无法重连、版本不符或恢复失败 | 前端超时标记「结果未知」，后端核实失败才报失败。显示预期与实读值和诊断入口。保留任务证据，禁止自动循环重启、覆盖安装或降级。需要修复时说明影响，由用户明确同意后使用 `mobe doctor --fix` 或原安装方式恢复。提交后的旧目录不保证存在。 |

## 实施切片图

```text
Phase 1  本机 daemon / wheel
  Slice 1  单飞预约 → 共用 CLI 子进程 → 持久快照与安全 apply
           页面准入 → 四个 MethodSpec 与示例 → 契约和生成客户端
                                    ↓ 同一份生成类型与示例
  前置     统一接入线独立交付并获准使用 desktop-direct 本机 IPC
  Slice 2  消费 BackendConnection → 设置页 → 进度、确认与回读
                                    ↓ 安装版端到端验收
           交付本机桌面立即更新

Phase 2  独立交付 macOS .app 暂存包生产者 → 壳下次启动复验替换
```

**Slice 1 交付边界**。`core/app/{autoupdate,updates,operations}` 与 CLI 升级、pending 和安全停止共用代码负责执行及活动准入。`core/edge/api/{ports,ipc,request_catalog}`、kernel 页面投影和旧宿主过滤负责授权与契约。同步 `contract/daemon-request/README.md`，按 `scripts/ci/architecture-review-generated.json` 由 `dump_daemon_openapi.py --write`、`dump_daemon_request_declarations.py --write` 和 `node gui/scripts/generate-reference-client.mjs` 生成 OpenAPI、声明、客户端及 Contract Mock。重跑 `--check`，检查契约差异和 actor 等待账本。此片不写设置视图。

Slice 1 先写失败用例再实现，并分组核验：

- **接入**。旧安装版壳配 Slice 1 的 `autoupdate.check` 保持可用，本机 IPC 查新仍通过。保持 [`test_update_settings_http.py`](../../tests/integration/request_http/maintenance/test_update_settings_http.py) 的失败后重查正例。验证桌面直连同窗调用和跨窗拒绝，旧 HTTP、普通 v1 拒绝四法，配对与受邀 HTTPS 拒绝五法。拒绝用例同时验证适用的目录、直调及零业务派发。
- **安装与兼容**。自动开关关闭、定时与手动同时到达、跨 home、暂缓后跨 home 换轨、同版低版、摘要不符、损坏回执、卸载、同版异摘要重装、旧执行者未退出和兼容 apply 迟到。覆盖换轨与自动开关组合写、显式取消后重开和其他 home 释放、旧 home 消失的显式清理，以及发布至写 pending 的中断恢复。
- **受管安装派生与替换窗口**。分别在父进程完成安装、任务或调度检查之后、子进程加载 CLI 之前，将磁盘安装换成版本字符串相同但摘要不同、不认识 `--managed-attempt-id` 的基线构建。保留真实 `AUTOUPDATE_CHILD_ENV=1`、对应触发及定时/补试的 `runId` 环境，自动升级开启、脚本安装有效并提供可升级清单。让手动、正常受管定时和受管补试父进程分别实际派生旧 CLI，三次都观察到参数解析拒绝且无回退到无选项 `run`；清单请求、wheel 下载、uv 安装、旧 pending 创建或修改、本次 attempt 的 `lastRun` 写入、停机和替代启动均为零。父端按派生失败结算并回收对应预约或安装占用，保留诊断，随后兼容任务可重新取得。兼容构建上的手动、正常受管定时和补试正例分别在隔离环境完成私有任务或调度校验、持锁、安装及结果流程；无选项的非受管旧 `run --json` 仍只提交 `autoupdate.trigger`，不能伪装成受管子进程或接手手动任务。
- **旧入口与替换窗口**。确认复核通过后、显式重启子进程加载前，将安装换成版本字符串相同但摘要不同、没有 `apply-explicit` 的基线构建。确认确实启动了旧 CLI，看到未知子命令拒绝且未退到公开 `apply`，停机、替代启动及核销均为零，显式 pending 与占用仍可诊断。另用同一旧构建在只有显式 pending、没有旧 pending 时主动调用公开 `apply`，作为独立用例观察到 `upgrade.steps.run` 参数为 `{apply:true}` 的写请求；显式记录不得进入旧 pending 路径，停启和核销仍为零，但不得据此断言迁移或步骤标记写入为零，须记录 daemon 实际接受的步骤结果。解析拒绝与公开 apply 的迁移请求分别取证，不能相互替代；另外保留仅有既有自动 pending 的旧公开 apply 与旧定时尾段正例。
- **发布前崩溃和终态占用**。分别在登记后尚未联网、下载中、暂存中断开执行者。暂存子进程仍在或派生结果未知时保持占用；确认执行者及子进程退出、原安装未变且无意图后，由退出 effect、启动恢复或下一写请求落 `INTERRUPTED` 再释放。注入终态写失败和写成功后再次崩溃，分别验证保留和幂等补释放；验证同版、低版、目标变化及发布前失败均先持久记结果。第二个 home 释放前只能读到忙，释放后可独立升级或换轨，无需等待超时。
- **发布锁与回滚**。切换后在活动入口自检阻塞时并发换轨和新进程启动核销，验证均看不到半提交的安装，自检不取相关锁，启动核销的冲突只触发锁外重试。分别注入自检失败与超时，验证原入口恢复、原回执未改、无显式 pending 或成功核销；回滚失败则保留备份。另验自检通过后才提交，换轨与核销按既有占用与锁序完成或拒绝，无互等。
- **确认与停机**。空闲常驻、仅持久积压、在途二次确认、同数换人、仅 `observedAt` 刷新、交互未知、确认后新增回合、旧预览与并发 apply。验证不支持的平台在停机前拒绝，派生失败可恢复准入，停机后迟退、残留进程、监督器换代或卸载、子进程失联及启动结果未知均不盲启、不误报。
- **核销与接替**。首次锁冲突和写证据失败时让 A 持续服务，验证同一 epoch 有界补做，仅写入一份证据；耗尽时保留 pending 和诊断，`progress` 不触发补做。在 A 提供服务但写证据前退出的窗口，验证未经授权或 A 尚未确认退出时不能派生 B；证明退出及监督归属并获准后先结束 A、登记 B，再启动 B。注入迟到的 A 回包和相同版本但身份不符的实例均拒收。A 已落证据时验证写后未清、清后未更新快照或未释放占用，以及恢复中再次崩溃，继任者维持 A 的核销代次。安排自然启动早于 pending 补写（含补写后的首个通知丢失），验证同代次复核后才可核销。验证 `serving` 单独不产生成功，apply 和通用 restart 不清手动 pending。

**Slice 2 交付边界**。仅消费统一接入线已经获准的 `BackendConnection` 的调用、目录和重连能力。`gui/src/app` 装配设置路由，`features/settings/impl/api/device-apis.ts` 接生成客户端，`updates/` 的 controller、view-model、`UpdatesView.tsx` 负责轮询、状态投影及可访问确认框。缺连接能力时交付受阻。缺方法、缺写权限或不兼容时，继续展示当前连接仍可用的功能。单测覆盖只读与一键入口、开发安装、乱序回包、短阶段跳过、后台恢复、三态确认、暂缓后重开、未知结果、重连和远程隐藏。用已接入 desktop-direct 的真实安装版验证关闭自动升级仍能更新、稍后跨定时周期不被应用、本窗确认后同目标跨版重连，以及完成核销和结算后才显示成功。按平台独立签收，mock 不作为安装版证据。

**Phase 2 独立交付**。按 [macOS 桌面应用升级决定](../reference/decisions.md#d-desktop-app-auto-update)补同构建原生包下载、校验和 `app-update/pending.json` 生产者，由[启动器](../../clients/native/launcher/src/app_update/mod.rs)下次启动时复验替换。运行时不退出、不替换、不首装，失败保留旧包，单独验签与真机恢复。Phase 1 不等待此项，不把 wheel 成功显示为 `.app` 已更新。

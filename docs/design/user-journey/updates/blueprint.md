# 更新与发布轨道：服务蓝图

当前状态：部分实现（#3317 已交付只读查新。未实现：[本机桌面立即更新](../../../reference/decisions.md#d-gui-immediate-update)及下列其余待实施项）

> 草稿，待负责人与瑞华核对（#1561），编号前缀 UP，与[产品旅程](journey.md)逐步对应。按[旅程写法](../README.md#用户旅程的写法)与 [Agent 配置蓝图](../agent-config/blueprint.md)改写，保留原有编号。本文不改变已上线行为，实现另开 `impl` 议题。

## 已定事项

1. **UP-Q3（已定 2026-12-21，[d-phone-behind-readonly](../../../reference/decisions.md#d-phone-behind-readonly)）**　手机版本落后于电脑时，手机进入只读并显示更新横幅，不再用整页提示挡住（UP-9）。2026-12-24 起只用于协议不通的情况；协议相通时只停用不相容的操作（[d-phone-incompatible-only](../../../reference/decisions.md#d-phone-incompatible-only)）。电脑版本落后于手机时不在本裁定内，仍按今天的提示。

2. **UP-Q2（已定 2027-01-01，[d-gui-immediate-update](../../../reference/decisions.md#d-gui-immediate-update)）**　过渡期保留受信本机 HTTP 与本机 IPC 的只读查新。desktop-direct 本机 IPC 获准接入后，桌面提供「检查并立即更新」和查新后的「立即更新」，装好后另行确认重启。GUI 不提供退回，沿用 UP-7 的命令。配对端与受邀 HTTPS 浏览器均无查新或立即更新的入口和调用权。见[设计与切片](../../gui-immediate-update-2027-01-01.md)。

## 依据

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| 三个轨道 | internal 跟随 dev，可能未过 E2E；nightly 是每日验证后的版本；stable 是正式版。安装时用 `MOBE_TRACK` 选，轨道存在安装回执，属于安装、不属于某个 home | [升级轨道指南](../../../guides/upgrade-tracks.md)；[d-installer](../../../reference/decisions.md#d-installer) |
| 三轨五端同发 | 已裁定：internal、nightly、stable 各自五端（Linux、macOS、Windows、Android、iOS）同发，绑定一个 SHA；macOS 上 install.sh 安装 CLI 后校验并安装同版本 mobe.app；doctor 新增 `app_cli_version`。只有 P1（签名环境）在做，其余未实施 | [五端同发设计](../../internal-five-platform-release-2026-12-20.md)（#1486 已合入）；[d-five-platform-release](../../../reference/decisions.md#d-five-platform-release)；#1473、#1482、#1474、#1484（均 open） |
| 自动升级后的重启 | 定时（本地 03:17、15:17）安装新 wheel 但不重启，写下 pending restart；读 `top.snapshot`，没有 `openTurnStartedAtMs` 且 `pendingCount` 为 0 时，以新解释器脱离启动 `mobe daemon upgrade apply`；忙或读不到就保留 pending，留到下一次**成功**的定时运行再判断；自动升级关闭或该次运行失败时不重试重启；交互式成员的进行中回合不在 `top` 里（KP-427） | `src/mobe/cli/commands/upgrade/auto_restart.py` 文件头；升级轨道指南「自动升级」 |
| 手动升级 | `mobe daemon upgrade` 在 CLI 进程内安装，装完立即重启，不检查有没有 Agent 在工作 | `src/mobe/cli/commands/upgrade/commands.py`、`src/mobe/cli/commands/common/pending_restart.py::_restart_daemon_onto_install` |
| 真机走查 | 2026-12-20 macOS：自动升级后 daemon 停在旧版（F3）、CLI 与 daemon 版本不一致时报错不说原因（F1）、升级输出冗长且误报 GUI 不可用（F12、F15）。F1、F2、F9、F10 由 #1459 修复，F12、F15 由 #1458 修复 | #1453、#1454（open） |
| 输出 | 升级、体检的人类输出只给结论和下一步 | [d-cli-summary-output](../../../reference/decisions.md#d-cli-summary-output) |

## 用词

产品旅程不出现系统用语。GUI、CLI 帮助文本和错误提示按下表写，右列是代码与契约中的写法。

| 产品旅程 | GUI 与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 正式版、每日版、内部版 | 更新轨道 stable / nightly / internal | `updateTrack`、回执 `track`、`autoupdate.configure` 的 `track` |
| 自动更新 | 自动升级 | `autoUpgrade`、`autoUpgradeEnabled` |
| 后台服务 | 后台服务（daemon） | daemon |
| 已装好、等待切换 | 待重启 | pending restart、`mobe daemon upgrade apply` |
| 计划更新时间 | 每日计划 | `schedule`、`nextRunAt` |
| 开发方式安装 | 开发者安装 | `installKind=developer-*` |
| 安装命令 | 安装脚本 install.sh / install.ps1 | 安装回执 `install.json` |
| 桌面 app | mobe.app（macOS）、桌面包 | 原生壳、回执 `app` 块（未实现） |
| 退回旧版本 | 降级 | `--allow-downgrade`、`declinedDowngrade` |

## 初态

| 编号 | 初态 |
| --- | --- |
| UP-S1 | 脚本安装，stable，自动升级开 |
| UP-S2 | 脚本安装，internal 或 nightly |
| UP-S3 | 开发者安装（源码 checkout 或包索引） |
| UP-S4 | macOS，同时装有 mobe.app |
| UP-S5 | 已配对手机 |

## mobe 的执行方式

「告诉 mobe」的步骤里，mobe 按公开 skill [`skills/mobe/references/setup.md`](../../../../skills/mobe/references/setup.md)「Updates and tracks」「Diagnose without changing state」调用 `mobe` 命令。该节已写明换轨道、关自动升级、升级、`doctor --fix`、daemon 重启都改变状态，只在用户同意后执行，并用读命令读回结果。确认按 [d-confirm-request](../../../reference/decisions.md#d-confirm-request)：mobe 先在对话里问，用户同意后才执行，不擅自加 `--yes`。

本旅程的特殊之处：**主 Agent 跑在 daemon 上**。凡是重启 daemon 的步骤（UP-5、UP-6、UP-7、UP-10 的部分修复），mobe 自己的回合也会被中断，重启后无法回报结果（UP-G10）。

下文错误码分两类：daemon 契约中的码，和只在 CLI 本地产生的码（标「CLI 本地」）。daemon 方法分两类：`contract/daemon-request/openapi.json` 中有 operationId 的，和只经本机 IPC、不在 HTTP 契约中的（标「仅 IPC」：`ps`、`ping`、`config.get`、`autoupdate.trigger`、`upgrade.steps.run`）。CLI 与 GUI 落到不同方法的地方记为缺口。

## 逐步对照

原草稿的编号写在每节标题后，便于对照。

### UP-1 问现在的版本（旧 UP-1）
- mobe：skill `setup.md`「Updates and tracks」；命令 `mobe version --json`（本机读取，不经 daemon）、`mobe daemon status --json`（daemon 自报版本；只凭 CLI 版本不能判定升级完成）、`mobe config get updateTrack`、`mobe daemon upgrade status --json`
- 确认：无（只读）
- daemon：GUI 读 `daemon.status`（daemon 自报 `version`）；`mobe daemon status` 读 `ps`（仅 IPC），两者不同（UP-G11）。`autoupdate.status`（轨道、开关、计划、`lastRun`）。本机应用设置可点「检查更新」，由 `autoupdate.check` 返回 `currentVersion`、`availableVersion`、`track`、`availableDecision`。`autoupdate.status` 不联网，`lastRun` 不保证有结构化待重启信息（UP-G8）
- 错误：`autoupdate.status` 的 `HTTP_NOT_READY`、`DAEMON_NOT_READY`、`DAEMON_RESTORING` 视为未就绪，其余失败与结果未知分开显示（`use-updates-controller.ts`）
- GUI：设备 → 这台设备：「版本」取自 `daemon.status`；「服务更新与迁移记录」显示升级调度、自动升级、更新轨道、每日计划、下次计划、上次触发与执行结果、版本记录（`autoupdate.history`）。没有「可用版本」「待重启」
- CLI：同 mobe 的命令
- 手机：设置页不显示所连电脑的 mobe 版本
- 缺口：UP-G1（手机）、UP-G8（还缺待重启状态）、UP-G5 与 UP-G13（app 与 CLI 版本）

### UP-2 换轨道（旧 UP-2）
- mobe：skill `setup.md`「Updates and tracks」；命令 `mobe config set updateTrack <stable|nightly|internal>`，读回 `mobe config get updateTrack`
- 确认：说明下一次升级生效、同一安装的所有 home 共用、较低轨道不降级；换到 internal 时说明可能未过 E2E
- daemon：`autoupdate.configure`（`track`）。home 尚未建立时 CLI 直接写安装回执，不经 daemon（`src/mobe/cli/commands/config/settings.py`）
- 错误：开发者安装或 daemon 拒绝（`INVALID_ARGUMENT`、`UNSUPPORTED_CAPABILITY`、`SERVICE_UNAVAILABLE`）在 CLI 映射为 `INVALID_CONFIGURATION`（CLI 本地）；读回与期望不符为 `SUBMIT_OUTCOME_UNKNOWN`
- GUI：「服务更新与迁移记录 → 自动更新 → 更新轨道」，说明「共用此安装的所有配置目录都使用该轨道。下次升级生效，不会自动降级。」；保存结果未知时「请刷新核对后再修改」。没有每个轨道的说明
- CLI：同 mobe 的命令
- 手机：不适用（手机 App 的来源见 UP-9）
- 缺口：GUI 缺每个轨道的一句说明（并入 UP-Q2 的 GUI 设计）

### UP-3 关掉或打开自动更新（新增，原草稿「现状」中的开关）
- mobe：skill `setup.md`「Updates and tracks」；命令 `mobe config set autoUpgrade <true|false>`，读回 `mobe daemon upgrade status --json`
- 确认：说明关闭后只能手动更新、只影响当前 home
- daemon：`autoupdate.configure`（`enabled`）
- 错误：同 UP-2
- GUI：「自动更新」开关，「仅影响当前配置目录的计划升级」
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：无

### UP-4 新版本在后台装好（旧 UP-3 前半）
- mobe：不适用（自动）
- 确认：无
- daemon：daemon 的调度器起子进程（带 `AUTOUPDATE_CHILD_ENV`）运行隐藏的 `mobe daemon upgrade run`，由子进程在本地安装 wheel、写运行记录并调用空闲判定。从调度器之外启动的 `run`（手动或残留的旧定时器）只经 `autoupdate.trigger`（仅 IPC，`src/mobe/core/edge/api/request_catalog/maintenance/controls.py`）交给 daemon（`src/mobe/cli/commands/upgrade/autoupdate.py`）。结果由 `autoupdate.status`、`autoupdate.history` 读取
- 错误：清单或 wheel 摘要不符时不安装；`UPGRADE_UV_NOT_FOUND`、`UPGRADE_VERSION_MISMATCH`（CLI 本地）；旧入口在失败时仍可用（升级轨道指南「升级源」）
- GUI：「上次执行」成功 / 失败；「调度异常」时提示刷新核对。没有「已装好、等待切换」
- CLI：`mobe daemon upgrade status` 显示待重启状态
- 手机：不适用
- 缺口：UP-G2（装好或切换后没有提示）、UP-G8

### UP-5 切换到新版本（旧 UP-3 后半）
- mobe：skill `setup.md`「Updates and tracks」；命令 `mobe daemon upgrade apply`
- 确认：列出正在回答的 Agent，说明会中断它们和 mobe 自己的回合
- daemon：自动路径读 `top.snapshot` 判空闲；重启本身由 CLI 本地完成（优雅停止、由服务管理器或直接启动），不经 `daemon.restart`。新 daemon 自行核对 pending 的目标版本（含 `+g<sha>`）后清除 pending
- 错误：没有服务管理器时装好但不切换（KP-429），`lastRun` 给出 `restartRequired: true`；daemon 停在旧版（F3）：#1459 认定根因是旧服务文件的入口写法，已由 #1261 修复（在 0.5.6.3 与 dev），真实 launchd 上的自动切换未实测，#1453 仍 open；旧版写的服务文件无法认定归属时报出路径、原因和重新登记命令（#1459）
- GUI（UP-Q2 待实施）：确认框展示实时活动。无在途回合且排队消息确定可恢复时可确认「立即重启更新」。有可核实的在途回合时显示准确数量和中断提示，可针对同一活动集合二次确认「立即优雅重启」。活动未知时禁止确认并提示诊断。「稍后重启」保留待确认，后台仍严格空闲才切换且不接手手动任务；需要释放占用时由本机操作者显式取消。显式任务只经独立的内部入口切换，旧调度和公开 `upgrade apply` 不代为重启。启动核销短时失败由同一服务代次有界补做；已有替代启动退出且尚无证据时，须核实退出及监督归属后获准接替。重连后须读到同任务的启动核销、结算及匹配版本才报成功。`daemon.restart` 目前仅声明，UP-Q2 使用 `autoupdate.apply.preview` 和 `autoupdate.apply`
- CLI：`mobe daemon upgrade apply`（无待重启时什么也不做）
- 手机：重启期间连接中断；有没有单独的说明：无
- 缺口：UP-G2、UP-G3、UP-G9（`apply` 不检查忙碌、没有影响预览）、UP-G10、UP-G11（GUI 与 CLI 重启不是同一路径）、UP-G14（skill 没写 `upgrade apply`）；KP-427（交互式回合不算忙，已登记不修）

### UP-6 让 mobe 现在就更新（旧 UP-4）
- mobe：skill `setup.md`「Updates and tracks」；命令先 `mobe daemon upgrade status --json` 看可用版本，再 `mobe daemon upgrade`；也可 `mobe daemon upgrade --no-restart` 后 `mobe daemon restart`（后者检查忙碌并提问）
- mobe 经命令更新时的确认：旧版本 → 新版本、会立即重启、列出被中断的 Agent 与 mobe 自己
- 现有命令路径：由 CLI 本地下载、校验、`uv tool install`；之后读 `ping`、`ps`（仅 IPC）跟进恢复，并经 `upgrade.steps.run`（仅 IPC）执行升级步骤；重启同 UP-5
- 错误：开发者安装返回 `ok:true, skipped:true` 与 `skipReason`，不是错误；`declinedDowngrade`；`UPGRADE_UV_NOT_FOUND`、`UPGRADE_VERSION_MISMATCH`（CLI 本地）；有待处理的升级步骤时提示 `mobe doctor --fix`
- GUI（已定，待实施）：本机桌面「设置 → 应用设置 → 更新」保留只读检查。在 desktop-direct 本机 IPC 接入前，现行安装版壳保留查新，四个立即更新方法均不可达。接入后使用 `autoupdate.install` 与 `autoupdate.progress`，按真实阶段显示查新、下载、校验、暂存和安装。手动请求不受自动升级开关限制，与定时任务共用单飞锁。装好后走 UP-5 的单独确认。开发者安装仍提示按原方式手动更新
- CLI：同 mobe 的命令；输出只有结论：旧版本 → 新版本、重启结果、下一步（#1458）
- 手机、远程桌面和受邀浏览器：无本机更新入口或调用权限
- 缺口：UP-G4 设计已闭合，实施见 UP-Q2。原命令仍有 UP-G9、UP-G10、UP-G14（skill 没写 `--no-restart`）

### UP-7 退回旧版本（新增，原草稿 UP-2「不会降级」的反向）
- mobe：skill `setup.md`「Updates and tracks」只写了「不会降级」，没有写怎样退回（UP-G14）；命令 `mobe config set updateTrack stable`，再 `mobe daemon upgrade --allow-downgrade`
- 确认：说明将安装较旧的版本并重启
- daemon：同 UP-2、UP-6
- 错误：同 UP-6
- GUI：没有退回入口
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：UP-Q2 已明确 GUI 不提供降级。命令仍有 UP-G9、UP-G10（退回同样立即重启）、UP-G14

### UP-8 让桌面 app 跟上（旧 UP-5）
- mobe：不适用。app 运行时 install.sh 不替换它（设计 6.1 第 6 步），mobe 在 app 里回答，无法完成这一步
- 确认：无
- daemon：无，本机安装文件的检查
- 错误：设计中的回执 `app.status`：`installed`、`unchanged`、`deferred`（app 正在运行）、`missing`（该版本没有 DMG，CLI 成功、退出码 0）、`skipped`、`failed`（退出码非 0）
- GUI：app 内看不到 app 与 CLI 的版本
- CLI：重新运行对应轨道的 install.sh；设计中的 `mobe doctor` `app_cli_version`：一致 ok、不一致 warn 并给两边版本与提交、没有 app 为 info、多份 app 为 warn。今天 `src/mobe/cli/commands/doctor/checks/` 里没有该检查
- 手机：不适用
- 平台：Intel Mac 没有 DMG，跳过；Windows 签名到位前只打印下载位置；Linux 只在图形会话装 AppImage，不签名，只校验 SHA-256；按 `sourceCommit` 比较，不一致即替换，换到较旧轨道时会降级
- 缺口：UP-G5、UP-G6、UP-G13

### UP-9 更新手机 App（旧 UP-6）
- mobe：不适用（手机的应用分发）
- 确认：无
- daemon：配对记录不含手机 App 版本；`mobile.pair.status` 没有该字段
- 错误：协议版本不一致时手机显示「请升级手机应用后再重新连接。」或「请升级目标电脑上的 mobe 服务端后再重新连接。」，并列出两边协议版本，不提供「重新连接」（`gui/src/app/backend/mobile-shell.tsx`）；流请求的过期修订返回 `VERSION_MISMATCH`（`contract/mobile-bridge/README.md`）
- GUI：「设备 → 手机」不列出 App 版本
- CLI：`mobe mobile status` 不显示 App 版本
- 手机：iOS 经 TestFlight（[d-testflight](../../../reference/decisions.md#d-testflight)）；Android 从发布页下载 APK 覆盖安装（[d-android-persistent-key](../../../reference/decisions.md#d-android-persistent-key)）。按设计，三个轨道的 iOS 构建都进同一个 TestFlight 内测群组（设计第 8、10 节），手机收到的是最近上传的构建，不跟随电脑的轨道
- 变化：原草稿写「不兼容时手机只读打开已有内容」。UP-Q3 已定（2026-12-21）：手机版本落后时只读并显示更新横幅。今天的实现是整页提示、不连接（UP-G15）；手机所有读写都经电脑（[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)），所以只读也需要旧版手机仍能调用的读方法（UP-G16）
- 缺口：UP-G1、UP-G7、UP-G12、UP-G15、UP-G16

### UP-10 更新后不对劲（新增，原草稿「失败汇总」）
- mobe：skill `setup.md`「Diagnose without changing state」；命令 `mobe version`、`mobe daemon status --json`、`mobe doctor --json`；修复 `mobe doctor --fix`、`mobe daemon restart`
- 确认：`doctor --fix` 与重启前说明要改什么（重写服务文件、重新执行升级步骤、重启）
- daemon：`mobe doctor` 读 `ps`（仅 IPC）、`upgrade.steps.status` 等；`doctor --fix` 经 `upgrade.steps.run`（仅 IPC）重跑升级步骤，服务文件修复在 CLI 本地完成；GUI 设备页读 `daemon.status`、`upgrade.steps.status`
- 错误：CLI 与 daemon 版本不一致时，任一方法返回 `METHOD_NOT_FOUND` 后补一次 `ping`，版本不同则保留原码，补两边版本与 `mobe daemon restart`（`src/mobe/cli/commands/common/support.py`，#1459）；无法认定归属的服务文件报出路径、原因和重新登记命令（`src/mobe/cli/commands/daemon/service.py`，#1459）；`RESTART_WOULD_INTERRUPT`、`RESTART_DECLINED`（CLI 本地）
- GUI：设备页显示 daemon 未就绪 / 失败 / 未知；「迁移记录」列出升级步骤状态。daemon 不在时 mobe 不能回答
- CLI：同 mobe 的命令
- 手机：连不上时见 [doctor 与排障](../doctor/journey.md) DR-S4、DR-1（连接失败页指向电脑上的诊断）
- 缺口：UP-G10（mobe 在重启后不能回报修复结果）；daemon 停在旧版（F3，#1453 open）

## 失败汇总

| 情况 | 用户看到 | 依据 |
| --- | --- | --- |
| CLI 与 daemon 版本不一致 | 报错写明两个版本号和 `mobe daemon restart` | #1459（F1，已修） |
| 旧版写的服务文件无法认定归属 | 报出文件路径、原因和手工重新登记的命令；`mobe doctor --fix` 可重写 | #1459（F2、F9、F10，已修） |
| 自动升级后 daemon 停在旧版 | 目标：显示需要重启（UP-5） | #1453 F3：根因由 #1261 修复，真实 launchd 未实测 |
| 没有服务管理器 | 装好但不切换，`lastRun.restartRequired: true` | KP-429（不修） |
| 交互式成员正在回答 | 自动切换看不出忙碌，可能打断 | KP-427（0.5.6 不修） |
| 换到较低轨道 | 不降级，并写明原因；退回见 UP-7 | 升级轨道指南 |
| app 正在运行 | 不替换，提示退出后重新运行 | 五端同发设计 6.1 |
| 手机与电脑协议不兼容 | 说明哪一边需要升级，不连接 | `mobile-shell.tsx` |

## 缺口

| 编号 | 层 | 缺口 | 建议 |
| --- | --- | --- | --- |
| UP-G1 | 手机 | 设置页不显示所连电脑的 mobe 版本 | 手机读 `daemon.status` 的 `version` 显示 |
| UP-G2 | daemon、GUI | 升级完成没有用户可见的提示；通知种类只有 `platform-reauth`、`device-offline`、`org-member-joined`（见[通知旅程](../notifications/journey.md)） | 新增「已更新到某版本」「已装好、待切换」通知 |
| UP-G3 | 手机 | daemon 重启时的断线没有单独的说明 | 重启前推送「正在重启」，回来后自动重连 |
| UP-G4 | daemon、契约、GUI | 设计已闭合，实施待验。UP-Q2 批准本机桌面立即更新，退回保留在命令行。`autoupdate.trigger` 仍只经 IPC | [Phase 1 两片交付](../../gui-immediate-update-2027-01-01.md#实施切片图)，原生包生产者另列 Phase 2 |
| UP-G5 | 原生壳 | app 内看不到 app 与 CLI 的版本 | 「关于」显示两边版本 |
| UP-G6 | 原生壳 | app 自身不随自动升级更新 | 见 UP-Q1 |
| UP-G7 | daemon、契约、GUI、CLI | 配对记录不含手机 App 版本 | 配对与重连时上报，`mobile.pair.status` 返回 |
| UP-G8 | daemon、契约、GUI | #3317 已交付只读查新。尚缺结构化待重启状态 | UP-Q2 用 `autoupdate.progress` 补齐，保留调度状态的原有语义 |
| UP-G9 | CLI | `mobe daemon upgrade` 与 `upgrade apply` 立即重启，不检查正在回答的 Agent，也没有影响预览；只有 `mobe daemon restart` 检查 | 与 `daemon restart` 一样检查并提问，并提供只读预览供 mobe 在对话里说明影响 |
| UP-G10 | mobe、daemon | mobe 跑在 daemon 上，重启 daemon 时自己的回合被中断，重启后不能回报结果 | 重启前记下「待回报」，新 daemon 起来后由 mobe 续报 |
| UP-G11 | daemon、GUI、CLI | 通用 `daemon.restart` 仅声明，CLI 在本地停止再启动。读状态 GUI 走 `daemon.status`、CLI 走 `ps`（仅 IPC） | UP-Q2 只解决手动更新的确认与切换。通用重启的影响预览与错误码另行统一 |
| UP-G12 | 发布、手机 | 三个轨道的 iOS 构建进同一个 TestFlight 群组，手机不跟随电脑的轨道 | 按轨道分群组，或手机提示与电脑轨道不同；待负责人裁定 |
| UP-G13 | install.sh、CLI | install.sh 安装 mobe.app、回执 `app` 块、doctor `app_cli_version` 已设计（#1486）未实现 | #1484 |
| UP-G14 | skill | `skills/mobe/references/setup.md`「Updates and tracks」没有 `mobe daemon upgrade apply`、`--no-restart`、`--allow-downgrade`，也没写重启会中断 mobe 自己 | 随 UP-G9、UP-G10 的实现同步 skill |
| UP-G15 | 手机壳 | 手机版本落后时（错误信息的 `upgradeSide` 为 `mobile`）是整页提示，不连接、不能阅读（`gui/src/app/backend/mobile-shell.tsx`） | 改为只读并显示更新横幅：写明两边版本和更新办法，禁用发送（UP-Q3，已定） |
| UP-G16 | daemon、契约 | 协议版本不一致时直接拒绝，没有旧版手机仍可调用的读方法 | 定义一组跨版本兼容的读方法，供只读使用（UP-Q3，已定） |

## 待决定

1. **UP-Q1** 自动升级只更新 CLI 和 daemon 时，app 落后多少算需要提醒？由 doctor 报告即可，还是 GUI 主动提示？

UP-Q2、UP-Q3 见[已定事项](#已定事项)。

## 验收记录

每一步分别记录 mobe、GUI 和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对三者落到同一个 daemon 方法、得到同样的结果和错误码。自动升级跨两个正式版本实测，分别覆盖空闲与忙碌；桌面 app 与手机在真机上核对。

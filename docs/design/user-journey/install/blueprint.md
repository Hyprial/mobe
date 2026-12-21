# 安装与首次启动：服务蓝图

> **状态**　草稿，待负责人与瑞华核对（#1559）。编号前缀 IN，与[产品旅程](journey.md)逐步对应。按[旅程写法](../README.md#用户旅程的写法)改写自 #1508 写法的旧稿：步骤编号沿用旧稿（[多设备旅程](../multi-device/journey.md) 引用 IN-4、IN-5），旧稿的现状、走查发现、缺口与待决定全部保留在本文。本文不改变已上线行为，实现另开 `impl` 议题。

## 依据的决定

- [d-journey-layers](../../../reference/decisions.md#d-journey-layers)、[d-mobe-first](../../../reference/decisions.md#d-mobe-first)：安装、第一个 harness 与第一个模型账号由安装器和 GUI 引导。
- [d-confirm-request](../../../reference/decisions.md#d-confirm-request)：主 Agent 以登录用户身份执行 `mobe` 命令；改变系统或账号的命令先在对话里问，用户同意后才执行，不擅自加 `--yes`。没有系统确认卡片（[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)）。
- [d-five-platform-release](../../../reference/decisions.md#d-five-platform-release)：macOS 上 install.sh 安装 CLI 后校验并安装同版本的 mobe.app（#1484，未实现）。
- [d-one-home](../../../reference/decisions.md#d-one-home)：一个 home 永久绑定单一账号，换账号换 home。
- [d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)：手机离不开已配对电脑上的 daemon，所以 IN-8 的开机启动直接影响手机可用性。
- [首次使用的 CLI 体验](../../cli-first-run-ux-2026-12-20.md)：F13 选 A（`mobe gui` 保持前台，说明指向 macOS app），F7 选 A（`--help` 分组），F8 否决。

## 用词

| 产品旅程 | GUI 与 CLI | 代码与契约 |
| --- | --- | --- |
| mobe 应用 | macOS app（mobe.app） | 原生壳 `clients/native/` |
| 一行安装命令 | 安装脚本 | `install.sh`、`install.ps1` |
| 准备 mobe | 初始化 | `mobe init --service --json` |
| 这台电脑还在准备 | 设备未就绪 | `device.ready: false`、`deviceReady` |
| 开机自动启动 | 开机自动启动 mobe | per-user launchd/systemd service，`mobe daemon service` |
| 一份 mobe 数据 | home | `MOBE_HOME`、`settings.homeAccount` |
| 检查这台电脑 | 自检、运行诊断 | `mobe doctor`；GUI 运行诊断读 `top.snapshot` |

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| 安装方式 | 脚本只装命令行（Windows 用 `install.ps1`）；签名 DMG 只附在 stable 正式版 Release | [升级轨道指南](../../../guides/upgrade-tracks.md)；#1473 |
| 脚本装 app | 已裁定 macOS 上 install.sh 同时安装 mobe.app，Linux 写桌面入口，Windows 等签名；未实现（`install.sh` 中没有 mobe.app） | [d-five-platform-release](../../../reference/decisions.md#d-five-platform-release)；#1484 |
| 脚本结尾 | `install.sh` 与 `install.ps1` 都打印「Next: run "mobe init", then "mobe login".」；但无 owner 的 home 上 `mobe login` 自己会建 home 并拉起 daemon，`init` 不是必需的 | `install.sh`、`install.ps1`；AGENTS.md「daemon 先行」 |
| macOS app 首开 | 缺安装回执时运行内嵌 install.sh；有有效回执时每次启动先 `mobe init --service --json`，再 `mobe gui --no-open --json --port 0 --stdin-stop` | [桌面打包说明](../../../../packaging/clients/README.md#launch-install-and-initialization-contract) |
| app 状态页 | 阶段与错误文案只有英文（`Installing mobe…`、`RETRY_INSTALL` 等） | `clients/native/src-tauri/ui/index.html` |
| `mobe gui` | 前台运行，关掉终端 GUI 也关闭；输出三行（地址、保持终端、如何重开）；指向 macOS app 的那句已裁定、尚未出现在输出中 | [首次使用的 CLI 体验](../../cli-first-run-ux-2026-12-20.md) F13；`src/mobe/gui/install/report.py` |
| 未登录的 GUI | 除「用户设置」「设备」外的页面显示欢迎页（「立即加入」→「去登录」），并提供「网络代理」 | `gui/src/app/LoginRequiredPage.tsx`、`gui/src/app/first-use/FirstUseWelcome.tsx` |
| 登录后 | 主 Agent mobe 由 daemon 创建，没有 harness（已裁定，未实现）；首页应是「给 mobe 选一个 harness」 | [Agent 配置](../agent-config/journey.md) AC-1、[主 Agent](../agent-config/blueprint.md#主-agentmobe) |
| 公开 skill | `setup.md` 写 mobe.app 是 release 页的单独下载，`mobe init` 可选、`mobe login` 足够 | `skills/mobe/references/setup.md` |

### 2026-12-20 macOS 真机走查发现

| 编号 | 发现 | 处理 | 本文位置 |
| --- | --- | --- | --- |
| F1 | 命令行与 daemon 版本不一致时报错不说原因 | #1459 已修 | — |
| F2、F9、F10 | 旧版写的服务文件被拒，各条恢复路径报错不同，没有出路 | #1459 已修（报出原因与手工命令） | IN-8 |
| F3 | 自动升级后 daemon 停在旧版 | 见[更新旅程](../updates/journey.md) UP-5 | — |
| F6 | `mobe doctor` 输出冗长 | #1458 已合入（首行结论） | IN-7 |
| F7 | `mobe --help` 术语多 | 已裁定分组（A），实现在 #1460 | IN-G5 |
| F8 | 旧命令行工具静默共存 | 负责人否决，不处理 | — |
| F11 | `daemon service install` 要求 `--yes` 却不说改什么 | #1459 已修 | IN-8 |
| F12、F15 | 升级输出误报 GUI 不可用、约 80 行 | #1458 已合入 | 见[更新旅程](../updates/journey.md) |
| F13 | `mobe gui` 占用终端 | 已裁定保持前台、指向 app；三行输出已由 #1458 合入，指向 app 的那句未实现 | IN-6、IN-G10 |
| F14 | 直接打开 GUI 地址时页面指向不存在的启动器 | #1464 已改文案 | IN-6 |

F1–F3、F9–F11 记在 #1453，其余记在 #1454。F4、F5 未在这两个议题中找到（UNKNOWN）。

## 初态

| 编号 | 初态 |
| --- | --- |
| IN-S1 | macOS，从未装过 mobe |
| IN-S2 | Linux 或 Windows，从未装过 |
| IN-S3 | 已装命令行，没有 app |
| IN-S4 | 装过旧版本，home 已有 owner |

## mobe 的执行方式与接手点

- IN-1 至 IN-6 是起步：mobe（主 Agent）此时没有 harness，不能执行任何命令。安装器、原生壳和 GUI 引导；CLI 用户自己运行命令。
- 接手点是 [AC-3](../agent-config/blueprint.md#ac-3-给-mobe-选模型旧-b3b4) 完成、mobe 在线。此后 IN-7、IN-8 的主路径是「告诉 mobe」：mobe 按公开 skill [`skills/mobe/`](../../../../skills/mobe/SKILL.md) 以登录用户身份运行 `mobe` 命令；改变系统设置的命令先在对话里问，用户同意后才执行（[d-confirm-request](../../../reference/decisions.md#d-confirm-request)）。
- 安装前的「外部 harness」：用户自己的 Claude Code 等可以读同一份公开 skill（`setup.md`「Find the official source」「Install only from a published mobe release」）替用户下载并运行安装脚本。它不是主 Agent，不受 d-confirm-request 约束，但 skill 要求运行前取得用户同意。
- 本旅程只有 IN-8 改变系统状态；IN-3 中原生壳每次启动登记服务不经确认，是否改成先问见 IN-Q2。

## 逐步对照

### IN-1 选择安装方式（旧 IN-1）
- 初态：IN-S1 或 IN-S2。
- mobe：不适用（未安装）。外部 harness 用 skill `skills/mobe/references/setup.md`「Find the official source」「Install only from a published mobe release」。
- 确认：无（外部 harness 运行安装前须取得用户同意，见 skill）
- daemon：无
- 错误：无（下载失败由浏览器或下载工具报告）
- GUI：下载页按系统给出一个主按钮：macOS 下载 app（或复制脚本命令），Linux、Windows 复制脚本命令（IN-G1）
- CLI：安装命令见[升级轨道指南](../../../guides/upgrade-tracks.md)；其他轨道在安装时用 `MOBE_TRACK=stable|nightly|internal`
- 手机：不适用（手机 App 的安装见[手机配对旅程](../mobile-pairing/journey.md)）
- 期望：用户只需要做一个选择；app 和脚本得到同一个版本
- 缺口：IN-G1

### IN-2 用一行命令安装（旧 IN-2）
- 初态：IN-S1 至 IN-S3。
- mobe：不适用（未安装）。外部 harness 同 IN-1；skill 写 mobe.app 是单独下载，#1484 实现后需同步（IN-G6）。
- 确认：无
- daemon：无，本机安装脚本（校验 wheel 摘要、`uv tool install`、写安装回执 `install.json`）
- 错误：脚本以非 0 退出并打印一行原因（如摘要不匹配、uv tool dir 不可用、回执写不进）；app 相关的失败（DMG 缺失或 Intel Mac 跳过 app 并说明，签名校验失败时不装 app 且非 0）属 #1484 设计，未实现
- GUI：不适用
- CLI：`install.sh` / `install.ps1`；结尾两行改为：已安装的版本，以及下一步「运行 `mobe login`」，macOS 另加「或从『应用程序』打开 mobe」（IN-G2）；PATH 未生效时提示 `uv tool update-shell`（已有）
- 手机：不适用
- 期望：输出不超过一屏
- 缺口：IN-G2、IN-G6

### IN-3 第一次打开 mobe 应用（旧 IN-3）
- 初态：IN-S1（下载了 app）或 IN-2 之后；仅 macOS。Linux 桌面入口与 Windows app 见 #1484，行为 UNKNOWN。
- mobe：不适用（起步）
- 确认：无。原生壳每次启动运行 `mobe init --service --json`，会登记开机启动而不询问（IN-Q2）
- daemon：原生壳不直接调用 daemon 方法；`mobe init` 拉起 daemon，GUI 打开后读 `onboarding.status`
- 错误：原生壳的固定阶段码与错误码（不是 daemon 错误码）：`RETRY_INSTALL`、`RETRY_INIT`、`SERVICE_INSTALL_FAILED`（可「Start once without registering autostart」，即 `init --no-service --json`）、`GUI_RUNTIME_BUSY`、`BOOTSTRAP_REPAIR`、`BOOTSTRAP_LOCK`、`NO_HOME`、`APP_HOME_INVALID`、`LOG_PATH_UNAVAILABLE`、`GUI_SPAWN_FAILED`、`GUI_START_FAILED`、`GUI_SESSION_ENDED`、`GUI_SESSION_FAILED`，以及 launcher 自己报告的公开码（#1683）；`onboarding.status` 的错误码 `INVALID_ARGUMENT`、`CALLER_NOT_AUTHORIZED`、`STALE_DAEMON_GENERATION`、`DAEMON_NOT_READY`、`DAEMON_RESTORING`、`DAEMON_ERROR`
- GUI：原生壳状态页 `Installing mobe…` → `Initializing the mobe service…` → `Starting GUI…`（英文，IN-G7）；之后是 GUI 欢迎页「立即加入」。`BOOTSTRAP_REPAIR` 只显示需要修复和日志位置，没有修复入口（IN-G8）
- CLI：等价于 `mobe login` 后 `mobe gui`（服务登记见 IN-8）
- 手机：不适用
- 期望：用户不需要打开终端
- 缺口：IN-G7、IN-G8

### IN-4 登录（旧 IN-4）
- 初态：home 没有 owner（IN-S4 走重新登录）。
- mobe：不适用（起步；mobe 只在一个已登录的 home 里存在）
- 确认：浏览器授权本身
- daemon：`auth.login.begin`、`auth.operation.get`、`auth.operation.cancel`；已有 owner 时 `auth.relogin`；登录前设代理用 `daemon.proxy.get`、`daemon.proxy.set`、`daemon.proxy.test`
- 错误：`auth.login.begin` 返回 `INVALID_ARGUMENT`、`CALLER_NOT_AUTHORIZED`、`IDENTITY_CONFLICT`、`IDENTITY_SOURCE_UNAVAILABLE`、`REGISTRATION_UNAVAILABLE`、`AUTH_OPERATION_CONFLICT`、`OPERATION_IN_PROGRESS`、`STALE_DAEMON_GENERATION`、`DAEMON_NOT_READY`、`DAEMON_ERROR`；`auth.operation.get` / `cancel` 另有 `AUTH_OPERATION_NOT_FOUND`。换账号时重新登录操作以 `HOME_ACCOUNT_CONFLICT` 失败，这是操作状态里的错误码，契约中未登记（IN-G9）
- GUI：欢迎页「立即加入」→「去登录」→ 打开浏览器 → 等待，可以取消；等待中提供「重新检查」（今天有「刷新账号状态」）；欢迎页带「网络代理」
- CLI：`mobe login`（`--no-open` 只打印网址与用户码）：必要时自己建 home、拉起 bootstrap daemon，等到 serving；`mobe daemon proxy set|test`
- 手机：不适用（手机不单独登录，见 [MP-P1](../mobile-pairing/journey.md#待决定)）
- 期望：登录后 home 永久绑定这个账号（[d-one-home](../../../reference/decisions.md#d-one-home)）；换账号时说明需要另一个 home 并给出做法（[迁移与操作](../../../guides/migration-account-binding.md)）
- 缺口：IN-G9

### IN-5 登录后见到 mobe（旧 IN-5）
- 初态：IN-4 之后。
- mobe：不适用（起步）。接手点：AC-1 至 AC-3 完成后 mobe 在线；之后 mobe 可用 skill `setup.md`「Initialize and sign in」核对登录结果与设备就绪
- 确认：无
- daemon：`onboarding.device.ensure`、`onboarding.status`、`agent.list`；主 Agent 的幂等创建与标记未实现（见 AC-1、AC-G11）
- 错误：`onboarding.device.ensure` 返回 `IDENTITY_UNBOUND`、`IDENTITY_CONFLICT`、`DEVICE_ENSURE_FAILED`、`SUBMIT_OUTCOME_UNKNOWN`、`OPERATION_IN_PROGRESS`、`AUTH_OPERATION_CONFLICT` 等；登录成功但设备未注册时 `mobe login` 仍成功，报 `device.ready: false`、`retry: serving-start`
- GUI：首页就是 [AC-1](../agent-config/journey.md#ac-1-第一次打开-mobe)：侧栏顶部有 mobe，对话上方提示「给 mobe 选一个 harness」；设备未就绪时说明正在准备并自动重试（IN-G3）
- CLI：`mobe agent list` 列出 mobe（AC-G11：没有按主 Agent 标记的写法）；`mobe org list` 列出个人组织（登录后是否立即出现 UNKNOWN，未实测）
- 手机：不适用
- 期望：用户不需要先懂 harness、组织或模型账号就能开始
- 缺口：IN-G3；AC-G11

### IN-6 没有应用时打开 mobe（旧 IN-6）
- 初态：IN-S2 或 IN-S3。
- mobe：不适用（GUI 宿主在 `mobe gui` 进程内，mobe 不能替用户打开浏览器界面）
- 确认：无
- daemon：无（会话 host 在 `mobe gui` 进程内，经进程内 `request_http` 接 daemon）
- 错误：`GUI_RUNTIME_BUSY`（已有会话）；直接打开不带一次性授权的地址显示 `SESSION_REQUIRED` 页
- GUI：浏览器打开 mobe；关掉终端即关闭 GUI；`SESSION_REQUIRED` 页在直接打开时提示「回到终端按 Ctrl-C，再运行 `mobe gui`」（#1464），在会话已结束时提示重新打开 mobe（#1649）
- CLI：`mobe gui` 打印三行：地址、保持终端打开并用 Ctrl-C 退出、如何重新打开（#1458）；macOS 上另提示「如果装了 mobe 的 macOS app，直接从『应用程序』打开它」（IN-G10）
- 手机：不适用
- 期望：用户知道 GUI 为什么关闭、怎样重新打开
- 缺口：IN-G10

### IN-7 让 mobe 检查这台电脑（旧 IN-7）
- 初态：IN-5 之后；mobe 在线时走「告诉 mobe」，否则用 GUI 或 CLI。
- mobe：skill `skills/mobe/references/setup.md`「Diagnose without changing state」；命令 `mobe version`、`mobe daemon status --json`、`mobe doctor --json`
- 确认：无（只读；`mobe doctor --fix` 改状态，需要确认，属[排障旅程](../doctor/journey.md)）
- daemon：`ps`（只在 `x-mobe-methods` 登记，本机 IPC，`httpExposed: false`，没有 operationId）、`doctor.model-catalog`、`daemon.status`；本机检查不经 daemon
- 错误：`doctor.model-catalog` 返回 `INVALID_ARGUMENT`、`CALLER_NOT_AUTHORIZED`、`SERVICE_UNAVAILABLE`、`DAEMON_ERROR`；检查结果未知时报 UNKNOWN，不当作通过
- GUI：「设备 → 运行诊断」，今天读 `top.snapshot` 与日志，不是 doctor 的检查（[DR-G2](../doctor/journey.md)）
- CLI：`mobe doctor`：首行结论，之后只列失败和警告，每行带下一步；全部通过时一行「mobe doctor: all N checks passed.」
- 手机：不适用
- 期望：GUI、CLI 和 mobe 给出同一份检查结论
- 缺口：DR-G2

### IN-8 让 mobe 设置开机自动启动（旧 IN-8）
- 初态：IN-5 之后；mobe 在线时走「告诉 mobe」。用 app 打开的 macOS 已在 IN-3 登记。
- mobe：skill `skills/mobe/references/setup.md`「Initialize and sign in」（`mobe init --service`）与「Diagnose without changing state」第 3 条；命令 `mobe daemon service status`、`mobe init --service` 或 `mobe daemon service install --yes`
- 确认：说明会写入的服务文件（launchd 或 systemd 的用户级服务）以及开机后 daemon 自动运行；用户确认后才加 `--yes`
- daemon：无，本机写服务文件（`mobe init --service`、`mobe daemon service install`）；契约里的 `service.*` 方法是组织服务，不是开机启动
- 错误：#1459 后旧版写的服务文件被拒时报出原因与手工命令（F2、F9、F10）；非交互缺 `--yes` 时说明会写入哪个文件（F11）。由在线的 mobe 登记服务时，是否会重启正在运行的 daemon 并打断 mobe 自己这一轮 UNKNOWN（IN-G11）
- GUI：「设备 → 这台设备」显示「开机自动启动 mobe」的状态与开关（IN-G4）
- CLI：`mobe init --service`；`mobe daemon service install --yes`；`mobe daemon service status`
- 手机：不适用；但手机依赖它（[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)）
- 期望：重启电脑后 daemon 自动运行，手机能连上
- 缺口：IN-G4、IN-G11

## 缺口

| 编号 | 层 | 缺口 | 建议 |
| --- | --- | --- | --- |
| IN-G1 | 发布 | 没有稳定的下载页，DMG 只在 stable Release | 见 IN-Q1 |
| IN-G2 | 安装脚本 | `install.sh` 与 `install.ps1` 结尾的下一步写「先 init 再 login」；macOS 未提 app | 改为「运行 `mobe login`」，macOS 加「或从『应用程序』打开 mobe」；随 #1484 |
| IN-G3 | GUI | 设备未就绪时的用户可见处理未写 | 显示「正在准备这台电脑」并自动重试，失败给原因与重试 |
| IN-G4 | GUI、daemon | 看不到服务（开机启动）是否安装；服务只由本机 CLI 管理，GUI 与手机都没有对应方法 | 由 GUI 宿主或新 daemon 方法读服务状态；登记仍需确认 |
| IN-G5 | CLI | `--help` 分组已裁定未实现（F7，#1460） | 按[首次使用的 CLI 体验](../../cli-first-run-ux-2026-12-20.md)执行 |
| IN-G6 | skill | `setup.md` 写 mobe.app 是单独下载；#1484 后脚本会安装 app | #1484 合入时同步 skill |
| IN-G7 | 原生壳 | 状态页阶段与错误文案只有英文，与中文 GUI 不一致 | 按 GUI 语言出文案，错误码不变 |
| IN-G8 | 原生壳 | `BOOTSTRAP_REPAIR` 只说需要修复、指向日志，没有修复做法 | 给出一个修复动作（如重跑内嵌安装）或一条命令 |
| IN-G9 | 契约 | 换账号失败的 `HOME_ACCOUNT_CONFLICT` 是操作状态里的错误码，契约中未登记 | 在 `auth.operation.get` 的结果说明中登记 |
| IN-G10 | CLI | F13 裁定的「装了 macOS app 就从『应用程序』打开」未出现在 `mobe gui` 输出与帮助中 | 随 #1460 实现 |
| IN-G11 | CLI、daemon | 在线的 mobe 运行服务登记时是否重启 daemon、打断自己这一轮未知 | 实测；若会打断，先回报再登记，或由 daemon 在本轮结束后切换 |

## 待决定

1. **IN-Q1** 下载页放在哪里，macOS 主按钮给 app 还是脚本？
2. **IN-Q2** app 首开时是否顺带安装服务（开机启动），还是让用户选择？今天的实现（打包说明）是每次启动都登记，失败时才可选择「只这次启动」。

## 验收记录

每一步分别记录 mobe（IN-7、IN-8）、GUI 和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对三者落到同一个 daemon 方法或同一个本机命令、得到同样的结果和错误码。安装与首次启动在干净的 macOS、Linux、Windows 真机上记录，托管 runner 不能代替真机。

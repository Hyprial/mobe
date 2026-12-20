# 安装与首次启动用户旅程

> **状态**　草稿，待瑞华修订后共同核对。缺口编号前缀 `IN-`。

从「听说 mobe」到「登录后看到 mobe 并给它选 harness」。按[旅程写法](../README.md#用户旅程的写法)：每一步先写 daemon 方法，再各写一行 GUI、CLI、手机。手机 App 的安装见[手机配对旅程](../mobile-pairing/journey.md) H1。

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| 安装方式 | 脚本：`curl -fsSL https://dl.hyprial.com/install.sh \| sh`（Windows 用 `install.ps1`），只装命令行；签名 DMG 只附在 stable 正式版 Release | [升级轨道指南](../../../guides/upgrade-tracks.md)；#1473 |
| 脚本装 app | 已裁定 macOS 上 install.sh 同时安装 mobe.app，Linux 写桌面入口，Windows 等签名；未实现 | [d-five-platform-release](../../../reference/decisions.md#d-five-platform-release)；#1484 |
| 脚本结尾 | 打印「Next: run "mobe init", then "mobe login".」；但无 owner 的 home 上 `mobe login` 自己会建 home 并拉起 daemon，`init` 不是必需的 | `install.sh`；AGENTS.md「daemon 先行」 |
| macOS app 首开 | 缺安装回执时运行内嵌 install.sh，然后 `mobe init --service --json`，再在窗口里运行 `mobe gui` | [桌面打包说明](../../../../packaging/clients/README.md#launch-install-and-initialization-contract) |
| `mobe gui` | 前台运行，关掉终端 GUI 也关闭；已裁定保持前台并在说明中指向 macOS app | [首次使用的 CLI 体验](../../cli-first-run-ux-2026-12-20.md) F13 |
| 登录后 | 主 Agent mobe 由 daemon 创建，没有 harness（已裁定，未实现）；首页是「给 mobe 选一个 harness」 | [Agent 配置旅程](../agent-config/journey.md) A1 |

### 2026-12-20 macOS 真机走查发现

| 编号 | 发现 | 处理 |
| --- | --- | --- |
| F1 | 命令行与 daemon 版本不一致时报错不说原因 | #1459 已修 |
| F2、F9、F10 | 旧版写的服务文件被拒，各条恢复路径报错不同，没有出路 | #1459 已修（报出原因与手工命令） |
| F3 | 自动升级后 daemon 停在旧版 | 见[更新旅程](../updates/journey.md) UP-3 |
| F6 | `mobe doctor` 输出冗长 | #1458（首行结论） |
| F7 | `mobe --help` 术语多 | 已裁定分组，实现在 #1460 |
| F8 | 旧命令行工具静默共存 | 负责人否决，不处理 |
| F11 | `daemon service install` 要求 `--yes` 却不说改什么 | #1459 已修 |
| F12、F15 | 升级输出误报 GUI 不可用、约 80 行 | #1458 |
| F13 | `mobe gui` 占用终端 | 保持前台，指向 app（IN-6） |
| F14 | 直接打开 GUI 地址时页面指向不存在的启动器 | #1464 已改文案 |

F1–F3、F9–F11 记在 #1453，其余记在 #1454。F4、F5 未在这两个议题中找到（UNKNOWN）。

## 起点

| 编号 | 初态 |
| --- | --- |
| IN-S1 | macOS，从未装过 mobe |
| IN-S2 | Linux 或 Windows，从未装过 |
| IN-S3 | 已装命令行，没有 app |
| IN-S4 | 装过旧版本，home 已有 owner |

## 旅程

### IN-1 选择安装方式

- 初态：IN-S1 或 IN-S2。
- daemon：无。
- GUI：下载页按系统给出一个主按钮：macOS 下载 app（或复制脚本命令），Linux、Windows 复制脚本命令（缺口 IN-G1：没有稳定的下载页）。
- CLI：`curl -fsSL https://dl.hyprial.com/install.sh | sh`；需要其他轨道时加 `MOBE_TRACK=nightly` 或 `internal`。
- 手机：不适用。
- 期望：用户只需要做一个选择；app 和脚本得到同一个版本。

### IN-2 脚本安装

- 初态：IN-S1 至 IN-S3。
- daemon：无。
- GUI：不适用。
- CLI：脚本安装命令行，macOS 上再安装 mobe.app（#1484）；结尾两行：已安装的版本，以及下一步「运行 `mobe login`」，macOS 另加「或从『应用程序』打开 mobe」（缺口 IN-G2：今天写的是先 `init` 再 `login`）。
- 手机：不适用。
- 期望：输出不超过一屏；PATH 未生效时给出一条命令。
- 失败：DMG 缺失或 Intel Mac 时跳过 app 并说明，命令行仍成功；签名校验失败时不安装 app，退出码非 0。

### IN-3 首次打开 app（macOS）

- 初态：IN-S1（下载了 app）或 IN-2 之后。
- daemon：`onboarding.status`
- GUI：窗口显示「正在准备 mobe」，缺安装回执时由 app 运行内嵌安装脚本，然后初始化服务，最后显示登录页。
- CLI：等价于 `mobe login` 后 `mobe gui`。
- 手机：不适用。
- 期望：用户不需要打开终端。
- 失败：安装或初始化失败时显示原因和重试；回执无效或解释器不可用时提示修复（打包说明）。

### IN-4 登录

- 初态：home 没有 owner。
- daemon：`auth.login.begin`、`auth.operation.get`、`auth.operation.cancel`
- GUI：「登录」→ 打开浏览器完成授权 → 窗口显示「等待浏览器完成登录」，可以取消。
- CLI：`mobe login`：显示网址和用户码，打开浏览器并等待；必要时自己建 home、拉起 daemon。
- 手机：不适用（手机不单独登录，见 [MP-P1](../mobile-pairing/journey.md#待决定)）。
- 期望：登录后 home 永久绑定这个账号。
- 失败：浏览器已授权但客户端仍在等待时，提供「重新检查」；home 已绑定另一个账号时说明「换账号需要另一个 home」并给出命令（[d-one-home](../../../reference/decisions.md#d-one-home)）。

### IN-5 登录后的初始状态

- 初态：IN-4 之后。
- daemon：`onboarding.device.ensure`、`onboarding.status`、`agent.list`
- GUI：首页就是 [AC A1](../agent-config/journey.md)：侧栏顶部有 mobe，对话上方提示「给 mobe 选一个 harness」；个人组织已存在。
- CLI：`mobe agent list` 列出 mobe；`mobe org list` 列出个人组织。
- 手机：不适用。
- 期望：用户不需要先懂 harness、组织或模型账号就能开始。
- 失败：设备未就绪（`device.ready:false`）时说明正在准备，不显示空白（缺口 IN-G3：用户可见的处理未写）。

### IN-6 不用 app 时打开 GUI

- 初态：IN-S2 或 IN-S3。
- daemon：无（会话 host 在 `mobe gui` 进程内）。
- GUI：浏览器打开 mobe。关掉终端即关闭 GUI。直接打开不带一次性授权的地址时，页面提示「回到终端按 Ctrl-C，再运行 `mobe gui`」。
- CLI：`mobe gui` 只打印三行：地址、保持终端打开并用 Ctrl-C 退出、如何重新打开；macOS 上另提示「如果装了 mobe 的 macOS app，直接从『应用程序』打开它」。
- 手机：不适用。
- 期望：用户知道 GUI 为什么关闭、怎样重新打开。

### IN-7 安装后自检

- 初态：IN-5 之后。
- daemon：`ps`（本机 IPC）、`doctor.model-catalog`
- GUI：「设备 → 运行诊断」（见 [排障旅程](../doctor/journey.md)）。
- CLI：`mobe doctor`：首行结论，之后只列失败和警告，每行带下一步命令。
- 手机：不适用。
- 期望：全部通过时一行「all N checks passed.」。

### IN-8 开机自动启动

- 初态：IN-5 之后。
- daemon：无（由命令行写服务文件）。
- GUI：「设备 → 这台设备」显示「开机自动启动 mobe」的状态（缺口 IN-G4）。
- CLI：`mobe init --service`；`mobe daemon service install --yes`。非交互缺 `--yes` 时说明会写入哪个文件。
- 手机：不适用。
- 期望：重启电脑后 daemon 自动运行，手机能连上。

## 缺口

| 编号 | 层 | 缺口 |
| --- | --- | --- |
| IN-G1 | 发布 | 没有稳定的下载页，DMG 只在 stable Release |
| IN-G2 | 安装脚本 | 结尾的下一步写「先 init 再 login」；macOS 未提 app |
| IN-G3 | GUI | 设备未就绪时的用户可见处理未写 |
| IN-G4 | GUI | 看不到服务（开机启动）是否安装 |
| IN-G5 | CLI | `--help` 分组已裁定未实现（#1460） |

## 待决定

1. **IN-Q1** 下载页放在哪里，macOS 主按钮给 app 还是脚本？
2. **IN-Q2** app 首开时是否顺带安装服务（开机启动），还是让用户选择？

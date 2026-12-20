# 更新与发布轨道用户旅程

> **状态**　草稿，待瑞华修订后共同核对。缺口编号前缀 `UP-`。

用户怎样知道 mobe 有新版本、怎样选更新轨道、升级时看到什么，以及电脑端 app、命令行和手机 App 的版本怎样保持一致。按[旅程写法](../README.md#用户旅程的写法)：每一步先写 daemon 方法，再各写一行 GUI、CLI、手机。

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| 三个轨道 | internal 跟随 dev，可能未过 E2E；nightly 是每日验证后的版本；stable 是正式版。安装时用 `MOBE_TRACK` 选，之后 `mobe config set updateTrack` 换，`mobe config get updateTrack` 读回 | [升级轨道指南](../../../guides/upgrade-tracks.md)；[d-installer](../../../reference/decisions.md#d-installer) |
| 自动升级 | 脚本安装默认开。daemon 每天 03:17 和 15:17 安装新版本，等没有 Agent 在工作时再重启；手动 `mobe daemon upgrade` 装完立即重启 | 同上「自动升级」一节 |
| GUI | 「设备 → 这台设备 → 服务更新与迁移记录」：更新轨道、自动升级开关、版本记录。没有「立即更新」按钮，也没有「已更新到某版本」的提示 | `gui/src/features/settings/impl/updates/` |
| 五端同版本 | 已裁定 internal、nightly、stable 各自五端同发，绑定一个 SHA；尚未实施 | [d-five-platform-release](../../../reference/decisions.md#d-five-platform-release)；#1473、#1482 |
| app 与命令行 | macOS 上 install.sh 将同时安装同版本的 mobe.app（#1484 未实现）；`mobe doctor` 将新增 `app_cli_version` 检查，不一致时报 warn | [五端同发设计](../../internal-five-platform-release-2026-12-20.md) 第 6、7 节 |
| 真机走查 | 2026-12-20 macOS 上发现：自动升级后 daemon 停在旧版（F3）、命令行与 daemon 版本不一致时报错不说原因（F1）、升级输出冗长且误报 GUI 不可用（F12、F15）。F1、F12、F15 已有修复（#1459、#1458） | #1453、#1454 |

## 起点

| 编号 | 初态 |
| --- | --- |
| UP-S1 | 脚本安装，stable，自动升级开 |
| UP-S2 | 脚本安装，internal 或 nightly |
| UP-S3 | 开发者安装（源码 checkout） |
| UP-S4 | macOS，同时装有 mobe.app |
| UP-S5 | 已配对手机 |

## 旅程

### UP-1 查看当前版本与轨道

- 初态：任一。
- daemon：`autoupdate.status`、`daemon.status`
- GUI：「服务更新与迁移记录」顶部显示当前版本、轨道、是否有新版本、自动升级是否开启。
- CLI：`mobe version`（或 `mobe --version`）；`mobe config get updateTrack`；`mobe daemon upgrade status`。
- 手机：设置页显示 App 版本和所连电脑的 mobe 版本（缺口 UP-G1）。
- 期望：三处显示同一个版本号（包括 `+g<sha7>`）和同一个轨道。
- 失败：读不到时显示「状态未知，请刷新」，不显示成「已是最新」。

### UP-2 换轨道

- 初态：UP-S1 或 UP-S2。
- daemon：`autoupdate.configure`
- GUI：「自动更新 → 更新轨道」选择 stable / nightly / internal，旁边一句说明每个轨道是什么。
- CLI：`mobe config set updateTrack <轨道>`。
- 手机：不适用。手机 App 的渠道由 TestFlight 或 APK 决定，见 UP-6。
- 期望：下一次升级生效；同一安装的所有配置目录共用该轨道。换到较低的轨道（如 internal → stable）**不会降级**，界面写明「等 stable 追上当前版本后才会更新」。
- 失败：开发者安装不能换轨，显示原因（`INVALID_CONFIGURATION`）。保存结果未知时先刷新核对。

### UP-3 自动升级

- 初态：UP-S1，自动升级开。
- daemon：调度器内部完成，不经请求；结果由 `autoupdate.status`、`autoupdate.history` 读取。
- GUI：升级完成后在设备页和通知里出现一条「mobe 已更新到 <版本>」（缺口 UP-G2）。新版本已装好、等待空闲重启时，显示「已下载新版本，等 Agent 空闲后重启」。
- CLI：`mobe daemon upgrade status` 显示待重启状态；`mobe daemon upgrade apply` 立即重启。
- 手机：重启期间连接短暂中断，手机显示「电脑上的 mobe 正在重启」，恢复后自动重连，不提示配对失败（缺口 UP-G3）。
- 期望：Agent 在工作时不被打断；重启后 daemon 自报的版本与已安装的版本一致。
- 失败：没有服务管理器时新版本装好但 daemon 不会自动切换（KP-429），界面显示「需要重启 mobe」和重启入口；daemon 停在旧版时（F3）同样提示，不静默。

### UP-4 手动立即升级

- 初态：UP-S1 或 UP-S2，有新版本。
- daemon：安装由命令行完成（`autoupdate.trigger` 只对本机命令行开放）；重启用 `daemon.restart`。
- GUI：有新版本时显示「立即更新」（缺口 UP-G4：今天没有该入口）。
- CLI：`mobe daemon upgrade`；只安装不重启用 `--no-restart`，之后 `mobe daemon restart`。
- 手机：同 UP-3。
- 期望：输出只有结论：旧版本 → 新版本、重启结果、下一步（#1458 已改）。
- 失败：自检失败时说明哪一步失败和修复命令；有待处理的升级步骤时提示 `mobe doctor --fix`。

### UP-5 电脑端 app 与命令行版本一致

- 初态：UP-S4。
- daemon：无，这是本机安装文件的检查。
- GUI：app 的「关于」显示 app 版本和命令行版本；不一致时提示重新运行对应轨道的安装命令（缺口 UP-G5）。
- CLI：`mobe doctor` 的 `app_cli_version` 行：一致为 ok，不一致为 warn 并给出两边的版本；重新运行 install.sh 会替换 app（app 正在运行时不替换，提示退出后再运行）。
- 手机：不适用。
- 期望：app 与命令行来自同一个 SHA。自动升级只更新命令行和 daemon 时，app 落后；下一次运行 install.sh 或 app 自己的更新（未设计，缺口 UP-G6）补齐。
- 失败：DMG 缺失（`app.status=missing`）时命令行仍安装成功，提示「该版本没有桌面 app，已跳过」。

### UP-6 手机 App 更新

- 初态：UP-S5。
- daemon：无。
- GUI：「设备 → 手机」列出每台手机的 App 版本（缺口 UP-G7）。
- CLI：`mobe mobile status` 显示手机 App 版本（缺口 UP-G7）。
- 手机：iOS 由 TestFlight 自动更新；Android 从发布页下载新的 APK 覆盖安装。版本与电脑端不兼容时，手机显示「请更新 App」或「请更新电脑上的 mobe」，并说明哪一边需要更新。
- 期望：五端同发落地后，同一轨道的手机 App 与电脑端同版本。
- 失败：不兼容时手机只读打开已有内容，不发送。

## 失败汇总

| 情况 | 用户看到 | 依据 |
| --- | --- | --- |
| 命令行与 daemon 版本不一致 | 报错写明两个版本号和 `mobe daemon restart` | #1459（F1，已修） |
| 旧版写的服务文件无法认定归属 | 报出文件路径、原因和手工重新注册的命令 | #1459（F2、F9、F10，已修） |
| 自动升级后 daemon 停在旧版 | 显示需要重启（UP-3） | #1453 F3 |
| 换到较低轨道 | 不降级，并写明原因 | 升级轨道指南 |
| app 正在运行 | 不替换，提示退出后重新运行 | 五端同发设计 6.1 |

## 缺口

| 编号 | 层 | 缺口 |
| --- | --- | --- |
| UP-G1 | 手机 | 设置页不显示所连电脑的 mobe 版本 |
| UP-G2 | daemon、GUI | 升级完成没有用户可见的提示；通知只有「成员加入组织」一种（见 [通知旅程](../notifications/journey.md)） |
| UP-G3 | 手机 | daemon 重启时的断线没有单独的说明 |
| UP-G4 | daemon、契约、GUI | GUI 没有「立即更新」；需要一个对本机 GUI 开放的安装方法 |
| UP-G5 | 原生壳 | app 内看不到 app 与命令行的版本 |
| UP-G6 | 原生壳 | app 自身不随自动升级更新 |
| UP-G7 | daemon、契约、GUI、CLI | 配对记录不含手机 App 版本 |

## 待决定

1. **UP-Q1** 自动升级只更新命令行和 daemon 时，app 落后多少算需要提醒？由 doctor 报告即可，还是 GUI 主动提示？
2. **UP-Q2** GUI 是否提供「立即更新」，还是只给命令？

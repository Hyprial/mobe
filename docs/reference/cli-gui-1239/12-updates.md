# 12　升级、重启与开机自启各自需要什么证据

当前状态：未实现

状态行只指建议的检查机制。对照 #1577（`875081d7e`）的[升级蓝图](../../design/user-journey/updates/blueprint.md)与 #1575 后 `01aa12177f65f547dd10b8fc209fb32823d48441`。浏览器操作在紧邻的 `16411b8b4`，后两次合入只改蓝图、文档或 skill，未改这组业务操作。问题编号和用户步骤沿用蓝图。表中没有新建产品任务。

更新设置已有[两个目录共享同一安装回执的对照](19-controls.md)。自动升级开关和轨道要分开核查，未真的下载安装。

**一个人说“关掉自动的那个东西”，可能要三种不同结果。** 关闭当前配置目录的计划升级、阻止下一次登录时由系统启动服务、停止已经在运行的 daemon，分别涉及 C072、C033–035、C031。必须追问哪一种。第一次成功不能拿来证明后两种成功。另见[开机自启](06-autostart.md)。

## 按用户旅程核对

| 步骤 | 用户希望拿到的结果 | 当前落点和边界 |
| --- | --- | --- |
| UP-1 查版本 | 现在用的、已装的、还可装的分别是多少 | C004 本地查程序，C028 通过 M206 `ps` 等取运行状态，C037 组合安装状态、M070 与 M229。设备页实际请求 M100 `daemon.status` 和 M070，点版本记录没有 M069 请求，不能给用户完整版本比较 |
| UP-2 换轨道 | 明确哪些安装受影响，切换后读回 | C072 `config set updateTrack` 可能经 M068 `autoupdate.configure`，设备页有对应控件。轨道属于安装。初始化前可有本地分支。未改本机安装回执 |
| UP-3 改自动更新 | 只改当前配置目录，不影响其他目录 | C072 `config set autoUpgrade` 同样能落到 M068，键、影响范围和读回与 UP-2 不同。设置页有开关。应核对 C037 的开关字段，不能看页面上“已保存”就判定调度已改变 |
| UP-4 后台装好 | 看得出待重启与上一次执行结果 | M070 实际返回 `pending`、`lastRun` 等，未在顶层见 `pendingRestartState`。C037 从本机待重启记录另算。调度等待与等待重启不同 |
| UP-5 切到新版本 | 知道影响谁、能取消，重启后核对目标版本 | C038 `daemon upgrade apply` 处理待生效安装，C032 `daemon restart` 可涉及 M223 `shutdown` 再拉起。M099 是占位，点桌面重启没有发出请求。见 [D08](11-followup.md) |
| UP-6 立即更新 | 先看影响，可选只安装 | C036 组合安装与切换，含 `--no-restart`。M071 `autoupdate.trigger` 是 IPC 触发，不等价于 C036 全流程。未看到桌面相同操作 |
| UP-7 退回旧版 | 明确允许降级、能追查目标和结果 | `--allow-downgrade` 要和安装选择、确认、读回一起验证。换轨道本身不保证降级。没有做降级 |
| UP-8 桌面 app 跟进 | 分清原生应用、CLI、服务版本 | 设备页 daemon 版本不能代表外壳。#1526 的引导文案有测试，未做系统级安装和桌面切换 |
| UP-9 手机更新 | 确认手机和电脑互相兼容 | M139 `mobile.pair.status` 只能证明配对视图能取到。未做 TestFlight 分发和不同版本真机互通 |
| UP-10 出现异常 | 能分清安装、版本不一致、迁移和服务故障 | C005 `doctor` 可含离线检查、M103 模型诊断、M229 步骤状态和 M228 运行步骤。GUI 部分能查状态，不能由此推断覆盖修复 |

三个同名或近名字段应分别检查。`src/mobe/core/app/autoupdate/actor.py:336` 用 `pending` 表示已预留且还未活动。`src/mobe/cli/commands/upgrade/autoupdate.py:74–92` 另读 `pendingRestart` 并求 `pendingRestartState`。`src/mobe/core/app/upgrade/runner.py:97` 的 `pending` 是未完成步骤 ID。只搜关键词会把三件事情配成一件。

## 14 项蓝图缺口在本次审计中怎样记

| 蓝图号 | 证据界限 | 后续判断条件 |
| --- | --- | --- |
| UP-G1 | 手机显示电脑版本仅查说明和接口，真机 UNKNOWN | 对比所连电脑 daemon 自报版本 |
| UP-G2 | 蓝图指出缺升级完成提示，未触发实际升级 | 完成、失败、无更新三种情形分别读回通知 |
| UP-G3 | 未测手机在服务重启时的重连说明 | 主动重启与意外离线分开观察 |
| UP-G4 | CLI 有安装路径，M071 无桌面 HTTP，升级页未见立即更新、降级入口 | 先决定交给主 Agent 或第一次支持用户直接操作 |
| UP-G5 | 已看见服务版本，原生双版本展示未实测 | 原生关于页和实际启动程序独立对照 |
| UP-G6 | 未实际更新应用包 | 将 app 自身和服务升级分开验收 |
| UP-G7 | 配对视图不能当作手机版本一致证据 | 明确协商字段、未知版本和旧客户端处理方式 |
| UP-G8 | M070 的实测顶层键与 CLI 待重启判断不同 | 由同一权威报告安装和运行版本、待生效状态，再分别核对两端 |
| UP-G9 | 蓝图记录 C036、038 和 C032 的忙碌检查差异，未在有真实任务时执行破坏性操作 | 三条路径各测忙碌、取消、空闲、重试与只安装 |
| UP-G10 | 未证明执行升级的主 Agent 被重启中断后仍能回报 | 在受控替代安装上核对重启前待交付记录和恢复后的唯一回报 |
| UP-G11 | **修正现状描述**。桌面有文字、没有重启请求，未走到影响确认。状态读取确有不同方法。版本记录同样停在占位 | 分开跟踪“有可用入口”“能说明影响”“能拉起并核验”。旧表和蓝图不互作验收依据 |
| UP-G12 | 分发政策与客户端提示，未实测 | 分轨道做兼容选择，保留不兼容用户可用的下一步 |
| UP-G13 | #1486 设计、#1484 待验，帮助文字不是落地证据 | 在一次性安装上取安装回执、app 版本与 doctor 结果 |
| UP-G14 | 公开 `skills/mobe/references/setup.md` 的更新段未列 apply、`--no-restart`、`--allow-downgrade`。运维 `src/mobe/skills/mobe-ops/SKILL.md:111,125,461` 有相关说明 | 记录哪一个 Agent 实际加载哪份指引，更新后再让它回答升级决策题 |

## 验证和建议

`01aa12177` 在隔离工作树中执行以下选择。第一组 518 passed，两条依赖库弃用警告（时间戳转换和事件循环），第二组 40 passed。另见[桌面点击与 105 项设置单测](11-followup.md)。未实际升级、重启系统服务、改发布轨道或写入真实用户的安装。

```sh
uv run pytest -q tests/daemon/updates tests/daemon/application/supervision/test_daemon_restart_lock.py tests/shell/cli/installation/restart tests/shell/cli/test_daemon_upgrade_steps.py tests/shell/updates tests/shell/upgrades/test_upgrade_{isolation_guards,summary}.py
uv run pytest -q tests/shell/skills tests/shell/cli/surface
```

我建议 UP-Q1 先在诊断里展示版本对照，只对确认不兼容的组合主动提醒。UP-Q2 先给桌面只读状态、影响预览和必要确认，安装继续用现有受控流程。待有跨重启的结果读回，再决定是否给直接按钮。UP-Q3 只在双方能确认一组兼容的只读方法时允许浏览，否则告知如何更新。三项均待产品决定。

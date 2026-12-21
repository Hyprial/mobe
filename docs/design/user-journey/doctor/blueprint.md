# doctor 与排障：服务蓝图

> **状态**　草稿，待负责人与瑞华核对（#1564）。编号前缀 DR，与[产品旅程](journey.md)逐步对应。写法见[用户旅程的写法](../README.md#用户旅程的写法)与 [Agent 配置蓝图](../agent-config/blueprint.md)。本文不改变已上线行为，实现另开 `impl` 议题。核对基线为 `origin/dev` `711da4aa47d`。

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| `mobe doctor` | 本机检查（升级步骤、服务文件、Tailcat 边车、设备密钥、启动失败、名字冲突等）加经 daemon 读取的运行状态（`ps`、`doctor.model-catalog` 等）；`--fix` 重跑待处理的升级步骤并能接管旧版写的服务文件。首行结论、只列失败和警告（#1458、[d-cli-summary-output](../../../reference/decisions.md#d-cli-summary-output)）；第四态 `unknown` 退出码 10 | `src/mobe/cli/commands/doctor/commands.py`；#1458、#1459 |
| daemon 不可达时的 doctor | 本机检查照常报告，`daemon` 行为 `fail`，`action` 写 `mobe init`；bootstrap daemon（`ACCOUNT_REQUIRED` 等）另有专门的行 | 同上 `_doctor_result` |
| 判定在哪里做 | 依赖 daemon 数据的行在 CLI 里判定并生成 action，daemon 只给原始数据 | [KP-292](../../../reference/known-problems.md) |
| GUI | 「设备 → 运行诊断」只有运行快照（`top.snapshot`）和日志事件摘要（`log.page`，只能翻页）。没有 doctor 的检查列表，也没有修复按钮；设备页「重启服务」依赖 `daemon.restart`，该方法在契约里只声明形状（`DECLARED_ONLY`） | `gui/src/features/settings/impl/diagnostics/`；`gui/src/app/routes/device.tsx`；`src/mobe/core/edge/api/request_catalog/account/__init__.py` 文件头 |
| 日志 | `mobe log` 在本机直接读结构化日志文件，不经 daemon，可按组件、级别、时间、Agent、对话、关联编号、事件筛选；GUI 经 `log.page` 读取，只有 `cursor`、`limit` | `src/mobe/cli/commands/log/`；`contract/daemon-request/openapi.json` |
| Agent 排障 | `mobe agent list`、`mobe agent top`、`mobe agent unblock`、`mobe agent readiness`（要求 `--role developer\|pac`）、`mobe agent cell show`、`mobe agent tui attach`；其中 `agent.unblock`、`agent.readiness`、`top.inspect`、`ps` 是本机 IPC 方法，不在 GUI 契约里 | `mobe agent --help`；`src/mobe/core/edge/api/request_catalog/` |
| skill | `skills/mobe/references/setup.md`「Diagnose without changing state」：先 `mobe version`、`mobe daemon status --json`、`mobe doctor --json`，再 `mobe log`；`--fix`、重启、升级、服务登记都要用户批准 | 同文件 |
| 主 Agent | 主 Agent 默认带公开 skill（#1613），skill 要求改动前先在对话里问；以用户身份执行全部 `mobe` 命令尚未实现（#1637、#1652） | [AC 主 Agent](../agent-config/blueprint.md#主-agentmobe)；S6 #1530 |

## 用词

| 产品旅程 | GUI 与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 体检 | 检查、`mobe doctor` | doctor checks，`ok/warn/fail/unknown` |
| 无法检查 | 未知 | `unknown`（退出码 10） |
| 后台服务 | mobe 服务 | daemon |
| 开机自启动 | 开机自动启动 mobe | per-user service（launchd、systemd） |
| 上次更新没做完的步骤 | 待处理的升级步骤 | upgrade steps |
| 卡住了 | 已阻塞 | durable agent block，`agent.unblock` |
| 在等你批准 | 等待批准 | member `terminal.status` 为 `blocked`，`statusKind` |
| 运行诊断 | 设备 → 运行诊断 | `DiagnosticsView` |
| 诊断信息 | 诊断信息 | 无（缺口 DR-G6） |

## 初态

| 编号 | 初态 | 产品旅程 |
| --- | --- | --- |
| DR-S1 | daemon 不可达 | DR-5 |
| DR-S2 | daemon 正常，某个 Agent 不回复 | DR-7 |
| DR-S3 | 模型目录读取失败 | DR-8 |
| DR-S4 | 手机到不了电脑 | DR-6 |
| DR-S5 | 升级后行为异常 | [更新旅程](../updates/journey.md)「失败汇总」，再 DR-2 |
| DR-S6 | daemon 正常，主 Agent 不回答 | DR-4 |

## mobe 的执行方式

「告诉 mobe」的步骤里，mobe 按公开 skill [`skills/mobe/`](../../../../skills/mobe/SKILL.md) 以登录用户的身份调用 `mobe` 命令（[d-confirm-request](../../../reference/decisions.md#d-confirm-request)）。只读的检查（`doctor`、`daemon status`、`log`、`agent list`、`provider list`）不需要确认；`doctor --fix`、`daemon restart`、`daemon start`、`agent unblock`、`agent start`、服务登记和对外发送都先在对话里问，用户同意后才执行，不擅自加 `--yes`。

### mobe 不能诊断自己的情况

mobe 收消息、思考、执行命令分别依赖 daemon、它自己的 harness 与模型账号、登录身份。下列情况下 mobe 不能完成排障，对应步骤回退到 GUI 或终端：

| 情况 | 为什么 mobe 不行 | 回退 | 步骤 |
| --- | --- | --- | --- |
| daemon 不可达 | 发给 mobe 的消息经 daemon 投递，mobe 收不到；mobe 的 harness 由 daemon 监管 | GUI 宿主自己画的提示页；终端 `mobe daemon status`、`mobe daemon start` | DR-5 |
| bootstrap daemon（未登录或登录失效） | daemon 对业务方法回 `ACCOUNT_REQUIRED`，mobe 不能以用户身份执行 | GUI 登录页；终端 `mobe login` | DR-4 |
| mobe 没有 harness、模型账号不可用、已停用 | mobe 无法生成回答 | GUI 里 mobe 的状态与起步引导（AC-1 至 AC-3） | DR-4、DR-8 |
| mobe 被阻塞或在等权限批准 | 它卡在当前回合，读不到新消息 | GUI；终端 `mobe agent unblock`、`mobe agent tui attach` | DR-4 |
| 修复需要重启 daemon | `mobe daemon restart` 会中断所有 worker 回合，包括 mobe 自己发起命令的这一回合，命令结果回不到对话 | GUI 在 daemon 恢复后重新体检并显示结果 | DR-3 |
| 手机到不了电脑 | 手机的所有读写都经已配对电脑上的 daemon（[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)） | 回到电脑 | DR-6 |
| daemon 不可达时读日志 | GUI 的 `log.page` 经 daemon；mobe 收不到消息 | 终端 `mobe log`（本机直接读文件） | DR-9 |

终端里的回退也可以交给用户自己常用的 harness：`skills/mobe/` 本来就是写给「用户自己的 agent harness」用的（`SKILL.md` description），它直接运行 CLI，不经主 Agent。

## 逐步对照

旧编号（#1508 写法的草稿）写在每节标题后。

### DR-1 从出错的地方进入排障（旧 DR-1）
- mobe：skill `skills/mobe/references/setup.md`「Diagnose without changing state」；起点是带入对话的错误码与 `data`
- 确认：无（只读）
- daemon：出错的那个方法的错误码与 `data`
- 错误：带入的错误不完整时 mobe 先追问，不猜
- GUI：错误提示带「问 mobe 怎么了」，把出错位置和错误码带进 mobe 的对话；主 Agent 不可用时改为「打开运行诊断」并定位到相关检查
- CLI：错误输出的最后一行给出下一步命令（如 `mobe doctor`、`mobe daemon restart`）
- 手机：连接失败页写「在电脑上打开 mobe →『设备 → 运行诊断』」
- 缺口：DR-G1（错误提示没有排障入口）、DR-G12（GUI 不能把错误上下文带进 mobe 的对话）

### DR-2 让 mobe 体检（旧 DR-2）
- mobe：skill `skills/mobe/references/setup.md`「Diagnose without changing state」；命令 `mobe version`、`mobe daemon status --json`、`mobe doctor --json`
- 确认：无（只读）
- daemon：`ps`、`routine.audit`（本机 IPC，不在 GUI 契约）、`doctor.model-catalog`、`upgrade.steps.status`、`org.network`、`agent.list`、`adapter.list`；其余检查只在 CLI 进程里做（本机文件、服务管理器）
- 错误：`unknown` 项不能报成正常（退出码 10）；daemon 不可达时仍报告本机检查，`daemon` 行排第一
- GUI：运行诊断页列出与 `mobe doctor` 相同的检查和结论，失败行排在最前；今天只有运行快照
- CLI：`mobe doctor`；`--json` 给出全部检查
- 手机：不适用
- 缺口：DR-G2（GUI 看不到 doctor 的检查）；DR-Q1

### DR-3 让 mobe 修复（旧 DR-3）
- mobe：skill `skills/mobe/references/setup.md`「Diagnose without changing state」第 3 条；命令 `mobe doctor --fix`、`mobe daemon restart [--yes]`、`mobe daemon service install --yes`；服务文件无法认定归属时只转述手工命令，不替用户执行
- 确认：逐项列出要做的事；重启 daemon 时列出会被中断的 Agent 回合，并说明 mobe 自己的回合也会中断
- daemon：`upgrade.steps.run`（本机 IPC，不在 GUI 契约）；服务文件由 CLI 进程重写，不经 daemon；`daemon.restart` 在契约里只声明形状（`DECLARED_ONLY`）
- 错误：有活动回合且未带 `--yes` 时，交互终端先问 yes/no，拒绝得 `RESTART_DECLINED`；`--json` 或非交互得 `RESTART_WOULD_INTERRUPT`（mobe 应先在对话里问，用户同意后再带 `--yes` 重跑）；修复中途断开以重新体检的结果为准，不重复执行
- GUI：可修复的行带「修复」按钮，点击后由 GUI 自己的确认对话框列出要做的事和影响；重启期间显示「正在重启」，恢复后自动重新体检
- CLI：`mobe doctor --fix`；不能自动修复时给出手工命令（如服务文件无法认定归属时的 `launchctl bootout …` 与 `mobe daemon service install --yes`）
- 手机：不适用
- 缺口：DR-G3（GUI 没有修复入口）、DR-G11（重启 daemon 后结果回不到 mobe 的对话）

### DR-4 mobe 不回答（新）
- mobe：不适用（mobe 不能诊断自己，见[上表](#mobe-不能诊断自己的情况)）
- 确认：「启用」「解除阻塞」同 DR-7；登录由浏览器授权
- daemon：`agent.list`（主 Agent 标记、运行状态）、`agent.cell.get`（成员 `terminal.status`、`statusKind`）、`user.provider.list`；bootstrap daemon 回 `ACCOUNT_REQUIRED`
- 错误：状态读不到时显示「未知」，不显示成「等待中」
- GUI：mobe 头像旁显示原因与按钮（无 harness → AC-1 起步；模型账号不可用 → 模型账号页；已停用 → 启用；阻塞或等待批准 → 查看；daemon 不可达 → DR-5；未登录 → 登录页）
- CLI：`mobe agent list --json`、`mobe agent cell show <名字> --json`、`mobe agent unblock <名字>`、`mobe agent tui attach <名字>`、`mobe agent start <harness> --name <名字>`、`mobe login`
- 手机：UNKNOWN（手机上是否显示 mobe 的状态与原因）
- 缺口：AC-G11（按主 Agent 标记找到 mobe）、DR-G13（mobe 的状态与原因没有汇总显示）；主 Agent 的 GUI 对话尚未实现（#1536 未合入）

### DR-5 后台服务没有运行（旧 DR-4）
- mobe：不适用（daemon 不可达，mobe 收不到消息）
- 确认：在 app 内点「启动」即为同意；浏览器中用户自己在终端执行
- daemon：不可达；`mobe daemon status` 经本机 IPC 探测
- 错误：GUI 宿主连不上 daemon 时的页面状态 UNKNOWN（未实测）；`mobe doctor` 的 `daemon` 行 `action` 写 `mobe init`，与 `mobe daemon start` 不一致
- GUI：页面写明「mobe 的后台服务没有运行」，app 内提供「启动」；浏览器中提示运行 `mobe daemon start`；启动后自动恢复，不重新登录
- CLI：`mobe daemon status`；`mobe daemon start` 或 `mobe daemon restart`；开机自启动见 `mobe init --service`、`mobe daemon service status`
- 手机：显示「找不到这台电脑」（见 DR-6）
- 缺口：DR-G4（daemon 不可达时的页面文案与 app 内「启动」）、DR-G7（doctor 的下一步命令与 `daemon start` 不一致）

### DR-6 手机连不上电脑（新，旧症状 DR-S4）
- mobe：不适用（手机上没有可问的 mobe）；回到电脑后电脑上的 mobe 正常时走 DR-2
- 确认：无
- daemon：无，手机到不了电脑上的 daemon；电脑端核对用 `mobile.pair.status`
- 错误：电脑身份变化、已撤销、版本不兼容见[手机配对](../mobile-pairing/journey.md)「失败与恢复」
- GUI：电脑端「设备 → 手机」显示该手机的绑定
- CLI：`mobe mobile status --json`
- 手机：今天写「尚未连接到目标电脑」（`gui/src/app/backend/mobile-shell.tsx`）；设计为「找不到这台电脑」并列出常见原因（休眠、断网、电脑上 mobe 未运行）
- 缺口：DR-G14（手机不说明连不上的可能原因）；UP-G3（daemon 重启时断线没有单独说明）

### DR-7 助手不回复（旧 DR-5）
- mobe：skill `skills/mobe/references/agents.md`「Start, verify, stop, or restart」「Reattach to an interactive session」；命令 `mobe agent list --json`、`mobe agent top --json`、`mobe agent cell show <名字> --json`、`mobe agent start <harness> --name <名字>`、`mobe agent unblock <名字>`；skill 没有写 `agent top`、`agent unblock`
- 确认：启动、解除阻塞（说明被阻塞的那条可能再投递一次）；权限批准由用户在 GUI 或终端亲手完成，mobe 不代批
- daemon：`agent.list`、`top.snapshot`、`agent.cell.get`、`agent.start`；`agent.unblock`、`agent.readiness`、`top.inspect` 只在本机 IPC，不在 GUI 契约
- 错误：`agent.list` 缺 `runState` 表示不支持，不是空闲；权限覆盖为 false 表示载体报不了，不是没有等待
- GUI：Agent 设置「运行」一节今天只显示原始 `runState`；设计为 Agent 行显示「没配好 / 没运行 / 在忙 / 在等你批准 / 卡住了」及对应操作（见 [AC](../agent-config/journey.md) AC-4、AC-12）
- CLI：`mobe agent list`；`mobe agent top`；`mobe agent readiness <名字> --role <developer|pac>`；被阻塞时 `mobe agent unblock <名字>`；等待批准时 `mobe agent tui attach <名字>`
- 手机：对话页显示「Agent 暂时无法回复」及原因；UNKNOWN（今天的手机显示未核对）
- 缺口：DR-G8（GUI 没有解除阻塞，`agent.unblock` 不在 GUI 契约）、DR-G9（`agent readiness` 要求 `--role`，不适合「为什么不回复」）、DR-G15（skill 没写 `agent top`、`agent unblock`）

### DR-8 模型列表读不出来（旧 DR-6）
- mobe：skill `skills/mobe/references/agents.md`「Sign in a device model account」；命令 `mobe doctor --json`（模型目录行）、`mobe provider list --json`
- 确认：无（只读）；重新登录账号见 AC-16
- daemon：`doctor.model-catalog`、`user.provider.models`、`user.provider.list`
- 错误：`doctor.model-catalog` 只有 `SERVICE_UNAVAILABLE` 一种服务失败；`user.provider.models` 已有 `MODEL_AUTH_UNAVAILABLE`、`MODEL_UPSTREAM_ERROR`、`SERVICE_UNAVAILABLE` 等
- GUI：模型选择处显示原因（模型网关未运行、账号被拒或过期、超时），而不是「未配置」；提供重试
- CLI：`mobe doctor` 的模型目录行；`mobe provider list`
- 手机：不适用
- 缺口：DR-G5（模型目录读取失败不区分原因）、AC-G2、AC-G9

### DR-9 查看日志（旧 DR-7）
- mobe：skill `skills/mobe/references/setup.md`「Diagnose without changing state」第 2 条；命令 `mobe log --level error --since 1h --json`，用 `--actor`、`--conversation`、`--component` 缩小范围；只转述脱敏摘要和错误码
- 确认：无（只读）
- daemon：GUI 用 `log.page`（`cursor`、`limit`）；CLI 不经 daemon，本机直接读日志文件
- 错误：`LOG_CURSOR_INVALID`（GUI 显示「日志快照已失效」并从第一页重读）、`LOG_ACCESS_DENIED`
- GUI：运行诊断 → 日志事件摘要，今天只能翻页；设计为默认只显示错误与提醒，可按时间、级别、Agent、对话筛选
- CLI：`mobe log --level error --since 1h`；`--actor`、`--conversation` 缩小范围
- 手机：不适用
- 缺口：DR-G10（`log.page` 没有筛选参数；daemon 不可达时 GUI 读不到日志）

### DR-10 求助（旧 DR-8）
- mobe：命令 `mobe version --json`、`mobe doctor --json`、`mobe log --level error --json`，由 mobe 汇总并脱敏；直接发给他人时见 skill `skills/mobe/references/messages.md`「Send a new message or reply」
- 确认：对外发送前确认收件人与全文
- daemon：同 DR-2、DR-9；发送用 `message.send`
- 错误：某部分读不到时在诊断信息里写明缺失，不省略
- GUI：运行诊断页「复制诊断信息」：版本、轨道、检查结论和最近错误，不含凭据、令牌、消息正文和用户路径
- CLI：`mobe doctor --json` 加 `mobe log --level error --json`，没有一条命令汇总
- 手机：不适用
- 缺口：DR-G6（没有一键汇总的诊断信息）

## 缺口

| 编号 | 层 | 缺口 | 建议 |
| --- | --- | --- | --- |
| DR-G1 | GUI | 错误提示没有通往排障的入口 | 错误提示带「问 mobe 怎么了」，主 Agent 不可用时带「打开运行诊断」 |
| DR-G2 | daemon、契约、GUI | GUI 看不到 doctor 的检查 | 对本机 GUI 开放的检查方法，或由 GUI 宿主读取；见 DR-Q1 |
| DR-G3 | daemon、契约、GUI | GUI 没有修复入口；`upgrade.steps.run` 只在本机 IPC，`daemon.restart` 只声明 | 修复按钮与 CLI 落到同一方法 |
| DR-G4 | GUI、原生壳 | daemon 不可达时的页面文案与 app 内「启动」 | 宿主自己画提示页，不依赖 daemon |
| DR-G5 | daemon | 模型目录读取失败不区分原因（见 [AC](../agent-config/journey.md) AC-3） | 与 `user.provider.models` 的错误码对齐 |
| DR-G6 | CLI、GUI | 没有一键汇总的诊断信息 | `mobe doctor --report`（名字待定），GUI「复制诊断信息」读同一份 |
| DR-G7 | CLI、skill | doctor 的 `daemon` 行下一步写 `mobe init`，本旅程和 `mobe daemon --help` 用 `mobe daemon start`；skill 只写「先问再启动」，没有给命令 | 统一为一条命令 |
| DR-G8 | daemon、契约、GUI | GUI 不能解除 Agent 阻塞（`agent.unblock` 不在 GUI 契约） | 向本机 GUI 开放，GUI 用自己的确认对话框说明影响 |
| DR-G9 | CLI | `mobe agent readiness` 要求 `--role developer\|pac`，不能回答「为什么不回复」 | 无 `--role` 时只做通用检查，或由 `agent list` 给出原因 |
| DR-G10 | daemon、契约、GUI | `log.page` 只有 `cursor`、`limit`；daemon 不可达时 GUI 读不到日志 | 增加级别、时间、Agent、对话筛选；不可达时宿主说明并给终端命令 |
| DR-G11 | 主 Agent、GUI | mobe 发起 daemon 重启后，自己的回合被中断，结果回不到对话 | GUI 在 daemon 恢复后自动重新体检并在 mobe 的对话里显示结果 |
| DR-G12 | GUI、主 Agent | GUI 不能把错误上下文（位置、错误码）带进 mobe 的对话 | 与 AC-G14 一起设计 |
| DR-G13 | daemon、GUI | 主 Agent 不回答时没有汇总的原因（无 harness、账号不可用、停用、阻塞、等待批准、未登录） | `agent.list` 给出原因，GUI 显示在 mobe 头像旁 |
| DR-G14 | 手机 | 连不上电脑时只写「尚未连接到目标电脑」，不说可能原因 | 「找不到这台电脑」加常见原因（见 MP「失败与恢复」） |
| DR-G15 | skill | `skills/mobe/` 没有写 `agent top`、`agent unblock` 和「Agent 不回复」的排查顺序 | 在 `agents.md` 增加一节，随实现同步 |

## 待决定

1. **DR-Q1** doctor 的检查是否搬进 daemon，让 GUI、CLI 和 mobe 读同一份结果？今天一部分检查只能在 CLI 进程里做（本机文件、服务管理器），依赖 daemon 数据的行也在 CLI 里判定（[KP-292](../../../reference/known-problems.md)）。daemon 不可达时，本机检查仍须能在 daemon 之外运行。

## 验收记录

每一步分别记录 mobe、GUI 和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对三者落到同一个 daemon 方法、得到同样的结果和错误码。DR-4、DR-5、DR-6 在真实故障下实测回退入口；隔离 home 下的 doctor 退出码按 [KP-280](../../../reference/known-problems.md) 以 `--json` 逐项判定。

# 多设备：服务蓝图

> **状态**　草稿，待负责人与瑞华核对（#1567）。编号前缀 MD，与[产品旅程](journey.md)逐步对应。旧稿的步骤编号写在各节标题后，旧稿的缺口 MD-G1 到 MD-G4 与待决定 MD-Q1、MD-Q2 全部保留。本文不改变已上线行为，实现另开 `impl` 议题。

## 已定事项

| 方面 | 规则或事实 | 依据 |
| --- | --- | --- |
| 账号与 home | 一个 home 永久绑定一个账号；第二台电脑登录同一账号，得到自己的 home | [d-one-home](../../../reference/decisions.md#d-one-home) |
| 主 Agent | 每台设备一个 mobe：带「主 Agent」标记的普通 Agent，登录后创建、没有 harness；换设备后是另一个 mobe，历史不跟随；不能删除，只能停用或重置 | [d-agent-journey](../../../reference/decisions.md#d-agent-journey)、[Agent 配置蓝图](../agent-config/blueprint.md#主-agentmobe) |
| mobe 的执行范围 | 主 Agent 以登录用户身份在自己所在的电脑上执行 `mobe` 命令，只能操作这台电脑的 daemon；v1 不能请另一台电脑的 mobe 搬迁 Agent 或在那边执行命令（MD-Q3，已定 2026-12-21） | [d-confirm-request](../../../reference/decisions.md#d-confirm-request)、[d-no-mobe-to-mobe-v1](../../../reference/decisions.md#d-no-mobe-to-mobe-v1) |
| 确认 | 停用、搬迁、退出登录等先在对话里问，用户同意后才执行，不擅自加 `--yes`；没有系统确认卡片 | [d-confirm-request](../../../reference/decisions.md#d-confirm-request)、[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)、[d-mobe-first](../../../reference/decisions.md#d-mobe-first) |
| 其他 Agent | 属于创建它的设备（地址含设备号）；可以用 `mobe agent teleport` 搬到另一台 | `mobe agent teleport --help` |
| 设备列表 | `user.device.list` 总是包含这台设备，其他行是本机 daemon 最近一次看到的同账号设备，在线状态可能是 `unknown`；今天只有声明，daemon 未实现（MD-G5） | `src/mobe/core/edge/api/request_catalog/account/__init__.py` 文件头 |
| 移除设备 | 已撤回，不提供（负责人第 26 号裁定，同上文件头） | 同上 |
| 组织 | 个人组织每个账号一个，两台设备看到同一个；组织的 Agent 列表汇总各设备发布的 Agent | [d-ordinary-org](../../../reference/decisions.md#d-ordinary-org) |
| 动态与私信历史 | 获准设备自动找回有权读取的已发布动态；本人设备的私信历史同步已定方向，未实现 | [d-feed-device-recovery](../../../reference/decisions.md#d-feed-device-recovery)、[d-agent-user-delivery](../../../reference/decisions.md#d-agent-user-delivery) |
| 手机 | 手机逐台与电脑配对，可保存多台电脑并切换；手机离不开电脑，所有读写都经已配对电脑上的 daemon | [配对旅程](../mobile-pairing/journey.md) H7、[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer) |

## 用词

| 产品旅程 | GUI 与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 电脑、这台 | 设备、这台设备 | device、node（`MOBE_NODE_ID`） |
| 笔记本上的 mobe | mobe（主 Agent，可改名） | 带主 Agent 标记的 agent cell |
| 搬到另一台电脑 | 搬到另一台设备 | teleport，`teleport.run` |
| 退出登录 | 退出登录 | `auth.logout` |
| 账号下的这份数据 | — | home（`MOBE_HOME`） |

## 初态

| 编号 | 初态 |
| --- | --- |
| MD-S1 | 一台电脑已在用，第二台电脑刚安装 |
| MD-S2 | 两台电脑都在用 |
| MD-S3 | 电脑加已配对的手机 |

## mobe 的执行方式

同 [Agent 配置蓝图](../agent-config/blueprint.md#mobe-的执行方式)：mobe 按公开 skill [`skills/mobe/`](../../../../skills/mobe/SKILL.md) 调用 `mobe` 命令，命令再调用 daemon 方法。多设备额外的约束是：**每台电脑的 mobe 只操作自己那台电脑的 daemon**。要操作另一台电脑上的东西（搬那台上的 Agent、退出那台的登录），必须找那台电脑上的 mobe，可以在那台电脑上，也可以用连着那台电脑的手机。v1 不做两台 mobe 之间的命令（MD-Q3，已定 2026-12-21，[d-no-mobe-to-mobe-v1](../../../reference/decisions.md#d-no-mobe-to-mobe-v1)）。

## 逐步对照

旧稿编号写在每节标题后。

### MD-1 在笔记本上安装并登录（旧 MD-1）
- mobe：不适用（起步，这台电脑的 mobe 还没有 harness）
- 确认：浏览器授权本身
- daemon：`auth.login.begin`、`auth.operation.get`、`onboarding.device.ensure`
- 错误：`IDENTITY_CONFLICT`（home 已绑定另一账号且有本地业务数据，换账号换 home）、`REGISTRATION_UNAVAILABLE`、`AUTH_OPERATION_CONFLICT`、`OPERATION_IN_PROGRESS`、`DEVICE_ENSURE_FAILED`；设备无法登记时登录不回滚，结果报告 `device.ready: false`、`retry: serving-start`（`mobe login --help`）
- GUI：同[安装旅程](../install/journey.md) IN-4、IN-5；登录页不说明这是同一账号的第二台电脑（MD-G1）
- CLI：`mobe login`（`--no-open` 时只打印验证地址和用户码）
- 手机：不适用
- 缺口：MD-G1；安装与登录本身的缺口归 IN

### MD-2 认识笔记本上的 mobe（旧 MD-1）
- mobe：不适用（起步）；配好 harness 与模型后，mobe 应能解释对话按电脑存放，skill 没有这一节（MD-G10）
- 确认：无
- daemon：登录后按主 Agent 标记幂等创建 mobe（未实现，见 AC-1、AC-G11）；`agent.list`
- 错误：读取失败不能显示成「没有对话」
- GUI：侧栏顶部是这台电脑自己的 mobe，对话页说明「这是这台电脑的 mobe，另一台电脑上的对话不会出现在这里」（MD-G1）；之后同 AC-1 到 AC-3
- CLI：`mobe agent list --json` 只列本机的 Agent
- 手机：不适用
- 缺口：MD-G1、MD-G10、AC-G11

### MD-3 查看我的设备（旧 MD-2）
- mobe：skill 没有列设备的小节（MD-G10）；没有列出本账号全部设备的命令（MD-G2）。相近的只读命令：`mobe host list --json`（网络上宣告的节点，只有在线状态）、`mobe org network --json`（组织目录里的成员与设备、已映射的对端）；两者都不是「本账号的设备列表」，mobe 不能据此回答
- 确认：无（只读）
- daemon：`user.device.list`（只有声明，调用返回 `METHOD_NOT_FOUND`，MD-G5）；`hosts`、`org.network` 已实现
- 错误：`DAEMON_UNAVAILABLE`、`METHOD_NOT_FOUND`、`INVALID_ARGUMENT`；读取失败显示错误与重试，不显示成空列表；其他设备在线状态未知写「未知」，不写「离线」
- GUI：设备弹出框 `gui/src/features/settings/impl/devices/DevicesPopoverView.tsx`，这台在前，列表完整时标题写「我的设备 N 台 · M 在线」；没有设备列表时退回只显示「这台设备」一行（`devices-view-model.ts` 文件头）。手机在「设备 → 手机」里按电脑分别列出
- CLI：`mobe user device status <设备 UID>` 只读一台，并且要先知道设备 UID（MD-G2）
- 手机：设备入口的「电脑」区块列出已配对的电脑，当前一台标「已连接」（`HostLinkSection.tsx`）
- 缺口：MD-G2、MD-G5、MD-G10

### MD-4 给两台电脑的 mobe 起不同的名字（新增，对应旧 MD-3 的期望与 MD-Q1）
- mobe：skill `skills/mobe/references/agents.md`「Rename or delete」；命令 `mobe agent rename <mobe 的名字或地址> "<新名字>" --json`；按主 Agent 标记找到自己缺命令（AC-G11）
- 确认：复述新名字（不删除任何东西，改名前问一句即可）
- daemon：`agent.rename`
- 错误：`AGENT_NOT_FOUND`、`AGENT_EXISTS`、`INVALID_AGENT_NAME`、`USER_AGENT_IMMUTABLE`、`INVALID_ARGUMENT`；结果未知先 `agent.list` 读回
- GUI：Agent 面板的改名对话框 `gui/src/features/agents/impl/panel/RenameAgentDialog.tsx`；对主 Agent 是否开放：UNKNOWN（主 Agent 标记未实现）
- CLI：同 mobe 的命令
- 手机：UNKNOWN
- 缺口：MD-G3（通讯录不显示所在设备，改名之外的区分办法）、AC-G11；MD-Q1

### MD-5 找到办公室电脑上的助手（旧 MD-3）
- mobe：不适用（GUI 为先）。若用户让 mobe 代发：skill `skills/mobe/references/messages.md`「Send a new message or reply」，命令 `mobe message send --from <用户地址> --to <Agent 地址> --summary … --json "…"`；但 mobe 列不出其他设备上的 Agent：`mobe message targets` 只列本机的实时投递目标，`mobe agent list` 只列本机（MD-G11）
- 确认：复述收件人与内容（对自己的 Agent 发消息，不算对外发送）
- daemon：`targets`（本机）；通讯录读取组织内各设备发布的 Agent 所用的方法：UNKNOWN（旧稿写 `org.fetch`，它是同步组织配置的写操作，GUI 只在用户点「同步组织配置」时调用，不是通讯录读取）；发送 `message.send`，历史 `conversations.history`
- 错误：对方设备离线时消息排队；GUI 对排队、未送达的显示文字：UNKNOWN
- GUI：账号菜单「通讯录」（`gui/src/app/shell/Sidebar.tsx`）按组织列出成员发布的 Agent，包括自己另一台电脑上的；行内不显示所在设备（MD-G3）
- CLI：`mobe message send --to <Agent 地址>`，地址要预先知道
- 手机：所连电脑的通讯录里能看到同样的 Agent
- 缺口：MD-G3、MD-G11

### MD-6 把助手搬到笔记本（旧 MD-4）
- mobe：skill 没有搬迁的小节（MD-G10）；命令先 `mobe agent teleport <Agent> --to <节点编号> --dry-run --json` 读计划，用户确认后 `mobe agent teleport <Agent> --to <节点编号> --yes --json`。`--to` 是目标电脑的节点编号（`MOBE_NODE_ID`），只能从 `mobe host list --json` 对照，不能用设备名（MD-G6）。必须由 Agent 所在电脑上的 mobe 执行（见[执行方式](#mobe-的执行方式)）；另一台电脑上的 mobe 收到这个请求时，说明要找所在电脑上的 mobe，不代为转达（[d-no-mobe-to-mobe-v1](../../../reference/decisions.md#d-no-mobe-to-mobe-v1)）
- 确认：复述 Agent、目标电脑；说明会先停下、身份、home 与会话一起搬走、原电脑不再保留、进行中的回答中断、定时任务（结果的 `routines`、`commit.pausedRoutines`）在目标上暂停
- daemon：`teleport.run`（一个方法兼做预演和搬迁，`dryRun`；`http_exposed=False`，不在 `contract/daemon-request/openapi.json` 中，只供本机操作员，见 `src/mobe/core/edge/api/request_catalog/teleport/spec.py` 文件头，MD-G4）。目标 daemon 把会话和模型选择存进一个**停止**的 Agent；在目标上启动是另一步 `agent.start`，由目标电脑的 mobe 或用户执行（MD-G12）
- 错误：`TELEPORT_UNRESOLVED`（目标结果未确认，源 Agent 保持停止，错误列出人工核对项）、`TELEPORT_AGENT_EXISTS`、`TELEPORT_OWNER_MISMATCH`、`TELEPORT_WRONG_TARGET`、`TELEPORT_SOURCE_NOT_QUIESCED`、`TELEPORT_ROUTINE_CONFLICT`、`TELEPORT_RUNTIME_UNSUPPORTED`、`TELEPORT_LANDING_FAILED`、`TELEPORT_SOURCE_CLEANUP_FAILED` 等（`teleport/errors.py`）；`retry="never"`，结果不明不重放；主 Agent 不被拒绝（MD-G7）
- GUI：Agent 设置 →「搬到另一台设备」，未实现（MD-G4）
- CLI：同 mobe 的命令；`--yes` 跳过 CLI 自己的确认提示
- 手机：经所连电脑上 mobe 的对话发起，mobe 的提问在手机上的对话里回答；没有直接操作入口
- 缺口：MD-G4、MD-G6、MD-G7、MD-G10、MD-G12

### MD-7 在笔记本上看动态与私信（旧 MD-5）
- mobe：不适用（GUI 为先，阅读）；CLI 没有读动态的命令，mobe 不能回答「另一台电脑上发过什么动态」（MD-G9）
- 确认：无
- daemon：`feed.blocks.recover`（结果状态含 `syncing`、`partial`、`complete`）、`feed.blocks.list`、`feed.blocks.status`；私信只有本机 `conversations.list`、`conversations.history`；本人设备之间的私信历史同步未实现（MD-G8）
- 错误：`ORG_SPACE_NOT_JOINED`、`CALLER_NOT_AUTHORIZED`、`DAEMON_UNAVAILABLE` 等（`feed.blocks.recover`）；区分正在同步、部分可用、确实为空（d-feed-device-recovery）
- GUI：动态视图 `gui/src/features/feed/`；私信页对「其他电脑上的私信留在那台电脑上」的说明未实现（MD-G8）
- CLI：动态无（MD-G9）；私信 `mobe message conversation list`、`mobe message history --conversation <编号>`，只读本机
- 手机：所连电脑上有什么就看到什么
- 缺口：MD-G8、MD-G9

### MD-8 手机在两台电脑之间切换（旧 MD-2、MD-6 的手机行；MP H7）
- mobe：不适用（GUI 为先）；配对时 mobe 可按 skill `skills/mobe/references/setup.md`「Pair a phone」说明步骤，允许手机仍由用户核对
- 确认：配对时在电脑上允许这部手机（见[手机配对](../mobile-pairing/journey.md)）
- daemon：配对 `mobile.pair.create`、`mobile.pair.confirm`、`mobile.pair.status`；切换所连电脑：无，手机本机完成
- 错误：同手机配对旅程；所连电脑不在线时手机的提示文字：UNKNOWN
- GUI（手机）：设备入口「电脑」区块：当前一台「已连接」，其他「切换到 <名>」，「添加电脑」「断开连接」（`gui/src/features/settings/impl/devices/HostLinkSection.tsx`、`host-link.ts`，#1487）；不显示电脑地址
- CLI：每台电脑上 `mobe mobile pair`、`mobe mobile confirm`、`mobe mobile status --json`（列出与这台配对的手机）
- 手机：即本步本身；两台电脑都不在线时手机不可用，托管云电脑另议（d-phone-needs-computer）
- 缺口：无新增

### MD-9 停用办公室电脑（旧 MD-6）
- mobe：skill `skills/mobe/references/setup.md`「Sign out」；先读影响 `mobe agent list --json`、`mobe mobile status --json`，确认后 `mobe logout --yes --json`
- 确认：列出这台电脑上的 Agent（退出后不再收消息）和配对的手机（之后连不上），建议先搬走要留的 Agent（MD-6）；说明退出后 mobe 自己也不再回答，结果显示在登录页
- daemon：`auth.logout`
- 错误：`SUBMIT_OUTCOME_UNKNOWN`（先读登录状态，不重复）、`AUTH_OPERATION_CONFLICT`、`OPERATION_IN_PROGRESS`、`STALE_DAEMON_GENERATION`；退出不吊销已签发的访问令牌，令牌到期前仍有效（`mobe logout --help`）
- GUI：设置 → 退出登录，确认视图 `gui/src/features/account/impl/settings/LogoutConfirmView.tsx`；其他电脑的设备列表把它显示为离线依赖 MD-G5；移除设备已撤回，不提供
- CLI：`mobe logout`（不带 `--yes` 时提示确认）
- 手机：配对到这台电脑的手机连不上它，可切换到另一台（MD-8）；退出登录后配对是否保留：UNKNOWN
- 缺口：MD-G5

## 缺口

| 编号 | 层 | 缺口 | 建议 |
| --- | --- | --- | --- |
| MD-G1 | GUI | 第二台电脑登录后没有说明对话按设备存放 | 登录完成页与 mobe 对话页加一句说明 |
| MD-G2 | CLI | 没有列出本账号全部设备的命令；`mobe user device status` 只读一台且要设备 UID | `mobe user device list`，调用 `user.device.list` |
| MD-G3 | daemon、GUI | 通讯录不显示 Agent 所在设备，同名 mobe 无法区分 | 通讯录行与 Agent 资料显示所在设备名 |
| MD-G4 | daemon、契约、GUI | 搬迁 Agent 只有命令行：`teleport.run` 不对 HTTP 开放，不在契约中 | 开放 `teleport.run`，GUI 加「搬到另一台设备」 |
| MD-G5 | daemon | `user.device.list` 只有声明，调用返回 `METHOD_NOT_FOUND`；GUI 只能显示这台一行 | 实现该方法：这台加本机最近看到的同账号设备 |
| MD-G6 | CLI、daemon | 搬迁目标只能写节点编号（`MOBE_NODE_ID`），用户和 mobe 不能用设备名指定 | `--to` 接受本账号设备名，或由设备列表给出节点编号 |
| MD-G7 | daemon | 搬迁不识别主 Agent；产品规定 mobe 每台设备一个、不能搬 | `teleport.run` 对主 Agent 返回明确错误码，依赖 AC-G11 的标记 |
| MD-G8 | daemon、GUI | 本人设备之间的私信历史同步未实现；GUI 不说明私信按电脑存放 | 按 [d-agent-user-delivery](../../../reference/decisions.md#d-agent-user-delivery) 实现；实现前私信页加说明 |
| MD-G9 | CLI | 没有读动态的命令，mobe 不能回答动态相关的问题 | `mobe feed list` 等只读命令，调用 `feed.blocks.*` |
| MD-G10 | skill | `skills/mobe/` 没有设备列表、对话按设备存放和搬迁 Agent 的小节 | 加一节「Devices」，命令落地后同步 |
| MD-G11 | CLI、daemon | mobe 和 CLI 列不出组织内其他设备上的 Agent（`targets` 与 `agent list` 只看本机） | 提供与 GUI 通讯录同一来源的只读命令 |
| MD-G12 | daemon、CLI | 搬迁后 Agent 在目标上是停止的，没有「在目标上启动并核对模型账号」的一步 | 搬迁结果说明目标上缺哪些模型账号；目标电脑的 mobe 收到搬入通知后提示启动 |

## 待决定

1. **MD-Q1** 两台电脑上的 mobe 怎样区分：由用户分别改名（MD-4），还是默认自动加设备名？
2. **MD-Q2** 第二台电脑是否需要「从另一台电脑继续」的入口（例如打开另一台电脑上的 mobe 对话）？

**MD-Q3（已定 2026-12-21，[d-no-mobe-to-mobe-v1](../../../reference/decisions.md#d-no-mobe-to-mobe-v1)）**　v1 不允许在 Agent 所在电脑之外发起搬迁，也不做其他 mobe 之间的命令；只由所在电脑上的 mobe 或 CLI 发起。

## 核对方法与未核实项

- daemon 方法按 `contract/daemon-request/openapi.json` 的 `operationId` 核对；`teleport.run` 不在契约中，按 `src/mobe/core/edge/api/request_catalog/teleport/spec.py` 核对；`user.device.list` 是否实现按 `declared_only_names()` 核对（只有声明）。
- CLI 命令按工作树中 `uv run mobe <命令> --help` 核对：`login`、`logout`、`agent list`、`agent rename`、`agent teleport`、`user device status`、`host list`、`org network`、`message send`、`message targets`、`message conversation list`、`message history`、`mobile pair|confirm|status|revoke`。
- skill 小节按 `skills/mobe/` 核对。
- UNKNOWN：通讯录读取组织内各设备 Agent 的 daemon 方法（MD-5）；GUI 对排队、未送达消息的显示文字（MD-5）；主 Agent 改名在 GUI 是否开放、手机端改名（MD-4）；手机在所连电脑不在线时的提示文字（MD-8）；退出登录后手机配对是否保留（MD-9）。

## 验收记录

每一步分别记录 mobe、GUI 和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对三者落到同一个 daemon 方法、得到同样的结果和错误码。用两台真实电脑和一部已配对手机实测；单台电脑上的模拟只能记为「受阻」或「未测」。

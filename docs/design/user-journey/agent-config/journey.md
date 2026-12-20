# Agent 配置用户旅程 v1 与本机模型账号旅程

> **状态**　设计稿，供 #1456 评审。负责人 2026-12-20 已定：侧栏按对象合并、「Agent 本体」改称默认 harness、#1456 的四个待讨论点按建议定（见[已定事项](#已定事项)）。「mobe 是不是一个 Agent」负责人已全部回答，包括主 Agent 不能删除、只能停用或重置，见[该节](#mobe-是不是一个-agent)。本文不改变任何已上线行为，实现另开 `impl` 议题。

本文写两条旅程：**Agent 旅程**（A1–E4，创建、选 harness 和模型、首次对话、拉进群、修改和停用），以及**本机模型账号旅程**（M1–M6）。每一步同时写 GUI 操作和对应的 `mobe` 命令。CLI 缺命令或命名与 GUI 不一致的地方列为缺口。格式参照 #1265。

## 已定事项

负责人 2026-12-20 对 #1456 的裁定：

1. 用户看到三层：**Agent**（名字、头像、记忆、在哪些群）→ **它用什么干活**（harness 加模型，可以有多个，其中一个是默认）→ **它连到哪里**（平台接入、交接）。界面不出现「本体」「cell」「入口成员」。
2. 侧栏按对象（人、Agent、群）每个一行，同一对象的多个对话放在对象内的标签页里。这与[对象内对话](../../../reference/decisions.md#d-gui-scoped)一致。
3. 「Agent 本体」改称**默认 harness**。GUI 改动由另一位 worker 实施，须与本旅程对齐。
4. v1 旅程限定为「创建 → 选 harness 与模型 → 首次对话 → 拉进群 → 改配置 / 停用」。done/ask 交接和外部平台推送留到 v2。
5. 「为 mobe 配置 AI 引擎」实际配置的是本机模型账号，现有 GUI 的说法是错的，需要单独的旅程（本文第二部分）。
6. mobe 是侧栏左上角置顶的主 Agent：普通 Agent 加「主 Agent」标记，每台设备一个，登录后创建且没有 harness，可改名，不能删除、只能停用或重置（详见[该节](#mobe-是不是一个-agent)）。

## 用词

GUI 和 CLI 用同一套名词。帮助文本、按钮、错误提示都按下表写。

| 名词 | 含义 | 现状写法（待改） |
| --- | --- | --- |
| Agent | 一个有名字、头像、记忆和对话的身份（agent cell）。改 harness 或模型不改变 Agent | 不变 |
| harness | Agent 用来干活的 AI 程序：Claude Code、Codex、Pi 等 | GUI「harness 成员」、CLI `--member`、`harness_kind` |
| 默认 harness | 每个 Agent 都有的第一个 harness。地址就是 Agent 地址，持有工作目录。没有另选入口时，它就是入口 | GUI「Agent 本体」；CLI 省略 `--member` |
| 附加 harness | 用户另外添加、有自己名字的 harness | GUI「harness 成员」；CLI `--member <名字>` |
| 入口 | 先接收发给 Agent 的消息、并代表 Agent 回复的 harness。只有一个 harness 时不显示 | GUI「入口成员」；cell 参数 `cell.entry` |
| 本机模型账号 | 这台设备在模型网关 Magpie 里登录的服务商账号或保存的 Key。本机所有 Agent 的 harness 共用 | GUI「AI 引擎」「接入 AI」；CLI `mobe provider` |
| 模型 | 从本机模型账号中选出的具体模型 | 不变 |
| 对话 | 和某个对象之间的一串消息。同一对象可以有多个对话，在对象内用标签切换 | GUI 侧栏把对话当对象列出 |

## 起点与初态

起点是登录后的 GUI 首页或终端。每种初态都要测：

| 编号 | 初态 |
| --- | --- |
| S0 | 本机没有任何模型账号，没有自建 Agent |
| S1 | 有可用的本机模型账号，没有自建 Agent |
| S2 | 有一个正在运行的 Agent，只有默认 harness |
| S3 | 有一个 Agent，带一个附加 harness |

## Agent 旅程

「需要」一列标出这一步对 daemon、契约、GUI 和 CLI 的要求。写「现有」表示今天已有可用能力，只需按本文改文案或流程。

| 步骤 | 初态 | GUI 操作 | CLI 命令 | 期望 | 失败处理 | 需要 |
| --- | --- | --- | --- | --- | --- | --- |
| A1 打开 mobe | S0 或 S1，首次使用；登录后 mobe 已存在，没有 harness | 点侧栏左上角的 mobe | `mobe message send --to <mobe 的名字或地址> "…"`；**CLI 缺口 G11**：没有按「主 Agent」标记找到 mobe 的写法（如 `mobe agent list --main`） | 直接打开和 mobe 的对话。mobe 还没有 harness 时，对话上方提示「给 mobe 选一个 harness」，进入 B1；输入的草稿保留 | 读取失败可以重试，不能显示成「未配置」。草稿保留 | daemon：登录后按标记幂等创建主 Agent。契约：`agent.list` 返回主 Agent 标记。GUI：`MobeCard` 直接打开对话，不再经「选择接收人」 |
| A2 创建 Agent | 任一 | 新建 → 创建 Agent，填名字，可选职责、头像、工作目录 | `mobe agent create --name <名字> [--cwd <目录>]` | 创建后停在这个 Agent 的设置页「运行」一节，提示「选一个 harness 才能对话」。通讯录出现它；侧栏只有在它有了对话之后才出现 | 名字被占用时说明原因，保留表单。结果未知时先刷新列表核对，不自动重提（沿用[创建后入口](../../agent-created-entry.md)） | 现有 `agent.create`。GUI：创建后直达运行一节 |
| B1 选默认 harness | A2 之后 | 「运行」→ 选择 harness → Claude Code / Codex / Pi | `mobe agent create … --preferred-harness <harness>`，或之后由 B4 的 `mobe agent start <harness> --name <名字>` 决定 | 所选 harness 成为默认 harness，也是入口。本机缺这个程序时，就地显示安装（第三方依赖） | 安装失败只重试安装，不改已有设置 | 现有 `user.provider.tools.*`。**CLI 缺口 G1**：没有安装或检查第三方依赖的命令 |
| B2 确认本机模型账号 | 所选 harness 还没有可用账号 | 在同一页点「添加本机模型账号」，进入 M2 或 M3，完成后回到原页 | `mobe provider login <服务商> [--subscription \| --stdin]` | 授权后回到原页，模型列表自动刷新。账号属于这台设备，不属于这个 Agent | 授权、保存分别报告结果。超时或结果未知时给「重新检查」，不重复登录 | 现有 `user.provider.login*`。GUI：嵌入 M2/M3，不跳到别的页面 |
| B3 选模型 | 有可用账号 | 打开模型选择，选一个模型 | **CLI 缺口 G2**：没有列出可选模型的命令（GUI 用 `user.provider.models`） | 列出可用模型。当前选择已不在列表时提示重选 | 读取失败时显示原因（网关不在线、管理密钥被拒、超时）和恢复按钮。个别数据有问题时列出其余模型并标「不完整」 | daemon：失败记日志并返回原因，跳过坏行（见 #1462）。契约：`user.provider.models` 错误带原因、结果可标不完整。CLI：新增 `mobe provider models --harness <harness>` |
| B4 保存并启动 | 已选 harness 和模型 | 点「保存并启动」 | `mobe agent model configure <名字> --harness <harness> --model <模型> --binding-revision … --cell-revision … --operation-id …`，再 `mobe agent start <harness> --name <名字>` | 一次操作完成保存和启动，Agent 状态变为运行中。Pi 要求确认工作目录时弹出一次确认 | 保存成功、启动失败分开提示，只重试启动，不重复保存，也不多建 harness | 现有 `agent.model.configure`、`agent.start`。**CLI 缺口 G3**：保存需要手填三个修订号和操作编号，应提供默认读取当前修订、自动生成编号的简化写法 |
| C1 首次对话 | Agent 运行中 | 在 Agent 的对话里发送「请把买菜、还书列成两条待办」 | `mobe message send --to <名字或地址> --summary "待办" "请把买菜、还书列成两条待办"`，再 `mobe message history …` | 原对话只出现一条本人消息。回复者显示为 Agent 名字，不显示 harness 名。回复列出两条待办 | 不能发送时保留输入，并指出要修的设置。回复没到时显示等待，不伪造 | 现有 `message.send`、`conversations.history` |
| C2 再开一个对话 | 已有一个对话 | 点对话标签旁的「＋」 | `mobe message send --to <名字> --conversation <新对话编号> …` | 同一对象下多一个标签。侧栏仍只有这个对象一行，显示最新预览，未读数为各对话之和 | 创建结果未知时提示刷新核对，不新建第二个 | GUI：侧栏按对象合并（`peer`、`groupId` 已在 `conversations.list`）。**CLI 缺口 G4**：`message conversation list` 按对话列出，没有按对象汇总的视图 |
| D1 拉进群 | Agent 运行中，用户在某群 | 群 → 成员 → 添加 → 选本机 Agent；或在 Agent 设置「所在群」添加 | `mobe message group members add <g.…> <名字>` | Agent 出现在群成员中。在群里 @ 它能得到回复，回复者是 Agent | 没有权限时说明原因。添加结果未知时先读成员表再决定 | 现有 `conversations.members.add`。GUI：Agent 设置增加「所在群」列表（读成员表），可从这里添加 |
| D2 在群里提问 | D1 之后 | 在群里 @ Agent 提问 | `mobe message send --conversation <g.…> --mention <名字> "…"` | 只有被提及的 Agent 回复，回复在原群 | 同 C1 | 现有 |
| E1 换模型或 harness | Agent 运行中 | 「运行」→ 默认 harness → 改模型，或把 Codex 换成 Claude Code | `mobe agent model configure <名字> --harness <harness> --model <模型> …`，再 `mobe agent stop <名字>` 和 `mobe agent start …` | 保存后提示「重启后生效」，可一键重启。对话历史、群成员身份、头像都不变 | 重启失败时可以回到原设置。结果未知时先读状态 | 现有。GUI：变更摘要沿用 cell 变更对比。**CLI 缺口 G5**：没有 `restart`，需先 stop 再 start |
| E2 添加附加 harness | 已有默认 harness | 「运行」→「＋ 添加 harness」，填名字，选 harness 和模型 | **CLI 缺口 G6**：只能写一个 JSON 片段后 `mobe agent cell apply <名字> --expected-revision <n> --file <文件>`，再 `mobe agent model configure … --member <名字>` | 新的附加 harness 列在默认 harness 下面。**入口保持不变**。用户可以单选更换入口 | 不会因为添加而出现「请先选择入口成员」导致无法启用 | GUI：添加时保留原入口（写入 `cell.entry`）。daemon 可选：入口为空时写入原入口。CLI：新增 `mobe agent harness add\|remove\|list` |
| E3 更换入口 | S3 | 「运行」→ 在某个 harness 上选「设为入口」 | **CLI 缺口 G7**：只能用 `agent cell apply` 改 `cell.entry` | 之后发给 Agent 的消息由新入口接收，仍以 Agent 身份回复 | 新入口没有模型或不在线时不允许切换，并说明原因 | CLI：新增 `mobe agent entry set <名字> <harness 名>` |
| E4 停用 | Agent 运行中 | Agent 设置 → 停用 | `mobe agent stop <名字>` | 状态变为未运行。对话仍可阅读，发送时提示「Agent 已停用，启用后回复」 | 停止结果未知时先读状态，不重复停止 | 现有 `agent.stop`。GUI：对话页显示停用状态 |
| E5 删除 | 自建 Agent | Agent 设置 → 删除，确认 | `mobe agent destroy <名字> --yes` | Agent 从列表、通讯录和侧栏消失，群里显示已离开 | 删除前用 `agent.destroy.preview` 列出影响 | 现有 `agent.destroy`、`agent.destroy.preview`。**CLI 缺口 G8**：CLI 没有删除前预览 |
| E5b 停用或重置主 Agent | 主 Agent（mobe） | 设置页**没有「删除」**。「停用」同 E4；「重置」确认后清除配置，回到 A1 选 harness | 停用：`mobe agent stop <名字>`；重置：**CLI 缺口 G12**（建议 `mobe agent reset <名字>`）。`mobe agent destroy` 对主 Agent 拒绝，返回 `MAIN_AGENT_UNDELETABLE` 并提示停用或重置 | 身份、地址、对话历史保留；重置后 mobe 没有 harness，提示「给 mobe 选一个 harness」 | 重置失败时保持原配置，说明原因 | daemon：按标记拒绝删除，新增重置方法。契约：新错误码和重置方法。GUI：主 Agent 设置页去掉删除、加重置 |

### CLI 缺口与命名差异

| 编号 | 缺口或差异 | 建议 |
| --- | --- | --- |
| G1 | 第三方依赖（harness 程序）的检查和安装只在 GUI（`user.provider.tools.*`） | `mobe provider tools [inspect\|install]`，或放到 `mobe doctor` |
| G2 | 没有列出可选模型的命令 | `mobe provider models --harness <harness>` |
| G3 | `agent model configure` 要手填三个修订号和操作编号 | 不传时读取当前修订、自动生成编号，`--json` 仍返回它们以便重试 |
| G4 | `message conversation list` 只按对话列出 | 增加 `--by-peer`，与侧栏一致 |
| G5 | 没有 `agent restart` | 增加，或 `agent start` 对运行中的 Agent 给出明确提示 |
| G6 | 增删 harness 只能写 cell JSON | `mobe agent harness add <Agent> <名字> --harness <harness>`、`remove`、`list` |
| G7 | 换入口只能写 cell JSON | `mobe agent entry set <Agent> <harness 名>` |
| G8 | 删除前没有预览 | `mobe agent destroy --dry-run` |
| G11 | 没有按主 Agent 标记找到 mobe 的写法 | `mobe agent list --main`，或接受 `main` 作为 Agent 选择符 |
| G12 | 没有重置命令；`destroy` 不识别主 Agent | 新增 `mobe agent reset <名字>`（清除配置、保留身份与历史）；`mobe agent destroy` 对主 Agent 返回 `MAIN_AGENT_UNDELETABLE` |
| N1 | CLI 用 `--member`，GUI 将用「附加 harness」 | 帮助文本写「附加 harness 的名字」，参数名保留 `--member` 作兼容，新命令用 `harness` |
| N2 | `agent start` 的参数叫 `harness_kind`，`agent create` 叫 `--preferred-harness` | 帮助文本统一说「harness」，`--preferred-harness` 说明为「默认 harness」 |
| N3 | `agent create --provider/--model` 是创建时的偏好，与本机模型账号和 B3 选模型不是一回事 | 帮助文本说明它只是偏好，模型以 `agent model configure` 为准 |
| N4 | `mobe agent provider`（按 Agent 保存原生登录）与 `mobe provider`（本机模型账号）同名不同义 | 按 GLOSSARY 已定的退役计划处理；在退役前的帮助文本中提示改用 `mobe provider` |

## 本机模型账号旅程

### 现状与 bug

首次使用卡片的标题是「为 mobe 配置 AI 引擎」（`gui/src/app/first-use/FirstUseSetupCard.tsx`），设置页叫「接入 AI」「已接入的 AI 引擎」（`gui/src/app/first-use/DeviceSettings.tsx`）。两处的操作都是让 daemon 在本机模型网关 Magpie 里登录服务商或保存 Key（`user.provider.*`，GUI 组件 `gui/src/features/model/impl/views/EngineSetup.tsx`、`DeviceTools.tsx`）。

**这是 GUI 的 bug**：

- 配置的不是 mobe，也不是任何一个 Agent，而是这台设备的模型账号。配完后 mobe 仍然不会回答。
- 「AI 引擎」一会儿指 harness（Codex、Claude Code、Pi），一会儿指服务商的授权，一会儿指「本机 Agent 已绑定模型的引擎」（设置页只列已被 Agent 用到的引擎）。用户看不到自己到底有哪些账号。
- 第一步先让人选 harness 再选授权方式，把「用哪个 AI 程序」和「用哪个账号付费」混在一起。

改法：所有这些入口统一叫**本机模型账号**，按服务商和账号列出，与 harness 分开；harness 只在 Agent 的「运行」一节出现。

### 旅程

| 步骤 | 初态 | GUI 操作 | CLI 命令 | 期望 | 失败处理 | 需要 |
| --- | --- | --- | --- | --- | --- | --- |
| M1 查看账号 | 任一 | 设置 → 本机 → 本机模型账号 | `mobe provider list` | 按服务商列出账号和 Key：名称、类型（账号登录 / Key）、是否启用。没有账号时写「还没有本机模型账号」。不把「已保存」写成「可用」 | Magpie 不可达时说明是网关的问题，给「重新检查」，不能显示成「没有账号」 | 现有 `user.provider.list`、`user.provider.catalog`。GUI：替换「接入 AI」「已接入的 AI 引擎」 |
| M2 用账号登录添加 | M1 | 「添加」→ 选服务商 → 账号登录，在浏览器完成授权 | `mobe provider login <服务商> --subscription` | 显示链接和代码，等待完成。完成后列表多一行 | 取消或超时后列表不变，可以重来。结果未知时先刷新列表 | 现有 `user.provider.login`、`login.status`、`login.cancel` |
| M3 用 Key 添加 | M1 | 「添加」→ 选服务商 → API Key，粘贴 | `mobe provider login <服务商> --stdin` | 保存后列表多一行，Key 不回显。提示「已保存」，不说「已验证」 | Key 格式不对时当场说明。保存结果未知时先刷新列表 | 现有 |
| M4 检查状态 | 有账号 | 在账号行看状态，点「检查」 | **CLI 缺口 G9**：没有单独检查命令；`mobe doctor` 只看模型目录是否可读 | 分别显示：网关是否在线、账号是否启用、能否列出模型 | 每一项单独报告，不合成一个「失败」 | CLI：`mobe provider check [<服务商>]`，或在 `mobe doctor` 中按账号列出 |
| M5 启用或停用 | 有多个账号 | 账号行的开关 | **CLI 缺口 G10**：没有命令（GUI 用 `user.provider.setEnabled`） | 停用后，用这个账号模型的 Agent 显示「模型账号已停用」 | 最后一把正在使用的 Key 不能停用，说明原因 | CLI：`mobe provider enable\|disable` |
| M6 删除 | 有账号 | 账号行 → 删除，确认 | `mobe provider logout <服务商> --key-id <编号> \| --account-id <编号> --yes` | 列表少一行。正在用这个账号的 Agent 在设置里提示需要换模型 | 删除前列出受影响的 Agent | 现有 `user.provider.logout`。GUI/daemon：删除前列出受影响的 Agent |
| M7 被 Agent 使用 | 有账号 | 在任一 Agent 的「运行」里选模型（B3） | 同 B3 | 所有 Agent 的模型列表都来自本机模型账号；同一个账号可被多个 Agent 使用 | 同 B3 | 同 B3 |

首次使用：登录后的首页不再叫「为 mobe 配置 AI 引擎」。登录后 mobe 已经存在（见[下一节](#mobe-是不是一个-agent)），首页就是 A1：给 mobe 选 harness，缺账号时就地进入 M2/M3。

## mobe 是不是一个 Agent

负责人 2026-12-20 的看法：**mobe 就是一个普通的 Agent，只是被加入了个人组织之中。** 下面先列今天的实现和组织模型中的对应物，再列负责人已经给出的回答。

### 今天的实现

- **mobe 头像没有身份。** `gui/src/features/chat/impl/recents/MobeCard.tsx` 文件头写明：内置助手在会话目录里没有地址。点头像后要先选一个个人 Agent，草稿转给它，在它的对话里确认发送（`gui/src/features/chat/impl/assistant/QuestionPicker.tsx`）。
- 这是 2026-12-16 反馈 11 的处理结果：「没有内置接收人时，用户先选个人 Agent……没有新增内置助手」（[反馈汇总](../../gui-feedback-2026-12-16/README.md)，[实测记录](../../../notes/gui-feedback-2026-12-16/question.md)）。这一条没有登记在决策索引里。
- #1265 的 05–08 却写着「直接启用原有 mobe 会话」「个人对话必须直接发给 mobe」，与实现不一致。

### 组织模型中的对应物

| 概念 | 今天是什么 | 依据 |
| --- | --- | --- |
| Agent | 由一个或多个 harness 组成的 cell，有持久身份 `a.<id>` | `GLOSSARY.md` agent、cell 条目 |
| cell / conversation | cell 是实体如何组织，conversation 是主体之间如何交互，两者无层次关系 | `GLOSSARY.md`「cell、PAC、conversation」一节；[11-03 模型](../../cell-thread-conversation-model-2026-11-03.md) |
| 个人组织 | 登录后自动获得的默认组织，**就是一个普通根组织**，只有本人是人类成员，名字是「<用户名>的个人组织」。每个账号一个（BetterAuth 登记表对 `type = personal` 按创建者唯一） | [决策 d-ordinary-org](../../../reference/decisions.md#d-ordinary-org)；[Tailnet 统一设计](../../tailnet-module-unification-2026-12-12.md) 2026-12-14 裁定；`src/mobe/core/app/daemon_wiring/onboarding/org_registry.py`（默认名称） |
| 个人空间 | 已无独立的个人空间：个人组织的收件存储已删除，本机凭据和 owner 记录只在本机 `state/` 下 | `contract/daemon-request/README.md`「Org membership receiver and binding semantics」 |
| Agent 的组织归属 | Agent 可以零归属，`agent.create` 不接受组织参数。组织的 Agent 列表由人类成员发布的 Agent 汇总得出，不需要 Agent 逐个加入。显式归属写入保留为后续设计 | [Agent 与组织归属](../../agent-org-membership-2026-11-18.md)；[决策 d-org-membership](../../../reference/decisions.md#d-org-membership)（已退役） |
| 默认 harness | 每个普通 Agent 的 cell 自动含一个以 Agent 地址为名的 harness | `src/mobe/core/domain/cells/runtime/agents.py` `agent_cell_spec` |

按这张表，「mobe 是一个普通 Agent，被加入个人组织」在今天的数据上意味着：mobe 是本人的一个普通 Agent cell；因为个人组织的人类成员只有本人，它自然出现在个人组织的 Agent 列表中，不需要新的归属机制。

### 负责人已给出的回答（2026-12-20）

| 方面 | 回答 | 对旅程和实现的含义 |
| --- | --- | --- |
| mobe 是什么 | mobe 是侧栏左上角置顶的那个 Agent：一个**普通 Agent，带「主 Agent」标记**。系统按标记识别它，不按名字。默认名字是 mobe，可以随意改名 | 配置页、命令和能力与其他 Agent 完全相同。daemon 在 Agent 记录上保存标记，`agent.list` 返回它，GUI 和 CLI 按标记找主 Agent。改名（`mobe agent rename`）不影响识别 |
| 每台设备一个 | 每台设备一个，登录后创建，创建时**没有 harness** | 登录完成后由 daemon 幂等创建（按标记判断是否已存在，重复登录不会建出第二个）。没有 harness 时 mobe 已有地址和对话，但不能回复，A1 引导用户选 harness。换设备后是另一个 mobe，历史不跟随 |
| `mobe-user` | `mobe-user`（代表本人的内部 Agent，没有 harness）只在内部使用，从不显示，不进入界面和本旅程 | 本文其余部分不再提及它。主 Agent 与 `mobe-user` 是两个不同的 Agent |
| 组织归属 | 不显式写入组织归属 | 沿用「人类成员发布的 Agent 自动出现在组织中」，主 Agent 因此出现在个人组织里 |
| 侧栏和通讯录 | 侧栏顶部置顶，不在「最近」列表里重复；通讯录里与其他 Agent 一样正常列出 | 侧栏按对象合并时排除主 Agent；通讯录不做特殊处理 |
| 已有决定 | 以上推翻反馈 11 的「没有新增内置助手」 | 决策索引 [d-agent-journey](../../../reference/decisions.md#d-agent-journey) 已登记。`QuestionPicker`「选择接收人」不再是 mobe 头像的入口 |

### 主 Agent 不能删除（负责人 2026-12-20 选定方案 A）

主 Agent 不能删除，只能**停用**或**重置**。重置清除它的配置（harness、模型、工作目录和启动参数），保留身份、地址和对话历史，之后像 A1 一样重新选 harness。侧栏顶部因此永远有 mobe。

| 方面 | 结果 |
| --- | --- |
| GUI | 主 Agent 的设置页不显示「删除」，显示「停用」和「重置」。重置前确认，说明会清除哪些配置、保留哪些内容 |
| CLI | `mobe agent destroy` 对主 Agent 拒绝，返回明确的错误码（建议 `MAIN_AGENT_UNDELETABLE`，需在契约和 daemon 错误表登记），提示改用 `mobe agent stop` 或重置命令。重置是单独的命令，今天没有（缺口 G12） |
| daemon | `agent.destroy` 和 `agent.destroy.preview` 按主 Agent 标记拒绝；新增重置方法 |

未采用的方案 B：可以删除，删除后在「新建」中重新创建 mobe。

## 验收记录方式

沿用 #1265：记录 internal 版本、操作系统、账号与初态（S0–S3）。每一步分别记录 GUI 和 CLI 的实际操作与结果，结果写通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用。GUI 独有的按钮和布局对 CLI 记为不适用并说明。模型回复用真实或受控模型实测，原型和单元测试不能代替。

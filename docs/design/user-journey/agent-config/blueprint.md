# Agent 配置：服务蓝图

当前状态：部分实现（#1702 衔接 AC-1 至 AC-4 的主 Agent 首次配置与启动，其他场景见 #1468）。AC-2、AC-3、AC-15 中[注册或启动 Magpie 前的确认](../../../reference/decisions.md#d-magpie-service-consent)由 #1865 实现，独立 macOS 签名版验收见 #1870。工作目录归属按 [A11](../../../reference/decisions.md#d-harness-model-a11) 修订。

> **状态**　已定（负责人 2026-12-20 批准），三层写法的第一份样例（#1528），编号前缀 AC，与[产品旅程](journey.md)逐步对应。负责人 2026-12-20 对 #1456 的裁定和「mobe 是不是一个 Agent」的回答沿用 #1469，见[已定事项](#已定事项)与[主 Agent](#主-agentmobe)。本文不改变已上线行为，实现另开 `impl` 议题。

## 已定事项

负责人 2026-12-20 对 #1456 的裁定：

1. 用户看到三层：**Agent**（名字、头像、记忆、在哪些群）→ **它用什么干活**（harness 加模型，可以有多个，其中一个是默认）→ **它连到哪里**（平台接入、交接）。界面不出现「本体」「cell」「入口成员」。
2. 侧栏按对象（人、Agent、群）每个一行，同一对象的多个对话放在对象内的标签页里，与[对象内对话](../../../reference/decisions.md#d-gui-scoped)一致。
3. 「Agent 本体」改称**默认 harness**。
4. v1 限定为「创建 → 选 harness 与模型 → 首次对话 → 拉进群 → 改配置 / 停用」。done/ask 交接和外部平台推送留到 v2。
5. 「为 mobe 配置 AI 引擎」实际配置的是本机模型账号，GUI 的说法是错的。
6. mobe 是侧栏左上角置顶的主 Agent，详见[主 Agent](#主-agentmobe)。
7. 主路径是「告诉 mobe」（[d-mobe-first](../../../reference/decisions.md#d-mobe-first)）：mobe 经 skill 和命令执行，有风险的操作先确认，GUI 显示结果。
8. 负责人 2026-12-20：主 Agent 以登录用户的身份执行 `mobe` 命令；删除类和改变账号的命令一律先在对话里问，用户同意后才执行，不擅自加 `--yes`（[d-confirm-request](../../../reference/decisions.md#d-confirm-request)）。2026-12-21 起没有系统确认卡片与终端提示机制（[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)）。

t1rd 2026-12-20 对实现的裁定（#1517，实现 #1518，决策 [d-main-agent-impl](../../../reference/decisions.md#d-main-agent-impl)）：

9. **迁移：不按名字认领。** 今天的 mobe 卡片没有地址、没有对话历史，没有可迁移的内容；以前也没有代码建过名为 mobe 的 Agent。daemon 按标记新建主 Agent：名字 mobe 被用户自己的 Agent 占用时依次用 mobe-2、mobe-3……，用户原来那个 Agent 不变、仍可删除。用户之后可以改名。
10. **AC-G11 只做 `mobe agent list --main`。** 把 `main` 当作 Agent 选择符会改变名为 main 的已有 Agent 的行为，本线不做，记为后续缺口（见 AC-G11）。
11. **重置对所有普通 Agent 开放**，不只主 Agent；内部 `mobe-user` 仍拒绝（`USER_AGENT_IMMUTABLE`）。GUI 对每个 Agent 都提供「重置」，CLI 与 GUI 一致。
12. **主 Agent 不能搬走**（t1rd 2026-12-21，#1570 MD-G7）：`teleport.run`（含 dryRun）对它返回 `MAIN_AGENT_NOT_MOVABLE`。

## 用词

产品旅程不出现系统用语。GUI、CLI 帮助文本和错误提示按下表写，右列是代码与契约中的写法。

| 产品旅程 | GUI 与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 助手、Agent | Agent | agent cell，`a.<id>` |
| AI 程序 | harness（Claude Code、Codex、Pi） | `harness_kind`、cell member |
| 先接消息的程序 | 入口（只有一个 harness 时不显示） | `cell.entry` |
| 第一个程序 | 默认 harness（地址即 Agent 地址，使用 Agent Cell 持有的工作目录） | 省略 `--member` 的 member |
| 帮手程序 | 附加 harness | `--member <名字>` |
| 模型账号 | 本机模型账号（这台设备在模型网关 Magpie 里的服务商账号或 Key，本机所有 harness 共用） | `user.provider.*`，CLI `mobe provider` |
| 话题 | 对话（同一对象可有多个，对象内用标签切换） | conversation |

## 初态

| 编号 | 初态 |
| --- | --- |
| S0 | 本机没有任何模型账号，没有自建 Agent；mobe 已存在、没有 harness |
| S1 | 有可用的本机模型账号，没有自建 Agent |
| S2 | 有一个运行中的 Agent，只有默认 harness |
| S3 | 有一个 Agent，带一个附加 harness |

## mobe 的执行方式

「告诉 mobe」的步骤里，mobe 按公开 skill [`skills/mobe/`](../../../../skills/mobe/SKILL.md) 调用 `mobe` 命令，命令再调用 daemon 方法。所以每一步 mobe、CLI 和 GUI 落到同一个 daemon 方法上，结果和错误码相同。

主 Agent 以登录用户的身份执行这些命令。删除类和改变账号的命令（`destroy`、`reset`、`stop`、`provider logout`、停用账号、改群成员等）一律先在对话里问：说明将要执行什么、会有什么影响，用户同意后才执行，不擅自加 `--yes`；用户不同意或没有回答都不执行。这是 `skills/mobe/` 的行为约定，daemon 不把关（[d-confirm-request](../../../reference/decisions.md#d-confirm-request)、[d-agent-acts-as-user](../../../reference/decisions.md#d-agent-acts-as-user)）。下文各步「确认」一行写的就是 mobe 要在对话里说明的内容。

## 逐步对照

#1469 的旧编号写在每节标题后，便于对照。

### AC-1 第一次打开 mobe（旧 A1、B1）
- mobe：不适用（起步，mobe 还没有 harness）
- 确认：无
- daemon：登录后按主 Agent 标记幂等创建 mobe；`agent.list` 返回标记；本机程序检查与安装 `user.provider.tools.*`
- 错误：读取失败不能显示成「未配置」
- GUI：`MobeCard` 直接打开 mobe 的对话（不再经 `QuestionPicker`「选择接收人」）；没有 harness 时提示选择，缺程序时就地安装
- CLI：`mobe message send --to <mobe 的名字或地址> "…"`；`mobe agent create … --preferred-harness <harness>` 的等价写法对 mobe 不适用
- 手机：不适用
- 缺口：AC-G11（按标记找到 mobe）、AC-G1（CLI 检查与安装程序）；daemon 幂等创建与标记由 #1518 实现

### AC-2 添加模型账号（旧 B2、M2）
- mobe：不适用（起步）
- 确认：添加前读取账号和目录沿用 AC-15。订阅登录另在浏览器授权
- daemon：`user.provider.login`、`user.provider.login.status`、`user.provider.login.cancel`
- 错误：授权、保存分别报告；超时或结果未知给「重新检查」
- GUI：在原页嵌入添加流程，完成后回到原页并刷新模型列表
- CLI：`mobe provider login <服务商> --subscription`
- 手机：不适用
- 缺口：无

### AC-3 给 mobe 选模型（旧 B3、B4）
- mobe：不适用（起步）
- 确认：读取模型列表时只连接已有网关。需要注册或启动服务时，GUI 先征得本次同意
- daemon：`user.provider.models`，`agent.model.configure`，`agent.start`
- 错误：模型列表失败带原因（网关不在线、身份无法核对、访问被拒、管理密钥无法核对、超时），坏行跳过并标不完整（#1475）；保存成功、启动失败分开报告
- GUI：模型选择器，「保存并启动」一次完成
- CLI：`mobe agent model configure <名字> --harness <harness> --model <模型> --binding-revision … --cell-revision … --operation-id …`，再 `mobe agent start <harness> --name <名字>`
- 手机：不适用
- 缺口：AC-G2（CLI 列模型）、AC-G3（修订号与操作编号要手填）

### AC-4 和 mobe 第一次对话（旧 C1）
- mobe：被对话的对象
- 确认：无
- daemon：`message.send`、`conversations.history`
- 错误：不能发送时保留输入；回复未到显示等待
- GUI：mobe 的对话页
- CLI：`mobe message send --to <mobe> "…"`、`mobe message history …`
- 手机：已配对时可收发（见[手机配对](../mobile-pairing/journey.md)）
- 缺口：无

### AC-5 让 mobe 建助手（旧 A2、B1、B3、B4）
- mobe：skill `skills/mobe/references/agents.md`「Create」「Choose the model」；命令 `mobe agent create --name <名字> --preferred-harness <harness> [--cwd <目录>]`、`mobe agent model configure …`、`mobe agent start <harness> --name <名字>`
- 确认：执行前复述名字、harness、模型、目录
- daemon：`agent.create`、`agent.model.configure`、`agent.start`
- 错误：名字占用；保存成功、启动失败分开；结果未知先 `agent.list` 核对，不重提（沿用[创建后入口](../../agent-created-entry.md)）
- GUI：新建 → 创建 Agent，创建后直达设置页「运行」一节；mobe 完成后 GUI 打开新 Agent 的对话
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：AC-G3（mobe 也要手填修订号）、AC-G14（mobe 完成后让 GUI 打开指定对象）

### AC-6 和助手对话（旧 C1）
- 同 AC-4，对象换成新 Agent；回复者显示 Agent 名字，不显示 harness 名

### AC-7 再开一个话题（旧 C2）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`message.send`（新对话），`conversations.list`（`peer`、`groupId` 已有）
- 错误：创建结果未知时刷新核对
- GUI：对象内「＋」标签；侧栏按对象合并，未读为各对话之和
- CLI：`mobe message send --to <名字> --conversation <新对话编号> …`
- 手机：UNKNOWN
- 缺口：AC-G4（CLI 没有按对象汇总的对话列表）

### AC-8 让 mobe 把助手拉进群（旧 D1）
- mobe：skill `skills/mobe/references/messages.md`「Groups and mentions」；命令 `mobe message group members add <g.…> <名字>`
- 确认：说明群里其他人可见、可 @
- daemon：`conversations.members.add`
- 错误：无权限说明原因；结果未知先读成员表
- GUI：群 → 成员 → 添加；Agent 设置增加「所在群」列表
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：GUI「所在群」列表未实现

### AC-9 在群里问助手（旧 D2）
- mobe：不适用（GUI 为先）
- daemon：`message.send`（带提及）
- GUI：群对话
- CLI：`mobe message send --conversation <g.…> --mention <名字> "…"`
- 手机：已配对时可收发
- 缺口：无

### AC-10 换模型（旧 E1）
- mobe：命令 `mobe agent model configure <名字> --harness <harness> --model <模型> …`，再 `mobe agent stop <名字>`、`mobe agent start …`
- 确认：说明需要重启、会中断进行中的回答
- daemon：`agent.model.configure`、`agent.stop`、`agent.start`
- 错误：重启失败可回到原设置；结果未知先读状态
- GUI：「运行」→ 默认 harness → 改模型，保存后可一键重启
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：AC-G5（没有 restart）、AC-G3

### AC-11 给助手加帮手（旧 E2、E3）
- mobe：只能写 cell JSON 后 `mobe agent cell apply <名字> --expected-revision <n> --file <文件>`，再 `mobe agent model configure … --member <名字>`；换入口同样改 `cell.entry`
- 确认：复述新增的 harness 与入口
- daemon：`agent.cell.update`、`agent.model.configure`
- 错误：新入口没有模型或不在线时拒绝切换
- GUI：「运行」→「＋ 添加 harness」，添加时保留原入口；「设为入口」
- CLI：同 mobe 的命令
- 手机：不适用
- 缺口：AC-G6（增删 harness）、AC-G7（换入口）；对 mobe 来说手写 JSON 尤其容易出错

### AC-12 停用（旧 E4）
- mobe：命令 `mobe agent stop <名字>`
- 确认：是
- daemon：`agent.stop`
- 错误：结果未知先读状态
- GUI：Agent 设置 → 停用；对话页显示已停用
- CLI：同上
- 手机：UNKNOWN
- 缺口：无

### AC-13 删除（旧 E5）
- mobe：现在用命令 `mobe agent destroy <名字> --yes`；AC-G8 实现后先 `--dry-run`，用户同意后按编号执行
- 确认：先列影响（`agent.destroy.preview`）
- daemon：`agent.destroy.preview`、`agent.destroy`；不想删时可改为重置（`agent.reset.preview`、`agent.reset`，所有普通 Agent 可用）
- 错误：失败时不改动
- GUI：Agent 设置 → 删除，确认框列影响；每个 Agent 也有「重置」
- CLI：同上
- 手机：不适用
- 缺口：AC-G8（CLI 删除前预览，mobe 需要它来列影响）

### AC-14 重置 mobe（旧 E5b）
- mobe：`mobe agent reset <名字>`（AC-G12，S2 #1519）；`mobe agent destroy` 对主 Agent 拒绝
- 确认：`agent.reset.preview` 列出清除（有自定义工具权限规则时排在最前，先禁止后允许，并说明重新选 harness 后用默认规则、需要重新设置；主 Agent 没有默认的禁止规则，改为说明重置后没有任何禁止规则；harness、模型绑定、启动规格、启动参数、工作目录、首选与上次 harness、上次会话、模型与运行事实；附加 harness 成员列出名字）与保留（地址、名字、头像、记忆、对话、群、平台接入、主 Agent 标记；后两项只在有时列出）的内容；断开平台由用户另行操作
- daemon：`agent.destroy`、`agent.destroy.preview` 与 PAC 回收按主 Agent 标记拒绝或跳过，返回 `MAIN_AGENT_UNDELETABLE`；`teleport.run` 返回 `MAIN_AGENT_NOT_MOVABLE`；`agent.reset.preview` / `agent.reset` 先停运行再清除（[契约](../../../../contract/daemon-request/README.md#main-agent-and-agent-reset)）
- 错误：`MAIN_AGENT_UNDELETABLE`、`MAIN_AGENT_NOT_MOVABLE` 已登记；重置被 `PREVIEW_STALE` 拒绝时保持原配置
- GUI：主 Agent 设置页没有「删除」，有「停用」「重置」
- CLI：停用 `mobe agent stop <名字>`；重置 `mobe agent reset <名字>`
- 手机：不适用
- 缺口：AC-G12

### AC-15 查看账号（旧 M1、M4）
- mobe：命令 `mobe provider list`
- 确认：已运行时可直接查看。GUI 无法确认服务正在运行时先询问，自动读取不注册或启动服务。参数不兼容时按[旧端恢复流程](../../magpie-service-consent.md#旧版拒绝或参数不兼容)明确允许后只展示账号列表。命令行沿用原规则
- daemon：`user.provider.list`、`user.provider.catalog`
- 错误：网关不可达时说明，不显示成没有账号
- GUI：设置 → 本机 → 本机模型账号（替换「接入 AI」「已接入的 AI 引擎」）
- CLI：`mobe provider list`
- 手机：不适用
- 缺口：AC-G9（按账号检查状态）

### AC-16 再加一个账号（旧 M2、M3）
- mobe：订阅登录可用 `mobe provider login <服务商> --subscription` 并转述链接；Key 不经对话，mobe 请 GUI 打开添加页
- 确认：浏览器授权
- daemon：`user.provider.login*`
- 错误：Key 格式不对当场说明；结果未知先刷新
- GUI：「添加」→ 选服务商 → 账号登录或粘贴 Key
- CLI：`mobe provider login <服务商> --subscription | --stdin`
- 手机：不适用
- 缺口：AC-G14（mobe 让 GUI 打开指定页面）

### AC-17 停用或删除账号（旧 M5、M6）
- mobe：`mobe provider disable|enable <服务商>` 必选 `--key-id <编号>` 或 `--provider-wide`。退出用 `mobe provider logout <服务商>`，指定一把密钥或一个订阅账号。
- 确认：停用或退出先用 `--dry-run` 列出确定失去选择和可能受影响的本机成员，提示主 Agent 和未核实部分。明确同意后用 `--impact-version <版本> --yes` 提交。启用单独确认。
- daemon：`user.provider.impact`、`user.provider.setEnabled`、`user.provider.logout`。预览变化拒绝写入，成功后区分新失去的模型与无法复查。
- GUI：点击停用、删除 Key 或退出账号先显示两类成员清单和未核实部分。取消后保持原账号，确认时提交已展示的版本。版本变化需重新核对。
- 手机：遵循有效配对设备与页面同权的裁定。旧版手机不新增方法。
- 缺口：AC-G10、AC-G15 的真实安装包复验。

## 缺口

| 编号 | 缺口 | 建议 |
| --- | --- | --- |
| AC-G1 | 程序检查与安装只在 GUI（`user.provider.tools.*`） | `mobe provider tools [inspect\|install]`，或放到 `mobe doctor` |
| AC-G2 | 没有列出可选模型的命令 | `mobe provider models --harness <harness>`，见[设计](../../cli-model-select-and-preview-2026-12-22.md) |
| AC-G3 | `agent model configure` 要手填两个修订号和操作编号 | 不传时读取当前修订、自动生成编号，`--json` 仍返回它们，见[设计](../../cli-model-select-and-preview-2026-12-22.md) |
| AC-G4 | `message conversation list` 只按对话列出 | 增加 `--by-peer` |
| AC-G5 | 没有 `agent restart` | 增加，或 `agent start` 对运行中的 Agent 给出明确提示 |
| AC-G6 | 增删 harness 只能写 cell JSON | `mobe agent harness add\|remove\|list` |
| AC-G7 | 换入口只能写 cell JSON | `mobe agent entry set <Agent> <harness 名>` |
| AC-G8 | 删除前没有预览 | `mobe agent destroy <名字> --dry-run`，同意后 `--operation-id <编号> --yes`，重置相同，见[设计](../../cli-model-select-and-preview-2026-12-22.md) |
| AC-G9 | 没有按账号检查状态的命令 | `mobe provider check [<服务商>]` |
| AC-G10 | 命令已接入，待实机复验 | `mobe provider enable\|disable`，见[设计](../../provider-account-impact-2026-12-22.md) |
| AC-G11 | 没有按主 Agent 标记找到 mobe 的写法 | 本线做 `mobe agent list --main`（`agent.list` 行的 `main`）。**仍是缺口**：`main` 作为 Agent 选择符不做（会改变名为 main 的已有 Agent），作为后续可选项 |
| AC-G12 | 没有重置命令；`destroy` 不识别主 Agent | `mobe agent reset <名字>`（经 `agent.reset.preview` / `agent.reset`，任何普通 Agent 可用）；`destroy` 对主 Agent 返回 `MAIN_AGENT_UNDELETABLE` |
| AC-G14 | mobe 完成操作后不能让 GUI 打开指定对象或页面 | 新增，供 AC-5、AC-16 使用 |
| AC-G15 | 影响清单已接入，待实机复验 | daemon 提供预览，GUI 与 CLI 共用，见[设计](../../provider-account-impact-2026-12-22.md) |
| AC-N1 | CLI 用 `--member`，GUI 用「附加 harness」 | 帮助文本写「附加 harness 的名字」，新命令用 `harness` |
| AC-N2 | `agent start` 的参数叫 `harness_kind`，`agent create` 叫 `--preferred-harness` | 帮助文本统一说「harness」 |
| AC-N3 | `agent create --provider/--model` 只是偏好 | 帮助文本说明模型以 `agent model configure` 为准 |
| AC-N4 | `mobe agent provider` 与 `mobe provider` 同名不同义 | 按 GLOSSARY 已定的退役计划处理 |

## 主 Agent（mobe）

负责人 2026-12-20：mobe 就是一个普通的 Agent，带「主 Agent」标记，在个人组织里。

| 方面 | 回答 | 对实现的含义 |
| --- | --- | --- |
| mobe 是什么 | 侧栏左上角置顶的普通 Agent，带「主 Agent」标记，按标记识别，默认名字 mobe，可改名 | daemon 在 Agent 记录上保存标记，`agent.list` 返回它；改名（`mobe agent rename`）不影响识别 |
| 每台设备一个 | 登录后创建，创建时没有 harness | daemon 幂等创建；换设备后是另一个 mobe，历史不跟随 |
| `mobe-user` | 只在内部使用，从不显示 | 与主 Agent 是两个不同的 Agent |
| 组织归属 | 不显式写入 | 人类成员发布的 Agent 自动出现在组织中 |
| 侧栏和通讯录 | 侧栏顶部置顶，不在「最近」里重复；通讯录正常列出 | 侧栏按对象合并时排除主 Agent |
| 删除 | 不能删除，只能停用或重置（方案 A） | 见 AC-14 |
| 已有决定 | 推翻反馈 11 的「没有新增内置助手」 | [d-agent-journey](../../../reference/decisions.md#d-agent-journey) |

今天的实现：`gui/src/features/chat/impl/recents/MobeCard.tsx` 文件头写明内置助手在会话目录里没有地址，点头像后要先选一个个人 Agent（`QuestionPicker.tsx`）。这是 2026-12-16 反馈 11 的处理结果（[反馈汇总](../../gui-feedback-2026-12-16/README.md)）。组织模型的依据见 [d-ordinary-org](../../../reference/decisions.md#d-ordinary-org)、[Agent 与组织归属](../../agent-org-membership-2026-11-18.md)和 `src/mobe/core/domain/cells/runtime/agents.py` 的 `agent_cell_spec`。

## 验收记录

每一步分别记录 mobe、GUI 和 CLI 的实际操作与结果（通过 / 有条件通过 / 不通过 / 受阻 / 未测 / 不适用），并核对三者落到同一个 daemon 方法、得到同样的结果和错误码。模型回复用真实或受控模型实测。

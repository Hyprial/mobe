# 31　dev 已增加主对话，选模型仍有两道不同的门槛

当前状态：未实现

状态行仅指 #1239 的自动检查方案。2026-12-21 上海时间，比较 #1602 的 `2c0c52b31` 与 #1536 的 `93b2b7bc47085dcd08084703be948a1b40633344`。主对话和模型实测固定在后者。下文另列后续版本和重连专测。开发分支上的功能和安装版发布分别核算。这里只做调查。

**最有判别力的例子是选模型。** 假如检查以“都有 `agent.model.configure`”为通过标准，CLI 和网页都能拿分。真正让用户选择相同模型时，网页生成不带连接引用的网关选择。CLI 对 Pi、Claude 和 Codex 都要求提供连接引用。带引用的保存请求又只允许 Pi 的 headless 模式。一个同名方法，涉及两种不同的使用方式。应当分别核查，连同拒绝发生在哪一步一起记录。

[主对话与配置的 20 条观察](../../notes/cli-gui-1239-2026-12-20/entry-93b2b7bc.csv) · [16 组模型选择对照](../../notes/cli-gui-1239-2026-12-20/model-93b2b7bc.csv) · [上轮重置与授权](30-main.md) · [命令](latest-cli.csv) · [方法](latest-methods.csv)

## 需要登记的六条

| 编号 | 定位 | 观察 | 建议评审 |
| --- | --- | --- | --- |
| A30 | C107、M045、M046、M248 | CLI 无法表达 Pi、Claude、Codex 的六组纯网关选择。加连接参数也改变了来源。网页选择器和逻辑模型路径有证据，未证实成功绑定 | 先由产品裁定 CLI 支持哪几类来源。再决定需要更改参数还是声明差异。保留用户明确选择的来源，拒绝后不能自动改用别的凭据 |
| D16 | C107、M045、Agent 操作指引 | skill 把连接参数写成可追加。当前 CLI 仅 Jev 允许省略。方法形状接受的组合也多于实际能通过的保存组合 | 逐种核准帮助、skill、契约示例与拒绝原因。兼容识别的组合可以明确拒绝，不承诺全部可用 |
| A31 | C105–107、M022、M023、M045、M046 | “给 mobe 选一个 harness”先到运行页。实际选择要去成员页，选程序后未填模型仍可到确认，发布被拦截。只写 kind 可以让提示消失 | 确定提示承诺选程序还是完成可用配置，验收应分别检查落点、保存、启动和首个回复 |
| U25 | 主对话、编辑、建群、测试环境 | 窄屏脚本刷新群表单后找返回按钮超时。真实取消路径另测成功。合成身份读个人档案 403。单测有控制台告警 | 区分导航状态、授权条件和测试告警，保留原失败。不能据此认定用户无法取消、个人资料线上失败或整套无告警 |
| A32 | M040、M022、M087、M131 | 原私聊静默验收要求不读 Agent 列表，新入口在可见页每十秒刷新，两个版本原件各跑两次，旧两次通过、新两次失败 | 决定空闲目录读取的许可范围，保留不重发和历史不空转要求 |
| A33 | C007、C031、M150、M204 | 停机后 daemon 已恢复，未登录的原 GUI 仍可能无法继续 | 关联 #1621 及候选 #1622，见下文四版重连对照 |

## 主对话能做什么

在独立本机 home 以[仓库 GUI 测试资料](../../../tests/support/gui_home/prepare.py)绑定合成主人，启动本树 daemon、原生 actor、生产构建的网页和 Chrome 159.0.8154.110。视口分别为 1440 × 900 和 390 × 900，仍是同一台 Mac。测试根独立，关闭服务自动安装和邻机发现，网页跨源外发被阻止，不登录外部账号。每组重开 home，涉及重启时保留该组 home。以下对照以独立 IPC 读回为准。

1. **找人。** 两种宽度都能点侧栏的主 Agent 直接进入对话。启动可见 `agent.list` 和 `agent.cell.get` 均返回 200。`user.profile.get` 另有 403，未妨碍主对话。中文样例“协作起点”经 CLI、IPC 都被 `INVALID_AGENT_NAME` 拒绝，与 [A17](11-followup.md) 一致。`mobe agent rename mobe pilot-bot --json` 成功，原页面下一轮读取后选择提示变为新显示名。地址、ID 和 `main` 均未改变。识别依据见[主标记选择](../../../gui/src/features/chat/impl/main-agent/main-agent.ts)和[会话内读取](../../../gui/src/features/chat/impl/main-agent/use-main-agent.ts)。
2. **请它代拟消息。** 输入“给小林发消息：明天十点见”，点发送后出现确认联系人，正文单列“明天十点见”。取消前捕获到的 `message.send` 为 0。点击“给联系人发消息”也进入选择，当前没有可私聊的人。这个步骤只证明本地识别和确认入口，不能据此推断模型已收到一条指令或真人已收到消息。
3. **直接发给它。** 同一环境改发隔离文本，两个宽度都观察到一次 `message.send` 返回 200。另做桌面逐 ID 对照，`deliveries[0]` 的目标为该主 Agent，`accepted=true`、`queued=false`。按该地址请求 `message.query` 的 inbox，待处理数由 0 到 1，重启后同 ID 仍在，新开网页只看到一条。最初裸 IPC 查 outbox 漏传 actor 返回 `INVALID_ARGUMENT`。补传实际发送者后，重启前后均为 0。[查询实现](../../../src/mobe/core/app/application/messaging/inbox_surface/queries.py)第 913–935 行分别读待处理和待外发记录。`queued=false` 与收件箱有待处理消息可同时成立。没有启动真实模型或验证它能答复。
4. **从对话建群。** 快捷操作打开群表单，当前环境提示先创建组织。直接点“取消”能回到原主对话。窄屏初次探针却先刷新再找返回按钮，6.5 秒超时。重做发现刷新后回到最近列表，桌面还显示未选对话的状态。直接取消和刷新必须分开。这里没有创建组织、发送邀请或验证新群落库。

## 选择提示和最终结果是两回事

[提示按钮](../../../gui/src/features/chat/impl/main-agent/use-main-agent-chat.ts)第 55–59 行指定 `tab: 'run'`。点击确实到[运行页](../../../gui/src/features/agents/impl/edit/sections/RunSection.tsx)，这里展示本机目录和网关账号。需再点“成员”，进入“harness · 入口”的[成员编辑框](../../../gui/src/features/agents/impl/edit/sections/HarnessMemberEditor.tsx)，才能选 Codex。未填模型按“完成 → 检查并发布 → 发布”，显示“请填写模型 ID”。两种宽度均见 `agent.model.status` 200，未观察到 `agent.model.configure` 或 `agent.cell.update` 提交。刷新和重启后修订仍为 1，提示还在。展开模型列表时，`user.provider.models` 返回 500，界面提示 `gateway-address`，有重试和配置服务商入口。这里故意没有可用的模型网关，未测有可选模型的真实账号。

另在可丢弃的空白 home 执行下列命令。`kind.json` 只含初始成员的 ref、role 和 `params["cell.members"][ref].kind = "codex"`，`empty.json` 使用相同成员和空参数。ref 取第一步返回的真实成员引用，不用示例名覆盖原对象。

```sh
mobe agent cell show mobe --json
mobe agent cell apply mobe --expected-revision 1 --file kind.json --json
mobe agent cell apply mobe --expected-revision 1 --file empty.json --json
mobe agent cell apply mobe --expected-revision 2 --file empty.json --json
mobe agent cell apply mobe --expected-revision 3 --file kind.json --json
```

| 独立观察 | Cell 修订 | `preferredHarness` | 对话页 |
| --- | --- | --- | --- |
| 首开 | 1 | 空 | 要求选择 |
| 写入成员 kind | 2 | 空 | 页面保持可见，约 11 秒后提示消失 |
| 重复使用旧修订 1 | 2 | 空 | CLI 退出 1，`INVALID_ARGUMENT`，读回仍是 Codex |
| 以当前修订清除 | 3 | 空 | 约 11 秒后提示恢复 |
| 再次写入并重启 | 4 | 空 | 独立读回 kind 仍为 codex，最后一步未另点页面 |

两种宽度一致。这个提示的判定与[主 Agent 契约](../../../contract/daemon-request/README.md)相符。还要有另一个检查，验证模型绑定、启动、首次收发。[第 09 篇](09-journey.md)中运行成员的启停也要通过成员状态核对。

## 为什么模型配置必须按参数和来源对照

[skill 中的示例](../../../skills/mobe/references/agents.md)先给出程序、模型、两个修订号与操作编号，使用已存连接时再加一对参数。[CLI 实现](../../../src/mobe/cli/commands/agent/model/__init__.py)第 67–76 行要求非 Jev 必须有这对参数并补入 `authKind=connection`。[网页构造](../../../gui/src/features/agents/impl/api/model-binding.ts)第 210–226 行仅挑选 `harness`、`mode`、`model`。两者都能指向 M045，参数却会让[服务分派](../../../src/mobe/core/app/application/model_binding/configure/service.py)第 144–151 行选择不同的处理逻辑。带连接的路径第 80–83 行还会按程序和模式复核。

[参数声明](../../../src/mobe/core/edge/api/request_catalog/model/schemas.py)第 18–39 行定义了三种输入形状。已存连接的形状里有 Pi、Claude、Codex，声明允许两种模式。[业务契约](../../../contract/daemon-request/model-binding-storage.md)第 140–157 行进一步限定已存连接只支持 Pi headless，同时列出三种普通网关程序和 Jev。检查器必须同时读输入定义、CLI 参数规则、网页构造和处理器。不能只由输入形状的枚举乘积推导成功集合。

### 同一台测试机的 48 次操作

将程序取 Pi、Claude、Codex、Jev，模式取 headless、interactive，来源取纯逻辑模型、已存连接，组合 16 行。每行各用一次真实 CLI、一次网页会话内显式 HTTP、一次独立本机 IPC，每路用不同的操作编号。`M045` 直接请求与[上一节真实点击](../../notes/cli-gui-1239-2026-12-20/entry-93b2b7bc.csv)分开。每次之后均通过 `agent.model.status` 与 `agent.cell.get` 查同一成员，修订 1、绑定空、无未完操作。重启再次查修订 1。隔离网关不可用，所给连接引用特意不存在。

| 来源与使用方式 | 组合数 | CLI | HTTP 与 IPC 的业务码 | 判断 |
| --- | ---: | --- | --- | --- |
| Pi、Claude、Codex，各两种模式，不带连接参数 | 6 | 本地退出 2，`INVALID_ARGUMENT` | HTTP 500，`SERVICE_UNAVAILABLE`，IPC 同码，原因为 `gateway-unavailable` | CLI 到不了网关选择 |
| Claude、Codex，各两种模式，带连接参数 | 4 | 退出 1 | HTTP 400，`MODEL_COMBINATION_UNSUPPORTED`，IPC 同码，原因为 `runtime-option` | 添加连接参数不能补救 |
| Pi interactive，带连接参数 | 1 | 退出 1 | HTTP 400，`MODEL_COMBINATION_UNSUPPORTED`，IPC 同码，原因为 `mode` | 同上 |
| Pi headless，带连接参数 | 1 | 退出 1 | HTTP 403，`MODEL_AUTH_UNAVAILABLE`，IPC 同码，原因为 `missing` | 进入连接授权检查 |
| Jev headless，不带连接参数 | 1 | 退出 1 | HTTP 500，`SERVICE_UNAVAILABLE`，IPC 同码 | 可表达，缺网关 |
| Jev 带连接参数或 interactive | 3 | 本地退出 2 | HTTP 400，`INVALID_ARGUMENT`，IPC 同码 | 产品明确拒绝 |

**可以下结论的部分。** 上表第一行代表的六组纯逻辑选择在这个 CLI 接口不可表达。其余情况包括设计拒绝和授权条件。三条路径未发生新的持久化配置。不能把这 48 次请求写成 48 条功能故障，也没有验证模型首次推理、真实网关、密钥或已授权连接。Jev 验证可能实际请求模型，只在不具备有效地址的隔离环境核对拒绝。

### 可复核操作

以下示例省略临时 home 的建立过程。用[测试 home 帮助程序](../../../gui/tests/acceptance/support/home.mjs)及[独立 daemon](../../../gui/tests/acceptance/support/daemon.mjs)，测试专用 `MAGPIE_ADDR=127.0.0.1:0`，操作员来源，真实模型和账号均不接入。对每项取 `agent.cell.get` 返回的唯一 harness 成员，初始修订 1、绑定 0。示例中的变量指该临时对象和本次独立编号。

```sh
mobe agent model configure mobe --member "$MEMBER" --harness codex --mode headless \
  --model test/isolated-1239 --binding-revision 0 --cell-revision 1 \
  --operation-id "$FIRST" --json
mobe agent model configure mobe --member "$MEMBER" --harness codex --mode headless \
  --model test/isolated-1239 --binding-revision 0 --cell-revision 1 \
  --operation-id "$SECOND" --connection audit-missing-ref --config-revision 1 --json
```

同样的目标在 M045 上用 `name`、`member`、独立的 `operationId`、`expectedBindingRevision=0`、`expectedCellRevision=1`。第一种 `configuration` 只放 `harness=codex`、`mode=headless`、`model=test/isolated-1239`。第二种再写 `authKind=connection`、`connectionRef=audit-missing-ref`、`configRevision=1`。在本机测试会话中以该主体正常请求 `POST /daemon/request/agent.model.configure`，只记录状态和业务码，不留会话信息。IPC 使用测试助手 `ipcCall`。网页和 CLI 的观察程序在仓库外，表格为脱敏后的逐次记录。

### 正例控制，排除网关缺失造成的误判

在同一提交另跑[仓库的六组逻辑选择回读](../../../tests/daemon/application/actors/model_configuration/test_gateway.py)第 455–484 行。受控提供者列出 `group/work`，测试选择 `worker`。六组均经 `METHOD_REGISTRY.invoke` 保存、以 status 读回、同操作编号重放成功，`bindingRevision=1` 且 `cell.intentMatches=true`。再选 `group/missing` 得 `TARGET_NOT_FOUND`，原绑定仍在。此测试使用合成操作员准入和受控模型目录，测试应用内进程调用生产注册表。它覆盖方法行为，不能代替浏览器、真实网络或模型回复。这六个用例包含在下文 866 项中，单独复跑不重复加总。

```sh
uv run pytest -vv tests/daemon/application/actors/model_configuration/test_gateway.py::test_public_logical_configuration_round_trip
mobe agent model configure worker --harness codex --mode headless --model group/work   --binding-revision 0 --cell-revision 1 --operation-id select --json
```

CLI 取相同目标、模型、操作编号和修订号。将 `--harness` 依次换为 `pi`、`claude`、`codex`，`--mode` 取 `headless` 和 `interactive`。在全新的测试根目录关闭自动启动，六次均退出 2，返回 `INVALID_ARGUMENT`，输出同时点名 `--connection` 和 `--config-revision`，目标测试 home 始终未创建。结合上一组已有 home 的实验，拒绝发生在 CLI 组装请求之前。这里证明接口可表达性不同，不假设外部网关现状。

## 对 #1239 的直接建议

- **把参数组合列成验收单位。** 示例为“本人编辑自己的入口成员，选择明确的网关模型，保留其他成员，保存并读回”。同一行比较程序、模式、来源、主体和读回，不把保存、启动、获得模型答复合并为一行。
- **被动检查先报差异。** 当 CLI 参数约束、网页选项、`MethodSpec`、身份检查、公开操作说明或相关测试变化时，重算组合。A30 要报“六组网关选择在 CLI 不可表达”，D16 要报“指引样例对这六组少了前置说明”。声明允许而运行时明确拒绝的组合另列。只有产品决定必须对等，且有确定性回归证据的条目才建议阻断。
- **主动核查只给出证据。** 常驻者报告“命令在发请求前拒绝”“连接授权未满足”“模型目录不可用”“提交后未读回”分别发生在何处。发现参数歧义不自行提供连接引用，遇到未知结果不自动重发。保留失败与复核两条记录，让负责人选择希望支持的来源。无需提供任意 CLI 执行权限。

## 版本对照和测试范围

#1536 的差异只有 GUI 15 个文件。分别从 93b2b7bc4 的代码与契约重新提取，277 项 IPC、183 个 HTTP 路径、171 项会话目录、232 个叶命令均无数量变化。289 次帮助和 1,364 次传输验证去耗时后逐行等同 2c0c52b31。包含 827 条 IPC 与 537 条 HTTP，含刻意拒绝。生产 GUI 的 TypeScript 扫描只改变 `conversations.create`、`feed.blocks.list` 和 `feed.blocks.ref.resolve` 在路由文件的行号。新入口通过现有的 `list`、`cellGet` 等端口工作，**调用名称不变，用户却多了一条可走的路**。

```sh
npm --prefix gui run build
npm --prefix gui run client:reference:check
npm --prefix gui run test:unit -- tests/features/chat-entry tests/features/agents tests/app
uv run pytest -q tests/daemon/application/actors/model_configuration tests/shell/cli/agents/model \
  tests/daemon/ipc/contracts/agent tests/daemon/user_agent/admin
```

构建、边界、类型和生成对照通过。界面 45 个文件 751 项通过，日志可见 React 更新时机、act 提醒。Python 上述范围 866 项通过，另有 Lark 依赖的两条弃用提示。所选测试包含[受控提供者](../../../tests/daemon/application/actors/model_configuration/test_gateway.py)和[本机传输](../../../tests/daemon/application/actors/model_configuration/test_transport.py)，不能代替真实模型。现有 15 个本地检查仍为 14 项退出 0，GUI 请求架构检查保留 KP-434 的 28 条。


## A32　方法未增，静默对话的请求数量却变了

[现行私聊验收](../../../gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)第 323–335 行要求第二条消息进入历史后再等 500 毫秒，随后的 6 秒内不读 `conversations.history`、`conversations.list` 或 `agent.list`，且 `message.send` 总数仍为两次。两版原件相同。启动同样的真实测试 daemon、相同本机浏览器和测试设置，单独执行原用例两遍，结果如下。

| 取样对象 | 2c0c52b31 | 93b2b7bc4 |
| --- | --- | --- |
| 私聊原件，独立 2 次 | 两次都通过 | 两次都在第 334 行失败，期望 0 次 `agent.list`，实际 1 次 |
| 仓库外延长观察为 24 秒，`agent.list` 请求距窗口起点的毫秒数 | 0 次 | 2,196、12,221、22,239 |
| 同窗口 `agent.cell.get` | 0 次 | 2,206、12,229、22,249 |
| 同窗口 `conversations.history`、`conversations.list` | 各 0 次 | 各 0 次 |
| 后续操作，恢复前台、核对发送次数、另开会话 | 观察副本继续通过 | 观察副本继续通过 |

[主 Agent 读取逻辑](../../../gui/src/features/chat/impl/main-agent/use-main-agent.ts)第 28、41–45、80–85 行给可见页面安排 10 秒刷新。没有偏好且能取成员配置时还会查 Cell。这个观察窗口打开的是普通 Agent 的聊天，主 Agent 的读取仍在。不要把新增请求误判成多发了一条消息，也不能仅把 6 秒窗口缩短来消除失败。

**现有冲突应交谁判断。** 对话负责人和主 Agent 入口负责人需要共同决定空闲时是否允许读目录。如果不允许，可评估依赖会话代次与配置变更事件，在前台恢复时对账。如果允许，建议上限按活跃页面计数，明确隐藏暂停、跨页面复用、恢复后检查次数和网络代价。两种取舍都保留原有消息不重发和历史不空转的要求。CI 可按动作阶段区分“用户点击”“被动刷新”“后台对账”，避免把定时读取计入按钮覆盖。

**复现边界。** 在两个提交各自的 `gui/` 下用 `node --test --test-name-pattern='real-daemon 1:1 chat happy' tests/acceptance/chat/chat-daemon.acceptance.mjs`。另将该用例复制到临时目录，指回相同仓库工具，只延长静默窗口、记录请求名与相对时间，把 `silentAgentReads` 的零次断言换成记录，使后续步骤能继续。原件结果保留为失败。未改产品、测试和基线。这里只核对可见页面，未覆盖真机后台休眠。


## 后续 dev 的适用范围

#1614 的 `ecaea74e72cd782859e3ca954aefeb57c20e627f` 相对上述样本只改 [OrgFS 的到期拉取测试](../../../tests/daemon/orgfs/runtime_state/synced/test_due_tick_pull.py)，与本次产品路径无差异。独立检出后再次提取命令与方法，结果相同。`uv run pytest -q tests/daemon/orgfs/runtime_state/synced/test_due_tick_pull.py` 通过 3 项，`uv run pytest -q tests/daemon/orgfs/runtime_state/synced` 通过 7 项，后者包含前者，各有 2 条依赖警告。没有将先前的浏览器结果改标为本次提交实测。


## 浏览器原件复跑

在 93b2b7bc4 的独立工作树中从源码构建，用本树可执行文件、隔离 home 和原生 Actor。清除驱动过滤，按套件本身选择真实 daemon 和 Contract Mock。执行 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native npm --prefix gui run test:acceptance`，Node 串行运行约 23 分 53 秒，**64 项通过、5 项失败、0 项跳过**。按 Node 汇总计数，包含嵌套项。另有一个标为通过的用例有未运行的分支。详见 [F01 至 F69 逐项结果](../../notes/cli-gui-1239-2026-12-20/browser-93b2b7bc.csv)。

| 原件 | 观察和影响 |
| --- | --- |
| F06 | 比[前轮](../../notes/cli-gui-1239-2026-12-20/browser-f8cf3b59.csv)新增的一处失败。静默期要求零次 `agent.list`，实测一次。见 A32 的新旧提交对照和延长观察。 |
| F11 | 与上轮相同，按旧名称等建群搜索框超时。该断言无法证明建群后半程是否可用。 |
| F21、F22 | 两种宽度下均在等“还没有动态。”时超时。上轮在隔离副本里核对过文案，不能替本轮的原断言判通过。 |
| F67 | ACC-6 准备身份时被 `SENDER_NOT_AUTHENTICATED` 拒绝。未执行到页面的 12 项不可用断言。不能把方法都记为失败或都记为通过。 |
| F42 | 通过的顶层用例。空 Contract Mock 走到登录，明确输出 `NOT_RUN`，没有核完该分支的聊天布局。 |

## #1613 把操作说明送到主 Agent 后，谁能做什么

在 `591848ff1c1432db5ac336bc45e87286e4971054` 上从独立源码树重新安装项目，核对导入位置与原生模块校验值，构建 GUI 并重新提取方法、命令、参数、GUI 调用与会话目录。三个身份阶段的 1,364 次传输分类逐行与 93b2b7bc4 一致。289 次帮助核查也一致，包括根帮助一次和其下 288 次。对照不计用时。方法表和命令表继续复采到下面的 #1587，浏览器用户动作沿用各自的样本日期。

- **做了什么。** [构建配置](../../../pyproject.toml)把操作指引纳入 wheel。代码用 [Agent 记录的 is_main 标记](../../../src/mobe/core/app/plugins.py)选取指引，按 Claude、Codex、Pi 的启动方式传入。主 Agent 创建或重置后仍有该指引，普通 Agent 没有这项附加选择。Codex 若不支持额外目录，测试要求可见警告。
- **如何复查。** 在该提交执行下列命令，六个改动测试文件 59 项通过、2 条依赖警告。包括真实本树目录解析、打包布局夹具、启动计划和受控连接器，不含安装正式 wheel、外部模型选择工具、人的确认及业务最终读回。`mobe version` 在本次独立安装返回 0.5.6.3。

```sh
uv run --offline --no-sync pytest -q \
  tests/daemon/application/actors/main_agent/test_operator_skill.py \
  tests/daemon/harnesses/codex/launch/test_operator_skill_root.py \
  tests/daemon/harnesses/interactive/claude_connector/test_codex_production.py \
  tests/daemon/harnesses/interactive/claude_connector/test_operator_skill.py \
  tests/daemon/harnesses/interactive/claude_connector/test_production.py \
  tests/shell/plugins/test_operator_skill.py
```

- **对用户的含义。** [主 Agent 的操作说明](../../../skills/mobe/SKILL.md)要求先查版本和帮助，危险操作说明目标并等本人确认，遇到限定本人执行的操作给出本机步骤。能读说明不代表取得操作员身份。若用户在网页里提要求，仍须查原角色下是否可执行、能否看见拒绝和确认、操作完成后能否查到结果。不能把技能文本计作 GUI 按钮或授权成功。
- **仍要核查 D16。** 这次增加操作说明的装载规则，[模型配置示例](../../../skills/mobe/references/agents.md)未变。C107 的六组差异不会靠装入说明自行消失。可把同一选择的示例、帮助和真实参数校验放在一起验证，分别报告哪一处接受或拒绝。



## A33　命令把 daemon 正常停下了，原网页还能不能接着用

**结论。** 这是[已登记的 #1621](https://github.com/Hyprial/mobe/issues/1621)。原 GUI 在未登录阶段等待 daemon 回来时，存在持续不可用的实测反例。停机命令成功、新 daemon 的直接探测成功和主窗口仍在，都不能单独作为恢复验收。与本轮覆盖的聊天静默读取是两个问题。

**为什么调查。** [本调研稿前版的托管分片](https://github.com/Hyprial/mobe/actions/runs/50689196800/job/156412240746)在提交 `444187368` 上报 1 失败、9,128 通过、36 跳过、3 个预期失败。失败位置为 [引导态重连测试](../../../tests/integration/gui_principal_change/test_daemon_absent.py)第 87 行的 `session.wait_changed()`，断言在[测试辅助代码](../../../tests/integration/gui_daemon_first/support.py)第 238 行。使用对应的干净 dev 基线也能复现。未改用例来追求 CI 变绿。

**用户会遇到什么。** 测试打开真实 GUI 会话 host，通过 CLI 停止隔离 daemon，核实此时不可用，再从同一个 home 启动新的引导态 daemon。预期原视图能换到新会话，旧请求头被拒绝，新的登录页可以继续取引导状态。本轮通过 host HTTP 观察接口，未在显示器上操作浏览器。不能推断已登录用户也有相同故障。

| 版本 | 同一原始测试，5 次各用独立进程和临时目录 | 判断 |
| --- | --- | --- |
| #1595 之前 `485baae2e` | 5 通过 | 小样本未见失败 |
| #1595 合并点 `343945695` | 2 通过、3 失败 | 3 次均在换代超时 |
| #1602 `2c0c52b31` | 2 通过、3 失败 | 另跑整个文件 2 通过、1 失败，也是该用例 |
| [#1622 的候选提交](https://github.com/Hyprial/mobe/pull/1622) `27abff27b` | 5 通过 | 以 2c0c52b31 为父基线独立取样，不折入主线结果 |

[25 条观察及完整版本](../../notes/cli-gui-1239-2026-12-20/rebind-1621.csv)中 R01–R20 为表内四组，R21–R23 为额外观测，R24–R25 为扩大时序差异的专测。命令如下。时间为本机单次记录，不能估为用户故障比例。全部使用隔离进程、临时 home 与测试身份，没有操作系统注册或触碰日常 daemon。

```sh
uv run --offline --no-sync pytest -q \
  tests/integration/gui_principal_change/test_daemon_absent.py::test_a_bootstrap_host_waits_for_a_daemon_and_rebinds_when_it_returns
```

**额外观测。** 在 591848ff1 的仓库外复用同一测试的 `lifecycle`、`HostGui`、`_stop_daemon`、`_absent`。新旧 daemon 的直接 `ping` 均指向引导态，先核对二者 epoch 不同。用原会话每 0.1 秒查 `POST /daemon/session/status`。约 6 秒和 60 秒仍未换代则各取一次 `GET /daemon/readyz` 和 `onboarding.status`，不写数据。三次里两次直到 60 秒仍有 `current=true` 且两个读数都是 503，后者返回 `DAEMON_UNAVAILABLE`，新 daemon 与 GUI host 进程都存活。第三次约 0.6 秒观察到换代，刷新后视图不变，旧头部访问返回 401，引导状态读取成功。诊断脚本只记录，业务判定按观察内容计算。

**可能的原因与候选差异。** [订阅健康判断](../../../src/mobe/gui/request/request_http/streams/watch.py)与[主体监视](../../../src/mobe/gui/request/request_http/bootstrap/gui.py)组合决定何时再查 daemon。主线样本中，流连接到新代次后仍可能报告健康，导致监视线程不再比较 [daemon 的代次或阶段](../../../src/mobe/kernel/impl/ipc/gui_host.py)。候选把当前视图的代次和阶段也纳入健康条件，发现变化就唤醒监视线程。没有在现场插桩逐次证明竞态顺序。

**额外对照。** 取候选的 [test_stream_epoch_wake.py](https://github.com/Hyprial/mobe/blob/27abff27b3b63ef03e467658c88c463aa73622de/tests/integration/gui_principal_change/test_stream_epoch_wake.py)，在 591848ff1 的树外副本仅调整包导入和夹具导入。将测试内轮询间隔扩大到 60 秒，要求 20 秒内换代。旧树在原断言失败。候选原件用 `uv run --offline --no-sync pytest -q tests/integration/gui_principal_change/test_stream_epoch_wake.py` 通过，另跑 `tests/shell/request_http/host_stream/test_host_stream.py` 23 项通过。原始结果与这个放大时序的对照分开记录。

**给 #1239 的建议。** 把 C007 启动 GUI、C031 停机、M204 直接探测、M150 页面重取引导状态放入同一条跨入口旅程。每个步骤都有独立结果。CI 在会话、订阅、换绑和停机路径变化时选这条，保留原会话、旧请求拒绝和新请求成功三项检查。协调者遇到一次通过一次失败时直接附上两类记录，关联现有问题，不新开重复项。

## 在 #1590 和 #1587 之后再次复采

在 `629874464a18feddcd7516039cc22e7b6667feb6` 新建隔离工作树。自 591848ff1 起的两笔合入分别为 #1590（9eea9a302，调整空间读路径）和 #1587（629874464，会话写入锁）。未改变 GUI、CLI、契约声明及上述会话换绑代码。重新核对实际导入、原生模块和 GUI 构建，方法注册、命令、GUI 静态使用、三种条件下的目录与 93b2b7bc4 逐项相同。

| 条件 | IPC 请求数 | HTTP 请求数 | 合计 |
| --- | ---: | ---: | ---: |
| 未登录 | 275 | 171 | 446 |
| 服务态 | 276 | 183 | 459 |
| 设置身份 | 276 | 183 | 459 |
| 合计 | 827 | 537 | 1,364 |

按[各方法对应的输入类别与验证边界](latest-methods.csv)比较，去掉耗时后分类一致。三种条件合并覆盖全部 277 个 IPC 名和 183 条 HTTP 声明。每个阶段的可用性、入参和启动限制不同，不以每格都能调用作为合格标准。CLI 的根帮助与 288 条路径在相同显示条件下复核，退出状态、用法和去色后摘要也与 93b2b7bc4 一致。

另跑以下两笔合入涉及的测试，合计 107 通过、2 条依赖警告。覆盖并发写入、成员或标签改变后复查空间归属、读取与写入时的锁、提交及同步。未量化真实多人使用时的延迟，也没有在这个版本将所有浏览器交互重新执行。#1622 候选的专测保留其独立提交号。

```sh
uv run --offline --no-sync pytest -q -rs \
  tests/daemon/conversations/write_lock \
  tests/daemon/orgfs/coordinator/test_local_commit.py \
  tests/daemon/orgfs/mesh/test_orgfs_p2_integration.py \
  tests/daemon/orgfs/space_reads
```

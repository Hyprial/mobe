# 命令行选模型免填修订号，删除与重置先预览再按编号执行

当前状态：负责人 2026-12-22 批准，未实现

处理 [Agent 配置蓝图](user-journey/agent-config/blueprint.md)的 AC-G2、AC-G3、AC-G8，父议题 #1468。
主要改 `mobe` 命令和公开 skill。daemon 请求的字段不变，只有重置在执行前多一次内容核对。不改 GUI。

## 现在的问题

- 没有列出可选模型的命令。daemon 已有 `user.provider.models({harness})`，只有 GUI 在用。
- `mobe agent model configure` 要手填绑定修订、cell 修订和操作编号。GUI 先读 `agent.model.status` 再自己填好。
- `mobe agent destroy` 和 `mobe agent reset` 在非交互时，不带 `--yes` 直接拒绝，带 `--yes` 则预览后立刻执行。
  mobe 没有办法先把真实影响拿给用户看，再执行用户同意的那一次。

## 一、列出模型，选模型不填修订号

### 命令

```text
mobe provider models --harness HARNESS --json
mobe agent model configure NAME --harness HARNESS --mode MODE --model MODEL_ID [--member MEMBER] --json
```

1. `provider models` 原样返回 daemon 的 `models` 与 `partial`。`partial` 为真时，文字输出写明清单不完整。
   空清单和读取失败分开显示，失败沿用 daemon 的错误码。
2. `configure` 的 `--binding-revision`、`--cell-revision`、`--operation-id` 改为可选。缺任何一个修订时，
   命令先读一次 `agent.model.status`，只补没有给的值：绑定为空时绑定修订取 0，否则取 `binding.bindingRevision`；
   cell 修订取 `cell.revision`。用户给出的值原样提交，不用更新的值覆盖。
3. 读到 `cleanupPending` 为真、有未完成的操作，或 cell 修订为空时，命令不提交，说明原因和下一步。
   已有编号的显式恢复不受这条限制。
4. 提交前总要确定 `agentId` 和规范的成员。修订已经给齐时也读一次状态，只用来确定身份，不覆盖给出的修订。
   提交目标用 `agentId`，避免读取之后同名重建，写到另一个 Agent 上。
5. 没有给操作编号时，命令在提交前生成一次。成功结果和错误数据都带本次的操作编号、`agentId`、成员和两个修订。
   只有提交后没有收到有效回应，才返回 `SUBMIT_OUTCOME_UNKNOWN`；daemon 已经给出的错误码和原因原样保留。
   命令不自动重试，提示用 `mobe agent model status AGENT_ID --member MEMBER --operation-id ID --json` 查原来的结果。
   必须带成员，因为不同成员可以用同一个编号。
6. 重试同一个操作编号时必须同时给出原来的两个修订，并用原来的 `agentId`、成员和配置。只给编号而缺修订时，
   拒绝为参数错误，不能拿新修订重写旧操作。查不到回执仍是未知，不按名字重发。
7. 原操作的结果和当前生效的选择分开显示。编号对应的操作可能已取消，或已被后来的选择替换。
   只有原操作已完成（`finalized`）、它的结果修订就是当前绑定的修订、`intentMatches` 为真，才说这次选择仍是当前保存的选择。
   已取消、准备中或查不到回执时都不能这样说。

读取和提交之间若有别人改动，daemon 现有的修订比较照常拒绝。命令只是代填，不放宽检查。

### 不在范围内

- 用已保存连接（`--connection` 与 `--config-revision`）的旧方式不变，两项仍须成对提供。
- 列出模型时，daemon 可能按现有规则注册或启动 Magpie，命令帮助要写明。[#1872 的启动许可规则](magpie-service-consent.md)保留了 CLI 的现有行为。
- 不新增 daemon 方法。另一种做法是让 daemon 提供「准备」方法，它会多一条线上契约，而现有两个方法已经够用。
- 保存选择不等于启动。启动仍用 `mobe agent start`，`--mode` 须与启动方式一致。

## 二、删除与重置先预览，再按编号执行

### 命令

```text
mobe agent destroy NAME --dry-run --json
mobe agent destroy --operation-id ID --yes --json
mobe agent reset NAME --dry-run --json
mobe agent reset --operation-id ID --yes --json
```

1. `--dry-run` 只调用 `agent.destroy.preview` 或 `agent.reset.preview`，原样返回内容、`operationId` 和 `expiresAt`。
   没有终端也能用，不需要 `--yes`。
2. `--operation-id` 只执行那一次预览。它与 `NAME` 不能同时出现，否则用户会以为命令核对了名字。
   它必须带 `--yes`。
3. `--dry-run` 与 `--yes`、`--operation-id` 互斥。
4. 原来的 `NAME --yes` 和终端里的询问不变，已有脚本继续可用。

5. 重置执行前，daemon 核对内容有没有变化，有变化返回 `PREVIEW_STALE`，不停机也不清除。删除已经核对绑定和例程，
   重置现在只核对 Agent 身份，需要补上。GUI 同样受益。

重置的核对这样做：

- 预览时，daemon 从同一次读取里生成给用户看的清单，和一份只留在 daemon 的比较依据。依据包括 Agent 身份、cell 修订
  （涵盖成员、入口、自定义规则和平台引用）、模型绑定，以及会被清掉的启动设置。只比较展示的清单不够，
  例如把模型 M 换成 N，清单看起来一样。
- 执行时只重算这份依据，不重新签发编号。读不到需要的状态时拒绝，不当成空。
- 核对在停机之前完成。之后的每一步清除都带上核对过的版本：cell 用核对过的修订，模型绑定和启动设置也只在仍是核对过的
  版本时才清除。不能先无条件清掉绑定，再去检查 cell，因为只改启动方式（`mode`）时 cell 修订不变。
  实现可以让重置与同一 Agent 的模型配置、取消和启动设置写入依次执行，也可以在每次写入时比较版本。
- 如果停机之后有别人改动，重置报告失败：Agent 已停止，新的改动保留，用户重新预览。

| 情况 | daemon 的结果 | 命令和 mobe 怎么做 |
| --- | --- | --- |
| 还没执行，预览超过 300 秒 | `PREVIEW_EXPIRED` | 重新预览，再问一次用户 |
| Agent 被重建，或核对的内容有变 | `PREVIEW_STALE` | 同上 |
| 编号查不到：记录已清理、daemon 重启过，或已报过一次过期 | `PREVIEW_UNKNOWN` | 见下文，不自动重新执行 |
| 执行前的检查没通过，例如 Agent 正忙 | 原来的错误码，编号没有用掉 | 处理后，编号仍有效时可以再次执行 |
| 已开始执行，同一编号再次提交 | 正在执行返回 `OPERATION_IN_PROGRESS`，记录还在时返回原结果，包括失败 | 不会执行第二次 |
| 拿重置的编号去删除，或反过来 | `PREVIEW_UNKNOWN`，两种预览分开保存 | 不执行 |
| 删除主 Agent | `MAIN_AGENT_UNDELETABLE` | 说明只能停用或重置 |

返回 `PREVIEW_UNKNOWN` 时，先读回 Agent、cell 和模型状态，只报告看到的事实。重置之后 Agent 仍在，
没有配置过的 Agent 重置前后也可能一样，所以有时无法判断是否执行过，这时如实说不知道。要再执行，须重新预览并重新征得同意。

### mobe 怎么问

公开 skill 改为固定两步：先 `--dry-run`，在对话里说明会删掉什么、保留什么，用户明确同意后再按编号执行。
用户拒绝、没有回答或预览失效时都不执行。编号只说明执行的是哪一次预览，不证明用户已经同意；
先问是 skill 的约定，daemon 不把关（[d-confirm-request](../reference/decisions.md#d-confirm-request)、
[d-agent-acts-as-user](../reference/decisions.md#d-agent-acts-as-user)）。

- 执行删除前，daemon 核对 Agent 身份、平台与模型绑定和例程，不核对文件和未送达消息。这两项的数字是预览那一刻的，
  确认期间新增的也会删掉，说明时要讲清。
- 重置时先说明会丢掉的自定义禁止规则，再说其他规则、被移除的成员和保留的内容。
- 删除的预览目前没有群和对话。mobe 说「没有列出群和对话」，不能说「没有影响」。重置的预览已写明保留群和对话。
- 用户让 mobe 重置它自己时，执行后它会停止，结果由 GUI 或另一个终端查看。

## 验收

- 在隔离 home 里起真实 daemon，用两个独立的命令进程完成「预览、执行」。预览后不执行，Agent 保持不变。
- 过期、过期后又有新预览、daemon 重启、同名重建、方法与编号不符、重复提交，都不会误执行或执行两次。
- 重置预览后，在同一个 Agent 上新增成员、换模型、替换同类的规则或平台，执行都被拒绝，没有停机，新设置都还在。
- 在核对之后、停机前后分别插入改动，包括只改启动方式，新改动和它的操作记录都没有被清掉，结果如实报告。
- Claude、Codex、Pi 各列一次模型，与 GUI 用的同一方法结果一致；空、不完整、失败三种情况显示不同。
- 首次选择、附加成员与默认成员用同一编号、读取后被别人改动、只给编号缺修订、修订给齐后回应丢失、
  同名重建后恢复，各有测试，并核对提交次数。
- 真实模型是否会先问用户，需要真实账号才能验证，未测前记 UNKNOWN。

## 交付

两个实现 PR，各自更新 `contract/cli/surface.json`、`docs/reference/cli-command-inventory.json`、公开 skill、蓝图对应行和 CHANGELOG。
第一项在 #1874 之后做，第二项在 #1848 之后做，它们改同一批文件。重置的内容核对随第二项交付，并更新请求契约中重置一节。

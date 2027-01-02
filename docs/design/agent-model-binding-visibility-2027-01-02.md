# Agent 模型绑定、运行模型与激活

当前状态：未实现

模型绑定保存后，原实例可能继续用启动时的模型。模型在目录中可选，也可能没有任何成员选择它。自动恢复失败时，操作者需要知道重试是否已经停止，以及停止的原因。这三类事实分别展示，允许同时成立。升级前可留一份只读清单，升级后用同一口径比对。

适用于当前 home 的本机所有者和其托管 Agent 的 harness 成员。启动参数迁移、升级工具诊断、模型账号授权、第三方运行器安装、会话同意复用和自动换模型各有独立流程。本设计只向升级流程交付清单格式和读取入口。原有模型保存、恢复、消息与工作区信任规则继续生效。[决策索引](../reference/decisions.md#d-agent-model-binding-visibility) · [模型绑定存储](../../contract/daemon-request/model-binding-storage.md)

<a id="evidence"></a>

## 身份和证据

| 事实 | 权威与关联规则 |
| --- | --- |
| 成员身份 | 以当前 Agent incarnation 的 `agentId` 与 canonical Cell `member` 为键。默认成员的 Cell URI 与终端 actor 名经现有成员解析映射。按名查找只用于定位，结果、比较和激活都绑定该 incarnation。删除中不投影模型，成员枚举不完整时也不猜测。 |
| 已保存配置 | 从一次成功读取的本地 desired-state 快照取已提交模型绑定。关联同一成员的操作与 Cell intent，区分待提交、缺绑定、意图不一致和读不到。Cell intent、Agent 顶层 `model` 和历史 launch 行都不能补出一份本地绑定。等待首次选择的成员仍可能有在运行的旧程序。 |
| 正在运行的模型 | 从目标成员成功启动时实际交给实例的精确 harness/model 及模型绑定引用、修订，和同一 run generation 的正向存活证据取得。actor 在确认启动的边界记录该证据。终端接管时必须能把原始启动证据与当前资源及 launch identity 对上。摘要只用于对照已有证据，不能反推出模型。旧实例即使仍存活，缺少启动证据时模型保持未知。 |
| 观察与模型修订 | 运行观察关联的是 Agent `binding_key`（harness/runtime/session）的修订。模型绑定修订来自启动快照 `spec.model_binding`。前者只用于查对运行归属。两者的数字偶合无意义。读取之间 run generation、process identity 或关联证据变化时丢弃该次运行证据。当前绑定 B 与存活的旧运行 A 可同时返回。 |
| 可用模型 | 复用 Magpie `doctor.model-catalog` 的目录分类和本机网关身份准入。诊断按请求最多读取一次目录，`--inactive-since` 等现有过滤先于扩展投影。目录查询用总计两秒的截止时间，从既有读取效果边界执行；禁止为每行探测、自动启动网关或触发模型调用。超时、读取失败或来源换代都返回不可知。刷新按请求进行，读到的空目录是成功证据。Jev 的专用准入校验仍在启动侧。 |
| 恢复和失败 | 启动与恢复 actor 在决定时记录失败类别、停止重试原因及所对应的成员/启动代次。以当前运行意图和恢复 episode 校对，明确的预算重置或成功启动使旧原因退出当前投影。旧终态缺该信息则报原因未知。当前仍有效的历史恢复原因可以与随后出现的目录异常并存。 |

运行模型证据说明 daemon 实际交给进程的模型，且确认该次运行实例仍活着。请求级路由、运行中自行切换模型与上游响应需要独立的可信观察，首版不展示这些结论。外部/native 默认模型缺该证据时可显示运行已确认、模型未知。期望配置和历史线索都不能充当此证据。[运行 actor 投影](../../src/mobe/core/runtime/harness/actor/contracts.py) · [模型准入](../../src/mobe/core/app/application/model_binding/admission.py)

<a id="status-contract"></a>

## 状态契约和兼容

为现有本地 IPC `agent.list` 与 `agent.get` 增加可选请求字段 `modelStatusVersion: 1`。仅授权的本机操作者经私有 IPC、且只针对本机当前所有者可见目标获得扩展。普通请求、`agent.list` 的既有 HTTP/移动面及订阅、`ps`、rename、create、参数修改等共享行的结果保持原形。HTTP、其他设备或非准入来源显式请求扩展时拒绝，返回公开错误而非半份扩展。删除中或该调用者不能读取模型的行省略扩展。旧解码器继续使用未带版本的请求。

成功协商的结果带顶层 `modelStatusVersion: 1`，包括空列表或目标为删除中的情况。闭合 schema 根显式声明可投影的版本标记和行内扩展字段，IPC 校验按顶层标记区分互斥的旧形状与 v1 形状。来源准入在可信请求来源仍可用的边界完成。HTTP 投影仅发布旧请求、结果与例子，项目的 HTTP schema 投影不得依赖进入任意 `oneOf` 分支移除本地字段。带扩展的每个适用行增加 `modelStatus`，其闭合 v1 对象包含 `version: 1`、`inventory: complete|unknown` 和 `members: [...]`。成员不可枚举时使用 `unknown` 与空数组，已枚举的部分可包含可证实成员并仍标记 `unknown`。完整零成员是 `complete` 加空数组。每个成员对象需要下表字段。每个状态对象以 `state` 判别其组合，语义上有证据才填值。字符串、枚举和数组按现有请求契约限制，按 canonical 成员键稳定排序。

| 字段 | v1 形状和语义 |
| --- | --- |
| `member` | canonical 成员标识，由所属 Agent 行的 `agentId` 补足身份。 |
| `configured` | `{state, binding, operation, intent}`。`state` 为 `saved`、`missing`（明确需要而无已提交绑定）、`not-required`（明确无需托管绑定）或 `unknown`。`binding` 是 `{harness, model, bindingRef, bindingRevision}`，仅 `saved` 有值，其余 `null`。`operation` 为 `none`、`pending` 或 `unknown`，`intent` 为 `matches`、`mismatch` 或 `unknown`。有已提交 A 与待提交 B 时保留 A 的 `binding`，并显示 `pending`。 |
| `running` | `{state, harness, model, modelBinding, source}`。`state` 为 `running`、`stopped`、`starting`、`stopping` 或 `unknown`，`stopped` 要求正向退出/停止证据。确认运行时，已证实的 harness 和模型分别填值，未知用 `null`。`modelBinding` 为该次运行的 `{bindingRef, bindingRevision}` 或 `null`。`source` 为 `launch` 或 `unknown`，只有通过关联校验的启动模型可标 `launch`。非 `running` 状态的 harness、model、modelBinding 均为 `null`，source 为 `unknown`。 |
| `availability` | `{state, problem, checkedAtMs}`。`state` 为 `available`、`model-not-found`、`catalog-unavailable`、`not-applicable` 或 `unknown`，只对已提交模型做目录比对。成功读到空目录时，对已绑定模型返回 `model-not-found`、`problem: no-models`。其它 `problem` 用已有公开目录分类或 `null`，`checkedAtMs` 只记录本次实际采集证据时间，未取得时为 `null`。 |
| `recovery` | `{state, reason}`。`state` 为 `none`、`retrying`、`stopped` 或 `unknown`。`stopped` 的 `reason` 为 `retry-budget-exhausted`、`restore-attempt-failed`、`permanent-start-refusal` 或 `unknown`。其余 `reason` 为 `null`。仅 reconcile 确实消耗完正预算时标 `retry-budget-exhausted`。预算为 0 仍可有单次恢复失败或永久拒绝。U0b、早期确定性拒绝与旧记录均不能用计数或日志文本补成耗尽。 |
| `activation` | `applied`、`pending`、`not-running`、`not-applicable` 或 `unknown`。两侧模型、harness、模型绑定 ref/revision 都齐备时，相同为 `applied`，有差异为 `pending`。若已证实 harness 或模型本身不同，可直接确定 `pending`，无需已有旧绑定修订。确证停止且绑定已保存为 `not-running`。明确无需模型绑定时为 `not-applicable`。停止未证实、运行代次未确认、相同模型但绑定证据缺失等返回 `unknown`。它说明运行与已提交配置的关系，目录、未提交操作与启动可行性分别显示。 |

顶层 `model`、`runState`、`restoreStatus`、`waitingForModel`、`startupFailure` 和 `agent.model.configure/status/cancel` 的 `runtime: not-verified` 保持原义。扩展行是专门的 serializer/schema 组合，不从通用 `agent_status_json` 或 `agent_status_row` 无条件泄出。只有 `agent.list`、`agent.get` 的 opt-in v1结果允许此对象。对新严格客户端，契约须校验版本、对象形状与状态组合；未来未知版本或枚举在 CLI 表示为不可确认。订阅继续比较原有行，新的证据时间不产生目录变更信号。

S2 的 `mobe agent status NAME [--json]` 通过 `agent.get` 获取单 Agent；`mobe agent list [--model-status] [--json]` 显式请求扩展，原命令和旧 JSON 形状继续可用。保留现有 `--main` 与其它过滤。扩展请求遇旧 daemon 拒绝字段或忽略字段，只在明确不支持该扩展时回读旧形状，例如能力声明缺失、可归因到版本字段的拒绝或结果无协商标记；通用 `INVALID_ARGUMENT` 不自动降级。提示模型证据不可确认，绝不从旧顶层 model 填新字段。身份、许可及服务错误正常返回。人工输出并排展示保存、运行及各自原因。JSON 仍只输出一个带 `ok` 的对象，诊断通过结构化字段给出，确认和运行提示走 stderr。两种 CLI 使用同一份 daemon 事实。[daemon 请求契约](../../contract/daemon-request/README.md) · [CLI 契约](../../contract/cli/README.md)

<a id="inventory"></a>

## 升级前清单

提供本机操作者私有 IPC `agent.model.inventory` 和 `mobe agent model inventory --json`。只向已运行且身份已核验的 daemon 读数据，关闭隐式启动和主 Agent 初始化重试。读取授权沿用本机操作者准入，当前 owner 或 inventory 归属不明则拒绝。使用同一状态投影的无副作用入口；从当前本机所有者的 harness 成员全集左联已提交绑定，覆盖未绑定成员与已停止成员，一次收集已保存配置、运行证据、目录及恢复事实。输出 `{ok, schemaVersion: 1, capturedAtMs, scopeId, complete, agents}`。`scopeId` 是从现有已验证的本机 home/owner 身份稳定派生的仅供比较的非授权引用，不直接暴露原始标识，不在读取中生成或写入身份。无法取得既有稳定身份则拒绝输出可比较清单。`agents` 是 `{agentId, modelStatus}` 行。按稳定键排序，`complete` 只在成员全集与本地绑定能关联到同一可证时点时为 true。对一次 desired-state 读取的前后，核对 owner、本机 Agent 集合及其 incarnation、所有相关 Cell 修订与成员集合。变化时共享原有截止时间，最多重读一次，仍有变化或身份无法核对则 `complete: false`，受影响行 `inventory: unknown`。未知运行/目录用各自状态表达。目录超时不能抹掉有效绑定清单。无 daemon、缺能力或错误按现有码报告，不能生成伪空清单。

`mobe agent model compare BEFORE AFTER --json` 只读取显式提供的两个快照，本地运行，无 daemon、网关或网络。要求两份快照的 `scopeId` 一致，操作者选择本次升级留存的前后记录。不同版本、不完整（包括外层 `complete: true` 但任一行 `inventory: unknown`）、缺少或不匹配的 `scopeId`、重复成员键、前后未知绑定值均不可比较，不能报告绑定丢失。有效快照按 Agent ID 与 canonical member 对照，区分成员新增/移除、同成员绑定新增/变化/消失以及绑定相同。分别说明模型、harness 或绑定修订变化。只在同一成员升级前有确定绑定、升级后明确缺失时报告绑定消失；rename 原 ID 保留，同名重建按新 ID 处理。运行证据另列，用于升级后核对。操作者把文件保存在私有目录，输出不携带内部 token、凭据、会话内容、环境、路径或 provider 原始错误。公开证据使用合成快照。

<a id="activation"></a>

## 单 Agent 激活

处理已保存模型并确认正向运行证据的本地操作员路径。S2 提供 `mobe agent model activate NAME [--json]`，经本机 IPC 调用 `agent.model.activate.preview` 和 `agent.model.activate`，复用现有 daemon 预览确认。首版只为独占 Agent 的单个托管 Claude、Codex 或 Pi 成员开放，要求有完整成员集合与可核实的终端/运行代次，使用已保存的确切模型，允许明确新开会话。多成员、外部实例、成员未完整枚举、停止作用域无证明、未知或忙碌状态均拒绝。预览和认领都核对实际停止集合，对照生命周期候选和在途启动；同一成员若存在两个 harness 的交接或额外停止目标也拒绝。已停止且无需释放旧运行意图的成员走既有显式 `agent start`，不借激活绕过准入和预算。已确认同一配置生效时回读并结束，避免多余重启。

1. 预览按名字解析稳定 `agentId`，验证模型绑定有效且与 Cell intent 一致、无待提交操作。对照当前部署的 harness 兼容性和现有网关准入，确认正向存活且无在途 turn 或阻塞。预览报告目标、作用域、旧/新模型、停止影响、不可隐式保留会话的后果和下一步。退出或拒绝确认时无写入；非交互调用先用 `agent model activate NAME --preview --json` 取回 `operationId`，用户确认后用 `agent model activate --operation-id ID --json` 执行。名称参数与 `--operation-id` 互斥，CLI 不自动确认。
2. daemon 预览记录绑定当前调用者、资源版本/epoch、Agent incarnation、完整成员集合、当前运行代次、旧实例标识、新模型绑定 ref/revision 和明确的新会话选择。执行只接受 `operationId`，在生命周期 owner 一次认领并在第一个副作用前重新校验这些事实。与其它配置/启停/恢复路径串行协调，先冻结同成员新启动和 turn 准入，期间允许状态读取。失效、竞争或 busy 则拒绝并刷新预览。若现有词法成员 gate 无法共同排斥配置或新成员添加，补受支持的 daemon owner 协调；始终无法建立此前置保证的目标维持拒绝。禁止用 CLI 顺序请求替代这项保证。
3. 复用生命周期停止效果，只停止匹配预览身份的旧实例，等待正向停止回执。未停、空回执、超时或会话条件不符皆不自动启动。停止后在生命周期 reservation 中重查同一 incarnation、允许面和目标绑定修订，再以 saved binding 启动。如果已保存设置变化，记录已停止但未启动。新会话选择必须使启动跳过旧恢复和终端接管目标，并在实际 harness 启动参数处确认未携带旧会话引用，包括 Codex 的专用分支。不能证明时拒绝启动，不能靠省略 `--resume` 推断。不修改旧会话文件，不绕过工作区信任或审批。
4. 用新 run generation 的正向证据回读，只有绑定、模型和 harness 一致且活证据齐备才确认激活。若已交给进程而仍等待信任或就绪，报告启动待确认，并提供现有状态或 attach 操作。执行返回 `{ok, operationId, outcome}`，`outcome` 用 `applied|already-applied|start-pending|stop-unknown|stopped-not-started|unknown` 区分。已提交操作失败用现有错误信封，附相同 `operationId` 与可知 outcome。同一 daemon epoch 内复用预览的执行记录核对本次结果。daemon 重启使旧预览 ID 和执行 ID 失效，首版不建跨 epoch 的激活回执。此时原操作结果为 `unknown`，另查当前状态；即使目标模型已经运行也不能归因为原操作成功。并发或重放同一执行不能开始第二次停启，未知结果不能自动补做、切回或启动第二实例。若需再次执行，操作者核对当前状态后重新预览和确认。

旧会话可能在普通 `start` 省略 `--resume` 时从 stopped 记录继承。原绑定的续接只走现有兼容性和 provenance 检查，跨模型或绑定不兼容时明确拒绝。显式 `stop NAME` 释放整个 Agent 的运行意图，也可能使旧会话失去显式续接资格。手工方式仅限事先看清范围并获准新开会话的单成员 Agent。核对 `removed` 有预期 connector，确认停止，再使用保存的 harness 启动并回读。空回执、回执含额外 connector 或停止未知时先查状态，暂停启动。真实目录缺模型先修目录或获准重选；缺绑定先配置；实际预算耗尽且运行确证已停、绑定与模型准入均就绪时提示显式 start。其它失败显示其分类和相应入口。[停启与会话契约](../../contract/cli/README.md) · [预览确认设计](daemon-request/design.md)

<a id="delivery"></a>

## 层次与验收

父议题 #3569 汇总这条线。S0 以设计子议题 #3570 单独合入 dev。S1、S2 分别用最小独立提交进本线 `intg/model-binding-visibility`，两层形成功能可用节点后一起交付实现子议题 #3571。每层行为用真实失败断言走 RED/GREEN，独立手工审查通过后进集成分支。S1 把事实放在各自 owner，从状态 assembler 经过既有 ports 读取，保持 actor turn 无网络 I/O 或等待。实现闭合 list/get 扩展和清单读取；S2 实现操作员 CLI、离线比较和受控激活，修改 CLI surface 快照、公开操作员 skill、变更片段和本设计状态行。共享启动路径先核对另一条升级线的落地结果，按线串行收口。

| 场景 | 验收 |
| --- | --- |
| 保存 B、仍运行 A | 同一成员显示两份模型和 `pending`。相同模型但模型绑定修订不同仍为 `pending`。观察修订与模型修订相等也不能证明匹配。旧启动无出处、daemon 接管未对上、读取间换代及外接实例显示未知。 |
| 缺绑定与不同目录结果 | 有候选、无成员绑定仍为 `missing`，保持缺绑定操作指引。有绑定才对其做目录比对。目录确定缺、成功读空、获取失败、超时、目录换代各分类，整个 list 有界且只查一次网关。删除中行与旧共享行不出现新数据。 |
| 重试与终态 | 预算为 0、正预算首拒、退避中、实际耗尽、U0b 一次失败、永久拒绝、原因未知的旧终态、显式启动后重置逐一对照。成员间和同一成员的独立事实都可共存。 |
| 旧、新公开调用面 | 校验旧严格 HTTP/IPC、GUI 参考类型和 mock、移动及订阅形状。验证 HTTP 请求、结果 schema 和例子都不含 IPC 专用字段；验证新本机 opt-in 形状、空列表的协商标记和旧 daemon 的保守降级。相同事实订阅重读无变更，跨身份请求扩展被拒。 |
| 升级前后清单 | daemon 停止、主 Agent 待重试、旧版、绑定读取中断都不隐式启动或修改。同一 incarnation 下，新增并绑定成员或 reset 移除成员若夹在两次读取之间，重读或报不可比较。拒绝内外完整性冲突；完整空清单、目录未知、rename、同名重建和已证实绑定消失按定义输出。 |
| 激活和恢复 | 覆盖取消、重复、绑定/成员/代次并发变动、同名替换、同成员多 harness 交接、busy、空或额外停止回执、停后崩溃、启动提交后崩溃、旧 ID 重放和另一次独立启动。验证带旧记录/旧终端时仍可识别无法保证新开的情形，确认新开时走实际启动参数、正常信任、启动失败与新代次回读。无额外 Agent 或成员受影响。 |

实现增量以各 PR 的实际 diff 同步 daemon `MethodSpec`、契约例子、OpenAPI、本地声明、涉及的客户端/GUI 参考生成物和 fixture；运行再生成检查、CLI surface 检查、`check_contract_impact` 与架构门。`check_contract_impact` 从 `src/` 删除侧抽取候选，纯字段添加也需要独立验证契约。回归优先复用现有模型绑定、目录、恢复 actor 及生命周期测试，允许的隔离环境中补跨实现和新代次运行观察；真实模型请求路由单列验证。首版 scope 不因中间层单独落地而扩大。[贡献规范](../../CONTRIBUTING.md#设计先行)

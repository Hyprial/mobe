# Agent 结构化提议与 Hook 反应链
当前状态：未实现

负责人批准后端提议与 GUI DTO/渲染分线。这里登记后端契约与实施顺序，验收以 [决策索引](../reference/decisions.md#d-agent-proposal-hooks) 为准。源码现状固定在 `5ee7064741900ebf36da0f593bc426b73bee02ed`。

## 范围与基线

当前可信页面的 [TaskHint](../../gui/src/features/chat/impl/assistant/TaskHint.tsx) 按已加载的 direct 消息匹配待办、行李词，关联下一条可用 `other` 消息。忽略状态只在当前历史条目中。[聊天控制器](../../gui/src/features/chat/impl/controller/use-chat-controller.ts) 打开内存草稿，[创建控制器](../../gui/src/features/agents/impl/edit/use-agent-edit-controller.ts) 在最终提交后创建和保存职责。现状覆盖部分非主 Agent direct，曾用于首段旅程。首版新路径有意限定于本人在同一目标 daemon 上与稳定身份的个人主 Agent 建立的已授权 direct，主 Agent 改名不影响判断。其他 direct、群、跨组织、外部适配器、Agent 间及来源不明的内容默认不参加。S4 验收须明确记录范围差异。

后端依次交付已提交回复证明、owner 私有提议、L2 MethodSpec 与创建对账、双生产者。#3559 负责 GUI DTO 底座、生成消费、告警 CI 和页面迁移组织。两线通过 L2 声明及生成的 `ProposalView` 交接。共享页面投影与生成器由其所有者维护，提议业务方法及语义由本线维护。S4 下游消费 Track 1 DTO 并接 TaskHint，S5 退旧。两层在 DTO 定义和生成可复现、warn-only CI 就绪后由下游安排。S0–S3 不修改 GUI 组件、生成器、CI 规则、宿主或浏览器路由。S2 负责方法声明、后端生成快照及消费向量，页面连接需等既有投影可用和生成产物验证。

<a id="existing-hooks-and-recap"></a>
## 现有 Hook 与 Recap Hook 机制实核与复用方案

下表的「在役」表示固定 Git 对象中标准 daemon 装配接通。具体部署、命中频率和成功生成历史需要单独证据，本次只读源代码与本地历史。

| 机制 | 状态与启用条件 | 基线证据 |
| --- | --- | --- |
| kernel/core v2 HookEvent | 在役。启动 delivery plane 时建立一个 `HookBus`、`DaemonHookService` 和 `TurnObserver`，供 turn/delivery、usage 及其他既有发布点使用。普通 observe 每 observer 一个单 worker `EffectLane`，默认队列 256，尽力而为。事件源局部序号不是持久游标，kind 登记也不保证每种事件都有发布点。成员回合从 `drain_member_turns` 直接调用订阅者，成功后 ACK，失败可重放。 | [kernel event](../../src/mobe/kernel/impl/hooks/events.py)、[bus](../../src/mobe/kernel/impl/hooks/bus.py)、[publisher](../../src/mobe/kernel/impl/hooks/publisher.py)、[transport 装配](../../src/mobe/core/app/application/wiring/transport.py)、[core hook service](../../src/mobe/core/app/hooks/service.py)、[成员维护](../../src/mobe/core/app/application/messaging/maintenance.py) |
| 每 Agent `hooks.json` v2 observe / intercept | 已实现，个人路由默认无配置。`_hook_config_path` 取 Agent workspace 的同级 `config/hooks.json`。`schemaVersion: 2` 且合法的 `hooks[]` 项才激活，`consumer` 与 `handler` 二选一，默认命名表为空，合法 handler 的普通 observe 由 `_has_route` 懒建 lane。六种 turn/delivery 事件可配置。标准 `reply-reminder` 已订阅三种 `turn.*`，`_publishes` 可能短路 `_has_route`，冷启动仅配置这些 turn handler 时可能未建立 `agent-handlers` lane。成员回放另行直接投递。S3 复用 daemon 级注册。intercept 另须 `mode: intercept`、`delivery.prepared`、可注入的在线 handler，首匹配生效、默认 3 秒，失败放行。请求可能含完整正文且先于真实回复，Proposal 不走这条路径。 | [配置解析](../../src/mobe/kernel/impl/hooks/config.py)、[查找与装配](../../src/mobe/core/app/application/wiring/transport.py)、[命名表](../../src/mobe/core/app/daemon_wiring/hooks.py)、[拦截](../../src/mobe/core/app/hooks/intercept.py) |
| `core/app/biz_hooks` | 在役的 daemon 级 `quota` 与 `reply-reminder`。标准 `daemon_dependencies` 注入工厂。quota 在 watchdog 和工厂存在时注册，使用 `turn.failed` 和 `usage.refreshed`，usage cache 存在时挂刷新回调。reminder 在工厂存在时注册，听三类 turn。两者无需个人 `hooks.json`，业务判断和查询走现有端口。 | [标准依赖](../../src/mobe/core/app/daemon_wiring/__init__.py)、[quota 装配](../../src/mobe/core/app/application/wiring/quota_hooks.py)、[reminder 装配](../../src/mobe/core/app/application/wiring/reply_reminder_hooks.py)、[quota consumer](../../src/mobe/core/app/biz_hooks/quota/consumer.py)、[reminder consumer](../../src/mobe/core/app/biz_hooks/reminder/consumer.py) |
| `core/app/session_plugins` 与 RecapPlugin | 在役且源码默认启用。`transport` → `wire_session_writes` → `wire_app_session_plugins(plugins=None)` 创建默认 RecapPlugin 与既有 conversation 块端口，注册 daemon 级 `session-plugins`，处理 `turn.completed`。可用 `H/settings.json` 的 `sessionPlugins.recap.enabled: false` 关闭生成。缺文件、缺项或布尔值无效回默认 `true`。默认阈值为 1 个合格回合、1 条新可见消息、0 秒最小间隔，每次最多 40 条输入（配置上限 200）。 | [接线入口](../../src/mobe/core/app/application/wiring/delivery_hooks.py)、[默认插件](../../src/mobe/core/app/session_plugins/impl/wiring.py)、[配置读点](../../src/mobe/core/app/session_plugins/impl/config.py)、[默认值](../../src/mobe/core/app/session_plugins/impl/contracts.py)、[插件](../../src/mobe/core/app/session_plugins/impl/recap/plugin.py) |
| 历史 v1 post-turn、recap 日志及交付时 `recentRecaps` | 已退役。早期 `turn-hooks.json`/`recap: true`/`recaps.jsonl` 是逐 Agent 默认关闭的入口（本地历史 `c70d421d19`）。`d4f2ccb809` 已移除 v1 服务。后续 `f138c6db09` 启用 session writer 并删除剩余 `biz_hooks/recap` 日志 writer/consumer 与交付注入，`d9568c0c6e` 合入。中性的 `delivery.prepared` v2 intercept 保留，旧 `before-delivery` 名称和 recap 上下文无现行开关。 | [历史设计](design-turn-hooks-recap.md)、[参考手册](../reference/turn-hooks.md)、[退役测试](../../tests/daemon/turns/hooks/transport/test_transport.py)、[小结块决策](../reference/decisions.md#d-recap-blocks) |

### 已查明的默认与仍需现场证据的部分

早期「没有启用」可由旧机制默认 opt-in 解释，今天旧配置不会激活功能。现代 RecapPlugin 的实际生成还有几道条件。`binding.py` 要求成功 completed、有效 actor 与 delivery、与成员身份匹配的 `daemon.turns` 或 `daemon.member-turns` 来源及经确认的路由，无法解析规范会话就不排程。host 要求有效块端口、配置启用和读者资格。实际端口的 `is_private_conversation` 检查来源存在且 reader 在成员中，合法 direct 可通过，不能仅凭名称推断全部私聊禁止。端口只读完整历史并过滤无权、派生和已覆盖内容。达到阈值后，`GatewayRecapGenerator` 经 `session_models` 查本机 Agent/成员的有效 runtime gateway 绑定，依赖可用模型与可解析输出，成功才写本对话的作者小结块。缺绑定、缺完整页、无新可见消息、显式关闭或模型失败都可能无块。仓内离线证据无法确定某次部署为何没有产生小结，未读取运行配置、日志和生产数据。 [回合绑定](../../src/mobe/core/app/session_plugins/impl/binding.py) · [宿主](../../src/mobe/core/app/session_plugins/impl/host.py) · [块端口](../../src/mobe/core/app/application/messaging/session_writes.py) · [模型端口](../../src/mobe/core/app/session_plugins/impl/generation.py) · [模型绑定](../../src/mobe/core/app/application/model_binding/__init__.py)

### 复用边界

S3 在既有 daemon 组装处注册受范围筛选的 observe consumer，复用 v2 总线、短回调、按作用域串行、代次栅栏与注入端口模式。`conversation.watch` 是证据缺口的补读唤醒，沿用该公共通知口，不建立第二套 Hook 总线。Recap 按 `(plugin, agent, conversation)` 处理，host 可用新 turn 替换 pending，内存去重只帮助调度。Proposal 保存最早未判位置、首次引导槽及持久裁决，不受后续追问覆盖。Recap 有写自己会话块的权限，Proposal 仅对 owner 私有存储写状态。两者不共享写者、凭据、过载承诺或重试预算。未来获准的模型判断可经既有 typed gateway 模式实现隔离端口，首版 B 无模型调用，也不借 Recap 代跑。Recap 或插件结果不成为提议根。

S0 只在旧参考和设计中标记退役、纠正现行 `recentRecaps` 说明并链接本节。保留历史正文与 2026-09-26 的机制/策略分离约束，其他参考页漂移由其所有者后续处理。

## S1　已提交回复证明与私有领域

### Conversation 公共证明

从 [conversation 公共面](../../src/mobe/core/domain/messaging/conversations/interface/__init__.py) 扩充 [接口表](conversation-files-2026-12-24.md#接口各功能只说要做什么)，由 conversation 所有者实现和验收在役来源适配。可复用其授权的 `find/history/watch`，证据不足时先补契约。[共享会话实现](../../src/mobe/core/domain/messaging/conversations/shared/service.py) 已有查找、历史和变化通知，[组装](../../src/mobe/core/app/composition/conversations/wiring.py) 的 `conversation_files` 默认关闭。旧 [reply surface](../../src/mobe/core/app/application/messaging/inbox_surface/reply/__init__.py) 的 pending 或失败也可有 `replyMessageId`。

证明操作只读。输入绑定当前读者、稳定目标、候选根请求和回复。输出至少包含规范 `conversationId`（页面文档 ID）、根与回复 ID、已建立的 `replyTo`、提交顺序、参与身份及其授权来源类别、修订和完整性证据；无法证明时返回缺证，供业务停留在关闭态。确定同一会话和正确参与方、两条均已提交且当前可见、版本仍有效、未撤回、来源非派生。同批仅在关系唯一且可证时继续。`watch` 仅作为失效通知，变化读必须可重新核验旧插入、编辑、撤回和失权。调用不得推进 ACK、已读、处理进度或投递。ProposalService 只用公共面，正文留在 conversation，禁止直读 inbox、recorder、私有表和投递队列，禁止借此开启全局 `conversation_files`。

### ProposalService 与私有存储

`core/domain/messaging` 下独立 proposal 模块拥有值对象、状态机和持久操作端口。app 编排鉴权、conversation 证明和策略，`core/edge/adapters/storage` 放具体存储，组合根注入。遵循 [application port](../reference/decisions.md#d-application-port)、[分域存储](../reference/decisions.md#d-local-sqlite-ports) 和 [架构边界](architecture-boundaries-2026-12-03.md)。目标 daemon 是唯一裁决者，存储按 owner 与稳定目标隔离，不写入 conversation、feed 或 Agent/Cell 资料。

持久唯一键为 `(owner, target, conversationId, rootMessageId, replyMessageId, kind)`，首次引导以 `(owner, target, first-conversation)` 另占单槽。按已确认顺序选最早合格回复。相同锚点在有界合并窗口内优先使用工具候选，已发布记录保持原锚点和模板。候选内部可暂存，只有证据有效且夺得槽位才成为 `pending`。`pending` 可通过一次原子决定进入 `accepted`、`dismissed` 或 `expired`。决定不可反转。同事务完成 revision、期限、作用域、来源可见性和幂等回执裁决。证明修订必须有可说明的失效栅栏，失权后读不到记录或锚点。终态或清理后保留最小抑制记录，防旧事件复活。首版同目标多窗或配对端共用权威，跨独立主机一致性另验收。

## S2　声明、权限与创建对账

| L2 方法 | 入参 → 结果 | 暴露范围 |
| --- | --- | --- |
| `proposals.emit` | `requestMessageId, replyMessageId, templateId, idempotencyKey` → `recorded / skipped` | 已准入且绑定对话的 worker，`bound-agent`，`http_exposed=false`。S2 定义声明及受控 relay 边界，S3 才接真实工具。 |
| `proposals.list` | `conversationId, cursor?, limit?` → `conversationId, items: ProposalView[], snapshotRevision, nextCursor?` | 获准 `local-operator` 页面范围，固定快照、按权过滤后分页。 |
| `proposals.get` | `proposalId` → `item: ProposalView, execution?: ExecutionView` | 同范围复核可见性，对外统一处理越权与不存在。 |
| `proposals.dismiss` | `proposalId, expectedRevision, idempotencyKey` → `decisionId, proposalId, status, revision` | 获准且具当前写能力的页面。 |
| `proposals.accept` | 同 dismiss → 同字段及 `creationAttemptId` | 同写权限。仅记录采用并分配对账键。 |

端口由使用方 `core/edge/api/ports` 定义，app 实现。请求目录负责转译和校验。依据现有 [MethodSpec](../../src/mobe/kernel/impl/contracts/daemon/method_spec.py) 和 [页面方法投影](../../src/mobe/kernel/impl/contracts/daemon/page_access/methods.py)，闭合请求对象均为 unary，`confirmation=none`，读 `mutates=false/retry=safe`，写 `mutates=true/retry=never`。声明的幂等模式一致，`key_field` 留空。业务键必填用于回执，同键同参回原决定、不同参拒绝，始终先鉴权。身份、绑定、目标、代次从服务端得到。[已授权配对端](../../src/mobe/core/edge/api/request_catalog/mobile/paired/__init__.py) 须过现行目录与派发双重范围。写帧必带方法 `revision` 与 `operationKey`，声明业务键时后者须等于 `params.idempotencyKey`。读帧禁止 `operationKey`，可选的方法 `revision` 有值即校验。帧的 revision 标识方法形状，参数 `expectedRevision` 用于提议裁决，结果 `snapshotRevision` 用于列表新旧判断。受限 HTTPS/PWA 首期无提议读取、订阅、提示、计数及写。worker 仅获候选提交，采用和创建均不可通过提议工具调用。普通写仍需该方法的 callable、mutates、verifiedWrites 与独立资源权限。停止、失权、缺能力或旧代次时保持关闭。

`ProposalView` 仅含 `proposalId`、规范 `conversationId`、`replyMessageId`、不透明 `revision`、`kind=agent.createDraft`、`status`、来源枚举、毫秒时间及可选 `seed`。`pending` 恰有 `seed={templateId, templateVersion, displayName, responsibility}`，终态省略。模板采用受审、钉版本的静态目录，首批 `todo`、`packing`。文案无源正文、正文插值或模型自由文本。不可见锚点剔除整项。`ExecutionView` 仅返回权威执行状态及可证的 `agentId`。后端同层复现 [OpenAPI](../../contract/daemon-request/openapi.json) 和 [声明快照](../../src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json)，提供空、终态、权限拒绝、冲突、未知等合成向量，与 GUI 线核对具名 DTO 的投影、兼容及 worker 字段不可达。提交后的失效提示若尚不能按订阅授权隔离，首版只靠受权页面进入或前台重读，实时跨端验收保持待验证。

### 创建权威与故障恢复

打开草稿、取消编辑都保持 `pending`。仅最后一次明确提交并完成校验后才调用 accept。accept/dismiss 并发只允许一个胜者。`accepted` 表示采用决定已成立。只有首次取得胜利的活动提交上下文可转入现有 [agent.create](../../src/mobe/core/edge/api/request_catalog/agent/lifecycle.py)，后者独立鉴权并检查 attempt 的归属与适用范围。`creationAttemptId` 为有界随机操作键，通过可协商元数据传递，绑定 owner、目标、当前提交范围和最终创建参数摘要。它不得写入 Agent/Cell 或包含消息、会话、提议 ID。创建权威在派发前持久一次性认领，并原子关联稳定 Agent ID 或提供等价、可证的恢复记录。读取 accepted、回放 accept 回执、旧窗口或不明回执均不能启动创建。认领前后持久化窗口须以阻断、崩溃和恢复用例核验。缺原子或等价证明时保持影子模式。

未知回执用 `proposals.get` 对账。服务端从已鉴权的 proposal/decision 的私有记录找回原 attempt，以同一个键查询创建权威，视图只返回可证状态和实体。创建权威区分 `unstarted / unknown / created / configurationIncomplete / failed`。证据缺失一律保持 `unknown`。如有明确续接能力，只有权威证明原操作未派发且在实际创建边界持久失效旧提交代次后，当前窗口经用户重新明确确认才可续接原 attempt。旧代次到达认领或创建边界都应被拒。缺任一条件保持待核，重放 accept 回执不会续发。只有创建已证实但职责尚未确认时进入 `configurationIncomplete`，包括创建后写职责前退出。配置完成取既有 `agent.cell.update` 的权威结果或该实体的对应版本回读，修复只指向同一 Agent。

名称或 `existing=reuse` 不构成归属证据。不自动补发、抢占或启动，禁止从提议预填 `harness`，普通手工创建保留现行参数与行为。新 Agent 仅接收用户确认的创建和配置字段，无源会话迁入、自动试聊或执行指令。

## S3　双生产者与 Hook 反应规则

A 由当前绑定 Agent 在正常回复后调用窄工具 `proposals.emit`，只交两个消息引用、允许的模板和业务键。服务端校验当前 worker 会话、绑定代次及本次已受理请求集合，并将回复的所有权与本次请求绑定。已返回的回复 ID 仍要等 S1 证明，暂存有界且到期丢弃。转正时重校验来源、代次与当前权限，拒绝同一 direct 中已不属于本次受理的旧消息对。MCP、Pi 扩展、worker relay 与载体能力按实装注册并分别验收，启动 skill 只解释用法。工具只有候选结果，对用户决定无读权。B 的历史补读独立适用其授权和一次性回看预算。B 用 daemon 的 [Hook consumer](../../src/mobe/core/app/hooks/service.py) 及 conversation 变更来标记脏作用域。`turn.completed` 只作唤醒，Hook payload、`seq` 或输出节选均不构成提交证明。批次恢复路径也只做非阻塞、有界的引用投递。异步应用 lane 再走只读证明、受审版本化本地策略和同一候选命令。

策略只从允许模板中选择，规则、否定样例与文案作为有限受审数据。首版 B 的额外模型调用预算为 0，主回复路径不等待 proposal，A 的工具往返单独计量。未来任何异步模型判断需独立授权、独立预算及审查。来源、根、原因、深度、策略版本和源修订由服务端派生。仅深度 0 的用户根可触发一层反应，最多一个子项。排除 recap、hook_request、通知、派生回声、提议和决定。回调可丢失、成员事件可重放，按作用域串行合并，保留最早位置。完整读且候选或跳过决定持久化后推进检查点，处理迟到插入、编辑、重启、溢出和来源变化。批次逐步续读，超过完整性预算停发，避免旧结果回写。发布前重校验权限与源修订。关停停止生产并保留终态与对账。无源正文、提示词或原始标识的聚合计量。

## 交付与验收

| 切片 | 进入下一层的证据 |
| --- | --- |
| S0 设计先行 | 纯文档。决策、术语、conversation 接口提案及旅程基线同交付。静态核对路径、锚点、分层、防重与权限边界，独审。设计 PR 合入 `dev` 后启动实现。 |
| S1 来源与领域 | 焦点 RED/GREEN 覆盖 pending ID、错人、旧 ID、乱序、同批多回复、撤回编辑、失权、ACK/读进度不变及跨重启唯一键。证明来源和身份不足时保持关闭。 |
| S2 协议和防重 | 证实 worker-only emit、正常配对读无键、读带键拒绝、写两键冲突零派发、两窗抢占、持久认领各故障窗口、旧代次迟到与显式续接竞争、创建后写职责前退出及旧客户端兼容。受影响的后端快照与客户端、mock 生成输出各由所属负责人复现并绑定同一契约增量。普通手工路径一致。 |
| S3 双生产者 | 证实同根 A/B 至多一项、同会话的旧有效消息对和换代后晚到工具不占槽、Hook 漏失与重放可补读、乱序和过载有界、派生环路无产物、关闭可保留终态。合成影子及真实受管工具分别验收。分别报告主回复影响和提议延迟，断言 B 额外送模 0。 |

S1–S3 串行保留每层独立 commit 和 RED/GREEN、手工独审、复验。通过 [集成线](../reference/decisions.md#d-intg) 在后端可用节点收口，最终 `dev` 门禁按节点真实基线及完整增量执行。S3 交付可供下游接入的后端能力，展示与写路径默认关闭。下游以[第一段旅程](user-journey/first-conversation/journey.yaml)为样例来源，单列产品现状与模拟差异：

| 向量 | 下游验收约定 |
| --- | --- |
| F05 / B04 | 示例只填输入框，实际发送后才有请求证据。问候和否定不触发，待办与行李用批准目录。 |
| F06 | 翻页、追问与重连保留首条合格回复锚点。 |
| F07 / B05 | 名称与职责可编辑，不带旧私聊。点击打开、取消或忽略时创建次数为零，手工创建独立。当前产品结果为编辑页，旅程自动进入私聊及预填试聊属于模拟，[#3410 尚待评审](../reference/decisions.md#d-agent-creation-recovery)。 |
| F08 | 按现状由用户手动进入新 Agent 对话，输入由用户明确发送。 |
| B10 | 旧记录保持原样。仅对有授权、有完整且可证明关系的范围一次有界回看，无证时不猜。旧浏览器标记可在原页保守抑制，不写成服务端决定。 |

另加改名后的主 Agent 稳定识别、普通非主 direct 有意收窄、缺接入或失权隐藏、已有草稿不覆盖或错绑四组向量。已启用新路径的范围不回退 GUI 正则，手工创建及聊天持续可用。真实性能、运行覆盖和跨端行为在 S0 为待验证。

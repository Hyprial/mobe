# 真人私聊入口的名册目标回退

Issue: #1250

## 背景

#1273 设计和 #1298 实现已经把首页的明示真人私聊句式接到组织名册。真实 internal 复测仍进入「选择接收问题的 Agent」，而同一环境的用户私聊能力存在。当前 GUI 组合层在 `message.send` 可用且 `conversations.list`、`conversations.history` 可读时允许会话发送，但 `PersonPicker` 仍要求 `targets` 目录能力。这样会把组织名册已经核验的真人路径错误地判为不可用。

## 决策

1. 真人入口的可用条件以本地操作员的已登录会话、`message.send` 及 `message.send.key_lookup`、消息读取能力、组织快照 `ready` 为准。`targets` 目录不是入口的额外硬依赖。
2. 组织明细读取成功后，GUI 先确认 `people !== null` 且 `identityIssue` 未设置，再按当前会话的 `localInboxUri` 校验名册本人。只有存在且仅存在一个 `isMe`、其 `chatTargetId` 是规范 `user:u.*` 且等于 `localInboxUri` 时，才建立回退集合。每个对端候选必须同时满足规范 `user:u.*`、非本人、非空账号、`sync === 'synced'`、当前 active 组织成员、组织明细中的 `chatTargetId` 与账号唯一，并且不能与另一个组织成员复用地址或账号。名称、账号和组织标签只来自该次成功的 `loadOrgDetail` 快照。
3. 回退集合使用单独的 `VerifiedOrgContact` 内存类型，不伪造 `ConnectedChatTargetRow` 的 `deliverable`、`actor` 或服务端 `orgs` 权限字段。该类型只包含本次成功读取的 `orgId`、规范 `user:u.*` 地址、账号、显示名和登录代次。组织明细类型是展示面，不能单独宣称权限或送达能力。候选构建仍拒绝非规范地址、本人、空账号、重复账号/地址、`people === null`、`identityIssue`、未同步成员和非 active 组织。已有服务端 `targets` 路径继续经过 `readDirectTargets` 的 canonical、actor、重复地址和组织列表过滤。
4. 该目标集合只在当前登录代次的控制器内存中存在，不写入目录、草稿或持久化配置。新增 `setTemporaryHumanTargets(rows, localUser, loginGeneration)` 与 `clearTemporaryHumanTargets()` 的控制器内部接线。`PersonPicker` 在成功读完组织明细并完成上述核验后设置集合，在 scope、gateway、登录代次或组件卸载变化时清除，并取消或丢弃所有旧的异步名册回包。登出、重新登录、身份 generation 变化必须先清除集合，再允许新会话建立集合。`targets` 服务能力存在时不设置回退集合，继续使用服务端目录。
5. `usePersonDraftAvailable` 不再把 `capabilities.chatTargets` 作为硬条件，但仍要求 `chatSend`、`message.send.key_lookup`、`messageRead`、本地操作员会话和组织快照 ready。明确的真人句式在条件不成立时停留在真人入口的不可用/核验失败页，不得回退到个人 Agent 选择器或把正文交给 Agent。只有普通问题才保留原来的 Agent 分流。
6. `ConnectedChatPage`、`useConnectedChat`、`shared-connected-chat` 和 `ConnectedChatController` 必须共同支持 `chatTargets` 缺失时挂载。页面不能因 `!chatTargets` 直接返回空，也不能把缺失能力伪装成服务端目录。控制器接收可选的 `VerifiedOrgContact` 集合，并只允许当前登录代次、当前 active 组织、当前 `localInboxUri` 与集合一致的 canonical 真人目标进入 `select` 和草稿路径。选中或发送前重新读取组织明细。真正的可投递性由现有 `message.send` 后端授权决定，GUI 不把组织成员快照转换成 `deliverable` 权限；若后端返回 `UNSUPPORTED_TARGET`、`TARGET_UNRESOLVED` 或明确拒绝，保留草稿并显示不可发送原因，不重发。核验失败时清除集合并返回“组织信息待核对”，不得导航、创建草稿或调用 `message.send`。新真人会话允许以规范用户地址作为目标，已有会话仍使用服务端返回的 conversationId。发送、幂等键、未知回执恢复和用户点击发送保持现有路径。
7. `targets` 能力存在时继续使用服务端目标目录并执行现有去重和可投递校验。回退集合只补充缺失的真人目标，不替代 Agent 目标目录，也不放宽群聊、Agent 选择、组织权限或后端权限。回退集合不参与群聊成员添加。

## 验收

- 在没有 `targets` 能力、但具备 `message.send`、`message.send.key_lookup`、消息读取和组织明细读取时，明示句式打开真人候选，选择后创建真人私聊草稿，未点击发送前不调用 `message.send`。
- 组织名册缺失本人、本人地址不一致、对端地址非规范或重复账号时，入口显示核对失败，不导航、不写草稿、不发送。
- 回退 `VerifiedOrgContact` 的 `orgId`、规范用户 URI、账号、显示名或 `loginGeneration` 不完整、重复或与最新组织快照不一致时，`contacts()` 和发送前核验都拒绝。后端返回 `UNSUPPORTED_TARGET` 或 `TARGET_UNRESOLVED` 时保留草稿并显示明确拒绝，不能靠 `message.send.key_lookup` 绕过。
- 旧登录代次、登出/重新登录、组织切换、组件卸载和组织重读失败后，临时集合被清除，迟到回包不得重新注入目标，已有草稿保持不变，不能向旧目标发送。
- `targets` 能力存在时，原有 Agent 目标、真人目标、撤权、重读、同名消歧和草稿冲突用例保持通过。
- 真实匹配当前 `dev` 的 internal 构建上，用两个账号和两台独立设备复测首页真人句式、真人发送、后端明确拒绝、对端回复、重开历史和未确认回执。必须包含 #1250 报告的无 `targets`、Safari/CLI GUI 失败组合，并记录每端登录代次、组织、版本、浏览器和操作步骤。单机、Contract Mock、CLI 指定发送者不计为真实通过。

## 边界

本修订不新增 daemon 方法、协议字段或组织权限。它只修复 GUI 对已有组织名册和聊天发送能力的错误组合。真实双机、真实 Chrome、安装包和生产组织在实现合入前保持 UNKNOWN，未满足时 issue #1250 继续 OPEN。

## GUI 交接记录

| 字段 | 内容 |
| --- | --- |
| Change ID | `#1250-UI-01` |
| 状态 | `BLOCKED`，设计修订等待独立审核，真实双机未验收 |
| 平台 | `shared`，预览、正式 Web 和原生壳复用同一组件 |
| 页面/组件 | `gui/src/features/chat/impl/recents/MobeCard.tsx`、`gui/src/features/chat/impl/assistant/PersonPicker.tsx`、`contact-draft.ts`、`gui/src/features/chat-channels/impl/connected-chat.ts`、`gui/src/features/chat/impl/controller/shared-connected-chat.ts` |
| 目标分支 | `dev`，实现前需先合入本设计 PR |
| 关联任务/PR | Issue #1250，设计 PR #1312，前置实现 PR #1298 |
| Applicable-Decision | `gui/docs/ui-development-standard.zh-CN.md` 单套 GUI 与单一请求路径 |

### 单套 GUI 交付检查

- 预览与正式入口：同一 `Shell` 路由和 `MobeCard`/`PersonPicker` 组件，原生壳只承载 `hyprial gui`。
- 数据源和控制器：真实 daemon 的 `OrgDomainProvider`、`ConnectedChatController` 和 `message.send`。不新增浏览器请求、第二套页面或本地 durable inbox。
- 双入口验证：实现后必须在正式 Web 与预览/原生壳对应入口各执行一次 no-target fallback、拒绝条件和草稿冲突步骤。当前均为 `NOT RUN`，不能以 Contract Mock 代替真实后端。
- 生产隔离：临时目标只存在控制器内存，不写 localStorage、目录、凭据或 URL。当前未完成实现，状态 `BLOCKED`。

### 状态矩阵

| 场景 | 期望展示 | 可用动作 | 真实性 |
| --- | --- | --- | --- |
| 组织明细读取中 | `LoadingState` | 取消/返回 | 真实 daemon 待测 |
| 无 `targets` 但已核验组织成员 | 真人候选列表 | 选择后进入私聊，发送仍需用户点击 | 真实 daemon 待测 |
| 本人缺失或地址不一致 | 组织信息待核对 | 返回、重新读取 | 真实 daemon 待测 |
| 目录/组织读取失败 | `ErrorState` | 重试、返回 | 真实 daemon 待测 |
| 登录代次或组织变化 | 清除临时目标并提示重新读取 | 返回、重新读取 | 真实 daemon 待测 |
| 发送回执未知 | 保持未知并提供原请求核对入口 | 不自动重发 | 真实 daemon 待测 |

### 验证记录

| 检查 | 结果 | 备注 |
| --- | --- | --- |
| 设计文档 `git diff --check` | 待本次提交复核 | 设计 PR |
| GUI 单元/组件测试 | NOT RUN | 实现 PR 负责先失败后通过 |
| 预览/正式 Web 双入口 | BLOCKED | 实现未完成 |
| 两账号两设备真实 daemon | UNKNOWN | 需要当前 internal 构建和两台独立设备 |
| Safari/CLI GUI 复现 | UNKNOWN | 必须覆盖 #1250 失败报告 |
| 安装包/原生壳 | UNKNOWN | 不计入单机或 Contract Mock 通过 |

### 剩余缺口

| 缺口 | 类型 | 影响 | owner | 下一步 |
| --- | --- | --- | --- | --- |
| no-target fallback 实现 | IMPLEMENTATION | #1250 仍无法从首页选择真人 | GUI 线 | 设计合入后建立 intg 分支实现 |
| 真实双机/Chrome/Safari 验收 | PLATFORM | 不能把代码通过写成产品通过 | QA/owner | 生成匹配 internal 后按步骤实测 |
| Feishu 表回填权限 | PLATFORM | 无法写入验收状态 | owner | 给 h2b monitor app 申请 `base:record:read` 与 `base:field:read` |

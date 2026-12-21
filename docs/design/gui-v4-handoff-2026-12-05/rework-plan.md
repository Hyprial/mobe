# GUI 重做计划：用 12 月 8 日原型完整替换现有界面

2026-12-16 更新。新建菜单、对话标签、名册与服务入口以[决策索引](../../reference/decisions.md#d-gui-scoped)为准，以下原型在这几处保留为历史依据。小结与动态以 [d-recap-blocks](../../reference/decisions.md#d-recap-blocks) 为准（负责人 2026-12-21，#1636）：没有「总结新消息」，只有作者能改小结和标签。

## 0. 决定

- **owner 2026-12-08**：本 PR（#272）中的原型就是新的 GUI 设计，用它**完整替换**现有 GUI。
  本 PR 列明重做计划后即可合入 dev；实现另起 PR，按本文切片推进。
- 画面的唯一来源：[`docs/design/user-journey/prototype/current.html`](../user-journey/prototype/current.html)
  （公开版 SHA-256 见该目录 [README](../user-journey/prototype/README.md)），
  标题「mobe 原型（交给设计师 · 2026-12-07）」，配色 Radix olive + mauve。界面规则以
  [decisions-2026-12-06.md](decisions-2026-12-06.md)（D1–D13）与
  [群聊与动态旅程](../user-journey/README.md)（B/H/X/F 事件、D01–D12）为准。
- owner 2026-12-08 补充：先完成整个界面的重构，再逐个接 daemon request（第 4 节）；旧 GUI 中有、原型中没有的内容全部删除（第 3 节）。
- `current.html` 中 provider 页只有列表，细节参考 [`provider-settings-v4.1.html`](prototype/provider-settings-v4.1.html) 与
  [provider-settings.md](provider-settings.md)，入口按 D10 在「设备 → 模型服务商 Key」。旧稿的首次使用与受邀人页不实现（第 3 节）。
- 已被取代：v4 原件的浮动吉祥物（`.pet-stage`）、「部门」、空间名「本机工作室」、交付成果首页、对象面板「组织」页签与「关系与路由」，
  以及 provider-settings.md 第 2 节「头像菜单 → Agent 设置」的入口位置。

本计划以 dev `9076f921a6` 的 `contract/daemon-request/openapi.json` 与 `gui/src` 为基线核对。
原型逐屏清单来自 2026-12-08 在离线 Chromium（1440×900、390×844）中逐个入口点击 `current.html`。

## 1. 实现约束（每一片都适用）

1. **原地替换**：在根 `gui/` 内替换展示层，不新建第二套目录、不恢复 `src/gui`/`app`，也不把原型 HTML 当作产品预览提供。
2. **单套 GUI**：预览与正式入口复用同一视图，只换数据源、能力适配器与控制器
   （[单套 GUI 规则](../../../gui/docs/ui-development-standard.zh-CN.md#single-gui)、[共享入口](../../../gui/docs/shared-ui-entry.zh-CN.md)）。
3. **数据只走 daemon request**；mock 例子只写进 `contract/daemon-request/openapi.json`，由 `gui/contract-mock` 回放
   （[单一路径](../../../gui/docs/ui-development-standard.zh-CN.md#single-request-path)）。所以每片先落契约例子，再写界面。
   请求路径、mock 来源与模块边界三份清单只减不增。
4. **没有 daemon 方法的能力不渲染入口、不模拟成功**（规范 §4.7）。原型里的「原型未接入」提示、`localStorage` 状态、
   固定回复和「演示：别人刚改过」按钮都不进入产品。
5. **业务逻辑在 daemon**：GUI 只请求和呈现。缺的方法登记为 daemon 工作，不在 GUI 内补实现。
6. **模块结构**：feature 以 `index.ts` 为公共面、实现在 `impl/`；跨 feature 只走公共入口
   （`npm --prefix gui run check:module-boundaries`）。
7. **视觉**：颜色只走 `--ui-*` token，按 D8 在 `gui/src/styles/themes/` 内**替换**为 Radix olive + mauve 的浅色与深色两套值，不保留旧色板；
   头像按 D4、D11、D12 实现为一个共享组件。
8. **交付**：每个实现 PR 按 [UI 交接模板](../../../gui/docs/ui-change-handoff-template.zh-CN.md) 写共享视图路径、双入口证据与未测范围；
   未实测项写 UNKNOWN 或 BLOCKED。

## 2. 原型界面 → 现有代码 → 契约

「处理」：**重写视图**指重写展示层，保留现有控制器、状态与 API 适配；**新建**指现在没有；**删除**见第 3 节。
「缺的方法」都是 daemon 工作，排期见第 4 节。

| 原型界面（current.html） | 现有代码（`gui/src`） | 处理 | dev 已有方法 | 缺的方法 |
| --- | --- | --- | --- | --- |
| 侧栏：工具条（深浅切换、搜索、通知、新建、收起）、mobe 卡片、组织胶囊、最近对话、底部「我的账号 / 动态 / 设备」 | `components/Rail*`、`app/AppShell`、`components/AccountMenu` | 重写视图 | `conversations.list`、`org.list` | — |
| 对话页：消息流、引用回复、@ 提及、发送中/失败/未知、加载历史 | `pages/ChatPage`、`ConnectedChatPage`、`features/chat`、`agent-chat`、`chat-channels` | 重写视图，沿用消息生命周期与接收确认 | `conversations.get/history/post`（含 mentions） | — |
| 对话中的 Recap 卡片：「总结新消息」、添加标签、分享到动态、查看动态 | — | 新建 | — | recap 生成与读取（G-A1，D11） |
| 搜索（⌘K） | — | 新建 | `conversations.list` | 跨对话正文搜索（是否需要待定） |
| 新对话、新建群聊、添加群成员、编辑群聊 | `features/chat-channels` | 重写视图 | `conversations.create`、`conversations.members.add/remove` | 群聊头像存放（D11） |
| 通讯录 | `pages/ContactsPage`、`features/account` | 重写视图 | `identity.users.list`、`agent.list`、`org.*` 名册 | — |
| 创建 / 编辑 Agent：基础信息、成员、消息流向、运行；检查并发布 | `features/agents` | 重写视图 | `agent.create`、`agent.cell.get/update`（`expectedRevision`）、`agent.start/stop`、`agent.model.*` | 凭据与组织两项待对齐（G-B1） |
| 头像页（上传图片、mobé 形状与颜色） | `components/AgentAvatar` | 新建共享组件 | — | 图片存放与大小上限（D11） |
| 对象面板：Agent（资料库 / 设置、启用、重命名、删除）、群聊（成员）、人 | `features/agents`、`chat-channels` | 重写视图 | `agent.rename`、`agent.destroy.preview` → `agent.destroy`、`conversations.members.*` | 资料库（G-A3） |
| 动态：卡片、标签与对话筛选、喜欢、收藏、评论续写、分享链接、来自分享链接的落地 | — | 新建 | 续写用 `conversations.post` | 动态发布、列表、喜欢、收藏、未读（G-A2、D01–D10、D12） |
| 通知：铃铛弹层与通知页 | `components/NotificationCenter`（本地通知） | 重写视图 | — | 通知来源与已读（D01、D02） |
| 设备弹层与设备页：状态、Agent、重启 daemon、移除设备、更新记录、运行诊断 | `pages/DevicePage`、`features/settings`、`features/network` | 重写视图 | `user.device.status`、`daemon.status`、`autoupdate.status` | 远端重启、移除前迁移、诊断内容 |
| 设备 → 模型服务商 Key | `features/model`、`connections` | 重写视图，按 provider-settings.md | `user.provider.list/login/login.status/login.callback/login.cancel/logout` | provider-settings.md Q1–Q4 |
| 设备 → Auth 登录文件 | `features/agent-provider`（`NativeAuthList`、登录文件） | 删除（第 5 节 R3） | — | — |
| 设备 → 平台接入 | `features/connections` | 重写视图 | `adapter.*`、`management.adapter.remove.preview/remove` | — |
| 用户设置：显示名称、外观、语言与时区、账号与登录 | `pages/SettingsPage`、`features/settings` | 重写视图 | `identity.whoami`、`auth.logout`；外观只存本机 | 显示名称修改、语言等账号偏好的存放 |
| 组织：加入 / 创建对话框、组织切换、组织概览（概览、成员、子组织、机器、拓扑、文件、邀请） | `pages/OrgPage`、`pages/org`、`features/org`、`features/network` | 重写视图 | `org.list/create/join/invite/remove/leave`、`org.network`、`orgfs.spaces/ls` | 组织切换（`org.use` 未开放给 GUI）、拓扑、邀请列表（第 5 节 R4） |
| 管理组织：基础信息、成员名册、子组织；检查并发布 | `features/org` | 重写视图 | `org.create {parent}`（子组织）、`org.invite`、`org.remove` | 改名、名册与子组织编辑、版本化发布（G-B8，第 5 节 R4） |
| 语音输入、语音模式、添加附件 | — | 不做入口 | — | 附件与语音（G-A3、G-B6） |

## 3. 删除的现有界面

owner 2026-12-08：旧 GUI 中有、原型中没有的内容**全部删除**，以后需要时再做。删除在第一段（F 片）完成，不保留开关或隐藏入口。

| 删除 | 说明 |
| --- | --- |
| `pages/StartPage` 与 `pages/start`（起始页与计数） | 桌面端打开即对话页，手机端打开即最近对话列表 |
| `pages/FirstRunPage` 与 `features/onboarding` 的首次使用向导 | `current.html` 没有首次使用流程；未登录仍由现有 `app/LoginRequiredPage` 处理 |
| 受邀人落地页（旧稿） | `current.html` 没有；分享链接落地与「加入组织」对话框是原型里的入口 |
| `features/network` 的拓扑图 | 组织概览「拓扑」页签按原型做文字列表 |
| `pages/ConnectionsPage`（独立的连接页） | 平台接入改在设备页 |
| `features/agent-provider`、`features/model` 中按 Agent 授权凭据与原生登录文件的视图 | 见第 5 节 R3：provider 登录只在设备页，走 `user.provider.*` |
| `src/dev` 中只服务于以上页面的场景与 fixture | 清单行随之删除，只减不增 |

## 4. 推进方式：先做完全部前端，再逐个接线

owner 2026-12-08：先按原型完成整个界面的重构，再逐个接 daemon request。以最大并行度推进，由 hc session 并发开发。

### 4.1 分支

- 从 dev 新建集成分支 `intg/gui-rework`。各片从它切短分支、提 PR 合回它；本地焦点测试与 GUI 门禁通过即可合入。
- 关键节点（第一段完成、第二段每批接线完成）把 `intg/gui-rework` 合入 dev，此时跑完整 CI。

### 4.2 第一段：界面重构（前端）

页面一律写成「视图 + 视图模型 + 动作端口」：视图只吃视图模型和回调，不知道数据从哪来。dev 已有方法的页面由现有控制器或 Contract Mock 供数；
dev 没有方法的页面（第 2 节「缺的方法」列）按第 5 节 R6 契约先行：daemon 先声明方法与例子，预览经 Contract Mock 供数；真实 daemon 下返回不可用，界面按规范 §4.7 处理。
声明这些方法的工作是第一段的 C 片（daemon 与 `contract/`），与 F、P 片并行。

| 片 | 文件范围（互不重叠） | 内容 |
| --- | --- | --- |
| F 地基 | `styles/`、`components/`（头像、外壳、侧栏、账号菜单、通知弹层骨架）、`app/`、`App.tsx`、`state/gui-view-model.ts` 的路由类型、第 3 节的删除 | Radix olive + mauve 浅深两套 token 与主题切换；共享头像组件（D4、D11、D12）；新侧栏与工具条；全部新路由的占位页；删除第 3 节各项 |
| P1 对话 | `pages/ChatPage*`、`features/chat`、`agent-chat`、`chat-channels` | 对话页、引用回复、@ 提及、Recap 卡片视图、新对话、新建群聊、群聊对象面板与编辑、人的对象面板、⌘K 搜索（最简：本地匹配对话名与预览） |
| P2 Agent | `features/agents` | 创建 / 编辑 Agent 的 cell 编辑页（四个页签、检查并发布）、Agent 对象面板、重命名、删除、头像页 |
| P3 组织与通讯录 | `pages/OrgPage`、`pages/org`、`features/org`、`pages/ContactsPage`、`features/account` 的通讯录部分 | 加入 / 创建对话框、组织切换、组织概览七个页签、管理组织、子组织、通讯录 |
| P4 设备与设置 | `pages/DevicePage`、`pages/SettingsPage`、`features/settings`、`connections`、`model` | 设备弹层与设备页、模型服务商 Key（provider-settings.md）、平台接入、更新记录、用户设置、退出登录 |
| P5 动态与通知 | 新 `features/feed`、新 `features/notifications` | 动态页、筛选、喜欢与收藏、评论续写、分享对话框与分享链接落地、通知弹层与通知页 |

- F 先做并合入；P1–P5 在 F 进行期间只读原型与代码、出施工图，F 合入后同时开工。
- 每片：一个 `planer` 负责，可再起 `tester` / `drafter`；合入前由 `critic` 只读审查。
- 片间共享的东西（token、头像、外壳插槽、路由类型）只在 F 改；P 片需要改时报告给协调者，由 F 的负责人统一改。

### 4.3 第二段：逐个接线

按 daemon 方法是否就绪分批接线，每批一个 PR。

| 批 | 接线 | 依赖 |
| --- | --- | --- |
| W1 | 对话、群聊、通讯录、Agent 编辑（`agent.cell.*`）、平台接入、provider Key、组织列表 / 创建 / 加入 / 邀请 / 机器 / 文件 | dev 已有方法 |
| W2 | Agent 模型选择（公开的网关模型绑定与模型清单）、provider-settings.md Q1–Q4 | Magpie 线 |
| W3 | 组织切换（`org.use` 开放给 GUI）、改名、名册与子组织编辑、邀请列表 | `org-cell-next` 线与 BetterAuth 邀请改造 |
| W4 | Recap、动态、通知、资料库、头像图片、显示名称与账号偏好 | daemon 新增方法；旅程 D05–D10、D12 定案 |

验收：双入口（Contract Mock 与真实 daemon）看到同一视图且操作结果正确；未接的项写 BLOCKED。

## 5. 决定与待定

| 编号 | 问题 | 结论 |
| --- | --- | --- |
| R1 | 旧 GUI 有、原型没有的界面 | 已定（owner 2026-12-08）：全部删除，见第 3 节 |
| R2 | 首次使用与受邀人 | 已定：随 R1 删除，以后再做 |
| R3 | provider 登录放在哪里，「Auth 登录文件」怎么办 | 已定（owner 2026-12-08 同意建议）：provider 登录放在设备页，只对**当前设备**可操作，接 `user.provider.*`（dev 上只作用于本机 Magpie 网关，没有跨设备转发）；其他设备只显示在线状态与「到该设备上管理」。「Auth 登录文件」删除：它依赖的 `agent.provider.login/logout/auth.list` 按 Magpie 第 6、7、13、14、20、22 条要删除，Claude Code、Codex 订阅改为 `user.provider.login` `kind=subscription` 的 provider 账号 |
| R4 | 多组织与子组织 | 已定（owner 2026-12-08）：一个账号可加入多个组织，组织内有子组织可加入。界面按原型做；dev 上与原型不同之处在接线段按 `org-cell-next` 线的结论对齐：`org.use` 未开放给 GUI；org cell 以 OrgFS 为准，没有用户可编辑的版本化写入；设备只属于根组织；邀请、移除仅所有者可做；加入子组织须持子组织所有者的邀请；群聊不属于组织；邀请链接格式以 `org.invite` 返回为准 |
| R5 | 搜索 | 已定：最简方案，本地匹配对话名与预览，以后再改 |
| R6 | 第一段里 dev 没有方法的页面在预览中如何供数 | 已定（owner 2026-12-08 选 a）：契约先行。daemon 先为第 2 节「缺的方法」声明 MethodSpec 与契约例子，实现前返回已登记的不可用错误；GUI 预览经 Contract Mock 回放这些例子。不放开 fixture 清单 |
| — | 原有待定项延续：G-A1–A4、G-B1、G-B8，provider-settings.md Q1–Q7，旅程 D05–D10、D12，以及 #455 | 见各项 |

## 6. 施工图阶段的决定（2026-12-08）

- P1–P5 施工图提出的 40 项待定，owner 2026-12-08 全部按建议定案，逐条见 [rework-decisions-2026-12-08.md](rework-decisions-2026-12-08.md)。
- 第 40 项修订（owner）：分享动态复制的是 mobe 内部引用 `mobe://<spaceId>/feed/<postId>`，由接收人自己的 daemon 按 OrgFS 权限解析，与 GUI 的地址、端口无关。
  GUI 会话 host 只监听本机回环地址、端口每次随机且需一次性启动凭证，所以 GUI 地址不能作为分享链接。从外部应用点击 `mobe://` 需要原生壳注册该 scheme，以后再做。
- 契约先行的落地方式：未实现的新方法在 daemon catalog 中标为 `unsupported`（reason `DECLARED_ONLY`），IPC 调用返回新码 `METHOD_NOT_IMPLEMENTED`；
  HTTP 不建路由，GUI 收到 `METHOD_NOT_FOUND` 后不渲染对应入口；预览经 Contract Mock 回放其例子。领域错误码在第一次真正抛出时登记。
- 跨线顺序交 t1rd 决定：`agent.create` 的显示名（第 13 项）排在 Magpie 退役之后；多组织与子组织的契约例子归 org-cell 线；P2 与 #350 的 `features/agents` 重叠。

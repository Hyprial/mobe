# GUI 重做计划：用 12 月 8 日原型完整替换现有界面

## 0. 决定

- **owner 2026-12-08**：本 PR（#272）中的原型就是新的 GUI 设计，用它**完整替换**现有 GUI。
  本 PR 列明重做计划后即可合入 dev；实现另起 PR，按本文切片推进。
- 画面的唯一来源：[`docs/design/user-journey/prototype/current.html`](../user-journey/prototype/current.html)
  （公开版 SHA-256 见该目录 [README](../user-journey/prototype/README.md)），
  标题「mobe 原型（交给设计师 · 2026-12-07）」，配色 Radix olive + mauve。界面规则以
  [decisions-2026-12-06.md](decisions-2026-12-06.md)（D1–D13）与
  [群聊与动态旅程](../user-journey/README.md)（B/H/X/F 事件、D01–D12）为准。
- `current.html` 没有画的三处，暂以旧稿为参考，只取流程不取样式，等设计师按新样式补画：
  首次使用（[`mobe-prototype-v4-first-use.html`](prototype/mobe-prototype-v4-first-use.html)）、
  受邀人（[`mobe-prototype-v4-invitee.html`](prototype/mobe-prototype-v4-invitee.html)）、
  provider 页细节（[`provider-settings-v4.1.html`](prototype/provider-settings-v4.1.html) 与
  [provider-settings.md](provider-settings.md)；入口按 D10 改在「设备 → 模型服务商 Key」）。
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
| 设备 → Auth 登录文件 | `features/agent-provider`（`NativeAuthList`、登录文件） | 待定（见第 5 节 R3） | `agent.provider.*` | — |
| 设备 → 平台接入 | `features/connections` | 重写视图 | `adapter.*`、`management.adapter.remove.preview/remove` | — |
| 用户设置：显示名称、外观、语言与时区、账号与登录 | `pages/SettingsPage`、`features/settings` | 重写视图 | `identity.whoami`、`auth.logout`；外观只存本机 | 显示名称修改、语言等账号偏好的存放 |
| 组织：加入 / 创建对话框、组织切换、组织概览（概览、成员、子组织、机器、拓扑、文件、邀请） | `pages/OrgPage`、`pages/org`、`features/org`、`features/network` | 重写视图 | `org.create/join/list/use/invite/remove`、`org.network`、`orgfs.spaces/ls` | 邀请审批（G-A4） |
| 管理组织：基础信息、成员名册、子组织；检查并发布 | `features/org` | 重写视图 | `org.invite`、`org.remove`、`org.publish` | 带版本的 org cell 读写（G-B8） |
| 首次使用（旧稿流程） | `pages/FirstRunPage`、`features/onboarding` | 重写视图，等设计师补画 | `auth.login.begin`、`auth.operation.get`、`org.create/join` | — |
| 受邀人落地（旧稿流程） | `features/onboarding` | 新建，等设计师补画 | `auth.login.begin`、`org.join` | 入组前能看到多少 recap（`invite.preview`） |
| 语音输入、语音模式、添加附件 | — | 不做入口 | — | 附件与语音（G-A3、G-B6） |

## 3. 原型里没有位置的现有界面

现有界面中，原型没有对应位置的有以下几处。按 owner「完整替换」的决定，默认在最后一片删除；第 5 节的待定项确认前不删。

| 现有界面 | 原型里的替代 |
| --- | --- |
| `pages/StartPage`（起始页与计数） | 没有：桌面端打开即对话页，手机端打开即最近对话列表 |
| `features/network` 的拓扑图 | 组织概览「拓扑」页签，原型是文字列表 |
| `pages/ConnectionsPage`（独立的连接页） | 设备 → 平台接入 |
| `features/agent-provider` 按 Agent 授权的凭据 | 本机网关账号由全部 Agent 共用（Magpie 第 7、8 条） |
| `src/dev` 中对应旧页面的场景与 fixture | 随各片删除，mock 只来自契约例子 |

## 4. 切片顺序与验收

每一片都单独提 PR 到 dev，依次合入，替换旧视图时不留两套展示实现。
「验收」指双入口（Contract Mock 与真实 daemon）都看到同一视图且操作结果正确，未接的项写 BLOCKED。

| 片 | 内容 | 依赖 | 验收 |
| --- | --- | --- | --- |
| R0 | 主题 token 换成 Radix olive + mauve 浅深两套，加主题切换；共享头像组件（mobé 4×4、Agent 角标、群聊方形、动态状态与「减少动态效果」） | 无 | 产物门、等价门通过；浅深两套在 1440 与 390 宽截图 |
| R1 | 外壳：新侧栏、工具条、账号菜单、手机端的列表即首页；删除 StartPage 与旧 Rail | R0 | 全部现有路由可从新侧栏到达；隐藏页规则（`page-availability`）不变 |
| R2 | 对话页、引用回复、@ 提及、新对话、新建群聊、群成员、通讯录、对象面板（不含资料库） | R1 | 真实 daemon 下单聊、群聊收发与历史续载；发送失败与结果未知态 |
| R3 | 创建 / 编辑 Agent 的 cell 编辑页、头像页（只用 mobé）、重命名、删除 | R1；G-B1 对齐 | `agent.cell.update` 版本冲突提示并保留草稿 |
| R4 | 设备弹层与设备页、模型服务商 Key（provider-settings.md）、平台接入；删除 ConnectionsPage 与旧 provider 视图 | R1；Q1–Q4 未到前按 provider-settings.md 的降级做 | 订阅登录、添加 Key、删除最后一把 Key 冲突；离线设备显示「上线后才能读取」 |
| R5 | 用户设置、组织（加入 / 创建、切换、概览、管理组织）、首次使用、受邀人 | R1；设计师补画首次使用与受邀人；G-B8 | 真实登录与入组；无 owner 的 home 上首次使用 |
| R6 | Recap、动态、通知 | daemon 先提供方法；D05–D10、D12 定案 | 按旅程 YAML 的 H/X/F 事件验收，6 支视频的场景在真实 daemon 上复演 |
| R7 | 收尾：删除第 3 节剩余旧界面与 dev fixture，各清单收紧 | R2–R6 | 等价门、产物门、模块边界门、请求路径门通过，清单行数不增 |

R2–R5 互不依赖，可以并行；R6 等后端。

## 5. 待定

本计划合入不需要以下各项先定案，但对应的片开工前要定。

| 编号 | 问题 | 影响的片 |
| --- | --- | --- |
| R1 | 起始页、网络拓扑图、独立连接页是否按第 3 节直接删除 | R1、R4、R7 |
| R2 | 首次使用与受邀人由设计师按新样式补画，还是先按旧稿流程实现 | R5 |
| R3 | 「设备 → Auth 登录文件」与 Magpie 第 6、20 条（移除原生登录文件）冲突：保留，还是从设备页删除 | R4 |
| R4 | 一个账号能否加入多个组织（受邀人旧稿写只能一个，原型的组织切换列出多个） | R5 |
| R5 | 搜索是只匹配对话名与预览，还是需要 daemon 提供正文搜索 | R2 |
| — | 原有待定项延续：G-A1–A4、G-B1、G-B8，provider-settings.md Q1–Q7，旅程 D05–D10、D12，以及 #455（第 7 支视频与群外读者两条用例） | 见各项 |

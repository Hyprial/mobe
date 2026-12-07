# 2026-12-06 已确认的界面决定

本文记录 2026-12-06 Allen 与 Claude 在原型上逐项讨论后确认的决定，供设计师出下一版、研发实现时对照。
每条写明决定、依据和仍待定的部分；仍待定的部分同时登记在 [gaps.md](gaps.md)。

原型（可点击）：https://claude.ai/artifact/FCLUME1BnBshxy4cwuaAgc#play-Main ，即「原型」页的 Main 画板。
手机上打开时选「填满」模式，看到的是手机布局。原型里的用户名叫 Alice，数据都是演示数据。

## D1. recap 属于 conversation，发布者是人

- recap 是一段 conversation 的小结，归属这个 conversation，不属于某个 agent。群聊的小结包含多方结论，不能挂在单个 agent 名下。
- 动态（feed）的发布者是人：可以由人手动发布，也可以由人授权 agent 调用接口发布。
- 授权关系是 agent 自身的信息，动态上不显示授权人。
- 可见范围：动态在整个组织内可见。底层依据是对应的 OrgFS 能否被看到。
- 术语：对话的规范名是 conversation。session 指 agent 进程的运行会话，不是聊天（见 GLOSSARY）。

仍待定：recap 何时生成、由谁生成（agent 结构化输出还是 biz 层服务）。原型里「每两轮出现一张」只是演示规则。见 G-A1。

## D2. 动态卡片像一条 tweet

- 署名写成「谁 在 哪」：
  - 群聊：「小周 在 设计评审群 · 25 分钟前」；
  - 单聊：只显示发布者，例如「Code · 25 分钟前」，不写「和谁」。
- 头像用发布者的。点群名或时间戳回到原对话。
- 没有标题，正文就是 recap 本身。
- 标签接在正文末尾，像 hashtag。一条动态可以有多个标签，点任一标签筛选。
- 筛选只有两种：按标签（任务），按对话（从对象面板进入）。去掉按 Agent 分的筛选栏。两种筛选共用一个「退出筛选」。

## D3. 对话里的 recap 卡片要低调

- recap 出现在对话流里，比对话正文更淡：浅灰底，没有描边，13px 灰字。
- 卡片没有标题。第一行是灰色小字「Recap」，下面是正文。
- 「分享到动态」在卡片内右下角，是浅色小字按钮，不常驻在对话框顶部。分享后变成「已分享 · 查看动态」，不会重复发布。
- 分享前可以自己加标签：点「＋ 标签」输入，回车添加，可加多个。分享后标签固定。

## D4. 每个人都用 mobé 头像

- 人、Agent、群组没有照片时都用 mobé，Code Face 删除。
- 配色在创建时从 8 种里随机分配，之后一直沿用，只有本人可以改。材质和深浅跟看的人的主题走。
- Agent 在形体外右下角加一个小角标，mobé 本身不改。
- 有照片时照片优先，姓名首字母是最后的兜底。
- logo（mobe 标志）不能当头像，左上角 mobe 卡片也改用 mobe 的 mobé。
- 设计系统的改动：Hyprial/mobe-design-system#5。

## D5. 对象面板去掉「组织」页签

- Agent 和群聊的对象面板只留「资料库」和「设置」两个页签，群聊叫「成员」。
- 组织信息放在名字下面，和侧栏 mobe 卡片同一个位置：
  - Agent 显示「Hyprial · 产品部」，点它进入管理组织；
  - 群聊显示它所在的 OrgFS 空间；
  - 没有组织时显示「加入或创建组织」。
- 名字下方有「编辑」按钮，打开整个 cell 的编辑页。真人没有这个按钮，因为 dev 里 user 目前只有 `identity.users.add/list`，不能编辑。
- 删除「关系与路由」。dev 里原「关系」页签已改为「所属组织」，link 放在概览，workflow 没有页面；路由属于组织配置和平台接入（`adapter.routes.*`），不属于 Agent 设置。

## D6. 创建和编辑 Agent 按 cell 设计组织字段

创建页和编辑页用同一套字段：

| 分组 | 字段 | 依据 |
| --- | --- | --- |
| 身份 | 名字（必填）、职责、头像配色（创建时随机，可改） | D4 |
| 运行（harness 成员） | harness：Claude Code / Codex / Pi；模型：「服务商默认」或网关里的模型；工作目录：留空由 daemon 自动创建 | GLOSSARY「agent」「Agent harness」「agent working directory」 |
| 平台接入（adapter 成员） | 飞书 / GitHub / Slack。已被其他 Agent 绑定的平台显示「已绑定给 X」，不能再选 | GLOSSARY「platform binding」：同一 adapter 被两个 Agent 声明时 fail-closed |
| 组织 | 所属组织（可选不加入）；加入后选子组织 | D7 |
| 创建后 | 立即启动（默认开） | dev：创建只写记录，再显式启动 |

- 编辑保存时校验 cell 版本（`agent.cell.update` 带 `expectedRevision`）。如果别人刚改过，提示刷新后再改。
- 群聊的编辑页：名称、头像配色、成员、所在空间。

仍待定（G-B1）：

1. **凭据**：表单里没有凭据，按 Magpie 方向所有 Agent 共用网关账号。dev 的线上创建目前还要求选 Key 或 Auth，两边要对齐。
2. **组织**：dev 的线上创建故意不选组织，原型按 cell 设计放进来了，标为可选。

## D7. 「部门」改称「子组织」

GLOSSARY 中 department 已由子 org 取代（J24）。原型里管理组织的分段、对象面板和编辑页统一改称「子组织」。
产品部、研发部、设计部是示例子组织的名字，保留不变。

## D8. 界面配色改用 Radix olive + mauve（2026-12-07）

- 白底；侧栏、凹陷面用 Radix olive 2–4；正文用 mauve 12，次要文字 mauve 11；深色模式直接用 Radix 的深色色阶。
- 语义色：成功 grass 11，危险 red 9/11，警告 amber，强调块 lime 9；原紫蓝改 indigo。
- 主题三档：浅色、深色、跟随系统。入口在侧栏工具条（切换按钮）和「用户设置 → 外观」。
- 设计系统**替换**原色板，令牌名不变、只换值，不保留两套：Hyprial/mobe-design-system#6（基于 #5）。
  颜色不再与公司设计系统共享，`shared-foundations.json` 两侧忽略 `color/*`：Hyprial/design-system#30。
- GUI 实现时直接用新的 `tokens.css`，不另写颜色。

## D9. 编辑 Agent 与管理组织：按 cell 编辑（2026-12-07）

依据 dev 588784f5 的 `agent.cell.get` / `agent.cell.update`：cell 文档是 `members[{ref, role}]` 加参数
`cell.members.<ref>`（harness 成员的 `kind`、`model`；adapter 成员的 `adapter`）、`cell.entry`、`cell.connections[{from, on, to, route}]`，
更新带 `expectedRevision`。

- 原「运行（harness 成员）」一节改为**成员**列表：每个成员一行（名字、harness / 平台接入标签、harness 与模型或接入与路由、运行状态）。
  可加 harness 成员、加平台接入；点开一个成员改 harness、模型、接入、默认路由，或移除（至少保留一个 harness 成员）。
- 多于一个 harness 成员时出现**入口成员**（发给这个 Agent 的消息先到谁）。
- **消息流向**列出 connections：「推送给你」（`on: user`，到平台接入成员，带路由）、「完成后交给」「需要帮助时问」（成员之间转交）。
  标签 `done`、`ask` 是原型示意，dev 只规定了保留标签 `user`，其余标签由文档自定。
- 平台接入只能绑给一个 Agent：已被别的 Agent 占用的接入显示「已绑定给 X」，不可选。
- 工作目录不在 cell 里（`agent.list.cwd`），放在「本机运行」。
- 保存分两步：**检查并发布**先列出将写入 cell 的改动（成员增减、字段变化、连接增减、名字等），确认后带 `expectedRevision` 写入，版本加一；
  版本冲突时提示刷新，草稿保留。另有「放弃改动」。
- **管理组织**复用同一个编辑页：组织名称、成员名册（所有者 / 成员、设备）、子组织（各是一个 org cell，用 `org.parent` 指向本组织，可改负责人、新建、删除），
  同样先检查再发布。侧栏组织菜单的「管理组织」直接打开它；组织页的「成员」「子组织」分段有「编辑组织」入口。

仍待定：

1. 连接的标签词表（除 `user` 外）由谁定、界面上怎么命名。
2. 组织名册与子组织在后端是 `org.*` 参数还是独立方法；dev 目前没有 `org.cell.update` 这样的带版本写入，见 gaps.md G-B8。

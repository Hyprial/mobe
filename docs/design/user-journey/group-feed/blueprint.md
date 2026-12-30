# 群聊与动态：服务蓝图

当前状态：部分实现（#833，未实现部分见[发布期间的更正规则](../../../reference/decisions.md#d-feed-notice-057)及下文的缺口）

> **状态**　草稿，待负责人与瑞华核对（#1569），编号前缀 GF，与[产品旅程](journey.md)逐步对应。规则与场景取自 [群聊与动态 · 事件与验收清单 v1.4](../README.md) 和 [group-feed.yaml](../group-feed.yaml)，按 #1636 采用 #746 的小结设计。发布期间如何更正、下架和保留原文按[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)执行，实施见 #3319。

## 与 2026-12-13 小结设计的出入

清单 v1.4（12 月 7–8 日交接）早于[对话中的小结块与动态视图](../../conversation-recap-blocks-2026-12-13.md)（#746，已确认设计）。2026-12-21 的裁定见 #1636 和 [d-recap-blocks](../../../reference/decisions.md#d-recap-blocks)。下表已纳入 #3139 关于已发布内容的新要求。

| 主题 | 旧清单 v1.4 | 现行规则（#746、#3139） | 涉及 | 编号 |
| --- | --- | --- | --- | --- |
| 谁生成小结 | 成员点「总结新消息」（GF-D11） | 每个 Agent 在本对话只有一块自动小结。未发布时会话插件在有新发言的成功回合后更新，发布期间暂停。没有「总结新消息」按钮，`conversations.recap.request/status` 已删除 | GF-2 | GF-G1 |
| 谁能改小结、加标签 | Alice 给 Research 的卡加标签（H03） | 仅未发布时可请作者修改正文和标签（`conversations.block.edit`），对话 owner 也不能代改。已发布时只能评论更正 | GF-3 | GF-G2 |
| 结论改变 | 旧卡置灰并标「已更新」；已发布正文不能改；新帖接续旧帖（GF-D04） | 原裁定允许修改同一块。[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)改为发布期间在评论更正，保留原卡 | GF-3、GF-14 | GF-G3 |
| 撤下 | 待决定（GF-Q05、GF-Q06） | 提供下架：`feed.blocks.publish` 带 `published:false`。作者、发布者或对话 owner 仍是成员时可以下架，原块保留在对话中 | GF-15 | GF-G4 |
| 助手发布 | 待决定（GF-Q12） | 对话设发布白名单（`conversations.members.publish.set`），初始只有对话 owner。名单内的人可发布他人的小结，名单内的 Agent 只能发布自己的小结 | GF-4 | GF-G5 |
| 谁能看动态 | 组织内可见；不在来源群也能读帖（B12、N01） | 只有源对话的读者能看到，发布不扩大读权 | GF-4、GF-6、GF-9、GF-11 | GF-G6 |

## 用词

| 产品旅程 | GUI 与 CLI 帮助 | 代码与契约 |
| --- | --- | --- |
| 群 | 群聊 | group conversation，`g.<id>` |
| 小结、小结卡 | 小结 | `recap` 块，`blockId` |
| 动态、帖子 | 动态 | 已发布的 `recap` 块，`feed.blocks.*` |
| 新进展（小点） | 新进展 | `feed.blocks.status.hasUnreadPosts` |
| 与我有关（数字） | 与我有关 | `feed.blocks.related.list`、`feed.blocks.status.relatedUnread` |
| 铃铛 | 通知 | `notifications.*` |
| 帖子链接 | 分享链接 | `mobe://feed/<conversationId>/<blockId>`，`feed.blocks.ref.resolve` |
| 在动态下评论 | 续写 | `conversations.post` 带 `feedBlockId` |
| 回复某个人 | 定向回复 | `conversations.post` 带 `replyTo` |

## 初态

| 编号 | 初态 |
| --- | --- |
| S0 | Alice、小周、Research、Code 都在设计评审群，群里没有小结，动态里没有这个群的帖子；Alice 与小周的铃铛各有 2 条系统未读 |
| S1 | 群里有 Research 的一张未发布小结（R），另有 Code 的一张同标签小结 |
| S2 | R 已发布为帖子 P，帖子下已有小周的回复 |
| S3 | P 已有回复、点赞和收藏。Alice 在评论补充新结论。R 和 P 仍保留原文 |

## mobe 的执行方式

本旅程以阅读为主，多数步骤以 GUI 为先，理由写在[产品旅程](journey.md)每一步的「方式」中。mobe 优先的步骤是 GF-8（按描述找帖子）和 GF-15（撤下）。GF-4 也可以告诉 mobe。mobe 按公开 skill [`skills/mobe/`](../../../../skills/mobe/SKILL.md) 调用 `mobe` 命令，并以登录用户的身份执行。有风险的操作在对话里先问，未经同意不执行，也不加 `--yes`（[d-confirm-request](../../../reference/decisions.md#d-confirm-request)）。本旅程中需要确认的有：发布（会出现在大家的动态里）、下架、以用户名义在群里发话、对外发送链接。

契约中 `feed.blocks.publish` 的 `x-mobe-confirmation` 为 `none`，所以确认只发生在 mobe 一侧。GUI 中点「分享到动态」本身就是明确的操作。

**今天 mobe 做不到动态相关的事。** 顶层 `uv run mobe --help` 没有 `feed` 或 `notifications` 命令，`skills/mobe/references/messages.md` 也没有小结或动态一节。下文提出的命令只是缺口建议，不是现有命令。

## 逐步对照

每节标题后注明清单中的旧场景编号。完整对照见[旧编号对照](#旧编号对照)。daemon 方法和错误码都已在 `contract/daemon-request/openapi.json` 中逐一核对：方法按 `operationId`，错误码都在该方法默认错误响应的枚举中。各步只列与本步相关的错误码，省略通用的会话与身份错误。括号里的原因只在契约例子写明时给出。GUI 一行写清单描述的入口。写了源码路径的入口已核对，其余入口与现行 GUI 是否一致未逐项核对，记为 UNKNOWN。

### GF-1 在群里请助手回答（旧 H01、B10、B11）
- mobe：不适用（GUI 为先）。mobe 代发时用 skill `skills/mobe/references/messages.md`「Groups and mentions」，命令 `mobe message send --from <USER_URI> --conversation <g.…> --mention <名字> --summary '…' --json '…'`
- 确认：mobe 代发时复述群、提及的成员和正文；GUI 中自己发送不需要确认
- daemon：`conversations.get`（成员与候选），`conversations.post`（`mentions`、`replyTo`、`idempotencyKey`），`conversations.history`
- 错误：`CONVERSATION_NOT_FOUND`、`CONVERSATION_NOT_MEMBER`、`BLOCK_NOT_FOUND`、`INVALID_ARGUMENT`
- GUI：群对话、@ 候选、引用回复；助手进群见 [AC-8](../agent-config/blueprint.md#ac-8-让-mobe-把助手拉进群旧-d1)（B11 的 Writer 组织归属与加群同属 AC-8）
- CLI：`mobe message group show <g.…>`（成员），`mobe message send --conversation <g.…> --mention <名字> [--reply-to <消息>] --summary … "…"`
- 手机：同一套 GUI 页面经已配对的电脑使用（[d-phone-needs-computer](../../../reference/decisions.md#d-phone-needs-computer)）。`gui/src/app/backend/mobile-shell.tsx` 文件头写明可以渲染对话、历史、发送和状态；群内 @ 未实测，记为 UNKNOWN
- 缺口：GF-G8（CLI 群发走 `message.send`，GUI 走 `conversations.post`）

### GF-2 得到一张小结（旧 H02、B01、H12）
- mobe：不适用
- 确认：无
- daemon：没有请求小结的方法（`conversations.recap.request/status` 已按 #746 §5 删除）。小结由会话插件（`src/mobe/core/app/session_plugins/impl/recap/`）在有新可见发言的成功回合后，以 Agent 身份写入，仅在未发布时更新同一块。发布期间暂停。读取走 `conversations.history`
- 错误：不适用（没有请求方法）
- GUI：`RecapCard`（`gui/src/features/chat/impl/message/RecapCard.tsx`）显示小结块、标签、未发布时的作者编辑表单和发布开关。没有「总结新消息」按钮，符合裁定。`chat-view-model.ts` 第 16 行文件头说「summarize 只在会话同时提供 status 与 request 时绘制」，但契约中已没有这两个方法
- CLI：无。小结可以从 `mobe message history --conversation <g.…>` 中读到，能否区分小结块记为 UNKNOWN
- 手机：UNKNOWN
- 缺口：无（GF-G1 已定）。H12 只是演示约定：真实环境不得用本地定时器伪造助手答复

### GF-3 发布前改小结（旧 H03、X05、X06、X16、X17、X19、F13）
- mobe：不适用（GUI 为先）。若请 mobe 引用小结向助手提建议，用 GF-1 的命令，`--reply-to <小结的 blockId>`；`message.send` 是否接受小结块作为 `replyTo` 记为 UNKNOWN
- 确认：mobe 代发时复述
- daemon：`conversations.block.edit`（只限作者），`conversations.post`（`replyTo` 指向小结）
- 错误：`conversations.block.edit` 返回 `CALLER_NOT_AUTHORIZED`（契约例子：owner 尝试编辑他人的块）、`BLOCK_NOT_FOUND`、`INVALID_ARGUMENT`
- GUI：`RecapCard` 的作者编辑表单（正文与标签），只对作者显示
- CLI：无编辑命令
- 手机：UNKNOWN
- 缺口：GF-G11（CLI 编辑小结）。未发布时只有作者能改同一块。发布后按 GF-14 更正。F13 的并发请求按 GF-Q08 待决定

### GF-4 把小结发到动态（旧 H04、H05、B02、B06、F01、F05）
- mobe：没有命令（GF-G7）。建议 `mobe feed publish <g.…> <blockId>`，mobe 先确认
- 确认：mobe 执行时说明「发到动态后，能读这个群的人都会看到」。GUI 直接发布和引用发布都在同页展示发布人、目标群、可见范围、正文和标签，引用消息单列。确认一次，提交时检查同一内容版本。
- daemon：`feed.blocks.publish` 负责发布，`conversations.members.publish.set` 管理发布名单。按[本版设计](../../feed-and-notifications-2026-12-29.md)核对原操作和当前状态，丢回执后不盲发，内容版本变化后重新确认。
- 错误：`BLOCK_NOT_PUBLISHABLE`（普通消息不能发布）、`BLOCK_NOT_FOUND`、`CALLER_NOT_AUTHORIZED`、`CONVERSATION_NOT_MEMBER`、`INVALID_ARGUMENT`
- GUI：`RecapCard` 的发布开关、成功提示与「查看动态」；群成员面板的发布白名单开关（`gui/src/features/chat/impl/panel/use-group-panel.ts`）
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G7、GF-G12（CLI 白名单）。发布资格与可见范围已定（GF-G5、GF-G6）。F05 的 `feed.blocks.get` 只能核对当前可见状态。须另查本人原发布操作的结果。下架和同块重发都不能证明上次提交的结果。缺原操作证据时保留待核实和原稿，不自动重放。重新发布须再次确认。

### GF-5 打开刚发的动态（旧 H08）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`feed.blocks.get`
- 错误：`BLOCK_NOT_FOUND`、`CONVERSATION_NOT_MEMBER`
- GUI：动态页（`gui/src/features/feed/`）
- CLI：无（GF-G7）
- 手机：UNKNOWN
- 缺口：GF-G14（mobe 完成后不能让 GUI 打开指定帖子，同 AC-G14）

### GF-6 发现新进展（旧 H06、H07、H09、N01、N02、N04、N06、N12）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`feed.blocks.status`（`hasUnreadPosts`、`relatedUnread`），`feed.blocks.list`，`feed.blocks.read`（读到正文后逐帖标记），`notifications.status`、`notifications.list`、`notifications.seen`（铃铛；按 daemon 方法注册表均已实现）
- 错误：`ORG_SPACE_NOT_JOINED`（按组织筛选时）、`INVALID_ARGUMENT`
- GUI：动态入口的小点或数字、作者名旁的小点、铃铛（`gui/src/features/notifications/`）
- CLI：无
- 手机：UNKNOWN。推送见[通知](../notifications/journey.md)
- 缺口：GF-G7、GF-G10（铃铛没有 CLI）

### GF-7 点赞和收藏（旧 B05、N09）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`feed.blocks.like.set`、`feed.blocks.save.set`；赞的聚合出现在 `feed.blocks.related.list`
- 错误：`BLOCK_NOT_FOUND`、`INVALID_ARGUMENT`
- GUI 在底部并列展示评论、分享和点赞，收藏与取消收藏放在三点菜单里。
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G7

### GF-8 找回一篇帖子（旧 B03、B04、B09）
- mobe：没有命令（GF-G7）。建议 `mobe feed list [--list all|liked|saved] [--tag <标签>] [--conversation <g.…>] --json`，由 mobe 按内容筛选后再让 GUI 打开（GF-G14）
- 确认：无（只读）
- daemon：`feed.blocks.list`（`list` 取 `all`、`liked`、`saved`，以及 `tag`、`conversationId`、`org`）
- 错误：`ORG_SPACE_NOT_JOINED`、`CONVERSATION_NOT_MEMBER`、`INVALID_ARGUMENT`
- GUI 从「我的」进入「我赞过的」和「我的收藏」。标签或群筛选另走原有筛选入口。
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G7、GF-G14

### GF-9 在动态下评论（旧 H10、X01、B07、B12、F02、F03、F04、F06）
- mobe：不适用（GUI 为先）。CLI 不能带 `feedBlockId`（GF-G8）
- 确认：无
- daemon：`conversations.post`（`feedBlockId`、`idempotencyKey`），`feed.blocks.replies.list`
- 错误：`CONVERSATION_NOT_MEMBER`、`BLOCK_NOT_FOUND`、`SUMMARY_REQUIRED`、`INVALID_ARGUMENT`
- GUI：帖子评论框，省略重复的引用块
- CLI：只能 `mobe message send --conversation <g.…> --reply-to <blockId> …`，与 GUI 的 `feedBlockId` 不等价
- 手机：UNKNOWN
- 缺口：GF-G8、GF-G17（结果未知的核查）。不能读源对话的人看不到帖子（GF-G6 已定），旧场景 B12 不再成立。F02–F04、F06 按 GF-Q07、GF-Q08 待决定

### GF-10 回复某个人（旧 X02）
- 同 GF-9，另带 `replyTo` 指向所选消息；CLI 为 `--reply-to <消息>`
- 缺口：GF-G8

### GF-11 回到原群（旧 H11、X03、X04、F11）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`feed.blocks.ref.resolve`，`conversations.history`
- 错误：`FEED_REF_INVALID`、`CONVERSATION_NOT_MEMBER`、`BLOCK_NOT_FOUND`
- GUI 从右上角定位图标回群。直接发布和引用发布都按原群编号与动态块编号定位聊天卡，闪两次。点评论中的引用才定位所引消息。
- CLI：`mobe message history --conversation <g.…>`（不能定位到块）
- 手机：UNKNOWN
- 缺口：引用目标被删除或不可用时的显示按 GF-Q09 待决定

### GF-12 看与我有关（旧 N03、N05、N07、N08、N10、N11）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：`feed.blocks.related.list`，`feed.blocks.status`，`conversations.read.mark`、`conversations.unread.list`（跨入口共用已读）
- 错误：`MESSAGE_NOT_IN_CONVERSATION`（`read.mark`），`ORG_SPACE_NOT_JOINED`，`INVALID_ARGUMENT`
- GUI：动态页的「与我有关」
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G7、GF-G9（CLI 读未读与标已读）。N07 按 GF-Q05、GF-Q09 待决定

### GF-13 把帖子发给同事（旧 B08）
- mobe：不适用（GUI 为先）。今天 mobe 不能取得帖子链接
- 确认：若由 mobe 代发到外部平台，先确认（对外发送）
- daemon：无，本机复制链接；对方打开时走 `feed.blocks.ref.resolve`
- 错误：`FEED_REF_INVALID`、`CONVERSATION_NOT_MEMBER`
- GUI：帖子底部第 2 个按钮「分享」，复制失败时弹窗手动复制
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G13

<a id="gf-14-结论变了小结原地更新旧-x07x08x18"></a>
### GF-14 结论变了，在评论中更正（旧 X07、X08、X18）

- 按[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)执行。用户在原帖下补充更正，沿用 GF-9 的评论和引用流程。保留原帖内容、编号和已有讨论。
- 由 daemon 在提交时检查发布状态。作者、Agent 和会话插件均不能改写已发布内容。下架前确认影响，取消不写入。
- 失去发言权时拒绝评论，失去读权时收起原文。手机另验。

### GF-15 撤下一篇动态（旧 X09、X10、X11、X12、X13、X14、X15、F07）
- mobe：没有命令（GF-G7）。建议 `mobe feed unpublish <g.…> <blockId>`，执行前列出影响
- 确认：说明下架后列表隐藏、聊天原文和引用仍可见。用户确认后执行，取消不写入。计数预览见 GF-G15
- daemon：`feed.blocks.publish`（`published:false`）
- 错误：`CALLER_NOT_AUTHORIZED`（不是作者、发布者或对话 owner）、`BLOCK_NOT_FOUND`
- GUI：`RecapCard` 的发布开关（`canUnpublish`）
- CLI：无
- 手机：UNKNOWN
- 缺口：GF-G7、GF-G15（下架前没有影响预览）。规则已定（GF-Q05、GF-Q06）；撤下时正在写的评论按 GF-Q08 待决定

### GF-16 断线、草稿与权限变化后继续（旧 F08、F09、F10、F12）
- mobe：不适用（GUI 为先）
- 确认：无
- daemon：草稿不经 daemon，只存本机；核查结果用 `conversations.history`、`feed.blocks.get`；跨设备找回已发布的小结用 `feed.blocks.recover`（[d-feed-device-recovery](../../../reference/decisions.md#d-feed-device-recovery)）
- 错误：`CONVERSATION_NOT_MEMBER`、`CALLER_NOT_AUTHORIZED`、`DAEMON_UNAVAILABLE`
- GUI：输入框草稿；[d-chat-tab-draft](../../../reference/decisions.md#d-chat-tab-draft) 已定：只在同一标签页刷新后恢复，不跨设备、不重放发送
- CLI：不适用
- 手机：UNKNOWN
- 缺口：GF-G17。草稿与自动补发按 GF-Q10 待决定；d-chat-tab-draft 已覆盖其中的「同设备刷新」和「不自动补发」两项

## 规则表

规则正文照录清单 v1.4；被取代或按 #746 定下的规则另写现行规则。清单的依据：12 月 7 日交接决定，陈瑞华于 2026-12-08 确认 D01–D04、帖子分享和个人点赞收藏筛选；本目录原是 PR #272 的旅程交接入口。GF-D 编号与 `notifications/journey.md` 中已有的引用一致。待决定项改用 `GF-Q` 前缀，括号内是旧编号。每条规则的「步骤」由 [group-feed.yaml](../group-feed.yaml) 各场景的 `decisions` 字段经[旧编号对照](#旧编号对照)换算得到。

### 已确认与已被取代

<a id="gf-d01"></a>
**GF-D01（旧 D01）系统通知、新进展和与我有关的互动分别去哪里？**　已确认。铃铛只收系统通知，例如组织成员加入、设备状态或授权变化。新动态（含另行发布的后续小结）归入动态“新进展”。回复我的动态、回复我的留言或 @我，进入“与我有关”并按未读互动计数。同一事件对同一接收人只计一次。点赞按帖子合并展示，不增加互动数字；与本人无关的讨论只更新帖子回复数。自己的操作不提醒自己。影响：分别核对铃铛、动态和来源群。步骤：GF-3、GF-4、GF-6、GF-7、GF-9、GF-10、GF-12、GF-15、GF-16。

<a id="gf-d02"></a>
**GF-D02（旧 D02）动态入口显示数字还是小点，何时消除？**　已确认。动态入口一次只显示一个提示：有未读回复或 @ 时显示数字；否则有未读新进展时显示小点；二者皆无则不显示。未读新进展在对应帖的作者名旁显示同色小点，读到该帖正文后清除。仅进入动态首页不会清空互动。在“与我有关”定位并读到具体回复，或在群里读到同一条消息，都只消除该消息对应的未读；保留其他互动、群消息和未读帖子。步骤：GF-3、GF-4、GF-6、GF-7、GF-9、GF-10、GF-11、GF-12、GF-15、GF-16。

<a id="gf-d03"></a>
**GF-D03（旧 D03）在动态里续写或回复某个人，群聊里引用什么？**　已确认。普通评论关联这篇动态的来源小结。帖子正文已经可见，普通评论输入区和已发送评论省去重复的引用块。回到群聊，同一条消息显示对小结的引用。定向回复保留所选消息的作者和原话。步骤：GF-9、GF-10、GF-11、GF-12、GF-14、GF-15、GF-16。

<a id="gf-d04"></a>
**GF-D04（旧 D04）发布前怎样修改小结？发布后结论改变怎么办？**　已被取代（负责人 2026-12-21，#1636）。旧规则：发布前，成员可引用小结提出修改建议。助手成功给出新卡后，同一小结此前的未分享卡置灰，标“已更新”，不设“查看新版”。同一小结只有最新卡可分享。已发布的正文不可编辑。成员可直接在动态下评论，群中同一条消息引用原小结。结论改变时，助手给出新的可分享卡；成员手动发布后，新动态接续原动态。旧回复、旧链接和收藏继续指向原帖。步骤：GF-3、GF-4、GF-6、GF-11、GF-14、GF-16。**现行规则**　按[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)，未发布时只有作者能改小结。发布后用评论更正，保留同一块和原讨论。

<a id="gf-d11"></a>
**GF-D11（旧 D11）小结何时生成，谁发起？**　已被取代（负责人 2026-12-21，#1636）。旧规则：在有可用助手的会话里，上次小结之后积累了可总结的新内容，成员便可点击“总结新消息”。助手随后在原会话发出一张新卡。设计评审群由 Research 总结，成员从卡片手动发布。原型取值：至少 2 条含实际内容的新消息，寒暄、纯确认、系统提示和小结卡不计入。步骤：GF-2。**现行规则（[d-recap-blocks](../../../reference/decisions.md#d-recap-blocks)）**：每个 Agent 在每个对话中只有一块自动小结，未发布时由会话插件在有新发言的成功回合后更新。发布期间暂停，没有手动触发。

### 已按 #746 定下（2026-12-21）

<a id="gf-q05"></a>
**GF-Q05（旧 D05）首版是否提供取消发布？若提供，旧链接、收藏、回复和原群记录怎样处理？**　已定 2026-12-21：按 [d-recap-blocks](../../../reference/decisions.md#d-recap-blocks) 提供下架。下架把 `published` 设为假，动态立即隐藏，对话中的原块、群消息和回复都保留。按[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)，旧动态链接和收藏都不能再打开已下架的内容。原对话仍按当前读权访问。原建议：发布写入前取消，保留已经保存的小结且不创建动态。撤销已发布动态前确认影响范围，可放弃。撤销只关闭动态展示和该动态的新续写。来源小结和原群消息不删除。旧链接与收藏显示撤销占位，不再展示正文或历史版本。收藏关系保留到成员自行取消。既有回复按来源对话权限保留。备选：首版暂不提供撤回入口；或仅下架，旧链接与收藏仍可查看原正文。步骤：GF-4、GF-11、GF-12、GF-15、GF-16。

<a id="gf-q06"></a>
**GF-Q06（旧 D06）谁可以撤销动态，撤销后重新发布沿用哪个身份？**　已定 2026-12-21：按 [d-recap-blocks](../../../reference/decisions.md#d-recap-blocks)，作者、发布者或对话 owner 仍是成员时可以下架；收回发布资格不会自动下架。重新发布仍是同一块，原有回复、赞和收藏都在。原建议：发布者本人可撤销，Agent 需要明确的代撤销授权，群成员或组织管理身份不自动获得该权限；同一来源小结重新发布生成新动态，旧回复及收藏不迁移。备选：允许组织管理员代撤销并记录操作者；重新发布恢复旧动态及原有回复和收藏。步骤：GF-4、GF-15。

<a id="gf-q12"></a>
**GF-Q12（旧 D12）人授权助手代发时，授权绑定到谁、哪张小结和哪个组织？**　已定 2026-12-21：按 [d-recap-blocks](../../../reference/decisions.md#d-recap-blocks)，不做逐张授权，改用对话的发布白名单，由对话 owner 勾选；名单内的人可发布他人的小结，名单内的 Agent 只能以自己的身份发布自己的小结。原建议：授权绑定发布人、组织和指定小结；有效时以授权人的身份发布，撤销或过期后停止代发并提示重新授权。备选：首版只开放本人手动发布。步骤：GF-4。

### 待决定

<a id="gf-q07"></a>
**GF-Q07（旧 D07）重复提交、确认失败与结果未知分别怎样处理？**　动态发布按[本版设计](../../feed-and-notifications-2026-12-29.md)核对原操作、内容版本和当前发布状态。同一发布操作的重试只返回原结果。其余通用写入待决定。原建议：每次明确提交有独立的提交编号，连点、补查和重试沿用同一编号；确认失败保留文字并开放重试；结果未知只核查同次提交，确认未写入后再开放重试；另起的相同文字不按正文去重；同一编号携带不同正文或目标时提示冲突。备选：结果未知时停止写入，只允许刷新核实；写入方没有幂等或核查能力时不自动重发。步骤：GF-3、GF-4、GF-9、GF-15、GF-16。契约中 `conversations.post` 已带 `idempotencyKey`，见 GF-G17。

<a id="gf-q08"></a>
**GF-Q08（旧 D08）并发续写、同时请求修订及撤回与发送怎样处理？**　待决定。建议：独立续写分别追加；两人请求修订同一张小结时保留两条建议，按最新可分享卡核对生成结果；发送与撤回按写入方确认的先后裁定。备选：并发的修订建议先并入一轮整理，或先提示成员选择要处理的建议。步骤：GF-3、GF-9、GF-15、GF-16。#746 改为按 CRDT 规则收敛。

<a id="gf-q09"></a>
**GF-Q09（旧 D09）失去读写权限或来源对象不可用时，哪些内容与动作仍可保留？**　待决定。建议：提交时重新检查目标和写权限；只失去写权限时保留可读正文；失去读权限时停止显示受限正文与系统引用，保留本人未发送文字并禁止提交；区分无权限、读取失败和对象已移除，保留返回路径；权限恢复后仍由成员明确提交。备选：权限变化后锁住整个目标，草稿只存本机；来源不可用时只返回列表。步骤：GF-3、GF-9、GF-11、GF-12、GF-15、GF-16。

<a id="gf-q10"></a>
**GF-Q10（旧 D10）草稿保存到哪里，多设备及离线恢复后能否自动提交？**　待决定。建议：首版草稿按账号、原目标和设备分别保存，同设备离开或刷新后可找回，保存失败明确提示，不承诺跨端同步；恢复连接后先核查待确认提交、最新权限与撤回状态，未提交内容由成员明确发送。备选：跨端同步草稿并保留冲突副本；在确认未提交、仍有权限且具备 GF-Q07 的幂等保证后才允许自动补发。步骤：GF-4、GF-9、GF-16。部分已由 [d-chat-tab-draft](../../../reference/decisions.md#d-chat-tab-draft) 覆盖。

## 缺口

| 编号 | 缺口 | 建议 |
| --- | --- | --- |
| GF-G1 | GF-D11 的「总结新消息」与 #746 的自动小结冲突 | 已定 2026-12-21：按 [d-recap-blocks](../../../reference/decisions.md#d-recap-blocks)，GF-D11 已被取代，GF-2 已改写；无需恢复手动触发 |
| GF-G2 | H03 中成员给助手的小结加标签；#746 只允许作者编辑 | 已定 2026-12-21：仅在未发布时由作者修改，GF-3 已改写，旧场景 H03 不再成立 |
| GF-G3 | GF-D04 的新卡置灰和接续动态，与 #746 的原地编辑、两处同步冲突（涉及 X05–X08、X16–X19、F13、N02） | 2026-12-21 的裁定被[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)部分取代。原裁定为原地编辑、两处同步，GF-D04 已被取代，GF-3、GF-6、GF-14 已改写 |
| GF-G4 | 下架后，旧链接和收藏打开时显示什么，#746 没有写明 | 按[0.5.7 发布规则](../../../reference/decisions.md#d-feed-notice-057)，旧动态链接与收藏不展示已下架的帖子。聊天原文、引用和回复另验源对话读权 |
| GF-G5 | GF-Q12 的代发授权，与 #746 的发布白名单冲突 | 已定 2026-12-21：用发布白名单，Agent 只能发布自己的小结 |
| GF-G6 | 清单写组织内可见，B12 中不在群的人也能读帖；#746 只让源对话的读者看到 | 已定 2026-12-21：只有源对话的读者能看到，GF-4、GF-6、GF-9、GF-11 已改写，旧场景 B12 不再成立 |
| GF-G7 | 动态没有 CLI，也没有 skill 章节（`feed.blocks.*` 共 11 个方法） | `mobe feed list\|show\|publish\|unpublish\|like\|save\|related\|status`，同步 `skills/mobe/` |
| GF-G8 | GUI 群发与评论走 `conversations.post`（`feedBlockId`、`idempotencyKey`），CLI `message send` 走 `message.send`，没有 `--feed-block` | CLI 增加 `--feed-block`，并说明两条路径的结果与错误码一致 |
| GF-G9 | 没有读未读与标已读的 CLI（`conversations.unread.list`、`conversations.read.mark`） | `mobe message unread`、`mobe message mark-read` |
| GF-G10 | 铃铛没有 CLI。GLOSSARY「通知」一行仍写「目前只声明」，但按 daemon 方法注册表，`notifications.*` 已实现 | 增加 `mobe notifications list\|seen`，并更新 GLOSSARY |
| GF-G11 | 编辑小结正文与标签没有 CLI（`conversations.block.edit`） | `mobe message edit <g.…> <blockId>` |
| GF-G12 | 发布白名单没有 CLI（`conversations.members.publish.set`） | `mobe message group members publish <g.…> <成员> on\|off` |
| GF-G13 | mobe 拿不到帖子链接，也不能代为发到外部平台 | GF-G7 的 `show` 返回 `ref`；外发由 mobe 先确认 |
| GF-G14 | mobe 完成操作后，不能让 GUI 打开指定帖子 | 与 AC-G14 合并实现 |
| GF-G15 | 下架前没有影响预览（回复数、收藏数） | daemon 提供预览，GUI 与 mobe 共用 |
| GF-G16 | 动态页在手机上能否使用未实测 | 按[手机配对](../mobile-pairing/journey.md)完成后实测 |
| GF-G17 | 结果未知时，CLI 没有按同一个 `idempotencyKey` 核查的入口 | CLI 接受 `--idempotency-key`，并提供核查命令 |

## 旧编号对照

清单的 68 个场景全部归入下列步骤。前提、判定与计数以 [group-feed.yaml](../group-feed.yaml) 为准；其中与 #746 或 #3139 冲突的场景（H02、H03、B01、B12、N01、N02、X05–X08、X16–X19、F13）按本文改写后的步骤判定。录制与成片内容不在本文。

| 步骤 | 旧场景 |
| --- | --- |
| GF-1 | H01、B10、B11 |
| GF-2 | H02、B01、H12 |
| GF-3 | H03、X05、X06、X16、X17、X19、F13 |
| GF-4 | H04、H05、B02、B06、F01、F05 |
| GF-5 | H08 |
| GF-6 | H06、H07、H09、N01、N02、N04、N06、N12 |
| GF-7 | B05、N09 |
| GF-8 | B03、B04、B09 |
| GF-9 | H10、X01、B07、B12、F02、F03、F04、F06 |
| GF-10 | X02 |
| GF-11 | H11、X03、X04、F11 |
| GF-12 | N03、N05、N07、N08、N10、N11 |
| GF-13 | B08 |
| GF-14 | X07、X08、X18 |
| GF-15 | X09、X10、X11、X12、X13、X14、X15、F07 |
| GF-16 | F08、F09、F10、F12 |

每次交接都要验证 B08（GF-13）和 B09（GF-8）。

## 验收记录

每一步分别记录 mobe、GUI 和 CLI 的实际操作与结果，核对方法、回执和错误码。旧清单与 #746 或[本版设计](../../feed-and-notifications-2026-12-29.md)冲突时，以本版规则和下表验收。保留旧编号供追溯。

| 旧清单或步骤 | 0.5.7 验收例外 |
| --- | --- |
| X14、GF-Q06 | 采用 GF-Q06。下架后由有权用户重新确认发布原小结时，沿用原群和块编号，原回复、点赞与收藏仍关联原块。X14 中新帖编号和不迁移互动的要求不适用。下架期间，旧链接不能展示该动态。 |
| GF-4、GF-11 | 直接发布和引用发布分别确认范围。两条同文帖子逐个点右上角定位图标，按原群和块编号返回对应卡片，引用来源不能替代卡片。 |
| GF-7、GF-8 | 从三点菜单收藏并在「我的」找回原编号。取消点赞后仍在收藏里，取消收藏不影响另一帖。 |

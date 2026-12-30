# 对话中的小结块与动态视图

当前状态：部分实现（#804、#806、#814、#823、#825，发布时的版本条件、操作核对和发布期间的锁定规则以[0.5.7 发布规则](../reference/decisions.md#d-feed-notice-057)为准）

2026-12-13 · #746 已确认设计 · 实测基线 `b27521e7f97ce5b67895695136d724aa7692b766` · 只改设计

**小结按消息发，动态按对话读。** Research 完成一轮工作，hook 以 Research 的身份更新它在该群的小结。若它在群的发布白名单中，就能把自己的小结发布到动态。发布期间保留原文，结论改变时通过评论更正。下文第 2 至 4 节关于编辑和自动更新的描述只适用于未发布的块。发布与编辑并发时按[本版设计](feed-and-notifications-2026-12-29.md)核对用户确认的版本和原操作结果。只有原对话的读者能看到这条动态，发布不会扩大读权。

## 1. 三种 harness 怎样更新摘要

| 本机版本与依据 | 触发和范围 | 更新与存储 |
|---|---|---|
| Claude Code 2.1.346 · [后台会话行](https://code.claude.com/docs/en/agent-view#row-summaries) · [交互 recap](https://code.claude.com/docs/en/interactive-mode#session-recap) · [更新记录](https://code.claude.com/docs/en/changelog) | 后台每个会话一行，每轮结束生成新摘要，长轮中也会刷新。交互终端另有 `/recap`，自动回顾需至少三轮、终端失焦且距上轮结束至少三分钟。 | 后台重写当前行。交互回顾最多 400 字符。[会话记录](https://code.claude.com/docs/en/sessions)默认用 JSONL，[压缩摘要](https://code.claude.com/docs/en/hooks#postcompact)另由 `PostCompact` 提供。未查到交互回顾本身固定的落盘格式。 |
| Codex CLI 0.177.3 · [命令](https://learn.chatgpt.com/docs/developer-commands?surface=cli) · [调度与结果](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/tui/src/app/recap.rs#L612-L630) · [取材](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/tui/src/app/recap_history.rs#L105-L136) | 空闲可手动 `/recap`。自动需至少三轮、距上次回顾至少两轮，从失焦与最近完轮的较晚时刻起等 30 分钟。取当前线程最近最多八轮可见问答，排除工具和推理。 | [临时请求](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/tui/src/app/tests/recap_generation_tests.rs#L174-L192)将摘要和可选下一步插入界面历史，过期结果丢弃。未见持久的可编辑 recap 对象。[压缩](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/compact.rs#L78-L84)另存检查点并替换有效上下文。 |
| Pi 1.9.0 · [压缩](https://docs.pi.dev/latest/compaction) · [会话格式](https://docs.pi.dev/latest/session-format) | 上下文越过阈值或执行 `/compact` 时，结合上一份摘要和本轮待压缩的旧消息生成摘要。`/tree` 可另行总结离开的分支。 | 会话文件追加 `compaction` 项，含 `summary` 和 `firstKeptEntryId`。重建上下文时用最新摘要替代旧前缀，保留尾部。分支摘要另记 `branch_summary`。 |

本机核对了 Claude Code 的 `cache/changelog.md` 2.1.186、2.1.236 条目，Codex 的 `codex-package.json` 与同版源码，以及 Pi 包 `CHANGELOG.md:3,1088`、`dist/core/compaction/compaction.js:520-531`、`dist/core/session-manager.js:921-939`。未启动 Claude Code，未读取用户会话。

**每个 Agent 在每个对话中只有一块自动小结。** 沿用 Claude 后台行的更新粒度、Codex 的取材边界和 Pi 的增量总结。未发布时每次有效触发重写当前内容，保留同一引用。人的小结各自独立。取舍是旧评论仍指向当前小结，界面应标出最后编辑时间。

## 2. 存储和写入

**现状。** OrgFS 目录与文本已用 pycrdt。隔离 `LocalOrgFs` 实测两个群写入者产生两份 `log-*/000000.jsonl`，各 3、1 行，重放后仍共 4 行。单聊 `rec-*/000000.jsonl` 重放后 1 行。群由 `GroupLog.append` 写，单聊由 `ConversationRecorder` 消费收发记录后交给 `SegmentStore`。下文源码路径相对 `src/mobe/core/`，见 `domain/messaging/conversations/{groups/log.py:155-196,record/recorder.py:432-475,record/segments.py:141-159}` 和 `edge/adapters/storage/replicated_spaces/document/model.py:548-568`。

**完全切换（owner 2026-12-13 裁定）。** 每个对话一份 CRDT 文件。群聊只以新块文档中的创建事件和成员记录为准。仅存在于旧分段中的群会从对话列表消失，原成员关系不保留。需要继续使用的群须重新创建并添加成员。切换时不读取旧分段，不提取群名、owner 或成员等元数据，不迁移、回填或双读。群聊和单聊都把新记录写成块。单聊记录消费起点，旧队列历史和旧小结不展示、不索引。投递仍归 inbox，待投递消息按原规则结算。

- 小结块为 `{blockId, kind: "recap", author, body, tags, createdAt, editedAt}`。群聊沿用 `conversations.post` → `message.send`，单聊沿用 `message.send`，谁能发消息谁就能写小结。daemon 按已认证的发帖主体填写唯一作者（稳定用户或 Agent ID），不接受代填。编辑正文和标签都走本人消息编辑检查，未发布时只有原作者能改，owner 也不能代改。当前群发帖见 `app/application/messaging/inbox_surface/groups/messages.py:169-206`，现有契约尚无通用消息编辑方法，实施时一起补齐。
- Agent 块 ID 由 `(conversationId, agentId, recap)` 稳定派生，人的块沿用普通消息 ID。按块 ID 合并，正文与标签作为一次内容更新，发布状态和各人的互动独立合并。并发依照文档原生 CRDT 规则收敛。
- `conversations.history` 直接返回有类型的块。正文只有一处，不再写一条消息给卡片定位。

## 3. 会话插件（session plugins）

`src/mobe/core/app/session_plugins/__init__.py` 是公共入口，实现在 `impl/`，每个插件一个子包，首个为 `impl/recap/`。组合根用静态列表注册。插件只在回合结束后写对话，不动态加载。投递拦截和现有 quota、reminder 消费者保持原有职责。

- 唯一协议 `SessionPlugin` 只定义 `name: str` 和 `on_turn_completed(turn, ctx) -> None`。等第二个插件确实需要其他事件时再扩展。
- 宿主每次构造 `SessionContext`，绑定 Agent 主体、对话 ID 和该插件的运行时配置 `config`。`new_visible_messages()` 从该插件在本 Agent、本对话的游标后读取，排除工具、系统、私密内容及所有会话插件写入的块。`own_block(kind)` 只读本人的目标块。`write_block(...)`、`edit_own_block(...)` 以绑定主体走正常发帖和本人编辑路径。
- 宿主是会话插件在现有 hook 总线上的唯一订阅者，替换 `app/biz_hooks/recap`。它负责绑定、去重、合并，在 actor 回合外调度，逐插件隔离失败并丢弃过期结果。插件不自行订阅。成功写入才推进对应游标。

### 首个插件：自动小结

1. 小结插件的开关和频率阈值来自运行时配置。未发布时默认每个有新可见发言的成功回合触发，连续触发合并到最新输入。发布期间不生成、不推进处理位置，恢复后仍须重验权限。宿主按实际回合绑定确定作者与对话，以该 Agent 身份走普通发帖或本人编辑，提交时复查发言权。交互回合现有 `app/hooks/service.py:57-75` 的对话字段为空，须先从原投递恢复归属。无法绑定时跳过，禁止猜最近会话。批量投递按实际涉及的对话分别处理。
2. 每次有效触发调用一次生成服务，输入为该块上一版和本对话新增的可见发言，改写同一块。自动块随正文保存已覆盖的消息位置。排除私有会话、工具、系统事件和小结自身。无新内容、失败或失去发言权时保留原块。生成任务及写入不再触发小结。移除 `app/biz_hooks/recap` 对 Agent 本地日志的读写及 `recentRecaps` 注入。
3. **在 hook 入口消除重复。** 隔离实验中，同一完成结果只走 runtime observer 为 1 条，只走 settlement 为 1 条，两者合用为 2 条（`app/hooks/service.py:809-824`、`app/hooks/intercept.py:209-216`）。无头回合只由运行时完成回调触发小结，结算只处理投递。交互回合只取成员完轮事件。其他订阅者的投递事件保留。
4. 以 `(plugin, agentId, conversationId, turnId)` 合并在途触发，生成前跳过已覆盖的输入，提交沿用同一消息幂等键。`turnId` 取分拆投递前的稳定回合标识，缺失时由运行时在开轮时分配。异步结果落后则丢弃。验收要求双路径同时执行只生成一次，重放不新增写入，下一轮只更新未发布的原块。

## 4. 发布、查询与互动

**对话内设发布白名单。** 复用成员管理（`app/application/messaging/inbox_surface/groups/requests.py:240-262`），初始名单只有对话 owner，由 owner 在成员列表勾选人或 Agent。相比全员可发布，多一个成员属性 `canPublish`、一个管理开关、发布时一次检查及相应测试。按已有成员管理通路估计，daemon 和 GUI 各约半天，测试再留一天，合计多 **1–2 人日**。两种方案都要做的对话文件切换不计入差额。移除成员即移除资格，重新加入不继承。发消息和写小结都不查此位。

- 白名单内的人可发布其他成员的小结，名单内的 Agent 只能发布自己的小结。原设计只在原块上设置 `{published, publishedBy, publishedAt}`，这些字段只能说明当前状态。0.5.7 还要求提交时核对确认过的内容版本和发布状态版本，并在同一次提交中记录原发布操作的结果。重复同一操作只返回原结果。作者、发布者或对话 owner 仍是成员时可下架，收回发布资格不会自动下架。下架把 `published` 设为假，动态立即隐藏，对话原块保留。按[0.5.7 发布规则](../reference/decisions.md#d-feed-notice-057)，发布期间停用编辑，结论改变时用评论更正。下架前须确认，取消不写入。
- 动态查询遍历当前主体有权读的对话，只取已发布的 `recap` 块，按发布时间和 `(conversationId, blockId)` 排序。引用、回复、返回原处都用这对 ID。组织筛选只能缩小范围。daemon 在内存中按对话索引排序键和引用，本地提交或远端合并后刷新受影响文件，失权立即移除。重启或遗漏变更时从可读文件重建。列表、详情、链接和计数回源复查权限与发布状态。没有独立动态存储。
- 赞按块和主体合并，取消赞不改正文。收藏、已读沿用个人状态，按块 ID 记录。建议编辑不重亮小点。评论在源对话只写一条引用消息，两处共用已读。回复和提及按消息与接收人去重，点赞只聚合。铃铛只收系统事件。

## 5. 旧声明的去留

| 处理 | 涉及的 17 个方法 |
|---|---|
| 删除 4 个小结专用入口 | `conversations.recap.status`、`conversations.recap.request`、`conversations.recaps.list`、`conversations.recap.tags.add`。改用发消息、本人编辑和历史读取。 |
| 替换 7 个帖子操作 | `feed.publish` 改为对话块的发布开关。`feed.get`、`feed.ref.resolve`、`feed.replies.list` 改为按块读取、定位和查回复。`feed.like.set`、`feed.save.set`、`feed.read` 改用块反应、个人收藏和对话已读。 |
| 重定义 3 个查询 | `feed.list`、`feed.related.list`、`feed.status` 只查询上述可见块及其互动。 |
| 保留 3 个系统通知入口 | `notifications.list`、`notifications.seen`、`notifications.status` 与动态无关。 |

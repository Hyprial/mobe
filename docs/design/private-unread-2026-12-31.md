# 私聊未读与最近会话摘要

当前状态：设计补充草案，未实现。父议题 #3423，归属 #3181。本文只补充 [群动态的发布、阅读与通知确认](feed-and-notifications-2026-12-29.md) 对私聊未读的契约边界，不改变群聊已读语义。

2026-12-31 · 设计补充 · 关联设计 #3323 · 关联实现父单 #3319

## 1. 缺口与范围

当前 `conversations.unread.list` 的契约只允许 `g.*`，`conversations.read.mark` 对 `c.*` 返回 `METHOD_NOT_FOUND/DECLARED_ONLY`。GUI 因此在看到 `conversations.group.list` 时将私聊编号从未读批次过滤掉，也不给私聊提供已读标记。私聊最近列表仍可显示会话头，但预览和未读角标长期为零。

本补充只开放已有私聊会话的未读摘要和已读水位。它不开放新的历史读取范围，不改变私聊参与者、发送、回复、引用、动态可见范围或系统提醒语义。#3423 中关于系统横幅、声音和额外弹窗的产品确认仍不在本补充内。

## 2. 参与者和授权

- 每次请求仍由已认证会话解析调用者，不接受 `from` 选择另一账号，也不接受浏览器传入的参与者。
- `c.*` 只有在当前调用者是该会话参与者时才有资格返回。未知会话、非参与者和无法读取的会话沿用现有摘要接口的最小拒绝或省略规则，不泄露对端、正文和组织信息。
- 私聊只按对话编号和当前双方身份核验。显示名、目标目录中的同名项、当前默认组织和最近列表顺序都不能扩大读权。
- `g.*` 继续按当前群成员和群空间规则处理。一个请求包含 `c.*` 与 `g.*` 时，两类分别核验，结果只包含调用者有权读取的项目，不能因为其中一类失败而扩大另一类。

## 3. `conversations.unread.list`

### 请求

`conversationIds` 可省略或包含最多 200 个 `c.*` 与 `g.*` 编号。省略时返回调用者最近会话中当前可读的两类摘要。输入去重，输出按输入首次出现顺序。旧版只支持群时，传入 `c.*` 仍可得到 `METHOD_NOT_FOUND`，GUI 必须将该结果识别为能力缺失并保留群摘要，不把私聊显示成已读或空会话。

### 返回

每项保持现有字段 `conversationId`、`unreadCount`、`lastReadMessageId` 和 `preview`。

- `unreadCount` 统计水位之后对端发送的普通消息。调用者自己的消息、系统行和不可读条目不计入。
- 排序使用同一私聊历史的 `(createdAtMs, messageId)` 顺序。水位之前的迟到副本不能重新增加计数。
- `preview` 是该私聊最新一条当前可读普通消息，不因已读而消失。没有消息时为 `null`。预览只用于侧栏和搜索，读取预览不写已读。
- 摘要不包含正文之外的组织、设备、凭据或未参与者信息。正文省略时沿用 `bodyOmitted`。

## 4. `conversations.read.mark`

请求继续使用 `conversationId` 与 `throughMessageId`。服务端先核对调用者参与该私聊，再核对消息编号确实属于该私聊并按同一排序取得时间。无效编号、跨会话编号和失权请求不写入水位。

写入沿用 `PersonalState` 的每查看者、每对话水位。重复标记同一或更早消息保持幂等，返回核对后的 `unreadCount=0` 或剩余计数和 `lastReadMessageId`。任何存储失败、身份变化或结果不明都保留原未读状态，不以界面猜测清零。

打开私聊、侧栏悬停、搜索预览、失焦或切换标签本身不标记已读。只有现有聊天历史组件确认目标私聊、消息页实际呈现并满足当前聊天阅读门控后才调用 `read.mark`。切换账号、会话、组织路由或失去读权时，旧在途回执不能消费新会话的水位。

## 5. 混合请求与兼容探测

daemon 端把混合请求分成 direct 与 group 两组，在同一调用者和请求快照下分别核验后合并，不改变每一类的错误边界。旧 daemon 的声明目录仍显示方法存在，但其 direct 分支会返回 `METHOD_NOT_FOUND` 且 `reason=DECLARED_ONLY`。GUI 不把方法级可用当成 direct 已支持。首次 direct 调用得到该拒绝后，只在当前连接代缓存 direct-unread 不可用，继续读取群摘要，重连或 daemon 更新后重新探测。其他拒绝（失权、未知会话、存储不可用）不能被缓存成能力缺失。

不新增公开 URL、后台读取路径或第二份会话存储。若实现需要在目录中表达能力，使用现有请求目录的可选能力元数据，旧客户端忽略该字段。生成的契约、示例和旧端兼容测试必须同一 PR 更新。

## 6. 实施顺序和文件边界

1. 先在本设计的实现子议题中补请求契约、生成物、direct/group 混合示例以及旧 daemon 的 `DECLARED_ONLY` 兼容测试。
2. daemon 在现有 `inbox_surface/history` 与 conversations port 公开 direct read-state producer，复用 `_conversation_heads`、`_aliased_read` 和 `PersonalState`。群分支保持现状，不能把 direct 逻辑塞入群成员校验。
3. GUI 的 `createConversationPorts` 和 `useReadMarker` 仅移除 direct 的群专用过滤，并按能力拒绝缓存维持旧 daemon 行为。最近列表、主 Agent 汇总和搜索继续使用同一 `unreadStore`。
4. 加入 daemon 焦点测试和 GUI 焦点测试，再运行结构、模块边界、契约影响和 GUI 单测门。验收脚本与日测单不在此 PR 修改。

最小实现文件范围预估为：

- `src/mobe/core/edge/api/request_catalog/conversations/surface/__init__.py` 与生成契约/示例
- `src/mobe/core/edge/api/ports/messaging/conversations.py`
- `src/mobe/core/app/application/messaging/inbox_surface/history/__init__.py`（或同目录现有实现文件，遵守七文件限制）
- `gui/src/features/chat/impl/ports.ts`
- `gui/src/features/chat/impl/controller/use-read-marker.ts`
- 对应 `tests/core/edge/api/ports/messaging/`、`tests/daemon/conversations/`、`gui/tests/features/chat-entry/` 焦点文件

## 7. 验收矩阵

| 场景 | 结果 |
| --- | --- |
| 对端消息到达私聊 | 侧栏显示真实预览和未读数，调用 `unread.list` 不写状态 |
| 自己发送消息 | 自己消息不增加未读数，预览仍可见 |
| 打开并完整呈现私聊 | 只对当前私聊调用一次 `read.mark`，返回水位与剩余数一致 |
| 同时请求 `c.*` 与 `g.*` | 两类摘要各自返回，权限拒绝不泄露另一类 |
| 跨会话 `throughMessageId`、非参与者、未知会话 | 拒绝且零写入 |
| 旧 daemon | direct 能力记为不可用，群摘要仍正常，界面不显示错误的零未读 |
| 失焦、悬停、搜索、切换账号或路由 | 不写已读，旧回执不改变新会话 |

本设计不把单机 mock 或历史包当作跨账号验收。真实两端私聊同步、安装版和浏览器版证据由 #3423 验收负责人另行记录。

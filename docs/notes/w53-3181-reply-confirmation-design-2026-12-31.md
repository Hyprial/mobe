# F26.03 回复失回执核对设计证据

状态：设计补充，未声称实现或验收通过。

## 发现

当前 `feed.blocks.replies.list` 请求只接受动态块、游标和数量，响应只返回 `replies` 与 `nextCursor`。daemon 的 `list_replies` 没有按操作键核对的入口。GUI 在重载后只能保留不确定草稿，不能安全判断原操作是否成功，因此不允许原样盲发。

## 决定

设计文档新增 F26.03 的 `pendingOperationKey`、`expectedReplyTo`、`expectedBodyDigest` 和 `confirmedReply` 只读核对语义。操作键只在 SPA 会话控制器内存中存活，完整重载没有键时永远保留 unknown 并禁用原样提交。核对按当前身份、组织空间、根群、动态块、操作键、正文摘要和父评论绑定，失败或权限变化不回显正文、不清草稿、不重发。分页和列表状态不受核对影响。实现时同步请求目录、生成契约、GUI 类型和兼容测试。

## 范围

本补充只覆盖 #3181 F26.03 的群动态回复。它不改变聊天普通发送、动态发布、通知已读或验收脚本，也不定义跨设备或跨机的成功证明。

## 实施顺序

设计合入后先补 daemon 操作记录、请求目录、生成契约和兼容测试，再在 GUI 层接入核对结果。#3508 只实现会话内操作键和父回复切换围栏，不提前发送新契约字段。旧 daemon、权限失效、过期键、跨群键、冲突正文和迟到回包均有失败回归。

## 修订 2026-12-31-r2

复审指出原记录未明确完整浏览器重载与 SPA 路由重挂载的边界，本修订仅追加澄清。完整浏览器重载丢失内存操作键时，不发起权威核对，也不允许原样提交，始终保留 `unknown`。产品验收中的“重载后核对”仅指同一 GUI 会话控制器仍在的 SPA 路由卸载与重挂载。

核对请求的 `pendingOperationKey` 复用 `conversations.post.idempotencyKey` 的 22–128 字符范围，GUI 生成的内部键仍为 43 字符。`expectedReplyTo` 与 `confirmedReply.replyTo` 为 `string|null`，根评论为 `null`。请求在带键时还必须携带 `sourceOrgId`、`sourceSpaceId`、`expectedReplyTo` 和 `expectedBodyDigest`。响应新增封闭的 `confirmationStatus` 枚举与可空 `confirmedReply`，只有 `confirmed` 可以返回完整对象。

操作记录由 daemon 根据成功发送时的 conversation placement、根群空间、认证 principal 和 session 固定组织与空间归属，客户端字段只用于逐项比对。方法目录通过 `reply-confirm-v1` 能力对象声明完整请求字段与响应字段集合。缺少能力、旧 daemon 拒绝字段、目标/权限不匹配、过期、取消和未知分别映射到结果矩阵中的封闭状态，均不得回显正文、清理草稿或自动重放。实现顺序保持为操作记录与契约先行，再接 GUI 核对和兼容回归。


## 修订 2026-12-31-r3

复审要求把响应字段、终态记录和根评论归一化写成可执行规则。本修订继续追加，不改写先前证据。`confirmedReply` 现在必须带 `bodyDigest`、`sourceOrgId` 和 `sourceSpaceId`，GUI 对这些字段与当前草稿逐项核对。daemon 为每个已到达的合法操作键记录 `confirmed`、`denied`、`cancelled` 或 `rejected` 终态，未派发和传输失败只在 GUI 侧保持 `unknown`。所有终态记录保留至少 24 小时，过期返回 `expired`。

根评论发送时现有请求仍使用动态块 ID 作为 `replyTo`。操作记录把 `replyTo == blockId` 归一化为 `normalizedReplyTo=null`，子回复归一化为父消息 ID。核对请求和 `confirmedReply.replyTo` 都使用 `composer.replyTo?.messageId ?? null`，因此根评论与现有发送契约一致。

## 修订 2026-12-31-r4

终态枚举收敛为 `confirmed`、`denied` 和 `cancelled`，参数格式错误仍直接返回 `INVALID_ARGUMENT` 且不写操作记录。明确拒绝、权限拒绝和目标冲突写为 `denied`，显式取消写为 `cancelled`。`confirmedReply.bodyDigest` 固定为 64 位小写 SHA-256，组织与空间字段各自最长 256 bytes。


## 修订 2026-12-31-r5

复审的非阻塞说明已澄清。历史 r3 段中的 `rejected` 仅是复审前的中间措辞，终态枚举以 r4 的 `confirmed`、`denied`、`cancelled` 为准。支持 `reply-confirm-v1` 的 daemon 在查询无法确定时可以返回 `confirmationStatus=unknown`，而请求未发出或旧 daemon 不支持时由 GUI 保持本地 unknown；两者都不代表成功或取消。

## 修订 2026-12-31-r6

本轮复审要求补齐三个执行边界。第一，服务端是发送成功的唯一权威：只有 `conversations.post` 在通过群动态回复校验后，将真实回复消息和终态记录一起持久化并保存 `messageId`，查询才可返回 `confirmed`。核对按操作索引和 `messageId` 直接读取，不扫描当前回复分页，因此页外回复也能确认，并在返回前重新检查当前读权、组织空间、动态块、父回复和正文摘要。

第二，断网手动发送分为 `not-dispatched` 与 `unknown`。只有客户端能证明请求在发出前未到达 daemon 时，用户才可显式手动发送未改稿。已有键沿用原键，无键在这次显式发送时生成新键。提交后超时、查询查无记录、旧 daemon 不支持核对、整页刷新丢键都属于 unknown，禁止原样发送。修改正文或父回复后必须重新确认并生成新键，任何自动重试均不允许。

第三，终态记录只接受通过群动态回复格式、目标、关系、权限和组织空间校验的请求，并以 `(principal, authenticatedSession, pendingOperationKey)` 唯一约束。首次终态不可覆盖，相同键重复请求只返回同一结果，目标或正文不一致不得产生新消息。旧 daemon 缺少 `reply-confirm-v1` 时，GUI 不发送新字段、不从旧列表或旧回执推断成功，统一保留本地 unknown，只有可证明未派发时可按上述手动规则处理。

## 修订 2026-12-31-r7

复审进一步收紧兼容与终态边界。旧 daemon 返回带有已校验消息编号的明确成功时，GUI 可按旧发送语义清除完全匹配的草稿；旧 daemon 成功回执丢失、超时或无法绑定草稿时则是本地 unknown，保留草稿并禁止原样重发，不能用旧列表同文行替代核对。

提交前的格式、字段类型、动态块/根群关系、父回复归属和目标校验失败只返回 `INVALID_ARGUMENT` 且不写记录。通过校验后的权限或发布状态失败写 `denied`，同键的已校验目标冲突写终态 `target-mismatch`，显式取消写 `cancelled`。`denied`、`target-mismatch`、`cancelled` 或其他非成功终态重新提交未改稿时必须重新确认并生成新键。

终态唯一约束改为 `(principal, pendingOperationKey)`，认证 session 作为原操作绑定和查询条件。不同 session 重放同一 principal 的键返回 `target-mismatch`，不产生新记录或消息，也不能清理新会话草稿。若记录保留的 `messageId` 缺失或不可读，查询返回新的 `record-incomplete`，不降级为成功、未发送或 `absent`，不触发重发。

## 修订 2026-12-31-r8

本轮复审进一步收敛语义。明确成功且带有已校验 `messageId` 的旧 daemon 回执仍可按旧发送语义清除完全匹配草稿；“写入回执不能单独证明”只针对回执丢失、超时或未知结果。

下架和失权分为两个时点。提交前结构、目标或当前资格不成立时返回 `INVALID_ARGUMENT` 且不写记录。请求已经通过校验并被 daemon 接受后，若实际写入前状态变化，才写 `denied` 终态。`target-mismatch` 仅是同键目标冲突或跨 session 重放的响应状态，不写终态，终态 `outcome` 只有 `confirmed`、`denied`、`cancelled`。

`denied`、`cancelled` 和 `target-mismatch` 的未改稿只有用户再次确认时才可生成新键提交，禁止自动重试。此前 r7 中把 `target-mismatch` 写入终态的表述由本修订收敛为响应状态。`record-incomplete` 继续表示终态记录存在但其 `messageId` 缺失或不可读。

## 修订 2026-12-31-r9

为减少并行实现的 CI 依赖，本设计 PR 固定四个面向 `dev` 的实现节点和两条 intg 容器。N1 在 `intg/w53-3181-feed-product` 完成 daemon 终态记录、请求目录、生成契约与后端兼容测试，对应本地层 A。N2 在同一容器按 B、C、D 依次完成会话内操作键/导航围栏、`reply-confirm-v1` GUI 接线以及成员通知目标呈现后的单条确认回归。N3 在 `intg/w53-3180-product` 完成 F19.04 以外的名录剩余实现和 F20.06 限时服务，对应 E、F。N4 在同一容器完成 F18.01 工作目录与 F21.01/F21.03 私聊关系，对应 G、H。

每个节点只改其表定的产品、契约和回归文件，不修改验收脚本或公共日测单。#3471 已合入的 F19.04 明确排除在 N3 之外。验收先 N1 再 N2，N3 与 N4 各自门禁通过后并行复验，最后以最新 `dev` 试合两条 intg。上述映射只规定交付边界，不改变本设计已有的确认、权限、重试和兼容行为。

实施映射修订：N2 可在既定 feed/notifications 范围内修改 `gui/src/features/feed/impl`、`gui/src/features/notifications/impl`，并可在成员页真实呈现所需的 `gui/src/features/org/impl/overview/OrgOverviewView.tsx`、`use-org-overview-controller.ts` 及必要 `gui/src/app/routes` 接线。保留原 `org-manage` 入口，不改验收脚本和公共日测单，行为契约不变。

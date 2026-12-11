# 删除任务盘点：daemon request 退役清单（2026-12-10）

> 当前结果：#589 已合（10 项），#590 已合（5 项，含 agent.provider.logout）；D5/D6 保留。以下为退役前的范围和决定记录。当前队列见 [04 执行蓝本](04-kickoff.md)。

## 退役结果

| 节点 | HTTP / 方法数 | 变更 |
|---|---|---|
| #569 新 GUI | 160 / 220 | 重构线入 dev |
| #547 组织申请进入基线 | 163 / 223 | 加入三个 org request 方法 |
| #589 第一批完成 | 153 / 213 | 移除 D1–D3 十项 |
| #590 第二批完成 | 148 / 208 | 移除 D4 五项，60 个 IPC-only 保留 |

## 审计与处置

#554 以 `intg/gui-rework@351c0b87c` 为审计基线。下表为 t2k2 已交付的实际范围。

| ID | 交付 | 方法与边界 |
|---|---|---|
| D1 | #589，4 项 | `agent.provider.auth.list`、`message.history`、`agent.secret.provider-configure`、`agent.secret.provider-test` |
| D2 | #589，1 项 | 删除别名 `org.execute`，保留 `org.join` |
| D3 | #589，5 项 | 删除 `onboarding.firstRun.begin/bind/cancel/confirm/skip` 及相应 handler，保留 bootstrap 使用的 `onboarding.initialize`、`onboarding.device.ensure` |
| D4 | #590，5 项 | 原计划四项 `agent.provider.allow/revoke/status`、`agent.secret.provider-write`，另加 `agent.provider.logout`。对应六个 CLI 命令已退役，含 `mobe agent secret provider-write`。原生导入与替换仍使用 `agent.provider.login`。 |

## D5：结构原语/冗余入口（12 个，版本稳定后盘点）

这些不是本轮删除对象：它们有 CLI/MCP/OrgFS/worker 消费者。现在只记录，等版本稳定后逐项确认是否还需要；**本次没有删除授权**。

| 方法 | 当前消费者 | 现在处理 |
|---|---|---|
| `orgfs.checkout` | orgfs bridge、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.create` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.export` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.import` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.invite` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.join` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.remove_member` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.resolve` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.space_purge` | orgfs bridge、IPC router、CLI `fs` | 保留，后续盘点 |
| `orgfs.watch` | orgfs bridge、MCP、IPC router、CLI `fs` | 保留，后续盘点 |
| `adapter.status` | CLI `adapter admin`、IPC router | 保留，后续盘点 |
| `progress.list` | messaging visibility、MCP、worker channel | 保留，后续盘点 |

“版本稳定”的判定：intg 合并到 dev、0.5.6 发布完成、CLI/MCP/OrgFS 的迁移项都有归属；在此之前不删。

## D6：IPC-only 60 个（保留，不纳入 WIR-4）

这些方法不经 GUI HTTP，当前由 CLI/daemon/维护入口使用。owner 2026-12-10 最终结论：**不纳入 WIR-4，全部保留**；它们是 CLI、daemon 内部和运维入口，没有删除理由。本清单只作 record，不是删除任务，也不授权后续删除。

| 组 | 方法 |
|---|---|
| `daemon.adapters` | `adapter.routes.send` |
| `daemon.agent` | `agent.grant.check`、`agent.grant.visibility`、`agent.resolve` |
| `daemon.agents` | `agent.attach`、`agent.detach`、`agent.harness-args.clear`、`agent.harness-args.get`、`agent.harness-args.set`、`agent.harness-args.validate`、`agent.tui.attach` |
| `daemon.catalog` | `daemon.catalog` |
| `daemon.forwarding` | `network.expose`、`network.exposures`、`network.peerKey`、`network.unexpose` |
| `daemon.identity` | `identity.whoami`、`user.device.approve`、`user.device.pairing.confirm`、`user.device.pairing.join`、`user.device.pairing.propose`、`user.device.receiver.select`、`user.device.receiver.vote`、`user.device.registerLocal`、`user.device.status` |
| `daemon.inbox` | `message.member_delivery.retry`、`outbox.list` |
| `daemon.messaging.inbox` | `message.pending.batch` |
| `daemon.messaging.delivery` | `message.status` |
| `daemon.mobile` | `mobile.pair.confirm`、`mobile.pair.create`、`mobile.pair.revoke`、`mobile.pair.status` |
| `daemon.org` | `org.acl.grant`、`org.acl.ls`、`org.acl.revoke` |
| `daemon.org.membership` | `org.resolve`、`org.use` |
| `daemon.pac` | `pac.gc.preview` |
| `daemon.routine` | `routine.audit`、`routine.pause`、`routine.plan`、`routine.resume` |
| `daemon.service_connect` | `service.connect`、`service.disconnect`、`service.guide`、`service.list` |
| `daemon.service_grants` | `service.grant`、`service.grants`、`service.revoke` |
| `daemon.status` | `top.inspect` |
| `daemon.teleport` | `teleport.run` |
| `daemon.upgrade` | `upgrade.steps.run` |
| `daemon.user-key` | `userKey.renew`、`userKey.revoke`、`userKey.rotate`、`userKey.sign`、`userKey.status` |
| `daemon.workflow` | `workflow.history.list`、`workflow.node.context` |

清单用途：仅用于确认这些方法不在 GUI HTTP 路径。它们当前全部保留；若未来 owner 重新决定删除，必须另开盘点并逐项确认消费者，不能直接按本表删除。

## 删除 PR 的统一验收

- 只删批准范围；不删 D5/D6 的方法。
- 契约、request catalog、handler、CLI/IPC 路由、测试、`openapi.json`、`declarations.json`、generated client、contract mock 数据同步。
- `Contract-Impact` 写明删除范围；不新增错误码，不更改保留方法语义。
- 跑结构门、module boundaries、相关 pytest、GUI client 生成检查和请求路径门。
- 删除后从合并后的 dev 重新生成，不使用旧分支计数。

## 未决问题

1. D5 “版本稳定”的具体验收节点，由 owner 在 0.5.6 后确认；当前没有删除授权。
2. D4 已随 #590 合入；后续 provider 迁移按各自使用方单独跟踪。

## 引用

- `#554` 审计：`docs/design/daemon-request-legacy-disposition-2026-12-09.md`
- WIP 任务表：PR `#536` 的 `docs/design/gui-wiring-wip-2026-12-09/04-kickoff.md`
- owner 2026-12-10 补充：`#554` 评论与 `#536` 讨论

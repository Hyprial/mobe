# 删除任务盘点：daemon request 退役清单（2026-12-10）

> 当前结果：#589 已合（10 项），#590 已合（5 项，含 agent.provider.logout）；D5/D6 保留。以下为退役前的范围和决定记录。当前队列见 [04 执行蓝本](04-kickoff.md)。

本文是 WIP doc PR #536 的一部分，不单独开 PR。

## 决定记录

- 2026-12-09 owner 决定：WIR-4 legacy 方法要删除，不是只审计。
- 2026-12-10 owner 最终结论（`#554` 03:28 t1rd 代记）：
  - 删除范围：4 个旧 GUI-only + `org.execute` + `onboarding.firstRun.*`；契约、生成物、handler、测试一并删除，写 `Contract-Impact`。
  - `onboarding.firstRun.*` 退役：新 GUI（#569）和 CLI 已不调用；`onboarding.initialize` / `onboarding.device.ensure` 保留。
  - 60 个 IPC-only **不纳入 WIR-4，全部保留**；它们是 CLI/daemon/运维入口，没有删除理由。
  - 结构原语/冗余入口当前不删；版本稳定后再重新盘点，本次没有删除授权。
  - CLI provider-key 一族（`agent.provider.allow/revoke/status` + `agent.secret.provider-write`）不在本轮，随 provider-magpie 退役另立项。
  - 删除 PR 等 `#569` 合入 dev 且 0.5.6 发布后再开。
- 2026-12-10 14:22：删除工作转 powerstation 退役删除线 t2k2，草稿 PR **#589**；jjkysy 本线不再另开删除 PR。

本文只盘点，不删除任何方法。D1–D3 由 #589 第一批执行；D4 由 t2k2 第二批执行；D5/D6 是记录项，不是本轮删除授权。

## 基线与口径

- 审计来源：`#554`（已合并 `72ef75b824970faa6560898582cf40622a663a31`）。
- 审计基线：`intg/gui-rework@351c0b87c`，220 个 MethodSpec / 160 个 HTTP。
- 当前 dev 契约（#569 合入后）：160 HTTP / 220 methods；#589 删除 10 个后应为 150 HTTP / 210 methods。删除 PR 必须基于合并后的 dev 重新生成 `openapi.json`、声明与 client，不能沿用旧计数。
- “删除”指从契约、request catalog、handler、CLI/IPC 路由、测试和生成物中移除；不是只从 GUI 调用方删除。

## 任务总表

| ID | 任务 | 数量 | 状态 | 前置 |
|---|---|---:|---|---|
| D1 | 旧 GUI-only 方法 | 4 | **转 #589** | t2k2 第一批 |
| D2 | `org.execute` alias | 1 | **转 #589** | t2k2 第一批 |
| D3 | `onboarding.firstRun.*` | 5 | **转 #589** | t2k2 第一批 |
| D4 | CLI provider-key 一族 | 4 | **转 t2k2 第二批** | provider-magpie 退役 |
| D5 | 结构原语/冗余入口 | 12 | 记录，当前不删；版本稳定后重新盘点 | 本次无删除授权 |
| D6 | IPC-only 方法 | 60 | **保留，不纳入 WIR-4** | 无删除理由；仅留清单 |

明确保留、不删：

- `onboarding.initialize`、`onboarding.device.ensure`：bootstrap dispatcher / GUI host 仍用。
- `agent.secret.provider-write`：当前 CLI 仍用；不在 D1，归 D4/provider-magpie 另立项。

## D1：旧 GUI-only 4 个

owner 留言明确批准的范围 A；由 #589 第一批执行，本线不重复。

| 方法 | 当前消费者 | 删除内容 | 备注 |
|---|---|---|---|
| `agent.provider.auth.list` | 无 src 调用；旧 GUI native-auth 读取 | 契约、catalog、生成物、旧测试 | 与 `01-current-state.md` 的“保留方法，不再接”冲突已由 owner 覆盖 |
| `message.history` | 旧 GUI `reply-actions.ts`；CLI 实际用 `conversations.history` | 契约、catalog、生成物、旧测试 | 无 CLI 调用方 |
| `agent.secret.provider-configure` | 旧 GUI `shared-credentials-api.ts`；`request_catalog/setup/routes.py` handler | 契约、catalog、handler、生成物、旧测试 | handler/传输特判不算消费者 |
| `agent.secret.provider-test` | 旧 GUI `shared-credentials-api.ts`；`request_http`/IPC 通用分发特判 | 契约、catalog、特殊分发、生成物、旧测试 | 同上 |

验收：

- 4 个方法从契约与 generated client 消失。
- 旧 GUI 删除后没有残留 import；旧测试删除或改为断言方法不存在。
- `contract/` 同步，写 `Contract-Impact`。
- 删除后计数按合并后的 dev 重新生成并更新 count pin。

## D2：`org.execute` 单独 PR

| 方法 | 当前消费者 | 删除内容 | 备注 |
|---|---|---|---|
| `org.execute` | 无实际消费者；`org.join` 的别名 handler | 契约、catalog、alias handler、生成物、测试 | GUI 只用 `org.join`；CLI 用 `org.join`/`org.remove` |

它是 org 契约的 alias，与 D1 的 GUI-only family 不同；#589 将它和 D1 一起纳入第一批。

验收：

- `org.join` 保持，`org.execute` 从契约与 generated client 消失。
- alias handler/路由删除，不存在“调 org.execute 仍成功”的兼容入口。
- `Contract-Impact` 写明 alias 删除；没有新增错误码。

## D3：`onboarding.firstRun.*`（5 个）

范围：

- `onboarding.firstRun.begin`
- `onboarding.firstRun.bind`
- `onboarding.firstRun.cancel`
- `onboarding.firstRun.confirm`
- `onboarding.firstRun.skip`

状态：**已批准退役，转 #589 第一批**。新 GUI（#569）和 CLI 都已不调用这 5 个方法；#569 合入后没有调用方。

现状：

- daemon 仍有 `onboarding_first_run_begin/bind/confirm/cancel/skip` handler、specs、examples、projection、state；删除要连首次运行流程一起退役，不是只删 GUI。
- 原则：业务逻辑归 daemon；GUI 首次运行直接调用登录、加入组织、创建 Agent 等真实方法，不再保留 daemon 侧的“首次设置向导”状态机。

前置：

1. #569 合并到 dev；
2. 0.5.6 发布后；
3. #589 连 daemon handler 一起删，保留 `onboarding.initialize` / `onboarding.device.ensure`（bootstrap）。

验收：

- 首次运行流程没有入口调用这 5 个方法。
- daemon 启动、登录、bootstrap 不依赖 first-run handler。
- 契约、catalog、examples、projection、state、测试、生成物同步删除。

## D4：CLI provider-key 一族（4 个，另立项）

范围：

- `agent.provider.allow`
- `agent.provider.revoke`
- `agent.provider.status`
- `agent.secret.provider-write`

不放进第一批：CLI `agent provider access` / `agent secret provider-write` 仍使用。等 provider-magpie 迁移完成、CLI 改走 `user.provider.*` 后，由 t2k2 第二批退役；交接材料在 `intg/agent-provider-retirement` 的 `docs/design/agent-provider-retirement-handoff-2026-12-09.md`。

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
2. D4 provider-magpie 退役时间表不在本盘点内。

## 引用

- `#554` 审计：`docs/design/daemon-request-legacy-disposition-2026-12-09.md`
- WIP 任务表：PR `#536` 的 `docs/design/gui-wiring-wip-2026-12-09/04-kickoff.md`
- owner 2026-12-10 补充：`#554` 评论与 `#536` 讨论

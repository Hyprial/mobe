# 删除任务盘点：daemon request 退役清单（2026-12-10）

## 决定记录

- 2026-12-09 owner 决定：WIR-4 legacy 方法要删除，不是只审计。
- 2026-12-10 owner 补充：
  - “不纳入 WIR-4”不等于“不删除”。60 个 IPC-only、结构原语等留着没用，但要等版本稳定后再盘点、再删；现在记录为任务，不标记完成。
  - `onboarding.firstRun.*` 可以等 GUI 合并后再删。
  - `org.execute` 删除，单独一个 PR。
  - 删除按 `#554` 留言的范围执行；`agent.provider.*` 等 CLI provider-key 一族随 provider-magpie 退役另立项。

本文只盘点删除任务，不删除任何方法。删除 PR 按 D1–D6 分别开，不把 deferred 项伪装成已完成。

## 基线与口径

- 审计来源：`#554`（已合并 `72ef75b824970faa6560898582cf40622a663a31`）。
- 审计基线：`intg/gui-rework@351c0b87c`，220 个 MethodSpec / 160 个 HTTP。
- 当前 dev 契约：127 HTTP / 187 methods；intg 合并到 dev 后预计为 160 HTTP / 220 methods。删除 PR 必须基于合并后的 dev 重新生成 `openapi.json`、声明与 client，不能沿用旧计数。
- “删除”指从契约、request catalog、handler、CLI/IPC 路由、测试和生成物中移除；不是只从 GUI 调用方删除。

## 任务总表

| ID | 任务 | 数量 | 状态 | 前置 |
|---|---|---:|---|---|
| D1 | 旧 GUI-only 方法 | 4 | 已批准；未开 PR | `#569`、`#547`、`#575` 合并且 0.5.6 发布 |
| D2 | `org.execute` alias | 1 | 已批准；单独 PR | 同 D1 |
| D3 | `onboarding.firstRun.*` | 5 | 未批准执行 | GUI 合并后确认首次运行向导退役 |
| D4 | CLI provider-key 一族 | 3 | 另立项 | provider-magpie 退役 |
| D5 | 结构原语/冗余入口 | 12 | 记录，版本稳定后盘点 | 逐项确认消费者 |
| D6 | IPC-only 方法 | 60 | 记录，版本稳定后盘点 | 逐项确认消费者 |

明确保留、不删：

- `agent.secret.provider-write`：CLI `agent secret provider-write` 仍用。
- `onboarding.initialize`、`onboarding.device.ensure`：bootstrap dispatcher / GUI host 仍用。

## D1：旧 GUI-only 4 个

owner 留言明确批准的范围 A。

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

单独 PR 的原因：它是 org 契约的 alias，与 D1 的 GUI-only family 不同；单独评审、单独回滚更清楚。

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

现状：

- 旧 GUI 曾调用；新 GUI 的 `gui/src/features/**` 没有调用方（intg 当前检查只命中 generated client 和 contract mock 数据）。
- daemon 仍有 `onboarding_first_run_begin/bind/confirm/cancel/skip` handler、specs、examples、projection、state；删除要连首次运行流程一起退役，不是只删 GUI。

前置：

1. GUI 合并到 dev；
2. 确认首次运行向导不再使用这 5 个方法；
3. owner 明确“首次运行向导整体退役”；
4. 单独 PR，连 daemon handler 一起删，保留 `onboarding.initialize` / `onboarding.device.ensure`（bootstrap）。

验收：

- 首次运行流程没有入口调用这 5 个方法。
- daemon 启动、登录、bootstrap 不依赖 first-run handler。
- 契约、catalog、examples、projection、state、测试、生成物同步删除。

## D4：CLI provider-key 一族（3 个，另立项）

范围：

- `agent.provider.allow`
- `agent.provider.revoke`
- `agent.provider.status`

不放进 D1：CLI `agent provider access` 仍使用。等 provider-magpie 迁移完成、CLI 改走 `user.provider.*` 后，由 owner 另立项退役；交接材料在 `intg/agent-provider-retirement` 的 `docs/design/agent-provider-retirement-handoff-2026-12-09.md`。

## D5：结构原语/冗余入口（12 个，版本稳定后盘点）

这些不是“没用”，而是有 CLI/MCP/OrgFS/worker 消费者；现在只记录，等版本稳定后逐项确认是否还需要。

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

## D6：IPC-only 60 个（版本稳定后盘点）

这些方法不经 GUI HTTP，当前由 CLI/daemon/维护入口使用。owner 2026-12-10 明确：不纳入 WIR-4 的即时删除，但**属于后续删除任务**；现在只登记，不标记完成。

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

盘点方法（版本稳定后执行）：

1. 对每个方法跑 `git grep` 查 src/CLI/MCP/IPC/测试调用方；
2. 标注“无消费者 / CLI 专用 / daemon 内部 / 维护入口”；
3. owner 按 family 批准删除；
4. 删除 PR 同步契约/生成物/测试，不保留兼容别名；
5. 删除后重算 MethodSpec/HTTP 计数，更新 count pin。

## 删除 PR 的统一验收

- 只删批准范围；不顺手删 D5/D6 中未逐项批准的方法。
- 契约、request catalog、handler、CLI/IPC 路由、测试、`openapi.json`、`declarations.json`、generated client、contract mock 数据同步。
- `Contract-Impact` 写明删除范围；不新增错误码，不更改保留方法语义。
- 跑结构门、module boundaries、相关 pytest、GUI client 生成检查和请求路径门。
- 删除后从合并后的 dev 重新生成，不使用旧分支计数。

## 未决问题

1. D3 首次运行向导是否整体退役；`onboarding.initialize` / `device.ensure` 是否随 bootstrap 保留（当前保留）。
2. D5 “版本稳定”的具体验收节点，由 owner 在 0.5.6 后确认。
3. D6 60 个 IPC-only 的逐项 owner 归属；当前按 namespace 归属，删除前需要 consumer 复核。
4. D4 provider-magpie 退役时间表不在本盘点内。

## 引用

- `#554` 审计：`docs/design/daemon-request-legacy-disposition-2026-12-09.md`
- WIP 任务表：PR `#536` 的 `docs/design/gui-wiring-wip-2026-12-09/04-kickoff.md`
- owner 2026-12-10 补充：`#554` 评论与 `#536` 讨论

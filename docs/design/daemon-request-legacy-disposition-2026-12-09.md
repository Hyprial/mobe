# daemon request legacy 方法去向审计（WIR-4）

日期：2026-12-09。范围：`intg/gui-rework@351c0b87c` 的 220 个 MethodSpec。本文只做去向审计，不删除代码；删除按 owner 批准的 family 另开 PR。

## 1. 全集分解

| 分类 | 数量 | 说明 |
|---|---:|---|
| HTTP 方法有 GUI 调用方 | 127 | P1/P2/P3/intg 并集；见 `01-current-state.md` 的扫描口径 |
| HTTP 方法无 GUI 调用方：真实缺口 | 5 | `agent.model.cancel/configure/status`、`doctor.model-catalog`、`identity.users.add`；不是 legacy，不能删 |
| HTTP 方法无 GUI 调用方：legacy | 28 | 本文第 3 节逐项审计 |
| IPC-only | 60 | 本来就不在 GUI HTTP 路径；第 4 节分组，是否纳入删除需 owner 决定 |
| **合计** | **220** | 127 + 5 + 28 + 60 |

**“28 个”只是 HTTP 未接里的 legacy 子集，不是全部 220，也不是全部 33 个 HTTP 未接。** 5 个真实缺口是要补接线，60 个 IPC-only 是另一层范围。

## 2. HTTP 未接的 33 个

### 2.1 真实缺口（5，不删）

- `agent.model.cancel`
- `agent.model.configure`
- `agent.model.status`
- `doctor.model-catalog`
- `identity.users.add`

### 2.2 legacy（28，本文审计对象）

```text
adapter.status
agent.provider.allow
agent.provider.auth.list
agent.provider.revoke
agent.provider.status
agent.secret.provider-configure
agent.secret.provider-test
agent.secret.provider-write
message.history
onboarding.device.ensure
onboarding.initialize
onboarding.firstRun.begin
onboarding.firstRun.bind
onboarding.firstRun.cancel
onboarding.firstRun.confirm
onboarding.firstRun.skip
org.execute
orgfs.checkout
orgfs.create
orgfs.export
orgfs.import
orgfs.invite
orgfs.join
orgfs.remove_member
orgfs.resolve
orgfs.space_purge
orgfs.watch
progress.list
```

## 3. 28 个 legacy 方法的去向

“现有调用方”是 `src/mobe` 里排除 `request_catalog` 声明后的真实调用点；“测试数”是方法名字面量在 `tests/` 中出现的文件数，只作规模参考。

| 方法 | 现有调用方 | 测试数 | 去向 |
|---|---|---:|---|
| `adapter.status` | CLI `adapter admin`、IPC router | 13 | **保留**（CLI/诊断） |
| `agent.provider.allow` | provider_key_management API、CLI `agent provider access` | 9 | **owner 决定**：provider-magpie 退役 per-agent Key 前保留 |
| `agent.provider.revoke` | provider_key_management API、user_agent admin、CLI `agent provider access` | 7 | **owner 决定**（同上） |
| `agent.provider.status` | provider_key_management API、CLI `agent provider access` | 7 | **owner 决定**（同上） |
| `agent.provider.auth.list` | 无 src 调用；旧 GUI native-auth 读取 | 10 | **新 GUI 合入 dev 后删除**（旧 GUI-only） |
| `agent.secret.provider-configure` | 旧 GUI `shared-credentials-api.ts`；`request_catalog/setup/routes.py` 是 handler，不是消费者 | 10 | **旧 GUI-only 删除候选**（新 GUI 不接） |
| `agent.secret.provider-test` | 旧 GUI `shared-credentials-api.ts`；`request_http`/`ipc` 是通用分发特判，不是消费者 | 14 | **旧 GUI-only 删除候选**（新 GUI 不接） |
| `agent.secret.provider-write` | CLI `agent secret provider-write`、provider_key_management legacy、旧 GUI Key 保存 | 21 | **保留 CLI**；Magpie 迁移后再由 owner 决定 |
| `message.history` | 旧 GUI `reply-actions.ts`；CLI `message history` 实际用 `conversations.history`；无 CLI 调用 `message.history` | 30 | **旧 GUI-only 删除候选**（新 GUI 不接） |
| `onboarding.device.ensure` | bootstrap dispatcher、GUI host | 12 | **保留**（bootstrap-only） |
| `onboarding.initialize` | bootstrap dispatcher/wire、GUI host | 21 | **保留**（bootstrap-only） |
| `onboarding.firstRun.begin` | 旧 GUI reply-actions；daemon first-run handler | 7 | **待确认**：CLI/daemon 是否保留首次设置 |
| `onboarding.firstRun.bind` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.cancel` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.confirm` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.skip` | 旧 GUI / first-run handler | 7 | **待确认**（同上） |
| `org.execute` | 无实际消费者；旧 GUI/CLI 都用 `org.join`；`ipc/router` 只是路由表 | 12 | **别名/owner 决定**：如需删除兼容入口，单独立项 |
| `orgfs.checkout` | orgfs bridge、IPC router、CLI `fs` | 16 | **保留**（CLI/OrgFS） |
| `orgfs.create` | orgfs bridge、MCP、IPC router、CLI `fs` | 27 | **保留**（CLI/MCP） |
| `orgfs.export` | orgfs bridge、MCP、IPC router、CLI `fs` | 20 | **保留**（CLI/MCP） |
| `orgfs.import` | orgfs bridge、MCP、IPC router、CLI `fs` | 18 | **保留**（CLI/MCP） |
| `orgfs.invite` | orgfs bridge、MCP、IPC router、CLI `fs` | 19 | **保留**（OrgFS 原语；组织空间走 `org.invite`） |
| `orgfs.join` | orgfs bridge、MCP、IPC router、CLI `fs` | 15 | **保留**（OrgFS 原语） |
| `orgfs.remove_member` | orgfs bridge、MCP、IPC router、CLI `fs` | 17 | **保留**（OrgFS 原语；组织空间走 `org.remove`） |
| `orgfs.resolve` | orgfs bridge、MCP、IPC router、CLI `fs` | 18 | **保留**（CLI/MCP） |
| `orgfs.space_purge` | orgfs bridge、IPC router、CLI `fs` | 17 | **保留**（CLI/维护） |
| `orgfs.watch` | orgfs bridge、MCP、IPC router、CLI `fs` | 16 | **保留**（CLI/MCP） |
| `progress.list` | messaging visibility、MCP、worker channel | 15 | **保留**（worker/MCP） |

## 4. IPC-only 60 个（不在 GUI HTTP 路径）

这些方法本来就不可由 GUI session host 调用。它们是否属于 WIR-4 的“legacy 删除”需要 owner 明确；默认**不删**，因为多数是 CLI/daemon/维护入口。

| owner | 方法 |
|---|---|
| `daemon.adapters` | `adapter.routes.send` |
| `daemon.agent` | `agent.grant.check`、`agent.grant.visibility`、`agent.resolve` |
| `daemon.agents` | `agent.attach`、`agent.detach`、`agent.harness-args.clear/get/set/validate`、`agent.tui.attach` |
| `daemon.catalog` | `daemon.catalog` |
| `daemon.forwarding` | `network.expose`、`network.exposures`、`network.peerKey`、`network.unexpose` |
| `daemon.identity` | `identity.whoami`、`user.device.approve`、`user.device.pairing.confirm/join/propose`、`user.device.receiver.select/vote`、`user.device.registerLocal`、`user.device.status` |
| `daemon.inbox` | `message.member_delivery.retry`、`outbox.list` |
| `daemon.messaging.inbox` | `message.pending.batch` |
| `daemon.messaging.delivery` | `message.status` |
| `daemon.mobile` | `mobile.pair.confirm/create/revoke/status` |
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

## 5. 删除候选与前置条件

### 5.1 旧 GUI-only（等 intg→dev）

- `agent.provider.auth.list`：新 GUI 删除了 Auth 登录文件视图；旧 GUI 仍读。等新 GUI 合入 dev 后删。
- `message.history`：旧 GUI reply-actions 读取；CLI 使用 `conversations.history`，没有 CLI 调用 `message.history`。等新 GUI 合入 dev 后删。
- `agent.secret.provider-configure`、`agent.secret.provider-test`：旧 GUI `shared-credentials-api.ts` 调用；`request_catalog` 里的 handler 和 HTTP/IPC 特判不是消费者。等新 GUI 合入 dev 后删。
- `onboarding.firstRun.*`：旧 GUI 首次设置向导已删除；但 daemon/CLI 是否保留首次设置需要 onboarding 负责人确认。若保留，方法不删，只删 GUI 入口。

### 5.2 需要 owner 决定

- `agent.provider.allow/revoke/status` + `agent.secret.provider-write`：provider-magpie 方向移除 per-agent Key 授权/轮换；但 CLI `agent provider` / `agent secret provider-write` 仍在用。退役要同时改 CLI、契约、测试、迁移说明，不能作为 GUI 清理夹带。
- `org.execute`：没有实际消费者，是同 handler 的别名；删别名或保留兼容入口由 owner 决定。
- 60 个 IPC-only 是否要纳入“legacy 删除”：默认不纳入；如果 owner 要退役 CLI/维护入口，需要逐族另立 PR。

### 5.3 明确保留

`adapter.status`、`progress.list`、`orgfs.*`、`onboarding.device.ensure/initialize`、`agent.secret.provider-write` 有 CLI/daemon/MCP/setup 调用方，不能按“GUI 没接”删除。

## 6. 建议的 PR 拆分

1. **本审计 PR**（本文）：确认 220 全集分解、28 个 HTTP legacy 去向、60 个 IPC-only 是否入范围，owner 批准删除范围。
2. **旧 GUI-only 删除 PR**：等 intg→dev 后，删 `agent.provider.auth.list`、`message.history`、`agent.secret.provider-configure`、`agent.secret.provider-test`；如 onboarding 负责人确认，再评估 `onboarding.firstRun.*`；`org.execute` 别名单独决定。
3. **CLI provider-key 退役 PR**（可选，单独立项）：`agent.provider.*` + `agent.secret.provider-write` + CLI/迁移；不属于 GUI 接线。
4. **不删除**：其余 HTTP/IPC-only 方法保留，GUI 不接即可。

## 7. 给评审的材料与问题

评审请先看：

1. 本文第 1 节的全集分解：220 = 127 已接 + 5 真实缺口 + 28 HTTP legacy + 60 IPC-only。
2. 第 2 节的 28 个 legacy 名单；第 3 节每个方法的调用方与去向。
3. 第 4 节的 60 个 IPC-only 分组，确认是否属于本任务。
4. 设计依据：`docs/design/provider-magpie-2026-11-27.md`（per-agent Key 退役方向）、`docs/design/orgfs-minimal-design-2026-11-25.md`（OrgFS 原语保留）、`docs/design/gui-v4-handoff-2026-12-05/rework-plan.md`（GUI 删除范围）。
5. 复现命令：`git grep -n "'<method>'" src/mobe tests gui/src`；`request_catalog` 下的声明不计为调用方。

待 owner 确认：

1. WIR-4 的“删除”是 A（只删旧 GUI-only）、B（连 CLI provider-key 一族）、还是 C（只移出 GUI 契约、IPC 保留）？
2. `onboarding.firstRun.*` 是否随首次设置向导一起退役，还是 CLI/daemon 继续保留？`org.execute` 别名是否删除？
3. 60 个 IPC-only 是否纳入 WIR-4，还是明确保留？

# daemon request legacy 方法去向审计（WIR-4）

> **状态**　[旧 provider-key 写入、授权、撤销、状态与登出](../reference/decisions.md#d-provider-key)。旧 provider-key 入口清单已变更，不能据此恢复请求。

日期：2026-12-09。范围：`intg/gui-rework@351c0b87c` 的 220 个 MethodSpec。本文只做去向审计，不删除代码；删除按 owner 批准的 family 另开 PR。

## 1. 全集分解

| 分类 | 数量 | 说明 |
|---|---:|---|
| HTTP 方法有 GUI 调用方 | 127 | P1/P2/P3/intg 并集；见 PR #536 的 `01-current-state.md` |
| HTTP 方法无 GUI 调用方：真实缺口 | 5 | `agent.model.cancel/configure/status`、`doctor.model-catalog`、`identity.users.add`；不是 legacy，不能删 |
| HTTP 方法无 GUI 调用方：其余 | 28 | 第 2/3 节分类审计 |
| IPC-only | 60 | 本来就不在 GUI HTTP 路径；第 4 节分组，是否纳入删除需 owner 决定 |
| **合计** | **220** | 127 + 5 + 28 + 60 |

**“28 个”只是 HTTP 未接里的剩余子集，不是全部 220，也不是全部 33 个 HTTP 未接。** 5 个真实缺口是要补接线，60 个 IPC-only 是另一层范围。

### 1.1 220 与 221 的差异

PR #536 的 `01-current-state.md` 在 `intg@181c99b6b` 上读到 221 个 MethodSpec；本审计在 `intg@351c0b87c` 上读到 220。差异是 `session.turn.refresh`：`dev` 已删除，`intg` 同步后也删除。核实命令：

```bash
git show 181c99b6b:contract/daemon-request/openapi.json | jq '.x-mobe-methods | length'  # 221
git show 351c0b87c:contract/daemon-request/openapi.json | jq '.x-mobe-methods | length'  # 220
```

## 2. HTTP 无 GUI 调用方的 33 个

### 2.1 真实缺口（5，不删）

- `agent.model.cancel`
- `agent.model.configure`
- `agent.model.status`
- `doctor.model-catalog`
- `identity.users.add`

### 2.2 其余 28 个的分类

| 分类 | 数量 | 方法 | 01 当前建议 |
|---|---:|---|---|
| 已删除界面（保留方法，不再接） | 12 | `onboarding.firstRun.begin/bind/cancel/confirm/skip`、`onboarding.initialize`、`onboarding.device.ensure`、`agent.provider.auth.list`、`agent.secret.provider-configure`、`agent.secret.provider-test`、`agent.secret.provider-write`、`message.history` | “保留方法，不再接” |
| 旧 provider-key | 3 | `agent.provider.allow/revoke/status` | CLI 仍用；owner 决定 |
| 结构原语/别名 | 11 | `orgfs.checkout/create/export/import/invite/join/remove_member/resolve/space_purge/watch`、`org.execute` | OrgFS/CLI 保留；`org.execute` 是别名 |
| 冗余 | 2 | `adapter.status`、`progress.list` | 保留（CLI/诊断/worker） |
| **合计** | **28** | | |

**结论：按 `01-current-state.md` 的现状，没有任何一个方法可以直接删除；12 个“已删除界面”的 01 建议是“保留方法，不再接”。删除是覆盖 01 的范围变更，必须先由 owner 批准。**

## 3. 28 个方法的当前调用方

“现有调用方”是 `src/mobe`/`gui/src` 里排除 `request_catalog` 声明后的真实消费者；“测试数”是方法名字面量在 `tests/` 中出现的文件数，只作规模参考。

| 方法 | 现有调用方 | 测试数 | 01 现状 | 去向 |
|---|---|---:|---|---|
| `adapter.status` | CLI `adapter admin`、IPC router | 13 | 保留（CLI/诊断） | **保留** |
| `agent.provider.allow` | provider_key_management API、CLI `agent provider access` | 9 | 旧 provider-key | **owner 决定**：provider-magpie 退役前保留 |
| `agent.provider.revoke` | provider_key_management API、user_agent admin、CLI `agent provider access` | 7 | 旧 provider-key | **owner 决定**（同上） |
| `agent.provider.status` | provider_key_management API、CLI `agent provider access` | 7 | 旧 provider-key | **owner 决定**（同上） |
| `agent.provider.auth.list` | 无 src 调用；旧 GUI native-auth 读取 | 10 | 已删除界面；保留方法 | **owner 决定**：01 建议保留，删除需 owner 批准 |
| `agent.secret.provider-configure` | 旧 GUI `shared-credentials-api.ts`；`request_catalog/setup/routes.py` 是 handler | 10 | 已删除界面；保留方法 | **owner 决定**（同上） |
| `agent.secret.provider-test` | 旧 GUI `shared-credentials-api.ts`；`request_http`/`ipc` 是通用分发特判 | 14 | 已删除界面；保留方法 | **owner 决定**（同上） |
| `agent.secret.provider-write` | CLI `agent secret provider-write`、provider_key_management legacy、旧 GUI Key 保存 | 21 | 已删除界面；保留方法 | **保留 CLI**；Magpie 迁移后再由 owner 决定 |
| `message.history` | 旧 GUI `reply-actions.ts`；CLI `message history` 实际用 `conversations.history` | 30 | 已删除界面；保留方法 | **owner 决定**：01 建议保留，删除需 owner 批准 |
| `onboarding.device.ensure` | bootstrap dispatcher、GUI host | 12 | 已删除界面；保留方法 | **保留**（bootstrap-only） |
| `onboarding.initialize` | bootstrap dispatcher/wire、GUI host | 21 | 已删除界面；保留方法 | **保留**（bootstrap-only） |
| `onboarding.firstRun.begin` | 旧 GUI reply-actions；daemon first-run handler | 7 | 已删除界面；保留方法 | **owner 决定**：CLI/daemon 是否保留首次设置 |
| `onboarding.firstRun.bind` | 同上 | 6 | 同上 | **owner 决定**（同上） |
| `onboarding.firstRun.cancel` | 同上 | 6 | 同上 | **owner 决定**（同上） |
| `onboarding.firstRun.confirm` | 同上 | 6 | 同上 | **owner 决定**（同上） |
| `onboarding.firstRun.skip` | 旧 GUI / first-run handler | 7 | 同上 | **owner 决定**（同上） |
| `org.execute` | 无实际消费者；旧 GUI/CLI 都用 `org.join`；`ipc/router` 只是路由表 | 12 | 别名/兼容入口 | **owner 决定**：删别名或保留 |
| `orgfs.checkout` | orgfs bridge、IPC router、CLI `fs` | 16 | 结构原语 | **保留**（CLI/OrgFS） |
| `orgfs.create` | orgfs bridge、MCP、IPC router、CLI `fs` | 27 | 结构原语 | **保留**（CLI/MCP） |
| `orgfs.export` | orgfs bridge、MCP、IPC router、CLI `fs` | 20 | 结构原语 | **保留**（CLI/MCP） |
| `orgfs.import` | orgfs bridge、MCP、IPC router、CLI `fs` | 18 | 结构原语 | **保留**（CLI/MCP） |
| `orgfs.invite` | orgfs bridge、MCP、IPC router、CLI `fs` | 19 | 结构原语 | **保留**（OrgFS 原语；组织空间走 `org.invite`） |
| `orgfs.join` | orgfs bridge、MCP、IPC router、CLI `fs` | 15 | 结构原语 | **保留**（OrgFS 原语） |
| `orgfs.remove_member` | orgfs bridge、MCP、IPC router、CLI `fs` | 17 | 结构原语 | **保留**（OrgFS 原语；组织空间走 `org.remove`） |
| `orgfs.resolve` | orgfs bridge、MCP、IPC router、CLI `fs` | 18 | 结构原语 | **保留**（CLI/MCP） |
| `orgfs.space_purge` | orgfs bridge、IPC router、CLI `fs` | 17 | 结构原语 | **保留**（CLI/维护） |
| `orgfs.watch` | orgfs bridge、MCP、IPC router、CLI `fs` | 16 | 结构原语 | **保留**（CLI/MCP） |
| `progress.list` | messaging visibility、MCP、worker channel | 15 | 冗余/保留 | **保留**（worker/MCP） |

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

## 5. 删除范围与前置条件

### 5.1 12 个“已删除界面”（01 建议保留方法）

`agent.provider.auth.list`、`agent.secret.provider-configure`、`agent.secret.provider-test`、`message.history`、`onboarding.firstRun.*`、`onboarding.initialize`、`onboarding.device.ensure`、`agent.secret.provider-write`。

其中 `agent.secret.provider-write` 仍有 CLI；`onboarding.initialize/device.ensure` 是 bootstrap；其余是旧 GUI-only。**01 当前建议是“保留方法，不再接”。删除任何一项都要 owner 明确覆盖 01，不能由本审计自行宣布删除。**

### 5.2 需要 owner 决定

- `agent.provider.allow/revoke/status`：CLI `agent provider` 仍用；provider-magpie 退役要连 CLI/迁移一起做。
- `org.execute`：没有实际消费者，是 `org.join` 的别名；删别名或保留兼容入口由 owner 决定。
- 60 个 IPC-only 是否纳入 WIR-4：默认不纳入。

### 5.3 明确保留

`adapter.status`、`progress.list`、`orgfs.*`、`agent.provider.allow/revoke/status`（CLI）、`agent.secret.provider-write`（CLI）、`onboarding.device.ensure/initialize`（bootstrap）——这些有真实 CLI/daemon/MCP/worker 调用方。

## 6. 建议的 PR 拆分

1. **本审计 PR**：确认 220 全集、28 的分类、60 个 IPC-only 是否入范围；owner 决定是否覆盖 01 的“保留方法”建议。
2. **旧 GUI-only 删除 PR（仅 owner 批准后）**：`agent.provider.auth.list`、`message.history`、`agent.secret.provider-configure`、`agent.secret.provider-test`；`onboarding.firstRun.*` 需 onboarding 负责人确认；`org.execute` 别名单独决定。
3. **CLI provider-key 退役 PR**（可选，单独立项）：`agent.provider.*` + CLI/迁移；不属于 GUI 接线。
4. **不删除**：其余 HTTP/IPC-only 方法保留，GUI 不接即可。

## 7. 给评审的材料与问题

评审请先看：

1. 本文第 1 节全集分解和 1.1 的 220/221 差异证据。
2. 第 2 节 5 个真实缺口 + 28 个分类；第 3 节每个方法的实际消费者。
3. 第 4 节 60 个 IPC-only 分组，确认是否属于本任务。
4. `01-current-state.md` 在 PR #536 的 `docs/design/gui-wiring-wip-2026-12-09/01-current-state.md`（不在本 PR 树内）；其中“已删除界面”一节当前建议保留方法。
5. 设计依据：`docs/design/provider-magpie-2026-11-27.md`（per-agent Key 退役方向）、`docs/design/orgfs-minimal-design-2026-11-25.md`（OrgFS 原语保留）；`docs/design/gui-v4-handoff-2026-12-05/rework-plan.md` 在 PR #272 的 `design/gui-v4-handoff` 分支，不在 dev/intg。
6. 复现：`git grep -n "'<method>'" src/mobe tests gui/src`；`request_catalog` 下的声明不计消费者。

待 owner 确认：

1. WIR-4 的“删除”是否覆盖 `01-current-state.md` 的“保留方法，不再接”？范围是 A（只删旧 GUI-only）、B（连 CLI provider-key 一族）、还是 C（只移出 GUI 契约、IPC 保留）？
2. `onboarding.firstRun.*` 是否随首次设置向导一起退役，还是 CLI/daemon 继续保留？
3. 60 个 IPC-only 是否纳入 WIR-4，还是明确保留？
4. `org.execute` 别名是否删除？

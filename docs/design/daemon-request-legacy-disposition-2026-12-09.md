# daemon request legacy 方法去向审计（WIR-4）

日期：2026-12-09。范围：GUI 重构后没有任何 GUI 调用方的 28 个 HTTP 方法。本文只做去向审计，不删除代码；删除按 owner 批准的 family 另开 PR。

## 1. 结论

1. **不能整体删除这 28 个方法。** 其中 20 个以上仍有 CLI、daemon bootstrap、setup、MCP 或 worker 调用；删掉会移除真实能力，不是清理 GUI。
2. 真正只服务于旧 GUI、在新 GUI 落地后可以删除的候选很少，主要是 `agent.provider.auth.list`；`onboarding.firstRun.*` 需要先确认 CLI/daemon 是否还保留首次设置。
3. `agent.provider.allow/revoke/status` 仍被 CLI `agent provider` 使用。provider-magpie 设计取消了 per-agent Key 授权/轮换，但 CLI 是否同版退役需要 owner 决定。
4. 因此 WIR-4 的第一步是**确认“删除”指哪一层**：
   - A. 只删旧 GUI-only 方法（小范围，等新 GUI 合入 dev 后）；
   - B. 同时退役 CLI `agent provider` 一族（大范围，契约+CLI+测试）；
   - C. 只从 GUI 契约/客户端移除，IPC 保留（不是真正删除方法）。

建议先按 A 做；B 单独立项，不在 GUI 接线 PR 里夹带。

## 2. 方法去向

| 方法 | 现有调用方（src，排除 request_catalog 声明） | 测试数 | 去向 |
|---|---|---:|---|
| `adapter.status` | CLI `adapter admin`、IPC router | 13 | **保留**（CLI/诊断） |
| `agent.provider.allow` | provider_key_management API、CLI `agent provider access` | 9 | **owner 决定**：per-agent Key 授权按 provider-magpie 方向退役前保留 |
| `agent.provider.revoke` | provider_key_management API、user_agent admin、CLI `agent provider access` | 7 | **owner 决定**（同上） |
| `agent.provider.status` | provider_key_management API、CLI `agent provider access` | 7 | **owner 决定**（同上） |
| `agent.provider.auth.list` | 无 src 调用；旧 GUI native-auth 读取 | 10 | **新 GUI 合入 dev 后删除**（旧 GUI-only） |
| `agent.secret.provider-configure` | `request_catalog/setup/routes.py`（setup 路由 handler） | 10 | **保留**（平台 setup） |
| `agent.secret.provider-test` | setup/probe、HTTP/IPC server、kernel client | 14 | **保留**（平台 setup 探测） |
| `agent.secret.provider-write` | provider_key_management legacy、旧 GUI Key 保存 | 21 | **owner 决定**：Magpie 迁移后再退役 |
| `message.history` | messaging visibility、IPC router、CLI 历史 | 30 | **保留**（CLI/历史读取） |
| `onboarding.device.ensure` | bootstrap dispatcher、GUI host | 12 | **保留**（bootstrap-only） |
| `onboarding.initialize` | bootstrap dispatcher/wire、GUI host | 21 | **保留**（bootstrap-only） |
| `onboarding.firstRun.begin` | 旧 GUI reply-actions；daemon first-run handler | 7 | **待确认**：若 CLI/daemon 仍保留首次设置则保留；只删 GUI 不删方法 |
| `onboarding.firstRun.bind` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.cancel` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.confirm` | 同上 | 6 | **待确认**（同上） |
| `onboarding.firstRun.skip` | 旧 GUI / first-run handler | 7 | **待确认**（同上） |
| `org.execute` | org join/removal、IPC router | 12 | **保留**（`org.join` 的别名/组织执行） |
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

“测试数”是按方法名字面量统计的测试文件数，只作规模参考，不等于覆盖质量。

## 3. 删除候选与前置条件

### 3.1 旧 GUI-only（等 intg→dev）

- `agent.provider.auth.list`：新 GUI 删除了 Auth 登录文件视图；旧 GUI 仍读。等新 GUI 合入 dev 后删。
- `onboarding.firstRun.*`：旧 GUI 首次设置向导已删除；但 daemon/CLI 是否保留首次设置需要 onboarding 负责人确认。若保留，方法不删，只删 GUI 入口。

### 3.2 需要 owner 决定

- `agent.provider.allow/revoke/status` + `agent.secret.provider-write`：provider-magpie 方向移除 per-agent Key 授权/轮换；但 CLI `agent provider` 仍在用。退役要同时改 CLI、契约、测试、迁移说明，不能作为 GUI 清理夹带。
- 若 owner 决定“只从 GUI 契约移除、IPC 保留”，那不属于删除方法，不能写 Contract-Impact 为无。

### 3.3 明确保留

`adapter.status`、`message.history`、`progress.list`、`org.execute`、`orgfs.*`、`onboarding.device.ensure/initialize`、`agent.secret.provider-configure/test` 都有 CLI/daemon/MCP/setup 调用方，不能按“GUI 没接”删除。

## 4. 建议的 PR 拆分

1. **本审计 PR**（本文）：确认 28 个方法去向，owner 批准删除范围。
2. **旧 GUI-only 删除 PR**：等 intg→dev 后，删 `agent.provider.auth.list`；如 onboarding 负责人确认，再评估 `onboarding.firstRun.*`。
3. **CLI provider-key 退役 PR**（可选，单独立项）：`agent.provider.*` + `agent.secret.provider-write` + CLI/迁移；不属于 GUI 接线。
4. **不删除**：其余方法保留，GUI 不接即可。

## 5. 待 owner 确认

1. WIR-4 的“删除”是 A（旧 GUI-only）、B（连 CLI provider-key 一族）还是 C（只移出 GUI 契约）？
2. `onboarding.firstRun.*` 是否随首次设置向导一起退役，还是 CLI/daemon 继续保留？
3. 旧 GUI-only 删除是否等 intg→dev 后单独 PR，还是允许现在先删并在旧 GUI 上显示不可用？

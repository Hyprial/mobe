# 现状：前端、后端方法面、接线与测试

> 历史快照。各项的当前状态、接手分工与实施顺序见 [04 执行蓝本](04-kickoff.md)。

基线时间：2026-12-09。所有数字都来自本文列出的提交和命令；未实测的写 UNKNOWN。

## 1. 前端现状

### 1.1 分支和 PR

| 片 | 内容 | 分支/PR | 状态 |
|---|---|---|---|
| F 地基 | 新 shell、侧栏、主题、头像、路由模块 | #486 已合 `intg/gui-rework` | 已合 |
| C 契约 | 33 个 GUI 重构所需方法，declared-only | #482 已合 | 已合 |
| P4 设备/设置 | 设备页、用户设置、provider Key、平台接入 | #509 已合 | 已合 |
| P5 动态/通知 | 动态页、通知弹层与通知页 | #507 已合 | 已合 |
| P1 对话 | 新 ChatView、搜索、新建对话/群聊、群/人对象面板、最近对话 | `feat/gui-rework-p1` @ `83a698a39b` | **无 PR** |
| P2 Agent | Agent 新建/编辑、cell 四页签、对象面板、头像页 | `feat/gui-rework-p2` @ `5eda1ed569` | **无 PR** |
| P3 组织/通讯录 | 组织胶囊/切换、加入/创建、概览、管理、子组织、通讯录 | #532 @ `fa7ab56b6d` | **OPEN**，MERGEABLE/CLEAN |

- `intg/gui-rework` 在 #532 之后到 `1246bbfe2`，比 `dev@421bf6c28` 落后 170 个提交；两边自 `8096ec97f` 分叉，`intg` 领先 111 个提交。
- P3 #532 已合入 intg；P1 @ `83a698a39b`、P2 @ `8a8899e2e` 仍未合，分别领先旧 intg 基线 13/14 个提交。
- P1/P2/P3 自己的页面已经没有 `PlaceholderPage`：P1 的 `conversations.tsx`、P2 的 `agents.tsx`、P3 的 `org.tsx` 都换成真实视图/控制器。其他片的页面仍是旧页面或 placeholder，这是分片开发的结果，不是缺口。
- `dev` 上没有新 GUI；`dev` 的 `gui/src` 仍是旧 GUI（P1–P3 的改动只在各自分支）。

### 1.2 P3 #532 的已知状态

- PR 正文报告：审查头 `6b8907c850` 上 Contract Mock 创建和 6 个隔离真 daemon 场景通过；全量 GUI 测试 2901 通过、4 失败、1 跳过，干净基线 `181c99b` 复现同样四例（playwright-cache 三例、agents-declared-errors 一例）。
- 修复头 `fa7ab56b6d` 的完整 build、组织浏览器验收、browser parity 和全量 GUI 在 PR 正文里标为 **BLOCKED**，等待共享测试锁。
- 未验证：无账号邀请、`org.request`、接受申请、第二账号兑换，等待 dev 契约同步。

## 2. 后端方法面

### 2.1 数量

| 对象 | MethodSpec | HTTP `/daemon/request/<method>` | IPC-only |
|---|---:|---:|---:|
| `dev@421bf6c28` | 187 | 127 | 60 |
| `intg/gui-rework@1246bbfe2` | 221 | 160 | 61 |
| P1/P2/P3 分支 | 221 | 160 | 61 |

`intg` 的 221 = `dev` 的 187 + 33 个 declared-only + `session.turn.refresh`。后者在 `dev` 已删除、在 `intg` 尚未同步；同步后预期 220（160 HTTP + 60 IPC）。

### 2.2 33 个 declared-only 方法

这些方法有完整的 MethodSpec、OpenAPI path、generated client 和 Contract Mock 例子，但 daemon 绑定的是 `DeclaredOnly`：

- catalog 状态是 `unsupported / DECLARED_ONLY`；
- HTTP 入口不建路由；
- IPC 调用返回 `METHOD_NOT_FOUND`，`data.reason = DECLARED_ONLY`；
- 只有 Contract Mock 会回放例子。

名单：

```text
agent.library.list
autoupdate.history
avatar.image.read
avatar.image.upload.append
avatar.image.upload.begin
avatar.image.upload.commit
avatar.list
avatar.set
conversations.find
conversations.read.mark
conversations.recap.request
conversations.recap.status
conversations.recap.tags.add
conversations.recaps.list
conversations.title.set
conversations.unread.list
daemon.restart
feed.get
feed.like.set
feed.list
feed.publish
feed.read
feed.ref.resolve
feed.related.list
feed.replies.list
feed.save.set
feed.status
notifications.list
notifications.seen
notifications.status
user.device.list
user.profile.get
user.profile.set
```

因此“MethodSpec + HTTP + client 齐备”对 W1 成立；对 W2/W4 只到声明层，真实 daemon 仍会拒绝。W2 的 `agent.model.*` 和 `doctor.model-catalog` 不在这 33 个里，它们是已实现方法，但 GUI 还没接。

### 2.3 生成物和 Contract Mock

- `intg` 的 `gui/src/client/generated/index.ts` 头写 `methods: 160`，与 OpenAPI 一致。
- 160 个 HTTP 方法全部有 `x-mobe-examples`；Contract Mock 能覆盖所有方法。
- 60 个 IPC-only 方法（同步后）不在 GUI 的 HTTP 路径里，包括 `org.use`、`user.device.*`、`mobile.pair.*`、`routine.plan/pause/resume`、`service.*`、`userKey.*` 等。它们不是 GUI 接线缺口，除非产品明确要把某个能力放进 GUI。

## 3. 接线现状

### 3.1 统计口径

把 P1、P2、P3、intg 四个 `gui/src` 合起来扫描：一个方法只要在任一分支有 generated client 调用或方法名字面量，就算“有调用方”。这是上限口径；单分支数字更低。

| 范围 | 有调用方的 HTTP 方法 |
|---|---:|
| intg | 117 / 160 |
| P1 | 126 / 160 |
| P2 | 118 / 160 |
| P3 | 110 / 160 |
| 四者并集 | **127 / 160** |

### 3.2 33 个未接方法

| 类 | 方法 | 判断 |
|---|---|---|
| W2 模型绑定 | `agent.model.configure`、`agent.model.status`、`agent.model.cancel`、`doctor.model-catalog` | **真实缺口**。P2 的 `model-binding.ts` 已声明端口，但因 intg 契约还是旧的 `authKind/connectionRef` 形状，`createModelBindingPorts` 返回 `{}`；等 #350 的新契约。 |
| 用户新增 | `identity.users.add` | **真实缺口**。P1 已接 `identity.users.list` 用于显示名；没有任何分支调用 `users.add`，通讯录/成员面板也没有“新增本地用户”入口。 |
| 已删除界面 | `onboarding.firstRun.*`（5）、`onboarding.initialize`、`onboarding.device.ensure`、`agent.provider.auth.list`、`agent.secret.provider-configure`、`agent.secret.provider-test`、`agent.secret.provider-write`、`message.history` | F/原型删除了首次使用向导、每 Agent 凭据视图、原生 Auth 登录文件、旧历史读取。保留方法，不再接。 |
| 旧 provider-key API | `agent.provider.allow`、`agent.provider.revoke`、`agent.provider.status` | 按 provider-magpie 方向，per-agent Key 授权/轮换取消；GUI 用 `agent.secret.*` 的旧路径也只保留到迁移完成。 |
| 结构原语/CLI-only | `orgfs.checkout`、`orgfs.create`、`orgfs.export`、`orgfs.import`、`orgfs.invite`、`orgfs.join`、`orgfs.remove_member`、`orgfs.resolve`、`orgfs.space_purge`、`orgfs.watch`、`org.execute` | 组织层用 `org.*`；`orgfs.invite/remove_member` 在组织空间被新守卫拒绝，要求走 `org.invite/org.remove`。这些不是 GUI 入口。 |
| 冗余/未用 | `adapter.status`、`progress.list` | GUI 用 `adapter.list` 和 `message.*`；没有页面需要。 |

### 3.3 declared-only 的 GUI 使用

33 个 declared-only 方法在四个分支的并集里都有调用方（feed、notifications、avatar、profile、device.list、daemon.restart、autoupdate.history、recap、read state、title、find、library）。这意味着：

- Contract Mock 下这些页面可以完整走通；
- 真实 daemon 下调用会在派发前被 catalog 拒绝（`METHOD_NOT_FOUND`），界面必须显示不可用，不能伪造成功；
- 这些不是接线缺口，是 daemon 实现缺口。

## 4. GUI host 与传输

- 唯一请求路径仍是 daemon request：页面经 `GeneratedClient` → `HttpTransport` → 本机 Python session host → daemon。
- session host 在 `src/mobe/gui/host`：通用转发 `/daemon/request/*`，没有 per-method allowlist；用 catalog digest 固定方法集，带同源 session、CSRF、请求 id；浏览器请求不能自报 principal。
- 方法在 catalog 里不可用时，`accessRefusal`/`canCall` 在派发前拒绝，页面不渲染对应控件；这条规则在 P1/P2/P3 的端口构造里都用了。
- `npm run test:host-conformance`：72/72 PASS，覆盖 host、Contract Mock loopback、真实 daemon loopback、session contract。

## 5. 测试现状

### 5.1 intg 基线（`181c99b6b`）

| 项目 | 结果 | 说明 |
|---|---|---|
| build / typecheck / module boundaries | PASS | `npm run build`、`npm run check:module-boundaries` |
| host conformance | 72/72 PASS | 含真实 daemon loopback |
| GUI unit | 2948 PASS / 16 FAIL | macOS 本机；15 条 `playwright-cache`（macOS 缺 `dpkg`，且测试引用已删除的 `gate-gui.yml`）+ 1 条 `agents-declared-errors` |
| acceptance | 27/31 PASS | 4 条失败见下 |

### 5.2 acceptance 4 条失败

1. `real-daemon 1:1 chat happy path`：测试自己用 `conversations.list { from: 'user:<短名>' }`，后端已要求 stable uid（`TARGET_UNRESOLVED`）。不是 GUI 发送路径的问题。
2. `Contract Mock feed and notifications`：`toSidebar` 找不到稳定的“返回”按钮，点击超时。新 shell 的返回按钮位置/可见性变了，测试 locator 需要更新；可能是测试 drift，也可能是 shell 的稳定性问题，待复现。
3. `org.create`：断言 `restoreRequests = 2`，实际 1。orgfs minimal 后恢复语义变成一次 folder restore，测试仍按旧的两调用期望。
4. `folder restore partial unknown`：期望“已确认 0/2 项恢复”，实际“状态未确认”。文案/批次语义变了，测试未更新。

### 5.3 未测

- 真实登录（OIDC/BetterAuth）：UNKNOWN。BetterAuth 侧结论是登录入口不变、GUI 不改 `auth.*`；但本轮没有连真实 auth 服务跑浏览器登录。
- Magpie / `user.provider.*` 真实联调：UNKNOWN/BLOCKED，取决于本机 Magpie 是否可用。
- P1/P2 分支的独立 CI：UNKNOWN，两条分支没有 PR。
- P3 修复头的全量 GUI 与 build：PR 正文标 BLOCKED（共享测试锁）。
- 原生壳、手机、真机：不在本轮。

## 6. 证据与复现

```bash
# 版本
git rev-parse dev intg/gui-rework feat/gui-rework-p1 feat/gui-rework-p2 feat/gui-rework-p3

# 方法面
uv run --no-project --python 3.12 python - <<'PY'
import json
o=json.load(open('contract/daemon-request/openapi.json'))
ms=o['x-mobe-methods']
http=[p for p in o['paths'] if p.startswith('/daemon/request/')]
print(len(ms), len(http), len(ms)-len(http))
PY

# GUI 门
cd gui
npm run check:module-boundaries
npm run typecheck
npm run build
npm run test:host-conformance
npx vitest run --maxWorkers=2 --exclude tests/agents-second-browser.test.mjs
npm run test:acceptance
```

## 7. 结论

- 前端：**代码基本完成，但未集成**。P1/P2 缺 PR；P3 #532 已合 intg；`intg` 有 F/C/P4/P5/P3；`dev` 是旧 GUI。
- 后端：W1 方法完整；33 个 W2/W4 方法只有声明；`agent.model.*`/`doctor.model-catalog` 已实现但 GUI 未接；`identity.users.add` 没有调用方。
- 接线：127/160 有调用方；真正要补的只有 5 个方法，其余是 legacy/有意不接。
- 最大风险不是“方法不够”，而是 **P1–P3 未合入 intg、intg 未同步 dev**，以及验收测试仍在用旧契约（stable uid、orgfs restore、shell locator）。

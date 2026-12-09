# `agent.provider.*` 与模型凭据旧入口退役方案

状态：owner 2026-12-08 已定 §5 全部 4 个问题，裁定原文见 §1。实施按 §4 顺序排在 #347（S2）合入之后；§3.2 第 8 项的实施细节已由协调者 2026-12-08 定。

本文回答协调者 2026-12-08 的要求：给出 `agent.provider.*` 这组 daemon 方法的退役方案，包括替代方法、GUI 改法和
Contract-Impact。事实以 `intg/magpie-c` `a0f7941c04`（`dev` `6b502332fa` 之上）为准。文中“待核”标出未实测、只读代码得出的判断。

## 1. 依据

- [provider-magpie 设计](provider-magpie-2026-11-27.md) §1，owner 已定：
  - 第 6 条：mobe 不再按 agent 保存原生登录文件，`agent.provider.login`、`agent.provider.logout`、`agent.provider.default` 移除。
  - 第 7 条：mobe 不保存任何模型 Key，`agent.secret.provider-configure`、`agent.secret.provider-test` 移除，启动时不再下发 Key。非模型服务的 Key 不在本线范围。
  - 第 8 条：agent 只拿占位符，本机 agent 共用 Magpie 里的全部账号和模型，不按 agent 授权。
  - 第 13 条：命令行上的 `mobe agent provider` 不再保留；按 agent 授权 Key 和轮换 Key 的功能取消。
  - 第 20 条：原生登录、原生凭据读取和按 agent 保存的登录材料全部删除；daemon 不自动读取、复制或删除旧文件，重新录入只写迁移文档。
- 施工计划 D1/D3 行，协调者 2026-12-04 裁定：旧 `agent.provider.*`、`agent.secret.provider-configure/provider-test`、native 登录与旧模型凭据封存随新启动路径原子替换；验收必须证明 CLI、IPC、HTTP、catalog、兼容路由与生成物里的旧入口都已删除。
- 协调者 2026-12-08：C1 不动这组方法和 GUI 调用；退役方案报协调者，由协调者请 owner 批。
- owner 2026-12-08 对 §5 四个问题的裁定（经协调者转达，原文）：
  - 问题 1：「一并退役（auth.list/allow/revoke/status、agent.secret.provider-*、grant-key、agent secret provider-write 全部）」
  - 问题 2：「agent cell 创建时可以没有 harness（空 cell，不需要模型）；往 agent cell 里加 harness 成员时才必须同时给 harness 类型与逻辑模型（绑定挂在 member 上，agent.model.configure 已按 member）」；方案措辞改为「加 harness 成员时必须绑定；无绑定成员启动拒绝（MODEL_CONFIGURATION_INCOMPLETE）」。
  - 问题 3：「复用 MODEL_CONFIGURATION_INCOMPLETE，data 带 nextSteps」
  - 问题 4：「接受：升级后已有但无模型绑定的 harness 成员一律拒绝启动，用户按迁移指南给成员配置模型；agent cell 本身不受影响；daemon 不自动推断绑定。」
- 协调者 2026-12-08 对 §3.2 第 8 项实施细节的裁定：缺 `modelConfiguration` 报 `INVALID_ARGUMENT`；保留 create-on-start，`agent.start` 新建时透传 `modelConfiguration` 并走同一条校验路径，PAC 派单带逻辑模型；`agent.create` 顶层 `provider`/`model` 与 agent 记录上的旧 vendor 字段随本变更删除、不留兼容；与 #347 的对齐由本变更在 #347 合入后做；空 agent cell 的影响在实施时用测试实证。

## 2. 现状

### 2.1 要退役的 daemon 方法

全部 `http_exposed=True`（GUI 可调）。

| 组 | 方法 | owner | CLI 入口 | GUI 调用方 |
|---|---|---|---|---|
| 原生登录 | `agent.provider.login` | `daemon.agents` | `mobe agent provider login` | `features/agents/impl/detail/CredentialsTab.tsx`、`features/agents/impl/api/{index,client}.ts`、`features/agents/impl/AgentForm.tsx`、`pages/ContactsPage.tsx`、`features/agent-provider/impl/login-files.ts` |
| | `agent.provider.logout` | `daemon.agents` | `mobe agent provider logout` | `CredentialsTab.tsx`、`features/agents/impl/api/*` |
| | `agent.provider.default` | `daemon.agents` | `mobe agent provider default` | `features/agents/impl/api/{index,client}.ts` |
| | `agent.provider.auth.list` | `daemon.agents` | 无 | `features/connections/shared-credentials-api.ts`、`features/agent-provider/impl/native-auth.tsx`、`pages/ContactsPage.tsx`、`app/capabilities.tsx` |
| 按 agent 授权 | `agent.provider.allow` | `daemon.provider-keys` | `mobe agent provider allow` | 无 |
| | `agent.provider.revoke` | `daemon.provider-keys` | `mobe agent provider revoke` | 无 |
| | `agent.provider.status` | `daemon.provider-keys` | `mobe agent provider status` | 无 |
| 模型连接条目 | `agent.secret.provider-configure` | `daemon.agent.secret` | 无（`setup` 路由） | `shared-credentials-api.ts` |
| | `agent.secret.provider-test` | `daemon.agent.secret` | 无（`setup` 探测） | `shared-credentials-api.ts` |
| | `agent.secret.provider-write` | `daemon.agent.secret` | `mobe agent secret provider-write` | `shared-credentials-api.ts`、`features/connections/credentials-view-model.ts`、`features/model/impl/model-key-save-adapter.ts` |
| | `agent.secret.provider-list` | `daemon.agent.secret` | 无 | `shared-credentials-api.ts`、`ContactsPage.tsx`、`features/agents/impl/{AgentForm,AgentDetail}.tsx` |

`mobe agent provider grant-key` 不调用上表方法，它用 `agent.secret.grant` 把 `source=user-provider` 条目授给多个 agent，
属于同一类按 agent 授权，一起退役。设计第 6、7 条只点名了其中 5 个方法；其余 6 个（`auth.list`、`allow`、`revoke`、
`status`、`provider-write`、`provider-list`）由第 8、13 条覆盖，这里明确列出；owner 2026-12-08 已定一并退役（§5 问题 1）。

### 2.2 启动路径里还在用的旧逻辑

`src/mobe/core/runtime/agent/home/environment.py` 中，agent 没有逻辑模型绑定（`model_execution is None`）时仍走旧路径：

- Claude 的私有原生根（`prepare_legacy_claude_native_root`）与四个 harness 的原生登录捕获（`capture_native_auth_launch`）；
- 把已解析的密钥授权（含 `source=user-provider`、`default-claude` 与 `agent-shared` 的模型凭据）注入子进程环境；
- `workerProxy` 路由代理（C2 删除）。

有绑定时走 D3（#281 已合入 `dev`）的网关路径：只写网关地址、逻辑模型和占位符，并合并 `NO_PROXY/no_proxy`。

### 2.3 替代方已到位的程度

- 账号与 Key：`user.provider.list/login/logout` 及 `login.status/cancel/callback` 已由 D1/C1 改为调用 Magpie；CLI 为 `mobe provider`（`intg/magpie-c`）。
- 绑定：`agent.model.configure/status/cancel` 已在 `dev`。#347（S2：logical schemaVersion 2、显式 `agent.create` 模型配置）仍为 WIP、未合入。
- GUI：`gui/src` 里还没有任何 `user.provider.*` 或 `agent.model.*` 的调用方；G2（账号页）与 G3（模型配置面板）随 S3 交付，排在 S2 之后。

### 2.4 `agent.create` 与成员、绑定的现状（2026-12-08 核实）

事实读自 `intg/magpie-c` `a0f7941c04` 与 #347 head `c700dd7020`（基 `8ddde25b5f`，是 `a0f7941c04` 的祖先）；只读代码，未跑。

- 不带 `harness` 的 `agent.create` 现在不产生空 cell：`core/domain/cells/runtime/agents.py` 的 `agent_cell_spec` 给每个托管 agent（非外部托管、非用户 agent）的 cell 放一个 `agent.uri` 的 harness 成员，没有 kind 和 model。
- 带 `harness` 的 `agent.create`（`agents_admin/registry_ops.py`）先 `_refuse_if_running`，再 `_ensure_agent`：在 agent 记录上写 harness 能力事实和旧的 `provider`/`model` 字段，并准备 agent home。它**不拉起** worker。拉起只在 `agent.start`：`agent_start/orchestrator.py` 的 `_start_claimed_member` 先调 `agent.create`（带 harness），再调 `lifecycle.start`。PAC worker 启动经 `_ensure_agent` 建 agent。
- handler 读 `params.get("member")`，但参数声明里没有 `member`。`_ensure_agent` 的事实总是写在 agent 自己的记录上，不按 member 分。
- `agent.model.configure` 按 member 绑定：`member` 缺省为 `agent.uri`；目标 member 必须已经以 harness 角色在 cell 结构里，否则 `MODEL_CONFIGURATION_CONFLICT`（`cell-intent-mismatch`，见 `model_binding/configure/cell.py`）。
- 启动准入 `model_binding/admission.py` 的 `select()` 按 member（`launch_member_name`）读绑定。没有绑定时返回 `None`，启动随后走 §2.2 的旧路径。
- `agent.cell.update` 可以经 `members` 与 `cell.members.<ref>` 加 harness 成员，kind 和 model 都可以不给。
- #347 在 `agent.create` 上加可选参数 `modelConfiguration`（`model`、`harness`∈{pi, claude, codex}、`mode`、可选 `operationId`）：
  - 在建 agent（带 harness 时也包括 `_ensure_agent`）之后，调用 `agent.model.configure`，不传 `member`，所以只绑定缺省成员；
  - 不检查 `modelConfiguration.harness` 是否等于顶层 `harness`；
  - 绑定失败时保留 agent，结果写 `modelConfiguration.state=failed` 与 `error`，用同一 `operationId` 可以重试；
  - 结果里仍有 `providerDefault`；S2 只准入 pi/headless。

## 3. 方案

### 3.1 替代关系

| 退役的方法或命令 | 替代 |
|---|---|
| `agent.provider.login/logout`、`mobe agent provider login/logout` | `user.provider.login`（订阅或 Key）/ `user.provider.logout`；`mobe provider login/logout` |
| `agent.provider.auth.list` | `user.provider.list`（账号与 Key 引用）+ `agent.model.status`（某 agent 绑定的逻辑模型） |
| `agent.provider.default`、`mobe agent provider default` | 无默认值：加 harness 成员时必须同时绑定 harness 类型与逻辑模型（`agent.create` 的 `modelConfiguration` 或 `agent.model.configure`，按 member）；无绑定成员启动被拒（`MODEL_CONFIGURATION_INCOMPLETE`）。空 agent cell 不需要模型。见 §3.2 第 8 项与 §5 问题 2 |
| `agent.provider.allow/revoke/status`、`grant-key` | 无替代：第 8 条下所有 agent 共用网关里的全部账号 |
| `agent.secret.provider-configure/test` | `agent.model.configure`（daemon 向网关核对模型 ID）；连通性诊断由 C2 的 doctor 网关检查项提供 |
| `agent.secret.provider-write/list`、`mobe agent secret provider-write` | `user.provider.login`（Key）/ `user.provider.list` |

### 3.2 一次原子变更的内容

按 D3 裁定，下列内容在同一个 PR 里落地，中间版本不出现“方法已删、调用方还在”或“方法还在、启动已不读”的状态：

1. **daemon**：删除上表 11 个方法的声明、handler、例子与 HTTP 路由（`request_catalog/agent/provider.py`、`agent/provider_auth/`、`setup/{routes,probe,specs}.py` 中的对应部分、`ipc/router.py`、`request_http/{app,server}.py` 的特例、`kernel/impl/ipc/client.py` 与 `ipc/server.py` 中只为 `agent.secret.provider-test` 留的取消分支，`request_catalog/migration.py` 的迁移行）。`agents_admin/provider_credential.py`、`provider_key_management/` 与 `provider-default.json` 读写一并删除。
2. **启动**：
   - 按 member 判定：harness 成员的逻辑模型绑定是该成员启动的必要条件。
   - 没有绑定的成员在 admission 阶段被拒（`select()` 不再返回 `None` 走旧路径），不启动 worker，错误里带 `nextSteps: ["mobe agent model configure …"]`。错误码复用 `MODEL_CONFIGURATION_INCOMPLETE`（owner 2026-12-08，§5 问题 3）。
   - 删除原生根、原生登录捕获，以及 `user-provider`、`default-claude` 和模型类 `agent-shared` 授权的解析与注入。
   - 非模型的 `agent-private`、`agent-shared` 密钥照旧注入，这部分不在本线范围（第 7 条）。
3. **磁盘上的旧数据**（第 20 条）：
   - 不读、不迁移、不删除，包括 agent home 里的原生登录文件、`secrets.sqlite` 中的模型类条目、`agent_secret_grants` 中的模型类行，以及 owner store 的 `directory/provider-keys`、`provider-grants`。
   - SQLite 表结构和 `CHECK` 约束不变，以免引入迁移；新写入在 API 层就已没有入口。
   - 待核：删除 `provider_keys` 存储代码之前，逐个列出非模型调用方（施工计划 D1 行要求先核对 `create_user_provider`、字段条件更新和共享封装原语）。目前读到 `org/membership/owner_store.py` 有路由、`harness/codex/launch/validation.py` 有引用，两处的用途都还没有核实。
4. **CLI**：
   - 删除 `mobe agent provider` 全族（含 `grant-key`）和 `mobe agent secret provider-write`。
   - `mobe provider` 现在从 `agent/provider/commands.py` 借用的 `read_owner_secret`、`run_owner_key_request` 和 `OWNER_SECRET_CAP_BYTES` 搬进 `cli/commands/provider/`。这会改变 daemon-request 架构门台账：旧行删除、新行加入，按门的“只减不增”比较时净减。待核：按真实门再跑一遍确认。
5. **GUI**：
   - 删除 `features/agent-provider/`，删除 `CredentialsTab.tsx` 中原生登录的部分，以及 `shared-credentials-api.ts` 与 `model-key-save-adapter.ts` 中的模型连接条目。
   - `ContactsPage.tsx`、`AgentForm.tsx`、`AgentDetail.tsx`、`credentials-view-model.ts`、`app/capabilities.tsx` 与 `dev/mock/{agent-provider,startup-agents}.ts` 中对这些方法的引用一并删除。
   - 入口改到 G2（账号页，`user.provider.*`）和 G3（模型配置，`agent.model.*`）。
   - 前提是 G2、G3 已先合入；否则这次变更会让 GUI 暂时失去配置模型的入口，见 §4。
6. **生成物**：
   - `contract/daemon-request/openapi.json` 用 `dump_daemon_openapi.py` 重生成；GUI 生成客户端与 contract-mock 表用 `generate-reference-client.mjs` 重生成，不手改。
   - `contract/cli/surface.json`、`docs/reference/cli-command-inventory.json` 与安装态清单也用各自的生成器重生成。
7. **文档与契约**：
   - 修改 `contract/identity/{provider-key-methods,agent-secret-store,default-claude-credential,model-service-routing}.md`、`contract/daemon-request/{README,credential-probe}.md`、`docs/reference/daemon-request-agent-methods.md`、`docs/guides/daemon-request-contract-mock.md`、`docs/guides/service-grants-recipient.md`（3b 手工路径若仍引用这些方法）和 `.agents/skills/gui-workflow/SKILL.md`。
   - `contract/e2e/run-hosted-start.py` 与 `run-real-harness-loopback.py` 改为先 `mobe provider login` 再配置绑定。
   - `docs/guides/migration-provider-magpie.md` 增加一节：哪些命令已删除，以及怎样在 Magpie 里重新录入凭据、给每个 agent 配置绑定。
8. **创建与加成员**（owner 2026-12-08，§5 问题 2；现状见 §2.4）：
   - 不带 `harness` 的 `agent.create` 建空 agent cell：`agent_cell_spec` 不再默认放 harness 成员，也不需要模型。它对路由、入口成员、投递、`ps` 和 cell reconcile 的影响在实施时用测试实证，列为 §3.4 验收项（协调者 2026-12-08）。
   - 带 `harness` 的 `agent.create` 必须带 `modelConfiguration`，且 `modelConfiguration.harness` 等于 `harness`；不满足时在建 agent 之前拒绝，错误码 `INVALID_ARGUMENT`（协调者 2026-12-08）。`member` 写进参数声明，并原样传给 `agent.model.configure`。
   - 绑定失败沿用 #347 的部分结果：agent 和成员保留，结果带 `operationId`；该成员在绑定完成前启动被拒（`MODEL_CONFIGURATION_INCOMPLETE`，`nextSteps` 指向用同一 `operationId` 重试 `agent.model.configure`）。
   - `agent.cell.update` 新增 harness 成员时必须同时给 kind 与 model，否则拒绝；成员加入后同样要等绑定完成才能启动。
   - 保留 create-on-start：`agent.start` 新建 agent 时必须透传 `modelConfiguration`，走与 `agent.create` 同一条校验路径，不另写一份；PAC 派单随之带逻辑模型，PAC worker 启动（`_ensure_agent`）缺逻辑模型时在建成员前拒绝（协调者 2026-12-08）。
   - `agent.create` 结果删除 `providerDefault` 与 `providerDefaultError`，它们随 `agent.provider.default` 退役。
   - `agent.create` 顶层的 `provider`/`model`，以及 `_ensure_agent` 写到 agent 记录上的同名旧 vendor 字段，随本变更删除，不留兼容（协调者 2026-12-08）。
   - 与 #347 对齐由本变更在 #347 合入后做，不要求 S2 线改（协调者 2026-12-08）。对齐项：
     1. `member` 写进 `agent.create` 参数声明，并原样传给 `agent.model.configure`；
     2. 带 `harness` 时 `modelConfiguration` 必填，且 `modelConfiguration.harness` 等于 `harness`，否则 `INVALID_ARGUMENT`；
     3. 删除结果里的 `providerDefault`、`providerDefaultError`；
     4. 删除顶层 `provider`/`model` 参数；
     5. `agent.start` 透传 `modelConfiguration`，复用第 2 项的校验。

### 3.3 Contract-Impact

这次变更删除公开方法、HTTP 路由、CLI 命令和 JSON 字段，属于不兼容变更，契约文件在同一 PR 内同步，PR 正文写：

`Contract-Impact: 退役 agent.provider.{login,logout,default,auth.list,allow,revoke,status} 与 agent.secret.provider-{configure,test,write,list}（owner 2026-11-27 第 6、7、8、13、20 条；owner 2026-12-08 对本方案 §5 的裁定）；agent.create 删除 provider/model 参数与 providerDefault/providerDefaultError 结果字段，带 harness 时必须给 modelConfiguration；替代为 user.provider.* 与 agent.model.*；openapi、GUI 客户端、contract-mock、CLI surface 与清单已按生成器重生成。`

错误码：退役方法独有的错误码只从声明里消失，不从 `FROZEN_CODES` 删除；冻结集不改。

### 3.4 验收（先红后绿）

- 生成物负例：openapi、GUI 生成客户端、contract-mock、CLI surface 中出现上表任一方法或命令即红。
- 启动负例：
  - 同时存在旧原生登录文件、`user-provider` 授权和 `default-claude` 授权的 agent，在没有绑定时被拒，且不读这些文件和行；
  - 有绑定时 argv、env 与 IPC 中都没有真实 Key；
  - 非模型 `agent-private` 密钥仍然注入。
- 创建与成员负例：
  - 不带 `harness` 的 `agent.create` 成功，cell 没有 harness 成员，结果里没有 `providerDefault`；
  - 带 `harness`、不带 `modelConfiguration`，或两处 harness 不一致的 `agent.create` 被拒，且没有建 agent；
  - `member` 指定的成员得到绑定，缺省成员不受影响；
  - 无绑定成员的启动被拒为 `MODEL_CONFIGURATION_INCOMPLETE`，`data.nextSteps` 非空；
  - `agent.cell.update` 加 harness 成员却不给 kind 与 model 时被拒；
  - `agent.start` 新建 agent 时缺 `modelConfiguration` 被拒为 `INVALID_ARGUMENT`，与 `agent.create` 走同一校验函数；
  - `agent.create` 的参数声明里没有 `provider`、`model`，agent 记录里也不再写这两个字段。
- 空 agent cell 实证：路由、入口成员、投递、`ps` 和 cell reconcile 各有测试，覆盖没有 harness 成员的 agent cell。
- GUI：typecheck 与 `check:module-boundaries` 通过；G2、G3 页面在预览和正式两种宿主下都能进入；`check_gui_request_paths`、`check_gui_mock_source` 的清单只减不增。
- 真实 harness：沿用 D3 的四个 harness 与 DeepSeek 场景重跑首轮和恢复；Agy 维持明确拒绝。未跑的项写 UNKNOWN 或 BLOCKED。

## 4. 顺序

1. #347（S2）合入 `dev`。
2. S3 的 G2、G3 合入，GUI 有 `user.provider.*` 与 `agent.model.*` 的入口。
3. 本退役变更（§3.2 全部内容）作为一个 PR，由本线主写；GUI 调用方的删除由 S3 线复核。
4. W1 迁移指南补充“重新录入与绑定”一节，与第 3 步同片。

C2（`workerProxy`、teleport 凭据迁移、doctor 旧检查）不依赖本方案，可以先行。

合入 dev 的前置条件（协调者裁定，2026-12-09）：KP-391 必须先解决。routine 协调者只按 `launch.model` 的逻辑模型建 agent、绑定后启动，daemon 不再调用 `resolve("fast")`。所以 routine 默认的 `launch: {tier: fast}` 在档位到逻辑模型的映射落地前会被拒绝，这是用户可见的回归。合入前二选一：
- 映射落地；
- routine 默认改为逻辑模型。

协调者在合入时检查。协调者经 configure 服务在进程内绑定，不经 `agent.model.configure` 方法：方法准入只为传输层调用方而设，不接受进程内来源。

## 5. owner 决定的问题（2026-12-08 全部已定）

1. **退役范围**：除设计第 6、7 条点名的 5 个方法外，`agent.provider.auth.list/allow/revoke/status`、`agent.secret.provider-write/list`、`mobe agent provider grant-key` 与 `mobe agent secret provider-write` 是否按第 8、13 条一并退役。建议：一并退役。**已定（owner 2026-12-08）：一并退役。**
2. **新建 agent 的默认模型**：`agent.provider.default` 当前给 CLI、lifecycle 和 PAC 创建的 agent 提供默认凭据。退役后有两种做法：
   - A：创建时必须显式给出逻辑模型（S2 的 `agent.create` 模型配置），PAC 派单也要给。
   - B：daemon 另设“新 agent 的默认逻辑模型”（不含 Key）。

   B 是新的公开设置，需要另行设计。建议 A；若 PAC 不能随本方案一起改，则选 B 并另立一片。

   **已定（owner 2026-12-08）：都不是。** agent cell 创建时可以没有 harness（空 cell，不需要模型）；往 agent cell 里加 harness 成员时，必须同时给 harness 类型与逻辑模型，绑定挂在 member 上；无绑定成员启动被拒（`MODEL_CONFIGURATION_INCOMPLETE`）。落实见 §3.2 第 8 项。
3. **无绑定 agent 的启动错误码**：复用 `MODEL_CONFIGURATION_INCOMPLETE`（现用于 `agent.destroy` 与 model 例子），还是新增一个冻结码。建议复用，`data` 带 `nextSteps`。**已定（owner 2026-12-08）：复用 `MODEL_CONFIGURATION_INCOMPLETE`，`data` 带 `nextSteps`。**
4. **升级后的已有 agent**：没有绑定的 agent 一律拒绝启动，直到用户配置绑定；不自动生成绑定（第 20 条禁止读取旧凭据来推断）。请确认可以接受这一中断。**已定（owner 2026-12-08）：接受。** 升级后已有但无模型绑定的 harness 成员一律拒绝启动，用户按迁移指南给成员配置模型；agent cell 本身不受影响；daemon 不自动推断绑定。

# `agent.provider.*` 与模型凭据旧入口退役方案（草案）

状态：草案，2026-12-08。owner 2026-12-08 已定 §5 问题 1、3；其余问题定之前不改代码、不改契约。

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

## 3. 方案

### 3.1 替代关系

| 退役的方法或命令 | 替代 |
|---|---|
| `agent.provider.login/logout`、`mobe agent provider login/logout` | `user.provider.login`（订阅或 Key）/ `user.provider.logout`；`mobe provider login/logout` |
| `agent.provider.auth.list` | `user.provider.list`（账号与 Key 引用）+ `agent.model.status`（某 agent 绑定的逻辑模型） |
| `agent.provider.default`、`mobe agent provider default` | 新建 agent 时显式给模型（S2 的 `agent.create` 模型配置）。PAC 与 CLI 创建目前依赖这个默认值，见 §5 问题 2 |
| `agent.provider.allow/revoke/status`、`grant-key` | 无替代：第 8 条下所有 agent 共用网关里的全部账号 |
| `agent.secret.provider-configure/test` | `agent.model.configure`（daemon 向网关核对模型 ID）；连通性诊断由 C2 的 doctor 网关检查项提供 |
| `agent.secret.provider-write/list`、`mobe agent secret provider-write` | `user.provider.login`（Key）/ `user.provider.list` |

### 3.2 一次原子变更的内容

按 D3 裁定，下列内容在同一个 PR 里落地，中间版本不出现“方法已删、调用方还在”或“方法还在、启动已不读”的状态：

1. **daemon**：删除上表 11 个方法的声明、handler、例子与 HTTP 路由（`request_catalog/agent/provider.py`、`agent/provider_auth/`、`setup/{routes,probe,specs}.py` 中的对应部分、`ipc/router.py`、`request_http/{app,server}.py` 的特例、`kernel/impl/ipc/client.py` 与 `ipc/server.py` 中只为 `agent.secret.provider-test` 留的取消分支，`request_catalog/migration.py` 的迁移行）。`agents_admin/provider_credential.py`、`provider_key_management/` 与 `provider-default.json` 读写一并删除。
2. **启动**：
   - 逻辑模型绑定成为启动的必要条件。
   - 没有绑定的 agent 在 admission 阶段被拒，不启动 worker，错误里带 `nextSteps: ["mobe agent model configure …"]`。错误码复用 `MODEL_CONFIGURATION_INCOMPLETE`（owner 2026-12-08，§5 问题 3）。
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

### 3.3 Contract-Impact

这次变更删除公开方法、HTTP 路由、CLI 命令和 JSON 字段，属于不兼容变更，契约文件在同一 PR 内同步，PR 正文写：

`Contract-Impact: 退役 agent.provider.{login,logout,default,auth.list,allow,revoke,status} 与 agent.secret.provider-{configure,test,write,list}（owner 2026-11-27 第 6、7、8、13、20 条；本方案获批日期）；替代为 user.provider.* 与 agent.model.*；openapi、GUI 客户端、contract-mock、CLI surface 与清单已按生成器重生成。`

错误码：退役方法独有的错误码只从声明里消失，不从 `FROZEN_CODES` 删除；冻结集不改。

### 3.4 验收（先红后绿）

- 生成物负例：openapi、GUI 生成客户端、contract-mock、CLI surface 中出现上表任一方法或命令即红。
- 启动负例：
  - 同时存在旧原生登录文件、`user-provider` 授权和 `default-claude` 授权的 agent，在没有绑定时被拒，且不读这些文件和行；
  - 有绑定时 argv、env 与 IPC 中都没有真实 Key；
  - 非模型 `agent-private` 密钥仍然注入。
- GUI：typecheck 与 `check:module-boundaries` 通过；G2、G3 页面在预览和正式两种宿主下都能进入；`check_gui_request_paths`、`check_gui_mock_source` 的清单只减不增。
- 真实 harness：沿用 D3 的四个 harness 与 DeepSeek 场景重跑首轮和恢复；Agy 维持明确拒绝。未跑的项写 UNKNOWN 或 BLOCKED。

## 4. 顺序

1. #347（S2）合入 `dev`。
2. S3 的 G2、G3 合入，GUI 有 `user.provider.*` 与 `agent.model.*` 的入口。
3. 本退役变更（§3.2 全部内容）作为一个 PR，由本线主写；GUI 调用方的删除由 S3 线复核。
4. W1 迁移指南补充“重新录入与绑定”一节，与第 3 步同片。

C2（`workerProxy`、teleport 凭据迁移、doctor 旧检查）不依赖本方案，可以先行。

## 5. 请 owner 决定

1. **退役范围**：除设计第 6、7 条点名的 5 个方法外，`agent.provider.auth.list/allow/revoke/status`、`agent.secret.provider-write/list`、`mobe agent provider grant-key` 与 `mobe agent secret provider-write` 是否按第 8、13 条一并退役。建议：一并退役。**已定（owner 2026-12-08）：一并退役。**
2. **新建 agent 的默认模型**：`agent.provider.default` 当前给 CLI、lifecycle 和 PAC 创建的 agent 提供默认凭据。退役后有两种做法：
   - A：创建时必须显式给出逻辑模型（S2 的 `agent.create` 模型配置），PAC 派单也要给。
   - B：daemon 另设“新 agent 的默认逻辑模型”（不含 Key）。

   B 是新的公开设置，需要另行设计。建议 A；若 PAC 不能随本方案一起改，则选 B 并另立一片。
3. **无绑定 agent 的启动错误码**：复用 `MODEL_CONFIGURATION_INCOMPLETE`（现用于 `agent.destroy` 与 model 例子），还是新增一个冻结码。建议复用，`data` 带 `nextSteps`。**已定（owner 2026-12-08）：复用 `MODEL_CONFIGURATION_INCOMPLETE`，`data` 带 `nextSteps`。**
4. **升级后的已有 agent**：没有绑定的 agent 一律拒绝启动，直到用户配置绑定；不自动生成绑定（第 20 条禁止读取旧凭据来推断）。请确认可以接受这一中断。

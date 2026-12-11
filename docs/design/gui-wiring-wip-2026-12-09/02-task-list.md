# 任务清单：接线、契约跟随、测试与验收

> 历史快照。各项的当前状态、接手分工与实施顺序见 [04 执行蓝本](04-kickoff.md)。

> 2026-12-09 owner 决定后，执行口径以 [04-kickoff.md](04-kickoff.md) 为准。WIR-1/2/5/6/7 归 GUI 重构线；WIR-4、ACC、TST-1/2/4/5、wheel、declared-only 归本线。

## 1. 范围边界

我们做：**把新 GUI 的页面端口接到 generated client + 真 daemon，并完成验收**。

我们不做：

- P1/P2/P3 的视图、样式、交互和原型（linyilun 线）；
- 33 个 declared-only 方法的 daemon 实现；
- BetterAuth issuer 的部署；
- 旧 GUI 的任何新功能。

改文件边界：优先 `gui/src/features/*/impl/**`（端口/控制器）、`gui/src/app/capabilities.tsx`、`gui/src/app/routes/*.tsx` 的 port/availability 部分；不改视图组件、`styles/`、`components/`、页面结构。

## 2. P0：先把 intg 变成完整的集成基线

| ID | 任务 | 现状 | 完成标准 | 依赖 |
|---|---|---|---|---|
| INT-1 | 合 P3 #532 到 `intg/gui-rework` | **已合**（2026-12-09） | intg 上 org/contacts 已是新页面 | linyilun/owner |
| INT-2 | 给 P1 开 PR 并合入 intg | `feat/gui-rework-p1` @ `83a698a39b`，无 PR | P1 合入，intg 对话页换成 ChatView | linyilun |
| INT-3 | 给 P2 开 PR 并合入 intg | `feat/gui-rework-p2` @ `5eda1ed569`，无 PR | P2 合入，intg Agent 页面不再是 placeholder | linyilun |
| INT-4 | 把 `dev@cebd9156a` 同步进 intg | intg 基于 `8096ec97f`，落后 150 个提交 | 同步提交；`gui/` 10 个、`contract/` 28 个差异文件处理完；`session.turn.refresh` 按 dev 删除；OpenAPI/client/contract.generated 重生成 | INT-1..3 |
| INT-5 | 重跑基线并记录 | — | typecheck、module boundaries、build、host conformance、GUI unit、acceptance 结果写回 PR | INT-4 |

同步注意：dev 自 `8096ec97f` 以来只有 10 个 GUI 文件变化，但其中 3 个在 rework 里已删除，会出现 modify/delete 冲突；Allen 实测同步共 9 处冲突。契约的 28 个文件里 org/orgfs 相关改动最多，生成物必须重跑生成器，不手改。

## 3. P0/P1：接线缺口

| ID | 方法/页面 | 现状 | 动作 | 完成标准 |
|---|---|---|---|---|
| WIR-1 | `identity.users.add` | 没有调用方；P1 只接 `identity.users.list` 做显示名 | 先定产品：通讯录/成员面板是否要“新增本地用户”。要，就在 P3 通讯录或 P1 人面板加端口和入口；不要，就在文档里写明 not offered | 有入口则 Contract Mock + 真 daemon 双入口通过；无入口则 UI 不渲染且文档登记 |
| WIR-2 | `agent.model.configure/status/cancel` + `doctor.model-catalog` | P2 `model-binding.ts` 声明了端口，但 `createModelBindingPorts` 返回 `{}`；intg 契约还是旧 `authKind/connectionRef` | 等 #350 的新契约进 intg/dev；把 `listModels/readMember/configureMember` 接到 generated client；模型选择器按 catalog 决定是否渲染 | 新建/编辑 Agent 能选模型；真实 daemon 配置成功；结果未知不重试；Contract Mock 双入口 |
| WIR-3 | declared-only 的 33 个方法 | GUI 已在 Contract Mock 下使用；真实 daemon 会 `METHOD_NOT_FOUND` | 逐页验证“不可用”而不是假成功：feed、notifications、avatar、profile、device.list、daemon.restart、autoupdate.history、recap、read state、title、find、library | 真实 daemon 下这些入口隐藏或显示不可用；无 2xx 伪造 |
| WIR-4 | legacy 方法 | `agent.provider.*`、`agent.secret.provider-*`、firstRun、`orgfs` 结构原语、`org.execute`、`adapter.status`、`progress.list` 未接 | **删除**（Allen 2026-12-09）：先做去向审计，owner 批准删除范围后按 family 删除；删除 PR 同步 `contract/` 并写 Contract-Impact | 审计不是终点；获批方法从契约/CLI/测试/生成物移除 |
| WIR-5 | P1 新 conversation surface | P1 `ports.ts` 已接 `find`、`unread.list`、`read.mark`、`title.set`、recap、`identity.users.list` | 在 P1 合入后逐项用真 daemon 验证；重点：`conversations.find` 的 target 形式、read state 的 messageId、recap 的声明层 | 1:1 与群聊都能打开/已读/改名/recap 预览；真 daemon 通过 |
| WIR-6 | P3 org surface | P3 #532 已接 `org.*`、`orgfs` 读、成员移除、子组织 | 验证无接收人 `org.invite`（#527）、`org.join` 的 `MEMBER_CONFLICT`/`INVITE_CONSUMED`、成员预览、子组织两步删除 | 真实 daemon 双账号邀请/兑换通过；错误码文案正确 |
| WIR-7 | `user.provider.*` provider Key 页 | P4 已接 `user.provider.list/login/status/callback/cancel/logout` | 真实 Magpie 联调；无 Magpie 时记录 BLOCKED | 订阅登录/Key 导入/删除在真实网关通过，或明确 BLOCKED |
| WIR-8 | 设备页 declared-only | P4 已接 `user.device.list`、`daemon.restart`、`autoupdate.history` | 真实 daemon 下验证不可用，Contract Mock 下验证页面 | 不崩溃、不假成功；重启入口按 catalog 隐藏 |
| WIR-9 | catalog gate 与错误文案 | 端口构造已用 `accessRefusal`/`canCall`；文案仍有缺口 | 补 `agent.start` 10 个新错误码；补 `org.invite`/`org.join` 新错误码；检查所有不可用文案 | 声明的错误码都有专门文案，无通用兜底；UI 不暴露诊断 |

### WIR-2 的 10 个 `agent.start` 错误码

```text
INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
TERMINAL_STILL_FINISHING
TERMINAL_HOST_UNAVAILABLE
TERMINAL_SOCKET_PATH_TOO_LONG
RESUME_AGENT_RESTORE_FAILED
RESUME_SESSION_NOT_FOUND
STRICT_RESUME_FAILED
MODEL_CONFIGURATION_INCOMPLETE
MODEL_CONFIGURATION_CONFLICT
MODEL_CONFIGURATION_INVALID
```

## 4. P0：契约跟随

| ID | 任务 | 触发 | 动作 |
|---|---|---|---|
| CON-1 | `agent.start` 新错误码文案 | 已触发 | 在 `agent-writes.ts` 的 `START_DECLARED_ERROR_TEXT` 补齐 10 条；测试从红到绿 |
| CON-2 | `org.invite` 无接收人 | #527 `feat/userless-invite`（OPEN，base dev） | #527 合入后，dev/intg 的 `org.invite` 只传 `{org}`；GUI 按新结果形状、`MEMBER_CONFLICT`、`INVITE_CONSUMED` 更新；#520 是同一方向的 GUI 修复，可参考 |
| CON-3 | stable UID | user cell UC07/UC11 已合入 dev | GUI 走 session，不自己传 `from`；测试/验收里所有 `from: user:<短名>` 改成 stable uid；不要为旧地址加兼容 |
| CON-4 | 生成物同步 | 每次契约变化 | `openapi.json`、`client/generated/*`、`dev/contract-mock/contract.generated.json` 用生成器重跑；`client:reference:check` 通过 |

## 5. P1：测试、CI 与发版冒烟

| ID | 任务 | 现状 | 完成标准 |
|---|---|---|---|
| TST-1 | `playwright-cache` 存量失败 | 本机 macOS 15 条（缺 `dpkg` + 测试引用已删除的 `gate-gui.yml`）；P3 PR 的环境 3 条 | 测试跟随当前 CI 结构（`gate.yml`）或删除失效断言；CI 环境 0 失败 |
| TST-2 | 1:1 chat 验收 stable UID | 测试用 `from: user:<短名>`，daemon 返回 `TARGET_UNRESOLVED` | 用绑定 UID 重写测试；GUI 发送/接收/历史/已读真实通过 |
| TST-3 | org restore 验收 | 期望两次 restore、旧批次文案；orgfs minimal 后是一次 folder restore + 新文案 | 按当前 `orgfs.restore` 语义重写断言；真实 daemon 通过 |
| TST-4 | feed 验收 locator | `toSidebar` 点不到稳定的“返回”按钮 | 按新 shell 的 `ShellBackButton`/`data-shell-page` 更新 locator；双尺寸通过 |
| TST-5 | GUI unit 是否进 CI | 当前 CI 不跑 GUI 单元测试（`gate.yml` 只跑 pytest） | owner 决定；若进，先把存量失败清零并加 job；若不进，登记理由 |
| TST-6 | wheel 安装冒烟 | 未做 | 构建 wheel，干净 venv 安装，`mobe gui --json` 启动，接真实 daemon，主流程跑通 |

## 6. P0：真 daemon 验收矩阵

每条都要记录命令、提交、结果，PASS/FAIL/BLOCKED 三态，不用 skip 冒充。

| ID | 流程 | 关键方法 | 现状 |
|---|---|---|---|
| ACC-1 | 登录/登出/重登 | `auth.login.begin`、`auth.operation.*`、`auth.relogin`、`auth.logout`、`onboarding.status` | UNKNOWN（需真实 auth 服务） |
| ACC-2 | 组织创建/邀请/加入/成员/文件 | `org.create`、`org.invite`、`org.join`、`org.remove`、`org.network`、`orgfs.*` 读 | 部分 PASS（旧 GUI / P3 场景）；#527 后重跑 |
| ACC-3 | Agent 创建/编辑/启动/停止/删除/模型绑定 | `agent.create`、`agent.cell.get/update`、`agent.start/stop/destroy`、`agent.model.*` | 部分 PASS（agent.create 丢响应）；model 绑定 UNKNOWN |
| ACC-4 | 1:1 与会话 | `conversations.find/list/history`、`message.send/query`、`conversations.read.mark/unread.list` | 群聊 PASS；1:1 被测试 stable uid 卡住 |
| ACC-5 | 设备/provider Key/平台接入 | `user.device.list`、`daemon.restart`、`user.provider.*`、`adapter.*` | 平台接入 PASS；provider UNKNOWN；设备 declared-only |
| ACC-6 | declared-only 不可用 | 33 个方法 | 待逐页验证 |

## 7. 完成定义

- `intg` 含 P1/P2/P3 + dev 同步；`dev` 可按计划合入。
- typecheck、module boundaries、build、host conformance 全绿；GUI unit 0 新增失败；acceptance 主流程 PASS 或明确 BLOCKED。
- 5 个真实缺口有结论：`identity.users.add`（接或明确 not offered）、`agent.model.*` + `doctor.model-catalog`（接或 BLOCKED）、legacy 方法 disposition。
- 安装 wheel 的 `mobe gui` 在真实 daemon 上跑通登录、组织、Agent、会话；证据写进 PR。

# 用户旅程：外部用户能加入服务群 — 代码功能检查（2026-12-15）

> 原始清单：`C:\Users\Lenovo\Downloads\用户旅程-外部用户能加入服务群-1215.md`
>
> 本报告只做“Agent 阅读代码”的静态功能检查，不代表安装包、真实双账号、真实模型回复或真实网络已经通过验收。

## 1. 固定信息

| 项目 | 记录 |
| --- | --- |
| 检查日期 | 2026-12-15 |
| 被测版本 | mobe 0.5.6.1 本地快照（`VERSION` = `0.5.6.1`，快照 commit `9dc1c1d`；上游标签 `v0.5.6.1` = `3f16a551`） |
| 检查方式 | 阅读 `src/mobe/`、`gui/src/`、验收测试及相关设计/审计记录 |
| 范围 | 原始清单 01–21，包含管理员路径（16A）和接待 Agent 路径（16B） |
| 关键结论 | **核心目标当前不支持完整通过。** 01–12 大部分有代码路径但存在部分缺口；13–21 在“跨账号进入服务群并向群内 Agent 提问”这个目标场景上被跨 owner 群聊和成员管理边界阻断。 |

## 2. 总体结论

- 组织邀请链接、加入组织、已有组织切换、普通 Agent 私聊、同 owner 群内 @ 提及和 Agent 回复等**单 owner / 本机路径**已有代码实现。
- 本旅程要求的关键链路是：**外部账号（另一个 owner）通过管理员或接待 Agent 被加入指定的服务群，然后在群内 @ 服务 Agent 并获得回复**。
- 当前版本的群聊实现明确限定为**单机、单 owner**：
  - 群的创建者必须是当前 owner；
  - 群成员只能是当前 owner 的用户身份和当前 owner 在本机的 Agent；
  - 其他 owner 的用户或 Agent 会被 `conversations.create` / `conversations.members.add` 以 `UNSUPPORTED_TARGET` 拒绝；
  - 只有群 owner（manager）能管理成员，普通 Agent 成员不是 manager，不能拉人。
- 因此 16A、16B、17、18 在目标场景下不能通过；19–21 的“同群 @ 提及与回复”能力本身存在，但目标跨账号服务群无法建立/加入。

## 3. 逐项检查结果

状态含义：`支持` = 代码路径存在；`部分` = 只有部分路径或存在关键缺口；`不支持` = 目标场景下当前代码没有相应能力。

| 编号 | 检查项 | 代码结论 | 依据与说明 |
| --- | --- | --- | --- |
| 01 | 下载 mobe | 部分 | 仓库有 macOS / Linux / Windows 桌面打包与发布脚本、安装脚本和发布附件说明；下载页本身不在本仓库，实际下载链接和安装包可打开性未由此检查验证。 |
| 02 | 安装并启动 | 支持（代码路径） | `clients/native/` 原生壳、`install.sh` / `install.ps1`、启动前服务初始化与 `mobe gui` 启动路径存在。真机首装/重开仍需按打包说明单独验收。 |
| 03 | 注册 | 部分 | GUI 只负责发起授权并打开外部身份服务授权页；`AccountProgressPanel` 文案为“请在浏览器完成登录或注册”，仓库内没有注册资料填写和验证逻辑，注册能力依赖外部身份服务。 |
| 04 | 登录 | 支持 | 账号授权、状态读取、登录进度、取消/重试和最终状态确认路径存在。 |
| 05 | 准备运行工具 | 部分 | 首次设置卡列出 Codex、Claude Code、Pi、Antigravity 四种引擎及 API key / 账号登录方式，并有设备就绪检查；选择本身不安装工具、不保存密钥、不判定已连接，实际配置需跳转设备页。 |
| 06 | 接入运行工具 | 支持（依赖真实凭据） | 设备页有模型服务商 Key / 账号授权入口，Agent 创建和编辑支持 harness / model 绑定与启动配置；实际是否接入成功取决于真实服务商凭据和运行环境。 |
| 07 | 发出首问（无需组织） | 部分 | 普通 Agent 私聊可通过目标选择器和 `message.send` 发送；**内置 mobe 助手不可用**：`MobeCard` 的发送回调固定上报“和 mobe 对话”不可用，源码注释明确其没有会话目录地址。 |
| 08 | 核对首答 | 部分 | 普通 Agent 私聊有发送、历史读取、回复展示，`gui/tests/acceptance/chat/chat-daemon.acceptance.mjs` 覆盖真实 daemon 的 1:1 收发与回复；内置 mobe 助手无发送能力，因此内置路径不能通过。 |
| 09 | 获取邀请 / 确认找谁进群 | 部分 | 组织所有者可生成组织邀请链接（`org.invite`）；代码中没有“服务群”“接待 Agent”的专门对象、标记或查询入口，服务群名、私聊对象和群内服务 Agent 只能依赖人工说明。 |
| 10 | 输入组织邀请链接 | 部分 | 组织对话框可粘贴邀请链接并调用 `org.join`，随后按步骤显示进度并刷新组织列表；但 `joinByLink` 是直接调用加入，**没有加入前解析/展示组织名并让用户确认的步骤**。 |
| 11 | 新成员加入 | 部分 | 跨账号加入组织本身有代码和既有测试路径，加入后可在组织列表看到组织；但缺少“核对组织名后确认加入”，且加入组织不会自动进入任何服务群（当前也没有服务群模型）。 |
| 12 | 已有成员切换 | 支持 | `org.list` 返回多个组织，组织切换器可切换 GUI 查看的组织；`live-source` 明确切换只改 GUI 本地 `currentOrgId`，不要求重新加入组织。 |
| 13 | 找到接待对象并打开私聊 | 部分 | 接待对象是 Agent 时，可从通讯录/新对话打开可投递 Agent 私聊；接待对象是管理员（人）时，通讯录的 `message` 对 `person` 直接上报“成员私聊”不可用，不能打开可发送私聊。 |
| 14 | 私聊申请说清要加入的群 | 部分 | 普通 Agent 私聊可以发送文本；管理员人人私聊路径没有可用发送入口。跨账号 Agent 收发的完整链路也未作为已验收能力。 |
| 15 | 核对申请人和群名 | 部分 | 管理员核对路径依赖管理员收到人的私聊消息，当前 GUI 人人私聊不可用；接待 Agent 路径没有结构化的入群申请/审批流程，只是自然语言私聊。 |
| 16A | 管理员拉人 | 不支持 | `resolve_member` 明确拒绝另一个 owner 的用户（`UNSUPPORTED_TARGET`）；`conversations.members.add` 还要求调用者是群 manager（只有群创建者 owner 是 manager）。 |
| 16B | 接待 Agent 拉人 | 不支持 | `conversations.members.add` 要求 `member.manager == true`，普通 Agent 成员不是 manager，会被 `CALLER_NOT_AUTHORIZED` 拒绝；同时跨 owner 成员同样被 `UNSUPPORTED_TARGET` 拒绝。代码中没有接待 Agent 自动加人的角色/权限。 |
| 17 | 找到新增群聊 | 不支持（目标跨账号场景） | 群文档属于创建者 owner 的 chat space；其他 owner 的用户不能成为群成员，也不能在自己的最近会话中看到该群。同 owner 的群列表/最近会话能力存在。 |
| 18 | 核对群和成员 | 不支持（目标跨账号场景） | 同上；同 owner 群可以读群名和成员列表。 |
| 19 | 选中服务 Agent（@ 提及） | 部分 | 同 owner 群内群输入框支持 `@` 候选、选中并发送 mentions，测试覆盖提及成员和 Agent；目标跨账号服务群无法到达，因此本旅程不能完成。 |
| 20 | 发送现场问题 | 部分 | 同 owner 群内 `conversations.post` 支持带 mentions 的群消息并落群文档；跨账号服务群不存在/无权访问。 |
| 21 | 核对回复者和内容 | 部分 | 同 owner 群内被 @ 的 Agent 会被唤醒并通过群回复路径回帖，GUI 展示回复作者与引用；目标跨账号服务群不可用，无法满足本旅程。 |

## 4. 关键代码依据

### 4.1 群成员只允许当前 owner 和本机 Agent

- `src/mobe/core/app/application/messaging/inbox_surface/groups/members.py:94-106`：
  - 非当前 owner 的 `user:` 地址返回 `UNSUPPORTED_TARGET`（`a member of another owner cannot join this round`）；
  - 非当前 owner 的 Agent 地址同样返回 `UNSUPPORTED_TARGET`。
- 设计记录 `docs/design/conversation-implementation-plan-2026-11-17.md:303,492` 明确：
  - 本轮不含跨 owner 的共享文档；
  - 先做单个 owner 内的群聊，跨 owner 群聊在评估之后另做。
- 设计/审计记录 `docs/design/gui-prototype-journey-actions-2026-12-12.md:83-88` 也把“入组织再进群”标为部分，并记录“跨账号入群未提供”。

### 4.2 只有群 owner 能加成员，Agent 不能拉人

- `src/mobe/core/app/application/messaging/inbox_surface/groups/requests.py:227-233`：`conversations.create` 要求调用者等于当前 owner。
- `requests.py:250-262`：创建群时只有 owner 被写入 `manager=True`，其余成员为普通成员。
- `requests.py:280-295`：`conversations.members.add` 要求调用者是群成员且 `member.manager` 为真，否则返回 `CALLER_NOT_AUTHORIZED`。
- GUI 的 `use-group-panel.ts` 也只在 `canManageMembers === true` 时显示“添加成员”，并对跨 owner 目标识别为 `UNSUPPORTED_TARGET`。

### 4.3 管理员（人）私聊当前不可用

- `gui/src/features/account/impl/contacts/use-contacts-controller.ts:146-150`：联系人行的 `kind === 'person'` 时直接 `unavailable('成员私聊')`，不进入聊天页。
- 真实环境审计 `docs/design/gui-demo-audit-2026-12-11/run.md:127` 记录：两个账号各自给对方发消息后进入聊天页，但两个页面均无消息输入框，发送步骤受阻。

### 4.4 组织邀请加入缺少加入前确认

- `gui/src/features/org/impl/domain/live-source.ts:651-662`：`joinByLink` 直接调用 `api.join(link)`，成功后回调步骤并刷新列表，没有预览组织名或二次确认。
- `gui/src/features/org/impl/entry/OrgDialogView.tsx:71-104`：表单只有输入框和提交按钮，加入结果在完成后显示，未见加入前组织核对界面。

### 4.5 内置 mobe 助手没有可用发送出口

- `gui/src/features/chat/impl/recents/MobeCard.tsx:1-46`：文件头明确内置助手没有会话目录地址；发送按钮 `onSend={() => unavailable('和 mobe 对话')}`。
- `gui/src/app/first-use/FirstUseSetupCard.tsx:101-109`：没有启动端口时提示 `ASSISTANT_IDENTITY_MISSING`。
- 因此 07–08 只能通过“其他可用 Agent”路径通过，不能通过“个人助手（内置 mobe）”路径。

### 4.6 同 owner 路径已有测试覆盖

- `gui/tests/acceptance/chat/chat-daemon.acceptance.mjs`：真实 daemon 的 1:1 发送、回复、历史读取。
- `gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs` / `group-daemon-admin.acceptance.mjs`：群列表、群消息、回复、成员管理（均为同 owner 本机场景）。
- `gui/tests/chat-channels/group-mention.test.tsx`：群内 `@` 提及候选与 `mentions` 发送。

## 5. 未验证范围

- 未运行真实双账号、真实网络（Tailcat / relay）和真实模型回复的端到端旅程。
- 未验证真实安装包首装、注册验证、服务商凭据/授权页面和实际服务群配置。
- 未验证 0.5.6.1 之后提交是否改变上述边界；本报告只针对快照版本 0.5.6.1。

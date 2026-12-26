# 25　从页面点进去，到底能办成什么

当前状态：未实现

状态行指自动核查机制。以下观察在 `dev@a512278fd7ea949c7a09f8ffe28123322c58e299` 完成。#1596 只加测试与报告。这里补足[前一轮规则比较](24-rules.md)最后一步。**代码进入正式构建、存在访问入口、某人有权操作、最后确实生效，四件事要逐级判断。** 建议先读两条用户路径，再看总量。

**更新**　[第 29 篇](29-controls.md)追完下述 24 条待核命令的当前证据，另有 8 条对照。新增请求、仅有代码、改版决定、未触发的条件、尚需实机验证的结果请按[命令编号](control-review.csv)查。

**后续**　[#1455 的新建群聊标签](26-recheck.md)使原验收在寻找输入框时超时。改变仓库外定位后复验仍能创建、加人、读回，与 A23 的边界一致。

## 群主能添加，就能移除吗

在本轮仓库的群聊管理验收里，从真实浏览器打开群，展开对象面板，看到和 `conversations.get` 一致的成员。点“添加成员”，选候选人，点“添加”，浏览器发送一次 M088 `conversations.members.add`，可独立查到新成员。随后对照移除。

| 项 | 对象或位置 | 观察 | 判断 |
| --- | --- | --- | --- |
| A23 | C070 · M090 | 客户端里能找到 `conversations.members.remove`，方法已进构建。这个成员面板的浏览器断言要求“移除”按钮数为零。用例经 IPC 移除、加回，重开面板显示随之改变 | 按这个场景只能说页面能读到移除结果。还要决定谁可以从该页移除成员。不能把别处的“移除成员”算作这个按钮 |

定位于 `gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs:346–395`，请求实现于 `gui/src/features/chat-channels/impl/group/group-admin.ts:318–329`。对应[第 23 篇](23-observations.md)的 daemon 专项实际通过。M090 的这次页面请求数为零。Agent 编辑器也有同名按钮，`gui/src/features/agents/impl/edit/use-agent-edit-controller.ts:937` 修改的是运行成员草稿。按中文按钮名或调用函数名匹配会把两件事混在一起。这里没有穷举所有群角色和页面。

## 用户点 Agent 的凭据，能给这个 Agent 授权吗

在隔离 home 加载合成登录记录后，经 `agent.create` 建立测试 Agent。从通讯录点进该对象。实际挂载的页签为“资料库”和“设置”。从“设置”找到“凭据”一栏，点“网关账号”，来到设备的“本机模型账号”，此时请求 `user.provider.list`、`user.provider.catalog`。隔离网关未就绪，两者均返回 `SERVICE_UNAVAILABLE`。另经 IPC 读 M056 `agent.secret.list`，结果为空列表。本路径观察不到给这个 Agent 列出、授予或撤销的网页请求。**网关可用且存在账号时具体能否从其他页面继续，未验证。**

| 项 | 对象或位置 | 观察 | 判断 |
| --- | --- | --- | --- |
| A24 | C092、C093、C095、C096、C103、C104、C187、C205、C206 | 九条命令都有网页客户端包装。其中六条初判为有对应请求线索，三条初判部分或相近。对照实际路由与调用关系未定位到挂载消费 | 应由页面负责人确认现有入口、适用角色或保留接口的理由。待核对的九项均已列在[逐条表](rules.csv)末尾的分层列 |

复查顺序如下。

1. 从 `gui/src/features/agents/impl/panel/AgentPanelView.tsx:80` 追 `onOpenCredential`，到 `gui/src/app/routes/agents.tsx:302`，目的地为设备 `provider-keys`。
2. `gui/src/features/agents/impl/api/client.ts:53–79` 的 `HANDLER_OF` 和 `withPresentHandlers` 把有对应客户端方法的动作留在接口对象里。`impl/api/secret-keys/index.ts` 中有独立的授权列表、增加和撤销调用，`impl/api/index.ts:637–788` 中还有设备盘点、原生登录、默认提供者和工作流等包装。保留函数只保证取得该对象的消费者可以尝试调用。
3. 在 `gui/src` 排除生成与开发目录，按十个包装名与 `useAgentProviderStatus` 搜引用。查到 `providerStatus` 在 `use-agent-directory.ts:129` 的读取，未找到挂载这个读取 hook 的现行页面。该文件第 12–14 行还明确写过，运行页签从未挂载，任务列表与 home 盘点的读取 hook 被删除，保留端口。没有把手写注释单独作为现状依据。动态按键访问和不同角色都是复核边界。
4. 作为对照，模型配置 M045 在 `gui/src/features/agents/impl/edit/model/publication.ts:102–127` 能继续追到 `configureMember` 的使用。不能把所有包装器都判成没人用。此处也没有用真实模型账号做发布验收。

```sh
rg -n '\b(listGrants|defaultProvider|providerStatus|allowProvider|revokeProvider|loginNative|listRoutines|routineStatus|listWorkflows|homeCensus|useAgentProviderStatus)\b' gui/src \
  --glob '!**/dev/**' --glob '!**/generated/**'
```

## 反方向也会漏，网页能改显示名，CLI 有同一个操作吗

M239 `user.profile.get`、M240 `user.profile.set` 没有找到同义 CLI 主操作。在用户设置里，这个动作有完整的冲突处理和结果复核。不能仅从 CLI 生成用户能力清单，更不能用网络 profile 充当个人资料。另见 [A15](02-findings.md)。

从网页“我的账号 → 用户设置 → 显示名称”开始，使用测试登录前提对照。输入框为 `#user-settings-display-name`，点表单“保存”。每次均另走本机 IPC 读资料，比对显示名与数字修订。使用不同的虚构名字，以下以甲、乙、丙代称。

| 场景 | 页面与请求 | 持久结果 |
| --- | --- | --- |
| 有测试 home，未提交登录记录 | 测试启动器给身份和从设置读身份两种都观察到 403 `CALLER_NOT_AUTHORIZED`、显示名称读取失败，输入框不存在 | 直接 IPC 也拒绝 |
| 增加测试登录，保存甲 | 初读修订 1，网页只写一次，200 | 读到甲和修订 2 |
| 网页准备改成丙，另一个调用先改成乙 | 在点保存前，另经 IPC 以修订 2 写入乙。网页携旧修订只写一次，409 `PROFILE_REVISION_CONFLICT`。看到“名字已在别处修改”，输入框自动更新为乙 | IPC 读到乙和修订 3。停止网页宿主和 daemon，在同一目录重启，再从设置和 IPC 均读到乙和修订 3 |
| 新目录，第一次写甲时中断 IPC 回答 | 页面收到 503 `DAEMON_DISCONNECTED`，随后只读一次，`user.profile.get` 为 200。输入框显示甲。观察期只见一次 `set` | IPC 读到甲和修订 2。重启并重开表单，两处仍读到同一个结果 |

**复验配方。** 所用临时驱动放在仓库外。步骤可以用 `gui/tests/acceptance/support` 的 `withRoot`、`prepareRoot` 和 `prepareDaemonHome` 重建。登录组采用与[第 11 篇](11-followup.md)相同的 `commit_login(home, 1)` 合成记录，移除子进程的 `MOBE_USER_ID`。`startRealDaemon` 使用已准备的 home。丢回复组只在第一次启动时设置 `throughProxy: true` 及 `dropMethod: 'user.profile.set'`。`startActualGui` 选 daemon，由 Chromium 打开，拒绝越过宿主来源的浏览器访问。冲突组用 `ipcCall` 传 `displayName` 与 `expectedRevision`。重启时保留目录、关闭代理、禁用再次准备 home。设备设置对照另用同样的登录夹具，网关指向不可用的回环端点。未用真实登录、远端账号或真实密钥，第二个写入方是同机直接调用。

查 `src/mobe/core/edge/api/request_catalog/account/__init__.py:80–95`、`gui/src/features/account/impl/settings/profile-apis.ts:65–92`、`gui/src/features/account/impl/settings/use-user-settings-controller.ts:44,193`。本例分别确认了前置身份、写操作不自动重试、冲突和结果未知需要读回。建议将这四项列为修改类操作的最小用例。

## 构建后再扫一遍能解决吗

实测正式构建后，144 个有网页代码线索的非占位方法，全都至少有一处能在主产物回指源码。**A23、A24 仍会被这种检查判作有代码。** 更严格的产物核对有助于排除只出现在开发环境的代码，仍然无法单凭产物确定人能点到。此结论限本批。

在 `gui/` 中先 `npm run build`。在相同目录通过 Vite 8.3.5 的 `build` 以 `mode: 'production'`、`write: false` 再做两次内存构建，分别用 `sourcemap: false` 和 `sourcemap: 'hidden'`。核对常规输出，以及两次内存构建的 JavaScript 文件名和逐字节 SHA-256。两份脚本均一致。没有往发布物添加映射文件。

| 文件 | SHA-256 |
| --- | --- |
| `assets/main-CqL-g8sO.js` | `991828560919cc62d8ea0cdab11c0da9709d4c9866775ea05b2a9e97287336c1` |
| `dev-tools/tools-BfUTHmzF.js` | `7929950dfe30aa0e523c982ded1ee1c285fd3596537520131bc2e03c04f9fda2` |

只计主脚本。按 `@jridgewell/trace-mapping` 的 `eachMapping` 解出文件名、行、列，校验映射内该源文件内容与工作树逐字节一致，按[第 24 篇](24-rules.md)的方法名、分类、文件、行做存在性对照。页表末尾三列提供各方法计数。仅命中同一行可能来自本行的其他表达式，缺映射也可能源自构建转换。此检验不能当执行探针。

| 去除占位后 | 源码位置 | 能回指同一原始行 |
| --- | ---: | ---: |
| 直接调用 | 148 | 148 |
| 属性或签名引用 | 238 | 238 |
| 字符串 | 375 | 344 |

## 70 条“有对应请求线索”怎样再分

按主方法查[页面采样](page-evidence.csv)，按操作查[规则表](rules.csv)末四列。以任何一次页面见过任一主方法作为最松的请求证据。**41 条**在多版样本里见过主方法，里面也会有 T09 的通用错误或页面打开时的查询。**21 条**只有代码线索，仍缺实点路径。另有 **6 条**只追到 Agent 客户端接口，**1 条**群面板明确无移除按钮，**1 条**因确认前提变化正确阻止了发送。这些数加总为 70，不能把 41 条算作已通过用户验收。

全部 228 个公开动作按同一规则统计，58 条见过主请求，24 条仅有代码待验，9 条只追到上述接口，1 条群移除、1 条阻止启动，21 条主方法只有 HTTP 声明或未找到页面消费，65 条主方法没有 HTTP，49 条无主方法。与初判的关系是两种观察角度，按编号交叉核查，不能相加。建议先复盘 A24 和 A23，再决定哪些要进入首轮 CI 的防回退名单。

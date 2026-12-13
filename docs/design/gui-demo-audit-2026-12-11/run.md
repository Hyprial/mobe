# 浏览器点击记录 · 2026-12-11（北京时间）

12 月 11 日历史回执。后续变更见[12 月 13 日增测](dev-feed.md)，尤其是建群、动态、通知与网络代理。

## 取样和复跑

| 对象 | 固定版本 | 实际运行方式 |
|---|---|---|
| 原型 | #272，`c0cac268e88e8848f2f6e7f5d15f19b2afeab723` | 打开 `docs/design/user-journey/prototype/current.html`，SHA-256 为 `3484b56d58e5faaecff0b1322d04da12fc899964a97fe66abac395d1f017c9e7`。各角色使用隔离 Chrome 页面，原型可离线运行。 |
| 第一轮源码 GUI | dev，`8a7129c838ec9393146e1ccdb633581a8f970b66` | macOS arm64、Chrome、Playwright。源码构建 GUI，源码 CLI 与 daemon 使用一次性 home。常规浏览器套件依仓库 helper 使用 reference-abi，测试创建的主体仅用于隔离环境。Mock 与 daemon 分开运行。 |
| 双主体补测 | dev，`e666059adf2ea4aa287345fab026eb80578dcff8`（#618、#619） | 重新运行整套浏览器验收。两个已有 staging 主体用于双方操作；首次登录使用空 profile。下文单独标出产品浏览器、独立 IPC 及有测试主体的隔离套件。 |
| 组织加入修订后 | dev，`057dce8f6a7ca90fff13d5ac7f94f7fbe9ca4501`（#615） | 两席组织与 ACL、建群、私聊及带旧消息的退出重登，详见下文。 |
| 请求层迁移后 | dev，`530ab13099aad436221bf53f0b9ebf8bb9a6c2eb`（含 #621、#624） | 纯 dev 工作树重新构建，按实际点击、请求及独立读取复验。 |
| 较早的安装包 | 各次 wheel 的 sourceCommit 和摘要见 #601、#604、#605、#612 | 仅用于各行注明的安装态验收。 |

在原型检出的工作树中执行以下命令。Playwright 模块须能启动本机 Chrome。smoke 默认启动其配套 Chromium；本轮使用本机 Chrome，遇到的复制分支差异见下表。

```sh
git fetch origin refs/pull/272/head
git worktree add --detach ../gui-prototype-audit c0cac268e88e8848f2f6e7f5d15f19b2afeab723
cd ../gui-prototype-audit
PLAYWRIGHT_CHANNEL=chrome node docs/design/user-journey/prototype/membership.cjs
node docs/design/user-journey/prototype/smoke.cjs
```

在 dev 工作树运行下列命令。浏览器使用公开的 GUI 入口，测试通过 IPC 建立隔离样本或作独立读回。两端身份、成员端口替身、受控模型和正式厂商身份有不同的验证范围。

```sh
uv sync --locked --extra test
npm --prefix gui ci
npm --prefix gui run build
node --test --test-concurrency=2 gui/tests/acceptance/{agents,chat,org,feed,shell}/*.acceptance.mjs
```

## 原型浏览器回执

| 路径 | 点击与观察 |
|---|---|
| Alice / Writer | 加入或创建组织 → Writer → 对象面板 → 编辑；改变组织归属 → 检查 → 发布 → 刷新，个人归属仍为小周。添加 Writer 到群后 4 人变为 5 人，重新打开不可重复添加。`writerMembership` PASS。 |
| 小周 / 新 Agent | 从小周视角新增 Agent，创建、刷新、重开编辑仍为小周所有。`memberAgentOwnership` PASS。 |
| 群内与群外读者 | 群内小周点帖下“评论”、输入、发送，再从帖子回原群读到原文。群外小周打开同一帖子、尝试查看原群与续写，页面明确提示受限且无输入框。`groupMemberReply`、`feedReader` PASS。 |
| 复制、跨角色落地与收藏 | Alice 分享小结、点立即查看、再点分享。原 smoke 等“分享链接”文本框超时。原型代码在复制成功时直接关框；本轮改用临时空白页实际粘贴，仅接受指向本轮 HTML 和帖子的链接。小周打开同帖，点赞、收藏，重载后重新选“我的收藏”仍找到它。桌面 1440 和窄屏 390 两轮均通过，页面错误均为 0。此次仅调整观察方式。 |
| 通知到平台接入 | 桌面和窄屏原型均点击「通知 → 全部」，再点需要重新授权的条目。两端都进入「实验室服务器 · 平台接入」，显示「添加平台接入」。真实 daemon 的铃铛隐藏见 #608。 |
| 其他入口 | 打开“我的账号 → 用户设置”、顶部通知、设备菜单“设备：MacBook”和“新建 → 新建群聊”；从“新建 → 创建 Agent”依次点成员、消息流向和运行。设备菜单显示本机与远端设备分别进入设置的按钮。 |

## dev 浏览器回执

构建通过。通配符实际收集 **39 项：37 通过，2 失败，0 跳过**。其中含 Contract Mock 用例，以及断言“不支持”时应隐藏入口的用例。生命周期脚本显式报告一个 Mock 空会话组合 NOT_RUN；测试框架 skip 计数不表达该内部组合。

| 脚本或路径 | 观测 |
|---|---|
| [建 Agent](../../../gui/tests/acceptance/agents/agent-create-loss.acceptance.mjs) | G6 丢一次 IPC 回复，写请求 1 次；从通讯录、刷新和独立 IPC 找回。 |
| 编辑 Cell → 成员 → 消息流向 → 运行 | 真实页面显示入口 harness、空连接“只在 mobe 里回复”、工作目录和网关账号。新增第二个 harness 草稿，点“添加连接”，分别选“完成后交给”“需要帮助时问”，两次起点和终点均不同。“完成”后显示连接行。此次没有提交运行任务，缺少目标成员收件证据。 |
| [单聊与群聊](../../../gui/tests/acceptance/chat) | 单聊历史 ID 一致、掉回执找回和 daemon 重启恢复通过。群聊管理和群聊操作共 6 项通过，覆盖真实建群、加成员、无效成员拒绝、丢回执找回、群发与引用、键盘建群和窄屏返回。 |
| [动态与通知](../../../gui/tests/acceptance/feed) · [其余 20 项](../../../gui/tests/acceptance/shell/remaining-unavailable.acceptance.mjs) | Mock 两个宽度可浏览；真实 daemon 的 13 项逐一拒绝 IPC，桌面和窄屏均无对应业务请求。点击聊天引用后保留原会话。其他 20 项为 declared-only，账号、设备、Agent 与群聊页面未向这些方法发请求；可用方法的正例请求出现。 |
| [组织与通讯录](../../../gui/tests/acceptance/org) | 创建后名册显示所有者，重复创建返回同一 space，子组织预览及确认删除通过。本机网络不可用时生成邀请显示失败；成员端口替身返回链接。文件页读到 2 份文档，移除预览被拒、错误邀请被拒；掉应答不重复创建，列表读取失败后可重新读取。 |
| [平台解绑](../../../gui/tests/acceptance/agents/lark-unbind.acceptance.mjs) · [设置读取](../../../gui/tests/acceptance/shell/settings.acceptance.mjs) | 解绑覆盖正常、丢应答后空绑定、仍是原绑定、显式重试、第三者接管共 5 种结果。设置在 daemon 与 Mock 均点击打开账号区。 |
| [开发模式热更新](../../../gui/tests/acceptance/shell/live-source.acceptance.mjs) | 两项 FAIL：`gui dev` 和 `gui --live-source` 改源码后，“新建热更”按钮在 10 秒内未出现。同套件中正常 daemon 开发工具路径通过。此次记录超时现象，尚未归因。 |

## 逐角色验证仍缺的条件

完整注册需要新的 staging 主体；完整平台授权与实际投递需要可控外部应用、可收消息的成员和目标会话。跨设备权限需同一资源的 owner、普通成员、只读成员与未授权主体分别读写。具体未覆盖项保留在各模块行。#601、#604、#605、#612 是既有安装态证据，不能替代本次提交上的重测。

### 补测回执

- **登录**：在相同 dev 提交编译 Rust 原生扩展，创建空的 staging profile，启动 GUI、点击登录，浏览器显示设备授权码。另用候选包重复此步骤也到达授权码。首轮两次均在批准之前结束；12 月 11 日的 dev 的复测见下文「登录与重登」。初次仅同步 Python 依赖的源码环境因缺原生扩展而未启动，通过独立构建排除了环境阻塞。见 #601。
- **设备与平台**：点设备列表的本机设置、平台接入、添加平台接入。观察到 `adapter.list` HTTP 200；对话框显示飞书、“创建新应用 / 使用已有应用”、名称和开始添加。未向外部平台提交。见 #509。

- **Cell 连接发布**：两次真实编辑、发布和 IPC 独立读回均得到 r2，详见 [Agent](agents.md)。运行 `uv run --locked pytest -q tests/daemon/cells/actor/test_routing.py`，9 passed。
- **OrgFS**：在相同源码、已构建原生扩展的环境执行 `uv run --no-sync pytest -q tests/daemon/orgfs/contracts/test_orgfs_acl_gate.py tests/daemon/orgfs/contracts/multinode/test_remote_admission.py`，26 passed、1 xfailed。首次在缺原生扩展的环境运行失败。飞书外部收件因缺专用测试 App 与接收会话仍 BLOCKED。新账号注册缺受管注册入口。
- 核对远端 dev 已到 80c048c40。相对实测提交 8a7129c83 的新增合并为致谢文档 #616；上述运行记录保留实际提交。

### 双主体权限

dev `e666059ad`（#618、#619），两个 staging profile 分别运行源码 GUI 和原生 daemon。Zenoh 使用显式回环连接，发现和转发关闭。两端 `onboarding.status` 均为 authenticated，`org.list` 对同一组织分别返回 owner 和 member。分别点击「新建 → 邀请成员 → 成员 → 文件」，两席文件面板可见、均无操作按钮。参见 #532、#604、#617。

| 独立 daemon 操作（同一文件） | 实测回执 |
|---|---|
| A 调用 `orgfs.create` 建一次性空间、`orgfs.write/read` 写入并读回初值 | 初值相符；B 此时读取返回 `unknown-space`。 |
| A 对 B 的规范用户 URI 调用 `orgfs.invite(mode=ro)`；B 调用 `orgfs.join/read/write` | B 加入成功并读到初值，写返回 `not-a-member`；A 没有读到拟写的新值。 |
| A 在同一空间将 B 改授 rw；B 加入并写同一路径 | B 的 `orgfs.join` 成功，能读旧值和写新值，A 独立读取与新值相符。 |
| A 调用 `orgfs.remove_member`；B 再写同一路径 | 写返回 `not-a-member`，A 确认文件保留撤权前的值。 |

同一 dev 运行 Cell 路由、投递组合及 OrgFS 契约测试，57 passed、1 xfailed。已知 xfail 是离线成员在得知降权前写入，重连后该写入仍被接受（`test_writes_of_a_member_demoted_while_apart_do_not_change_the_owner[state]`）。

### 真实 Cell 的两个标签

dev `e666059ad`，已登录的隔离 GUI，设备模型清单返回 200。通过「新建 → 创建 Agent」添加 Claude Code 成员，再进编辑页给自身成员配置相同受管模型。在「成员」指定自身为入口，在「消息流向」分别添加“完成后交给”和“需要帮助时问”，两条连接的目标均为第二成员。点「检查并发布 → 发布」，浏览器收到 `agent.cell.update`、`agent.model.configure` 200。独立 `agent.cell.get` 显示 Cell active，入口正确，两条连接均存在。#541 · #605 · #612 · #617。

| 实际操作 | 发送与接收证据 | 结论 |
|---|---|---|
| 从通讯录给该 Agent 发消息，请它回复随机标记并完成本轮 | `message.send` 200；原聊天页面和独立 `conversations.history` 均有用户原文、不同作者的精确标记回复。 | 入口 Agent 的模型回合通过。 |
| 保持 done 连接，在回合结束后读取 `agent.cell.get` | Agent 已 idle，两个成员投影均为 missing/running=false，completedWork=0，无终态记录。 | 未观察到第二成员接力；配置和入口回复无法证明自动交接。 |
| 在同一会话明确要求通过 ask 将带另一标记的问题交给第二成员 | 界面发送 200。最终历史中实际回复者仍是入口 Agent，回复说明无法交接；两轮后没有第二作者的目标回执。 | 该 GUI 配置下的求助旅程未达成。无法凭聊天文本判定故障发生在哪层。 |

运行时对 `outcome=done` 直接结算；只有 `outcome=next` 且带标签时才按连接选取下一跳。见[终态处理](../../../src/mobe/core/app/composition/cell_delivery/headless.py)与[路由规则](../../../src/mobe/core/domain/cells/actor/routing.py)。Python worker 的终态协议焦点测试另有 7 项通过，本次真实聊天使用 Claude Code。

### 当前 dev 的其他点击与失败

- **群聊**。同组织两主体都已认证。邀请者先点「新建群聊」，候选仅 4 个 Agent。再去通讯录新增另一主体，`identity.users.add/list` 200；回到建群页，候选变成 5 个。选中与对方用户标识精确相符的一行，输入名称，点击创建，`conversations.create` 返回 403 `CALLER_NOT_AUTHORIZED`。另建一轮只选自己的测试 Agent，同样返回 403。两轮均未产生可到达另一席的群。本 dev 的独立群聊创建契约测试 19 项通过，明确将另一 owner 的目标列为不支持；本次 staging 两轮在调用者授权阶段已被拒绝。#557 · #617。
- **原型群聊**。在 #272 原型分别用 1440 和 390 宽度进入设计评审群，输入 @，候选显示两名 Agent 和一名人类成员；实际选择 Research、Code 后发送，能在群内定位本条正文。两种宽度都能看到「总结新消息」及卡片上的「＋ 标签」。
- **账号与设备**。两份已有 home 在12 月 11 日的 dev 均为 authenticated。另从空 profile 点击登录并使用既有 staging 测试会话批准，两轮都观察到匹配本次请求的 HTTP 200；一次在原窗口看到 shell，重载后未能确认仍为同一主体。补跑中读取未就绪的 settings 文件提前结束，另一次授权页未出现可点击的批准按钮。这些是早期尝试；其后已取得同一空 profile 的绑定、原窗与重载证据，见下节。用户设置实际点过深色、浅色、跟随系统，重载后跟随系统偏好和模拟深色保持。设备 → 模型服务商 Key 可见「添加」，`user.provider.list` 返回 200；未提交或移除外部凭据。#508 · #509 · #558 · #601。
- **整套浏览器复跑**。在 `e666059ad` 运行本页开头的 5 组命令，39 项中 37 通过、2 失败、0 跳过。L（gui dev）等待 shell 超时，L-plain 等待「新建热更」超时，L-daemon 的 API 文档通过。另用 `CHOKIDAR_USEPOLLING=true` 单独运行 live-source 文件，两个热更用例仍失败、L-daemon 通过。Mock 空会话仍由脚本内部报告 NOT_RUN。

原型的总结门槛另做了正反例。桌面及窄屏的第一条新消息后，「总结新消息」均不可用；补发一条后点击总结，两端均新增一张 Recap。再点新卡的标签按钮，填入测试标签并点「添加 → 分享到动态 → 立即查看」，两端均在目标帖中读到相同标签和帖子标识。与真实 daemon 群内缺少总结和标签操作对照，见 #272、#609。

### 登录与重登

用新的空 profile 启动12 月 11 日的 dev 原生 daemon 和 Chromium。原 GUI 发起设备登录，同一轮 staging 用户和设备请求匹配，批准 HTTP 200。原窗的 `auth.operation.get/onboarding.status` 曾短暂返回 503 `DAEMON_UNAVAILABLE`，随后 `onboarding.status` 返回 200/serving。独立读取 profile 确认发行方与主体匹配；从原窗口「我的账号 → 用户设置 → 账号与登录」读到该用户，重载回到聊天页，再进账号区，身份仍相同。#601 · #617。

从同一窗口点击「退出本机登录」并确认，`auth.logout` 返回 200，origin 相同，聊天内容不可见，状态为 bootstrap。显式点登录，`auth.login.begin` 和 `auth.operation.get` 返回 200。首次重登尝试的授权页未显示批准按钮。等待设备查询冷却后新建一次性 profile 再跑：首次授权与重登均为设备查询 200、相符请求批准 200；退出后在原窗重新发起并等到 serving，原 GUI 内的账号行与退出前完全一致。这一轮未预置旧消息。带旧消息的12 月 11 日的 dev 重登回执见下文；#612、#611 保留此前安装态的历史。

用另一份无登录状态的 Chrome 从 staging 登录页点击「Create an account」，到达同站 `/sign-up`。表单有名字、邮箱、密码、创建账号以及社交登录选项。测试资源只含两个已有主体，本轮在提交新账号之前结束。

### 对象面板与并发编辑

在一次性 profile 的通讯录选择刚创建的测试 Agent，分别执行以下动作。#541 · #617。

| 操作 | 浏览器与独立 daemon 回执 |
|---|---|
| 修改职责 → 检查；另一编辑者用 `expectedRevision=1` 改成不同的职责；原窗发布 | 原窗提示「版本冲突」「cell 已是 r2」，提供刷新与返回修改；独立读取仍为 r2 且保留另一编辑者的内容。 |
| 重命名 → 保存 → 重载通讯录 | 连字符测试名收到 `agent.rename` 200，独立列表和重载后的联系人标签都变为新名。含空格的显示名在两个独立 profile 均收到 500，列表及重载后仍为旧名。 |
| 删除 → 取消；再删除 → 确认 | 第一次取消后独立 `agent.cell.get` 仍能读取该 Cell；第二次确认后，原本含该 Agent 的独立 `agent.list` 返回空。 |

### 组织加入修订后的复验

dev `057dce8f6a7ca90fff13d5ac7f94f7fbe9ca4501` 合入 #615，涉及 `org.join`、转发状态协调和请求错误契约。重新构建 GUI，在相同两个 staging 主体下启动新 GUI 与 daemon。两席各点「新建 → 通讯录 → 成员」：名册均有两人，唯一带「发消息」的成员行打开的个人面板与对方已知账号匹配。各自回通讯录再点「给对方发消息」，均进入 chat，`message.query`、`conversations.list` 返回 200；两个页面均无消息输入框，发送步骤受阻。前一版本 `e666059ad` 在相同入口也未能输入。这里记录人与人单聊，Agent 单聊与建群另有独立回执。

两台 daemon 再次以同一临时空间、同一文件实测权限变更。两次 `orgfs.join` 均成功；ro 可读不可写，改授 rw 后写成功且 owner 读回新值，在线撤权后写被拒、原值保留。在该提交运行 #615 的四个组织加入和协调测试文件，以及 OrgFS 的 ACL 与跨节点准入两个测试文件，共 52 passed、1 xfailed。唯一 xfail 是上文所列离线降权场景。

在同一提交重跑 E2E-025 默认的隔离身份路径，真实 Tailcat sidecar、回环中继、两个一次性 daemon，结果为 `join=4/4 directory=2+2 orgfs=roundtrip orgfetch=neighbors+0 path=tailcat cleanup=clean`。该运行走默认测试身份；上段 ACL 使用两个已绑定的 staging 身份。另跑 OrgFS 树与成员契约 53 项通过。复跑入口为 [E2E-025](../../../contract/e2e/run-tailcat-org-invite-join.py) 和 [OrgFS 契约](../../../tests/daemon/orgfs/contracts)。

在更新后的两端重新点验建群：选已登记的另一主体，点创建；再仅选自己账号的 Agent 作对照，两次均为 403 `CALLER_NOT_AUTHORIZED`。另在一次性 Agent 的对象面板输入中文显示名，保存 500，独立列表和重载后的通讯录仍是原名。以上分别见 #557、#541、#617。

两席还逐个点击组织的概览、成员、子组织、机器、文件和邀请六个页签。所有者的邀请面板有「生成邀请链接」，普通成员的同一面板没有这个按钮。此对照只覆盖 owner 与 member。

在保留的邀请者 profile 重启最新源码 daemon 和浏览器，点击原有会话。此前模型回合的 conversationId、发问与回复两个不同 messageId、回复中的随机标记，以及不同作者全部与原记录一致；独立 `conversations.history` 也读到这两个 ID。此轮复用已登录账号，测的是重启后读回。

同步 #615 后重建共享 GUI，再运行本页五组浏览器验收。执行工作树为文档合并提交 `9903457d7`，其 GUI、产品和契约内容与 `057dce8f6` 相同。39 项中 37 通过、2 失败、0 跳过。这一轮两项失败都是改源码后未在期限内出现「新建热更」；在纯 dev `057dce8f6` 单独重跑同一 live-source 文件仍为 1 通过、2 失败。该文件通过的是开发工具 / API 文档入口。

### 带旧消息的同账号重登

在纯 dev `057dce8f6` 的独立空 profile 上操作。用测试账号批准设备，原 GUI 与 staging 主体匹配。通过本机 daemon 的公开 IPC 为该测试用户和一次性 Agent 准备一条带随机标记的消息；从 GUI 的「最近对话」点击它，记录其 conversationId、messageId 和正文。此次检验历史恢复；模型生成的双作者消息另见上节。

| 同一窗口中的操作 | 实际回执 |
|---|---|
| 从账号菜单退出并确认 | `auth.logout` 200，当前 origin 不变，聊天不可见，`onboarding.status` 为 bootstrap。 |
| 点击登录，使用刚发起的设备请求批准 | `auth.login.begin` 和设备查询均 200，staging 批准返回 200；请求与主体匹配。同一窗口短暂收到 503，随后恢复 serving，设置页可见的账号与退出前一致。 |
| 重载原窗口，从最近对话打开原记录 | 同一 origin、同一会话、同一条消息 ID 和随机正文均匹配。独立 `conversations.history` 在原会话再次读到该 ID。无需 CLI 代为登录。 |

较早一次从空会话点击新建 Agent 的聊天入口未等到预期标题，未产生旧消息。另一次已读到预置消息，在重新授权时设备查询返回 429，`X-Retry-After` 为 598 秒；该次操作停在授权页。以上成功结果来自冷却后从头跑完的一轮。此次没有重制造成 #611 的 socket 中断，也没有新注册测试账号。

### GUI 请求层迁移后的复验

dev `530ab13099aad436221bf53f0b9ebf8bb9a6c2eb` 已合入 #621，#624 另补已知问题文档。本轮在该 SHA 的独立工作树构建 GUI，运行 `uv run --no-sync pytest -q tests/shell/request_http`，225 passed，2 warnings。产品结果另以浏览器和 daemon 读回核对。#617。

| 已操作的入口 | 结果 |
|---|---|
| 最近对话 → 原 Agent 对话 | 重启源码 GUI 后，聊天页找到同一会话、此前模型回合的两条消息和标记，两个作者不同。独立历史返回相同的两个消息 ID。 |
| 两席各点组织的概览、成员、子组织、机器、文件、邀请 | 同一组织的六个页签都能打开；仅 owner 的邀请面板出现「生成邀请链接」。 |
| 两席各从通讯录点另一人的资料，再点「给对方发消息」 | 两边均确认资料属于对方，均到达聊天页；输入框数为 0，无法发送。查询会话和消息均有 200 回执。 |
| 新建群聊，先选另一用户，再以自己的测试 Agent 作对照 | 两次点击创建均返回 403 `CALLER_NOT_AUTHORIZED`。隔离 daemon 的建群正例与这里的 staging 主体条件各自记录。 |

另对照 #272 的 B10 和施工裁定 3。原型分别在 1440、390 宽度打开 Writer 私聊，发送一条带标记的消息，点击该行「回复」，输入草稿后取消引用，草稿仍在。再次选择同一行后发送，引用的消息 ID 与原消息一致，点击引用可定位到原消息。

dev 在同一版本两次启动隔离测试窗口。首次未等到工作台，第二次从「最近对话」打开已有双作者记录的 Agent 私聊，悬停真实回复消息行，输入框可用，回复按钮数为 0；聊天页也无附件、语音按钮或文件选择框。当前[聊天控制器](../../../gui/src/features/chat/impl/controller/use-chat-controller.ts)只在已选中且可发言的群聊传递引用回调。仓库[群聊实测](../../../gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs)实际点击引用、发送并核对独立历史中的目标消息 ID。两种会话的结果不同。#557 · #617。

同一 SHA 重跑本页列出的五组浏览器测试：39 项，37 通过、2 失败、0 跳过。两项失败都在源码热更新，分别为 L（`gui dev`）与 L-plain（`gui --live-source`）；都在编辑后等待「新建热更」超时。同文件中真实 daemon 开发工具页通过。

另用空 profile 保持同一 GUI 窗口，首次设备批准 200，预置带标记的历史消息，在原聊天中看见该消息。退出 200，登录态退回 bootstrap；再次点击登录、在 staging 批准匹配的设备请求 200，设置页读到原账号。重载后从最近对话打开旧消息，原窗口 origin、消息 ID 与标记正文吻合；独立历史也在同一会话返回该 ID。此次复跑无须操作员再次登录。#601 · #611 · #612。

### 飞书运行时导入修订后的复验

dev `fbe716cef81290da98a76e5c62b659e8b25ce6a7` 合入 #625。相对上一轮，产品差异仅为飞书运行时从公共接口导入 `AdapterSpec`；共享 GUI 无文件差异。在此提交运行 `uv run --no-sync pytest -q tests/daemon/adapters/lark`，823 passed，2 warnings。再运行 `node --test gui/tests/acceptance/agents/lark-unbind.acceptance.mjs`，从共享 Agent 编辑页解绑的真实 daemon 浏览器用例通过（1 passed，0 skipped）。它覆盖受控绑定与应答丢失；外部飞书应用的授权和双向收发仍缺专用 App、接收会话。#569 · #617 · #625。

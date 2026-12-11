# 浏览器点击记录 · 2026-12-11（北京时间）

## 取样和复跑

| 对象 | 固定版本 | 实际运行方式 |
|---|---|---|
| 原型 | #272，`c0cac268e88e8848f2f6e7f5d15f19b2afeab723` | 打开 `docs/design/user-journey/prototype/current.html`，SHA-256 为 `3484b56d58e5faaecff0b1322d04da12fc899964a97fe66abac395d1f017c9e7`。各角色使用隔离 Chrome 页面，原型可离线运行。 |
| 当前 GUI | dev，`8a7129c838ec9393146e1ccdb633581a8f970b66` | macOS arm64、Chrome、Playwright。源码构建 GUI，源码 CLI 与 daemon 使用一次性 home。常规浏览器套件依仓库 helper 使用 reference-abi，测试创建的主体仅用于隔离环境。Mock 与 daemon 分开运行。 |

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

- **登录**：在相同 dev 提交编译 Rust 原生扩展，创建空的 staging profile，启动 GUI、点击登录，浏览器显示设备授权码。另用候选包重复此步骤也到达授权码。两次均在批准之前结束；没有读取个人账号或复用既有浏览器。初次仅同步 Python 依赖的源码环境因缺原生扩展而未启动，通过独立构建排除了环境阻塞。见 #601。
- **设备与平台**：点设备列表的本机设置、平台接入、添加平台接入。观察到 `adapter.list` HTTP 200；对话框显示飞书、“创建新应用 / 使用已有应用”、名称和开始添加。未向外部平台提交。见 #509。

- **Cell 连接发布**：两次真实编辑、发布和 IPC 独立读回均得到 r2，详见 [Agent](agents.md)。运行 `uv run --locked pytest -q tests/daemon/cells/actor/test_routing.py`，9 passed。
- **OrgFS**：在相同源码、已构建原生扩展的环境执行 `uv run --no-sync pytest -q tests/daemon/orgfs/contracts/test_orgfs_acl_gate.py tests/daemon/orgfs/contracts/multinode/test_remote_admission.py`，26 passed、1 xfailed。首次在缺原生扩展的环境运行失败。飞书外部收件因缺专用测试 App 与接收会话仍 BLOCKED。新账号注册缺受管注册入口。
- 核对远端 dev 已到 80c048c40。相对实测提交 8a7129c83 的新增合并为致谢文档 #616；上述运行记录保留实际提交。

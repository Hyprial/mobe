# 19　同一个控件在什么条件下才有用

当前状态：未实现

状态行指尚待决定的核查机制。这里按[升级旅程](12-updates.md)和[现有问题](02-findings.md)做补充实验。重点区分操作入口、允许条件、请求、结果和生效范围。主样本为 `dev@befc4d4714d0c95c9e74ecf16e5b44e2c0392d28`。ACC-6 的会话对照另在 `ff835eb0de6a67d9601da5164e9340be4821ceaa` 运行。

## 设备 A 的开关与安装的轨道

**判断**　C071、C072 覆盖很多配置项。网页能对上其中两个，且可用性取决于安装方式。对自动升级要问“这个配置目录开不开”，对更新轨道要问“共享这个安装的其他目录会怎样”。两者在网页都调用 M068 `autoupdate.configure`。

实测从「设备 → 这台设备的设置 → 服务更新与迁移记录」进入。先跑开发安装。M070 `autoupdate.status` 返回 `developer-local`，自动升级开关和轨道选择器各 0 个，`mobe config get autoUpgrade --json` 为 false。要求写 false 也以 `INVALID_CONFIGURATION` 退出 1。检查者若只在源码环境录一遍，会把有条件出现的功能判成缺失。

再用两个独立配置目录、两个真实 daemon、两个 IPC 地址，只有测试用安装回执位置共用。以和仓库测试一致的方式为 **daemon 的安装识别** 提供脚本安装夹具，版本 2.0、起始轨道 nightly。真实写设置、安装回执和读回，浏览器连 A。没有替换请求结果。两次刷新后分别直接询问 A、B 的 M070，检查独立配置文件。

| 操作 | 页面请求与用户反馈 | 从页面外读到的结果 |
| --- | --- | --- |
| 打开设置 | M070 成功，开关打开 | A、B 各为 true，都是 nightly |
| 在 A 关闭自动升级 | M068 参数仅 `enabled`，HTTP 200，随后 M070 | A 的 `settings.json` 写 false，命令读取也为 false。B 没有这个显式值，生效值仍为 true |
| 在 A 换成 stable | M068 参数仅 `track`，HTTP 200，随后 M070 | A、B 都是 stable。A 仍关、B 仍开。A 的 `config get updateTrack` 返回 stable |
| 在 A 用 `config set autoUpgrade true` | 命令成功。点击「刷新自动更新」后开关打开 | 再从网页关掉 A 的自动升级，M068 返回 200 |
| 停止并重启 A 的 daemon | 重启后分别查两套 IPC | A 关、B 开，轨道仍同时为 stable。没有触发升级 |

**混用环境要单列。** 上述 daemon 采用测试回执，CLI 仍识别自身是开发安装。此时 C037 `daemon upgrade status --json` 退出 0，能读到开关为 false，但顶层 `track` 是 null。该字段另查 CLI 本机安装。这不能直接证明同一正式安装下有显示错误。未执行下载、切换二进制或修改系统服务。

定位于 `src/mobe/core/app/updates/__init__.py` 158–195、`src/mobe/cli/commands/upgrade/autoupdate.py` 74–92、103–131、`gui/src/features/settings/impl/updates/updates-view-model.ts` 113 附近和同目录 `UpdatesView.tsx` 48–74。复现实验可参照 `tests/daemon/ipc/contracts/maintenance/test_update_settings.py` 的 `script_installation`，用 `write_install_receipt` 写临时回执。两进程指定同一临时 `XDG_CONFIG_HOME`，其余用户、状态和 socket 目录隔开。

## 模型账号查不到时，能不能核对服务共享

**判断**　网页能查看服务、共享记录和开放的端口。此轮到达了共享的确认界面，因网关未就绪无法提交。C147 的正向共享还需可用服务。C151 的停止暴露也不能从查看、取消或撤销授权中推断。

复核两次，一次没有组织，一次在隔离目录用测试注册服务创建并选择一个合成组织，随后停止准备进程，再用同目录的普通 daemon 打开 GUI。运行环境只有系统基础命令，未配置模型服务，Magpie 指向本机不可用端口。没有安装客户端、添加账号或调用外部服务。

1. 在当前设备打开「第三方依赖」。两次各看到 5 次 M251 `user.provider.tools.inspect`，均 HTTP 200、结果为 missing。页面显示未安装。检查成功和工具可用是两个结论。
2. 从「本机模型账号」点「管理服务共享」。两次 M242 `user.provider.list` 均有 HTTP 500，有组织的一次也记录到 M241 `user.provider.catalog` 返回 500。页面显示账号状态未确认。沿用 T06 记录，不能从两次请求差异认定组织归属是报错原因。
3. 两边的 M142 `network.modelGateway`、M141 `network.exposures`、M221 `service.list`、M219 `service.grants` 都返回 HTTP 200。最后一项在已选择组织时带 `org`，无组织时参数为空。分别运行 `mobe org service exposures --json`、`mobe org service list --json` 和 `mobe org service grants --json`，六次退出码均为 0，结果与 IPC 对齐。
4. 点「共享给组织」，选择「整个组织」和「7 天」。两次都看到当前及以后加入者的提示，未加入时另提示先加入，已加入时显示测试组织。两边按钮均为「等待服务就绪」且禁用。取消后切到「共享给我」并刷新，四项读取仍为 HTTP 200。
5. 操作前后从 IPC 查得网关未就绪，开放列表、服务、发出和收到的授权各为 0。浏览器没发出连接、断开、授权、撤销、暴露、登录、安装这七类写请求，未观察到页面异常。

定位于 `gui/src/features/settings/impl/services/` 下的 `service-api.ts` 45–92、`ServicesView.tsx` 67–98 和 `controller.ts` 143–165。对应 C047、C145、C147、C149、C152。这里的组织准备仅为构造入口条件，未验正式组织注册、远程消费和服务授权。


## ACC-6 到底在哪一步失败

**结论**　U02 是原测试准备数据的问题，U05 是把浏览器结果交给汇总脚本时的问题。两者都实际发生过。只改身份准备，仍可能得到 BLOCKED。以下对照不改变原脚本、产品或 CI。

| 对照 | 业务条件和证据 | 观察 |
| --- | --- | --- |
| 原脚本，`befc4d471` | 从 `gui` 执行 `node --test tests/acceptance/shell/remaining-unavailable.acceptance.mjs`。建立两个 Agent 和群聊后直接以 Agent 的 URI 发群消息，未提供匹配会话 | **FAIL**，`SENDER_NOT_AUTHENTICATED`，尚未到页面。也见[第 18 篇](18-journeys.md) |
| 主人代发，`ff835eb0d` | 仓库外临时副本，仅将两条准备消息的身份改为主人并使用 `onBehalfOf`。默认 daemon。保留原页面断言 | 消息有两个不同 ID。页面在等待两条未读时超时，**FAIL**。代发时实际作者仍为主人，见 `tests/daemon/conversations/group_messages/test_group_send.py` 的 `test_on_behalf_of_keeps_the_owner_as_author`。因此不能用代发证明别人发来两条消息的体验 |
| 受控数据，`befc4d471` | 借用 `gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs` 176 附近的测试条件，在隔离数据中准备。第一遍直接看页面。第二遍在建群和两条消息完成后停进程，改用默认 daemon 在原测试目录重启，先独立查清单再进页面 | 两次浏览器各 1 项 **PASS**。第二次默认运行目录中 `DECLARED_ONLY` 恰 12 个。未据此验证普通环境能以裸 URI 准备数据 |
| 会话对照，`ff835eb0d` | 使用 `tests/support/members/__init__.py` 的 `bring_member_online` 测试替身，为两个新建的测试成员提供各自的会话投影。准备请求携带匹配的 `sessionRef`，保留默认身份校验、全部页面断言与退出检查 | **PASS**，浏览器进程 1 通过、无跳过、退出 0。会话投影为合成数据，未启动真实模型或外部 harness。临时启动器首次漏传上游 socket 路径，页面后清理断言失败，按仓库启动器补全返回结构后才取得这次结果 |
| 交给原汇总器 | 分别用后两种条件运行 `scripts/verify/gui_wiring_acceptance.py` 中 `by_id("ACC-6-remaining")` 和 `run_flow`。只在内存复制的 Flow 中替换测试文件路径，原匹配词、退出码检查和汇总逻辑都不变 | 两次子进程均退出 0，真实输出含 `12 declared-only, zero dispatches`。两次汇总均为 **BLOCKED**，要求 `16 declared-only`。测的是 remaining 子项，未对整个 ACC-6 给出通过结论 |

**用户实际经历。** 在 Chromium 普通页面的账号、设备和 Agent 资料中核对头像和不可用动作，核对资料库没有假列表、编辑区域没有上传文件控件。打开单聊，进入测试群，观察两条未读、两条历史和读到末尾后未读标记消失。尝试保存群名，看到“修改群聊名称暂不可用”，输入仍保留。录到的正常请求包括 `onboarding.status`、`agent.list`、`agent.cell.get`、`conversations.history`、`user.profile.get`、`conversations.unread.list`、`conversations.read.mark`。有请求只能证明动作到达网络层。没有页面异常。

在这些操作中，浏览器未发以下 12 个方法的请求。该结论只覆盖脚本触达的控件和路径，不能外推到全部头像操作、移动端或全站。

- 头像六项是 `avatar.list`、`avatar.set`、`avatar.image.read`、`avatar.image.upload.begin`、`avatar.image.upload.append`、`avatar.image.upload.commit`。
- 设备和更新三项是 `user.device.list`、`daemon.restart`、`autoupdate.history`。
- Agent 和会话三项是 `agent.library.list`、`conversations.find`、`conversations.title.set`。

**给评审者的建议。** 一个步骤至少保存四个互相独立的结果，分别是准备身份、页面行为、实际方法集合以及汇总器判定。`gui_wiring_acceptance.py` 的 64、78–81、128–136 行附近分别保留旧总数、子项标题和文本匹配。后续若决定修，应让已确认的预期集合与实际集合逐名比较并输出差集。直接用运行时清单反推预期会漏掉误发布和误撤回，单改数字也挡不住同数量换名。

## 证据口径

所有操作均在本机隔离测试目录中，用仓库提供的 `withRoot`、`prepareDaemonHome`、`startActualGui`、`ipcCall` 等支持函数和真实同源会话宿主。组合实验用仓库外临时驱动，未在 PR 中引入新测试程序。UP 与服务共享页面宽度 1440，账号为合成数据。浏览器没有伪造成功响应。模型账号 500、服务共享禁用、ACC-6 准备与汇总失败均保留，不计入业务成功。

[方法表](latest-methods.csv)的历史浏览器列仍取 `711da4aa4`。另把[改名](11-followup.md)的 M050、[诊断](13-devices.md)的 M120/M227 和本文的 M068/M141/M142/M219/M221/M241/M242/M251 与该列去重，累计至少 72 个不同方法出现过页面请求。其中包括失败、初始化和受控环境。这个数不含只从外部程序直发的 HTTP，也不能解释为 72 项功能已经等价。

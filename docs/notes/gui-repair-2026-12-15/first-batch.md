# 2026-12-15 首批调查和成员启动复验

[原操作和回执](README.md) · [实施安排](../../design/gui-repair-wip-2026-12-15/pr-plan.md)

基线 #902 `1fb6da4025981bd4b2b9231e1c222520d85be67c`。下列记录分别标明隔离应用、控制器、两台实际设备的证据。两台留存设备仍运行 #883 的测试安装。本次只读核对了登录、组织和用户候选，未向原会话补发消息。新启动复验在独立临时环境进行。

## GUI17 · 原问已确认，回答仍滞留

C07.2、C08.2、C09.2。原始双机现象为回答端生成了回信，提问端读不到。为分开验证路由和实际收件，在 #902 使用 `tests/support/golden/app.py` 组合的应用和内存网络。固定发问设备在线，向同一 Agent 的收件箱写入一条合成请求，调用 `message.reply`。只换原始发送者。

| 对照 | 原问确认 | 回信排队 | 其他读回 |
| --- | --- | --- | --- |
| 本机绑定用户 | 是 | 否 | 本机收到 1 条 |
| 另一用户 | 是 | 是 | 会话和引用仍匹配，出箱尝试 0，直接发包 0，用户推送调用 0 |
| 同一 Agent 向另一用户改用普通发送 | 不适用 | 不作回信判断 | 记录到 1 次用户投递请求，未测送达 |

“远端回信不应停在队列”断言失败，另两项通过。`inbox_surface/reply/__init__.py` 提交给通用收件箱。`send_targets/uid.py` 只为本机绑定身份登记临时入口。`inbox/actor/worker.py` 在投递前检查目标地址在线，来源机器在线不能推出该用户地址在线。现有普通发送采用另一种交接，见[用户接收设备的设计](../../design/user-cell/architecture-and-implementation.md)。直接换成推送不能证明会话收件、引用或权限正确。下一步要核对可验证的接收设备和回执，并做两端原窗口复验。

## GUI18 · 名册可以选人，聊天没有接住用户

C01.1。#902 的 `gui/tests/features/org/org-overview.test.tsx` 点击「给 bob 发消息」后只断言导航目标。加一组临时 jsdom 对照，给 `ConnectedChatController` 分别提供一个标成可投递的 Agent 和用户，初始化后调用 `select`。Agent 能选中。用户一侧仅请求 agent，保留用户 0，选中值仍为空。合计 1 失败、12 通过。对照测试没有在浏览器发出真实私信。

- 前端见 `gui/src/features/chat-channels/impl/connected-chat.ts` 的 `initialize` 和 `select`。目录查询、过滤和选择都只允许已登记的 Agent。
- 两台留存测试端仍在同一当前组织，分别用 `targets` 查询 user，均只有一行 `local-inbox`，对方候选 0。#902 的 `messaging/status/views.py` 只从本机绑定生成该行。只把前端的查询种类改成 user 仍取不到另一端。
- 原 CLI 投递超时单列。不能从页面拒绝选择推断对端拒收，不能凭名册展示名构造收件地址。

## GUI19 · 显式启动具名成员

A13.1，实施 #905，提交 `3a1ceed3f9e58f4dfc43b717d6d805fb0eedb433`。见[原始步骤](README.md#op-a13-1)。基线 `agent.bind` 已能识别父 Agent 和成员。`src/mobe/core/app/application/wiring/transport.py` 的 worker_channel 在准备运行目录时却将成员通信地址当成 Agent 来查，`prepare_runtime_context` 抛出 `AGENT_NOT_FOUND`，进程尚未启动。原多成员启动测试替换了启动器，未走到这个查找。

本次让运行目录按所属 Agent 解析，消息地址和会话仍归各成员。在 macOS arm64 和 Linux x86_64 分别使用临时 home、独立 daemon 运行时、私有 IPC、真实 Pi 和合成 Agent。Linux 使用测试安装的依赖和原生扩展，加载固定版本源码。工作目录为独立空 Git 仓库，Agent 的配置目录是同级目录。两个版本逐一运行如下命令，另从 daemon 独立读出 PID、生命周期绑定、路由和成员目标。

```sh
mobe agent start pi --name worker --member harness --headless --cwd "$EMPTY_GIT_REPO" --json -- --approve
mobe agent start pi --name worker --member harness-2 --headless --cwd "$EMPTY_GIT_REPO" --json -- --approve
mobe agent list --json
```

| 环境 | 修前 | 修后 |
| --- | --- | --- |
| macOS | 两个成员均找不到 Agent，启动 0 | 两个启动均 accepted 和 running，两个不同 PID，两个成员的绑定、路由均存在，成员目标均在线 |
| Linux | 两个成员均找不到 Agent，启动 0 | 同样启动 2 个进程，分别查到两个成员在线，绑定和路由均存在 |

- macOS 另测明确拒绝批准、工作目录不在 Git 仓库内，仍报 `HARNESS_LAUNCH_UNTRUSTED`。隔离进程关闭后没有改动留存测试账号。
- 回归文件 `tests/daemon/application/ports/test_daemon_home_runtime_wiring.py` 经 IPC 进入实际组装，替换最后的 Pi 进程。相同文件原版 1 失败、3 通过，修后 4 通过。另核对错误成员参数、目录拒绝、不同会话和所属 Agent 的身份。
- 调用点及相关启动回归 58 文件收集 884 项，880 通过、3 跳过、1 失败。macOS Codex 临时符号链接被目录校验拒绝，原版同名测试单跑同样失败。详见 #905。保留原安全检查。
- **尚未结案。** 两端 `agent.list` 仍显示父 Agent 离线。这一轮未发布入口成员、未配真实模型、未做跨机消息。只证明两台机器能分别显式启动两个成员。快捷启用见 GUI20，入口配置见 GUI21，转交和求助见 GUI22。

## GUI18 · 已登录和已选择接收设备的区别

两台 #883 留存测试机仅查登录状态和专用状态目录中接收设备记录文件是否存在。两台都是 serving、已登录、设备可用，均没有 `user-receiver.sqlite3`。未读取私信，未修改接收策略或发送消息。#883 至 #902 的 `composition/owner_devices.py`、`send_targets/incoming.py` 和 `user_delivery/receiver.py` 在这条路径上无差异。新建接收服务时，`ServingOwnerDevices.current` 缺少该文件就返回空，`accepts_owner_copy` 不能取得已授权的接收策略。

在 #902 用 `tests/support/user_cell/serving.py` 的 `isolated_peer` 创建两份独立临时环境。两份均按 `bind_local_approvals` 确认本地配对，仅一份在启动接收端点前执行 `select_receiver`。用 `tests/daemon/user_agent/cell/test_cross_owner_receive.py` 的接收器和合成请求运行 `prepare_uid`。两个对照均符合以下断言。

| 接收端条件 | 是否接管该用户的消息 | 模拟平台的推送次数 |
| --- | --- | --- |
| 已配对，未选择接收设备 | 否，没有接管者或历史回执 | 0 |
| 已配对，已选择 | 是，处理成功，重复请求返回第一次回执 | 1 |

这能解释为何只登录和加入组织不足以接收跨用户推送。原 CLI 超时当时的网络状态没有还原。该测试也没有写入双方的聊天历史。不能把推送成功计作 GUI18 私信通过，更不能替用户指定接收设备。

## GUI19 · 保存两份模型配置后的补测

#905 首审在 `3a1ceed3f` 留下通过意见。增量 `62e85d2184ca5ff5fe4fa1a0558a2623efc11977` 只加测试。产品代码相同。

- 在 macOS 和 Linux 各以独立临时目录和合成登录主体装配 Cell 运行时，使用 `agent.cell.update` 设置两个具名成员并指定第一个为入口。用 `agent.model.configure` 各存一个不同的测试模型，再用 `agent.model.status` 查到各自的 `intentMatches=true`。模型目录是测试替身，没有付费调用。按上节命令启动真实 Pi。
- 两台机器修前均有两个 `AGENT_NOT_FOUND`。修后每台有 2 个不同 PID，进程启动记录中的模型和各自绑定匹配，两个地址各自在线。另建单成员对照，修前和修后都能启动，父行 online。
- 双成员的父行 offline 可稳定复现。父地址和简名都没有连接绑定，两个子地址各有绑定。`actors/agents_registry.py` 的 `_registered_agent_status` 只查父地址和简名，既不合并成员状态，也不按入口成员取值。该行不能用于判断具名成员是否启动。未调整状态展示规则。
- 增加六个工作通道对照，覆盖默认、指定所有者、Pi、Claude、Codex 和不同启动模式。原版 3 项失败，修后 6 项通过。运行 `uv run pytest tests/daemon/application/ports/test_daemon_home_runtime_wiring.py tests/daemon/harnesses/carrier/headless/test_headless_carrier.py` 共 25 项通过。
- 首版 CI 的 pytest (2) 作业 152418222328 仅在 `test_headless_carrier.py` 第 548 行报空列表索引错误。该行是 KP-306 指出的同类位置。正常运行该文件，原版和修后均 15 项通过。临时对照让假投递的首次追加延后到 30 毫秒超时之后，两版同一行均出现该错误。未更改原用例、时限或生产代码。链接见 #905 正文。
- 本机全量 pytest 在 13% 长时间无进展，已中止。最后观察到的会话历史测试单独复跑通过。按维护者安排，由 CI 承担后续全量回归。本次未跑安装包 GUI、真实模型协作或跨机问答，均为 UNKNOWN。Docker 场景为 BLOCKED。
- 同提交增量独审意见为 APPROVE，GitHub 记录为 COMMENTED。托管运行 49512780109 以 full 计划分四片收集 2773 个文件，39199 通过、99 跳过、4 预期失败、1 意外通过、0 失败。static、pr-hygiene、gui-unit、gate 和独立架构审核均通过。dev #906 无冲突。已转 Ready，正式批准与合入尚待确认。
- #905 的交接评论编号为 7731670846。提交未变时不重复留言。若有新提交，重新核验后再交接。

## GUI19 · 合入后复验

主协调将 #905 合入 dev `519241ab1e72ca97072e69d215db2ec61119477e`。推送 CI 49523424329 成功。两台设备均在独立临时目录按上节重做双成员配置与启动，一端 macOS，一端 Linux。两次指定成员启动分别返回 accepted 和 running，两个通道、两份独立模型绑定及对应路由均可用，单成员对照也在线。Linux 使用同一产品源码与本地 Linux 扩展。只验成员启动，模型目录为受控输入。未发模型消息。

## GUI20 · 基线上的两种启动

`519241ab1`，macOS Chrome 159 和本地隔离 daemon。A02.1 旧记录的空白创建页现已不提供「创建后立即启动」。空白创建返回 200，在通讯录点启用，仍然只发名称，400 `INVALID_ARGUMENT`。A03.2 只加一个 Claude Code 成员并选择测试模型，实际持久化自身及新成员共两行。独立测试模型目录下，配置回执完成、意图一致，r4 读回成功，随后仍然只发名称而失败。禁用测试模型目录的对照在配置阶段被拒，未启动。没有用本次确认成功覆盖 #891 上一次的配置未确认现象。

## GUI21 · 确认页与提交内容

A11.1 和 A12.2。选择首个入口时，草稿入口有值，旧入口为空。差异生成要求新旧生效入口都有值。只选入口时因此没有发布按钮，顺带改职责时页面只列职责。实际点发布返回 200，独立读回 r4 → r5 两个字段都已更改。

#907 首版 `07870239e` 改为比较与提交相同的显式字段。编辑模块新增三条修前失败，修后共 112 项通过。新增 `gui/tests/acceptance/agents/entry-change.acceptance.mjs`。编译后用真实 Chrome、daemon 和两个临时 Agent，1440 宽只选入口，390 宽同时改职责。原版首次确认行 0，修后都有。返回修改写入 0 次，发布及切换各写 1 次，IPC 读回 r2 → r3 → r4。一轮采样 58 个请求，无异常。预览等价对照 17 项另计。独审通过意见提出单成员边界，继续核对。

## GUI21 · 选中入口后移除同伴

#907 首版 `07870239e` 独审提醒单成员边界。按建议重测两个成员均没有显式入口的组合，先选 alpha 再移除 bravo。初版确认页只有删除，发布一次却同时写入入口，HTTP 200，独立读取的版本 3 只剩 alpha，入口也是 alpha。增加这一条单测时 1 失败、20 通过。

`b866f943e` 同一组 113 通过，确认页显示删除及入口两项。物理桌面运行 Chrome 159、真实隔离 daemon 的两个视口验收通过，窄屏还复验选择 alpha 后移除 bravo 并核对写入值。隐式入口另有单测。预览等价 17 通过。复审按该提交留评 APPROVE（COMMENTED）。同提交 CI 第一次分片 2 的 Python 宿主监视器退出测试期望 READY 后 STOPPED，实测只有 STOPPED。基线与本提交该文件分别 8 通过，原提交分片 2 重跑和总门通过。失败及复跑的具体 job 记录在 #907。

## GUI20 · 分清相邻排查的范围

核对 #901 `59b2ee63`，此时改动为外部用户入群旅程文档。补充评论记载模型服务发现失败和普通 Agent 离线。GUI20 使用隔离的模型目录已通过模型写入，直接指定成员和运行选项能使同一个启动请求越过参数校验。按新增的传参、入口和创建后启动用例，基线 5 失败、100 通过。后续交付前再核对并行改动。

## GUI21 合并复验与 GUI20 首轮提交

- GUI21 的 #907 合入 dev `164ea4f29f4c57a0f17d2c88766870b85fac6f23`。在该提交重新构建，执行 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native MOBE_ACCEPTANCE_DRIVERS=daemon node --test --test-concurrency=1 gui/tests/acceptance/agents/entry-change.acceptance.mjs`，真实 Chrome 和 daemon 在 1440、390 两种宽度验证首次选择、修改、取消和移除同伴，1 过，零跳过。dev CI 49539079079、Windows 冒烟 49539079238 通过。GUI21 归档。
- GUI20 的 #938 基于 #934。#901 已关闭并移至 #916，后者涉及登录、模型服务未配置、离线与服务群链路。#938 只改成员启动、状态与模型保存读回。保留其他服务缺失的真实失败。
- A02.1 显式选择两名成员中的第二位，关闭立即启动，窄屏取消一次再批准。另做一个手选成员和仅自身成员。隔离模型目录，无模型任务。真实 Pi 进程三次启动 HTTP 200，独立读取均只有指定目标上线。无入口、取消和批准前换入口均零启动。详细命令和边界见 #938。
- A03.2 并发对照在模型配置返回成功与 GUI 再读之间，独立 IPC 改职责。修前 r3 至 r4 提示未知，修后沿原操作号只读核实，职责保留。Claude Code 选项下 r4 至 r5 同样通过。更换绑定或成员清单时仍须核实。该时序能复现同一现象，原现场无并发记录，不能倒推唯一原因。
- GUI23 将按 #916 复核身份和服务状态。登录后页面恢复与登录前拿不到授权页分开处理。

## 第二轮复核 · GUI20 与 GUI23

截至 2026-12-15，GUI19、GUI21 已合入并复验，共 2/16 张实施卡。对应原始失败 A13.1、A11.1、A12.2，纳入项已核销 3/29。另 10 条保持原排除理由。

- GUI20 的 #938 初审发现缺少成员列表或模型读取时仍有不确定的启动方式。两条反例和一条目录批准框文案检查均修正，`d69eb3e13` 独审通过。在 gui 下执行 `./node_modules/.bin/vitest run --maxWorkers=2 tests/features/agents tests/architecture/unavailable-copy.test.ts`，19 文件 390 通过。
- 第二轮检查 49551189928 的任务 152565643328 使用合并预览 `910de84ef`。单取其 dev 父提交 `561f573f5` 的 contract 与 contract-gap.test.ts，8 项中 2 项失败，HTTP 和总方法数为 153/259，测试仍固定为 152/258。dev 经 #944 已恢复 8/8。同步至 #945 后，三次 Pi 启动均只有指定成员上线，并发改职责在同一操作号下读回成功，双入口等价 17 项通过。目录、文案和 Agent 合跑 397 通过、1 失败，失败定位至 #945 引入的供应商行文案。暂未交合并。
- GUI23 在隔离真实 daemon、测试身份发行方和 Chrome 159 中操作登录。正常批准后一次回执读取 HTTP 503，随后旧连接收到 HTTP 409，均未派发。原界面短暂显示加载失败，随后还是在原窗口完成登录。针对短暂不可用、目录切换和恢复中的服务状态，两组修前分别 6、4 个断言失败。账号目录 171 通过。原窗一轮通过，一轮仍记录到瞬时失败，继续定位。没有重发批准，也未使用外部账号。

## 统计口径更正

上一节「2/16 张实施卡」的分母误含统筹 GUI16，特此更正。看板合计 16 张，统筹 1 张，实施 15 张（14 张修复调查、1 张转交与求助验收）。当前归档 **2/15 张实施卡**，原始操作 **3/29 条** 已合入并复验，余 **26 条**。后续均以合入、复验且验收记录完整为准。

## GUI20 提交合并检查与 GUI23 首次提交

- GUI20 · #938 在 dev #948 `8745d8e5c` 已包含 #944 目录与 #948 供应商提示两项修正。`9d3061d5f80f2146b8fe525d27b3d77098bc760b` 与上一轮独审的改动对各自基线逐字节相同。#916 仍为旅程跟踪，未见重复实现。按上节命令加跑 tests/features/settings/contract-gap.test.ts 共 398 通过。真实 daemon 和浏览器重测 3 次 Pi 启动、2 次停止，169 个页面请求，无网络失败、页面或控制台异常。未发模型任务。双入口等价 17 通过。
- GUI20 同提交独审意见 APPROVE，记录为 COMMENTED。CI 49560813325 中 static、4 个 pytest 分片与 gate 通过。gui-unit 256 文件 3339 过，playwright-cache 1 项需显式实机开关而跳过，侧栏浏览器另测 4 过。pr-hygiene 49560820853、Windows 冒烟、构建及移动检查通过。两个未签名移动包跳过，未计为实机验收。已转 Ready，待合入复验。
- GUI23 · #950 `689b70af06051f7e481f5f386b6dd3c2cacdb0a3`。继续追查上节偶发的“加载失败”，旧连接在两次临时 503 之后也可能收到 401 SESSION_REQUIRED，继而误报会话失效。现在只对登录中明确未派发的服务暂不可达读操作做有界复查。旧连接收到目录或会话已变的回执后，移交现有宿主重连。界面先显示读取中，取消已确认后停止复查。未重放授权写入，明确过期或拒绝仍保留。新加的 1 条换连接、2 条取消和旧观察并发反例修前失败。
- 在 gui 下运行 `./node_modules/.bin/vitest run --maxWorkers=2 tests/features/account tests/daemon-request-host/browser-session.test.ts tests/architecture/unavailable-copy.test.ts tests/dev-mode-capabilities.test.ts`，217 通过。构建后在仓库根运行 `MOBE_ACCEPTANCE_ACTOR_BACKEND=native MOBE_ACCEPTANCE_DRIVERS=daemon node --test --test-concurrency=1 gui/tests/acceptance/shell/login-transition.acceptance.mjs`，1 过、0 跳过。Chrome 与真实 daemon，身份发行和设备准备由隔离端口控制。正常、慢响应分别在原窗读到设备就绪。拒绝时提示“授权未获允许”，独立状态确认为未登录。每次只发起一次，未操作外部账号。等价 17 通过。详见 #950，尚待独审和远端回归。

## GUI20 交接、GUI23 复审及 GUI24 的首次失败

- GUI20。#938 的 `9d3061d5f` 已完成独立审核、同提交 CI 和交接留言。合入及合入后的验证另记。
- GUI23。#950 首审发现两种顺序。登录前已发出的账号查询在登录后才返回，或授权过程中又开始一次被动读取。两者都可能清掉原窗口切换标志。`ec2d95b81` 在开始登录时作废旧观察，让登录中的被动读取保留换代标志，同时统一过期和拒绝提示。新增四项先失败，原文件另 60 项通过。原 11 文件复跑 221 项通过，另复跑原窗交接、慢批准、拒绝及浏览器等价 17 项。CI 策略 172 项通过。未连接外部身份服务。
- GUI24。用 #949 `c4272b8a7` 的 onboarding 网关和隔离运行时，让首次登录在生成授权页前返回 `IDENTITY_SOURCE_UNAVAILABLE`。查状态仍有一条 `pending` 且没有授权入口。恢复身份端口后显式发起另一请求，返回 `OPERATION_IN_PROGRESS`。尚需区分确定失败、派发结果不明以及已提交的登录。

## GUI23 转 Ready 和 GUI24 受控身份端口复现

#950 的 `ec2d95b81` 已复审通过，静态检查、PR 规范检查、GUI 单测、四个 pytest 分片、Windows 及总门禁通过。单次恢复读到启动中只保留未确认状态。原窗口在会话换代后重建视图，重新读账号状态。没有把同一连接无限等候写成自动恢复。

GUI24 在 #949 上用相同的会话宿主与真实 Chrome，让受控身份端口首次抛出 `ISSUER_UNREACHABLE`，第二次可返回有效测试授权页。修前开始请求 500，界面提示继续授权。再次点登录只读状态和原回执。后端调整后，第二次手动点击发出新的开始请求并返回 200，操作为等待授权。首次失败仍显示含账号冲突的笼统提示，前端待改。

## 原窗口登录和授权页重试，启动修复交叉核对

- GUI20。在合并 #951 的 dev `d0d7a086c` 重新构建，Chrome 联系人新建 Agent，手动添加 Pi 成员并选测试模型，点击创建。成员和模型写入均 200，随后的 agent.start 仍只含 name，HTTP 400 INVALID_ARGUMENT，没有启动确认。将 #938 的 member-start.acceptance.mjs 单独置于该基线，空白 Agent 也无法看到入口配置提示。#949、#950、#951 与 #938 的 15 个文件无交集。已合入的服务商选择修复没有消除本例，继续保留 #938。
- GUI23。#950 在 `f55f5b26a` 合入。单独检出合并提交，重建共享页面，重跑原窗口登录，Chrome、真实 daemon 与受控身份源的 1 项通过，账号与设备就绪，独立读回一致。11 个文件 221 项通过。dev 运行 49568534448 后被取消，后继为 #951，取消不计通过。
- GUI24。#952 以 `d0d7a086c` 为基线，提交 `5786c146d`。问题发生在服务端已先占用登录操作号，身份服务没有返回授权页时未终结操作。授权前明确失败且无提交时才结束，已提交或结果不明的路径不借此重复申请。修前刷新会卡在没有授权地址的记录，修后刷新只读，再点一次才取得新地址。修前补测 4 个明确失败、4 个不确定结果、3 个提交保护边界、2 个页面失败用例，修后登录焦点 35 过，页面 224 过。隔离真实 daemon 与受控身份服务的 Chrome 登录和重试 2 过，预览对照 17 过，E2E-011 16 过。44 个调用文件 842 过，macOS 另 3 项因 KP-018 无法使用 Linux 文件描述符目录，保留失败记录并交 Linux CI。具体命令与树标识见 #952，未使用外部账号。

## 原窗登录归档、重试保护与组织页补读

- GUI23。合并提交的 dev 运行 49568534448 已取消。其后继 #951 `d0d7a086c` 包含原合并，核对 #950 五个文件均未变。运行 49570864999、49570865197 分别通过 gate 和 Windows 检查，连同上次合并后实测，归档 U05.1。
- GUI24。评审指出重新登录时读不到状态仍可能重发。对首次登录和再次登录都模拟暂时不可读，点击前后核对请求次数。#952 修订为 `24e42c7c`，焦点界面 226 过，后端 37 过，真实浏览器 2 过，预览等价 17 过，复审通过。扩展调用方 843 过、4 失败，其中 3 例依赖本机没有的系统目录，另一例是本机签发钥匙跨秒时被旧时间拒绝。受控跨秒在基线和分支都复现，同秒均通过。另追此项，不以回执保护覆盖该问题。
- GUI25。#954 以 `d0d7a086c` 为基线。V06.1 原列表为空就不再读取。真实浏览器先看到空列表，独立 IPC 创建组织后，旧页面等 15 秒仍为空，修后原窗口读到目标，浏览器没有写入。验证的是列表晚到，真实自动入组仍待复验。V07.2 丢弃创建回执，后台按本次 spaceId 查到组织，修后页面也查到并提示回执未知，比对只发生一次创建。V08.3 隔离申请服务配合断开响应，先开再关，每次写入后都只读核对。两次断线、两次写入，原窗口与 IPC 各自为开、关。
- V13.11 独立 IPC 关闭申请后再点显示地址，服务明确拒绝时页面同步为关。反向测试成功获取新地址后显示为开。V13.12 显示地址后在原页关闭，旧地址数量从 1 变 0，迟到的旧回执不能恢复它。使用隔离申请信箱夹具，没有操作真实用户。组织焦点 318 过，原窗浏览器 4 过，网络和策略 28 过，预览等价 17 过。
- E2E-032 在原版和 `b383cb878` 都创建了两个隔离组织，都在等待历史页面的 section 元素时超时。旧场景还断言顶层不显示机器。保持失败记录，补测两版实际入口。宽度 1440，从邀请成员进入组织页，打开侧栏切换，看到两行，选择另一组织，标题及 org.network 的目标一致，回复 200，依次点成员、机器，仍在该组织。独立 org.list 为两个组织，网页无新增创建或加入调用。

## 启动合并后复验与组织名册复现

- #938 已由协调者合入 `7c7b43cda`。独立检出并构建。Agent 焦点及相关错误提示 398 项通过。真实 Chrome 重新验证发布成员和启动确认，未勾选和取消都没有启动。使用测试模型目录，分别选择具名入口、第二个成员和单成员自身。三次返回 200，独立读回运行状态与模型，两次停止均核对成功。并发修改职责时，原窗未重复写入。上述验证覆盖启动，首轮任务由 GUI22 另验。
- #952 `24e42c7c` 同提交运行 49578437831 通过。转为 Ready 后额外架构检查也通过，已按统筹流程发出协调留言。#954 的独立复审已通过，旧的 E2E-032 仍保留失败。
- GUI26。对名册从 1 人变 2 人、同账号新增机器、原组织重选分别建对照。根组织和子组织均没看到新增成员，机器页缺新设备，重选没有成员请求，共 4 个红例。独立隔离浏览器切到成员页，等待 10 秒无新的 orgfs.members。源头是共享详情只在缺缓存时读取，重选只更新了当前选择。KP-365 有 #865 和 E2E-034 staging S1 的既有验收。此次仅补跑同账号第二台设备、准入回调及场景断言，47 过，不把它记作新一轮真实登录。
- GUI17/18。跨用户新消息走接收设备推送，原消息回复走投递队列。原请求来源的节点标识本身不足以证明接收资格。暂缓跨用户改动，先核对可信回程与历史边界。

## 组织名册和新对话的复核

GUI25 的 #954 已通过独审和 CI（运行 49580653570），转 Ready 后按最新提交通知协调者。GUI26 的 #957 在打开组织概览、成员、机器和管理名册时重新读取当前组织。已加载的组织也应重新查询。重选当前组织补读，不再写入当前选择。根组织、子组织、设备、重选和管理名册共 5 个用例由红转绿。组件用例验证人数从一变二再变一及一个账号新增设备。Chrome 使用隔离的两成员名册，进入成员页后核对独立 IPC，再检查机器页的网络读数。未在真实外部组织增删成员。独立审核已通过，仍待 CI。

另在 `b9b1030d9` 上组合 #954 和 #957 后重建，组织相关焦点测试 323 项通过，名册浏览器 1 项、组织操作结果和等待状态浏览器 4 项通过。旧 E2E-032 的页面选择器在改动前后均失败，未计入通过。

GUI22 重新用 #955 的选择器为两名 Pi 成员配置模型。页面保存“完成后交给”和“需要帮助时问”，独立读回一致。先用 GUI 启动入口成员，再用公开启动请求启用第二成员，两个目标均在线。收件结果另记。GUI27 同版本创建 Agent 成功后进入新对话，独立 targets 已有新对象，页面却显示“没有可对话的对象”，浏览器只在创建前查询过目标。

## 按合入版本回测登录和成员启动，核对目录与入口投递

- GUI20 的 #938 合入后，dev 运行 49581861592 和 Windows 运行 49581861606 均通过，与前次合入后复验合并归档。
- GUI24 的 #952 合入 `ceac2ceb7` 后重新检出构建。首次登录及重试相关后端 37 过、前端 226 过。真实 daemon 与 Chrome 使用隔离身份服务，首登原窗口和首次取授权页失败后手动重试 2 过，无跳过。发行方恢复前没有自动追加申请。dev 运行 49588695313 被 #958 取代，两个提交间未再修改 #952 涉及文件。Windows 运行 49588695176 及 49589660389 均通过。
- GUI26 的 #957 已独审并通过运行 49585594038。GUI27 的 #959 在新对话入口重读可投递目标，旧请求晚到不覆盖选择。修前 3 项失败，修后 470 项、真实浏览器 4 项与预览等价 17 项通过。在 390、1440 宽度，原窗口均能选中新 Agent，无发信或创建会话。独审与运行 49591023675 通过。两份 PR 已交协调者。
- GUI28 的 #960 采用同一台机器的独立 IPC 移除和加回成员。修前在 `4ed83a386` 观察三次打开一直显示 3 人，累计详情请求始终是 1 次。修后显示 3、2、3 人，与逐次独立读取的成员名单吻合，详情累计请求为 2、3、4 次。修前 7 红转绿。焦点 469 过、真实浏览器 3 过、预览等价 17 过。跨设备同步 UNKNOWN。
- GUI22 在 #955 上使用隔离身份、两名真实 Pi 与测试模型目录。普通消息、要求完成后转交、请求帮助的三个问题均有发送回执和历史，均没进入第一成员。补看调用参数，入口选中成员 `harness`，运行记录所属 Agent 为 `handoff`。以成员名匹配所属 Agent 的名字，未命中运行记录。入口前就停住，尚不能推断第二跳的实现。第二名由公开启动方法显式启动，未计作 GUI 一键全员启动。
- GUI17 和 GUI18 仍纳入修复。回信只到本地队列和名册发信超时两处都保留原复现。看板用“暂缓待修”标明待核实的收件边界，和未排修的十条分列。

## 双成员首跳和重开群面板

- GUI28 的 #960 首版只在已有名单时挡住过期读取。按独审意见，补测首次打开面板还没有名单、增删成员或改发布权已成功的情况。现在按一次读取合并期间到达的成功回执，失败不显示旧名单和过期提及对象。提交 `4400b15af` 通过 473 项聚焦测试、3 个真实浏览器场景和 17 项共享界面对照。CI 49594955485 通过，交主协调者。
- GUI22 的 #961 仅保存两个成员在线、规则已保存、普通消息已进入历史但未由指定入口处理的记录。提交 `5c556eea0` 通过独立审查和 CI 49594956022。两条验收继续保留。
- GUI32 在 #958 上用具名成员、本体、与成员同名的另一个 Agent 复现错选或拒收。原实现 8 项失败。第一次改为按单元和成员查找后，同名重建回归仍有 1 项失败。启动和投递两次都核对后，9 项通过。提交 `613d87ec6` 的相关用例共 555 项通过。
- 复跑方式沿用 #961。隔离身份、测试模型目录、真实 GUI 和本机 daemon。页面启动第一名，公开启动方法补启第二名。页面只发一条带标记的消息，要求第一名显式回复。两进程在线，准入、选取和执行均为第一名。成员会话使用原 ID 调用 `message.reply`，返回 `MESSAGE_REPLY_UNAVAILABLE`。只读核对确认原记录存在，原收件方不在该成员可用的收件地址中。9 次历史读取均只有原问。这里只证明首跳，未将请求进入历史、进程运行或文字输出计为回信、求助或转交成功。
- GUI24 的 #952 涉及文件到 #962 均未变化。#958 的后继检查 49589660300 在父进程清理探针失败，保留失败任务 152713933509。

## 合并后重建、草稿与引用复验

- GUI24 的 #952 原运行被取代，#958 父进程探针未过。核实 #962 的 `b5ee73632` 仍含相同登录修复且涉及文件没有变化，后继 dev CI 49596553627 通过。登录原窗与手动重试 2 项通过，GUI24 归档。
- GUI25–28 经协调者依次合入 #954、#957、#959、#960。#961 只合入首跳失败证据。在 `398c6a936` 重新构建，运行组织和聊天相关前端测试共 801 过，组织网络与申请策略 28 过。以本机临时 daemon 和 Chrome 串行执行 `org-unknown`、`org-surfaces`、`chat-daemon`、`group-daemon-admin` 四份验收共 12 过，0 跳过。覆盖创建结果未知不重发、空组织选择器后到成员关系、名册各页、打开新对话发现新 Agent、群成员重新读取以及原有收发恢复。合并后 CI 49602152795 另核。无跨机器或公开注册结论。
- GUI32 的 #964 仅修进入第一位具名成员。原版本用 Agent 名匹配成员名，选不到已就绪的进程。按启动时与当前所属单元及成员同时核对后，首位进程实际执行，原消息的显式回复仍返回 `MESSAGE_REPLY_UNAVAILABLE`。跨节点 PAC 对照 6 项和清理通过。未放宽回信权限，不能由此证明第二名收件。
- GUI29 的 #965 在两个会话分别开小结、输入不同标签，再交替切换，旧版丢失模式或标签。新版本以目标分别保存输入，只清除本次已提交且未再编辑的草稿。1440、390 两种宽度均通过，切换无发送，分别提交单聊和群聊，HTTP 成功后按消息 ID 从独立 IPC 读回正文、类型和标签。与 #959、#960 组合构建的 482 项、浏览器 9 项通过。首轮 移动检查 49601903699 任务 152747216635 在 375 宽度首页导航超时，本机相同脚本 4 种尺寸通过。
- GUI30 的 #966 在 `6fb7daa83` 先运行 `test_block_edit.py` 新增的 3 项，普通消息、小结、收件回复都只摘录原文。打开群小结，编辑后发布，在动态页续写，原始消息 ID、原作者均相符，摘录仍为第一版。两种写入都只解码原始正文，忽略了群历史中的有效编辑。
- 在 `6533ac827` 上两处共用历史正文投影。运行 `uv run pytest -q tests/daemon/conversations/blocks tests/daemon/conversations/group_messages tests/daemon/conversations/group_surfaces tests/daemon/conversations/group_delivery tests/daemon/feed`，199 过。以真实 daemon 跑 `gui/tests/acceptance/feed/feed-unavailable.acceptance.mjs`，2 过，0 跳过。新引用显示第二版，独立 IPC 结果与原群页面一致。编辑前的引用及用同一键重复提交的引用不随第三版变化。另跑 `uv run python contract/e2e/run-group-conversation.py --harness pi`，真实 Pi 和模拟模型 15 过，无残留。

GUI29 移动端检查 49601903699 在相同提交重跑，任务 152753568833 通过。独审和常规检查通过并交主协调者。

## 12 月 16 日 · 下架后谁还能引用原文

GUI31 对应 D19.4、D20.1，#967 `41178494d`。在 `398c6a936` 建群，发小结并从群内发布。点动态页下架，独立群历史已经读到未发布，回到原群还显示“已发布到动态”和“查看动态”。第二轮在动态页面保留续写草稿，另从公开 IPC 下架，旧页面点续写竟然成功，群历史从 3 条变成 4 条。

1. 原群把这条连接里以前的发布回执一直放在当前历史之上。下次回到群里，即使读到新历史，页面也取旧值。现在把发布标志限在这次打开的会话，离开期间回来的旧发布回执不再改变新标志，原请求未结束时也不能重复点击。
2. 续写以前只给群服务一个引用 ID。服务只能当作普通群内引用处理。现在从动态页带上小结来源 `feedBlockId`，引用某条评论时仍给出直接上级 `replyTo`。写入以本地当前版本核验成员、发布状态和引用链，写冲突后重新检查。只有动态续写要求小结仍在发布。已成功请求的同一键重放仍取原结果。
3. 先仅注册参数，运行 `uv run pytest -q tests/daemon/conversations/blocks/test_publish_policy.py`，新加的三项未拒绝失效请求。加写入校验后通过，相关群聊、动态和契约焦点 407 过。未同步内置声明时 GUI 启动报 `DECLARATION_MISMATCH`，重新生成后已核对与契约一致。仅接好后端、未改页面时两处仍然能复现。
4. 三份界面焦点先有 6 项失败，修后 69 过。聊天与动态范围 576 过。隔离构建后运行 `MOBE_ACCEPTANCE_DRIVERS=daemon node --test gui/tests/acceptance/feed/withdrawal.acceptance.mjs`，1440 与 390 两档宽度共 8 项（含子断言）通过。下架后原群恢复“发布到动态”。旧页提交返回 `BLOCK_NOT_FOUND`，提示未发送，原稿仍在，独立历史 3→3。用普通群消息引用同一小结成功，历史 3→4 且关联原文。
5. `feed-unavailable.acceptance.mjs` 另有 2 项通过。预览与产品入口对照 17 过。E2E-017 死信 7 过，E2E-031 群聊 15 过。以上没有验证未同步副本之间的并发操作，安装包和真机仍为 UNKNOWN。

## 12 月 16 日 · 合入后与组合对照

- GUI25 至 GUI28 在 `398c6a936` 的合入后复验通过，dev CI 49602152795 已通过。四卡归档。
- GUI29 #965 经协调者合入 `3e438e643`。重新构建，聊天焦点 482 项通过。真实浏览器运行 `recap-draft.acceptance.mjs`，1440 和 390 均保留各自会话的小结模式与标签。dev CI 49607935020 在运行。
- GUI30 #966 和 GUI32 #964 独审、检查通过，均按原提交交给协调者。#964 首轮 pytest 第四片在测试准备阶段等初始化超时，基线与变更单跑均通过。原任务 152739010558，同提交重跑任务 152758847898 通过。
- GUI31 #967 已独审。本地把 #965、#966 与 #967 合并作对照，保留同一导入行的两种类型。后端 410 项、三个浏览器验收文件 12 项通过，包含正常续写后摘录新正文、下架拒绝和草稿。合入 dev 时仍需按实际提交复核。
- GUI17 恢复调查。对 `3e438e643` 做隔离内存网络对照。对方节点在线，原问题已确认，回复给本地绑定者立即进入收件箱。只改为另一位用户，回复仍在队列，投递尝试为 0，未发平台推送。此对照用于定位选路，尚未通过跨机回信验收。

## 12 月 16 日 · 合入复查与跨机回信

### 聊天、动态和成员

- #965 合入后的 dev CI 49607935020 在 pytest 分片 2 的 `tests/daemon/application/actors/harness_args_lifecycle/test_own_member_restore.py -k unchanged_document` 建立运行环境时失败，未进入该测试的恢复断言。作业 152780563635 另有 10597 过、32 跳过、2 预期失败。合入只改 GUI。以相同隔离设置在合前、PR 分支、合入结果各单跑一次，均通过。没有足够证据归入某个已知问题，保留原失败，等后继检查。
- #964 合入 `db30e2e77`，#966 随后合入 `cbd91245d`。在后者运行两项相关的 754 个后端测试与 4 个浏览器用例，通过。重新运行两名 Pi 的实机流程，入口已选中。原问题的显式回复得到 `MESSAGE_REPLY_UNAVAILABLE`，历史仍只有原问，转交和求助未据此通过。
- #967 在合并 #966 后的 `ac9ea7c04` 重新独审，CI 和架构检查通过，由协调者合入 `e5c40d185`。合入后再次执行群会话、动态和请求契约测试 410 过。重建后按原命令运行 `withdrawal.acceptance.mjs` 和 `feed-unavailable.acceptance.mjs`，10 项通过，0 跳过。两档宽度均返回 `BLOCK_NOT_FOUND`，草稿保留，历史仍为 3 条，同一来源在群内仍可引用。

### GUI17 · #969

1. 原因一。原问的收件确认只证明被问的 Agent 收到了，回复另有自己的去向。在 #965 上增加 `test_remote_user_reply_returns_to_question_device`，原设备在线和稍后恢复两项均失败。回信按用户地址寻找在线设备，投递尝试为 0。保留原问来源设备，将其作为回信唯一物理去向。收端用当前绑定、本地发件副本、原问与回复 ID、双方和会话核对，拒绝其他消息。
2. 原因二。两个独立测试账号分别使用 macOS arm64 和 Linux x86_64 主机。通过隔离桌面浏览器的两个会话连接各自真实 daemon，在页面创建组织、生成 v3 邀请和加入，三次均为 200。核对同一组织两端分别为所有者和成员。两端分别 `agent.attach` 专用外接 Agent。首版 `38a4a51ee` 两个方向各发一问，回答已经到达，回信端却仍有一条待发，分别至少重试了 61 次和 63 次。补查只识别 Agent 类型的收件人。新测试 `test_user_return.py -k retry_confirms` 先失败，改成按原设备及消息身份核实持久回执后通过。
3. `b9af0096b` 两机换装，设备与身份未变，旧两条积压自动结清。外接测试进程在各自机器上先等候，提问人从原会话各发一条新消息。发送操作约 1.44 秒和 1.34 秒，均为 200。回复进程按唯一标记、收件人、发件人和原问 ID 检查后调用 `message.reply`，两端均读到回复。另将第二台机器上的测试 Agent 分离，保持 daemon 在线。第一台留言 200，第二台先读到唯一待处理原问，原身份接回后回答，积压清零。
4. 两端重开原窗口，共 3 对和 2 对不同标记的问答。浏览器历史各有 6 条和 4 条，独立 `conversations.list` 取得会话后以 `conversations.history` 对照正文和作者。仅核查本轮合成消息的收件与发件副本，原始引用、确定性回复 ID 与同一会话逐对相符，两端回执均已确认，相关待发为 0。单聊历史没有单列引用字段。回信由脚本驱动专用外接 Agent，未验模型生成和整机长时离线。
5. `uv run pytest -q tests/daemon/conversations/user_target tests/daemon/conversations/two_node tests/daemon/transport/inbox tests/daemon/inbox/admission tests/daemon/inbox/authority tests/daemon/inbox/envelope tests/daemon/inbox/origin_custody tests/daemon/inbox/lifecycle tests/daemon/inbox/idempotency -rs`，665 过，旧版解释器不可用 2 跳过。隔离执行 E2E-002 重启通过，E2E-017 死信 7 过。后续以独审、合入和 dev 复查为准。

## 12 月 16 日 · 升级、名册与用户私信

- #965、#964、#966 依次进入同一 dev 历史。后继 `cbd91245d` 的 dev CI 49614206646 成功，GUI29、GUI30 和 GUI22 派生的首跳 GUI32 已归档。#967 合入 `e5c40d185` 后复查 410 项后端、10 项浏览器测试通过，dev CI 49620320984 成功，GUI31 归档。原 15 张实施卡中 12 张合入并归档，共计 23 条原始操作。GUI32 没有重复计数。
- #969 原 head `b9af0096b` 的 CI 49620776262 分片 4 作业 152815141295 在 `test_the_three_tables_gain_summary_and_keep_legacy_rows` 失败。迁移测试严格限制三张表的新增列，遗漏了待发库新增的回复设备列。原作业 9878 过，31 跳过，1 失败。增量 `58eb2f637` 仅修测试。用 `uv run pytest -q tests/daemon/inbox/summary/test_schema_migration.py` 从 1 败 6 过到 7 过。仍严格核对列集合，并验证旧行无此值时使用原收件人、重开不重复迁移且消息不变。扩大至 `uv run pytest -q tests/daemon/conversations/user_target tests/daemon/conversations/two_node tests/daemon/transport/inbox tests/daemon/inbox -rs`，762 过，缺旧解释器 2 跳过。原问经第三方设备托管后才转交的路线未验证。
- GUI18 C01.1 在前述两个独立测试账号从名册分别打开对方，页面长时间停在“正在读取消息”，输入框数为 0。对照仅使用双方各自从本机 `targets` 取得并独立核对过的稳定用户地址，以 `mobe message send --from "$OWN" --to "$OTHER" --summary "$MARK" --json "$MARK"` 每向各发一次唯一合成文本。3.26 秒、3.55 秒后均报 `USER_DELIVERY_TIMEOUT`，未重发。两台机器只按两条标记核对，收件、发件副本和待发记录均为 0。
- 两个原因分开。名册选中用户，聊天目录只列 Agent，没有查找端口时旧页面一直等待。按 `contract/daemon-request/README.md` 的 UC11，跨账号发送是外部平台推送，需要指定接收设备。这两个隔离账号都没有指定。推送不提供站内双方历史，本轮没有以外部账号、Agent 代发或新建权限绕过该限制。
- #970 `52f921544` 修界面。原版两个新增控制器测试失败，修后该文件 9 过。聊天与组织 603 过，预览和产品对照 17 过。真实 daemon 加本地名册夹具，执行 `MOBE_ACCEPTANCE_DRIVERS=daemon node --test gui/tests/acceptance/org/org-surfaces.acceptance.mjs`，旧版等不到提示，新版 1 过。缺少目标和目录查询中分开处理，仅可重查目录。
- 在 `e5c40d185` 基础上本地组合 #969 的 `58eb2f637` 与 #970 的 `52f921544`，得到 `324de3fa6`。以 `scripts/build/build-wheel.sh` 分别构建内部 macOS arm64 与 Linux x86_64 包，核对校验值和依赖。Linux 离线缓存缺项，用本轮隔离目录中已安装的同版本依赖，核对清单一致并执行 `uv pip check`，未用日常环境。设备、组织和两个用户仍保持原绑定。两个独立浏览器均在本机运行，第二个经测试连接访问 Linux 的 GUI，采用原生双机通信。
- 两端各从原 Agent 对话进入“新建 → 邀请成员 → 成员”，核对同一组织恰有两人，点唯一的“给对方发消息”。出现明确的“当前无法给这位成员发私信。”，1440 宽分别用时 42 和 46 毫秒，390 宽为 32 和 41 毫秒，均为单次点击至提示可见。四次均没有旧消息或输入框。每次点重试只增加一次 `targets` 读取，类型 agent，HTTP 200。两类发信请求 0。返回后原 Agent 输入框恢复，原标记按作者及消息 ID 核对为 6 条和 4 条，五对各出现一次。 组合安装后独立读回，#969 的五组测试问答共十条均为 `fetched` 和 `ACK_RECEIVED`，作者、引用、原会话一致，待发 0。 给人发私信仍不通过。GUI18 的页面修复与跨账号站内投递分开记录，后者涉及契约选择。

## GUI22 与 GUI33 · 两条连接是否真的能执行

**环境与前置。** 2026-12-16。单机隔离浏览器、真实 daemon、两个受管 Pi 进程及隔离测试模型。使用 #967 加 #969 和 #970 的本地组合 `324de3fa6`，包含 #964。测试用户由夹具准备。运行前核对身份已绑定、设备就绪且唯一的本地用户目标为 `local-inbox`。原夹具手工指定用户后未取得本地收件箱，导致自己的成员回复也失败，废弃该次回信判定。第一位从页面启动，第二位经公开启动接口指明成员，两个实际进程都在线才继续。这里不验创建时能否自动启动第二位。

**原路测试。** 在页面上配置“完成后交给”和“需要帮助时问”，从通讯录向该 Agent 依次发送普通结束、要求转交和要求求助三条请求。两轮六次发送均返回 200。自己的成员作为入口，独立历史能按三个测试标记找到回信。换成指定成员，历史只有三条原问。入口确实拿到请求，回信时 `message.reply` 按会话检查本人收件范围，原问属于整个 Agent，结果为 `MESSAGE_REPLY_UNAVAILABLE`。成员没有全体的收件权限，不把授予整箱访问当作修复。

**首个断点。** 两种入口的转交和求助均没有第二个执行者。运行时收到普通完成，标签为空。Pi 提供发送、回复和确认等工具，却没有显式交给下一位的操作，流式执行和结果投影也未传递这个动作。即使普通答复里写了指令，也不能当作路由请求。

**对照。** 保持页面设置、两个真实进程不变，只在临时测试夹具中按两条原问各自的消息编号将入口返回的普通完成替换成明确的 `next`，分别携带 `done` 和 `ask`。两次都匹配对应连接。第二个进程分别在原任务的第一跳返回匹配的标记。该对照证明后端可以执行两条连接，不能证明真实入口提出了请求或用户看到了回复。GUI33 只处理显式动作，原两项保留在 GUI22。

**纯 dev 复现。** 在 `e5c40d185` 重建页面再跑指定成员入口，普通结束、转交和求助的三次请求均为 200。原问逐一返回普通完成，三次都没有下一步。校验在缺少第一条带标签的转交处如期失败。

## GUI17 · 确认回信查询哪台设备

#969 末次提交 `58eb2f637`。架构检查询问在线专用消息是否也要使用设备。回信的唯一构造入口固定为持久服务，接收时同样检查。用同时实现两种在线查询的隔离传输复验，原设备在线而用户地址离线时立即送达，原设备离线而用户地址在线时留在待发。两者都只查询原设备。另设仅在线生命周期的对照，确实只走收件人在线检查。三项临时对照加上 `test_user_return.py`、`test_user_reply.py` 共 29 过。已在 #969 说明，检查通过。四个分片、静态、规范、GUI 和总检查均通过，已交协调者。

## 12 月 16 日 · 跨机回信、名册和转交复验

- GUI17 #969 已合入 `d5057d910`。GUI18 #970 先合入 `a2c1c4746`。用 `git diff --exit-code` 比对合入两项后的 dev 和原双机验收组合，`src`、`gui`、`tests` 无差异。沿用上面五组双机问答及两个宽度的双机名册记录，没有为复验再发送私信。
- 在 `d5057d910` 的隔离目录运行 `uv run pytest -q tests/daemon/conversations/user_target tests/daemon/conversations/two_node tests/daemon/transport/inbox tests/daemon/inbox -rs`，762 项通过，2 项跳过。缺历史安装包的解释器，旧版载荷互通 UNKNOWN。`npm --prefix gui run build` 后，在 gui 下运行 `node_modules/.bin/vitest run --maxWorkers=2 tests/chat-channels tests/features/chat tests/features/chat-entry tests/features/agent-chat tests/app-shell.test.tsx tests/app/sidebar.test.tsx tests/features/org`，603 项通过。真实 daemon 运行 `node --test gui/tests/acceptance/org/org-surfaces.acceptance.mjs`，1 项通过。C01.1 只修复页面等待，外部平台推送没有提供两人的站内历史。
- GUI22 的两条原问分别对应 A08.2、A09.2。入口能够执行后，真实 Pi 普通结束不会按两条连接交给下一位。让受管 Pi 显式选择其中一个动作后，发现下一位执行时入口又收到原问。前者归 GUI33，后者另拆 GUI34 #971。两张只记录根因，不增加原清单的条数。
- 在 `e5c40d185` 给 `tests/daemon/cells/actor/test_routing.py` 的真实收件箱用例增加一次调度。第二位已接收、尚未返回时触发，修前多派一次，修后为零。异步拒收原来只释放内部步骤号，提交异常时占用也未清。加入进程忙与超时的对照，在 `d5057d910` 运行 `uv run pytest -q tests/daemon/cells/actor tests/daemon/harnesses/carrier/headless tests/daemon/dispatch tests/daemon/turns/test_consumed_result_settlement.py tests/daemon/harnesses/python/test_route_terminal.py -rs`，214 项通过。拒收按原号释放，调用方尚未取走结果时不能重复占用有限位置。
- 本机真实 Chrome、隔离 daemon、合成测试主体和两个真实 Pi 进程。页面配置“完成后交给”“需要帮助时问”指向第二位，第一位经页面启动，第二位通过公开 `agent.start` 单独启动。只带 GUI34 时在入口返回处按原问指定动作作为后台对照。固定时间截取只观察到第一种动作，改为等各自结果事件，分别确认第二名返回正确标记。仅凭这个对照不认定原页面会发起动作。
- 同时带 GUI33 和 GUI34 的联合运行改为只观察，未注入动作。按三次页面 `message.send` 返回的原问编号逐条核对两个独立进程。普通结束仅入口执行一次。明确转交和明确求助各有一次入口执行、一次目标执行，分别返回对应标记。此记录限单机双进程。不能由此推断第二名能直接回复原用户。

## 12 月 16 日 · 入口只执行一次，第二位是否真的做了事

**版本与操作。** 对应 #891 的 A08.2 和 A09.2。基线 `d5057d910db1b5138ae6df9d8469e85f33432d30`，联合 #971 `b44e01ef219ced0ab61bdedac4725c2ceb39d7b5` 与 #972 `5af2989310c07529c37f6eca887851cd20b18607`。两个分支改动的产品文件无交集，在同一基线上组合运行。本轮只观察事件，未给进程注入动作或答案。开发源码构建共享 GUI，真实 Chrome、本机守护进程、两个独立的受管 Pi、隔离测试模型和合成消息。每次用新的隔离环境。

1. 从通讯录创建测试 Agent，编辑成员。第一轮选一位具名成员作入口，第二轮用本体作入口。分别把“完成后交给”和“需要帮助时问”指向另一位 Pi。检查并发布，从页面启用第一位，再通过公开的 `agent.start` 指定第二位、无界面模式和测试目录。确认两位均在线，重载页面，从通讯录进入对话。这里没有验证一次点击启动两位。
2. 依次发送三个独立请求。第一条只要求输出对照标记。第二条明确要求按“完成后交给”把任务转给下一位，让他只输出 `B-ACK-done`。第三条换成“需要帮助时问”和 `B-ACK-ask`。两条都要求交出后结束，未在提示中指定工具名。
3. 对每次 `message.send` 核对发送主体和目标。以返回的消息编号匹配本轮接收与结果事件，步骤号去掉内部后缀后再比对原号。检查入口进程、路由判定、第二位进程及其精确输出。保留重复事件，不凭界面文字、发送成功或进程在线推断执行。

| 入口 | 用户要求 | 发送 | 入口实际执行 | 第二位实际执行 | 输出核对 |
| --- | --- | --- | ---: | ---: | --- |
| 指定成员 | 普通结束 | 200 | 1 | 0 | 没有选择下一步 |
| 指定成员 | 完成后交给 | 200 | 1 | 1 | `next / done`，第二位仅返回 `B-ACK-done` |
| 指定成员 | 需要帮助时问 | 200 | 1 | 1 | `next / ask`，第二位仅返回 `B-ACK-ask` |
| 本体 | 普通结束 | 200 | 1 | 0 | 没有选择下一步 |
| 本体 | 完成后交给 | 200 | 1 | 1 | `next / done`，第二位仅返回 `B-ACK-done` |
| 本体 | 需要帮助时问 | 200 | 1 | 1 | `next / ask`，第二位仅返回 `B-ACK-ask` |

两轮浏览器异常、失败请求均为零。转交和求助在这两种设置下通过。另有一项限制，指定成员用 `harness_reply` 直接给原用户回信时返回 `MESSAGE_REPLY_UNAVAILABLE`。本轮记录的是第二位的实际输出，没有证据表明用户收到该输出。未改变收件与回复权限。

**为什么原来会重复执行。** 原问等最终结果时仍在收件箱，入口刚交出任务就可能再次被调度。即使等到第二位交回结果，过早释放原问也会在写入确认前重新派发。#971 用已有在途步骤标记原问，直到确认完成、下一步接手或明确释放。中途超时按成员步骤重试，写入仍指向原问。重试先核对已经写入的失败轮次与次数。

- `uv run pytest -q tests/daemon/cells/actor/test_routing.py -k 'no_reentry or hop_settlement_retry or hop_failure or hop_answer'`。首审后四种并发组合从额外一次变为零。复审后又复现十条异常分支，包括观察器拒绝、记录失败或拒收时暂不可用、自动答复超时或未确认。再模拟失败已写入但确认丢失，两个入口原来均会把一次失败记两次。新增十二条全部转绿。
- `uv run pytest -q tests/daemon/cells/actor tests/daemon/harnesses/carrier/headless tests/daemon/dispatch tests/daemon/turns/test_consumed_result_settlement.py tests/daemon/harnesses/python/test_route_terminal.py tests/daemon/delivery/providers/test_batch_failure_fanout.py tests/daemon/harnesses/actors/test_harness_reply_settlement.py tests/daemon/inbox/origin_custody tests/daemon/routing/addressing/test_id_form_read_aliases.py tests/tooling/architecture/authority/test_inbox_authority_gate.py tests/tooling/architecture/migration/test_authority_migration.py tests/daemon/routing/addressing/test_id_form_mechanism_kind.py tests/daemon/harnesses/carrier/test_carrier_boundaries.py -rs`。368 过，1 跳过。原用例对模型执行器跳过不适用的自动答复分支。独审在 `22b172a8f` 要求修订，`839b37921` 和 `b44e01ef2` 复审通过。
- #972 在 Pi 扩展提供单次选择，适配器与流式进程保留本轮成功选择，最终仍由已有连接规则决定是否交出。修前 8 项失败，重复与重试检查另有 5 项失败，未受管注册检查另有 1 项失败。`uv run pytest -q tests/daemon/harnesses/pi tests/daemon/harnesses/turn_delivery tests/daemon/harnesses/carrier/test_batch_injection_paths.py tests/daemon/turns tests/daemon/cells/actor tests/daemon/harnesses/python/test_route_terminal.py tests/shell/plugins/test_plugin_load.py -rsX` 最终 659 过、3 跳过（两个 Windows 文件系统场景和隔离环境缺少命令行工具）、1 XPASS（#882 的跨节点钩子回信）。
- 基线与 #972 各跑 `uv run python contract/e2e/run-two-machine-roundtrip.py --local`，准备阶段均因组织空间邀请方式被拒，见 KP-444。各跑 `uv run python contract/e2e/run-pac-workflow.py`，均为首个节点超时，见 KP-182。单跑 `uv run python contract/e2e/run-pac-cross-node.py`，#972 六项通过。
- 两分支的结构、模块、行内注释、旧名、Ruff 和 172 项 CI 策略检查均通过。先交 #971，再交 #972。回退时先撤工具再撤调度。两个分支的联合结果不计入已合并数量。进程崩溃后的恢复、跨机转交、安装包和原生壳均未验证。

## 12 月 16 日 · 跨机回信归档与成员转交复审

- GUI17 的 #969 已合入 `d5057d910`。dev CI 49632705687 第一轮分片 4 的作业 152870755817 只失败一条，`uv run pytest -q tests/identity/devices/tailnet/test_retire_recovery.py -k retire_unknown_replays_frozen_target` 在重放前收到 `NOT_SENT`，断言为 `UNKNOWN`。这条用例、身份实现和夹具在合并前后无变更。合入前和分支各重跑原例 1 过，合入后同文件 19 过。按 KP-199 仅在同一次运行重跑失败作业一次，分片 4 的 152889624934 和 gate 的 152907283753 均成功。身份线在 #973 另改夹具。看板已归档 GUI17。
- GUI34 的 #971 在 `b44e01ef2` 能解决同一进程内重交回执。架构检查 49644050044 提出内存计数无法跨进程保留。实际在失败写入后丢回执，重建步骤状态再提交，两个入口的次数均从 1 变成 2。只按原问和第几步判断也不够，下一轮真实执行仍是相同的步骤序号。
- `403c5f414` 删除内存计数推断。每次真正转交生成独立投递号。同一执行的重复结算沿用该号。收件箱在写入失败记录的同一事务内按原问和投递号去重。旧库迁移使用可空列，原来没传编号的调用继续逐次计算。运行 `uv run pytest -q tests/daemon/cells/actor/test_routing.py tests/daemon/delivery/providers/test_provider_failure_settlement.py -k 'failure_lost_reply or duplicate_step_failure or legacy_failure_attempts or new_hop_execution or old_step_cannot'`，修前 5 项失败，补入旧消息号再次使用的用例后 6 项通过。第一进程用隔离库提交失败后直接退出，第二进程重开同库，依次补交、再次执行、再补旧回执，次数为 1、2、2，死信数为 0。这个实验没有恢复整条正在运行的任务。
- 运行 `uv run pytest -q tests/daemon/cells/actor tests/daemon/harnesses/carrier/headless tests/daemon/dispatch tests/daemon/turns/test_consumed_result_settlement.py tests/daemon/harnesses/python/test_route_terminal.py tests/daemon/delivery/providers tests/daemon/harnesses/actors/test_harness_reply_settlement.py tests/daemon/inbox tests/daemon/routing/addressing/test_id_form_read_aliases.py tests/tooling/architecture/authority/test_inbox_authority_gate.py tests/tooling/architecture/migration/test_authority_migration.py tests/daemon/routing/addressing/test_id_form_mechanism_kind.py tests/daemon/harnesses/carrier/test_carrier_boundaries.py -rs`，741 项通过，旧包互通 2 项与模型不适用的自动答复 1 项跳过。运行 `uv run python contract/e2e/run-daemon-restart-survival.py` 和 `uv run python contract/e2e/run-outbox-deadletter.py`，重启通过，待发及死信 7 项通过。双机脚本的本地模式仍在组织成员准备阶段被拒，见 KP-444。完整升级脚本受 KP-428 阻断。
- GUI33 的 #972 在 `5af298931` 遇到两个独立问题。上下文超限后自动压缩并重试，旧选择会误转交或挡住新选择，4 例中 3 例失败。CI 49640691145 分片 4 的作业 152886477050 还查出把路由字段放进了所有执行器的共用结果。原契约测试本地复现，保留原断言。改为在流式执行层核对最终结果，只在同一条任务成功时交回选择。用 `uv run pytest -q tests/daemon/harnesses/pi/rpc/process/delivery/test_cell_route.py tests/daemon/harnesses/carrier/test_carrier_contract.py` 复测共 38 项通过。用 `uv run pytest -q tests/daemon/harnesses/pi tests/daemon/harnesses/turn_delivery tests/daemon/harnesses/carrier tests/daemon/turns tests/daemon/cells/actor tests/daemon/harnesses/python/test_route_terminal.py tests/shell/plugins/test_plugin_load.py -rsX` 复测 `bbaf7ba3f`，723 项通过，3 项跳过，1 项 XPASS，范围同上。复审通过。CI 策略测试首次建立临时仓库出错，改用独立新临时目录后 172 项通过。
- 联合 #971 `403c5f414` 与 #972 `bbaf7ba3f`，源文件逐一核对。用真实浏览器和本机隔离 daemon，分别让本体和具名成员作为入口，页面启用第一位，公开启动操作启用第二位。每组用自然语言发普通任务、完成后交给下一位、需要帮助时问下一位。6 次发送均为 HTTP 200，两条普通任务仅入口执行，其余 4 条逐一匹配原号、第二位执行进程及指定输出，各人各执行一次。浏览器异常和失败请求均为 0。尚未据此增加合入数量。
- 回信另验。用前一轮联合版本 #971 `b44e01ef2` 和 #972 `5af298931` 仅加压缩重试修复的工作树，从原聊天分别要求直接回信和转交后回信。重新从通讯录打开原聊天，只计算发件人、意图和正文均吻合的实际回复。以本体作入口时，原用户收到直接回复 1 条，转交后的指定回复 0 条。以具名成员作入口时，两条原问题均在，指定回复 0 条。收件工具在具名成员身份上复现 `MESSAGE_REPLY_UNAVAILABLE`。自动小结中即使出现要求的文字也不计作回信。该对照只定位回信权限和步骤关联，不改变转交或求助的验收目标。

## 12 月 16 日 · 本体与具名成员直接回信对照

- 对应 #975 中的 KP-464。只取 `d5057d910` 已合入内容，不带 #971、#972。使用两个空环境，本机真实 daemon、Chrome、隔离身份、受管测试模型。每个环境用界面各建一个 Agent，配置两个 Pi 并发布，本体或第一名具名成员作为入口。用页面启用入口，用公开 `agent.start` 补启另一位。确认两位都在线后，从通讯录原入口只发一条，请模型按原消息号调用一次 `harness_reply`，回复“KP回执R1”。
- 按真实调用、重新从通讯录进入后的消息行、独立 `conversations.history` 对照。同一原问和回复分别核实消息类别、作者、文本。两边 `message.send` 均为 200，发起一次回复调用。具名成员收到 `MESSAGE_REPLY_UNAVAILABLE`，仅 1 条原问，符合条件的回复 0 条。本体调用成功，1 条原问、1 条来自所问 Agent 的精确回复。两次各 0 个页面错误和失败请求。回复权限单列，不能凭一次执行确认用户已获答。
- KP-463 对应 GUI18。见本文件前述双机对照和 #970。原卡 C01.1 仍缺站内双方历史，保留产品决策。

## 12 月 16 日 · 迟到的失败回执与恢复读数

- #971 在 `403c5f414` 上模拟原问已确认，以及超过去重期后同号重新入队。前一步迟到的失败回执会让处理继续等待，还会清掉新一轮的占用。调用 `uv run pytest -q tests/daemon/cells/actor/test_routing.py -k retired_hop_failure`，两种结果入口各 2 条，修前 4 条失败，`26052c347` 后 4 条通过，旧步骤不再改新一轮的正文、占用和失败次数。扩大到上一节范围 745 过、同 3 条跳过。跨进程重试 1 次、另一次执行 2 次、再投旧回执仍 2 次。和 #972 `bbaf7ba3f` 一起复跑 6 条真实 Pi 消息，普通两条仅入口执行，完成和求助四条各由两位依次执行一次。两份独审均通过。
- #972 的 CI 49645631201 分片 3 作业 152904184076 在 `test_restore_waits_for_settlement_not_a_wallclock_budget` 读到 19 个、期望 20 个。10331 过、25 跳过、2 个预期失败。原用例单跑在 dev 与分支各过一次。在 `d5057d910` 和 `bbaf7ba3f` 对照，恢复事件已交给调用者且处理函数尚未返回时读状态，两边都为恢复成功 20、在运行 19。处理结束后均为 20。和 KP-259 的超时不同。未发现与在途启动 PR 重复。
- GUI35 #976 `255e087fe` 把进程列表更新放在发出完成通知之前。运行 `uv run pytest -q tests/daemon/harnesses/actors/test_harness_restore_admission.py -k restore_receipt_observes`，成功和失败两例均先红再绿，20 个进程立即与稍后读都为 20。独审通过。恢复、持久化和运行状态等 228 过，E2E-002 通过，跨节点 PAC 6 过。完整 PAC、两机本地准备沿用 KP-182、KP-444 阻断。
- GUI36。重建界面，两个 Pi 分别从 GUI 和指定成员的公开方法启用，重启前在线 2。未发送消息即重启，原版 `d5057d910` 和 #976 都是恢复成功 1、失败 1。增测本体在重启前已向用户成功回信，仍复现。只按临时摘要比对编号，原本体的目录存在自己的会话，恢复时却拿到具名成员的编号，具名成员启动时没有收到原编号。本体报会话找不到。不能将恢复计数正确算成两个成员已恢复。

## 12 月 16 日 · 双 Pi 分别恢复原会话

GUI36 · #977 `e147bddbe`，基线 `909b8f475`。单机隔离测试环境、真实 Chrome、daemon 和两个受管 Pi 进程，使用专用测试模型。按 GUI35 原步骤启动同一 Agent 的本体和具名成员，保留本地状态，关停并重开测试 daemon。修前两个进程都能启动，重启只能恢复一个。#976 已在状态发布顺序上独审和 CI 通过，交协调者。即使读数准确，另一个进程仍因找不到原会话而失败。

1. `uv run pytest -q tests/daemon/sessions/test_session_ref_resume.py -k learned_sessions_stay`。具名、本体和具名、两位具名共三例。定期采集时已有成员名，回写时却都写给本体。带原成员名保存后重开原库，各自取回原编号。
2. `uv run pytest -q tests/daemon/harnesses/pi/connections/test_sessions.py -k empty_rpc`。隔离 SDK 启动两例。Pi 1.2.0 在首聊前未落文件，恢复拒绝。新建 RPC 会话时按 SDK 原路径独占保存文件头与已有条目，再经 SDK 读回。原号、零消息均成立。另删测试副本文件再尝试恢复，仍然拒绝，不新建替代会话。
3. `uv run pytest -q tests/daemon/desired_state/state/start/test_desired_state_start_timing.py -k ready_pi_members`。仍能复现重启时两人都在线但编号改变。等 6.5 秒再关闭才保留编号。首轮定时观察之前就随启动确认保存已有 Pi 编号，立即关闭重开也能续接。
4. 以上 6 项从失败转通过。定向回归 773 过，2 项仅限 Windows。分别在首聊前和收到一次回复后立即重启，两组均尝试 2、恢复 2、失败 0、延迟 0、运行 2，成员目录与各自会话编号匹配。已有对话在重启前后的两条旧消息编号、作者、正文及会话不变。刷新原窗可读，再发新标记也得到匹配回信。
5. 另记观察。重启前目标目录列出本体与具名成员，重启后只列本体。按成员地址直发，两次收件状态均为 `fetched`，观察窗口内未见具名进程执行。此结果不证明成员能单独被用户寻址，也不纳入原会话恢复。跨机和安装包未测。

## 12 月 16 日 · 转交回归与协调进度

#971 `87be899ef` 已独立复审。测试替身补可选执行编号，同时断言普通失败不携带编号。定向 793 过、3 跳过。CI 49653007048 的作业 152930647625 中，跨进程锁用例等待约 5.36 秒超过 5 秒上限，符合 KP-406，单独重跑原文件 17 过。#972 的恢复读数失败分片重跑通过，仍待 #971 合入再联合复验。#975 已按索引决定修正 KP-463、KP-464 两节，独审和 CI 通过，交协调者。

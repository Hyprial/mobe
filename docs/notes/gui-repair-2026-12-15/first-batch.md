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

# 15　逐条补测与邀请别名纠偏

当前状态：未实现

状态行指 #1239 建议的长期核查机制。这次实测已结束。以下样本追加到[逐命令](latest-cli.csv)和[逐方法](latest-methods.csv)。保留[原始分层](10-proof.md)，方便区分新增证据和原口径。时间为 2026-12-21（上海），macOS arm64，独立工作树、短临时路径、隔离 HOME 与测试数据，使用源码环境和原生后端。没有接入日常账号、服务管理器或外部组织。

## 232 条 CLI 路径，全部有进程样本

在 `84802b5f36a05ad8c92884e262eb0dcb7948b8cc` 补测下表。加上前次 221 条，按路径去重得到 232 条。这里问的是“是否让命令在单独的进程中走到至少一个有业务意义的分支”。命令重名、别名仍按路径计。未据此认定 232 项成功、789 个参数均已组合运行，或在安装包上均有同样结果。

| 编号 | 动作与前提 | 观察、限制 |
|---|---|---|
| C001 | `login --json --no-open`，受控身份服务、设备准备 | 5 例含新建、经 init 后登录、设备不可用时身份成功、拒绝和真实中断取消。成功时同一 daemon 进入服务阶段。未用外部账号 |
| C007 | `gui --no-open --json --port <临时端口>` | 真实 daemon 驱动，Chromium 到达 `CONNECTED_READY`。关 GUI 后原 daemon 仍在 |
| C030 | `daemon run` | 独立进程，真实 ping 读回同一个 PID，测试结束后回收 |
| C032 | `daemon restart --json`，无服务管理器 | 无账号的 bootstrap 进程重启后 PID 变，阶段不变，可停止 |
| C005 | `doctor --json`，对隔离实例模拟未登记系统服务 | 退出 0，14 项中 8 正常、6 告警，涉及升级步骤、daemon 服务、网络边车、设备密钥、投递路径、PAC 清理。不能由顶层成功推断全部健康 |
| C033 | `daemon service status --json`，同上 | 退出 0，服务 installed、loaded、running 均假，supervision 为 unsupervised。同时显式拉起的 daemon 可用。服务状态与进程存在要分别判断 |
| C034 | `daemon service install --json`，无交互、无 `--yes` | 退出 1，`CONFIRMATION_REQUIRED`，未调用系统命令，未安装 |
| C035 | `daemon service uninstall --json`，同上 | 退出 1，`CONFIRMATION_REQUIRED`，未调用系统命令，未卸载 |
| C036 | `daemon upgrade --json`，源码环境 | 退出 0，`ok=true`、`skipped=true`、`installKind=developer-local`，没有执行升级 |
| C038 | `daemon upgrade apply --json` | 退出 0，无待重启事项，升级步骤 3 条、待办 0，原 PID 未变 |
| C039 | `daemon upgrade run --json` | 退出 0，同 C036 跳过，没有验证下载、替换或迁移 |

复核办法如下。临时观察程序只负责选用已有入口、隔离与归类，未随 WIP 加进产品。命令中的临时目录每轮新建。

1. `uv run pytest -q --tb=short --basetemp=<短路径>/t tests/integration/login_daemon_first tests/integration/cli_ensure/test_bootstrap_restart.py` 得到 6 通过、2 条依赖警告。重启用例经 `unsupervised_entry.py`。
2. 复用 `gui/tests/acceptance/support` 的 `startRealDaemon`、`startActualGui`，合成测试设置，启动并比对 ping，浏览器就绪后先关 GUI 再复核 daemon。
3. C005、C033–036、C038–039 在单独 Python 子进程调用 `mobe.cli.main`，传表中参数。临时入口把 `ServiceManager._run` 限于模拟 `launchctl print` 未找到目标服务的返回，退出码 113，错误文本使用本轮实际 label 和测试域。禁止其他系统服务操作、自动安装与真正的升级。第一次桩的报错域不匹配，C005、C033 得 `SERVICE_MANAGER_FAILED`，按实际格式改正桩后取得表中结果。此差异只说明夹具不能随便拼诊断字符串，未判产品缺陷。

## 275 个方法还缺什么证据

[第一次补测](10-proof.md)把返回内容分成几层。原先的 124 个结果包中，82 个在 `711da4aa4` 已有直接或页面结果。其余 42 个中，22 个有后续独立 IPC 结果或页面记录，20 个在这一分组时只凭 HTTP 宿主用例，宿主可带替身。因而本版在方法表中把后者显式标出。M159 此后另有下文的真实调用加成员服务替身。这里按当时的依据分层，未反向改写[第一次补测的原表](../../notes/cli-gui-1239-2026-12-20/follow-e113d073.csv)。

原来的 14 个未观察到普通返回的方法，后续分解为 1 个已接到首帧的流 M101、以下 9 个取得受控应用返回的方法，以及 4 个仍只有拒绝的入口 M255–M258。M255–M257 见 [A18](14-close.md)。另有 12 个占位独立列出。注册、进入处理函数、受控返回、独立进程、用户完成操作各有不同意义。

### 受控应用补测

在同一 `84802b5f3` 工作树，临时测试经 `METHOD_REGISTRY.invoke`，构造本机 IPC 来源和测试应用对象，保留实际方法处理函数，以仓库测试的业务对象、端口或替身控制前置条件。以下为可重建的配方，**未穿越真实 IPC 套接字**。`uv run pytest -q -s --tb=short --basetemp=<短路径>/r <临时测试文件>`，最终 8 个场景断言成立，含一条预期拒绝。临时文件非仓库用例，下面的原始用例单独运行只覆盖各自的层。

| 方法 | 建立条件与仓库定位 | 复核结果和未测边界 |
|---|---|---|
| M154 `org.address`、M171 `org.request_policy.set` | `tests/daemon/org/network/request_mailbox/test_policy_and_address.py` 中 `test_policy_lifecycle_uncommitted_create_recovery_authz_and_zero_secret_logs`，经测试准入端口转到原处理函数 | 开启、关闭、重开共 3 次策略返回和 1 次地址返回。未向外网发放地址 |
| M170 `org.request` | 同目录 `test_requester.py` 的 `test_renamed_invite_checks_directory_uuid_before_join`，模拟批准邮箱和返回空步骤的加入动作 | 两次调用，仅一次加入。未验证真实审批者或设备接入 |
| M162 `org.join.preview`、M161 `org.join.confirm` | `tests/daemon/org_membership/invites/test_preview.py` 中 `test_checked_invite_confined_to_current_session`，控制时钟、设备、解码与服务端口，使用实际会话 preview/take | 预览无写入，确认一次，再次消费报 `INVITE_INVALID`。未验证真实外部邀请 |
| M163 `org.leave` | `tests/daemon/org/cell_actor/test_org_cell_actor.py` 的 `joined_org`，两个临时 OrgFS 副本与合成网络 | 先预览，再带 operationId 和 deviceIds 确认，得到完成状态。未验证跨物理机撤权收敛 |
| M244 `user.provider.login.callback` | `tests/core/edge/adapters/provider/magpie/test_accounts.py` 的 `test_callback_reads_that_flow_and_drops_tokens`，真实账户对象与受控管理端、策略 | 回调后按同一流程读回，无凭据回显。未使用真实提供方 |
| M245 `user.provider.login.cancel` | 同文件，使用 subscription 类型的合成登录流程 | 反复开始后按原流程号请求取消，返回接受。未验证提供方侧撤销 |
| M254 `user.provider.update` | 同目录 `test_switches.py` 的 `test_model_effort_selection_restores_reasoning_and_image_defaults`，账户对象加模拟管理端 | 保存、重读修订，旧修订再保存报 `MODEL_CONFIGURATION_CONFLICT`，仅写一次 |
| M258 `userKey.sign` | `tests/daemon/user_key/test_signer.py` 的 setup，合成 TEST 用途、受信条件和组织集合 | 领域签名及核验成立，同用途经方法注册表得 `CALLER_NOT_AUTHORIZED`。此处通过的是拒绝断言 |

首次临时测试 5/8，修正流程类型、测试 actor 清理接口与应用预授权端口后 7/8。最后一项原先预期签名可从 IPC 成功，核对实现后改为断言其拒绝。未改产品，未把拒绝改记为签名成功。

| 编号 | 对象 | 观察 | 建议 |
|---|---|---|---|
| A19 | M258 | `src/mobe/core/app/user_key/ipc.py:48–51` 组装的组织集合为空，`service.py:79` 校验成员关系。测试传入已获授权的领域身份能签，换成 IPC 组装的主体不能签。默认也未启用测试签发条件 | 登记可用的调用主体与用途。保留拒绝测试，由业务负责人确认面向何种调用方，不能据方法名承诺普通操作员能签，也不能移除鉴权 |


## #1585　从邀请一人出发，为什么两个命令只算一个处理入口

`dev@0b46210d222f231de121df6372e29522c1fa4292`，相对 `5fbc18951` 修订了组织邀请失败时的引导、文案、测试和记录。此批只复测相关路径，未把前一次的全表运行时间挪到此版本。后续[全表复采](16-recheck.md)另计。

用户想生成邀请链接时，帮助里可以看到 C123 `org invite` 和 C142 `org group invite`。两者在 `src/mobe/cli/commands/org/commands.py:284,291` 注册到同一个回调，见 `org/member/commands.py:36,61`。按回调文件和行号核对 232 行，这是唯一重复的一对。组织邀请不等于把人加入聊天群。两个命令都先 `M172 org.resolve`，再 `M159 org.invite`。

用 `gui/tests/acceptance/support` 的 `startRealDaemon` 分别选 `registryDouble` 或 `membershipDouble`，在临时组织 `org.create` 后，对两个命令分别使用 `<org> --json`、`<org> --verify-account --json`。仅记请求名、参数键、核验开关及退出结果，不保存链接和邀请值。共 8 次独立 CLI 调用，表内每格两条路径均一致。

| 条件 | 默认值，仅发送 org | 加核验，另发 verifyAccount=true |
|---|---|---|
| 仅登记服务替身 | 退出 1，`MEMBERSHIP_NOT_INITIALIZED` | 退出 1，`IDENTITY_UNBOUND` |
| 成员服务替身 | 退出 0，返回 v3 | 退出 1，`IDENTITY_UNBOUND` |

`gui/src/features/org/impl/dialogs/InviteDialog.tsx:55` 调用 `createInvite(orgId, true)`。`gui/src/features/org/impl/api/org-request-api.ts:748–751` 的可选参数默认值不代表该弹窗的实参。把弹窗与 CLI 的默认行为直接等同，会漏掉同一准备条件下一个能出链接、一个要求登录的差异。

| 编号 | 对象 | 观察 | 建议 |
|---|---|---|---|
| A20 | C123、C142、M159 | 原先按命令路径和方法名分别归入“有对应请求线索”和“仅部分或相近”。现均列部分，两个别名的核验分支对应该弹窗。用户是否应获得未核验链接的 UI 入口待裁定 | 核查单元至少包含场景、主体、参数分支与结果。CI 合并别名下的功能判定，保留每条路径的可用性测试。不可为追求覆盖率添加绕开核验的按钮 |

### 本轮执行与判读

- `uv run pytest -q --tb=short --basetemp=<短路径>/t tests/shell/request_http/test_errors.py tests/daemon/org_membership/invites/test_preview.py tests/daemon/org/network/request_mailbox/test_policy_and_address.py tests/daemon/org/network/request_mailbox/test_requester.py tests/daemon/user_key`，236 通过，2 条警告。
- `npm --prefix gui run test:unit -- tests/features/org/org-overview.test.tsx`，32 通过。覆盖 `MEMBERSHIP_NOT_INITIALIZED`、`DAEMON_RESTORING`、`DAEMON_UNAVAILABLE`、`HTTP_NOT_READY` 的分类提示，以及 `ORG_ACTOR_TIMEOUT` 的已派发 504 结果未知、不能自动重试。
- `npm --prefix gui run build` 构建通过，有警告。进入 `gui/` 后运行 `MOBE_ACCEPTANCE_DRIVERS=daemon,contract-mock MOBE_ACCEPTANCE_ACTOR_BACKEND=native node --test --test-concurrency=1 tests/acceptance/org/org-invite.acceptance.mjs`，5 通过。3 例用真实 daemon 和受控组织依赖，弹窗核验为真，单次请求得到 `IDENTITY_UNBOUND`、引导登录、未生成链接、无额外策略请求。即使标题提到网络未就绪，该次未要求核验的准备请求命中 `MEMBERSHIP_NOT_INITIALIZED`，网页实际先遇到未绑定身份。剩下 2 例为契约模拟的普通与 390 像素窄屏弹窗成功，返回 v4。均不据此认定外部入组完成。
- [上游实机记录](../../notes/invite-guidance-57-2026-12-21/recheck.md)另有 503、500 后恢复到 200 的记录。该记录来自 #1585 作者。本次独立执行只确认上述命中条件，网络未就绪文案在真实页面的复现仍未取得。

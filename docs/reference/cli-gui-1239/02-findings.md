# 02　差异、缺陷、文档和测试问题

当前状态：未实现

本次只登记。没有修产品、放宽断言、扩充基线、替负责人批准例外或批量创建 issue。未裁定的条目留给 #1239 讨论，已有裁定和已知问题沿用原编号。

**第 31 篇新增。** [A30–32、D16、U25](31-model.md)含模型参数、操作说明、程序选择落点、私聊静默与验证条件。两种宽度、16 组模型选择、各自版本的拒绝和未测范围都可回查。

**补验 A15、U24。** [第 09 篇](09-journey.md)把启动准备、单停、全停和回报未知分开。启动失败有环境前置条件，不能全计作产品缺陷。

**跨版本入口。** 请查[最新的 277 个方法](latest-methods.csv)、[232 个命令动作](latest-cli.csv)与[92 项调查记录](findings.csv)。[第 30 篇](30-main.md)新增 M276、M277 以及 13 个原方法的声明复核。正文保留各次取样时的数目与证据。

[合并索引](findings.csv)包含后续复测。新增 A25–A27、D14、U21 和 U22 见[入口与结果复查](29-controls.md)。上一轮有 T10 [本机操作者范围](27-topology.md)和 T11、U20 [模拟与真实的差别](28-mock.md)。每项只登记一次，后续结论保留样本版本。

追加 [A23、A24](25-screens.md)。涉及九条包装器命令、群成员移除。把产生请求的代码打进构建后仍不能单凭静态匹配判定用户能用。

新增 [T09](22-invites.md)。读组织地址时，受控网络条件下的具体错误在返回前变为通用码。[最新核查和适用范围](23-observations.md)提供完整分母。[身份准备](19-controls.md)、[重连](20-stream.md)、[配对与退出](21-devices.md)补充了 U01、U02、U05、D09 和 T04 的判断。

全量[问题与边界索引](findings.csv)可按类别筛选。[后续复验](16-recheck.md)补记防线、终端及新版请求结果。补记 [A19、A20](15-actions.md)，覆盖签名调用方限制、两条邀请命令的别名与参数差异。建议对照[最新命令表](latest-cli.csv)和[最新方法表](latest-methods.csv)，本页统计保留原采样。

**新增问题索引**　[08](08-delta.md) U11–13。 [11](11-followup.md) A17 改名、D07–08。 [13](13-devices.md) D09–10、U14–15。 [14](14-close.md) A18 密钥、D11–13 和上游旅程的原缺口编号。建议与[逐命令](latest-cli.csv)、[逐方法](latest-methods.csv)、[各动作正反例](intent.csv)一起筛查。同一现象可能有多个观察位置。

下列命令与方法数量是主样本 `35ad2673f`，补充复现会注明轮次。配对等变更、后续 U11–U13 和最新 GUI 结果详见[增量](08-delta.md)。按用户旅程核对的 14 项问题及名称差异见[蓝图复核](09-journey.md)。

## 先看可能影响用户的事项

| 优先讨论 | 现象 | 已能确认 | 仍需决定或验证 |
| --- | --- | --- | --- |
| A03　一次性放弃 | 选择不注册，冷启动仍可进入安装路径 | 受控管理器收到 1 次安装请求，显式阶段为 0 次 | 立即检查原生壳单次启动语义，专用机验证是否实际注册 |
| A09　例行任务 | 删除不存在的任务提示响应无效 | 合法布尔结果在 CLI 映射成 `INVALID_RESPONSE` | 应显示“已不存在”还是领域错误，由产品决定 |
| A01/A02　自启 | GUI 无状态控制，默认行为与帮助不符 | 浏览器查找、注册表、控制流三条证据相符 | #1238 范围、是否持久关闭、#1235 归因 |
| A06/D01/D05　分派 | 旧表仍称删除没有契约，且遗漏 58 个公开叶子 | 已有预览、执行、独立读回。矩阵自身覆盖规则不成立 | 更新分派依据，避免重复开发或漏项 |
| A11　写入职责 | 同一命令的不同身份走不同写路径 | 代码存在本地写状态和 daemon 请求并行分支 | 是否保留离线能力、由谁串行化、如何验证同一结果 |
| U02/U05　验收 | 不可用能力回归用例在准备阶段失败，结果匹配词也已过时 | 身份拒绝、12 与 16 的差异可独立复核 | 修订验收前，勿据此宣布所有入口已验收 |

所有原始候选均在[逐行索引](review-queue.csv)中，以编号回到[命令](cli.csv)或[方法](methods.csv)。同一行可有多个标签。按问题相加会重复。以下“未定位”指明查找范围，保留人工核查的必要性。

## A　功能、操作和职责

| 编号 | 对照位置 | 发现与影响 | 结论及后续核验 |
| --- | --- | --- | --- |
| A01 | C033–035、213，#1238 | 系统服务状态/安装/卸载由本机管理器处理。探活、升级与服务面板均不能回答自启是否生效 | 确认这三页没有对应入口。旧业务线允许本机引导，issue 请求受控开关。见[自启专案](06-autostart.md) |
| A02 | C213，`commands/init/init.py` 210–215、268–307 | 帮助说非交互默认不变，默认显式安装分支实际执行 | 说明与执行不一致。默认注册已有测试 |
| A03 | C033–035、213，`common/daemon_start.py` 531–554 | 冷启动自动安装先于显式参数处理。原生壳下一次普通启动也会请求注册 | 受控复现。关闭一次、永久停用、现在停止要分别约定 |
| A04 | C032、037、217，M099、231、069 | CLI 重启编排和设备状态真实存在，网页 `daemon.restart`、`user.device.list` 拒绝。`autoupdate.status` 可用，`autoupdate.history` 只占位 | 实点“重启”和“版本记录”均提示暂不可用，未发相应请求。设备授权状态与用户设备列表需分别验 |
| A05 | C071–072，M078、068 | `config.get` 有 IPC 且按决定不对 HTTP 暴露。`updateTrack` 初始化前读写安装事实，初始化后两种更新设置可走 `autoupdate.configure`。其他键另有本机处理 | 临时 home 内 `forwarding.mode`、`org.fetchSource`、`dispatch.reminder`、`modelBinding.operationLimit` 均由 CLI 和独立 IPC 读回。`autoUpgrade`、`updateTrack` 返回 `INVALID_CONFIGURATION`，本构建未取得正例。见 `cli/commands/config/settings.py` 58–87、132–258 和 [d-cli-version-config-get](../decisions.md#d-cli-version-config-get) |
| A06 | C082–084，业务矩阵 146–147 | “无 MethodSpec/HTTP”把两件事混在一起。Agent 删除已有两个 HTTP 方法。授权有 MethodSpec，`agent.grant`、`agent.grants`、`agent.revoke`、`agent.grant.check`、`agent.grant.visibility` 均无网页绑定 | 删除已实测取消与确认。两个合成 Agent 用 JSON 数组范围授予、列举、撤销并重读成功。普通字符串范围被拒。`check` 和 `visibility` 是假设判断，不能当作已保存的权限 |
| A07 | C143–153，M140–144、216–222 一带，按原名定位 | 查看暴露、发布、模型网关、授权与撤销、停止暴露是不同操作。`network.unexpose` 无网页 HTTP，`network.expose` 有。撤销一条授权不会自动证明端口已关闭 | 非对称入口，保留“后续”范围待核。非法目标拒绝，未发布真实服务。现有界面能管理某些服务不代表可管理每种暴露 |
| A08 | C154–177，业务矩阵 178、184 | 22 个 `orgfs.*` 方法都有 HTTP，实际组织页面采到 `ls`、`spaces`、`status`、`members` 四种。其余 18 个在本轮网页消费扫描未定位 | 本机 CLI 写读、移动、入回收站、导入、导出、恢复均有读回。通用文件操作与组织页刷新分别计。`org work` 只读快捷方式另列 |
| A09 | C207，M212 | 无同名任务时，真实 CLI 内的 `routine.remove` 请求返回 `removed=false`，外层退出 1 并报 `INVALID_RESPONSE`。同环境下 list 有结果，status 给 `ROUTINE_NOT_FOUND` | 复现命令与源码见下。用户难辨“目标已不存在”与“响应坏了” |
| A10 | C113、140、169、181、190 | `agent args set` 的 `--` 之后内容属于被传参数。把 `--json` 调回前部后取得 `AGENT_NOT_FOUND`。坏的导入源、站点预检、配置档创建各见 `ok=false` 且无顶层 code。流式事件查询失败输出在 stderr | 用法、结构化业务错误、流式失败分栏。应核对各自契约，不能据此断定四处都违反 JSON 规范 |
| A11 | C190–191、197–198、201–202 | `workflow reset` 的 worker 分支走 `pac.flag.reset`，另一分支直接使用 `PacGraphStore` 与 `PacReactor.reset_flag`。`notify resend` 也从本机打开库。概览发布是读取、写入空间和本机记录的组合 | `cli/commands/workflow/control.py` 64–96、119–134 和 `overview.py` 38、82、111。先核对并发、停机约束、重试和写入权威。没有并发损坏的实测结论 |
| A12 | C110，KP-469 | 终端交接涉及本机描述符，不能按 HTTP 普通请求估算接入成本 | macOS 多次失败，详见下文。保留 CLI/原生角色，单独定义平台验收 |
| A13 | C001、124、217–232 | 身份登录、组织加入、本机设备批准、用户收件设备选择、移动端配对属于不同权限。浏览器可提交某些登录/加入动作，不等于获得设备管理权 | 当前移动准入只含 8 个单次方法及 1 个流。未实测真实账号、跨机审批或真实手机，不提议默认扩大 |
| A14 | C046、183、184 | `socialware install`、`host status`、`host create` 命令本身实测 `COMING_SOON` | 预留，不能拿来证明 CLI 已实现。C182 主机列表有结果 |
| A15 | C006、028、050–054、066、087、093–094、142、178–181 | `log` 读文件与 `log.page` 分页、`ps` 与 `daemon.status`、`message.ack` 与标已读、回信与发帖、建群与建会话分组、`down` 与 `agent.stop`、本地密钥与授权记录、通用与定向邀请、网络 profile 与个人资料都需按结果核对 | 这些组合均禁止仅靠名称或父菜单判断一致。`message.send` 网页参数约束更窄，目标、摘要、幂等键单独列 |
| A16 | C016–022、187、205–206 | 旧表有的范围写“后续”或“无专用页面”，当前代码已有路线、身份或任务列表消费线索 | 可能只是嵌入别的页面。尤其 `workflow.list`、`routine.list/status` 有属性引用，绑定态直接请求遇到身份拒绝。需看到实际可操作身份和结果才改结论 |

### 怎样复查 A09

在隔离的已绑定测试 home 确保测试名没有登记。使用该 home 的同版 CLI 和本机操作员入口。`routine remove` 仅对这个不存在的合成对象执行。

```sh
mobe routine list --json
mobe routine status audit-absent --json
mobe routine remove audit-absent --json
```

同一隔离条件下，通过 Python 返回事件只记录 `CliRuntime.request` 结束时的方法名、键集合与布尔值，未改动结果。`src/mobe/core/edge/api/request_catalog/routine/control_schemas.py` 120–123 允许 `removed` 布尔值，[命令实现](../../../src/mobe/cli/commands/routine/commands.py) 239–251 只接受 true。无操作员证明的独立 IPC 请求在前一层得到 `PAC_PRINCIPAL_UNVERIFIED`，不能用它推断同一业务条件。已有正常移除测试通过亦无法覆盖这次不存在分支。


## G 与 L　界面、接口和本机边界

以下数字对应 `35ad2673f`。后续 UI 与手机配对有变化，见[新一轮差分](08-delta.md)。按[队列](review-queue.csv)的“关注项编号”包含下列串筛选即可取全，命令号与方法号使用独立分母。

| 标签 | 命中 | 如何核查 |
| --- | ---: | --- |
| G01 | 74 条命令 | 未定位到意图一致的界面入口。优先看用户是否应能完成任务，不能据此给 74 项全立开发单 |
| G02 | 49 条命令 | 部分覆盖、同一方法只用另一种参数、只读或只到预览。逐项看“核对重点”，尤其是授权对象、范围和撤销 |
| G03 | 5 条命令、12 个方法 | C032、217 的候选网页方法是占位。另 3 条命令见 A14。12 个名字有契约与例子，绑定态实测同源 HTTP 均为 `404 METHOD_NOT_FOUND`，不可当已上线 |
| G04 | 98 个方法 | 未开放 HTTP。按调用主体、生命周期、特殊传输、仅内部调用等逐一裁定，不能给浏览器自动补桥 |
| G05 | 25 个方法 | 已有 HTTP 且非占位，未定位网页消费。18 个属于 OrgFS。其余为 `adapter.status`、`agent.model.cancel`、`agent.secret.provider-list`、`doctor.model-catalog`、`onboarding.device.ensure`、`onboarding.initialize`、`progress.list`。其中有引导/阶段专用和可能由其他视图替代的项 |
| G06 | 94 个方法 | 未定位 CLI 主动作，含 12 个辅助。反向核查 GUI 专用、多阶段上传、消息内部协议是否真需要独立命令 |
| L01 | 37 条命令 | 本机或混合操作。检查离线必要性、可否代理、谁能发起、持久化位置和失败后恢复。按整条命令豁免会漏掉其中的在线分支 |

G03 方法完整集合为 `agent.library.list`、`autoupdate.history`、`avatar.image.read`、`avatar.image.upload.append`、`avatar.image.upload.begin`、`avatar.image.upload.commit`、`avatar.list`、`avatar.set`、`conversations.find`、`conversations.title.set`、`daemon.restart`、`user.device.list`。即使生成了客户端、mock 展示成功、控件上有文案，实际可用性仍需查会话与真实动作。

## D　文档缺口与误报

| 标签 | 命中 | 说明 |
| --- | ---: | --- |
| D01 | 58 个公开叶子 | [GUI 业务线矩阵](../../../gui/docs/business-lines/README.zh-CN.md)第 6.1–6.5 节按完整命令和能展开的明确分组比对。224 个公开叶子对上 166 个，另有 4 个兼执行组。第 6.6 节旧统计不宜继续作为覆盖证明 |
| D02 | 38 新侧、24 旧侧 | [C00 阶段表](../../design/daemon-request/c00-command-mapping.json)的 218 条和本轮 232 条交集 194。现有命令查 C 行，历史独有查 H 行。保留历史原文件，另生成当前投影 |
| D03 | 163 个公开命令 | `skills/mobe/**/*.md` 未命中完整 `mobe <命令>` 的最长匹配，含隐藏于上下文、表格省略前缀等可能。适合筛帮助缺口，不要求 skill 列出所有命令 |
| D04 | 96 个方法 | `contract/**/*.md` 和 `docs/guides/**/*.md` 未命中完整方法词。未计生成 JSON、设计档和代码。单词方法如 `ps` 即使命中也可能与该方法无关 |
| D05 | 16 个反查项 | `user bind/unbind/whois`、`user bindings audit/withdraw/publish`、`adapter pin/unpin`、`org pending` 这 9 条旧路径和 `agent runtime *` 没有当前同路径。`squire setup`、`agent link *` 与四个 `link.*` 为历史说明。`workflow history *` 仍匹配隐藏的两条，未误作删除 |
| D06 | 85 个公开命令 | `docs/guides/**/*.md` 与 `contract/cli/**/*.md` 同样按完整命令查。可与 D01、D03 取交集先查用户最难找到的操作 |

**三类应分别处理。** 当前指南明确写反或引用退役路径，优先核查。只缺全文命中，需再查同义词、页面和分组说明。历史设计、退役清单、只追加证据保存其时态。例子数量、skill 行数、产品帮助三者都不能替代可用性。

## T　请求、错误及验证盲点

| 标签 | 命中 | 观察及判定 |
| --- | ---: | --- |
| T01 | 68 | 67 个方法把校验交给处理器，另有 `identity.users.list` 的兼容分支。检查输入、输出、未知字段及旧调用方，不能仅凭 schema 跑通宣称线上一致 |
| T02 | 81 | 没有命名例子，均未开放 HTTP。按 IPC 和角色专用协议补测试计划，不能要求 Contract Mock 无条件覆盖 |
| T03 | 10 | 把 HTTP 例子直接套 IPC schema 会产生 19 条表象冲突。按运输层投影后未见这些错误。见[逐例记录](../../notes/cli-gui-1239-2026-12-20/examples.csv) |
| T04 | 1 | `daemon.subscribe` 采用流。普通单次 IPC 失败，页面运行中再次用 HTTP 发起得到 `429 HTTP_BUSY`。既有页面流、并发上限和普通请求须分列，单次探针不足以认定流不可用 |
| T05 | 2 | `onboarding.initialize` 和 `onboarding.device.ensure` 在已绑定会话不可调。需验证目标阶段与合法调用者，不可仅看生成 SDK |
| T06 | 19 | 构造条件触发 HTTP 500，业务错误码仍有辨别力。核对是否为预期映射，以及客户端能否区分不存在、权限和暂不可用 |
| T07 | 49 | 幂等元数据缺省，含 26 个写方法（重试 never）和 23 个读方法（safe）。见 `method_spec.py` 约 280 行。缺省不说明服务端没有去重，写方法未经确认不得自动重试 |
| T08 | 137 | 契约自报例子缺口。123 个缺 empty，19 个缺 domainErrors，5 个重叠。既有说明随方法收录。缺一种示例与无示例分开核对 |
| T09 | M154、C125 | [组织地址](22-invites.md)在隔离环境中将未声明的 `MEMBERSHIP_NOT_INITIALIZED` 折叠为 `DAEMON_ERROR`。网页、CLI 与 IPC 一致，内部原因丢失。需裁定哪种可公开提示有助于恢复 |

T06 逐类复核。7 个 OrgFS 查询使用不存在空间，均为 `unknown-space`。`routine.list/status` 与 `workflow.list` 返回 `PAC_PRINCIPAL_UNVERIFIED`。4 个 `user.provider.*` 在隔离环境返回 `SERVICE_UNAVAILABLE`。两个 adapter、一个 auth 操作查询和两个会话查询返回各自的不存在码。这里没有 19 个真实服务故障的证据。第一个要问的是 UI 收到这些响应后是否误提示断网、重复写入或隐藏应有的重新授权入口。


## U　测试、门禁及未确认风险

[浏览器逐文件账](../../notes/cli-gui-1239-2026-12-20/browser.csv)与[Python 例外账](../../notes/cli-gui-1239-2026-12-20/test-exceptions.csv)保留首轮结果。重试仅说明改变了什么条件。

| 编号 | 入口与条件 | 结论 |
| --- | --- | --- |
| U01 | `gui/tests/acceptance/feed/withdrawal.acceptance.mjs` 的撤回后空态，1440 和 390 两种宽度 | 等待“还没有动态。”超时。`44016528f` 真实页面显示“当前仅显示本机动态。要找回其他设备上的动态，请先完成本人设备配对。”。临时副本改等实际文案并加独立历史核对，两个宽度共 8 个 Node 测试项通过。发布标志由真转假，旧编辑入口得到 `BLOCK_NOT_FOUND`，前后历史条数均为 3，草稿保留。原验收仍失败，需裁定文案与场景前置 |
| U02 | `gui/tests/acceptance/shell/remaining-unavailable.acceptance.mjs` 64–76 | 为 Agent 准备 `message.send` 时缺合法会话，返回 `SENDER_NOT_AUTHENTICATED`。尚未走到待验证 UI。先验证夹具身份和允许的发送路径，不能据此说 12 个页面操作均失败 |
| U03 | `mobile-pairing-scroll.acceptance.mjs` | 首轮从仓库根直接拉起，Vite 未解析 `@/lib/utils` 等，含父项 7 处失败。切至 `gui/` 后 7 项通过。仅手机尺寸与模拟 bridge，不涉及真机扫码 |
| U04 | `dev-tools.acceptance.mjs` | 首轮 mock 在资源构建重叠时见文件不存在，后续串行 2 项通过、2 条驱动过滤。真实 daemon 场景通过。原因保留为环境相关假设 |
| U05 | `scripts/verify/gui_wiring_acceptance.py` 78–81、128–136 对比 `remaining-unavailable.acceptance.mjs` 8–15、112 及末尾输出 | ACC-6 标题仍为 19 项，匹配 16 项不可用加 3 项通知。页面验收清单是 12 项。`tests/tooling/verification/acceptance/test_gui_unavailable_matrix.py` 约 52 行用固定 16 项输出，6 测试通过也发现不了清单变动。即使 U02 排除且脚本退出 0，按匹配词仍可能 BLOCKED |
| U06 | `tests/daemon/ipc/platform/test_tty_handoff.py`，[KP-469](../known-problems.md#kp-469-macos-上-tty-交接测试超时主端查询报错与描述符清理失败) | 本机终端恢复标志不符、master 查询系统错误 34、two 清理描述符报错。无观察器合跑 3 轮均为 41 通过、2 失败、1 跳过、1 清理错误（含 CPU 文件）。这轮第一项症状与历史超时有区别 |
| U07 | `tests/daemon/ipc/cost/test_runtime_cpu_accounting.py` | 首轮 CPU 占比不达阈值，三次无观察器均过。不能证明产品缺陷，保留负载差异 |
| U08 | `tests/shell/upgrades/test_atomic_install.py` | 首轮 11 条环境错误。去掉观察用的 Python 导入路径等变量后 11 条全过。仅说明在该夹具下通过，不涉及真实安装 |
| U09 | `test_org_join_identity.py` 与 `test_remote_admission.py` | 各有 1 条仓库已标预期失败。保持原状态，不把邀请码身份与离线降权算作已通过。未扩展安全测试 |
| U10 | `check_gui_request_architecture.mjs`，[KP-434](../known-problems.md#kp-434-gui-请求架构脚本在基线上已有差异dev-门未执行) | 首轮退出 1，28 条输出包含同一处的原始诊断和账本比较，不能称为 28 个独立缺陷。详见[现行防线](03-guards.md)及[逐行诊断](../../notes/cli-gui-1239-2026-12-20/architecture.csv) |

### 留档与处置

1. 可复现行为先附输入条件、界面结果及权威读回。当前优先复核 A03、A09、U02、U05 与[增量报告](08-delta.md)中的新失败。
2. 有明确历史处置的沿用原编号。其余候选使用本页编号和队列的 C/M 标识。是否转入 known-problems 或另立开发单，等负责人决定。没有默认为“不修”。
3. 遇到未覆盖身份、平台或外部依赖，保留 BLOCKED 或 UNKNOWN。排入下一轮的证据仍要能回到同一命令、参数、界面动作、版本和断言。

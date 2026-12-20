# 01　从一个用户动作查到 CLI、IPC、MethodSpec 和 GUI

当前状态：未实现

状态行指 #1239 的自动对账提案。下列数字为调研快照，产品已存在的能力按行查证。本章字段、首轮 CSV 及统计以 `35ad2673f` 为准。后续逐项复采见[增量](08-delta.md)和[711da4aa4 方法表](current/methods.csv)，各轮边界见[验证账](07-evidence.md)。

**跨版本入口。** 请查[最新的 277 个方法](latest-methods.csv)、[232 个命令动作](latest-cli.csv)与[85 项调查记录](findings.csv)。[第 30 篇](30-main.md)新增 M276、M277 以及 13 个原方法的声明复核。正文保留各次取样时的数目与证据。

追到 `a1610288e` 的[命令表](latest-cli.csv)与[方法表](latest-methods.csv)已刷新定位。K 和 R 的含义见[网页对照](28-mock.md)，WF 至 WL 及 C129、C140 的更正见[第 29 篇](29-controls.md)。命令表末三列给出更正后的主方法线索、实际见过的主方法和重点核查。方法表末四列将跨版本页面样本、观察窗口和关联发现列回每个方法。不同进程来源见[38 项复查](27-topology.md)。

[按主方法补查用户操作](25-screens.md)查到 9 条只有客户端线索、1 条已测面板没有移除按钮。用[规则表](rules.csv)末四列与原命令编号对照。[第 23 篇](23-observations.md)区分主动构造请求和页面实点。

快速入口　[按当前命令查](latest-cli.csv) · [按当前方法查](latest-methods.csv) · [当前浏览器观察](page-evidence.csv) · [核对规则实算](24-rules.md)。历史章节的统计不随目标分支重新计名。

后续版本另列[命令](latest-cli.csv)、[方法](latest-methods.csv)、[分层证据](10-proof.md)与[最新对账](14-close.md)。这里的版本号与运行结论保留原样。

本文的“绑定态”指在隔离 home 写入合成账号设置并由 daemon 完成恢复。标准浏览器夹具另设测试用户标识，不能证明拥有完整登录凭据。第二次核对去掉这项覆盖，发现两个方法在身份来源变化后结果不同，见[三组请求对照](../../notes/cli-gui-1239-2026-12-20/transport-711da4aa.csv)。

## 查一件事

假设客服问“用户能停掉开机自启吗”。在[命令表](cli.csv)搜 `daemon service uninstall`，得到 C035。看“主 IPC”为空，“辅助”有 `ping` 和 `ps`。两者能帮助判断进程，均不能卸载本机服务。再到[方法表](methods.csv)找 `daemon.status`，能看到浏览器请求，功能只读运行状态。最后看[专案](06-autostart.md)中的三个页面和冷启动分支。到此才能回答哪些地方做得到、能否保证下次不再安装。若只按前缀匹配，这个缺口会消失。

反过来，在方法表搜 `agent.destroy`，主操作指回 C084，还有 `agent.destroy.preview`。在[网页消费表](gui.csv)看请求来自哪个场景，去[独立读回](../../notes/cli-gui-1239-2026-12-20/readbacks.csv)看取消和执行的区别。这里能确认真实删除，旧文档的缺口已经失效。

### 逐项数据

| 从哪里开始 | 条数 | 每行回答的问题 |
| --- | ---: | --- |
| [按命令读简表](by-command.md) · [CLI 全字段](cli.csv) | 232 | 功能、公开性、GUI 初判、具体差异、主请求、分支请求、近似动作、是否有 MethodSpec、HTTP 和 GUI 证据、实测、定义和文档 |
| [命令分组](groups.csv) | 56 | 只做导航的命令组、子项、可执行后代、帮助退出码 |
| [逐参数](options.csv) | 789 | 位置参数、别名、反向开关、必需性、值域、布尔值、重复、默认、隐藏和原帮助文字 |
| [按方法读简表](by-method.md) · [MethodSpec 全字段](methods.csv) | 275 | 业务含义、责任模块、IPC 名、处理器、校验、CLI 入口、HTTP、两种 GUI 会话、移动准入、受众、确认、重试、幂等、字段和错误、运行结果 |
| [网页消费](gui.csv) | 177 | HTTP 路径、真实页面场景、请求次数、回包、生成客户端以外的调用及引用位置、mock 场景 |
| [问题逐行索引](review-queue.csv) · [问题说明](02-findings.md) | 547 | 所有 C、M 行和两份旧清单的反查项，分开筛查功能差异、策略排除、文档及未测项 |
| [逐方法实测](../../notes/cli-gui-1239-2026-12-20/transport-35ad2673.csv) · [逐次命令实测](../../notes/cli-gui-1239-2026-12-20/cli-runs.csv) · [用例入口](../../notes/cli-gui-1239-2026-12-20/test-index.csv) | 275 / 299 / 507 | 同一编号上的两阶段返回、独立 CLI 进程首测与重复、通过用例关联 |

C、M、G、P 编号只在此快照内有效。跨版本按命令路径、方法原名、参数全名对齐。`—` 表示此列没有值，含不适用和未观察到，结合旁列解释。代码路径从仓库根开始，行号取主样本。CSV 为 UTF-8，多个值用 ` / ` 分开。对首字符可能被表格应用当作公式的普通文本加单引号。选项名保留反引号。默认值取注册数据，运行时另有配置、交互和环境分支。顶层字段只作导航，嵌套、联合类型与约束看同一行所指的 [OpenAPI](../../../contract/daemon-request/openapi.json)。

## 三个不同的分母

**CLI 从人能敲的路径开始。** 对 [Typer 实际注册清单](../cli-command-inventory.json) 与运行中命令树取双向差，差集为空。288 个带路径节点均单独调过 `--help`，均退出 0。24 个源码族。224 个公开叶子和 4 个也能执行的公开组（`init`、`daemon upgrade`、`agent tiers`、`routine templates`），合为 228。另有 4 个隐藏动作（C039、195、196、202）。只分组的 54 个公开、2 个隐藏。参数表含 607 个选项与 182 个位置参数，参数本身标隐藏的仅 `login --ready-timeout`。不能把参数数目当作功能数。

注册树外也有处理。`--version` 和 `-V` 进入 C004。旧的顶级 `service` 和 `fs` 输出迁移提示并退出 2，现行路径在 `org` 下。旧计时器的 `autoupdate run` 和 `upgrade run` 只在有限参数下改写到 C039。旧 MCP 的 `agent-channel`、`claude-channel`、`claude-channel-recover` 走兼容入口。它们不增加公开命令数。见 `src/mobe/cli/commands/common/root.py` 及 `src/mobe/cli/runtime/{entry,legacy_paths,machine_argv}.py`。

**daemon 从实际注册表开始。** [注册表](../../../src/mobe/core/edge/api/request_catalog/registry.py)执行 `verify()` 后逐名取绑定，与 `x-mobe-methods` 的双向差集为空。275 个名字都有 [MethodSpec](../../../src/mobe/kernel/impl/contracts/daemon/method_spec.py) 和绑定位置，分属 36 个 owner 字符串。含 12 个占位拒绝。274 个单次请求，一个 `daemon.subscribe` 为服务端流。161 个声明会改变状态，114 个只读。40 个绑定有显式 `preauthorize`。没有单独的前置函数也可能由路由、领域或受众检查准入。声明 `confirmation` 为 preview 与 execute 的各 2 个，其余 271 个填 none，交互确认还需查页面和 CLI。

**GUI 从当前会话能做什么开始。** 275 个方法中 98 个未开放 HTTP，177 个有 HTTP 声明。去掉声明占位的 12 个，两个本机 GUI 会话均列 165 个方法。未登录可调 11 个，绑定态可调 163 个，后者不开放 `onboarding.initialize`、`onboarding.device.ensure`。两次差集由能力投影和就绪条件决定。移动端单独核对 [准入表](../../../src/mobe/core/edge/api/request_catalog/mobile/admission.py) 的 8 个单次方法和 1 个流方法。这里没有对手机或 Windows 作实机结论。界面的本地主题、展开、排序等纯展示动作不要求有 IPC。

### daemon request 怎样读

1. `CliRuntime.request` 是 CLI 可用的一种业务请求入口，走注入的本机客户端。可从 [CLI 装配](../../../src/mobe/cli/runtime/composition.py) 和 [入口](../../../src/mobe/cli/runtime/entry.py) 追到调用点。独立运行观察到请求函数进入，另记结果。请求函数被调到，仍可能在发出前被拒。
2. `MethodRegistry.invoke` 使名称与处理器、参数、返回值和错误约束对应。对照表的“daemon request 注册表”按此命名空间记。有 IPC 绑定仍可因身份、阶段、参数、专用协议或占位处理器被拒。`handler` 等兼容分支见 T01。
3. 浏览器经会话 host、HTTP 绑定与准入到 daemon。每个 `/daemon/request/<name>` 单列。140 个 HTTP 绑定的身份模式是 none，34 个为 local-owner-user-selector，3 个为 local-owner-selector。none 仅指没有这种选择器注入，不能推出匿名可调。`message.send`、`network.expose`、`service.connect`、`service.disconnect`、`service.guide` 还声明了参数特化。例如网页发消息对收件人数、摘要与幂等键有专门要求。
4. 同一意图可能是多步。C082 的列举、授予、撤销、模拟判断、可见性走不同方法。C041、043、044、045 共享 `daemon.proxy.set`，是否重置、自动、关闭或自定义得看值。C032 通过旧进程停止和本机拉起完成，网页同名方法却是占位。

### 归类方法与人工边界

| 观察口径 | 结果 | 应怎样使用 |
| --- | --- | --- |
| CLI → 请求 | 182 个有主方法，13 个仅定位辅助请求，37 个未定位方法 | 主方法指执行该动作的请求。预检、探活、分支、回读各列为辅助，近似方法独立列出 |
| 方法 → CLI | 181 个有主命令，12 个仅辅助，82 个未定位 CLI 对应 | 反查 GUI 专用、协议、内部用途。缺少 CLI 入口不一定要补 |
| CLI → 界面意图 | 有请求线索 68，部分或近似 49，未定位 74，系统或角色专用候选 32，占位 5，隐藏 4 | 互斥初判。68 含源码线索，不能全算用户可操作。32 需负责人判定，5 中有 3 个 CLI 自身也占位 |
| 方法 → 界面消费 | 59 个在真实浏览器见请求，68 个另有直接源码调用，12 个仅见属性引用，1 个包装器，25 个未定位消费 | 这五项仅覆盖 165 个已挂载方法。另列 12 个占位和 98 个未开放 HTTP |

路径列用 R 表示主要经请求，L 为本机操作，M 为本机与请求混合，F 为呈现、启动入口或静态内容，P 为预留。B01–B08 引自[待审的拆分设计第 5 节](../../design/daemon-request/design.md)，仅对准特定阶段，未把该提案当作已通过的豁免。依次为最小初始化、身份引导、进程管理、系统服务、升级替换、离线诊断、配置档、版本。比如 C005 的离线只读检查与写修复不可一并放行，C037 的在线调度与离线安装事实也要分开看。

CLI 侧先读回调、字面量和 helper，再对照独立进程与测试调用，人工分开主、辅及近似关系。所有回调中精确命中的方法字面量均有去处。动态选路、特殊平台、同一进程多条分支和依赖替身会影响观察，未见请求只算未定位。测试里只见调用也保留在专列。CLI 表中的 GUI 证据汇总主与近似方法，不能把近似项升级成同义。按左列的业务动作判断。

网页侧从生成客户端的 177 个 invoke/stream 目标出发，TypeScript 编译器在 384 个候选文件中按签名解析调用、按符号解析属性，并另查字面量，排除生成目录、测试、开发和夹具。直接调用命中 133 个方法，调用或属性共 150，加字面量共 152，集合重叠。对包装器、选择器、按需加载和未挂载页面，静态线索可能过多或过少。真实浏览器观察按请求发起归并，包含引导和后台刷新。场景名带星号表示原脚本有失败。`probe` 为独立操作，首轮网络计数不含它。手动发出的 177 个同源请求绝不计作页面消费。

[问题分诊](02-findings.md)按影响说明哪些行为可确认、哪些还要产品裁定。[验证账](07-evidence.md)区分了测试进程和真正的使用路径。

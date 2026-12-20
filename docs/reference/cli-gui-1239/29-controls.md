# 29　从页面上能点什么，查到操作后真正改变了什么

当前状态：未实现

状态行指持续核查方案。这里是 2026-12-21（上海时间）的复验，基于 `dev@a1610288ec185e11df64d16fadaa39d113f33fa9`。沿用 C、M 编号。参看 [32 个动作的结论和复验条件](control-review.csv)、[57 段浏览器请求](../../notes/cli-gui-1239-2026-12-20/browser-a1610288.csv)、[命令表](latest-cli.csv)、[方法表](latest-methods.csv)。不改变现有决定。

**要把对象、角色和最终结果写进比对规则。** 组织所有者能在网页删除子组织，同一条删除请求在 CLI 还可以删根组织。网页可以选已存在的路由，能否增删路由得另查。两次导入组织上下文后，本机都采纳了新文件，发布标志却都为假。如果只比较方法名，这三件事都会被高估。

## 哪些记录改变了

| 编号 | 性质 | 证据与范围 | 建议复核 |
| --- | --- | --- | --- |
| A25 | 选路由与管理路由分开 | 新增接入时见 M015。候选和增删有客户端与组件测试，两个相关管理组件在正式主脚本中输出长度为零。保留列表线索，其他三项缺实际挂载证据 | 把列表、候选、新增、移除按控件和写后结果分别检查 |
| A26 | 组织根、子对象和移出、退出不能混记 | 子组织删除预览及确认通过，根组织网页入口按改版决定撤下。隔离 CLI 未确认时保留根组织，确认后重启仍不在列表。修复、退出、同步配置撤入口，数据层保留。群成员移除亦有后续再做的明确决定 | 保留明确撤入口的范围，按操作者与对象验收 |
| A27 | 导入在本机采纳时已经成功 | 两个版本都先要求确认。确认后本机可读，published 和 orgfsPublished 均为 false。C140 主结果改列本机，M166 仅辅助 | 区分主结果和尽力而为的后续发布 |
| D14 | 旧组织规格和当前范围不同 | 旧 PRD 有离开、删除，后续第 21 项撤掉若干入口，第 17 项的只读改名也已有新实现。历史规划和源码头注不能单独当现行清单 | 记录决定生效顺序，先查当前页面与较新裁定 |
| U21 | 组织与模型配置样例无法证明提交 | 权限设置返回 200 后仍未确认。两次模型编辑提示冲突，均未见 M045。另有三次页面缺例。固定样例验证请求和阻止行为，不能推断实机缺陷 | 按对象和版本配对，保留未确认、冲突和缺样例 |
| U22 | 组织网络三项在 Go 工具链准备时出错 | 第一轮 670 项通过，3 项在构建夹具时出错。改用同源码侧车后相关目录 12 项通过。673 个不同用例通过，未作双物理机或真实账号证明 | 隔离构建侧车并锁定版本，读回测试退出状态 |

- [第 25 篇](25-screens.md)有 24 条有界面代码、还要看实际步骤的命令。这次逐条追查，另外放了 8 条对照，见第一张表。24 条中，11 条现在能在模拟页面上看到主请求。7 条见[第 28 篇](28-mock.md)，本轮多了开始服务商登录、删除样例 Key、同账号设备自动授权、用地址申请加入。没有据此判定服务已生效。
- 另 13 条分六类。3 条路由管理缺挂载证据，3 条组织动作已有撤入口裁定，2 条要先进入停止或已连接状态。另有平台移除只到预览、模型冲突、邀请走分步方法、上下文本机采纳、仅特定模型网关有条件触发端口暴露，各 1 条。没有把这些都报为 GUI 开发缺陷。
- C129 改列部分对应，C140 改列未定位同义入口并把 M166 改列辅助。228 个公开命令的初筛变为 68 个有对应请求线索、50 个部分或相近、73 个未定位同义入口、32 个系统或角色专用候选、5 个占位。另有 4 个隐藏命令。**68 仍是代码线索数**，其中含有业务代码却撤下页面入口的动作。实际结论以“实测补充或重点”和本篇逐行表为准。
- [规则实验](24-rules.md)保留原始 49 和 93，便于复算。按本次主次修订，应改读为 50 个无主方法、92 个主方法有 GUI 调用线索。把辅助和近似也算上仍为 132。C129 主方法不变，范围缩小。C140 从主移到辅助，所以宽口径不动。
- [第 23 篇](23-observations.md)的 79 个不同方法，加上[第 28 篇](28-mock.md)新增的 24 个，再加本轮 9 个，共 **112/181**。其余 69 个在这三组浏览器样本未见。这是跨版本、跨后端的并集，含页面加载、读请求、拒绝和模拟响应。不能用作某一版真实可用率。M146 通知已读、M155 设备自动授权、M161 加入确认、M170 申请和 M243、245、247、248、254 五个服务商方法是本轮新见的 9 个。

## 正反两个方向，怎么查漏项

下面是本轮对照的复算表，用于检查行数和分类。按命令统计和按方法统计是两个分母。主方法与命令为多对多，同一列内按编号去重。

| 从[方法表](latest-methods.csv)反查 CLI | 有 HTTP 且非占位 | 声明占位 | 仅 IPC | 合计 | 在这三组网页样本中出现的不同名字 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 有主命令 | 104 | 0 | 76 | 180 | 60 |
| 仅辅助或条件步骤 | 8 | 0 | 5 | 13 | 5 |
| 未定位主或辅助命令 | 57 | 12 | 13 | 82 | 47 |
| 合计 | 169 | 12 | 94 | 275 | 112 |

先取方法表的“CLI 主入口”，再看“CLI 辅助”。仅相近意图不作已对应。那 47 个里有 8 个是占位。比如 M001–006 是平台接入的授权和身份操作。M095、M126、M127 等没有这里的主辅命令和 HTTP，仍须作为 IPC 单列。最后一列是观察到请求的名字，含模拟后端和页面加载，不能当作 112 个独立产品功能。

| 从[命令表](latest-cli.csv)按公开动作反查 | 主方法有 GUI 线索 | 主方法曾在这三组页面出现 | 总数 |
| --- | ---: | ---: | ---: |
| 有主方法和代码线索 | 92 | 69 | 92 |
| 有主方法，未见相应代码线索 | 0 | 0 | 86 |
| 仅标辅助或条件调用 | 0 | 0 | 14 |
| 未标主或辅助调用 | 0 | 0 | 36 |
| 合计 | 92 | 69 | 228 |

筛“公开”，按主 IPC 和辅助是否为空分组，主方法有 GUI 线索看末三列。69 条中，初筛为“有对应请求线索”50 条、“仅部分或相近”18 条，另 1 条是专用候选 C051。它通过 M131 演练投递路径，聊天页正常发送也用 M131。即使实测发消息成功，也未证明该页面能做路径演练。反过来，C035 卸载系统服务只列了辅助 M204 和 M206。页面能查进程并不能停用自启。

## 组织管理，先分清谁对谁做什么

[12 月 8 日决定](../../design/gui-v4-handoff-2026-12-05/rework-decisions-2026-12-08.md)第 21 项撤下离开、删除根组织、修复和同步配置的入口，保留数据层。第 15 项把“当前查看”限定在 GUI，第 16 项不做整份管理配置的检查并发布。第 4 项将移除群成员留到后续。因此，A23 中能看到通过 IPC 移除后的变化，符合本阶段的范围。第 32 项保留平台接入行的启停等控制，不能把所有管理动作都按撤入口处理。

旧规格 `gui/docs/org/prd.zh-CN.md:133` 的 F19 与 `gui/docs/org/interaction-design.zh-CN.md:406` 应连同以上决定看。对照 `gui/tests/acceptance/org/org-surfaces.acceptance.mjs:16`、`gui/tests/modules/dev04/org-authority-device.test.tsx:3`、`gui/src/features/org/impl/domain/live-source.ts:11,44`。也有反方向的变化，第 17 项当时认为组织名只读，现在已有 M168 与页面操作。历史决定用于解释当时范围，现行事实还要查实际版本。

1. **真实 GUI，隔离 daemon。** 在仓库外复用 org-surfaces 的测试流程、导入和断言，增加可见控件枚举和切换标签。注册中心为替身，本机根组织管理者，另一成员来自离线目录数据。只在主内容里按可见按钮、菜单项、链接的可访问名称或文字查找。概览、成员、子组织、设备、文件、管理基本信息、管理子组织、成员名册、面板这九个状态分别见 9、11、10、8、8、8、6、7、9 个控件。未见离开或退出组织、删除根组织、修复、同步组织配置、发布候选或发布组织配置。未覆盖普通成员视角、其他语言、所有上下文菜单或真远端。
2. **成员、邀请与默认组织。** 管理者移除他人的预览进了 `org.remove`，返回 500 和 `MEMBERSHIP_NOT_INITIALIZED`，未确认。无效邀请仅触发一次 `org.join.preview`。这组没有加入、确认、改默认组织、删除、修复、本人退出、拉取或发布请求。另在模拟页面，粘贴邀请后走 M162 再 M161，粘贴地址走 M170。不能拿两步邀请当 M160 已触发，也不能拿管理者移出他人替代本人退出。当前查看变化还需要新进程读回才可声称改了默认值。
3. **子组织。** 另一个真实场景 `gui/tests/acceptance/org/org-create.acceptance.mjs:218–234` 从网页对指定子组织执行预览、输入名称、确认删除。目标是子组织。M157 出现只证明走了该请求。
4. **根组织。** 另建一次性空 home，用 `withRoot`、`startRealDaemon` 和注册中心替身，关闭自动安装与自动拉起、移除传入的用户 ID，`MOBE_NETWORK_ISOLATED=1`。仅对这次创建并选中的随机组织，检查空间标识相同、网络未初始化、列表唯一且名称匹配后才继续。CLI `org delete <隔离组织> --json` 退出 1，`USER_ACTION_REQUIRED`，IPC `org.list` 仍有 1 个。加 `--yes` 退出 0，独立查询变 0。停掉这个 daemon，以原目录且 `prepareHome:false` 重启仍为 0。没有验证远端成员、外部网络或其他设备的清理。

## 本机导入，验收点是新进程能看到哪一版

C140 的 `src/mobe/cli/commands/org/context/commands.py:298,346–378` 先要求确认，再在本机 `store.adopt`，随后尝试排队和请求 `org.publish`，不能用这一步代替前面的提交。M166 本身仍有 MethodSpec 和 HTTP 声明。

独立空目录，`MOBE_DAEMON_AUTOSTART=0`。用 `tests/shell/cli/org/test_cli_org.py` 的 `_document` 生成两个版本。每一步重新启动 CLI，`org context import <文件> --json`，用 `org context show` 和 `org context status` 另读。

| 提交尝试 | CLI 结果 | 另读所见 |
| --- | --- | --- |
| 版本 1，未确认 | 退出 1，CONFIRMATION_REQUIRED | absent |
| 版本 1，加 --force | 退出 0，adopted 为真，published、orgfsPublished 均为假 | accepted，版本 1，待定 0 |
| 版本 2，未确认 | 退出 1，CONFIRMATION_REQUIRED | 仍是版本 1 |
| 版本 2，加 --force | 退出 0，两个发布标志仍为假 | accepted，版本 2，待定 0 |

这也解释了 C137 和 C138 应读哪个对象。没有实测其他组织成员取得这些版本。

## 平台路由，能打开列表就能编辑吗

从编辑 Agent 的成员区选择接入，WK04 首次取路由缺样例，收到 409。给同一个查询显式指定契约中的 `result` 后，WL03 和 WL04 得到 200，选项仅有默认路由。WL05 仍未见 M014 候选、M013 新增或 M016 删除。这个页面对应 `gui/src/features/agents/impl/edit/sections/AdapterMemberEditor.tsx:46–50`。

再用[第 25 篇的产物检查](25-screens.md)。Vite 8.3.5 正常构建、内存无映射、内存隐藏映射的主 JS 字节一致，`assets/main-Bbgd8bRz.js` 的 SHA-256 为 `5027937d68e73c6f7f5b5f2ce180de96fac1ae54b6c7f8ed4e02b1377efa732c`。映射的 330 个非 SVG 源与工作树匹配，68 个 SVG 为转换结果。主产物里 17 个 TSX 的 `renderedLength` 为 0。此数本身没有缺陷意义，需进一步看实际引用。

- `gui/src/features/agents/impl/routes/RouteSettings.tsx` 和 `detail/PlatformBindingsTab.tsx` 均为零，没有对应生成片段。后者第 271 行使用前者，继续向上只追到出口。`routes/api.ts` 仍有 1,405，`edit/sections/AdapterMemberEditor.tsx` 有 2,886。这里的相对路径都在同一 Agents 实现目录。
- `gui/tests/features/agents/contacts/agent-routes.test.tsx` 13 项通过。它能证明组件行为。检查当前正式入口还需要产品中的实际父页面、可操作状态及读回。没有把一次构建结论推及所有版本、其他发布包或未来按需加载路径。

## 57 段操作怎样重做

以 `gui/tests/support/contract-mock-gui.mjs` 的 `withContractMockView` 和 `gui/tests/acceptance/support/browser.mjs` 的 `launchBrowser` 为起点，1440 × 940 Chromium，减少动画，每次打开新上下文，阻断非本机流量。取 `contract/daemon-request/openapi.json` 的成功样例。按[操作表](../../notes/cli-gui-1239-2026-12-20/browser-a1610288.csv)顺序导航，按角色、名称或表单项点击，采集实际发出的方法、HTTP 响应及可见状态。启动等待单列不计，操作后常规等待 420 ms，定位默认超时 2.6 秒。导航、自行刷新和前一动作的后续请求会落到相邻窗口，不能凭出现次序认定哪个按钮一定发出哪个请求。

- 组织用 `org.list/multi-org-with-sub-org`、`org.invite/invite-verified`、`org.join.preview/target`、`org.join.confirm/target`、`org.request/joined`。设备、接入、服务商用 `user.device.list/three-devices`、`adapter.list/one-online-adapter`、`user.provider.list/accepted`、`user.provider.models/accepted`。以 `agent.cell.get/active-cell` 检查成员。若出现缺例，保留第一次的响应再单列指定样例的结果。
- 658 个响应，覆盖 48 个不同方法，655 个 200、3 个 409。WF08、WF09 的 `org.network` 和 WK04 的 `adapter.routes.list` 为 `MOCK_EXAMPLE_MISSING`。WF06、WG02、WI06、WJ01、WJ05 有定位超时，窗口请求仍列出。排除这五个窗口，新见的 9 个方法仍全部出现。
- WG05 移除预览返回 `lark-main`，页面所选为 `lark-example`，提示预览尚未确认，未发实际删除。WF05 登录并取消，WH07 的提供者不满足前置条件。WH01、WH02 是服务商样例 Key 的删除，不验证订阅凭据。WG08 自动授权返回 200 后页面仍无法确认。固定例子不会随写请求推进，不能推断真实服务一定有故障。
- WL01、WL02 对 Demo 执行检查并发布，再发布。两次都见版本冲突，均读到 M046，均未见 M045。新增成员那支先有 M023 返回 200。需要把成员变更与模型配置分开读回，既不能报整次成功，也不能声称全已回滚。

## 与上轮相比，dev 修了什么

从 `276af4724` 到本次，#1599（`3c93ed6a5`）涉及组织信箱和登记轮询。刷新按 home 和登录代次共用，单次等候超时不取消共用刷新。关注 `invalid_grant` 重新登录提示、按操作退避和恢复、日志不带身份内容。见 `cells/kinds/org/network/authorities/polling.py`、同目录 `sync.py`、`network/request/worker.py` 和 `user/onboarding/credentials/mailbox/auth.py`。#1583 为 Zenoh 试验和记录（含 KP-477），本次无运行时替换。没有把两项合入直接记为 GUI 问题消失。

- 复跑[邀请和地址实验](22-invites.md)。在未初始化网络的隔离组织里，取地址仍为 `DAEMON_ERROR`，GUI 请求 500，CLI、IPC 也返回同码，两条内部分类为 `MEMBERSHIP_NOT_INITIALIZED undeclared-code`。开启接收申请返回 `SERVICE_UNAVAILABLE`，关闭操作成功，读回关闭。T09 仍保留。
- 同一虚拟时钟实验在 3、8、17 秒到达的样本，到结果分别隔 6、8、6 秒，3 条通过。此实验只说明轮询与等待关系，未验证服务商网络延迟或真实邀请完成时间。
- 按相同脚本重查 [帮助和方法的步骤](07-evidence.md)。289 次帮助（含根和分组）逐项一致，根帮助另核 80、120、200 列。1,352 个探测的编号和响应分类与 `276af4724` 一致。未登录 273 IPC 加 169 HTTP、运行中 274 加 181、设置身份 274 加 181。包含拒绝和占位，未对 275 项声称都得到了预期业务结果。网页 TypeScript 仍映射 181 个名字，直接调用 137 个，连同属性和字面量共 156 个。

### 环境与可重复的仓库命令

macOS 隔离工作树，Python 3.12、uv、源码可编辑安装、隔离 home 和回环，真实 daemon 场景不使用用户凭据。先校验本机原生扩展来源。以下为仓库测试入口，网页交互观察与 CLI 的额外步骤在上文，未往产品添加脚本。

```sh
uv run --offline --no-sync pytest -q tests/daemon/identity/org_registry tests/daemon/org/network
uv run --offline --no-sync pytest -q tests/daemon/org/network/personal_tailnet_p0
uv run --offline --no-sync pytest -q tests/shell/cli/org
cd gui
npm run build
npm run test:unit -- tests/modules/dev04
npm run test:unit -- tests/features/agents tests/features/connections tests/features/model tests/features/settings tests/daemon-request-host/app-composition.test.tsx
MOBE_ACCEPTANCE_DRIVERS=daemon node --test --test-concurrency=1 tests/acceptance/org/*.acceptance.mjs
MOBE_ACCEPTANCE_DRIVERS=contract-mock node --test --test-concurrency=1 tests/acceptance/org/{contacts-local-user,contacts-members,org-create,org-invite}.acceptance.mjs
```

- 组织与身份收集 673 项。第一轮 670 项通过、3 项因 Go 1.27.4 自动下载失败在准备阶段报错。复核 `sidecar/mobe-tailcat` 自 `711da4aa4` 无差异，明确设置 `MOBE_TAILCAT_BINARY`、`MOBE_TAILCAT_LABRELAY` 到隔离编译的对应文件，`MOBE_REQUIRE_REAL_SIDECAR=1`。第二条 12 项全部通过，覆盖前述 3 项。合并去重后 673 项有通过记录。新改动涉及的刷新期限 9 项、轮询退避 12 项另跑通过，均在原集合内。组织 CLI 80 项通过。
- GUI 构建通过，单元两组分别 17 个文件 209 项、54 个文件 807 项通过。保留 React act 提醒和 Python 事件循环弃用警告。组织浏览器两组测试进程各报 15 和 10 通过，各有 5 和 6 段标明 NOT_RUN。按实际分支核算，前者跑了 11 段 daemon，后者补跑 5 段模拟。一个建组织测试同时包含两个分支，不能拿进程数字之和当真实操作数。
- 未验证真实多账号、远端组织、外部平台、服务商登录、实际开机项、手机或操作系统升级。第 26 篇所列整套 GUI 的失败保留在其版本上，这轮没有重跑整套。

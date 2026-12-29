# 预览与正式入口共用 GUI

设备页的依赖检查使用 `features/model/impl/views/DeviceTools.tsx`，由 `app/routes/device.tsx` 注入 `createProviderAccountsApi`；`app/routes/agents.tsx` 与 `conversations.tsx` 经同一 `createProviderAccountsApi` 为 `EngineSetup` 提供服务商能力（首次设置向导已删除）。仅用户打开时检测，安装回执与服务商授权分开。

本说明承接首次设置统一（#2168），覆盖其余页面。目标是让产品在预览中修改、验收的页面，就是正式入口使用的页面；不维护第二份预览页面。

## 页面与分层

| 页面 | 唯一展示入口 | 数据与操作来源 |
|---|---|---|
| 对话 | `app/routes/conversations.tsx` 组合 `features/chat/impl/ChatView.tsx`（公共入口 `features/chat/index.ts`） | `useChatController` 按会话 capabilities 接入直聊与群聊控制器。预览和正式入口分别由 Contract Mock 和真实 daemon 提供请求能力，历史和最近对话使用同一控制器。 |
| 平台接入 | `features/connections/impl/views/PlatformsView.tsx`、`PlatformRowDetail.tsx`（由 `app/routes/device.tsx` 组合） | capability 注入正式 adapter；预览数据来自 Contract Mock；没有端口时整个模块不渲染，端口上没有的方法不渲染对应控件；平台身份明细只读展示记录（2026-11-19 起 IM 账号只是用户的可选信息，无 mobe 账号列，无“查询绑定”“配置绑定”面板） |
| 通讯录 | `features/account/impl/contacts/ContactsView.tsx`（公共入口 `features/account/index.ts`） | `app/routes/org.tsx` 注入 Agent 目录、组织域、头像端口和本地用户端口。`identity.users.list` 读取本地用户及成员显示名。`identity.users.add` 登记本地用户，回执后重读目录。 |
| Agent | `features/agents/impl/edit/AgentEditView.tsx`、`features/agents/impl/panel/AgentPanelView.tsx` | 通讯录打开共享对象面板或导航到创建页。面板与编辑页通过 `app/routes/agents.tsx` 注入端口。Agent 详情与同账号的远端 Agent 卡片共用 `AgentOrgPanel` 的“所属组织”分区。预览与正式入口通过同一生成客户端调用 `agent.org.list/remove/add`，写入按空间 ID 定位。 |
| 组织 | `features/org/impl/overview/OrgOverviewView.tsx`、`features/org/impl/manage/OrgManageView.tsx`、`features/org/impl/dialogs/InviteDialog.tsx` | `OrgDomainProvider` 注入数据。`org` 保留稳定 group-UUID，`name` 只来自回执或 `org.list`，未到显示“名称同步中”。创建经 `org.create {name,spaceId,parent?}`，每个对话框意图持有 UUID；所有者经 `org.rename {spaceId,name}` 改名并按同一 ID 重读，未确认回执名称不显示成功。原始 org 路径不直出，空间 ID 只经显式复制入口提供。组织所有者经 `org.invite {org}` 生成一次性链接，收到链接的一方经 `org.join` 兑换。 |
| 机器、拓扑 | 组织工作区内的对应页签 | 使用现有数据源及兼容展示能力；组织未加入时不泄露预置机器数据 |
| 设备 | `features/settings/impl/device-page/DevicePageView.tsx`（由 `app/routes/device.tsx` 组合） | 侧栏底部的设备入口（GUI 重构 F，2026-12-09 起由新外壳 `app/shell/` 承载，不再有主导航 tab）；组合当前设备、`LocalManagementSection`、升级、主机、在线诊断与日志；初始化经一次 `onboarding.initialize`（daemon 内准备设备），其余读取继续共用既有 capabilities |
| 连接手机 | `features/settings/impl/mobile-pairing/MobilePairingDialog.tsx`（由 `app/routes/device.tsx` 组合） | 两个入口打开同一弹窗：侧栏底部设备浮层里的「连接手机」（经外壳的 `mobile-pairing` 弹窗位，#1478）和当前设备页的「连接手机」一行。只在电脑端且目录准许 `mobile.pair.status`、`mobile.pair.create` 时显示；手机端有 `hostLink`，浮层不显示 |
| 设置 | `features/account/impl/settings/UserSettingsView.tsx`（由 `app/routes/device.tsx` 组合） | 头像菜单的「设置」打开用户设置，按能力提供账号、外观、本机和应用设置入口。 |
| 应用更新 | `features/settings/impl/updates/UpdatesView.tsx`（由 `app/routes/device.tsx` 组合） | 「设置 → 应用设置 → 更新」复用 `useUpdatesController` 与 `autoupdate.status/configure`。本机应用设置显示 `daemon.status` 的运行版本，仅点击检查更新时发出 `autoupdate.check`。设备页使用相同视图显示只读调度状态与版本、迁移记录。 |

控制器可以有多个，页面不能按预览/正式分叉；规则见 [单套 GUI §1.3.1](ui-development-standard.zh-CN.md#single-gui)。

mock 组合集中在 `src/dev/parity-composition.tsx`；`src/main.tsx` 只按编译期入口标记动态加载它。产品 `App` 与 feature 公共入口不导入 dev/fixture，开发浮动工具独立挂载在产品 `#root` 之外。

浮动工具层与 fixture 组合自 2026-11-14 起分开：工具层是 `src/dev/tools/`（公共入口 `index.ts`），入口经动态 `import('./tools')` 取得 `mountDevTools(container, context)` 后挂载；归档场景浏览（“当前旅程”页签与账号、初始化预设预览的是已删除的首次设置向导与开始页，已随 GUI 重构 F 删除，2026-12-08；现在只有 Agent 页与聊天页的归档场景选择器）与“本地测试数据”说明属于 fixture 组合，位于 `src/dev/fixture-tools/`，通过 `context.contributions` 交给工具层。工具层自身不导入场景、会话、mock 或 fixture 模块（`tests/dev-tools/import-graph.test.ts` 逐文件钉住其 import 图）。`context.dataSource` 为 `backend` 时没有 contributions 字段：工具层只显示模块索引，上述仅限模拟数据的工具不渲染、不附说明。本次只落地接缝：三种入口形态不变（正式 `dist` 不含工具层与 mock；开发预览为 fixture + 工具层；`dist-parity` 为 mock、无工具层），真实后端入口尚未挂载工具层。

2026-11-15 更新（PR 4b-G）：正式入口 `main.tsx` 在会话响应带 `devTools` 时才动态加载 `./dev/tools` 并以 `{ dataSource: 'backend', apiDocs }` 挂载；chunk 位于 `dist/dev-tools/`，`index.html` 不引用它，没有该能力时不请求、不渲染。`apiDocs` 为假时不渲染 API 文档入口，也不附说明。开发预览与 `dist-parity` 的组合不变。

<a id="scoped-conversations"></a>

## 新建、对象内对话和服务

2026-12-16 负责人审定 #996，对话采用 B 方案，服务采用 A 方案。开发、正式网页和原生壳共用下列入口。

- `app/shell/Shell.tsx` 在「新建」按能力显示「创建 Agent」「新建群聊」。按 #1305 的 12 月 21 日裁定，当前组织可邀请时还显示「邀请成员」及组织名。选择后打开当前组织的「邀请」页签。单人邀请卡片显示组织名，点击「生成邀请链接」才签发一次，随后在卡片上复制。离开页签、切换组织或账号会清除链接。桌面端当前组织页头和成员页不再重复提供相同入口。指定组织的页面、窄屏或工具栏快捷项不可用时沿用原按钮。初次引导、管理页、生成链接及多人申请的入口保留。最近对话中的「新建」仍打开对话选择器，读屏名称为「新建对话」。通讯录从「我的账号」进入。mobe 下方的组织列表由 `features/org/impl/entry/OrgSwitcherView.tsx` 在每行提供齿轮，按该行的组织 ID 打开成员页，不更改当前组织，不授予管理权限。
- `features/chat/impl/ChatView.tsx` 在对象下显示下划线标签。已有直聊以同一对象的文档 ID 读历史，发送沿用对应的发送 ID。Agent 的「＋」打开本连接内独立草稿，首发显式指定新 ID。未指定 ID 的第一次对话保持默认对话语义。切换时保留消息与小结草稿，页面不建立第二份消息记录。群内新建不重复建群，`controller/group-tabs.ts` 提供接线点。成员私聊走 KP-463 的目标核验。
- `app/routes/device.tsx` 将侧栏底部「服务」按钮和「模型服务商 → 管理服务共享」交给同一 `features/settings/impl/services/ServicesView.tsx`。本机服务先列模型网关，再列未指定种类的普通服务。「共享给我」区分收到的授权与其他本机映射。授权一次选择某个成员的一台设备或整个组织的所有设备，界面在选择前写明换设备需要重新授权，有效期为 3、7、30 天或永久。默认某个成员的一台设备、7 天。模型网关共享整个网关，密钥留在提供方。
- `features/settings/impl/services/controller.ts` 为服务接口接线点。当前基础版可读取组织、成员设备及本机模型服务商。授权、撤销、连接、断开与说明按回调开放。服务列表缺失与已确认空列表分开。授权或撤销结果未确认时不自动重试。按[局部决定](../../docs/reference/decisions.md#d-gui-scoped)保留待接线入口。当前缺口跟踪 #1023–#1033。

## 团队修改规则

1. 在共享页面、组件、样式中修改视觉和交互；开发期附加 UI 只在独立浮动开发工具层，规则见 [§1.3.1](ui-development-standard.zh-CN.md#single-gui)。
2. 业务控制器负责操作状态、重试与结果确认；展示组件不直接调用 CLI、系统 API 或网络。
3. 真实模式不得注入开发会话、模拟 Agent 或模拟凭据。未提供的数据标记未知，不能转换为“已连接”或零条记录。
4. 新增状态同时检查开发场景与真实控制器。`unknown` 不等于失败，更不等于成功；保留原请求标识，避免重复发送。
5. 开发预览使用 `mobe gui dev --gui-home <工作树>/gui`，正式入口在该工作树内运行 `mobe gui`（不带 `--gui-home`）。修改均在自己的分支完成，目标由集成负责人统一收拢。 两个入口自 2026-11-16 起经同一个 Python 会话 host（`src/mobe/gui/host`）：`mobe gui` 由它提供构建后的 `gui/dist`，`mobe gui dev` 由它反向代理 Vite dev server（Vite 不持有 backend 变量，已无 Node host 与 `npm start`），所以会话、`/daemon/*` 与同源规则只有一份实现。

## 本次交互调整，交产品同步

- 对话读取不可用时显示提示。只有读取能力时可以查看历史。在可发送的对话中，失败保留草稿供修改后重发，结果未知时按会话支持的方式确认或放弃。
- 飞书统一为选择 Agent → 授权 → 切换渠道 → 查看结果。授权成功、绑定成功、在线是不同状态。
- 组织统一为工作区和页签；旧预览中直接铺开的成员、机器、拓扑改从页签访问。左上角「加入或创建组织」可用邀请时默认打开「用邀请链接加入」。提交后清空敏感输入，账号核验邀请加入成功后点「完成」保留原工作页。失败可重新输入；不显示虚构加入成功。
- 正式 Agent 页面保留与预览相同的列表框架，未知时禁用创建；后端不可用不再替换成一段不同页面的提示。
- 模型服务未接通时显示“状态尚未确认”，不声称“没有模型服务”。普通入口不再有首启流程：首次设置向导与开始页已随 GUI 重构 F 删除（2026-12-08），不把 grant 元数据或保存回执扩写为模型已连接。

## 验证入口

- `npm run typecheck`、`npm test`、`npm run build`、`node scripts/verify-production-copy.mjs dist`。
- `node tests/linked-preview-browser.mjs`：开发与生产构建的浏览器组合检查，覆盖窄屏、聊天草稿、飞书流程、组织/机器/拓扑以及无真实写入。
- J3–J7 的原浏览器命令保留，统一调用 `tests/support/shared-views-browser.mjs`。旧页面专属 DOM/按钮顺序不再作为契约；错误重试、授权、组织权限和真实控制器仍有独立组件测试。
- 浏览器页面通过不替代 CLI 启动、桌面安装、真实登录或真实聊天验收。分别记录实际执行范围。

开发模式在组合根保留聊天契约与历史 fixture 输入。首启预设（原 `?mobeScenario=logged-out-init` 与 `logged-in-init&mobeFirstRun=false`）预览的是已删除的首次设置向导与开始页，已随 GUI 重构 F 删除（2026-12-08）；`mobeFirstRun` 不再被任何源码读取。

“归档场景”页签复用既有的 J2（Agent 页）、J3（聊天页）选择器（J1、J5、J6、J7 与组织数据选择器已随其预览的页面在 GUI 重构 F 中删除）；选择后点击“打开归档场景”在新标签页加载同一个 `App`。选项只修改归档草稿，不改当前预览的账号、Agent、凭据或聊天内存；URL 编码所有选择（包括 J3），刷新可恢复场景起点。归档是历史模拟数据，不冻结旧版 UI，不代表真实后端能力。J4/J10 的旧联动会话数据仍保留于 `remaining-scenarios.ts`，不伪装为当前 URL 组合已经支持的独立场景；旧 `#mock=startup` 入口不恢复。

这些场景仍是隔离前端组合，不代表真实账号、daemon、平台接入、凭据或聊天已经接通。真实入口的账号/设备认证仍遵守 `gui-account-auth-layers-2026-10-29.md` 和当前 GeneratedClient 账号/设备链的隔离边界；未实测项目必须显示未连接、状态未确认或暂不可用。

> 2026-11-09 等价改造调整：场景选择、数据来源说明、会话工具与模块索引从产品内常驻工具栏迁入独立浮动开发工具层（默认收起，点击展开；Escape/外部点击关闭、键盘与焦点处理）。场景 key 及其 mock 语义保留为组合根注入的 mock 输入；切换场景重建 controller 的行为不变，但产品页面只响应新的 mock 输入，不感知工具层。旧工具栏 DOM 契约（`.dev-scenario`、`data-mock-scenario`、`j1` hash 初始选择）随常驻工具栏退役，浮动工具与双入口等价的交互契约以 `tests/dev-product-parity-browser.mjs` 与 `tests/dev-overlay-interaction.mjs` 的浏览器门为准（由集成验收确认落地）；浏览器门的 production 侧使用独立 `dist-parity` 测试产物（与正式产物一样 PROD 构建/DCE，仅组合根开显式 mock、不挂载开发工具），只用于等价测试，不是发布物；正式 `dist` 零 mock，产物门只扫描正式 `dist`。开发工具只改变 fixture 能力，不创建第二套业务页面，不进入正式构建。

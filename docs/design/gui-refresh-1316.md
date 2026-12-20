# 让会话更易读：522 原型与现行 GUI 的视觉对照

Issue: #1316

**设计已采纳，2026-12-19。** 建议保留现行配色和导航，先把会话列表的字放大、正文的行高收紧，再调整浮层和输入器。#1265 负责旅程，不以本次截图证明首次接入、加入组织、授权或问答完成。设计见 #1318，实施由 #1342 分批跟踪。下文保留设计时的对照数据，当前进度见[第一批实测](../evidence/gui-refresh-batch1.md)。

## 先看同一份数据

左为当前 GUI，右为**浏览器内临时 CSS 预演**。同一个 Contract Mock 群、相同内容和视口，未改 DOM、数据、事件、仓库样式或构建产物。点图放大，看左上方最近会话、正文和输入栏。

[![同一群聊，左当前、右排版和输入器预演](gui-refresh-1316/trial-1440.png)](gui-refresh-1316/trial-1440.png)

| 桌面同一节点 | 当前 | 预演 | 取舍 |
|---|---:|---:|---|
| 选中的双行会话 | 52 | 57.8 | 标题 13→15，摘要 12→13；不硬设原型的 62，长名称要给时间和未读让位 |
| 收到的单行正文 | 26.4 | 24 | 16/1.65→15/1.6；不改小结、错误和全局正文 |
| 输入栏 / 右侧操作 | 66 / 32 | 56 / 40 | 节省垂直空间同时放大操作区；多行仍随内容增长 |

建议按影响顺序审阅：① 列表层级和留白；② 正文、气泡与引用；③ 输入栏与命中区；④ 菜单、表单和对话框的边缘；⑤ 侧栏头像、页头和成员身份。**不建议**全局缩放，或将所有 `16px` 统一换为 `15px`。预演只覆盖其中一部分，不能当作目标金图。

## 怎么读证据

- 左侧参考为 #1265 的两份 HTML，固定在提交 `4e4b15bd436a46762f0017676e371d29d213d27b`。复测时从该提交的[原型目录](https://github.com/Hyprial/mobe/tree/4e4b15bd436a46762f0017676e371d29d213d27b/docs/design/user-journey/dual-demo-522/)取文件，按同一提交下的 `docs/design/user-journey/dual-demo-522/pages/README.md` 核对 51 个场景与 107 张历史图。另用离线 Chromium 直接打开两份文件的 `?screen=main` 重拍，不缩放历史图片冒充窄屏。只允许本地原型，封锁联网和 WebSocket。外部字体请求被阻止，字体栈声明不能证明最终字形相同。
- 右侧 [GUI](../../gui/) 的测量基线为提交 `b338946502bfd7e061a0222fc448bbe0684b8d02`，`npm --prefix gui ci` 后 `npm --prefix gui run build`。[`tests/support/contract-mock-gui.mjs`](../../gui/tests/support/contract-mock-gui.mjs) 通过 Python 会话 host 承载 **同一份 dist**，仅选契约样例。图中不含真实账号，设置图遮去样例显示名，群详情图遮去含样例设备名的副行。除预演外一律**左原型、右当前**；同一行的两图都是 1440×900 或 760×900，DPR 1，浅色，中文。公开图减色、不缩放；颜色取自计算样式而非 PNG。
- 复测从 `success` 配 `onboarding.status=first-run-recorded`、`org.list=multi-org-with-sub-org`、`conversations.list=with-groups`、`conversations.get=release-group`、`conversations.history=group-page-with-recap`、`targets=multi-org-directory` 开始。选首个群→点标题→成员／添加；返回输入 `@`。私聊改用 `one-conversation` 和 `one-message`。设置经「我的账号」，名册经组织齿轮，邀请经组织页。两端样本人数、文字、权限不同，不拿整页像素差当样式差。
- 另以 [`tests/acceptance/support`](../../gui/tests/acceptance/support) 的私有临时 home、隔离网络、`reference-abi`、测试身份启动真实 daemon 和普通 `mobe gui`，不用成员或注册表替身。双宽检查首页、搜索空、菜单、加入／创建框、账号、设置、通讯录、新建群，以及本地创建样例 Agent 和群后的最近列表、个人入口、私聊空／已发、群已发、提及、成员和添加。独立 Agent 回写被拒 `SENDER_NOT_AUTHENTICATED`，未绕过；**真实回信未验证**。公开图只用原型和 Mock；daemon 用于交叉核对结构，不主张两入口数据相等。
- 量取稳定可见节点的 `getBoundingClientRect()` 和 `getComputedStyle()`；读文字本身而非仅容器；尺寸单位均为 CSS px，排版为字号/字重/行高，`normal` 保留原值。不同内容造成的总高度不作目标。下文按**主修改位置**记 39 项，含 T 10 项、C 17 项、P 12 项。新增 C17 与动效选型以 `febcf29402e90e9b779413843d74064172b33544` 重建，保留前一批基线。每个编号只计一次，跨画面复用不加计；旅程差异和保留项不计。

## 关键画面对照

### 对话与侧栏

群聊：[1440 原图](gui-refresh-1316/group-1440.png) · [760 原图](gui-refresh-1316/group-760.png)。右侧样例有引用、小结和对象标签；左侧有原型的总结入口。对比正文层级、头像和底部输入区，不用消息条数判断密度。

![群聊桌面版](gui-refresh-1316/group-1440.png)

![同宽 760：原型保留侧栏，当前单列](gui-refresh-1316/group-760.png)

| 观察位置 | 双栏对照图 | 评审要点 |
|---|---|---|
| 私聊 | [1440](gui-refresh-1316/dm-1440.png) | 原型真人双向，当前为 Agent 历史。比较标题、正文和输入，不等同收发对象 |
| 群详情 | [760](gui-refresh-1316/members-760.png) | 原型保留背景，当前面板全屏；保留当前返回与权限开关 |
| 新建 | [1440](gui-refresh-1316/new-1440.png) | 看单行内距、圆角、图标，不复制额外菜单项 |
| 切换组织 | [760](gui-refresh-1316/org-760.png) | 左为锚定菜单，右为底部面板；不同组织数 |
| 搜索无结果 | [760](gui-refresh-1316/empty-760.png) | 左为居中搜索框，右为底部结果区；两侧均无命中 |

### C17 群聊中线与首条可见消息

![1440 群聊上部，左为当前，右为对齐及间距预演](gui-refresh-1316/alignment-1440.png)

同一群、同一滚动位置对照。两侧均取 1440×900 画面右侧会话区顶部 1140×288，原比例。只注入临时 CSS，按距底 40 对齐，末条消息底边均为 y=794.34。左图单独露出的「回复」属于上一条消息，右图仍可上滚访问它。

| 测点（CSS px） | 1440 当前 → 预演 | 760 当前 → 预演 |
|---|---:|---:|
| 群名钮、消息列中心 x（取整） | 870 → 870 | 380 → 380 |
| 标题容器和标签带宽度 | 1140 → 720 | 760 → 720 |
| 两个标签的 `tablist` 中心 x | 850 → 870 | 360 → 380 |
| 标签带底边 / 可滚动区顶边 y | 109 / 109 → 109 / 121 | 109 / 109 → 109 / 121 |
| 第一条可见消息的完整行框顶边 y | 62 → 126.39 | 70 → 134.39 |

- **横向。** [标题与标签结构](../../gui/src/features/chat/impl/ChatView.tsx)和[布局样式](../../gui/src/features/chat/impl/chat.css)让标题用对称网格，消息列表用 `max-width: var(--ui-measure-content)` 居中。整条 `.chat-tabs` 也居中，但 flex 将两个标签、8 间距和 32 宽的加号合并居中。右侧多出一个动作，标签文字组实际向左偏 20。样例未复现整行右对齐。仅给外框加最大宽度仍会偏 20。
- **纵向。** [MessageList](../../gui/src/features/chat/impl/message/MessageList.tsx) 在跟随最新消息时写 `scrollTop`。稳定后实测 `scrollTop / scrollHeight / clientHeight` 为 277 / 1026 / 709。首个可见行的上部已被滚动区裁掉，「回复」从 y=112.39 开始，离标签带仅 3.39。其中心命中按钮，在同一 x、y=108 命中标签带。未测出跨层遮挡。滚动到顶后首条普通消息从 y=339 开始，滚到底也会改变截断位置。
- **预演。** 标题、标签带与消息列表共用可用宽度减两侧各 16、最大 720 的中线。给 `tablist` 设对称侧槽，右槽独立放加号，分隔线跨列。滚动区外留 12，回复按钮高度 18→24。留白不随历史滚走，保留底部跟随和定位规则。390、820、821、760、1440 各测初显、顶部、中部和底部，预演中线误差均 ≤1，无横向溢出。任意滚动仍允许裁切行，禁止为截图隐藏回复或强制吸附。长名称、换行、无加号、右侧多动作及常驻滚动条另外验收。

### 设置与引导

[个人入口 1440](gui-refresh-1316/setup-1440.png) 是**反例**：左为未接入引导，右为当前提问弹窗。不能靠隐藏输入框来实现未接入状态。[第三方依赖 1440](gui-refresh-1316/tools-1440.png) 左边未安装、右边检测失败；只能比较分组和行布局。

![设置页 1440：同宽容器中比较组头、行和首屏占用](gui-refresh-1316/settings-1440.png)

## 逐页映射

键来自 [`state/routes.ts`](../../gui/src/state/routes.ts)，不是 URL。`+` 表示浮层或对象面板，`/` 后为内部状态。**对应**表示存在相同视觉任务；**局部**只比共用部分；**无**表示该具体画面不在当前共享界面。按原型索引共 51 个操作场景，23 个对应、23 个局部、5 个无同等画面。这里统计视觉任务，未逐步验收业务结果。数据或权限不满足时不强造画面。

| 场景 | 原型状态 | 当前路由、状态及可比边界 | 关注项 |
|---|---|---|---|
| 05-00 | 个人未接入 | 局部 `chat` + `MobeCard` 提问框；接入引导在 `settings` 的 `FirstUseSetupCard`，不是未登录欢迎页 | P01、P02 |
| 05-01 | 检测、选引擎 | 对应 `settings` → 接入 AI → 添加，`EngineSetup` / `DeviceTools` | C04、P10 |
| 05-02 | 原生／网关 | 局部 同页引擎和授权选项，不推断支持矩阵 | P10 |
| 05-03 | 自动安装 | 局部 `DeviceTools` / `ToolInstall`，比较状态行，安装进度未实测 | P10 |
| 05-04 | 手动复检 | 对应 第三方依赖 → 查看安装指引、重新检测；不打开外站 | P10 |
| 06-01 | 密钥输入 | 局部 `EngineSetup` → `ProviderSetup` 或 `device/provider-keys`；工具失败不是密钥失败 | C04、C15 |
| 06-02 | 账号、服务商 | 局部 同页切账号授权／`SubscriptionLoginDialog` | C02、C09 |
| 06-03 | 模拟外部授权窗 | 无，外部服务的页面不归 GUI 主题 | 不移植 |
| 06-04 | 保存并启动 | 局部 服务商配置动作；无同一会话直启结果页 | C02、P01 |
| 06-05 | 启动失败／重试 | 局部 工具失败和表单报错；未覆盖真实启动失败 | C15 |
| 07-01 | 原会话首问 | 局部 `chat` + 个人提问框→选接收人；输入器可比 | C13 |
| 08-01 | 个人首答 | 无相同直答画面，普通 `chat` 只作消息样式参照 | C11、C12 |
| 09-01 | 已有组织与群 | 对应 `chat` 侧栏、`org/members`，群不从名册推断 | C05、P03 |
| 09-02 | 复制邀请 | 局部 `org` + `InviteDialog` 已生成；现行不在新建菜单，链接不入图册 | P04 |
| 10-01 | 粘贴、核对 | 对应 `+org-dialog/join` → 核对组织，另看空提交校验 | C03、C09 |
| 11-01 | 加入完成 | 局部 邀请确认后落到 `org` 并提示已加入；仅 Mock 演示，不验证真实结果 | P04 |
| 12-01 | 已有成员切换 | 对应 `+org-switcher` 当前行、组织齿轮 | C08、P03 |
| 13-01 | 找接待对象 | 局部 `contacts` 与 `org/members` 两处目录，不合并搜索 | P05 |
| 13-02 | 普通私聊 | 对应 `chat/targetUri` 空对话；样例对象类型不同 | C10、C15 |
| 14-01 | 向真人说明 | 局部 `chat/conversationId` 普通已发消息，不加申请按钮 | C11 |
| 14-02 | 接待 Agent 追问与确认 | 无相同专用确认面；现行 `chat-new` 有显式入群申请 | P06 |
| 15-01 | 接收、回复 | 对应 最近行→`chat` 历史与引用；不验证真人回信 | C05、C12 |
| 15-02 | 创建者收到请求 | 局部 `chat` + group 的 `ReviewApplications`，非原型授权通知 | P06 |
| 16A-01 | 搜索勾选 | 对应 group/add → `MemberSelection` | P07 |
| 16A-02 | 添加后回读 | 局部 group/members，名册外观不证明本次提交 | C16 |
| 16B-01 | 授权一次 | 局部 管理员审批区；非同一授权交互 | P06 |
| 16B-02 | 拒绝、过期、执行失败 | 无同组分支回执；保留实际审批失败和未知态 | C15、P06 |
| 16B-03 | 自动添加后核实 | 局部 `chat` 最近行与 group/members；不同身份独立回读 | C16 |
| 17-01 | 最近／搜索群 | 对应 `chat` 最近行、`+search` 命中和无结果 | C05、P08 |
| 18-01 | 群名、详情、成员 | 对应 `chat` 标题→group/members | C10、C16、C17 |
| 18-02 | 服务 Agent 身份 | 局部 成员行→agent 面板；人和 Agent 样例分看 | P05、C16 |
| 19-01 | 提及候选 | 对应 `chat` → Composer 输入 `@`；只比候选和标注 | C14 |
| 20-01 | 发现场问题 | 局部 群历史本人气泡与提及；不把文字当真实提及 | C11、C14 |
| 21-01 | 核对回答 | 局部 群历史对方回复与引用，非现场生成 | C11、C12 |
| S01 | 设置入口 | 对应 `+account` → `settings` 组列表 | P09 |
| S02 | 显示名称 | 对应 `settings/display-name` 表单 | C03、P09 |
| S03 | 更换头像 | 局部 `avatar` subject=user；独立页不是行内展开 | C06 |
| S04 | 外观 | 对应 `settings/appearance` 单选 | P09 |
| S05 | 语言与时区 | 无，`language` 回退列表，不能以类型名判为有页 | 不移植 |
| S06 | 账号与登录 | 对应 `settings/account`，敏感行只在本地查 | P09 |
| S07 | 退出 | 对应 `+logout-confirm`，只看确认态，不退出 | C09 |
| S08 | 接入 AI 列表 | 对应 `settings` 内设备设置→接入 AI；不是服务共享页 | P10 |
| S09 | 新增／复用引擎 | 局部 同页添加与服务商凭据，未证明复用 | P10 |
| S10 | 第三方依赖 | 对应 `settings` → `DeviceTools` | P10 |
| X01 | 新建、选对象 | 局部 `+plus` 和最近区→`chat-new`，不是同一菜单 | C08 |
| X02 | 通讯录发消息 | 对应 `+account` → `contacts` → `chat/targetUri` | P05 |
| X03 | 创建 Agent | 对应 `agent-create` 基础信息 | P11 |
| X04 | 编辑 Agent | 对应 `agent-edit/basics` 等，样例能否进入依能力 | P11 |
| X05 | 新建群聊 | 对应 `group-new` 名称、成员、提交 | P07 |
| X06 | 群成员资料 | 对应 group → person / agent 对象面板 | C16 |
| X07 | 动态 | 局部 `feed`，空筛选与已有内容分开看 | P12 |

**反查当前独有画面。** 五个路由模块登记 13 个 page 键。上述已有同类或局部参照；没有独立等价场景的包括完整 `notifications` 列表、`org-manage` 的管理／移除流程、`device` 下设备概览、诊断、升级、平台、服务与共享，组织机器／拓扑／文件、`org-request-dialog`、对象内多对话标签与小结编辑、Agent 消息流向／运行、未登录和设备初始化。它们是回归面，不因原型缺图而删除。双窗口控制台、故障开关、重置、示例密钥和模拟授权不进入产品。原型也有组织主页、通知和设备菜单，分别对照 `org` 概览和侧栏相应浮层。群资料库无同一群面板页签，不能拿组织文件或 Agent 资料库顶替。新建「新对话」直接进入空会话，现行 `chat-new` 先选对象。退出在原型为独立页，现行为确认框。

## 差异清单

以下各表先列原型，再列当前。最后一列是建议值或保留理由。T 管可复用的值，C 管组件如何组合这些值，P 只记录页面自身的排列。桌面两侧都是 300 侧栏、360 对象面板、720 有效阅读宽度。760 下原型留下 460 给主栏，当前按 `≤820` 单栏展示、菜单切底部、面板全屏。保留现行断点和返回路径，避免把窄屏的可用宽度压回 460。

### T · 主题与语义变量（10）

浅色基准一致。正文 `#211f26`、次文 `#65636d`、卡片 `#fff`、侧栏 `#f8faf8`、分组 `#eff1ef`、选中 `#e7e9e7`、边界 `#dfe2df`。继续在 [主题文件](../../gui/src/styles/themes/mobe-v5.css) 管颜色、字体族和阴影，在 [语义层](../../gui/src/styles/tokens.css) 引用。下表写「新增」的名称均为提案。保留现有 Geist 和 Noto Sans SC 本地字体，禁止页面添加外链字体。

| 项 | 原型实测 | 当前实测或现有刻度 | 提议与影响范围 |
|---|---|---|---|
| T01 阅读字号 | `.app` 15，常用 12、13、14、15、18、20、26 | `.app-frame` 16，`--ui-text-xs` 至 `3xl` 为 12、13、14、16、20、24、30 | 新增 `--ui-text-reading` 15 给消息、最近标题和菜单。保留全局 16 和密集说明 12 |
| T02 行高 | 正文 1.6，双行列表 1.35 | `--ui-leading-tight/snug/normal/relaxed` 分别 1.2、1.35、1.5、1.65，部分列表继承 `normal` | 新增 `--ui-leading-reading` 1.6，双行行高显式复用 snug，避免字体回退改变行距 |
| T03 标题与字重 | 对话框 18/600/28.8，引导 18/650/25.2 | 弹窗 20/600/24，`--ui-weight-regular/medium/semibold` 为 400、500、600 | 新增 `--ui-text-section` 18，弹窗和引导上限 600，正文 400、可选项 500，不引入 650 |
| T04 留白 | 常见 6、10、14、18、22，行距 2 | `--ui-space-1…6` 为 4、8、12、16、20、24，后续为 32、40、48、64、80、96、128 | 新增 `--ui-reading-pad` 10 和 `--ui-row-gap` 2；大区域沿用 12/16/20，按需计算半步 |
| T05 圆角 | 表单 13/14、行 18、菜单和气泡 22、弹窗 26、胶囊 999 | `--ui-radius-xs…2xl` 为 8、12、20、28、40、48，pill 999 | 新增 `--ui-radius-row` 18、`--ui-radius-bubble` 22。菜单可复用 22 的基础值，弹窗保留 28，避免每种容器一个新刻度 |
| T06 贴面控件 | 白色圆钮有 `0 1px 2px` 黑 6% 和内描边 1、深紫约 15% | 白底内线 1，`--ui-shadow-card` 为 none，输入栏另有浮影 | 新增 `--ui-shadow-control`，只用于可点白色表面。与显式边框二选一，暗色按本主题边界重配 |
| T07 悬浮层 | 菜单 `0 20px 40px` 深灰 10% 加内线，候选 `0 8px 28px` 黑 14% | `--ui-shadow-popover` 主影 `0 12px 32px -12px` 黑 18%，`--ui-shadow-dialog` 主影 `0 24px 60px -20px` 黑 25%，另有细线 | 菜单用较宽、较淡的影，候选沿用小浮层档，对话框保留遮罩。底部面板只强调上缘 |
| T08 控件高度 | 40 圆钮、44 输入及主动作、48 左右的复合行 | `--ui-control-height-sm/md/lg` 为 40、48、56，输入器图标按钮仅 32 | 新增 `--ui-control-height-form` 44，紧凑按钮复用 sm；48 保留给触摸和较复杂表单 |
| T09 状态色 | 通知红 `#ce2c31`，提及字 `#2a7e3b` 叠浅色染底 | 通知红 `#e5484d`，提及字同色、底 `#e9f6e9` | 数字徽标新增 `--ui-badge-danger` 映射可读深红，保留当前提及配对。勿全局改 `--ui-danger` |
| T10 焦点 | Tab 取样 14 步，外圈 3，偏移 2，`rgba(5,0,29,.45)` | `--ui-focus-width` 2，偏移 2，`--ui-focus` 对应同类半透明色 | 试 3 的键盘焦点环，留足外缘，逐主题检查。复合输入器只绘制一次 |

### C · 共享控件与复用视图（17）

| 项 | 原型实测 | 当前实测 | 提议与不变条件 |
|---|---|---|---|
| C01 页头 | 设置页头高 63，标题 20/600/25 | 64，16/600/normal | `ShellPage` 高度保留，主标题 20，长标题给返回和动作留位 |
| C02 按钮 | 主动作高 44，15/500/24，圆形关闭 40 | 主动作 48，16/500/19.2，关闭 40 | `Button` 提供表单尺寸，`IconButton` 保持标签、键盘语义、加载和禁用占位 |
| C03 标签和单行框 | 标签 13/400/20.8，框高 44，左右 16，15/400/24 | 标签 13/500/19.5，框高 48，左右 20，14/400/21 | `Field` 统一上下节奏，复用 T08，错误关联与密码遮蔽保留 |
| C04 内嵌字段与选择 | 群名独立标签，输入高 48.4、圆角 14、有边框；选项呈小胶囊 | 群名标签和输入同处高 47、圆角 20 的灰行，部分选择用大块单选 | 复用字段和单选控件，区分整行与独立框；键盘、选中标记及可见标签保留 |
| C05 最近会话行 | 276×62，内距 10/12、圆角 18、行间 2，标题 15/500/20.25，摘要 13/400/17.55 | Mock 276×52，内距 8/12、圆角 20、行间 4，13/500/normal 与 12/400/normal | `ListRow` 只给阅读型双行增加变体；两端头像与文字间距均为 12。时间、未读与空摘要各自实测 |
| C06 头像 | mobe 72、角标 29、账号 44，群行 36、标题 28 | 56、22、32，群行 36、标题 28 | 放大入口层级，保持行内比例。沿用当前头像生成、图片和首字回退，禁用虚构在线点 |
| C07 图标与徽标 | `.ez-icon`、内联 SVG 和字符箭头混用，工具栏图标 18；通知 18×18，白字 11/600/18 | Phosphor bold/fill，`--ui-icon-sm/md/lg` 为 18/22/26；通知约 15.5×14，白字 12/600/normal | 继续走 `Icon`，不引入第二套图标。徽标高至少 18，保留 12 数字，宽度适应多位数，与列表未读点分开 |
| C08 锚定菜单 | 组织/新建宽 300/280，内距 8、圆角 22；新建项高 44，左右 14、间距 12、圆角 14、15/400/24 | 360/260，内距 12、圆角 20；项高 35，内距 8/4、间距 8、圆角 8、13/400/normal | 调 `--ui-menu-text`、`--ui-menu-item-radius`、`--ui-popover-padding` 与行高，先保留可容齿轮的宽度。底部面板不套桌面宽度。切换组织的层级用头像前的展开／收起列、字重和浅色表示，不缩进（#1342 第 1b 批） |
| C09 对话框 | 加入宽 460，内距 22、间距 16、圆角 26 | 宽 560，内距 24、圆角 28，两侧遮罩均约 20% | 简单表单收窄，长目录 ID、三页签和多步提示可保持宽版。关闭、焦点约束和恢复沿用 `Dialog` |
| C10 会话标题 | 高 68，内距 12/16，白色标题钮 44 高、15/500/24 | 高 60，内距 8/12，透明描边标题钮 16/500/normal，下方另有 49 高标签区 | 标题钮统一 T06，两侧头像仍 28、间隔 8。保留对象内下划线标签，不能照抄总高度 |
| C11 消息 | 正文 15/400/24，本人气泡内距 10/18、圆角 22、底 `#f8faf8` | daemon 本人正文 16/400/26.4，内距 8/12、圆角 28、底 `#eff1ef` | 收紧行高，左右加留白。双方收到的普通消息均透明，消息间距 20、正文上限 720 保留；小结另测 |
| C12 引用及回复 | 引用高 48.4，内距 5/10、右圆角 8、浅底、12/400/19.2；回复 40×28 | 样例高 40，内距 4/8、直角、透明、左线 2、13/500/15.6；回复 62×18 | 统一浅底与左线、弱化引用字重，扩大回复命中区。保留定位原消息、截断和无权限提示 |
| C13 输入器 | 桌面外宽 760、高 56，白底、内距 8、胶囊，输入 40 高、动作 40 | 宽 720、高 66，白 92%、边框 1、内距 8/12、圆角 40，文本域 48 高、动作 32 | 试 720×56 单行起步，按钮 40，`focus-within` 明示焦点。保留多行文本域、输入法、草稿、附件与小结，长文增长不挡最后一条 |
| C14 提及候选 | 宽 320、圆角 18、内距 6，项高 44.4、14/400/22.4，行内提及圆角 4 | daemon 宽 320、圆角 28、内距 4，项高 40、16/400/normal，行内圆角 8 | 项靠近 44，外框用行圆角，保留对比度、选中指示、方向键、真实对象 ID 和滚动定位 |
| C15 空态及错误 | 搜索空态高 80、内距 28、15/400/24；示例密钥错误用深色短提示 | 空态图标加 14/600/16.8 标题；加入空提交有 2 红内圈与 13/500/19.5 说明 | 统一空态字距和上下留白。校验保留行内文字与重试，不用短提示代替；错误样本属不同字段 |
| C16 对象面板 | 桌面 360，居中 72 头像，标题 20/600/32；成员分组行 46，添加横跨 323 | 桌面 360，身份横排 48、间距 12，成员行约 51，右有开关和审批 | 加强身份标题与成员分区，行操作独立对齐。760 继续全屏，禁用、权限、审批、返回和滚动均保留 |
| C17 群聊对齐 | 无同构双标签，沿用当前入口 | 标题与正文居中，标签组因右侧加号偏左 20，滚动边缘可露出孤立回复 | 见上方双宽实测。共用列宽、对称侧槽、滚动区外留白。依据 Impeccable `layout` 和 Modern Web Guidance `tabs` |

### P · 局部布局（12）

下表路径相对 `gui/src/features/`，`impl` 仅标明各自的维护位置。跨模块仍从 `index.ts` 引用。

| 项与位置 | 原型 | 当前 | 建议 |
|---|---|---|---|
| P01 个人入口 `chat/impl/recents/MobeCard.tsx` | 名称 15/600/24，主区居中展示开始设置或消息 | 名称 14/600/16.8，提问弹窗内有示例和接收人 | 调入口名称和头像间距，弹窗按问题、示例、输入分区。保持当前接收人流程 |
| P02 首次引导 `chat/impl/recents/guide/collaboration-guide.css`、`gui/src/app/first-use/` | 侧栏卡 272×160，浅绿 `#e1eead`，内距 16，右侧预留 48，圆角 18 | 样例 276×115，白底、内距 12、圆角 28；设备步骤另在设置 | 试主题浅强调色和 16 内距，给关闭钮留位。按原有条件出现，不以颜色推断就绪 |
| P03 导航 `org/impl/entry/org-entry.css`、`chat/impl/recents/recents.css`、`gui/src/app/shell/` | 侧栏内距 14/12/16、间距 6，组织钮高 28、字 12，最近组头 27.2，底部动态高 44 | 内距和间距 12，组织钮高 40、字 14，组头含操作高 56，动态高 40 | 压缩非交互留白，缩小组织钮的可见底色，保持命中区。通知、设备、服务和选择对话对象仍在原位 |
| P04 邀请与加入 `org/impl/dialogs/InviteDialog.tsx`、`entry/OrgDialogView.tsx` | 邀请整页，链接行 684×48.4；核对目标占单行 | 邀请在框内，核对块宽 512、间距 8，含目录 ID 与确认动作 | 目标名称优先，标识可换行；复制反馈和输入遮蔽不变。确认后当前 Mock 进入组织页 |
| P05 目录与成员 `account/impl/contacts/ContactsView.tsx`、`agents/impl/panel/` | 目录行 684×46，间距 12，14/400/22.4 | 1092×51，间距 8，另有发消息、角色和状态 | 限制说明行宽，右侧固定操作对齐；同名时保留能区分身份的完整信息入口 |
| P06 入群 `chat/impl/admission/Admission.tsx` | 授权独立页，信息行 684×46，底部并排动作 | 审批卡宽 327、内距 12、圆角 20，操作纵排 | 只调申请人、对象、时限与操作的间距和字重。保留审批及撤销语义，不补原型授权横幅 |
| P07 群表单 `chat/impl/new/GroupNewView.tsx`、`members/MemberSelection.tsx` | 720 内双栏，已选区宽 288、内距 16 | 新建表单宽 560，添加位于 360 面板内 | 统一名称、搜索和已选分区的留白，窄容器保持纵排。多选、过滤与提交条件不变 |
| P08 搜索 `chat-search/impl/SearchView.tsx` | 640 居中，圆角 26，空结果区宽 620 | 锚定层内容约 304、内距 12，窄屏底部展示 | 输入和结果首列对齐，空态居中，保留快捷键、现有定位和点击外部关闭方式 |
| P09 设置 `account/impl/settings/user-settings.css` | 内容 720，组内距 4/18，行高 46、14/400/22.4，外观选项约 50×34 | 内容 720，组内距 0/8，行高 44、13/500/normal，选项约 81×48 | 组内横向留白加至 16，标签减重，值右对齐，外观单选不缩热区。两侧分组底色和圆角 20 一致 |
| P10 引擎和依赖 `model/impl/views/EngineSetup.tsx`、`device-tools.css` | 工具行 684×78.8，内距 15/0、间距 10、字 15，手动指引单独展示 | 行 720×72，内距 16、间距 12、字 13，行内展开指引 | 对齐工具名、状态和操作。核查 `.device-settings .user-settings__rows` 覆盖，分别展示未安装、检测失败、绑定未确认 |
| P11 Agent 创建与编辑 `agents/impl/agents.css`、`edit/agent-edit.css` | 表单约 684，白色描边框高 43、圆角 13，职责区高 64 | 可用宽 1092，浅底胶囊 48，职责区高 66、圆角 20 | 约束基础字段阅读宽度，职责区随文字增高，成员模型选择、发布、消息流向和运行页签保持可用 |
| P12 动态 `feed/impl/feed.css`、`blocks/view/FeedBlockView.tsx` | 筛选钮 70×40，空态 720×194、内距 48/12 | 列表宽 720、卡间距 16，筛选后另有退出筛选和查看全部 | 空态留白和筛选首行对齐；已有内容时保留评论、分享、回到对话及能力控制 |

### 指南复核与差异归属

只读核对 [Modern Web Guidance](https://github.com/GoogleChrome/modern-web-guidance/tree/f86bda736bdb4cf7391e097b74adb0c2c8b700d0/skills/modern-web-guidance/guides) 与 [Impeccable](https://github.com/pbakaus/impeccable/tree/46fe6de8d5e75961bf8c950f2b6126ca9044c7a6/.claude/skills/impeccable/reference)。前者两个入口中的 Chrome 扩展规则不适用。后者 26 个 `SKILL.md` 中 22 个是不同环境的同一指南，另 4 个是测试样本。按实际适用条目归并，未安装或复制指南。以下复用差异编号，数值目标由本设计提出。

| 涉及项 | 现状与处理 | 来源技能及篇目 |
|---|---|---|
| 布局（C17） | 群名、双标签和列表有 20 的中心差。保留加号在 `tablist` 外单独聚焦，选中下划线继续由 `aria-selected` 驱动 | Modern Web Guidance `ui-components/tabs`，Impeccable `layout` |
| T01、T02、C05、C11 排版 | 重测标题和摘要只有 13/12，消息 16/26.4。双行列表增加层级，正文单独核对中文、数字与中英换行 | Impeccable `typeset` |
| T04、C05、C12 间距 | 最近行上下仅 8，回复目标高 18。阅读行试 10，回复扩大到至少 24，触摸布局再增大热区 | Impeccable `layout`、`adapt`、`audit` |
| T09、C07 对比度 | 通知白字 3.91∶1 未达小字目标，修徽标专用色。现行提及 4.54∶1，保留并测各底色 | Impeccable `audit`、`polish` |
| T10、C13 键盘焦点 | Shift+Tab 再 Tab 回输入区，文本域匹配 `:focus-visible`，自身与容器均为 `outline-style: none`。预演在容器显示 3 实线，需核对裁切与焦点离开后消失 | Modern Web Guidance `accessibility/accessibility`，Impeccable `audit` |
| C02、C08、C15 交互状态 | 加入空提交有文字和红圈，搜索有空态，菜单能 Esc 关闭。保留反馈并补焦点恢复、禁用、失败重试与加载状态检查 | Impeccable `polish`，Modern Web Guidance `accessibility/accessible-error-announcement` |
| C05、C08、C11 动效 | 列表和浮层直接切换，定位另有硬编码 400ms。将呈现时序收口，减弱时立即到终态，选中和加载仍可读 | Modern Web Guidance `ui-behaviors/motion`，Impeccable `animate` |

## 动效（Motion）

**采用 Motion for React 作为唯一组件动效库。** 统一从 `gui/src/components/motion/index.ts` 消费预设。保留现有时长刻度，选中、消息、键盘焦点和关闭动作立即生效。下文为设计阶段的隔离测量。首批产品使用同一库的精简入口。

### 哪些真的动了

在 1440×900 浅色 Chromium 分别设 `no-preference` 和 `reduce`，对两份离线原型及同一版 Contract Mock 构建读取计算样式和过渡、动画事件。核对新建菜单、加入或创建组织框的节点出现和消失，再选会话；原型另跑个人首问及群内提及至模拟回复。下表区分**页面实测**和**仅有样式定义**，原型的通用组件不一定被演示页面采用。

| 场景 | 522 原型 | 现行 GUI | 建议 |
|---|---|---|---|
| 悬停、按下 | `.hv` 圆钮、菜单项和行背景实测 150ms `ease`。内嵌 `.ez-btn` 另声明位移 160ms、颜色 180ms，卡片背景 200ms | [Button](../../gui/src/components/ui/button.tsx) 等用 120ms 标准曲线；侧栏新建圆钮未见过渡 | 统一交互底色、文字和边框，按下不改变布局；焦点环立即显示 |
| 列表选中 | 最近行悬停和选中切换都触发 150ms 背景过渡 | [ListRow](../../gui/src/styles/primitives.css) 的 hover 和 `is-selected` 直接换底色 | 仅对切换的行做短背景过渡，选中语义、未读数和滚动位置即时更新，不移动整列 |
| 浮层、对话框进出 | 实测 `.pop` 和 `.dlg` 本体开关未见进出动画。内嵌通用对话框另设遮罩 200ms `ease-out`、面板 300ms `cubic-bezier(.16,1,.3,1)`，从下移 14px、缩放 .97 进入；未见配套退出 | 新建和组织框直接出现、消失；触发钮变色不算浮层动画。[Dialog](../../gui/src/components/primitives/Dialog.tsx) 关闭即返回 `null` | 菜单试淡入并从锚点偏移 4px 归位，弹窗只淡入，底部面板最多上移 8px。菜单关闭即释放交互与焦点，仅装饰层可短暂淡出。对话框若无法分离语义与视觉，则即时卸载 |
| 消息到达 | 群聊和个人模拟回复直接出现，未观测到气泡入场或逐字动画 | [消息列表](../../gui/src/features/chat/impl/message/MessageList.tsx) 与 [样式](../../gui/src/features/chat/impl/chat.css) 未设新消息入场；400ms `ease` 是定位原消息的背景高亮，非收信动画。Mock 只验证打开历史 | 仅跟随最新时、确认为实时新增的消息可短暂淡入。首屏、补历史和重连直接显示，保留定位和滚动控制 |
| 正在输入／思考 | 个人首问实测为「正在思考…」文字；虽有 `.dot` 1.2s 无限闪烁、三点延迟 0/200/400ms 的定义，此处未触发 | [头像](../../gui/src/components/avatar/avatar.css) 声明 `thinking` 眼神 2.4s、芽摆动 1.7s，`working` 0.9s，均 `ease-in-out` 循环。打开群历史只观察到 4.6s 空闲眨眼，不能据此推断对方在输入 | 仅呈现已有状态来源，不从发送、超时或未回消息推断思考。无可信信号不加指示器；有信号则保留静态可读文字，不逐帧播报 |
| 进度与定位 | 工具进度宽度 160ms `linear`；动态定位样式 780ms `ease-in-out` 两次 | 进度宽度 180ms 标准曲线，加载图标 260ms `linear` 循环，动态定位 1500ms 标准曲线 | 进度只跟随真实值；保留独立的提示时长，不将循环周期当作界面响应时长 |

### 第 1 批的动效变量与验收

原型声明 `--dur-fast/base/enter` 为 150/250/500ms，实际高频反馈更短。沿用 [tokens.css](../../gui/src/styles/tokens.css) 的三档，**不用 500ms 作为通用入场时间**。保持 `--ui-ease-standard: cubic-bezier(0.2, 0.8, 0.2, 1)` 处理颜色与进度；仅在试用浮层入场时新增 `--ui-ease-enter: cubic-bezier(0.16, 1, 0.3, 1)` 处理短位移。仅列出要过渡的属性，禁止 `transition: all`。

| 变量 | 建议值 | 使用位置 |
|---|---:|---|
| `--ui-motion-fast` | 120ms | C02 按钮、C05 选中行、C08 菜单项以及开关反馈；把开关的硬编码 120ms 收回变量。今后已有退出阶段的控件可用这档淡出 |
| `--ui-motion-base` | 180ms | C08 菜单、C09 弹窗和遮罩入场，进度条更新；遮罩与内容并行，不叠加等待 |
| `--ui-motion-slow` | 260ms | 仅试用于窄屏底部面板入场，保留现有加载图标用法；不套用到消息、键入或键盘导航 |

**减弱动态效果优先。** 原型 `reduce` 下仍观测到 `.hv` 过渡和工具进度变化。现行 `gui/src` 搜到 13 处 `prefers-reduced-motion`，其中 3 处为注释、10 处为媒体查询。[全局规则](../../gui/src/styles/app.css) 在 `reduce` 下取消动画、过渡和平滑滚动；本次 Mock 复测未记录到动画或过渡事件。新增动效只在 `no-preference` 启用，默认就呈现最终位置和不透明度。减弱模式仍显示选中底色、焦点、加载文字和静态定位标记。业务完成、关闭与清理不能依赖 `animationend`。

### 生产构建增量与取舍

复制完整 GUI 到隔离目录，沿用 [Vite 配置](../../gui/vite.config.ts)、锁定的 React 和 Tailwind，保留原入口分支。无探针的生产构建与当前 `dist/assets` 的 JS、CSS 文件名一致，分别为 435,043 和 76,231 B。对照组加入同一 React 开关、列表项和消息追加探针后为 **435,331 + 76,231 B**。各方案同步引入，只替换呈现适配器。对 `assets` 内每个压缩后 JS、CSS 单独做 gzip level 9 再求和，扣除对照组，不计字体、开发工具和 sourcemap。两次重建字节数相同。下表单位均为 B，包含适配代码。日期为所测版本的 npm 发布日。

| 方案及许可 | Δ JS | Δ CSS | Δ 合计 | React 进退场、布局与减弱 | 构建及运行环境 |
|---|---:|---:|---:|---|---|
| [tw-animate-css](https://github.com/Wombosvideo/tw-animate-css) 1.5.0，MIT，12-15 | 131 | 475 | **606** | `animate-in/out`、`fade-in/out`。React 需自行保留退出节点、处理取消。无自动布局过渡。减弱时不加类且同步卸载 | Tailwind 4 仅生成命中工具类，JS 增量来自适配器。SSR 可输出终态，WebView 用 CSS。包最小，浮层生命周期仍需维护 |
| [Anime.js](https://animejs.com/documentation/getting-started/using-with-react/) 4.5.0，MIT，06-22 | 12,460 | 0 | **12,460** | ref + effect，`animate`、`onComplete`、`revert`。可用 scope 管理清理与媒体偏好，退出驻留自己管。v4 有 [createLayout](https://animejs.com/documentation/layout/)，需协调 DOM 测量与提交 | 只导入 `animejs/animation`，布局另计。服务端不访问 DOM，客户端挂载后运行。适合精细时间线。按指定 v4 测，最新主线已到 v5 |
| [Motion](https://motion.dev/docs/react-reduce-bundle-size) 15.0.3，MIT，12-15 | 36,215 | 0 | **36,215** | [AnimatePresence](https://motion.dev/docs/react-animate-presence) 用稳定 key 保留退出层。`useReducedMotion` 加静态分支。[layout](https://motion.dev/docs/react-layout-animations) 能跟随提交重排，首批不用 | `LazyMotion` + `domAnimation` + `motion/react-m`，不含完整布局功能。`motion` 传递依赖同版 `framer-motion`，不另装或直引后者。支持[服务端首帧](https://motion.dev/docs/react-motion-component)，客户端启用 |

每组在同一 Python host、隔离 Chromium 下切换浮层、追加一行和一条消息。为公平测量均用 180ms 线性透明度，逐帧检查四个过程和最终节点。普通模式均见中间值，减弱和无动画对照均无中间值。探针只验证呈现机制，未模拟真实收信。三者在现代 WebView 中原则上可用，缺少所需能力时直达终态。当前是客户端 GUI，SSR、水合、Tauri WebView 与原生壳均未实测。维护信息只说明上游近期有发布，不保证长期支持。

**选择理由。** Motion 比 Anime.js 多 23,755 B。可换取 React 树内统一的退出驻留、取消与状态切换，减少每个浮层分别实现计时和清理的风险。首批建议总增量上限 40 KiB gzip，含共享封装，按同口径复测。若引入 `domMax`、共享布局或额外库，先单列测量并重新评审。超预算先缩小功能集，不在组件中引入另一套引擎。

### 单一动效模块

- **公共面。** `gui/src/components/motion/index.ts` 只导出 `MotionProvider`、`Presence`、`MotionItem` 和语义预设名。`impl/` 管理库导入、生命周期、样式和偏好。`styles/tokens.css` 是时长和曲线的唯一数值来源，模块在客户端按主题读取并校验，统一换算 ms → s 和曲线控制点。读取失败、服务端、偏好未知均直接展示终态。外部只传预设、可见性、稳定 ID 和内容，不开放原始 `transition`。
- **预设。** `feedback` 120ms 标准曲线，`popover` 180ms 入、120ms 出，`dialog` 180ms 淡入，`sheet` 260ms 入，`rowEnter` 与 `messageArrival` 120ms 只变透明度。短位移用进入曲线。已有进度、定位和头像循环归入专用预设与变量，迁移时保留业务停留时长。禁止对初始列表、回放和每次重渲染逐行编排。
- **关闭与重开。** `Presence` 留在条件渲染外。现有控件仍负责 Esc、焦点、语义、遮罩和滚动锁。关闭当帧释放交互并恢复焦点，退出层 `inert`、`aria-hidden`、不接收指针，不复制业务树。重新打开取消旧退出，过期回调不得移除新内容。切路由或卸载同步清理。
- **减弱。** [MotionConfig](https://motion.dev/docs/react-motion-config) 设 `reducedMotion="user"` 仍可能保留颜色和透明度。模块通过[偏好钩子](https://motion.dev/docs/react-use-reduced-motion)及媒体变更监听统一短路所有非必要动效，偏好切换中也取消正在播放的动画。CSS 全局规则继续兜底，不能单靠它停止 JS 动画。

验收在 1440、821、820、760 分别跑两种偏好：悬停→切换最近行，开关菜单和对话框，快速连开再按 Esc，核对焦点、点击、滚动与最终节点；重开历史不能重播或移动阅读锚点。除稳定截图外，检查事件目标与计算时长，避免把按钮或头像的动画判为容器动画。`reduce` 下非必要动画事件须为零，关闭后不得残留遮罩。真实输入／思考状态和跨平台动态表现尚未验证。

## 动效组件从哪里来

**Owner 已裁决，2026-12-19。** 先找 MIT、Apache-2.0 或 ISC 的 shadcn 风格 Motion 组件，合用则署名适配。没有合用组件时通过同一动效模块独立实现。**不复制任何 Animate UI 代码**，包括修改后再分发。设计阶段没有引入第三方组件源文件。

以 `shadcn`、`motion`、`components` 检索公开仓库，按注册表、实际 `motion/react` 导入、能否保留本地控件的键盘与状态责任筛选。下列链接指向逐份核对的根许可原文，日期为抽样提交日。仅评估公开条目，不推及付费模板、字体、图标或独立授权文件。

| 来源与许可 | 核对的实现 | 取舍 |
|---|---|---|
| [Motion Primitives · MIT](https://github.com/ibelick/motion-primitives/blob/120f64f6ca60348e251f929e9c81f11ccbe45eda/LICENCE.md)，09-28 | `public/c/transition-panel.json` 和 [TransitionPanel](https://github.com/ibelick/motion-primitives/blob/120f64f6ca60348e251f929e9c81f11ccbe45eda/components/core/transition-panel.tsx)，按 key 切换的 `AnimatePresence`，无控件业务状态 | **选作复制来源**，只适配 C15 空态／结果切换的展示容器。C08/C09 的焦点和定位继续由本地控件管理 |
| [Magic UI · MIT](https://github.com/magicuidesign/magicui/blob/1675105373fda92091ead415113de76af5482c91/LICENSE.md)，12-19 | `AnimatedList` 用定时器依次展示，带 `layout` | 不接管 C05/C11 的消息顺序或出现时机 |
| [Cult UI · MIT](https://github.com/nolly-studio/cult-ui/blob/d71b1428b811c2779d46ea41b7ef8c9f9c9991c2/LICENSE.md)，10-29 | `direction-aware-tabs` 自管选中、方向、尺寸，另依赖 `react-use-measure` | 保留本地受控下划线和方向键，避免两套选中状态 |
| [Kokonut UI · MIT](https://github.com/kokonut-labs/kokonutui/blob/752b96cc38b14dcf30faa005c7782cb6c2e963fd/LICENSE)，12-19 | `morph-popover` 内含输入、发送阶段和计时器 | 不适用于普通锚定菜单 |
| [SmoothUI · MIT](https://github.com/educlopez/smoothui/blob/c3f0c815a544cec5a99938a8e4d9931883ec9fe6/LICENSE)，12-14 | `animated-list` 有减弱钩子，也带队列定时、错峰和配套按钮 | 仅需单项淡入，不接入另一套列表控制 |
| [Transition Kit · MIT](https://github.com/shadcn-labs/transition-kit/blob/f6826ab3db17179a39ec9f7209bb04bcc3320611/LICENSE)，12-18 | `motion/morphing-popover` 通过共享 `layoutId` 变形并处理焦点 | 重复现有焦点职责且增加布局功能，首批不用 |

**复制边界与维护。** 设计合入后，仅从 `120f64f6ca60348e251f929e9c81f11ccbe45eda` 取上述单文件到动效模块 `impl/`，不安装组件集，不让 CLI 覆盖 [primitives](../../gui/src/components/primitives/) 或 [shadcn 映射](../../gui/src/styles/shadcn.css)。保留 `Copyright (c) 2024 ibelick`、完整 MIT 许可及免责条款，记录来源、版本、改动和随包声明。换成本地类名工具、`--ui-*`、稳定状态 key、`m.div` 和模块预设，移除任意动效参数，保留首帧静态。状态文案即时播报且只播一次。消息流、整个标签页、表单和焦点容器不随它重挂。上游升级按固定提交人工比对许可与差异，再跑同一组回归。其余预设由本项目实现。

**主要设计参考。** [Animate UI](https://github.com/imskyleen/animate-ui/tree/bb02a8258a0d50908c940b9d2cf17ef89ce3400b) 固定 `bb02a8258a0d50908c940b9d2cf17ef89ce3400b`（12-16）。旧 `apps/v1/apps/www/public/r/` 以 shadcn 注册表分发，`primitives-radix-popover` 依赖 Motion、Radix 和额外 hooks。样式层用 `bg-accent`、`text-muted-foreground` 等语义类，部分标签还写死 `duration-500`。当前 `@animate-ui/react` 2.5.1 提供可替换导入的 primitives，Popover 组合 `forceMount`、`AnimatePresence` 和锚点原点。`utils/motion` 集中 spring、transition 与速度，偏好默认 `user`，结合 Provider、MotionConfig 和媒体监听。借鉴分层、锚点和偏好管理，采用本地 `--ui-*` 与统一预设。其 [MIT + Commons Clause](https://github.com/imskyleen/animate-ui/blob/bb02a8258a0d50908c940b9d2cf17ef89ce3400b/LICENSE.md) 允许作为应用的一部分使用，禁止单独或打包出售或原样再分发组件。公开源码树会暴露可单独取用的组件，署名或换色不能消除该风险。

**同名项。** 最接近所说的 “Motion UI” 是 [Motion 官方 Motion UI](https://motion.dev/docs/react-motion-ui-installation)，与 Foundation 的 Sass Motion UI 无关。[Motion+](https://motion.dev/plus) 提供 shadcn 安装方式，也能经会员私有注册表依赖 `@motionplus/core`。多数 API 与示例为 MIT，但 FX 等另有源码限制。未访问会员内容或验证其逐件授权，公开构建不依赖私有令牌，不选其代码。开源 `motion/react` 本身可独立使用。

## #1265 可选导览与 05 设置页

**建议只在用户选择导览时懒加载 Driver.js**，先由 #1265 验证。正常设置流程始终可用，加载失败保留原页和退出入口。该库负责定位和步骤，组件动效仍只走 Motion。`driver.js` 1.14.0（11-13，[MIT](https://github.com/nilbuild/driver.js/blob/7c442ae7e2722585de297ffe97b6e3e99e951b45/license)）在同一构建对照中同步引入 `driver`、`driver.css` 和两步示例，gzip 增量 JS 15,309 B、CSS 1,558 B，共 **16,867 B**。分块后的首屏及首次打开成本待测。

- **启动。** 共享控制器接受显式「查看引导」或 daemon 明确的一次性首用信号。现有 [onboarding.status](../../gui/src/client/generated/types.ts) 的 `firstRun.state` 用于判断资格，`none` 不能证明从未展示过导览。在没有可持久消费的一次性信号前只手动启动。已跳过、已记录、缺失、不可用或损坏均不自动启动。刷新、重连和重渲染不重放，导览结束不代替配置确认。
- **运行时数据。** 由 #1265 控制器传入版本、步骤 ID、目标键、文案键、位置和适用条件。单一适配器将白名单目标键解析到当前可见页面唯一的 `data-tour` 元素，组件只声明属性。拒绝任意选择器、HTML、脚本和操作回调，文案用本地化纯文本并转义。缺失目标跳过可选步，必需目标不可用则结束并提示。换页、换主体、目标消失或卸载立即 `destroy()`。预览、Web 和壳共用同一树和适配器，真实状态走 daemon request，样例走契约，不另建存储或数据通道。
- **键盘与焦点。** 按[配置](https://driverjs.com/docs/configuration)保留方向键、Esc、可见关闭和跳过。焦点约束范围含浮层、被高亮元素及显式允许区域，避免与其他模态框叠加。双偏好实测，两步探针正反 Tab 各四次未逃逸，向右方向键换步，Esc 移除浮层。键盘确认触发钮已聚焦后启动，关闭当帧及 450ms 后焦点均落在 `body`，显式恢复才回到触发钮。必须保存并恢复有效触发点，已卸载则回页标题。读屏播报、原生壳和真实设置页焦点仍待验证。
- **减弱和主题。** 两种偏好均设 `animate: false`、`smoothScroll: false`，禁用 nudge 等额外效果，减弱模式同步关闭导览 CSS 过渡。用 [popoverClass](https://driverjs.com/docs/theming) 限定选择器，把浮层底色、文字、间距、圆角、阴影、焦点和按钮映射到本地 `--ui-*`，确保 portal 继承当前主题。浅暗色验证箭头、遮罩、高亮和文字对比度。

示例由运行时传给 [FirstUseSetupCard](../../gui/src/app/first-use/FirstUseSetupCard.tsx) 所在页面。以下为拟议目标键，不代表新增契约字段。

| 步骤 ID | `data-tour` 值 | 说明与条件 |
|---|---|---|
| `tour05.engine` | `setup.engine` | 「选择已有的 AI 引擎，也可以稍后设置。」仅在引擎选项可见时展示 |
| `tour05.auth` | `setup.auth` | 「查看当前引擎可用的授权方式。」仅在有可选项时展示，不选择、不读取输入值 |
| `tour05.tools` | `setup.tools` | 「第三方依赖可查看本机工具和安装指引。」不代点安装，不打开外站 |
| `tour05.connect` | `setup.connect` | 「准备好后点接入 AI。」结束并交回页面，用户自行确认下一步 |

## 哪些细节不照搬

- **对比度。** 按 sRGB 先合成半透明背景，再用相对亮度计算 `(L亮 + 0.05) / (L暗 + 0.05)`。正文对白 16.30∶1，次文对侧栏 5.63∶1、对分组 5.20∶1。白色数字对现行通知红 3.91∶1，改原型深红可达 5.21∶1。原型提及绿字叠在约 `#dfebe1` 上仅 4.13∶1，保留现行 4.54∶1 的组合，逐个测选中、悬停与深色。普通小字按 4.5∶1 验收。
- **边界和焦点。** 浅边、分组、侧栏对白依次只有 1.31、1.14、1.05∶1。装饰分隔可淡，识别输入和选中不能只靠这些色差。必要控件边界和焦点按 3∶1 检查。原型半透明焦点环对白、侧栏和选中底约 3.29、3.25、3.19∶1。当前输入器文本域移除了自身外框，需检查组合控件焦点是否始终可见，尤其在截断、滚动和底部面板内。Tab 取样不能证明全站通过。
- **命中区。** 原型有 25–34 高的小控件，当前回复行高仅 18。测实际可点击矩形和相邻间距，按 WCAG 2.2 的 24×24 及间距等例外逐项判断；触摸优先争取 44×44。可用透明内距增大命中区，不能互相覆盖。保留按钮名称和非颜色选中提示。
- **单套实现。** 遵守[组件指南](../guides/frontend-components.md)、[单套 GUI](../../gui/docs/ui-development-standard.zh-CN.md#single-gui)、[唯一请求路径](../../gui/docs/ui-development-standard.zh-CN.md#single-request-path)、[共享入口](../../gui/docs/shared-ui-entry.zh-CN.md)和[现行导航决定](../reference/decisions.md#d-gui-scoped)。预览、正式 Web、原生壳只消费同一视图。不得复制原型 HTML、脚本、远端字体、镜像输入、模拟回复或权限。样例限契约引擎，真实入口走 daemon request，禁止测试另设业务应答或页面根据 driver 分叉。

## 防回归检查进哪个 CI 作业

核对本分支的 [gate.yml](../../.github/workflows/gate.yml) 和 [npm scripts](../../gui/package.json)。`gui-unit` 已依次执行 `ci`、`build`、`test:unit`（Vitest）、Chrome `test:long-text` 和 `test:popover`。最终 `gate` 汇总 `gui-unit` 等四个作业。当前工作流未直接运行 `check_gui_*`，也不会自动执行任意新建的浏览器文件。下表是**实施批次必须接入的检查**，本设计 PR 未改工作流。

| 作业与入口 | 断言和负对照 |
|---|---|
| `gui-unit` → `test:long-text`，扩展 [long-text-browser.mjs](../../gui/tests/long-text-browser.mjs) | 用上文 Contract Mock 群，1440×900 和 760×900，等待字体、两个标签、加号、消息及两个稳定帧。取群名钮、真实 `[role=tablist]`、`.chat-tabs`、消息列表的 `x + width/2`，最大差 ≤1。不得只测通栏父框。回复上移或让加号参与居中应失败，当前差 20 |
| `gui-unit` → 同一浏览器用例 | 初显、滚顶、中段、滚底均断言标签带与滚动裁切区相隔 ≥12。对消息行、回复与滚动区做矩形交集，非空交集不得侵入标签带，沿上缘用 `elementsFromPoint` 验证消息不可命中。滚顶和距底 40 的固定样例另验第一条可见普通消息**原始行框**顶边 ≥ 标签底边 + 12，最后一条在跟随时不被输入器遮住。当前桌面 y=62 会失败。禁止过滤掉部分可见的首行来通过 |
| `gui-unit` → `test:unit` + `test:long-text` | T09/T10 变量测试校验两主题，浏览器对实际通知、提及、选中及悬停背景逐层合成再算亮度。普通文字 ≥4.5∶1，大字和必要控件边界、焦点 ≥3∶1。以现有 3.91∶1 徽标作反例。实测回复、菜单、加号、关闭、发送的可点击框，检查中心与边缘命中、遮盖及相邻目标。基准 24×24，例外逐项证明，触控主操作目标 44×44 |
| `gui-unit` → `test:popover`，扩展 [shell-popover-browser.mjs](../../gui/tests/shell-popover-browser.mjs) | 用 Tab、Shift+Tab、方向键、Enter、Esc 走标题、标签、菜单、输入区和弹窗。验证活动节点、`:focus-visible` 本身或组合容器有可见指示、焦点环未裁切、关闭恢复、退出层不可点。去掉焦点样式须失败。#1265 接入导览时补 Tab 循环、跳过、目标失效、退出回焦和刷新不重放 |
| `gui-unit` → `test:unit` + 两项浏览器脚本 | 单测预设映射、重开取消、实时新增与历史去重。浏览器两种偏好及运行时切换，按目标节点记录 CSS 事件、`getAnimations()` 与逐帧透明度、变换。普通模式确有中间帧，减弱时无非必要中间帧且焦点、选中、加载文字存在。保留正对照，避免监听失效也通过 |
| `gui-unit` → 第 1 批在 `npm ci` 后显式新增 `node scripts/ci/check_gui_motion.mjs` 及其自测 | 解析 `gui/src` CSS、TS/TSX 与 `tw:` 工具类，覆盖简写、多值、延迟、时长、缓动、内联样式、动态导入和别名。只准 `components/motion/` 引入 Motion 或创建动效，只准模块和指定 token 文件定义时序。外部禁止硬编码 `0.4s ease`、`1500ms`、`duration-500`、曲线或裸 `transition` 配置。普通业务超时与静态 `none` 应通过 |

第一批已把全部 12 处存量时序迁入变量，扫描当前源码时不允许任何例外，无需清单或基线提交。以下为设计时针对未迁完存量的备用方案。

动效扫描从模块落地当批阻断新增违规。按文件、选择器或符号、属性、规范化值和出现次数登记旧项，包含聊天定位、动态高亮与头像循环。以 PR base 完整 SHA 读取只减不增的基线，`gui-unit` 同步配置取回基线提交，push 与首次引入按可信前序提交比对。首份清单由旧树生成，禁止新增或放宽例外，缺基线或解析失败须报错。自测覆盖同 PR 增项、改值、复制到别处、删除和绕过，迁移后剪除至零。

**人工复核清单**

- [ ] 中英文混排、字号层级、行长、长群名换行和加号的视觉平衡，检查 200% 缩放与系统字体放大。
- [ ] 检查触摸误点、键盘与输入法、虚拟键盘、安全区、常驻滚动条、读屏顺序与错误播报，逐项确认目标尺寸例外。
- [ ] 检查真实权限、长消息、快速重开、断线恢复和历史回填时的动效意图、阅读位置与眩晕感，确认无闪烁和虚假完成提示。
- [ ] 在浅色、深色、高对比与原生 WebView 中检查半透明叠色、焦点可见性、导览遮挡与无法测量的背景。抽样通过不能代替完整无障碍验收。

## 合入设计后如何分批验证

每批先以当前稳定样例录制基线，在旧实现上确认新增的目标断言先失败，验收差异后再更新对应局部截图。每批重跑 `npm --prefix gui run test:long-text`、`npm --prefix gui run test:popover` 和 `npm --prefix gui run check:module-boundaries`。下表文件相对 `gui/src/`，P 项的具体路径见上表。

| 顺序 | 文件与组件 | 预期效果及新增截图断言 | 主要风险与回退 |
|---|---|---|---|
| 1 · T01–10 与动效 | `components/motion/{index.ts,impl/}`、`styles/themes/mobe-v5.css`、`styles/{tokens,app,primitives}.css`，接入 `gui-unit` 动效扫描，同步 `gui/tests/{theme-contract,token-contract,popover-tokens,responsive-contract}.test.ts` | 引入阅读与控件变量，核对亮暗主题、三档时长和减弱模式，记录 gzip 基线。第 2 批接入列表与浮层时同批验证入场曲线、即时关闭和体积预算 | 全局字号、危险色和阴影会波及所有页。保留旧刻度，按语义别名逐项回退；动效可单独撤掉，不影响最终状态 |
| 2 · C01–09、C15 | `components/primitives/{Button,Controls,Field,Icon,Menu,Dialog,States}.tsx`、`styles/{primitives,shadcn}.css`、`components/shell/{frames.tsx,shell.css}` | 对照新建、切换组织、加入和搜索空态。捕获默认、悬停、键盘焦点、禁用与校验，断言按钮、字段基线对齐，浮层不越界，Esc 恢复原焦点 | 通用行改动会影响目录，弹窗可能裁切长标识。限制变体范围，单独恢复容器尺寸 |
| 3 · C10–14、C16–17 | `features/chat/impl/` 的 `ChatView.tsx`、`chat.css`、`message/`、`composer/{Composer,MentionPopover}.tsx`、`panel/GroupPanel.tsx` | 用首图同数据复核最近行、24 行高和 56/40 输入器，补私聊、引用、二十行草稿、提及、群详情双宽截图；比较最后消息与输入栏矩形 | 换行、滚动锚点、中文输入法、方向键与焦点丢失。先恢复文本域最小高度和底部避让，保持控制器不动 |
| 4 · P01–08 | `app/shell/{Sidebar.tsx,shell.css}`、`app/first-use/` 和 P01–08 对应视图 | 对齐入口、名册与群表单。补零组织、多组织、长名称、不同角色、审批未知、空与满选择、查无结果截图 | 误删权限入口或改变断点。核对新建仅两项、名册齿轮、服务入口、对象标签和底部操作；逐页撤回布局 |
| 5 · P09–12 | 设置、设备工具、Agent 表单和动态的上述局部样式与视图 | 对齐设置组头和工具行，核对安装指引展开、长职责、外观单选、筛选空与有内容；原型未覆盖的设备、通知和服务页也比较前后 | 局部选择器覆盖、过长表单、状态混淆。按模块恢复局部规则，不能靠隐藏状态通过截图 |

新增浏览器断言建议放在 `gui/tests/`，复用现有 host 和验收夹具。固定浏览器、字体、语言、DPR、样例和视口，等字体及目标节点稳定后截图。只遮动态时间和私密值，不遮控件与状态。分别保存当前产品和批准后目标的组件裁图，检查容器边界、正文换行和命中矩形，保留差分图供人工复核。**不要把原型截图作产品像素金图。** 每次既测 1440、760，又在 821/820 和 390/375 检查切换、横向溢出、缩放、长标识与减少动态效果偏好。浅色、深色、跟随系统分别验收。

按[交接模板](../../gui/docs/ui-change-handoff-template.zh-CN.md)记录每批共享路径、预览与正式入口同态样例，补 `npm --prefix gui run verify:dev-browser-parity`，最后以隔离 daemon 复测主链。若产品状态缺少可用契约样例，标记 UNKNOWN，交回对应功能线。

## 本次基线验证

| 结论 | 范围与边界 |
|---|---|
| PASS · 截图 | 离线原型 54 个取景状态 × 2，Contract Mock 主集 50 × 2，另补 8 × 2 个同类状态和 5 × 2 个校验、搜索与预演画面，隔离 daemon 16 × 2。共 67 组、134 张并排图，其中 51 组原型对 Mock、15 组原型对 daemon、1 组同数据预演。原集公开 11 张，另加 C17 预演 1 张，共 12 张。取景状态、并排组合与操作场景分别计数 |
| PASS · 核查 | 原型与 Mock 主集逐张核验尺寸、样式记录、页面异常和横向溢出。原型外部字体被拦；Mock 的两个错误样例产生预期控制台错误，其余 48 个状态未记录控制台错误。自动安装进度、保存并启动确认、授权横幅、群资料库和语言时区只有原型单图 |
| PASS · 现行 GUI | 构建、模块边界、主题和变量契约 16/16、长文本 5/5（1440、760、390、375 各 27 个视图）、浮层 5/5、双入口浏览器检查 17/17。仓库结构、模块边界和 `ci-scope`、`ci-plan` 172/172 通过。以上仅验证当前基线 |
| PASS · 补测 | 当前构建、主题与动效等 38/38、长文本和浮层各 5/5、策略 172/172。C17 预演 5 宽 × 4 种位置，三种动效适配器两种偏好均验证进出过程。均为隔离实验，未改产品或 CI |
| FAIL · 导览探针 | 两种偏好下 Esc 退出后未自动回到触发钮。显式恢复可行，接入 #1265 前必须验证实际页面 |
| BLOCKED / UNKNOWN | 隔离环境未认证 Agent 发信被拒，真实回复 BLOCKED。真实登录、安装、外部授权、跨成员加入和审批、故障注入、原生壳、深色与辅助技术完整验收 UNKNOWN。尚未实施的样式和截图断言不计为通过 |

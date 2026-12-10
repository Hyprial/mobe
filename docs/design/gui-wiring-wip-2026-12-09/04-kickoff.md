# GUI 线执行蓝本 · 2026-12-10 接手版

由 codex-mobe-gui 接手，项目 owner 为 jjkysy。#436 定义上线验收，#272 定义共享 GUI 原型，#536 维护本线范围、任务顺序及验收口径。Kanban 项目 `gui-wiring` 记录每个任务的执行状态和实际 PR。上一版的进度、评审约定与历史 SHA 可在提交 `b5aa234ee56a9a3f7574c3a541bf0d68cfa4bc40` 的同名文档查阅。

## 接手基线

GitHub dev `f39d93df94f34ffb8961384db177a9573a8c3206` 已含 #569 新 GUI、#591 组织申请、#589 和 #590 的方法退役。契约为 208 个方法，148 个 HTTP，60 个 IPC-only；其中 33 个只声明了能力。#436 的 GUI 发布条件是从安装的候选 wheel 登录、加入组织、配置并启动 Agent、完成会话。

| 已有证据 | 覆盖边界 |
|---|---|
| dev@f39d93df9，本机 macOS ARM，Node 26，源码构建通过；GUI unit 共 233 个文件，3041 passed、13 skipped、0 failed | GUI07 仍需 Linux / Node 24 和 CI 必经 job |
| 同一 dev 的隔离真实 daemon + Chrome：1:1 发消息、接收测试对端经 IPC 回的消息并核对历史 ID；新增本地用户后 GUI 和 IPC 均读回。2 PASS、0 skip | GUI 注册本地联系人、测试对端回复分别有证据；组织身份、真实模型回复另验 |
| 同一 dev 的通讯录可见，真实 daemon 桌面侧栏动态、通知按钮均为 0，页面异常 0 | ACC-6 的两处入口抽验；其余操作仍待验 |
| #569 内部 wheel 五页冒烟；#588 自建 Linux wheel 已登录首页、9 个 daemon 请求及关闭生命周期通过 | 目标候选 wheel 的真实登录到首聊仍待签收 |
| #591 双 daemon 的组织申请双入口；#597 staging 两台 daemon 的身份绑定/撤销 | 跨机网络、生产配置、安装态真实 GUI 登录的结论各自留证 |

## 12 月 10 日 23:42 安装态实测（北京时间）

macOS ARM 使用从 dev `c0a85c6bfa8028027a1201e64152d2bc9e952bdc` 构建的 wheel，SHA-256 为 `0fa97e4ec61bb5af8ecd7bcafabf5a8b897b0b73422ff49ac22b44b53fd6e1c1`。两个独立 home 均由已安装的 `mobe gui` 启动，driver 为 `daemon`。实测后核对 dev `4c10df02a86e35e8aa9f1a5c115bb9c7d2b7a518`，两提交之间仅有 CHANGELOG.md 差异。

| 检查项 | 观察结果 |
|---|---|
| GUI10 本地 dev 包登录 | PASS。邀请者首次授权返回 HTTP 200，原窗口刷新账号后进入聊天页，重载后账号一致。加入者也在独立 home 完成批准、绑定和相同的原窗口检查。两端绑定到同一 staging issuer，userId 不同。 |
| GitHub 登录后的页面跳转 | GitHub 三次回到 staging 回调，随后停在带设备返回地址的登录页，无 OAuth 错误参数。重新打开原设备页后，已登录的账号可以批准。认证线确认社交登录设置了指向登录页自身的回跳地址，修复交由认证线 PR #30。本轮修复尚未部署。 |
| 旧加入者设备请求 | 设备网页批准返回 HTTP 200，本机回执 `unknown/stopped`，无账号绑定；本机停止原因待查。同一浏览器保留 staging 登录状态，用新的独立 home 请求并完成批准和绑定。 |
| GUI11 本地 dev 包入组 | PASS。隔离模式先建本地组织，邀请返回 `MEMBERSHIP_NOT_INITIALIZED`，页面提示组织网络尚未就绪。保留同一组织和两个已登录 home，按 E2E-025 切到专有回环中继，两个进程分别验证端点、真实 sidecar 与已登录账号。原组织初始化网络、生成邀请和接受邀请均为 HTTP 200。两端重载成员页后看到同一组织和两人；各自通过独立 IPC 的 `org.list` 与 `orgfs.members` 再次精确读回。 |
| 正式候选包 | nightly `01f81b0ec` 自身已测到登录入口。完整首次登录、双账号入组仍待该包实测。GUI10 的 Draft 为 #601；GUI11–13 继续按下表的候选包前置推进。 |

## 原任务的处置

| 旧卡或工作项 | 状态与去向 |
|---|---|
| GUI00 | #536 蓝本与队列规则，常驻记录。卡号与实施顺序分开。 |
| INT-1–5；原型 P1–P5 | 重构线已完成集成，#532、#541、#557–#565 等随 #569 入 dev；以新 dev 与候选 wheel 验收。其他原型差距由设计/重构线按 #272 分配，阻塞首聊的差距归对应步骤。 |
| GUI01a、GUI01b / TST-1、契约漂移 | #539、#579 已合。CON-4 生成物同步继续随各次契约变更验收。 |
| GUI02 / TST-2、CON-3 | #542 stable UID 的 1:1 验收已合；轮子中的真实回复与历史读回归 GUI13。 |
| GUI03 / TST-4 | #585 以 intg 为 base，随 #569 进 dev。桌面/窄屏的 feed 和通知证据使用 Contract Mock。 |
| GUI04a、04b / WIR-3、WIR-8 | #580 已交付矩阵。04b 原因“dev 无页面”已失效；旧卡归档，未验的负向行为转 GUI14、GUI15。 |
| GUI05 / TST-6 | #552 冒烟支持、#588 已登录落点校验均已合。工程任务完成；候选 wheel 的验收转 GUI10–13。 |
| GUI06a、06b / WIR-4 | #554 审计已合。外线 t2k2 在 #589 完成 D1–D3 共 10 项，#590 完成第二批 5 项（含 agent.provider.logout）。D5 有消费者，D6 为 60 个 IPC-only，按决定保留。 |
| GUI07 / TST-5 | 保留原卡，排第 7。owner 已决定 GUI unit 进 CI；当前 gate 的依赖为 static、pytest、actor-turn-audit。 |
| GUI08 / TST-3 | 当时退出本线并归档。org restore 仍按 orgfs 现行语义及组织线证据核对；从队列移除未产生新的通过结论。 |
| GUI09 / ACC 主流程 | 旧卡仅归档。按 #436 重新指定 GUI10–13 承接最终发布证据，由 GUI13 汇总签收，避免同一旅程重复开卡。 |
| WIR-1/2/5/6/7/9；CON-1/2 | 本地用户、模型绑定、对话、组织邀请与错误呈现的页面实现归重构线；已合 #556–#563、#591。实际授权、真实模型、组织成员关系及读回分别归 GUI10–13。新出现的产品缺陷交给对应实现线。 |
| ACC-1–5 | ACC-1 安装态登录与重登入 GUI10、13；ACC-2 组织入 GUI11；ACC-3 Agent 和 ACC-5 的 provider 前置入 GUI12；ACC-4 首聊入 GUI13。既有源码 ACC-2–5 分项实测仍有效于其原 SHA。真实 Lark、跨设备与原生壳保留原负责线及未测标记。 |
| ACC-6 | 33 项负向验收转 GUI14（动态与通知 13 项）和 GUI15（其余 20 项）。 |
| User Cell 与 BetterAuth | UC01–15 已收口；#354 跟踪 issuer 部署和批准，#597 有 staging 证据。GUI10 复用获准的测试身份；生产部署由身份/运维负责人执行。 |

## 下一批 dev PR

以下每行对应一张实施卡和一个可独立评审的 PR。顺序是取卡优先级，“前置”列列出实际依赖。发布冻结以 owner 安排为准。Kanban 的 dependencies 只记录卡间依赖，外部候选包、测试账号、设备及模型授权见前置列和卡 body。状态以每张卡实时记录为准。GUI10–13 使用同一候选包，记录平台、安装来源、wheel SHA-256、内置 sourceCommit 和 driver。候选包变更时重新核定适用证据。

| 顺序 / 卡 | 拟分支 | 交付范围 | 验收 | 前置 |
|---|---|---|---|---|
| 1 · GUI10 候选 wheel 安装与真实登录 | `test/gui-wheel-login` | 固定发布线给出的 wheel、SHA-256 与内置 sourceCommit；在空隔离 home 由已安装的 mobe gui 启动真实 daemon，用获准 staging 身份完成首次登录。 | 归档平台、包摘要、sourceCommit 与启动记录；浏览器登录到已认证界面并读到当前用户。候选包或测试身份缺席时记录 BLOCKED 和负责线。 | 发布线提供候选包；身份线提供测试身份 |
| 2 · GUI11 安装态双账号加入组织 | `test/gui-wheel-org-join` | 复用 GUI10 的安装态入口，隔离两个测试身份，从 GUI 创建组织、邀请或申请、加入并重开成员页。 | 发起端和加入端看到同一组织；刷新后成员身份一致。记录所用邀请或申请路径、网络形态与读回，不以本地通讯录计为入会。 | GUI10；第二个测试身份 |
| 3 · GUI12 安装态 Agent 配置与启动 | `test/gui-wheel-agent-start` | 在已登录的组织环境通过 GUI 创建 Agent、选择可用 provider/model、显式启动并刷新读回配置和运行状态。 | 保存和启动回执与读回一致；缺可用 Magpie/provider 授权时标 BLOCKED，记录负责线。此 PR 到 Agent 可对话为止。 | GUI11；可用模型授权 |
| 4 · GUI13 首条模型回复与重登读回 | `test/gui-wheel-first-conversation` | 串起 GUI10–12 的同一候选包和同一次安装，向已启动 Agent 发消息，收到真实模型回复，再登出并用原账号重登。 | 会话与消息 ID、历史读回、旧会话失效均有脱敏证据；给出登录→组织→Agent→首聊整条旅程的逐步结论。 | GUI12 |
| 5 · GUI14 ACC-6 动态与通知不可用验收 | `test/gui-unavailable-feed-notifications` | 修正 #580 中“dev 无页面”的旧理由，建立逐方法结果；覆盖 feed 和 notifications 两族，核对真实运行目录、入口可见性和请求。 | 覆盖 feed 10 项、notifications 3 项；不可用入口隐藏或明确提示，不能假成功。可用时以 Contract Mock 对照；其余 20 项明确待验。 | 真实 daemon 与共享 GUI；复用 #580 |
| 6 · GUI15 ACC-6 其余能力不可用验收 | `test/gui-unavailable-remaining` | 沿用 GUI14 的矩阵补足头像、资料、设备、重启、升级历史、Agent 资料库及会话搜索、已读、标题、recap。 | 对基线剩余 20 项逐项给出页面/关联动作、目录状态与结果；全表 33 项无遗漏。方法已实现时改验真实行为，数量变化列差异。 | GUI14 |
| 7 · GUI07 GUI unit 纳入必经 gate | `ci/gui-unit` | 在 Linux / Node 24 按锁安装、构建并运行 GUI unit，让 gate 汇总该 job。沿用既有测试范围和冻结规则。 | 同 SHA 的独审与 CI 通过；失败能阻断 gate，跳过项列数和原因。记录 PR 与 run。 | 原依赖 GUI01、GUI02 已完成；可独立验证，冻结期按 owner 发布安排 |

每个验收 PR 交付可复跑的步骤或对现有 runner 的增量，以及与该 PR 范围一致的脱敏证据。BLOCKED 写明缺少的条件、负责线和恢复方式。GUI13 对同一次安装的完整旅程给出结论。GUI14/15 按当前运行目录记录方法、共享页面、动作和结果；过滤或跳过的场景单列。GUI07 在冻结期外可独立验收，变更取卡次序须回填本表及看板。

## 执行与收口

1. 用本人的 agent 身份在 Kanban 取卡，从最新 dev 建短分支。最多三个在途 PR。
2. 推送后立即开 Draft，关联本卡的实际 PR。正文写 Submitted-by、动机、范围、验证、未测、Skill-Impact，涉及契约时写 Contract-Impact。
3. 立即交 cc-mobe-gui-review 按完整 head 独审；改 head 后重审。同一 SHA 的独审和 CI 均通过，留言“可以合并”，列 base、评审 SHA、CI、范围和缺口，再转 Ready。
4. Ready、留言及看板/WIP 回填完成后释放槽位。GitHub 的正式批准由有资格的账号给出，owner 合并。合并后补 merge SHA、测试证据和卡状态。
5. #536 持续更新这张表与验收结论。发布线据 GUI13 的证据决定候选包能否签收。此前对 #436 发布文档、产品实现和部署的分工继续适用。

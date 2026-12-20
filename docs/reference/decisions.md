# 决策索引

在这里查找现行决定和变更历史。修改决定时保留原行和锚点，标出继任决定，另加新行。在旧设计标题下写明失效范围，链接到对应行。局部变化只取代注明的条款。

日期记录决定生效或退役的时间。只有合入或发布日期时另作标注。UNKNOWN 表示原始记录无法确定日期。来源优先链接负责人裁定，缺少直接原文时链接可追溯的变更、迁移说明或契约。

仓库规则原行号对应 `238f2a39c6` 的 AGENTS.md。残留栏以 2026-12-16 对 `c45ef8ac2b` 的静态核查为起点，列出需要复查的入口及保留边界。决策状态不表示代码、发布或验收已经完成。

## 仓库工作规则

| 决策 | 日期 | 负责人裁定或依据 | 状态 | 影响范围 | 残留核查 |
|---|---|---|---|---|---|
| <a id="d-sub-issues"></a>设计与实现分开跟踪；全部子议题关闭才完成父议题，重开子议题时重开父议题 | 2026-12-19 | #1313、[子议题设计](../design/sub-issue-rollup-2026-12-19.md) | 生效中 | dev PR、议题自动化、看板汇总契约 | [交付声明与豁免](../../CONTRIBUTING.md#设计先行)；#1320 合入后创建的 PR 才强制新规则，旧 PR 违规只警告并保留原校验；同步端独立接入 |
| <a id="d-intg"></a>分层改动走 `intg/<line>`：层在本地门通过后直接合入，只在里程碑、依赖或发版切点开节点 PR 进 dev | 2026-12-09 | [intg-workflow 来源](../../.agents/skills/intg-workflow/SKILL.md#provenance)（负责人） | 生效中 | AGENTS.md「提交与 PR」、intg-workflow | 公开 CI 只对 base 为 dev/main 的 PR 触发 |
| <a id="d-dev-first"></a>完成的改动先进 dev，发布从 dev 历史选已测提交 | 2026-11-08 | [dev-first 规则](../guides/dev-source-branch-rule.md)（Allen） | 生效中 | .github/git-flow.json、CONTRIBUTING.md「分支模型」 | 取代 2026-10-31 的发布优先规则 |
| <a id="d-submitted-by"></a>PR 正文首行写 `Submitted-by: agent:<URI>` | 2026-10-09 | scripts/ci/pr-identity.json（hq） | 生效中 | contributing-rules、CONTRIBUTING.md「PR 正文怎么写」 | 截止时间前创建的 PR 只警告 |
| <a id="d-ready-merge"></a>进 dev 的 PR 在 gate 对最新 head 为 success 后，经 ready 评论由合并值守合入；节点 PR 同样处理；独立 verifier 账号协议删除 | 2026-12-20 | 协调者裁定（#1514） | 生效中 | CONTRIBUTING.md「提交与 Pull Request」、intg-workflow、mobe-workflow | 所有 gh 操作用同一账号；删除 mobe-e2e 的 verifier-protocol.md |
| <a id="d-local-tests"></a>本地跑焦点测试与静态门，全量 pytest 由 CI 分片执行 | 2026-12-20 | 负责人方向，协调者裁定（#1514） | 生效中 | AGENTS.md「测试纪律」、CONTRIBUTING.md「测试」 | core-boundary-burndown、ast-migration 中的本地全量说法由后续清理 PR 改为链接 |
| <a id="d-changelog-next"></a>面向用户的 PR 在 CHANGELOG `[Next]` 下加一行并带 PR 号；CI 只提醒 | 2026-12-20 | 负责人裁定（协调者转达，#1514、#1515） | 生效中 | CONTRIBUTING.md「提交与 Pull Request」、scripts/ci/check_pr_reminders.py | 0.5.6.3 之后的改动由 #1524 回填 |
| <a id="d-doc-status-line"></a>设计与调查文档标题下写状态行（已由 #NNNN 实现 / 部分实现 / 未实现），实现 PR 同步更新 | 2026-12-20 | 负责人裁定（协调者转达，#1514） | 生效中 | [docs/README.md](../README.md#status-line) | 存量文档在下次编辑时补；notes/evidence 不改 |
| <a id="d-skills-home"></a>操作员 CLI 用法只写在公开 skill `skills/mobe/`；`mobe-ops` 只写运维细节并链接 | 2026-12-20 | 协调者裁定（#1514） | 生效中 | skills/mobe、src/mobe/skills/mobe-ops | mobe-ops 中重复的操作员命令由后续清理 PR 改为链接；用户旅程 README 的 skill 同步句待旅程写法定稿后再改 |
| <a id="d-index"></a>设计或改变行为前先查本表，决策变动随同一 PR 登记 | 2026-12-16 | [仓库入口](../../AGENTS.md#决策)（负责人） | 生效中 | AGENTS.md、CLAUDE.md | 后者只导入前者 |
| <a id="d-ci-rewire"></a>contract-impact 与 GUI 请求路径、mock 来源检查接回 CI 并阻断（后两者以 PR base 为基线只减不增）；Skill-Impact、inline 注释、CHANGELOG [Next] 只做 CI 提醒（退出 0 加 `::warning`） | 2026-12-20 | 负责人裁定（协调者转达，#1516） | 生效中 | .github/workflows/contributing-rules.yml、gate.yml；scripts/verify/check_contract_impact.py、scripts/ci/check_gui_request_paths.mjs、check_gui_mock_source.mjs、check_inline_comments.py、check_pr_reminders.py | 2026-11-26 删除 gate-python.yml、gate-gui.yml 后这些检查不在 CI 中运行；各文档对检查位置的描述由 #1514 统一 |
| <a id="d-workflow-merge"></a>只有签名、凭据和发布相关的 workflow 改动需负责人合入；其他 workflow 改动走普通 ready 流程 | 2026-12-20 | 负责人裁定（协调者转达，#1516） | 生效中 | .github/workflows/ | 取代 mobe-workflow 技能与 ROADMAP 中「workflow 改动一律由 Allen 合入」的说法，由 #1514 改写 |
| <a id="d-comments"></a>代码注释限文件头，保留文档字符串与工具指令 | 2026-10-17 | [负责人裁定 L210](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L210) | 生效中 | scripts/ci/check_inline_comments.py | 增量检查，不要求改写旧记录 |
| <a id="d-architecture"></a>手写差异超预算时按 PR 的 Architecture 节审查 | 2026-12-08 | [负责人裁定 L138](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L138) | 生效中 | scripts/ci/architecture_review.py | 不因预算强制拆 PR |
| <a id="d-waits"></a>actor turn 等待账本只减，新增例外由负责人确认 | 2026-12-07 | [负责人裁定 L157](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L157) | 生效中 | scripts/ci/actor-turn-waits-baseline.json | 门禁代码与账本沿用该门最初针对的问题编号 KP-213，known-problems 中没有这一条，规则以本行为准；保留合并前确认 |
| <a id="d-auth-backend"></a>登录服务端改动归独立 BetterAuth 仓库 | 2026-12-14 | [负责人裁定 L234](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L234) | 生效中 | 跨仓契约、客户端 | 本仓不复制服务端实现 |
| <a id="d-e2e-policy"></a>PR 正文的 E2E 影响逐项声明 | 2026-11-10 | [迁移与操作](../guides/e2e-impact.md) | 已退役 | PR 模板、周期任务 | 保留周期结构校验，核对技能中旧要求 |
| <a id="d-e2e-glibc"></a>仅本地 Linux 场景可显式选择按实测 glibc 下限标记临时 wheel | 2026-12-16 | [协调者裁定与实测](../notes/kp-428-local-wheel-2026-12-16/README.md) | 生效中 | KP-428 的共享构建函数 | 默认、CI 与发布仍严格校验 manylinux_2_17，临时包不得发布 |
| <a id="d-batch-claim-ci"></a>登记观察排队批次的单次派发计数失败 | 2026-12-16 | [协调者裁定与作业证据](known-problems.md#kp-466-排队批次的首次派发计数在-ci-中为-0) | 生效中 | KP-466，批次占用测试 | 原因 UNKNOWN，保留原断言与超时，继续收集证据 |

## 发送、会话与身份

| 决策 | 日期 | 负责人裁定或依据 | 状态 | 影响范围 | 残留核查 |
|---|---|---|---|---|---|
| <a id="d-chat-tab-draft"></a>已确认的会话只在同一标签页刷新后恢复未发文字和小结标签，关闭、退出、换号或失权后不再恢复 | 2026-12-18 | [草稿恢复设计](../design/chat-tab-draft-reload-2026-12-18.md)（#1246） | 生效中 | GUI 单聊、群聊输入框 | 不恢复附件，不重放发送请求，不跨设备同步 |
| <a id="d-send-link"></a>发送许可、首发 hold 与窗口指标 | 2026-11-19 | [迁移与操作](../guides/send-link-and-thread-removal.md) | 已退役 | inbox、top、E2E | 已由 #994 清理单机前置与计数，另查 hosted |
| <a id="d-link-api"></a>agent link、link.* 请求及事件 | 2026-11-22 | [变更记录 L180](../../CHANGELOG.md#L180) | 已退役 | CLI、请求目录、hooks | 不移除网络层 link |
| <a id="d-thread"></a>thread 作为独立会话层与公开查询入口 | 2026-11-17 | [术语表 L127](../../GLOSSARY.md#L127) | 被 [消息归属与记录统一称 conversation](#d-conversation) 取代 | message thread、threads.* | 保留持久化归属戳和外部协议标识 |
| <a id="d-conversation"></a>消息归属与记录统一称 conversation | 2026-11-17 | [设计记录](../design/conversation-implementation-plan-2026-11-17.md) | 生效中 | conversations、术语表 | 检查旧分层图和导航 |
| <a id="d-host-invite"></a>跨用户的 agent host-invite 创建与写入 | 2026-11-21 | [变更记录 L879](../../CHANGELOG.md#L879) | 已退役 | agent 注册、CLI、契约 | 检查枚举、约束和旧行读取 |
| <a id="d-host-read"></a>host-invite 旧行读取例外 | 2026-12-16 复核 | [变更记录 L886](../../CHANGELOG.md#L886) | 被 [删除旧功能时不增加迁移和兼容逻辑](#d-no-compat) 取代 | registry、hosted 测试 | 旧发布记录保留。#1017 拒绝带标记的身份，历史记录不转成本机身份 |
| <a id="d-hosted-results"></a>Agent、targets 与进程结果中的 `hosted` 和 `hostedBy` | 2026-12-16 | [收件与目录契约](../../contract/daemon-request/README.md#agent-directory-and-home-census) | 已退役 | 注册表投影、请求目录、GUI 客户端 | 同一用户迁移无需代持。旧行继续隔离，GUI 的 dataMode 不变 |
| <a id="d-guest-policy"></a>代持访客专用策略和 grant 模拟的 `--hosted` | 2026-12-16 | [CLI 契约](../../contract/cli/README.md) | 已退役 | grant、可见性、发送和组织读取 | 保留普通授权模拟、跨用户限制和会话校验 |
| <a id="d-org-context-error"></a>访客拒绝码 `ORG_CONTEXT_NOT_AUTHORIZED` | 2026-12-16 | [读取契约](../../contract/daemon-request/README.md#organization-content-reads) | 已退役 | IPC 冻结词表、HTTP 映射和 OrgFS 方法 | 唯一发出点随访客策略移除。三个读取方法和导出保留会话错误 |
| <a id="d-no-compat"></a>删除旧功能时不增加迁移和兼容逻辑 | 2026-11-21 | [迁移与操作](../guides/migration-interactive-sessions-retired.md) | 生效中 | 删除 PR、迁移说明 | 12-16 复核适用于旧邀请行，不自动改写用户库 |
| <a id="d-move"></a>旧 agent move、transfer 与容器迁移 | 2026-11-12 | [设计记录](../design/agent-teleport-handoff.md) | 被 [同一用户在不同 host 之间迁移，目标端保持停止状态](#d-teleport) 取代 | 迁移命令、worker | 旧设计失效，注册表清理独立核对 |
| <a id="d-teleport"></a>同一用户在不同 host 之间迁移，目标端保持停止状态 | 2026-12-07 | [现行契约](../../contract/agent-teleport/README.md) | 生效中 | teleport、启动绑定 | D5，移除随迁凭据及接收公钥 |
| <a id="d-squire"></a>Squire 专用 setup 与启动提醒 | 2026-11-21 | [迁移与操作](../guides/migration-remove-squire.md) | 已退役 | CLI、首启、验收清单 | 保留作为普通 agent 的模板 |
| <a id="d-squire-dm"></a>经 Squire 私信 owner 的专用路径 | 2026-11-23 | [变更记录 L184](../../CHANGELOG.md#L184) | 已退役 | 投递与唤醒 | 旧说明和预检术语待清 |
| <a id="d-proxy"></a>user-proxy 进程、转发帧和 setup | 2026-11-24 | [变更记录 L352](../../CHANGELOG.md#L352) | 已退役 | harness、CLI、desired state | I7b，保留 KP-132 旧版本清理说明 |
| <a id="d-user-agent"></a>本机用户 Agent 收件和兜底推送 | 2026-12-08 合入 | [现行契约](../../contract/daemon-request/README.md) | 被 [本机收件使用已绑定的 `user:u.<sub>`](#d-uid) 取代 | 用户目录、消息收件和 IM 教程 | 旧记录可查，不据此选择收件路由 |
| <a id="d-display"></a>按显示名构造收件人 | 2026-12-08 合入 | [现行契约](../../contract/identity/user-cell.md) | 被 [本机收件使用已绑定的 `user:u.<sub>`](#d-uid) 取代 | message.send、routine、PAC | 查操作指南和技能，保留历史发送身份 |
| <a id="d-uid"></a>本机收件使用已绑定的 `user:u.<sub>` | 2026-12-08 合入 | [现行契约](../../contract/identity/user-cell.md) | 生效中 | User Cell、本机 inbox | 队列受理、外部推送和已读取分别核实 |
| <a id="d-recap-blocks"></a>小结是对话中的 `recap` 块：作者（含以触发回合身份更新的 Agent）是唯一能改正文和标签的人，每个 Agent 在每个对话复用一块；发布白名单由对话 owner 维护，Agent 只能发布自己的小结；动态是已发布小结块的实时视图，只对源对话的读者可见，编辑原块同步更新，可下架 | 2026-12-13 | [对话中的小结块与动态视图](../design/conversation-recap-blocks-2026-12-13.md) · #746 | 生效中，`feed.blocks.*` 已实现 | 对话、动态、GUI、[群聊与动态旅程](../design/user-journey/group-feed/blueprint.md) | 群聊与动态旧清单（2026-12-07/08）中成员点「总结新消息」、改他人小结、旧卡置灰续写和全组织可见与本设计冲突，待负责人与瑞华核对，见旅程缺口 GF-G1–G6 |
| <a id="d-feed-device-recovery"></a>同一账号在获准设备上自动找回当前有权读取的已发布单聊与群聊小结 | 2026-12-18 | [动态跨设备读取](../design/feed-device-recovery-2026-12-18.md) · #1141 | 已定方向，待实现 | 补充动态视图和[本人设备历史](#d-agent-user-delivery) | 不自动授予组织准入，不复制整段对话。区分正在同步、部分可用和已确认的空列表。 |
| <a id="d-agent-user-delivery"></a>同组织 Agent 主动私信走站内收件，本人原件回信和获准设备的历史同步分别核验 | 2026-12-18 | [设计与验收](../design/agent-user-delivery-2026-12-18.md) · #1254 | 已定方向，待实现 | 补充[本机收件](#d-uid)和 User Cell 设计第 5 节 | 保留原作者、组织席位和设备权限。外部推送回执不能结清站内消息，组织准入不授予私人空间读权。 |
| <a id="d-pin-dm"></a>由固定机器人决定用户私信路径 | 2026-10-27 | [设计记录](../design/design-agent-bot-dm-2026-10-08.md) | 已退役 | 外部副本投递 | 核对实际回执，不推断固定路径 |
| <a id="d-adapter-twin"></a>adapter.route-config.* 孪生请求 | 2026-11-23 | [迁移与操作](../guides/migration-adapter-route-config-retired.md) | 已退役 | adapter route | adapter.routes.* 有效，保留拒绝测试 |
| <a id="d-route"></a>route: 地址和 channel_route 目标 | 2026-11-24 | [迁移与操作](../guides/migration-route-uri-retired.md) | 已退役 | 端点分类、消息发送 | 保留 adapter 命名路由 |
| <a id="d-channel"></a>channel 授权能力与 CHANNEL_NOT_AUTHORIZED | 2026-11-24 | [迁移与操作](../guides/migration-channel-capability-retired.md) | 已退役 | 授权词表、请求错误 | 不影响 send-to 与协议频道 |
| <a id="d-irc"></a>IRC channel join、part、list 与空 IPC | 2026-08-28 发布 | [变更记录 L1164](../../CHANGELOG.md#L1164) | 已退役 | CLI、IPC | 保留旧入口拒绝测试 |
| <a id="d-mirror"></a>room mirror 原型和未接线的 Squire 原型 | 2026-08-28 发布 | [变更记录 L1166](../../CHANGELOG.md#L1166) | 已退役 | 协议与 CLI | 普通模板不受影响 |
| <a id="d-pin"></a>adapter.pin、pins、unpin 和独立 pin 表 | 2026-11-23 | [现行契约](../../contract/adapter-pins/README.md) | 已退役 | 平台接入、绑定预览 | 按 cell 成员核对，清掉旧术语 |
| <a id="d-channel-pins"></a>desired state 的 channel_pins | UNKNOWN | [变更记录 L187](../../CHANGELOG.md#L187) | 已退役 | 状态文档 | 旧键不读写，保留负测 |
| <a id="d-authority-set"></a>独立 AuthoritySet 存储、应用循环和审计 | UNKNOWN | [变更记录 L225](../../CHANGELOG.md#L225) | 已退役 | 成员策略、cell 观测 | 底层策略值对象保留 |
| <a id="d-receivers"></a>org.receivers.* 和 receivers.json | 2026-11-24 | [变更记录 L185](../../CHANGELOG.md#L185) | 已退役 | 组织目录、公开方法 | 契约已标明删除 |
| <a id="d-profile"></a>state/users.json 与专用 owner 档案 | 2026-11-24 | [参考记录](p4-squire.md) | 已退役 | 旧档案、channel: 端点 | 移除术语表里的临时读取说明 |
| <a id="d-identity"></a>平台身份绑定解析和覆盖写入 | 2026-11-21 合入 | [设计记录](../design/user-im-binding-removal-tier2-2026-11-18.md) | 已退役 | identity.resolve、GUI 身份表 | R3，旧技能仍指向查询入口 |
| <a id="d-lark-proof"></a>登录和加入组织依赖 Lark 绑定证明 | 2026-11-18 | [设计记录](../design/login-without-adapter-binding-2026-11-18.md) | 已退役 | 登录进度、平台授权 | 保留独立平台接入 |

## 生命周期、登录和模型

| 决策 | 日期 | 负责人裁定或依据 | 状态 | 影响范围 | 残留核查 |
|---|---|---|---|---|---|
| <a id="d-device-tools"></a>当前设备的第三方依赖按需检测和安装 | 2026-12-17 | Issue #912、[双人演示交接](../design/user-journey/dual-demo-522/README.md)（#1177）、[四个本机操作员方法与安装契约](../../contract/identity/device-tools.md) | 生效中 | 登录与协作不依赖个人 AI。仅本机操作员可发起检测、批准安装、查询和取消。每个 daemon 同时一个任务，安装与服务、授权和模型绑定分开核对 | 逐项确认 Magpie 固定资产、适用条款和平台。回执失效后复检，禁止自动重发。未确认的资产仅提供手动指引 |
| <a id="d-org-authority-recovery"></a>多授权方的凭据刷新与复归设备成员补齐 | 2026-12-18 | [恢复设计](../design/org-authority-refresh-and-rejoin.md)（#1224） | 提交评审，合入后约束实现 | 由凭据层完成已开始的刷新。复归授权方从已信任的授权方补齐传输记录，再应用组织文档中的授权列表 | #1221、#1222。核对刷新中断、三端传输就绪与托管冷启动 |
| <a id="d-daemon"></a>daemon 作为唯一常驻后端，GUI 先确保 daemon | 2026-11-15 | [负责人裁定 L58](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L58) | 生效中 | bootstrap、GUI launcher | 关闭界面不停止 daemon |
| <a id="d-login"></a>init 不登录，登录统一由 daemon 托管 | 2026-11-18 | [负责人裁定 L58](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L58) | 生效中 | init、login、auth.relogin | 检查历史 CLI 和 HTTP 登录说明 |
| <a id="d-no-daemon"></a>login --no-daemon 和进程内登录 | 2026-11-18 | [变更记录 L358](../../CHANGELOG.md#L358) | 被 [init 不登录，登录统一由 daemon 托管](#d-login) 取代 | 登录选项 | 保留 Codex 和构建工具同名选项 |
| <a id="d-switch"></a>login --switch-account 与 owner 自动改写 | 2026-11-23 | [参考记录](known-problems.md) | 被 [一个 home 永久绑定单一账号，换账号换 home](#d-one-home) 取代 | CLI、owner_migration | KP-112，检查旧稿的跨账号流程 |
| <a id="d-switch-rehearsal"></a>登录 switch 预演与 --dry-run | 2026-11-23 | [变更记录 L355](../../CHANGELOG.md#L355) | 已退役 | scripts/archived、隔离指南 | 仅作归档，不执行旧态演练 |
| <a id="d-one-home"></a>一个 home 永久绑定单一账号，换账号换 home | 2026-11-23 | [迁移与操作](../guides/migration-account-binding.md) | 生效中 | settings.homeAccount、登录 | 保留冲突拒绝测试 |
| <a id="d-oidc"></a>Casdoor 旧 home 登录与复用 | 2026-12-05 合入 | [迁移与操作](../guides/migration-casdoor-to-oidc.md) | 已退役 | 登录、旧 home | 切换到 OIDC，保留明确拒绝 |
| <a id="d-interactive"></a>交互会话自登记、旧启动方法与会话 effect 表 | 2026-12-09 | [迁移与操作](../guides/migration-interactive-sessions-retired.md) | 被 [交互成员由 daemon 创建和监督，载体经成员 relay 上报](#d-member) 取代 | session.*、交互场景 | 四个跑者仍读恒空数组，升级老端断言保留 |
| <a id="d-member"></a>交互成员由 daemon 创建和监督，载体经成员 relay 上报 | 2026-12-09 | [现行契约](../../contract/daemon-lifecycle/interactive-turn-refresh.md) | 生效中 | 成员启动、turn 回执 | S10 终端驱动迁移另验，KP-307 不恢复旧数组 |
| <a id="d-pty"></a>旧 PTY 连接器与 ConPTY 传输 | UNKNOWN | [变更记录 L394](../../CHANGELOG.md#L394) | 已退役 | HarnessLauncher | 保留现有成员终端与真实终端测试 |
| <a id="d-frozen-name"></a>已销毁 agent 的名字冻结账本 | 2026-11-19 | [变更记录 L356](../../CHANGELOG.md#L356) | 已退役 | 注册表、命名 | 名字可复用，身份不可继承 |
| <a id="d-gateway"></a>旧会员模型网关 | 2026-12-05 | [设计记录](../design/design-model-router-integration-2026-10-09.md) | 已退役 | 旧网关服务 | 本机 Magpie 和服务暴露类别仍有效 |
| <a id="d-provider-cli"></a>mobe user provider 命令组 | 2026-12-08 合入 | [迁移与操作](../guides/migration-provider-magpie.md) | 已退役 | CLI | 使用顶层 mobe provider，保留 user.provider.* 请求 |
| <a id="d-worker-proxy"></a>workerProxy 上游代理设置 | 2026-11-27 | [设计记录](../design/provider-magpie-2026-11-27.md) | 已退役 | 设置和启动环境 | 不移除本机 daemon 代理 |
| <a id="d-provider-key"></a>旧 provider-key 写入、授权、撤销、状态与登出 | 2026-12-11 发布 | [变更记录 L73](../../CHANGELOG.md#L73) | 已退役 | provider_key_management、请求目录 | 核对独立测试契约，保留有效登录 |
| <a id="d-provider-test"></a>旧 provider-configure、provider-test 与原生授权清单 | 2026-12-10 | [变更记录 L109](../../CHANGELOG.md#L109) | 已退役 | 模型服务配置与凭据测试 | 旧路由读取须单独判断 |
| <a id="d-message-history"></a>message.history 请求 | 2026-12-10 | [变更记录 L109](../../CHANGELOG.md#L109) | 已退役 | 聊天读取 | 改用 conversations.history，CLI 同名命令另核 |
| <a id="d-org-execute"></a>org.execute 请求别名 | 2026-12-10 | [变更记录 L109](../../CHANGELOG.md#L109) | 已退役 | org.join | 同名日志不代表请求仍可用 |
| <a id="d-first-run"></a>onboarding.firstRun.* 五个向导请求 | 2026-12-10 | [变更记录 L109](../../CHANGELOG.md#L109) | 已退役 | 首次设置 | 保留设备初始化与状态字段 |
| <a id="d-routine"></a>创建普通 agent 时自动登记默认 routine | 2026-12-04 合入 | [设计记录](../design/routine-detach/implementation-tracker.md) | 已退役 | 创建、home、调度 | 显式模板、用户改写项和已接纳操作仍有用 |
| <a id="d-pac-model"></a>普通 workflow 和 routine 编译时拦截不兼容模型 | 2026-12-05 合入 | [现行契约](../../contract/cli/README.md) | 已退役 | PAC 编译和启动 | 保留形状校验、扩展准入和 tier 上限 |
| <a id="d-pac-owner"></a>以短名指派 PAC owner | 2026-09-14 | [设计记录](../design/design-pac-owner-full-uri.md) | 已退役 | PAC 编排 | 使用完整 URI |
| <a id="d-pac"></a>声明式 workflow 统一编译到 PAC 图 | 2026-09-23 | [设计记录](../design/spec-pac-workflow-unification.md) | 生效中 | workflow、routine | 旧概念稿只追溯原意 |
| <a id="d-cli-version-config-get"></a>`mobe --version`（及 `-V`）就是 `mobe version`；`mobe config get [<key>]` 读回 `config set` 能写的全部键，经 daemon 的 `config.get`（只读、仅本机操作者经 IPC、不对 HTTP 暴露），由 `MaintenancePort.config_get` 实现 | 2026-12-20 | owner 裁定「mobe config get 按道理应该有，--version 也指向 mobe version」，#1452 | 生效中 | `mobe` 根组、`mobe config get`、`config.get`、`core/edge/api/ports/maintenance.py` | 只改写首个参数；读不出的键值为 null 并列入 `invalid`；`updateTrack` 在 init 前与 `config set` 一样只读安装回执 |

## GUI、发布与运行环境

| 决策 | 日期 | 负责人裁定或依据 | 状态 | 影响范围 | 残留核查 |
|---|---|---|---|---|---|
| <a id="d-webview-floor"></a>GUI Web API 以 WebView 下限为界：Chrome/Android WebView 113（实测模拟器），Safari/iOS 16（iOS 部署目标提高到 16.0），由 BCD 门禁核对 | 2026-12-20 | 协调者裁定（#1373 后续）、[前端组件规范](../guides/frontend-components.md#3-依赖生成与构建) | 生效中 | gui/src、scripts/ci/gui-webview-floor.json、scripts/build/package-ios-app.sh、gate 的 gui-unit | 存量 Object.hasOwn、Array.prototype.at、crypto.randomUUID 在 Safari 16 下可用，不改写 |
| <a id="d-legacy-gui"></a>独立 src/gui 和旧 app 桌面壳 | 2026-10-27 | [设计记录](../design/gui-retirement-restore-ledger-2026-10-27.md) | 被 [共享网页 UI 配合最小原生壳](#d-single-gui) 取代 | 旧前端和打包路径 | 旧目录已移除，工具测试中的假路径保留 |
| <a id="d-shell"></a>第一版原生壳和配套打包线 | 2026-11-14 | [设计记录](../design/core-power-pack-architecture-2026-10-19.md) | 被 [共享网页 UI 配合最小原生壳](#d-single-gui) 取代 | clients/native、packaging/clients | 后续最小壳复用目录，不恢复旧实现 |
| <a id="d-single-gui"></a>共享网页 UI 配合最小原生壳 | 2026-11-15 | [设计记录](../design/gui-single-launch-2026-11-14.md) | 生效中 | gui、clients/native | 核对共享页面入口与启动记录 |
| <a id="d-gui-scoped"></a>全局新建仅含 Agent 和群组，对话在对象内以带名称的下划线标签切换。组织列表齿轮进名册，侧栏底部进服务，服务按本机与收到的共享分栏 | 2026-12-16 | 负责人对 #996 的裁定，见[共享入口](../../gui/docs/shared-ui-entry.zh-CN.md#scoped-conversations) | 生效中 | #913、KP-463、#1023–#1033 | 仅指定群内新对话、成员私信与服务待接线动作以禁用加「待实现」说明，接入后撤下。能力仍以当次会话为准 |
| <a id="d-journey-layers"></a>用户旅程分三层：产品旅程（人物、目标、阶段，不含系统用语）、服务蓝图（逐步的 skill 与命令、daemon 方法、确认、错误码与三端等价核对）、业务场景（组合产品旅程，不改通用旅程） | 2026-12-20 | 负责人批准（协调者转达）· #1528 | 生效中 | `docs/design/user-journey/`、`skills/mobe/` | [写法](../design/user-journey/README.md#用户旅程的写法)；Agent 配置为第一份样例，其余旅程待负责人核对样例后改写（#1531） |
| <a id="d-mobe-first"></a>mobe 优先：主路径是告诉 mobe，由 mobe 经 skill 和命令执行，有风险的操作先确认，GUI 显示结果；只有直接操作明显更快时以 GUI 为先并写明理由；安装、第一个 harness 与模型账号由安装器和 GUI 引导 | 2026-12-20 | 负责人批准（协调者转达）· #1528 | 生效中 | 产品旅程、服务蓝图、`skills/mobe/`、GUI | 执行身份与确认见 [d-confirm-request](#d-confirm-request) |
| <a id="d-confirm-request"></a>主 Agent 以登录用户身份执行 `mobe` 命令；删除类和改变账号的命令一律先发确认请求，未经确认绝不加 `--yes`。确认请求一份、两种呈现：GUI 卡片（将要执行什么、影响、确认 / 取消，桌面与手机共用）与终端 yes/no 提示 | 2026-12-20 | 负责人批准（协调者转达）· #1528 | 生效中，实现见 S6 #1530 | 主 Agent、`skills/mobe/`、GUI 对话、手机、CLI | [Agent 配置蓝图](../design/user-journey/agent-config/blueprint.md#mobe-的执行方式) |
| <a id="d-journey-template"></a>用户旅程每一步先写 daemon 方法，再各写一行 GUI、CLI、手机；GUI 与 CLI 只允许交互方式不同；编号带文档前缀；mobe skill 随旅程同步 | 2026-12-20 | 负责人裁定（协调者转达）· #1506 | 部分被 [d-journey-layers](#d-journey-layers) 取代：逐步模板只用于服务蓝图 | `docs/design/user-journey/` 下的所有旅程、`skills/mobe/`、`src/mobe/skills/` | [写法](../design/user-journey/README.md#用户旅程的写法)；AC、MP、GF 三份早于本规则，下次修订时改写 |
| <a id="d-phone-needs-computer"></a>X1：手机 App 离不开电脑，所有读写都经已配对电脑上的 daemon。将来托管、常开的云电脑可以让手机保持在线，那是另一个议题，不属于手机设计 | 2026-12-20 | 负责人裁定（协调者转达）· #1506；旅程审计 X1 | 生效中 | 手机配对与手机日常旅程、`tauri-mobile-client-core` 设计、手机推送 | 「师生电脑都休眠时手机仍能收发课程问答」的需求（#1340、#1437）不在手机设计内解决，归入托管云电脑议题 |
| <a id="d-agent-journey"></a>Agent 配置按「Agent → harness 与模型 → 连接」三层呈现；「Agent 本体」改称默认 harness，添加附加 harness 不改变入口；侧栏最近列表按对象（人、Agent、群）每个一行，对话在对象内切换；「AI 引擎」改称本机模型账号并单列旅程；v1 旅程不含交接与平台推送；mobe 是带「主 Agent」标记的普通 Agent（按标记识别，默认名 mobe 可改名），每台设备一个、登录后创建且无 harness，侧栏置顶、通讯录正常列出，不显式写组织归属，取代 2026-12-16 反馈 11「没有新增内置助手」 | 2026-12-20 | 负责人对 #1456 的裁定，见[Agent 配置旅程](../design/user-journey/agent-config/journey.md#已定事项) | 设计已定，实现待 `impl` 议题 | Agent 编辑页、侧栏最近列表、首次使用与设置页的模型账号入口、对应 CLI 帮助文本 | 侧栏规则取代 GUI 重做 P1「一行一个对话」，与[对象内对话](#d-gui-scoped)一致。主 Agent 不能删除，只能停用或重置（2026-12-20 负责人选方案 A）；`mobe agent destroy` 对它返回明确错误码，重置为单独命令 |
| <a id="d-gui-refresh"></a>522 原型的阅读排版、群聊对齐、共享控件与统一动效 | 2026-12-19 | [视觉对照与分批方案](../design/gui-refresh-1316.md) · #1318 · [第一批实测](../evidence/gui-refresh-batch1.md) | 已采纳。#1342 第一批接入共享变量和 Motion。时序只在 token 层定义，扫描零豁免。优先适配宽松许可组件并署名，Animate UI 只作设计参考。组织切换菜单按树序排列，有子组织的行在头像前带可键盘操作的展开／收起按钮（默认展开，名称固定为「<组织> 的子组织」，开合只是本地展示状态），以字重、浅色和引导线区分层级而不缩进，各行头像、文字、名册和管理操作分列对齐 | 共享 GUI 展示层 | 保留[对象内对话及入口](#d-gui-scoped)。导览仅供 #1265 评估，不改变旅程和数据路径 |
| <a id="d-gui-v4"></a>改用新版原型完整替换旧界面 | 2026-12-08 | [设计记录](../design/gui-v4-handoff-2026-12-05/rework-plan.md) | 生效中 | GUI 页面和交互 | 新建、标签、名册和服务入口由[对象内对话](#d-gui-scoped)取代。旧原型中已取消的面板只作历史 |
| <a id="d-gui-tabs"></a>旧 Agent 列表、详情、表单和逐 Agent 凭据页签 | 2026-12-10 发布 | [变更记录 L108](../../CHANGELOG.md#L108) | 被 [改用新版原型完整替换旧界面](#d-gui-v4) 取代 | GUI 设备页、Agent 入口 | 界面退役不推导后台方法退役 |
| <a id="d-gui-catalog"></a>GUI 方法目录按 daemon epoch 和阶段核对，静态声明与投影复用，变化经响应头和 SSE 通知 | 2026-12-18 | [目录刷新设计](../design/gui-catalog-2026-12-18.md) · #1287、#1286 | 已实现派发前核对和响应头，流通知由 #1286 接线 | daemon request、会话 host、共享客户端 | 取代 H-01 §8 的定时和无条件重取。会话握手两次读取间若同一 epoch 从 serving 进入 reconciled，重读两项一次并核对一致，不重放业务请求。身份、就绪、契约与逐次授权检查保留 |
| <a id="d-request"></a>GUI 业务数据只经 daemon request | 2026-11-14 | [负责人裁定 L112](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L112) | 生效中 | GUI 传输、请求路径检查 | 例外与待删清单只减 |
| <a id="d-gui-sse"></a>GUI 直接订阅 SSE，以变更提示触发历史补读，取代前台两秒轮询；目录代次和阶段复用同一流 | 2026-12-18 | [变更订阅设计](../design/gui-sse-2026-12-18.md) · #1286、#1287 | 已实现 | 直聊、群聊、会话 host、Daemon Request、移动准入 | 每个视图只开一条只读流。切换时允许一个请求等旧流释放名额，最多 500 毫秒。真人私聊尚无文档时，按 2、4、8、16、32 秒进行有界目录补查。#1548 同时在原流监听本人和选中对端的收发提交。计时补查结束后仍按提示查找，找到文档或离开即撤下对端监听。增量完成后按编号合并最近一页的迟到消息。文档已知后按提示补读，首读暂时失败最多自动重试两次。写入仍需原请求回执。不增加等待方法，不另开业务入口。 |
| <a id="d-mock"></a>模拟数据来自 OpenAPI 示例，复用单一引擎 | 2026-11-15 | [负责人裁定 L118](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L118) | 生效中 | gui/contract-mock、契约 | 不得添加手写业务应答 |
| <a id="d-node-host"></a>Node GUI host 和 npm start | 2026-11-16 | [现行契约](../../contract/gui-session/README.md) | 被 [Python 会话 host 内嵌 daemon driver 的 request_http](#d-python-host) 取代 | GUI 开发与安装 | 保留 Vite 和 Contract Mock |
| <a id="d-file-auth"></a>GUI 通过文件交接 authority 和启动配置 | 2026-11-20 | [负责人裁定 L72](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L72) | 被 [Python 会话 host 内嵌 daemon driver 的 request_http](#d-python-host) 取代 | GUI launcher、会话 host | MOBE_GUI_AUTHORITY_PATH 已删，独立运维服务另核 |
| <a id="d-python-host"></a>Python 会话 host 内嵌 daemon driver 的 request_http | 2026-11-20 | [现行契约](../../contract/gui-session/README.md) | 生效中 | GUI host、启动回执 | 默认路径无独立 HTTP 子进程 |
| <a id="d-swagger"></a>bearer Swagger 页 | UNKNOWN | [负责人裁定 L51](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L51) | 被 [由会话 host 在 --with-dev-tools 下提供 API 文档](#d-dev-docs) 取代 | 独立 HTTP 服务 | 旧开关拒绝用例保留 |
| <a id="d-dev-docs"></a>由会话 host 在 --with-dev-tools 下提供 API 文档 | 2026-11-16 | [现行契约](../../contract/gui-session/README.md) | 生效中 | 会话路由、静态资源 | 默认不开放文档 |
| <a id="d-windows"></a>解除 Windows 不排期的旧限制 | 2026-11-21 | [负责人裁定 L33](/../../blob/238f2a39c6fd7eb65f2dd2317c221c017a879958/AGENTS.md#L33) | 生效中 | GUI 可移植性、KP-080 | 托管检查与 Windows 真机分别报告 |
| <a id="d-git-upgrade"></a>daemon upgrade 的 Git 来源、标签和提交选择 | 2026-12-10 | [变更记录 L110](../../CHANGELOG.md#L110) | 被 [正式安装和升级使用脚本轨道及安装回执](#d-installer) 取代 | 升级命令、E2E-005 | 旧参数与 Git 回执断言待清 |
| <a id="d-installer"></a>正式安装和升级使用脚本轨道及安装回执 | 2026-12-10 | [迁移与操作](../guides/upgrade-tracks.md) | 生效中 | 安装脚本、daemon upgrade | 开发者安装单独验证 |
| <a id="d-cli-first-run"></a>`mobe gui` 保持前台运行并指向 macOS 原生壳；`--help` 按“开始使用 / 日常使用 / 高级”分组并改写首句；不引用改名前的命令行工具 | 2026-12-20 | [设计记录](../design/cli-first-run-ux-2026-12-20.md) · #1461（负责人经协调者转达） | 已决定，实现见 #1460 | `mobe gui` 启动说明与帮助、顶层帮助、`contract/cli/surface.json` | 不增加后台模式；不删除任何命令；不检测、不提示旧工具 |
| <a id="d-cli-summary-output"></a>升级、体检与日常 GUI 启动的人类输出只给结论和下一步；升级结果不再带退役 GUI 组件的 `gui` 字段 | 2026-12-20 | 负责人要求修复 #1454（经协调者转达）· [KP-414](known-problems.md#kp-414-升级结果里残留退役-gui-组件的占位文案) | 生效中 | `mobe daemon upgrade`、`mobe doctor`、不带开发选项的安装版 `mobe gui` | `--json` 与 GUI 启动记录不变（升级结果只删去 `gui` 键）；源码与开发启动保留完整横幅。后台运行 GUI、启动失败页文案、`--help` 分组与改名前旧工具的检测另行设计 |
| <a id="d-launchd-entry"></a>macOS 桌面和 CLI 复用已登记的服务入口 | 2026-12-18 | [入口归属与验收](../design/macos-launchd-shared-entry-2026-12-18.md) · #1261 | 随修复合入生效 | 仅当前工具环境、同一用户及数据目录的规范 launchd 单元 | 不改变安装回执优先级或自动启动策略 |
| <a id="d-macos"></a>macOS 原生壳与 CLI 共用脚本安装 | 2026-12-11 | [设计记录](../design/gui-single-launch-plans-2026-11-15/shell-6.md) | 生效中 | 安装回执、原生壳 | 旧内置解释器安装方案失效 |
| <a id="d-native-auth-open"></a>原生壳经被拒绝的 `mobe-shell.invalid` 导航通道向页面提供系统浏览器打开能力（授权页与外链），不加 Tauri IPC 命令或 capability | 2026-12-19 | #1301（协调者按负责人要求定向）、`clients/native/launcher/src/origin.rs` 文件头 | 随修复合入生效 | 原生壳三平台、共享 GUI 账号能力 | 授权地址须为 `https`、无 userinfo、非记录同源，不设域名白名单（协调者裁定 A：外链通道已放行任意异源 http(s)，验证地址来自 daemon 运行时数据）；普通浏览器仍走空白弹窗与链接回退 |
| <a id="d-testflight"></a>iOS 只经 TestFlight 内部测试分发：dev 派发的 `testflight.yml` 构建指定提交，以 Apple Distribution 证书与 App Store 描述文件手动签名，App Manager API key 只做上传认证 | 2026-12-20 | #1379，owner 方案 B，[操作指南](../guides/ios-testflight.md) | 生效中，真实上传 UNKNOWN | `testflight.yml::upload`、`package-ios-app.sh app-store`、`release-signing` 环境 | 不用云端签名或 `-allowProvisioningUpdates`；证书每年续期；出口合规由 owner 在 App Store Connect 回答；不上传 IPA 或任何 artifact；2026-12-20 起（P1，#1482）派发需带 `track`，internal / nightly 在 `ios-auto-upload` 上传 track tag 指向的提交，上传后等处理完成、要求 `usesNonExemptEncryption` 为 false，并自动交给内部测试组；仍只做内部测试（owner 2026-12-20 撤回外部组变更） |
| <a id="d-mobile-pairing-journey"></a>手机配对由电脑端「设备 → 手机」发起：显示同时装有引介码和配对码的二维码与 8 位短码，手机扫码后电脑端按手机名称确认，用户不接触 `clientPublic`；CLI 输出与 GUI 一致 | 2026-12-20 | #1476 负责人期望；负责人 2026-12-20：现在按本设计实现，作为临时参考，#1345、#1437 修订。见[手机配对旅程](../design/user-journey/mobile-pairing/journey.md) | 生效中（临时参考），P1–P4 待决定 | `mobile.pair.*` 方法受众、电脑端 GUI、手机壳、`mobe mobile` | 不改变现有配对码、短码、5 分钟有效期与尝试次数；粘贴 JSON 保留为高级选项 |
| <a id="d-pairing-allow-on-computer"></a>手机配对的「允许」只由用户本人在电脑上做：开始配对可以告诉 mobe，mobe 可以只读列出等待的手机名称，但不执行 `mobe mobile confirm <id>`，也不用桌面与手机共用的通用确认卡片代为允许；撤销手机按 [d-confirm-request](#d-confirm-request) 先确认 | 2026-12-21 | 协调者转达（#1568 改写手机配对旅程） | 生效中，skill 与 daemon 约束待实现（MP-G12） | `skills/mobe/references/setup.md`「Pair a phone」、`mobile.pair.confirm`、电脑端「连接手机」 | [手机配对蓝图](../design/user-journey/mobile-pairing/blueprint.md#已定事项)；细化 [d-mobile-pairing-journey](#d-mobile-pairing-journey) 与 d-confirm-request |
| <a id="d-android-persistent-key"></a>Android 候选 APK 用一把持久签名密钥：`package-clients.yml::mobile-android` 在不设审批的 `android-candidate` 环境（只允许 dev）运行，先 `--build-only` 构建，再只在签名一步把密钥解码到 `RUNNER_TEMP` 下 600 权限的临时文件、`--sign-staged` 签名并按固定证书 SHA-256 核验，`always()` 清理 | 2026-12-20 | 协调者转达 owner 裁定（持久密钥、无备份、非审批环境）；KP-473 | 生效中，真实签名 PASS（package-clients run 50594893371：1 个签名者、证书指纹一致、manifest 为 persistent-keystore） | `package-clients.yml::mobile-android`、`package-android-apk.sh`、`scripts/build/android-package/sign.sh`、`android-candidate` 环境 | `release-signing` 不再持有 Android 密钥；构建步骤拒收密钥；manifest 记录 `persistent-keystore` 与证书指纹；签名策略见 `tests/tooling/release/shell/signing/policy/test_android_signing.py` |
| <a id="d-ios-export-compliance"></a>iOS App Store 包在 Info.plist 声明 `ITSAppUsesNonExemptEncryption` 为布尔 false，不设 `ITSEncryptionExportComplianceCode`，此后上传跳过出口合规问卷 | 2026-12-20 | owner 为构建 0.5.6 (1.1) 回答问卷：使用加密、仅标准算法（WireGuard ChaCha20-Poly1305、Curve25519）、France = No；Apple 记录结果「App 使用非豁免类加密 否」 | 生效中，下次上传是否跳过问卷 UNKNOWN（需真实 TestFlight 上传） | `scripts/build/ios-package/export_compliance.py`、`app-store.sh`、`mobile-guard.yml` | 键只在 `export_compliance.py` 声明一次；构建写入、mobile-guard 核对归档 Info.plist |
| <a id="d-five-platform-release"></a>internal、nightly、stable 三轨五端同发（Linux、macOS、Windows、Android、iOS），以一份绑定单个 SHA 的清单判定整体成败；internal 与 nightly 在只允许 dev、不设审批的签名环境中自动签名、公证与上传，stable 保留人工审批；macOS 上 install.sh 安装 CLI 后校验并安装同版本的 mobe.app | 2026-12-20 | 负责人裁定三轨五端与自动轨道免审批签名（协调者转达，#1473）；[设计](../design/internal-five-platform-release-2026-12-20.md) · #1473、#1474 | 已裁定 2026-12-20：签名环境与三轨范围先裁定，其余各题全部采用设计推荐（第 10 节）；Windows 暂不签名（没有服务商），P6 延后 | `package-clients.yml`、`testflight.yml`、`wheel-release.yml`、`internal-publish.yml`、`release-nightly-promote.yml`、`release-desktop.yml`、`install.sh`、`install.ps1`、`mobe doctor`、新签名环境 | P1（#1482）：自动轨道签名环境、track tag 校验、证书登记表 `packaging/clients/signing-certificates.json` 与到期检查（ROADMAP G6）；其余阶段未实施；KP-100 仍成立，仓库内条件只防误开启；Windows 暂不签名，Windows app 安装等签名到位后再做；真实签名、公证、上传与真机安装均 UNKNOWN |
| <a id="d-mobile-pair-qr"></a>手机扫码配对：daemon 的 `mobile.pair.create` 返回 `pairingLink`（`mobe://pair?v=1&h&a&k&p&s&e`，固定键序，只载 QR 密钥、不载短码），PC GUI（设置 → 设备 → 连接手机）、CLI 终端二维码和手机扫码共用这一串；`mobile.pair.*` 开放给本机 GUI（local-operator、免身份 HTTP），不进手机白名单；手机用 WebView 相机（getUserMedia）加 jsQR 解码，不用 Tauri barcode-scanner 插件；`mobe mobile confirm` 无参数时只读（一次 `mobile.pair.status`），列出待确认手机的名称、过期时间与 daemon 给出的 8 位短 id（`requestId`）及允许命令，带参数时只做一次 `mobile.pair.confirm` 写入（短 id 或完整 clientPublic；daemon 仍核对请求待确认且未过期，短 id 匹配多台等待手机时以 `AMBIGUOUS_TARGET` 拒绝），不读后写、无请求扇出（t1rd 裁定） | 2026-12-20 | #1478、设计 PR #1480（临时参考，随 #1476 旅程修订） | 生效中，真机相机扫码 UNKNOWN（只测了 Chrome 假相机解码 PC 截图的二维码） | `core/edge/api/request_catalog/mobile`、`cli/commands/mobile`、`gui/src/components/qr`、设置设备页、手机壳未配对页、`package-ios-app.sh`（NSCameraUsageDescription）、`package-android-apk.sh`（CAMERA，相机硬件可选） | 两个打包脚本手工组装 App，不编译插件的 Swift/Kotlin 原生部分，故不用插件；没有拒绝方法（D2），「稍后决定」只在本机隐藏；二维码邀请另开后续 |
| <a id="d-socialware"></a>旧应用安装、manifest 命令挂载及升级 | 2026-10-03 | [设计记录](../design/design-app-manifest-commands.md) | 已退役 | 安装、GUI 内建命令 | 不恢复旧一级 install |

## 网络、存储和模块

| 决策 | 日期 | 负责人裁定或依据 | 状态 | 影响范围 | 残留核查 |
|---|---|---|---|---|---|
| <a id="d-core-boundary-order"></a>core 边界账本按 Rust 迁移路径清偿：先 M7 收回组合根，再消息与目录路径、adapters、cells、runtime，最后公共面绕行与遗留转发器 | 2026-12-19 | #1324、[清偿设计](../design/core-boundary-burndown-2026-12-19.md)（负责人同意开工） | 方向已定，随实现推进 | `scripts/ci/module-boundary-baseline.json`、`src/mobe/core/`、四个遗留 `interface.py` | 账本只删不增；不放宽 A1–A8 与目标布局 |
| <a id="d-forwarder-cli-residue"></a>第 7 片先把四个遗留转发器收缩到 CLI 残留，删除等第 8 步（M1）计划：CLI 对 core 的使用先改为 daemon 请求，只下移真正的线路词汇 | 2026-12-20 | #1338、[清偿设计第 3 节修订](../design/core-boundary-burndown-2026-12-19.md#3-切片与退出条件)（协调者认可） | 生效中，取代 [d-core-boundary-order](#d-core-boundary-order) 中第 7 片的做法与退出条件 | 四个遗留 `interface.py`、`scripts/ci/module-boundary-baseline.json` | 删除 shell、biz 须改门禁规则数据中的公共面登记，签核后才做 |
| <a id="d-application-port"></a>edge.api 只按带类型的 application port 使用 app；端口归 `core/edge/api/ports`（使用方拥有），`core/app` 实现；门禁拒绝下划线与字符串名访问 | 2026-12-20 | #1357、[application port 设计](../design/application-port-2026-12-20.md) | 生效中，随实现推进（门禁 `check_application_port.py` 已在 gate 运行） | `src/mobe/core/edge/api/`、`DaemonApplication`、测试替身 | 账本只减；在 Rust 移植 S1 之前完成 |
| <a id="d-tsnet"></a>独立 tsnet 边车及 E2E-022 | UNKNOWN | [变更记录 L894](../../CHANGELOG.md#L894) | 已退役 | 打包和组网 | 改用随 wheel 分发的 Tailcat |
| <a id="d-orgfs-history"></a>OrgFS 历史列表、按历史版本读与查状态 | 2026-11-25 | [变更记录 L173](../../CHANGELOG.md#L173) | 已退役 | orgfs.history、read_at、stat_at | 当前视图正常读取 |
| <a id="d-orgfs-purge"></a>历史内容全网清除和封禁 | 2026-11-25 | [变更记录 L171](../../CHANGELOG.md#L171) | 已退役 | OrgFS 删除语义 | 保留当前状态删除 |
| <a id="d-orgfs-serve"></a>常驻持有方与 orgfs.serve | 2026-11-25 | [变更记录 L172](../../CHANGELOG.md#L172) | 已退役 | OrgFS 服务入口 | 保留当前同步 |
| <a id="d-orgfs-doc"></a>结构化文档 open_doc 接口 | 2026-11-25 | [变更记录 L174](../../CHANGELOG.md#L174) | 已退役 | OrgFS 文档 | 不删除现用的文本和二进制文件 |
| <a id="d-work"></a>任务专用写入、图审计与自动关联 | 2026-11-08 | [现行契约](../../contract/work-items/README.md) | 已退役 | work/、org work | 按 #2214 保留普通文档和读取捷径 |
| <a id="d-personal"></a>个人专用邮箱和独立担保模型 | 2026-12-14 | [设计记录](../design/personal-tailnet-mailbox-contract-2026-12-13.md) | 被 [默认个人组织采用普通组织模型](#d-ordinary-org) 取代 | 个人 Tailnet、申请邮箱 | 旧方案不实施，保留普通组织申请 |
| <a id="d-org-device-admission"></a>同一账号的新设备仍须取得组织准入 | 2026-12-17 | 换机决定 #1135（评论 7778707857）、[反馈 26](../design/gui-org-invite-2026-12-17.md) | 生效中 | 组织成员与设备 | 新设备需新邀请或在组织开放时重新申请。登录不自动继承，原邀请不可复用。具体路径以单独的验收记录为准。 |
| <a id="d-org-invite-preview"></a>通过邀请加入前先由组织权威只读核对目标，确认写入须复核同一绑定 | 2026-12-18（提案） | [交互设计](../design/invite-org-preview.md) · [邀请预览契约](../../contract/org-network/invite-preview.md) · #1132 | 随契约合入，产品待实现 | 共享网页与桌面邀请入口、daemon 与组织权威 | v4 信箱提交和 v3 兑换均有写入。缺只读通路或写前复核时禁止直接加入。保留[设备准入规则](#d-org-device-admission)，不改变 CLI 与公开申请。 |
| <a id="d-v3-invite-projection"></a>普通 v3 邀请的目标由组织权威下推，先失效再变更，按消费时的绑定完成两处条件写入 | 2026-12-18（提案） | [补充契约](../../contract/sidecar-tailcat/invite-preview-v1.md) · [邀请预览](#d-org-invite-preview) · [本地兑换裁定](../design/tailnet-store-only-redemption-2026-12-12.md) · #1132 | 随契约合入，产品待实现 | 签发设备、Tailcat、组织对账与共享 GUI | 兑换不回调组织层。缺少失效屏障或最终复核时禁用预览和确认。保留 v3 设备准入及 CLI，v4 仍须另核信箱能力。 |
| <a id="d-org-authorities"></a>根组织共用授权设备列表，模板决定初始策略 | 2026-12-17 | [组织授权契约](../../contract/org-network/README.md#root-authority-policy) · #866 | 分层实施 | OrgFS、组织网络、Tailcat | 保留普通组织模型、单一 v2 加入地址与成员租期上限。任职不转移组织所有权 |
| <a id="d-ordinary-org"></a>默认个人组织采用普通组织模型 | 2026-12-14 | [设计记录](../design/tailnet-module-unification-2026-12-12.md) | 生效中 | 组织登记、不可变目录 UUID | 方案生效不代表线上切换已验收 |
| <a id="d-proxy-v2"></a>撤销仅记录 PROXY v2 缺口的旧安排，批准实施 | 2026-10-30 | [设计记录](../design/sidecar-proxy-v2-unix-gap-2026-10-18.md) | 生效中 | Tailcat 校验 | 原报告的暂缓决定失效 |
| <a id="d-windows-mobile-host"></a>手机经 Tailcat 到 PC，三平台移动入口共用本用户私有 `local:<nonce>` | 2026-12-18 | [三平台移动接入设计](../design/windows-mobile-host-2026-12-18.md) · #1285、#1290 | 生效中 | 移动监听、转发边车 | 每次监听换名，首字节前核对父 daemon 的 PID；Windows 用命名管道，Linux 和 macOS 用私有 Unix socket。旧边车不降级，监听能力与路径预算分开，不回退 TCP。 |
| <a id="d-mobile-targets"></a>移动入口准入只读、仅限 Agent 的 `targets`，取代 Mobile G1「不准入目标发现」：手机按 PC 的目录给 Agent 起名，可以选 Agent、新建和 Agent 的对话；最近列表、对话页同名。有目录时，连接无法发消息的私聊（目录里已没有的 Agent、手机上的真人私聊）仍列出并只读打开，附一句原因，不隐藏 | 2026-12-20 | owner 2026-12-20（经 t1rd 转达）：「手机上可以新建和 Agent 的对话、选 Agent——这本来就是目标，可以放开。」不隐藏对话：t1rd 裁定 · #1487 | 生效中 | `request_catalog/mobile/admission.py` 的 `MOBILE_WHITELIST` 与 `project_mobile_params_schema`、`scripts/ci/check_mobile_gui_boundary.mjs`、`connected-chat.ts`、`use-chat-controller.ts`、[Mobile G1 契约](../../contract/daemon-request/README.md#mobile-g1-conversation-access)、[移动桥契约](../../contract/mobile-bridge/README.md) | 已配对、经 owner 在电脑端确认的设备就是 owner 本人，读的是桌面 GUI 读的同一份目录。手机只能传 `kind: "agent"`；`user`、缺省以及 `actor`、`from`、`sessionRef` 等身份字段在派发前拒绝（`tests/daemon/mobile/test_wire_admission.py`），因为移动端 `message.send` 只收 Agent。新对话只经已准入的 `message.send` 发出。通讯录与新建群聊在手机上仍不可达。旧客户端的 `catalogDigest` 因多一个方法变化一次；原生桥不钉死方法表 |
| <a id="d-uuid"></a>UUID 寻址初稿的迁移安排 | 2026-10-15 | [设计记录](../design/uuid-addressing-migration-draft-v0.1-2026-10-15.md) | 已退役 | 寻址草案 | 后续稿见 [迁移路径](../design/uuid-addressing-migration-path.md)，草案不作实施授权 |
| <a id="d-pykka"></a>保留 Pykka 作为可切换后端 | 2026-10-24 选型 | [设计记录](../design/actor-rustify-runtime-decision-2026-10-24.md) | 已退役 | actor 后端 | P8 已删，reference-abi 是独立后端 |
| <a id="d-actor-plan"></a>早期 actor 替换线的 release 搬运安排 | 2026-11-08 | [设计记录](../design/actor-rustify-python-line-handoff-2026-11-07.md) | 已退役 | actor 集成流程 | 旧交接只记录当期分支 |
| <a id="d-shell-exports"></a>Shell facade 的七个 Python 转发导出 | 2026-12-05 合入 | [迁移与操作](../guides/migration-shell-facade-retirement.md) | 已退役 | shell、CLI | 仅对应导出退役 |
| <a id="d-pac-exports"></a>Kernel 的五个 PAC dispatch 导出与旧 pickle 路径 | 2026-12-04 合入 | [迁移与操作](../guides/migration-kernel-pac-dispatch-vocabulary.md) | 已退役 | kernel、PAC 词表 | 定义归 PAC |
| <a id="d-org-membership"></a>创建 agent 必须指定组织和公开归属写入 | 2026-11-20 | [设计记录](../design/agent-org-membership-2026-11-18.md) | 已退役 | agent.create、组织目录 | 不把归属当作创建或启动前置 |
| <a id="d-actor-spec"></a>Rust handler v0.1 接口草案 | 2026-10-24 | [设计记录](../design/actor-rustify-handler-contract-draft-2026-10-24.md) | 已退役 | actor 接口草案 | 设计讨论转入 v0.2 |
| <a id="d-chat-switch"></a>在聊天页切换应用内和平台沟通 | 2026-11-11 | [设计记录](../design/lifecycle/message-connection.md) | 已退役 | 聊天目标选择 | 保留原旅程作分析 |
| <a id="d-service-sharing-http"></a>GUI 服务共享由 daemon 校验本机模型网关，HTTP 过滤仅供 IPC 的结果字段 | 2026-12-16 | [请求契约](../../contract/daemon-request/README.md#service-sharing-http) · #1023–#1032 | 生效中 | 服务授权、转发与 GUI | 沿用设备或全员授权，检查运行时及契约示例脱敏 |
| <a id="d-grant-http-renewal"></a>按调用入口区分授权更新的旧决定 | 2026-12-16 | #1025 | 被[同一授权更新规则](#d-grant-reissue)取代 | service.grant | 仅保留历史锚点 |
| <a id="d-grant-reissue"></a>CLI 与 GUI 续授权时，省略凭据或备注即保留，提供则替换，显式 null 清除 | 2026-12-16 | [服务授权契约](../../contract/service-grants/README.md#renewal) · #1025 | 生效中 | service.grant | daemon 在写入时读取当前授权。HTTP 仍拒绝自报 confirmedBy，输出不含凭据和备注 |
| <a id="d-grant-writer"></a>单个 daemon 内串行处理授权创建、续期和显式撤销，进入写入区后重查绑定、有效期和当前记录 | 2026-12-16 | [服务授权并发回归](../../tests/daemon/service_grants/authority/test_grant_order.py) · #1025、#1027 | 生效中 | service.grant、service.revoke | 读取和准入通知不持有写锁。跨设备协调及 KP-224 另计 |
| <a id="d-admission-progress"></a>群申请进度以群管理端的申请列表为准 | 2026-12-18 | [16B 授权](#d-bound-root-admission) | 随实现合入 | 建群、选择对话对象、群成员面板 | 建群时说明接待条件，申请人逐次选择接待 Agent。管理端展示预批剩余时间并只读刷新，入群、过期和撤销均以服务端确认为准。倒计时不授予或延长权限，界面不重放审批或加人操作。 |
| <a id="d-root-group-bindings"></a>根群申请使用已认证会话 | 2026-12-17 | [接口绑定](../../contract/daemon-request/README.md#root-group-request-bindings) · [接待授权](#d-bound-root-admission) · #1150 | 随实现合入 | 群成员接口与接待工具 | 申请入口复用对话对象选择页。受管接待会话以原收件和根群编号调用 `harness_admit_member`，由权威端校验。 |
| <a id="d-group-peer"></a>同组织跨账号根群沿用唯一群日志 | 2026-12-16 | 负责人批准的[投影与写入规则](../../contract/daemon-request/README.md#authenticated-root-group-exchange) | 已批准 | 在线纯文本根群 | 组织权威设备独占写入，仍由创建者私有空间中的根文档推导成员。共享前核对创建者为组织空间属主且创建设备为权威设备，其他账号或设备创建的群保留在原私有空间（[准入回归](../../tests/daemon/conversations/group_sharing/test_remote_members.py)，#1161）。其他设备的只读投影未获确认满 60 秒即失效，每份快照最多 700000 个编码后字节。 |
| <a id="d-group-seats"></a>同组织跨账号成员须绑定当前席位 | 2026-12-16 | [成员准入](../../contract/daemon-request/README.md#adding-a-member-in-a-shared-organization) | 已批准 | 已认证用户与 Agent | 复核组织、席位和加入代次，Agent 还须匹配属主与具体设备。用户与 Agent 各自入群，不互相授权。 |
| <a id="d-bound-root-admission"></a>接待 Agent 仅可执行指定申请的一次性预批（16B） | 2026-12-16 | 负责人明确同意[同组织跨账号例外和单次审批规则](../../contract/daemon-request/README.md#bound-root-admission) | 已批准 | 根群申请、审批与入群 | 申请人明确确认组织、群和接待人。创建者兼管理员的预批可撤销，60 秒内限指定接待会话执行一次。权威端复核身份和席位，持久记录审批与入群，拒绝重放。接待无管理权。 |
| <a id="d-codex-idle"></a>受管 headless Codex 新线程到首次尝试提交回合才发布恢复引用 | 2026-12-16 | [CLI 恢复说明](../../contract/cli/README.md#managed-headless-codex-recovery) | 生效中 | Agent home P2、Magpie | 已保存或显式指定的引用仍严格恢复。旧记录缺失 rollout 时由操作者核对归属并决定是否停止后重开 |
| <a id="d-group-quoted-followup"></a>人类在群内引用并提及原作者 Agent 时，收件批次提示该 Agent 回复 | 2026-12-16 | [批次契约](../../contract/wire/inbox-batch-v1.md) · Q-11 | 生效中 | 群内引用追问 | 保留引用的 reply 意图，单独判定预期动作。仅在非可信消息区展示引用摘录。引用本身不唤醒，Agent 间的回复仍提示确认，明确无需回复时可静默确认。 |
| <a id="d-group-conversations"></a>同一群内可建多个独立对话，群成员以根文档为准 | 2026-12-16 | [请求契约](../../contract/daemon-request/README.md#group-conversations) · #1033 | 生效中 | 群对话、历史、已读 | 群标识固定为首个对话 ID。授权按当前成员表复核，私聊另行处理。群摘要取该对话最新可见的非系统消息，包括已读和本人发送的消息。未读数只计已读位置之后他人的非系统消息。 |
| <a id="d-remote-contact"></a>通讯录中远端 Agent 使用只读身份卡 | 2026-12-16 | [通讯录](../../gui/src/features/account/impl/contacts/ContactsView.tsx) | 生效中 | 组织目录、群成员识别 | 远端 Agent 仅显示已有目录里的所属账号与设备。本机缺少其管理记录不能推断对象已删除，目录可见性也不授予管理或入群权限。 |
| <a id="d-group-unavailable"></a>群聊访问失败时使用中性提示 | 2026-12-16 | [群管理适配器](../../gui/src/features/chat-channels/impl/group/group-admin.ts) · #1149 | 生效中 | 群读取、成员列表及发送 | 找不到群和非成员均提示暂时无法访问群聊，清空不可读正文并禁止发送。保留原权限检查，不推断群是否解散或用户是否被移出。 |

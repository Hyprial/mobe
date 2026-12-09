# User Cell 实施台账

## 12 月 9 日收口决定

按负责人确认的边界，User Cell 管理用户自己的文件和服务授权，处理底层拒绝。Org Cell 负责加入组织与默认权限，OrgFS 维护并执行空间权限。组织邀请、并发建空间和退组由对应业务线验收。跨线联调可另行记录。

[UC12 #328](https://github.com/Hyprial/mobe/pull/328)、[UC13 #485](https://github.com/Hyprial/mobe/pull/485)、[UC14 #494](https://github.com/Hyprial/mobe/pull/494) 已合入 dev，三项的托管 gate 和架构检查均通过。[UC15 #495](https://github.com/Hyprial/mobe/pull/495) 的提交 `faa123a38` 修复租约诊断测试的时序，本机 home 测试 51 项通过。该提交仍待托管检查和独审确认。#495 合入后，按实际合并记录完成本台账的最终审核。后续签发和消费接线按 [BetterAuth #354](https://github.com/Hyprial/mobe/pull/354) 推进。

## 历史计划

工作区中运行 `gh pr view 147 --web` 可打开合并顺序、独审、CI 和内网看板。历史证据的可点击链接汇集在 #147 的评论 `7400502440`。下文保留 PR 号、评论号、Actions 运行号与提交；历史文件可用 `git show <提交>:<路径>` 读取。

[设计与首登 JSON](architecture-and-implementation.md) · WIP 文档 PR #147 · [内网实时进度](http://100.79.192.7:18828/user-cell/) · L1–L6 架构、存储图及原始证据（`24bd429e6cd2322f1d59ae9da6c7f6f9931ce89e:docs/reference/architecture-2026-12-03/README.md`）

`codex-user-cell` 负责开发并维护 #147 计划。自 UC01 起，每个后续实施 PR 由 `cc-user-cell-review` 独立审核。实施依据为 #147，#143 的文件组、旧安装盘点及上游依赖用于核对遗漏。原设计读码基线为 `7325e9a1`，分片初稿核对至 `f71dfdba`；本轮按 `dev@49964723` 核对已合入的 #135 架构边界、#97 Magpie 设计 和 #142 目标模块结构。计划复核已通过 #147（评论 `7384153119`），按 15 片的依赖顺序推进。UC01 可以开工，UC02 在 UC01 完成后继续。每片开工前重新固定实际基线。

本机 Kanban 项目 `user-cell` 记录实施项、决策及 #147 收口任务。每张卡保留前置、验收清单、产物和进度注记。内网页面每 15 秒刷新，按阶段展示在制、可领取、待前置、阻塞和合入情况。任务与阶段读取本机 Kanban，PR 的 head、base、合并提交与各项检查取自 GitHub。[打开内网进度页](http://100.79.192.7:18828/user-cell/)

## 子 PR 和验收条件

每行计划交付一个子 PR。文件数估算包含测试、契约、生成物、术语和指南。开发负责人在开 PR 和改 base 后以 `git diff --name-only BASE...HEAD` 核算。预计超过 50 个文件时，优先按可独立验收的行为再拆，并把新编号、依赖和验收归属回填本表。含有公开行为切换的片保留对应的契约与消费者；准备工作可以先行合入。

| 编号 | 交付 | 直接前置 | 文件估算 | 可观察的验收结果 |
|---|---|---|---|---|
| UC01 | 固定已有安装与请求样本 | 无 | 6–14 | 在隔离 home 记录永久绑定、含隐藏项的 registry、设备、目标、队列、conversationId、每目标回执及有效 grantId。保存已投递、推送结果未知、guest 无可信绑定三类脱敏样本，供 UC09 人工核对和隔离演练。 |
| UC02 | 拆分当前收件策略、传输和回执 | UC01 | 12–24 | 封装 adapters/user_delivery 与 messaging 的交接，同片增加相应依赖规则和领域直连传输实现的反例。本机入队、跨 owner 推送、重复操作、超时及复制中断在改动前后给出相同回执。 |
| UC03a | UC03 准备片：零成员 JSON、codec / writer 测试向量及 Storage 接口约定 | UC01 | 4 | 独立于 UC02 产品代码，使用真实 ID 派生和通用 writer 校验核对样本。UC03 接线时用同一批输入验证 user kind 往返和副本读取，UC04 验收条件提交及复制。 |
| UC03 | 增加 user kind 和受信 writer 校验 | UC03a；定稿/合入需 D1 和步骤 5 的两项实现 | 12–24 | codec 往返设计 §3 零成员 JSON；从可信 uid 复算 Cell ID，拒绝错 issuer、scope、writer、重复 ref 和私密字段。更新 kind 契约和术语，覆盖本机及副本读取入口。 |
| UC04 | 建立 owner 私有存储和待复制记录 | UC03、Storage 公共面 | 12–26 | 未加入组织的用户可使用 owner-home；同 owner 多空间读并集、写最小 space id，只读不建空间。并发初次写、写后崩溃、复制失败再恢复，均重获同一 Cell；本人空间的 writer 与 ACL 得到验证。本地已提交与远端已复制分别可查。 |
| UC05 | 接通首登、重登、登出恢复 | UC04 | 16–32 | daemon 只取已提交的 issuer/sub 和当前代次；两种 until 都能恢复。无组织、无 Agent、未安装 Magpie 且设备未就绪时仍有零成员 Cell，改名重登保持 ID，退出后旧操作失效，换账号沿用 home 冲突语义。identity.whoami 继续仅经 IPC 查询调用会话。 |
| UC06 | 登记设备与公开密钥，按设备合并 | UC04、UC05 | 18–36 | 两台设备并发登记后均保留；同代撤销优先，同代不同 key 暂停使用；旧代次重放无效。逐次核验签名用途；私钥留本机，设备成员资格与组织准入分别验证。 |
| UC07 | 在 Messaging 内部按稳定 uid 解析并接入 durable inbox | UC02、UC05 | 14–28 | messaging 持有队列、历史与回执；改名保持同一对话。daemon 根据用户选择从可信目录解析 uid，guest 或重名项保持未解析。本片验证内部 uid 路径，公共收件入口在 UC11 切换并拒绝旧 wire。本机收件不依赖可用推送目标。 |
| UC08 | 跨 host 接收设备与推送交接 | UC06、UC07、D3 | 16–32 | 显式选一台有目标的设备；旧机停收并结清或交接后启用新机。故障注入与真实双 host 分别验证推送后丢回执只查询原操作、不会二次推送；交接未明时本机仍能入队。 |
| UC09 | 旧安装人工切换指南与隔离演练 | UC06、UC07、UC08、D2 | 6–14 | 用受支持操作演练备份、停写、重新配置目标、核对历史与未结回执、确认唯一接收设备和回退。对照 UC01 的 ID、数量和可见性；无法核实的条目留存原备份并标 BLOCKED。交付命令、核对表和演练证据，不编写迁移代码或旧版兼容路径。 |
| UC10 | 准备 Routine 的 uid 通知目标 | UC07、UC09 | 8–20 | 测试从可信 uid 生成规范目标，缺少可信绑定时拒绝生成。生产 Routine 沿用既有目标。在 UC10 单独合入的版本以隔离 daemon 触发升级，验证正确用户收到通知并可查回执。切换前按 UC09 核对旧 escalate_to 和在途回执。 |
| UC11 | 同版切换 Routine 发送与 uid 收件，停止隐式创建 | UC09、UC10、D2、Daemon Request 契约对齐 | 26–46 | 同版启用 UC10 的 PAC 目标和 UC07 的 Messaging 收件入口。一次真实 Routine 升级送达正确 uid，可查回执，旧 wire 被拒，同一操作重试只投一次并返回原回执。切换 restore、旧用户 Agent 的配置与读取入口（含 ps.userAgent、includeUserAgent），同步 MethodSpec、OpenAPI、IPC、CLI、共享 GUI 与 Contract Mock。清洁 home 首登、重启、给自己发消息后，含隐藏项的 registry 零新增 Agent，零默认 routine/PAC 图。 |
| UC12 | 授权方策略、组织段与执行端 | UC06、Org 段与 writer 公共面 | 18–36 | 两 owner 三设备验证受保护段、组织加入/退出、指定接收设备及密文、@members 禁带凭据。同组合续订保留 grantId，撤销后重签获新 ID。暴露端重算准入，接收端仅按来源移除。模型网关分支只交接有效 grant、来源与撤销/到期事实。Provider 线负责两端 Magpie 的 Key 签发、登记与撤下；User Cell 不存模型 Key。 |
| UC13 | 过期、离线撤销与旧快照重放 | UC12、D4 | 10–24 | 区分重联网、收到有效撤销、实际撤下权限三个时点；覆盖乱序、过期、断网后陈旧状态企图扩大准入、七天清理后的旧快照。按 D4 选定证据验证重放不能复活权限。 |
| UC14 | 跨 owner 的参与者空间与 ACL | UC04、UC07、Org/Storage/Messaging 对齐 | 14–30 | messaging 按去重排序的参与者选择 chat space；同集合的不同会话有各自文档。加入第二人保持原私有空间 ACL，验证同组织第三人不可读，并发建立/恢复与退组不丢历史。 |
| UC15 | 删除旧写入路径，实机验收及收口 | UC10、UC11、UC13、UC14 | 14–34 | 清点旧地址生成点、隐藏 agent 特例、旧写入口及调用方；全量复验各片已生效的 AST 规则与反例、Daemon Request 的 M8/A8 公开面及 CLI/GUI 请求和呈现边界。复演无 Agent 首登、旧安装切换、双机收件和三设备撤销。核对术语、指南、适用 skill 和最终 merge SHA。 |

## 12 月 4 日的 dev 合入窗口

按 Allen 在 UC01 #156（评论 `7385837089`） 和 UC02 #157（评论 `7385838420`） 的通知，#155 合入后安排产品改名，最晚北京时间 12 月 4 日 03:00 冻结 dev 合入。以 #152 的实际合入 SHA 为准。跨过窗口的分支先用已合入版本的 `scripts/rename/` 对本分支执行幂等改名，再合并改名后的 dev，核对新 base/head 的增量差异、独审及 CI。已待合并的卡需要改 head 时重新占用在制名额。负责人统一处理合并。

改名后模块迁移顺序为 0 → 6 → 7 → 1–5 → 8–9。cells/user/org 在步骤 5 迁入 `core/domain/cells`；在途分支按对应 AST manifest 重放。步骤 7 后主线计划在 `core/runtime/agent`、`core/edge/adapters/provider` 实现模型绑定。按 #154 的协调留言（评论 `7385839374`） 对照 #97/#135，并继续为 UC03 收集实际实现证据。

## UC03 合入证据

可以先准备零成员 JSON、codec 测试向量、writer 拒绝样本和 Storage Port 接口约定。按 #142 §8.2 步骤 5（`4996472318ea17210040022247edb9c9e76e0220:docs/design/module-structure-target-2026-12-03.md#L199-L214`），新增 user kind 的产品改动须等下表两项实现进入 dev。由 jjkysy 在 UC03 登记各自的实现 PR、dev 合并 SHA 和可复验的路径或测试，再更新状态。

| 代码前置 | 实现落点与核对方法 | dev@49964723 的合入证据 |
|---|---|---|
| 原生凭据退役 | 按 #97 核对旧 `identity/impl/agents/home/native_imports` 的运行时读取、按 Agent 保存登录材料的入口和相关启动测试；Provider 登录由 Magpie 适配器接管。 | 待补实现 PR / 合并 SHA。该版仍发布 `agent.provider.login`。目录搬迁后的 [原生凭据启动入口](../../../src/mobe/core/runtime/agent/home/native_imports/launch.py) 在 `47797646` 仍可核对。 |
| 模型连接按新方向完成或重做 | 按 #97 §1 第 15 项和 #71 的处置表对照 #84–86 的替代实现。核对绑定只引用目标模型配置、模型 Key 由 Magpie 管理，以及旧连接写入口的退役证据。绑定与 Provider 适配器的目录搬迁另按步骤 7 排期。 | 待补替代 PR / 合并 SHA。该版仍发布 `agent.secret.provider-configure`，#84、#85、#86 保持冻结。 |

以上现状见该版公开方法（`4996472318ea17210040022247edb9c9e76e0220:contract/daemon-request/openapi.json`）和 #97 已合入的设计（`8467a31e8cfbc9b28f02d66e5b60aac92019e2cb`）。上述顺序约束产品代码合入。UC05 的运行验收仍包括未安装 Magpie 的首登。

## 待裁定与跨线接口

| 项 | #147 工作前提 | 谁确认、阻塞哪一步 |
|---|---|---|
| D1 | 首版单一受信 issuer，以受信原始 sub 派生 uid。 | jjkysy 与身份接口负责人定案后冻结 UC03 的 wire；多 issuer 方案须同时解决地址碰撞。 |
| D2 | 用人工指南完成配置、队列、历史和回执核对后，退役每 host 隐藏用户 Agent。 | jjkysy 与 Messaging 接口负责人在 UC09/11 前定案，记录取代旧约定和停收/回退条件。 |
| D3 | 首版显式指定一台远端接收设备；交接未知暂停跨 owner 推送。 | 2026-12-05 jjkysy 确认沿用既有 PR 决议。交接未确认或旧机仍有未知回执时，本机继续入队，暂停跨设备推送。重试只查询原操作；旧机停收并结清或完成交接后，按期望修订启用新机。#143 负责人意见（评论 `7378962537`） · [#147 投递设计](architecture-and-implementation.md) |
| D4 | yaosh 于 12 月 6 日确认：长期离线设备重连后，只要不能证实当前授权有效且成员资格仍有效，就仅暂停受影响的授权，即使权威方暂时不可达。联网、旧快照和本机 CAS 回执都不能单独恢复准入。 | 产品取舍已定。User、Org、Storage 仍须对齐可信来源、新鲜度证据与两份修订的配对，在 UC13 验证七天清理后重放旧快照仍不恢复权限，且不影响其他有效授权。见 #144 评论 `7459783201`。 |

按 Allen 的交接 #147（评论 `7380078055`），D1–D3 由 jjkysy 与上述接口负责人定案。已合入的 #142 确定包名 `core`、user kind 薄声明、Engine 承载和 M1–M8。按 #145 的 AST 搬迁设计 拆分机械搬迁和行为变更。UC03/04 同时对齐 cells 和 Storage Port 的公共类型、空间和 writer 校验。#144 对齐组织准入、授权段与空间；#70 和 #60 核对方法覆盖、旧入口及生成物。按实际受影响的接口协调合入顺序。#127 承接普通 Agent 生命周期和 PAC routine。模型绑定归 core/runtime/agent，User Cell 不消费模型 Key 或原生凭据。Teleport 的 User Cell 验收只核对目标侧代表用户的设备及授权。

## 执行记录

实施进度统一写入本机 Kanban 的 `user-cell` 项目，按 UC 编号查找实施卡，按 D 编号查找决策卡。新增或拆分任务时先建卡并登记依赖，再同步本计划的范围与验收归属。#147 的 PLAN 卡记录计划通过、进度页发布与最终合入。

开工时用 `kanban claim` 领卡，获得实现 PR 后用 `kanban edit --artifact` 登记链接。用 `kanban check` 更新验收清单，用 `kanban note` 记固定 base/head/tree、实际文件数、测试、独立审核和 CI 的结论、链接与未测范围。等待上游时在卡内说明原因，确需暂停用 `park`，恢复用 `unpark`。实现或等价替代进入 dev 后登记合并 SHA、勾完验收并用 `archive` 归档。开发负责人将关键决策、合入证据及最终汇总回填 #147。每个子 PR 反链 #147。

在实施卡用 `--artifact` 关联 GitHub PR。记录评审注记时写 `本机复核 PASS <完整 head SHA> <证据>` 或 `cc-user-cell-review PASS <完整 head SHA> <证据>`，结论也可以是 FAIL 或 BLOCKED。网页按当前 40 位 head 匹配，换提交后显示待重审。云上检查完成后登记 `CI PASS <完整 head SHA> <运行链接>` 和「待合并」交接。每次 CI 采集标记时间；跳过、失败和缺失检查分别展示。

UC06 提供设备登记记录的验签与合并。新登记、换钥或撤销的权限归 User Cell 的 owner。接入真实 writer 时，daemon 核对已认证 owner 与 home 绑定，User Cell 核对目标设备及操作权限，副本读取核对 owner-home ACL 与实际 writer。UC11 启用公共路径前，从正常入口覆盖其他设备持有效签名仍被拒绝代为换钥和撤销的场景。

### 目录搬迁后的复验（当前批次）

12 月 5 日负责人确认本批按固定提交独审、本机焦点和云端基线对照交接。UC04、UC05 云端新增失败均为 0，额外的 macOS 全量已按要求停止。跨线依赖记录在设计台账，由合并方统筹。最多同时监控两张实施卡，最多三张已交接 PR 等待合并。UC03a 已合并，余下顺序为 #162 → #221 → #227。[内网看板](http://100.79.192.7:18828/user-cell/)

Allen 在 #147（评论 `7400586808`）确认 #163 已合入。#167 调整了 `core/app`，#169 修复部分源码路径测试。本批自 `dev@4779764642ccbb744789298ce808002ca7a9649f` 起，依次复验 #156、#157、#160、#162。负责人随后恢复 UC04、UC05。UC03a 是 #160 的样本与存储约定，#162 的产品测试继续使用这批样本。投递策略和持久消息按 #142 归属 messaging，具体传输归 edge；新增 user kind 归 `core/domain/cells`。#165 的模型端口与 Magpie 启动实现已进入 dev@3954e5c1；Provider 登录与旧原生凭据退役的证据分别核对。

每个实施 PR 记录独立审核的 head、GitHub 实际测试的 base、Actions 运行和 CI 原始结论。对红项比较测试分片的 JUnit 完整用例名（含参数）和 failure/error，核对两个运行的用例范围。静态、打包和 Windows 检查分别核对失败步骤。只在本分支失败的项目需用相同命令对照复测。已证明仅继承基线失败时，在 Kanban 登记 `基线对照 PASS <head> <该次 gate 运行链接> <对比证据链接>`，交接状态为「待合并（基线同红）」。下节绿色记录对应改名后的历史提交。证据按本仓库的 PR 号、评论号、Actions 运行号或 Git 提交定位。在 checkout 内，`gh pr view <PR号> --comments` 可查留言，`gh run view <运行号>` 可查 CI，`git show <提交>` 可查文件变化。

| 切片 | 目录搬迁后的固定提交及证据 |
|---|---|
| UC01 #156 | 已合入 dev，合并提交 `0da33fd83ec02a9766b1b1292cd4896c8710365e`，2026-12-04 08:53 UTC。独审过的实施提交 `12245bcf` 有 7 个测试及文档文件，284 项通过；维护者在合入前同步 dev 的最终 PR head 为 `d4c5f640`。其 gate 原始结论为 FAILURE。Allen 确认（评论 `7406559717`）；最终 CI 运行 `47290622268`。 |
| UC02 #157 | **已合入 dev**，Allen 于 2026-12-04 09:28 UTC 合并，合并提交 `594e05fecd310596986f76537985c180b155c134`。合并确认（评论 `7407402303`）。 合入的 head 为 `5fcbc997`，实际 CI 基线 `f54e122a`。48 个文件变更前后的 blob 与上一轮独审逐一一致，独审和本机复核通过。云端 33,245 → 33,257 项，两边同样 76 红；新增 12 项全部通过，新增失败与缺少基线用例均为 0。13 个 CLI 启动场景及定时器用例通过，静态门同样 56 条过期记录。合并交接（评论 `7407383398`）；固定提交独审（评论 `7407048966`）。 |
| UC03a #160 | Allen 已于 12 月 4 日 10:24 UTC 合入 `dev@e093cb5e`。最终 head `8872282a` 的 4 个变更文件与已独审的 `01e7f9c6` 逐字一致，新 head 本机焦点 58 项通过。首轮多出的 2 个失败在同提交云端第 3 片复跑通过，最终基线及候选同为 78 红，新增 12 项全部通过。原图 11:36 UTC 超时，独立审核人于 13:02 UTC 对最终 head 补报 PASS，58 项通过，4 个文件的 blob 与上轮完全一致。固定提交独审、合并确认、CI 对照分别见评论 `7412290103`、`7408692273`、`7408656172`。 |
| UC03 #162 | 已于 12 月 4 日 17:35 UTC 合入 dev，合并提交 `c2af5a98a226529bdfafb184cce8ca4c98dc31ea`。固定 `f1750bc9` 独审通过。云端实际基线 `3954e5c1`，33,230 → 33,273 项，115 → 114 红，新增红项 0。原第 3 片 OrgFS 用例在原提交云端复跑通过，两树本机分别通过 12 个独立进程和 64 次用例复跑。静态步骤及 56 条过期记录一致。最终 head 本机实跑全量 33,065 项通过；145 个红项在两棵树复跑后同样剩 139 个。确认本 PR 新增测试失败为 0，已交接。见交接评论 `7406858122`。 |
| UC04 #221 | 已于 12 月 5 日 08:55 UTC 合入 dev，合并提交 `889f75564dfb2cb0c3b11cc644382a7b9252539b`。`6817822b` 独审 PASS。开发机焦点 535 通过、2 项基线同红，独审 ACL 与回执 26 通过。基线 33,654 项，候选 33,691 项，四分片第 3 片在同一提交复跑后 6 → 6 红，38 个新增或改名用例全过。新架构下的常驻清单与导入诊断已逐项对照。已交接合并。额外 macOS 全量按负责人决定停止，已记录 23,548 / 33,689 项。工作进程池排空超时已在基线和候选复现。 见交接评论 `7416840150`。 |
| UC05 #227 | 已于 12 月 5 日 12:12 UTC 合入 dev，合并提交 `f42835fa1f9aee5e29944de187bf2c70f377adaa`。`d21f6dcc` 独审 PASS。开发机焦点 815 通过、1 跳过、7 项基线同红。云端 33,654 → 33,703 项，6 → 6 红，50 个新增或改名用例全过。首轮新增的 5 项已修复。已交接合并。额外 macOS 全量按负责人决定停止，已记录 23,110 / 33,701 项。两项计时敏感用例均已在基线和候选复现。 见交接评论 `7416841411`。 |
| UC06 #256 | `80cf1237`。已于 12 月 6 日 02:50 UTC 合入 dev，合并提交 `ceefb763c5106a1bc3e775dda6ebc9dbc199bc61`。设备登记共 5 个文件。独审通过，本机焦点 133 项通过，标准 gate 和架构检查通过。 交接评论 `7450124415`；CI 运行 `47539669634`。 |
| UC07 #291 | `aeb1a55a`。已于 12 月 6 日 02:51 UTC 合入 dev，合并提交 `05a2117113fd6f8559251d343886da1206bbaad8`。按 uid 入本机队列共 7 个文件。独审通过，修复的 6 个 IPC 用例通过，标准 gate 和架构检查通过。 交接评论 `7450125330`；CI 运行 `47535598080`（第 2 次）。 |
| UC08 #293 | `e1ad2296`。设备请求签名、首次选择的并发重试和围栏已复核。两台实机，隔离 IM 旧机 2 次、新机 1 次，两笔原回执均已查回。 已接收但外部结果未知的请求继续等原回执。已被原设备拒收的新操作可取回签名的未发送结果。 进行固定提交独审和云端检查。 GitHub CI 运行 `47606762049`；架构评估运行 `47606766421`。 |
| UC09 #298 → #322 | #298 合入旧 UC08 分支；#322 于 12 月 6 日 14:59 UTC 把 8 文件差异合入 `dev`，实际提交 `749c61736bc9f30f1458a2e94ee8712d6959be2a`。`ddb9ec3e` 同提交独审与托管 CI 通过；实际合入树的 78 项焦点通过，含 8 项隔离迁移演练。真实旧安装、IM、双物理机及 UC11 生产入口不在验收范围。GitHub 未记录正式 Approve。卡已 4/4 归档。独审与 CI 见 #322 评论 `7459345439`；合入复验见 `7459507918`。 |
| UC10 #325 | 固定 `f50d3fd4`，增量 5 文件，独审和 CI 通过，待 yaosh 手动合并。已在实际 UC09 合入树试合并验证；不改变生产发送。交接见 #325 评论 `7458490080`；正式 GitHub 审批仍待核实。 |
| UC11 旧 #332 归档 | #402 为公开收件切换的主 PR。旧 #332 的 9 个提交全部已移植：`git range-diff 1e91582f..e1c63409 dcecba08..44e87981` 可逐一对照，其中 6 个补丁相同，3 个适配接收设备接口。原 50 个变更路径中 40 个在两个 head 的文件内容相同。#332 已留言关闭（评论 `7502427199`），GitHub 的 mergedAt 为空；UC11 原卡的 artifact 和派生页已指向 #402。 |
| UC11 测试前置 #357 → dev | `0b514c0a`：旧安装冷输入、原回执和回退演练。同提交独审通过（#357 评论 `7470684271`），GitHub 四个 pytest 分片、gate、architecture-review 均通过。已去 Draft，等待非作者 CODEOWNER 审批。 |
| UC11 接收端 #370 → #357 分支 | `dcecba08` 的接收设备准入与围栏独审、pytest 和 gate 通过。架构评估 `47767367624` 要求分开评审规范与实现；规范在本 WIP 的 `contract/identity/user-cell.md` 单独审查。新提交 `a75af27b` 与上次审核的产品源码及测试逐字相同，增量为 10 文件 +373/−41。本机 cells/user 及升级共 85 项通过。同提交 CC 独审通过：准入 8、handoff 21、user cells 74、升级 11。四个 pytest 分片、static、pr-hygiene、gate 和架构评审均通过。已转 Ready for review，GitHub 回读 isDraft=false。等待轮到该层时核对目标分支并取得正式审批。[CI](https://github.com/Hyprial/mobe/actions/runs/47965567591) · [架构评审](https://github.com/Hyprial/mobe/actions/runs/47968124279) |
| UC11 公开入口 #402 的早期审查 | `44e87981` 的 conversations 本机 816 项通过。托管 gate `47920669141` 的四个 pytest 分片失败，架构评估 `47923879566` 实测手写差异 278,310 字符，上限 110,000。待验收公开发送与 Routine 原回执、重试去重、旧地址拒绝、首次登录及重启零隐式 Agent/图、旧读取面和 GUI/请求契约。每层落地前复核目标为 dev，最终由 yaosh 手动合并。 |
| UC12 #328 / UC13 | #328 独立面向 `dev`，两位 owner、三个隔离 home 的测试不代替真实多机和 Org writer 验收。UC13 待 UC12 与 D4 的撤销或快照新鲜度证明。测试范围见 #328 评论 `7458944043`；Org 接口答复见 `7459898672`。 |


### UC12–UC15 的交付顺序（12 月 8 日更新）

负责人指定 UC12 → UC13 → UC14 → UC15 作为同一组 stacked PR 交付。UC12 继续使用 #328；UC13、UC14、UC15 的 PR 在有可验证增量后分别指向前一层。UC14 的产品依赖仍按上表，栈顺序用于集成和审核。#147 最后收齐合入 SHA 与验收证据。各片固定 head 和直接 base，分别记录开发测试、CC 独审、托管检查及实机边界，负责人手动合入。实施节点使用 Pi 的 `deepseek-flash`，独审由 `cc-user-cell-review` 承担。运行记录为 `wf-cf52df9c9609408b86e47012c0a7571b`。

12 月 9 日，负责人改由 codex-user-cell 直接实施，独审继续交 cc-user-cell-review。GitHub 原生 Stack #491 已按下表顺序读回，每层直接基于前一层的 head。

| 实施 PR | 提交 | 本次验证与剩余验收 |
|---|---|---|
| [UC12 #328](https://github.com/Hyprial/mobe/pull/328) | `66f72dac3` | 修复托管第二分片读取 daemon.ready 的时序，两项真实 daemon 测试通过。普通成员凭据兑现、席位和 personal writer 仍依赖 Org 接口。 |
| [UC13 #485](https://github.com/Hyprial/mobe/pull/485) | `71cdc132e` | 目录读取失败后只保留未到期的缓存授权，163 项通过。D4 的授权与成员两份新鲜修订仍待集成。 |
| [UC14 #494](https://github.com/Hyprial/mobe/pull/494) | `56e6f4bd9` | 查询已有空间时核对参与者与实际成员，17 项通过。跨 owner 创建、共享文档写入、恢复及退出的整体验收待完成。 |
| [UC15 #495](https://github.com/Hyprial/mobe/pull/495) | `749014224` | 固定本提交的隔离 daemon E2E-009 首启、重复 init、重启和退役入口 4/4 通过，检查持久库无默认 Routine 和 PAC 图。架构与场景测试 794 项通过，旧安装、跨 owner 和两 owner 设备夹具 30 项通过。后续提交见下。 |

12 月 9 日进展。UC12 `66f72dac3` 的四个 pytest 分片、架构和 Gate 均已通过，失败作业在[第二次尝试](https://github.com/Hyprial/mobe/actions/runs/48198905980/attempts/2)通过。UC13 `b1bea42a8` 补验错过七天清理后唯一的撤销事件，以及另一来源经 service.connect 继续监听，已通过增量独审。UC14 `6da2d7b2d` 在独立 OrgFS 副本上验证两名 owner 分别写入，重启后两份会话独立恢复，同团队第三人被拒绝，相关测试 162 项通过。生产邀请与成员解析仍待对齐。UC15 `9122becbc` 移除隐藏 Agent 创建、后台重试、旧显示名本地注册，历史安装改由显式测试数据覆盖。实施提交 274 项通过、1 项跳过，当前提交真实 daemon E2E-009 四项通过，双物理机交接恢复两条原回执。UC12 普通成员 writer 与 UC13 重放需要 Org 的可信席位、对象与对应修订。

UC12 `66f72dac3`、UC13 `71cdc132e` 均获 CC 增量独审通过，UC13 服务授权复验 602 passed。UC15 `ad71525bc` 删除显示名占位回执写入及其内存队列，user_agent 与 UID 回执 214 passed。E2E-009 在本 head 独立 editable 安装上再验 4/4。开发机和云测试主机使用校验过的本提交源归档完成交接，旧设备推送两次、新设备一次，两条原回执均可恢复。传输使用 SSH 转发的 Zenoh，外部适配器为隔离夹具；真实外部 IM 仍缺独立测试租户。上述结果未覆盖普通成员 writer 或 D4 旧快照重放。UC08 的 CI 和合入证据已补登，UC07–11 五张卡均已归档。


### UC11 拆分决定（12 月 8 日）

这次切换可用一次 Routine 告警验收。告警落到登录账号的稳定 UID；Mac 与另一台已登录设备中，只有选定的设备向外部 IM 推送；它推送后若在写回执前断线，重试取回同一操作的结果。没有已确认接收设备时，本机照常收件并暂停外推。首登和重启都不再为这个人创建隐藏 Agent。

原估算为 26–46 个文件。联调时发现三个早先分别验证过的部分在公开路径上还缺连接：旧安装和原回执、可信设备名册与首次配对、Routine 生产方与 Messaging 收件方。设备部分复用 UC06 的登记及 UC08 的交接能力，补上由当前 operator 确认设备、其他 home 核验同一记录、实际投递端执行选择的路径。UC12 仍交付授权，UC13 仍交付撤销与过期，UC14 仍交付参与者空间与 ACL，UC15 清理旧写入并做整线验收。它们的范围和文件估算见上表。

**已合入 dev 的顺序**　#357 `85f19371` → #370 `4f4977e6` → #433 `dbbe29c4` → #434 `db69bfc7` → #438 `55d63307` → #444 `7d732763` → #445 `c1d82056` → #446 `78969cf5` → #447 `ab4b8251` → #451 `e52026a9`。#447 接上首次选择设备后的监听与原回执查询。#451 仅迁移 21 个测试文件。基线更新前后完整补丁 SHA-256 同为 `a891c357d01b3cf5baa123e8a4ef1f600e9752607c0fea6dc23a230a1c3b057c`。旧头 `50c9d5f1` 四个 pytest 分片和 gate 均通过；yaosh 于 12 月 8 日 10:23 UTC 手动合并新头 `1cdf8892`。[签名投递](https://github.com/Hyprial/mobe/pull/447) · [测试迁移](https://github.com/Hyprial/mobe/pull/451)

**剩余 PR 的合并顺序（12 月 8 日）**　#459 已进入 dev。#460、#462 已分别合入 dev 的 `95306086`、`a20dcad3`。GitHub 原生 Stack #473 的 #464 已合入 dev（`d22951ef`）。#467 已合入 dev（`9974eeac`）。#470、#472 已依次合入 dev（`2f1002d2`、`08ebc3da`），#402 最终合入 dev（`2f9c2741`）。#402 仍是 UC11 的唯一整体验收入口。旧 #332 已关闭。规范五文件在 WIP #147，依第 5 项收齐各 UC 证据后单独合入 dev。[#460](https://github.com/Hyprial/mobe/pull/460) · [#462](https://github.com/Hyprial/mobe/pull/462) · [#402](https://github.com/Hyprial/mobe/pull/402)

| PR 与当前提交 | 实施和验证 |
| --- | --- |
| #459 合入 dev | 12 月 8 日 11:16:44 UTC 合入，merge SHA `1a9047406a93770c20814d72b78acb3f5a02b2ca`。合入树与提交 `b52557ea`、独审提交 `365eebcf` 完全相同。CC 组合焦点 2,110 项通过、1 项平台跳过；最后提交四个 pytest 分片、Windows、gate 通过。[合入 PR](https://github.com/Hyprial/mobe/pull/459) |
| #460 `26d460b7` | 旧安装的群回复用一次显式目录请求解析提及，targets 查询没有写入副作用。持久工作流按原创建者恢复，FirstRun 覆盖两种已装发送人。旧 pytest 第四分片暴露的请求架构问题已复现并修复，修复分项验证 793 项、真实 GUI 环回 3 项，组合提交焦点 95 项通过。相对 #459 有 32 个路径，估算 70,484 字符。GitHub 自动换基至 dev，前后代码树相同，完整补丁 SHA-256 为 `9976e4c462d8cc6e5dcd7041694bed54e0a41b6f4fcf79ebc56e7c8314168896`。当前提交已退出草稿。CC 在该提交复验 IPC 架构 27 项通过，GitHub 四个 pytest 分片、Windows、gate 与托管架构检查均已通过，负责人已于 12:05 UTC 合入 dev。[独审](https://github.com/Hyprial/mobe/pull/460#issuecomment-7515370763) · [托管架构检查](https://github.com/Hyprial/mobe/actions/runs/48050931721) |
| #462 `99fac622` | 已配对的接收端核验签名，旧显示名广播不能重新激活旧 IM 路径；已安装且未配对的 home 保留升级前行为。相对 #460 共 9 个路径、63,845 字符。上一提交清单、接收端和旧安装共 89 项通过。当前提交用实际损坏的配对记录验证旧入口拒绝请求，网关调用次数保持一次。CC 在当前提交独立复跑接收端 21 项并通过，原生模块已核验。负责人已于 12:06 UTC 合入 dev，四个 pytest 分片、gate、静态、PR 卫生与托管架构检查通过。[检查记录](https://github.com/Hyprial/mobe/pull/462#issuecomment-7516129575) · [接收端 PR](https://github.com/Hyprial/mobe/pull/462) |
| #464 `a69a42ac` | 已换基至 dev；相对直接父层的完整补丁与已审头 `533d004b` 字节相同，SHA-256 为 `fe980b22d0a3d74b24bfa0c6e02976c74d7cbae5dcba3d9f3983c344c04aee6e`。 迁移 11 个旧安装与投递测试文件，手写差异 107,178 字符。切换前验证旧公开地址及内部 UID，切换后以同组输入断言旧地址拒绝与原回执恢复。把两个版本的断言互换会失败。真实 CLI attach 两项通过，开发组合 245 项通过，CC 在当前提交独审 162 项通过。四个 pytest 分片、gate 和架构检查均已通过，待负责人审核合并。[托管 gate](https://github.com/Hyprial/mobe/actions/runs/48056237129) · [独审记录](https://github.com/Hyprial/mobe/pull/464#issuecomment-7516492349) · [测试迁移](https://github.com/Hyprial/mobe/pull/464) |
| #467 `6c41f5c8` | 本机 UID 收件在读取附件前复核接收者，目录可独立读取绑定 UID。复用旧库时原回执保持一致，网关无重复发送。17 个路径，手写差异 79,468 字符。开发组合 584 项通过、1 项文件系统跳过，CC 在新基线独审 176 项通过、1 项文件系统跳过，重新生成的 GUI 客户端保留全部 127 个 API 路径，已退出草稿。旧提交第三分片重试仍出现 KP-199，架构门计入 185,457 字符。同步 dev 后，17 文件补丁与已审补丁字节一致，待新提交托管检查。[运行](https://github.com/Hyprial/mobe/actions/runs/48057283944) [独审记录](https://github.com/Hyprial/mobe/pull/467#issuecomment-7516688972) · [准入 PR](https://github.com/Hyprial/mobe/pull/467) |
| #470 `40c69703` | 12 个测试文件和一个隔离 runner 固定旧安装行为。未来规则归 #147，生产切换归 #402。原失败用例等待异步退出状态发布后再断言，115 项通过。CC 对本提交独审通过，托管 gate 和架构检查通过，已合入 dev（`2f1002d2`）。[修复与验证](https://github.com/Hyprial/mobe/pull/470#issuecomment-7519089604) |
| #472 `b2a8c60f` | 17 文件的旧安装回执测试在修订后的 #470 基线上 269 项通过。CC 对本提交独审通过，托管 gate 和架构检查通过，已合入 dev（`08ebc3da`）。[PR](https://github.com/Hyprial/mobe/pull/472) |
| #402 `084df90c` | 已解决与 dev 的合并冲突，目标基线 `08ebc3da`。62 路径，手写差异 108,865 字符。投递焦点 130 项、E2E 影响及契约影响检查通过。CC 已复核投递补丁、上游改动及五份生成物，520 项通过、1 项平台跳过。GitHub 补丁按仓库算法实测 108,865 字符，托管架构检查已接受作者说明，15 项检查全绿，负责人于 15:10:47 UTC 合入 dev（`2f9c2741`，与独审树相同）（[架构检查](https://github.com/Hyprial/mobe/actions/runs/48089901219)）。[复核记录](https://github.com/Hyprial/mobe/pull/402#issuecomment-7520733333)。真实外部 IM 缺授权测试租户。[验证记录](https://github.com/Hyprial/mobe/pull/402#issuecomment-7520563289) |

UC15 按任务书清理退役入口剩余的内部写入及调用方并复演整线。真实外部 IM 缺获授权的独立测试租户。

#438 在 `d5822fd2` 已通过独审和托管架构评审，已退出草稿，父分支仍为 #434。设备登记、首次配对、选举交接和签名投递四层已有实现与独立实测。#444 与 #445 的托管检查发现暂不可用时使用了通用异常，修复后分别复测 145、170 项，#446 和 #447 随父层更新后为 183、283 项通过。#445 的签名向导另有一次 CI 失败，本机在原提交和绿基线分别复跑两项均通过，云端结果待核。#402 仍为唯一整体验收。[历史读取](https://github.com/Hyprial/mobe/pull/438#issuecomment-7508749140) · [#444 失败分片](https://github.com/Hyprial/mobe/actions/runs/48003530377/job/147264318564) · [#445 失败分片](https://github.com/Hyprial/mobe/actions/runs/48003529859/job/147264308627)

相对 #370 `a75af27b`，本地快照 `0d2e3cf6` 共 105 个文件。门禁排除 4 个生成文件，按包含上下文和 JSON 转义的补丁估算为 **405,612 字符**。手写文件新增 1,677 行、删除 2,291 行，净减 614 行。其中 60 个测试文件占字符数的 62%（+1,201/−1,532），28 个产品源码文件占 22%（+339/−615）。主要改动是把旧地址和隐藏 Agent 的投递断言迁到稳定 UID，验证原回执、重试、重启和设备选择。远端 `44e87981` 对当时父层的托管实测为 278,310 字符。[架构检查](https://github.com/Hyprial/mobe/actions/runs/47923879566)

12 月 8 日 #402 已推到 `0894674472339d9e96c4b6d9d2d8ec5f43b99096`，涵盖公开发送、跨 home 的会话与原回执、隐藏 Agent 的读取面、FirstRun 和 PAC 创建人。上轮 CI 报红的 18 个文件在本机复跑共 200 项通过，golden 28 项通过。隔离 daemon 实际运行 Routine，将通知投到绑定 UID，发送方按同一消息 ID 查回 `fetched` 和 `ACK_RECEIVED`。本机全量已越过之前的重复测试名收集错误。托管运行与该提交的整片独审待核。[CI](https://github.com/Hyprial/mobe/actions/runs/47968774994)

| 12 月 8 日复核对象 | 实测与待办 |
|---|---|
| #402 `0003f61fe04f87236b1cfa0c719e727c58b6a52d` | PAC held reminder 在登录绑定丢失后保留，恢复后按原消息 ID 确认。PAC 与 golden 本机 187 项通过。CC 在干净环境重跑 conversations，819 项通过，整片判为 BLOCKED。托管运行有 8 个失败，涉及通知权限夹具、E2E-009 的旧测试桩、CLI 清单与 agent.list 返回字段。[托管运行](https://github.com/Hyprial/mobe/actions/runs/47969749285) |
| #402 `a16f6727444a95870f1e53e48228afa7fdd14c4f` | 已合入内部投递前置，修复上一轮 8 个失败。CLI 清单 24 项、通知 9 项、E2E-009 测试桩 8 项、Agent 字段与旧安装读取 9 项分别通过。真实隔离 daemon 在首次启动、重复启动、重启后均无隐藏 Agent，旧命令拒绝正常，E2E-009 四步通过。本提交托管 static 和 pr-hygiene 已通过。整片仍待各分片及架构门、独审与设备操作授权实测。[新托管运行](https://github.com/Hyprial/mobe/actions/runs/47973471128) |
| 前置分支 `0653278b106b918d3e579d9dafec08e63b81f8a2` | 父层 #370 `a75af27b`，17 文件 +756/−61。内部 UID 回执从真实 SQLite 恢复，覆盖发送中断、并发重试与附件路由变化；owner-home 记录校验 writer 和显式操作授权。公开收件和 Routine 同版切换留在 #402。建 Draft 的业务 GitHub 身份收到 `createPullRequest` 权限错误，尚无 PR 号。[分支差异](https://github.com/Hyprial/mobe/compare/refactor%2Fuc11-copy-admission...fix%2Fuc11-durable-delivery) |
| 内部投递前置 `54f7f21162170423c95febf8c56ece96ec398b0a` | CC 在父提交 `0653278b` 复核了签名交接、持久回执和设备更换期间附件停投，conversations 836 项通过。#402 在 `a16f6727` 的托管分片 2 暴露出设备记录模块漏登 resident 清单，造成两个测试失败。当前前置补了一条归属记录，清单和登录边界共 80 项通过。[失败分片](https://github.com/Hyprial/mobe/actions/runs/47973471128/job/147165026733) |
| 回复恢复前置 `1c1046e5f26d3fbcf4eac2bff371cc6d555f6bf0` | 接续内部投递前置。按原发送者和消息号入队并恢复回执，在绑定丢失时保留待办，恢复旧安装的 FirstRun 回复，防止同名重建的 Agent 收到原提醒。代码提交 `5c864366` 已交 CC，当前提交另外合入 resident 清单修正。两层合计超过单 PR 的 110,000 字符预算。[分支差异](https://github.com/Hyprial/mobe/compare/fix%2Fuc11-durable-delivery...fix%2Fuc11-reply-recovery) |
| 唯一验收 PR #402 `434e29f0affe0f66e4bcb322666b1b6ae5d6265e` | 已纳入以上两层并覆盖两台设备上的旧 Agent 地址拒绝。公开收件、旧地址与 resident 清单、登录边界的组合复测 104 项通过。上一个提交已在开发机与独立 Linux 云机完成签名交接和两条原回执恢复，IM 使用隔离适配器。[双机记录](../../notes/user-cell/uc11-two-host-a16f6727.md) · [验收 PR](https://github.com/Hyprial/mobe/pull/402) |
| #433 持久投递 | `54f7f211` CC 复核通过，托管四个 pytest 分片和 gate 通过，架构评估要求修复设备记录的分层及绑定中断后的回执结算。两项均已修复并合至 `1016e37b`，设备历史、UID 收件和原生清单组合测试 855 项通过，新提交已推送并交独审。[托管架构评估](https://github.com/Hyprial/mobe/actions/runs/47981164742) |
| #434 回复恢复 | `23c3ea9a` 的 CC 和托管 CI 都发现新 UID 模块漏登 resident 清单。修复 `b46a07c7` 已推送，本机相邻用例 128 项通过；CC 重跑原生清单 732 项、conversations 850 项通过。#433、#434 与 #402 在下条记录所列提交的 Linux 登录和启动测试均为 58 项通过。[Linux 复测](../../notes/user-cell/uc11-linux-onboarding-2026-12-08.md) |
| #402 `bf8e1cd8` | 已纳入 #434 的 PAC 身份恢复。PAC 提醒、工作流和用户收件组合 195 项通过。真实外部 IM 缺独立授权测试应用及目标，登记 BLOCKED。双机签名交接记录对应 `a16f6727`。[验收](https://github.com/Hyprial/mobe/pull/402) |
| #433 `1016e37b` | 设备历史领域与存储已分层。绑定在预占之后失效时，保留原投递并按同一消息号重试。CC 同提交复核通过，焦点 135 项、会话 837 项、原生清单 732 项通过。macOS 上 4 项登录测试仍需 Linux 证据。托管 CI 尚在运行。[PR](https://github.com/Hyprial/mobe/pull/433) |
| #434 `887475f5` | 已接上 #433 的新提交，重叠范围本机复跑 112 项通过。上次对 `b46a07c7` 的独审单独记录。等待本提交独审与托管 CI。[PR](https://github.com/Hyprial/mobe/pull/434) |
| #438 `d19b83ca` | 以 #434 为父层，保留公开切换前的行为。本机 285 项通过，托管 static 和 pr-hygiene 通过。历史读取、附件准入与中继原回执须在本提交独审。[PR](https://github.com/Hyprial/mobe/pull/438) |
| #402 `627c959a` | 已接上 #438。修复本地收件和工作流通知重复唤醒的问题，组合提交 `57272aaa` 本机 323 项通过。最新提交的整片独审、CI、首次设备配对及外部投递验收仍待完成。真实外部 IM 仍缺授权测试应用及目标。[PR](https://github.com/Hyprial/mobe/pull/402) |
| #433 `1016e37b` | 四个 CI 分片中，第四片首次失败于 sidecar 关联回复超时。同提交本机对应两例通过，已重跑失败的托管分片。[CI](https://github.com/Hyprial/mobe/actions/runs/47983949410) |
| #434 `887475f5` | 独审焦点 201、全会话 851、原生清单 734 项通过。托管四个 pytest 分片、gate 和架构评审通过，已退出草稿。[PR 记录](https://github.com/Hyprial/mobe/pull/434#issuecomment-7507713010) |
| #438 `d5822fd2` | 恢复父层公开的显式列表查询；在 #402 统一退役。旧安装样本及同一主体改名后的回复恢复已并入。相关测试 71 项通过；扩大本机范围后 788 项通过，两项交接测试报私有终端不可用。此前 CC 对 d19b83ca 的 478 项焦点和 E2E-009 结论留在该提交。本次独审和托管 CI 已启动。[CI](https://github.com/Hyprial/mobe/actions/runs/47999838579) |
| #402 `f85d796c` | 已推送首次设备配对与签名交接修复。指定设备上确认一次，其他 home 核验同一份配对记录；记录缺失或无法核验时，登录和本地收件可用，外部推送暂停。在本提交重跑设备、升级及 E2E-009 单元，164 项通过。上一提交 627c959a 有四个 CI 分片失败，托管架构估算 539,821 字符。新提交的整片独审与托管 CI 已派，继续按上限整理前置层。[记录](https://github.com/Hyprial/mobe/pull/402#issuecomment-7507928462) · [CI](https://github.com/Hyprial/mobe/actions/runs/48000179129) |
| #433 `1016e37b` | 同一提交重跑后四个分片、gate 和架构评审全部通过，已退出草稿。[验证与结果](https://github.com/Hyprial/mobe/pull/433#issuecomment-7508044774) |
| #438 `d5822fd2` | CC 独审通过，焦点 499 项、原生清单 734 项、隔离 E2E-009 四步及 Routine 回执通过。托管四个分片及 gate 通过。架构评审要求说明旧回执选择条件的兼容范围、当前绑定 UID 的历史读取权限、既有交接日志的操作身份。仍为草稿。[独审](https://github.com/Hyprial/mobe/pull/438#issuecomment-7508001039) · [架构意见](https://github.com/Hyprial/mobe/actions/runs/48002749338) |
| #444 `aa9dd21a` | CC 在前两次提交均复现写操作错误标为可安全重试。已修复写操作的重试和幂等声明，契约 34 项、登记与安装 361 项通过。同提交独审与 CI 在跑。[修复](https://github.com/Hyprial/mobe/pull/444#issuecomment-7508467655) |
| #445 `10eb58f2` | 已包含 #444 的重试修复，配对、CLI 和契约共 112 项通过。独审、托管 CI 和正式审批分别跟踪。[PR](https://github.com/Hyprial/mobe/pull/445) |
| #402 `b84c7210` | 基于 #445，整体验收仍受阻。此前 `f85d796c` 的逐项独审通过，整片未通过。新提交的配对、选择和 IPC 契约 48 项通过。本机测得 141 个变更路径，排除生成文件后的差异 600,239 字符，上限 110,000。真实外部 IM 缺独立测试租户。两进程实测与旧提交的双机证据分别保留。[验证与未测范围](https://github.com/Hyprial/mobe/pull/402#issuecomment-7508466702) |
| #444 `aa9dd21a`、#445 `10eb58f2` | 两次重试契约失败已修复并逐层重新独审。#444 焦点与安装 493 项通过。#445 配对与契约 104 项、原生清单 738 项通过，两个 OrgFS 副本核验了同一配对记录。开发侧两套隔离 daemon 通过公开 CLI 核对错误指纹、未确认拒绝、配对及重启。托管门禁跟踪各自提交。[登记](https://github.com/Hyprial/mobe/pull/444) · [配对](https://github.com/Hyprial/mobe/pull/445) |
| #446 `d3b0a8b9` | 从 #402 提取多数签票、签名交接与重启时的修订核验。25 个文件、85,608 字符，本机设备、IPC、CLI、升级与原生清单共 933 项通过。已派独审并触发 CI。[PR](https://github.com/Hyprial/mobe/pull/446) |
| #447 `aeb43418` | 从 #402 提取接收服务启动与原回执恢复。25 个文件、92,347 字符，选择前暂停外推，选择后推送一次并可取原回执。组合测试 280 项通过，已派独审并触发 CI。[PR](https://github.com/Hyprial/mobe/pull/447) |
| #402 `f0536ab6` | 直接父层为 #447，组合 264 项通过。相对父层 114 个变更路径，增加 1,579 行，删除 3,381 行。排除生成物后手写差异 451,300 字符，上限 110,000。其中 68 个测试文件占约 64%。剩余工作限定为公开 UID/Routine 同版切换、旧地址与隐藏 Agent 退役，以及这两项对应的升级和契约验证。整片独审、CI、架构门和正式审批分别登记。外部 IM 实测仍缺授权测试租户。[PR](https://github.com/Hyprial/mobe/pull/402) |
| #434 `0a567840`、#438 `62233b5f` | 两层都已纳入 dev 的受保护存储端口。#434 回复与 PAC 恢复通过独审，本机 360 项通过。#438 旧记录读取与原回执通过独审，本机全 conversations 及升级共 870 项通过。[#434 独审](https://github.com/Hyprial/mobe/pull/434#issuecomment-7509417013) · [#438 独审](https://github.com/Hyprial/mobe/pull/438#issuecomment-7509544079) |
| #444 `69ace073` | 本机 346 项通过。CC 在 #438 之上复核本机设备登记、写操作重试契约和原回执查询，焦点 548、resident 748、OrgFS 25、登录 9 项通过。[独审记录](https://github.com/Hyprial/mobe/pull/444#issuecomment-7509719183) |
| #445 `e6c78b76` | 首次配对通过独审。两份 OrgFS 副本验证同一签名和撤销记录，147 项焦点、784 项相邻测试通过。本机 370 项通过。[独审记录](https://github.com/Hyprial/mobe/pull/445#issuecomment-7509764876) |
| #446 `3b789204` | CC 验证指定设备签票、A→B→A 交接、重启后的原回执及错误修订拒绝，166 项焦点通过。本机 383 项通过。[独审记录](https://github.com/Hyprial/mobe/pull/446#issuecomment-7509981895) |
| #447 `0e4807ad` | 签名投递独审通过。未配对的两台设备保持静默，已选中设备推送一次，重启或丢回复后取回原回执。CC 焦点 220，selected copy 与路由 27；本机 424 项。独审使用本机环回传输，无外部 IM 或双物理机。[独审记录](https://github.com/Hyprial/mobe/pull/447#issuecomment-7510121261) |
| #444 `69ace073` | CI 重跑后四个分片和 gate 通过。架构评审要求明确设备审批账本的领域归属，以及同一主体重新登录后历史登记和撤销的有效性。[CI](https://github.com/Hyprial/mobe/actions/runs/48009379312) · [架构意见](https://github.com/Hyprial/mobe/actions/runs/48014964756) |
| #445 `492708b2` | 补充首次配对及指纹术语。扫描器现在覆盖注入的 OrgFS 协议在存储包内的第三种实现；新增回归先失败，修复后 15 项通过，扫描无新增、缺失或过期项。本提交已交 CC。[修复与验证](https://github.com/Hyprial/mobe/pull/445#issuecomment-7510490600) |
| #447 `59724c2c` | 修复关停步骤分类与未接原回执的测试夹具。开发复现两项失败，修复后 64 项通过。CC 单层通过，验证 UID 路径无法查询原回执时推送次数为零，能查且确无回执时仅推一次。[独审与复测](https://github.com/Hyprial/mobe/pull/447#issuecomment-7510492108) |
| #445 `55b1dae8` | CC 独审通过，两份 OrgFS 副本核验配对历史，新写入要求本机审批。开发复测 106 项。[复核](https://github.com/Hyprial/mobe/pull/445#issuecomment-7511175997) |
| #446 `33bf2b01` | CC 独审通过，设备 A→B→A 三次选择、重启原回执和旧代次拒绝均通过，短 TMPDIR 焦点 1,438 项。[PR](https://github.com/Hyprial/mobe/pull/446) |
| #447 `c07c9dfa` | 本机 204 项通过，核对签名回执与接收端准入。[复测](https://github.com/Hyprial/mobe/pull/447#issuecomment-7511179691) |
| #444 `bc5f908c` | 新基线 dev@7c08378f。相比前次仅引入上游 #442 的四个 CI 文件。本机 152 项通过，OpenAPI 与 CLI 生成物复现，自动检查与独审已发起。[验证记录](https://github.com/Hyprial/mobe/pull/444#issuecomment-7512936825) |
| #444 `fa6c1ac3` | #452 合入 dev 后，架构检查发现旧提交 `0d9713ba` 的生成输入已过期，其四个 pytest 分片与 gate 均已通过。新提交纳入 `17a8c900`，产品源码、契约和 GUI 与前次独审提交相同。本机通过 189 项，OpenAPI 和 CLI 清单可重建。CC 独审重建 5,256 条边界账本，架构 123 项、设备和 CLI 契约 109 项通过。已移出 Draft，目标为 dev。四个 pytest 分片与 gate 通过，架构检查报告用于复验的 gate.yml 已被上游 #442 更新。[托管架构结果](https://github.com/Hyprial/mobe/actions/runs/48031889083) · [独审记录](https://github.com/Hyprial/mobe/pull/444#issuecomment-7512639601) |
| #451 `50c9d5f1` | 测试迁移前置，两次提交分别通过 208、97 项测试。CC 独审通过 174 项，GitHub 四个 pytest 分片、gate、架构检查、static 和 pr-hygiene 均已通过。已转 Ready for review，位于 #447 与 #402 之间。[验收记录](https://github.com/Hyprial/mobe/pull/451#issuecomment-7511940123) |
| #402 `a7f69909` 托管结果 | 常规 gate 通过。架构检查按 #451 基线实测手写差异 395,293 字符，上限 110,000，要求拆分。当前仍为 Draft。[架构检查](https://github.com/Hyprial/mobe/actions/runs/48026156720) |
| #402 `a7f69909` | 公开目标和权限焦点 192 项通过。真实隔离 daemon 的 Routine 取回原消息 ACK_RECEIVED，干净 home 首启、重复 init、重启及退役入口 E2E-009 四项通过。架构差异超限，仍在拆分。[实测](https://github.com/Hyprial/mobe/pull/402#issuecomment-7511300975) |
| #445 `e554d563`、#446 `784a8122`、#447 `89747e3d` | 接入 #449。与各自上次独审相比，差异均仅为上游同三个 CI 文件。CC 在新提交上分别通过 107、130、176 项，核对原生模块与对应父层。每项托管结论单独记录。[配对](https://github.com/Hyprial/mobe/pull/445#issuecomment-7511677471) · [选举](https://github.com/Hyprial/mobe/pull/446#issuecomment-7511679939) · [签名投递](https://github.com/Hyprial/mobe/pull/447#issuecomment-7511682082) |
| #451 `50c9d5f1`、#402 `a7f69909` | CC 分别对测试迁移与公开切换做了独审。前者在切换前的产品上 174 项通过。后者的隔离 daemon 复现 E2E-009 四项和 Routine 原回执，公开入口焦点 71 项，变更套件 508 项通过、1 项平台跳过。#402 仍须符合架构差异上限。[迁移证据](https://github.com/Hyprial/mobe/pull/451#issuecomment-7511421617) · [切换证据](https://github.com/Hyprial/mobe/pull/402#issuecomment-7511684170) |
| #402 `9d3f9ddd` 整片独审 | CC 复现 Routine 投到绑定 UID 并收到 ACK、首次和重启零隐藏 Agent、旧地址请求拒绝及旧记录可读。受影响套件 614 项通过，1 项文件系统大小写跳过。真实外部 IM 缺测试租户。保留 #147 的旧地址拒绝与读取入口退役约定；手写差异超限仍阻止验收合并。[整片独审](https://github.com/Hyprial/mobe/pull/402#issuecomment-7510306036) |
| #402 `9d3f9ddd` 托管结果 | 四个 pytest 分片、static、gate 和 PR 正文检查通过。架构门实测手写差异 446,625 字符，上限 110,000，结论 split-required。整体验收仍未交付。[CI](https://github.com/Hyprial/mobe/actions/runs/48009870953) · [架构检查](https://github.com/Hyprial/mobe/actions/runs/48014015836) |
| #402 `9d3f9ddd` | 以 #447 `0e4807ad` 为直接基线，纳入 #357 和 #370 合入后的 dev。1,042 项通过；隔离 daemon 的 Routine 投递到绑定 UID，按原消息 ID 读到 fetched 和 ACK_RECEIVED；真实 E2E-009 四项通过。113 路径 +1,576/−3,378，手写差异估算 450,732，上限 110,000，整片继续在制。 [本轮验收](https://github.com/Hyprial/mobe/pull/402#issuecomment-7509508145) |
| 本机集成 | `08946744` 与 `dev@f830e44f` 试合并处理 3 处冲突，使用 Rust 1.93.1 重新构建 native 模块，隔离契约及真实隔离 daemon 的 Routine 投递、原回执均通过。另在 `0d7b7178` 验证 #402 与上述前置合在一起，焦点 151 项通过，跳过 1 个文件系统大小写用例。两次测试的提交不同。 |

设备审批、首次配对、签票与签名服务的前置层分别验证了当前登录代次、指定设备与签名。生产环境的外部 IM 仍缺授权测试租户。天翼云与开发机已在隔离 home 实测 UC11 签名交接和原回执。最新产品入口及真实外部 IM 的验收状态分别记录。[设备登记评审决定](https://github.com/Hyprial/mobe/pull/256#issuecomment-7441182397) · [UC08 双机原记录](https://github.com/Hyprial/mobe/pull/293#issuecomment-7450292812)

D3 已规定一台接收设备。首次配置仍需核验共同名册的来源。两个隔离 home 用同一个 UID 和相同修订、各自只登记一台不同的设备，实测两边都能用自己的一票选出接收设备。OrgFS 在连通后可传播这两边的记录；已经执行的外部推送无法靠合并撤回。2026-12-08 owner 已确认首次只在选定设备上明确配置一次。其余 home 从该设备取得同一份可验证的配对记录，核验后才可参与选择或交接。尚未配对或已有记录暂时无法验证时，继续登录和本机收件，暂停外部 IM 推送。验收须证明离线新 home 只能保留原消息、无法自行取得推送资格，同时保留零设备登录与本机入队。单独的 #354 规划负责 mobe issuer 的签发与旧账号绑定衔接。


12 月 6 日在 `dev@0cba31eb` 按三种顺序试合四项，最终文件树均为 `ddd701ee`。组合提交 `5309b541` 的静态检查与四个测试分片通过。JUnit 共 34,135 项，失败 0、错误 0、跳过 74。本机 498 项焦点测试及 1 项跨切片入队测试通过。UC06 与 UC07 已合入 dev 并归档。当时的计划顺序是 #293 → #298；实际 dev 落地为 #293 → #322，见上表。组合 CI 运行 `47597166669`。 在两项父 PR 合入前的 `3497f69b` 按三种顺序试合，以及在实际合入后的 `05a21171` 上依序试合剩余两项，最终树均为 `50c10047`。与受测组合相比，只有 #127 的 4 份文档发生变化。

### 产品改名后的复验

#152 已于 12 月 4 日 09:54 +08 合入 `dev@084303fc`。按分支迁移留言 #162（评论 `7398018573`），使用合入版 `scripts/rename` 在各分支重测私有清单、执行改名，再合并改名后的 dev。冲突以 dev 为准，按原切片逐文件核对功能差异、重新校验生成物。每张卡在新 head 独审、分支 CI 及提交总判定均绿后再次交接。本次已推进至 UC06，UC04–UC06 均已完成交接，合并顺序由 Allen 统筹。

| 顺序 | 改名后的 PR 状态 |
|---|---|
| UC01 #156 | `5dae2a7d`，7 文件。独审 284 项通过（评论 `7398914833`）。Lark 失败分片在同一提交复跑后，PR 12/12、提交 SUCCESS。待合并（评论 `7399307892`）。 |
| UC02 #157 | `ddd310d9`，增量 43 文件，对 dev 共 49 文件。独审 355 + 30 项（评论 `7399213574`）。PR 12/12、提交 SUCCESS（运行 `47252430317`）。macOS 全量有 23 个不同的异常节点，逐项串行复跑与 UC01 基线相同。待合并（评论 `7400237202`）。 |
| UC03a #160 | `d15c6fc6`，4 文件。独审 58 项通过（评论 `7399519900`）。运行 `47254991314` 第二次通过，PR 12/12、提交 SUCCESS。待合并。 |
| UC03 #162 | `ae1b4a57`，增量 16 文件，对 dev 共 20 文件。独审复跑 710 + 674 项，实际 codec/reader 17/17（评论 `7400325304`）。PR 12/12、提交 SUCCESS（运行 `47259248817`）。本机全量另行对照，实际合入前补 D1 与步骤 5 两项证据。 |

### 改名前的实施记录

| 实施交接 | 固定提交与证据 | 当时状态 |
|---|---|---|
| UC01 · #156 | `70f985c5`，独审 PASS #156（评论 `7385493968`），CI 第二次 gate（运行 `47153469132`，第 2 次） | 本 PR 的 12 项通过；同一 head 上此前失败的另一运行第 3 次通过（运行 `47156929116`，第 3 次），GitHub 提交总判定为 SUCCESS（26 项上下文），已恢复待合并。 |
| UC02 · #157 | `05af6614`，独审 PASS #157（评论 `7387082197`），CI（运行 `47164761964`），macOS 对照复测 #157（评论 `7387070575`） | 已转正式，当前提交 12/12 通过，待合并。 |
| UC03a · #160 | `3ce2f4f0`，独立基线 `dev@2b9cbf47`，4 文件，58 项本地测试通过。17 组数据及端口约定（`3ce2f4f06ad74c471588daa1a0b3ca5d5f5536ce:docs/design/user-cell/storage-and-codec-vectors.md`） | 独审 PASS #160（评论 `7387323719`），CI 12/12 通过（运行 `47167565745`），待合并。 |
| UC03 · #162 | 基于 #160 的 `3ce2f4f0`，head `af2bdb4d`，增量 15 文件。补上从永久绑定核对 issuer、sub 和 writer 的正常组装入口；5 个回归样本由红转绿，Cell、组装与账号绑定测试 710 项通过，已就新提交送独审。 | WIP 开发与验证按单一受信 issuer 的假设推进。定稿需 D1，合入还需步骤 5 两项前置进入 dev。 |

合入顺序为 #156 → #157 → #160 → UC03 产品片。UC03a 拆自原计划允许先行的准备工作。对 `dev@2b9cbf47` 再核对，原生登录、旧模型配置方法和原生凭据启动路径仍在。D1 及步骤 5 的两项实现证据待齐。三张卡的交接记录 #147（评论 `7387749440`）。实际合入后补记 merge SHA。

## 开发、评审与最后合并

1. 按依赖顺序领卡，每张卡开 Draft/WIP PR。默认每条线最多同时推进两张实施卡。yaosh 于 12 月 6 日对 UC10–UC13 暂时解除两张限制；有真实代码依赖时优先建立 GitHub 原生 Stack，独立变更分别面向 `dev`。逐 PR 独审、CI 和手动合并要求不变。负责人安排见 #147 评论 `7459348416`。仅当 UC10–UC13 逐片满足全部合并条件或已核实合入 `dev`，才把数量例外扩展到 UC14、UC15 的最终验收前 PR；不预领后续卡，不越过逐片依赖。扩围前须在 PR、卡和本台账核对：当前完整 head 的 `cc-user-cell-review` 独审 PASS、所需 GitHub CI 与提交总判定成功、普通留言及行内评审已处理、正式审批和分支保护均已放行。新增阻塞反馈或更换 head 后重新核对，不自动合并。扩围条件见 #147 评论 `7459898798`。默认流程中，前片独审通过、去掉 WIP 等 CI 时可以开下一片。如果两片都还占用名额，先处理已有的 CI、独审或返工。开发、独审、CI 和返工均占一个名额，同一 head 的独审、本 PR 检查及 GitHub 提交总判定（statusCheckRollup）均通过并登记「待合并」后释放名额。负责人统一处理合并，实际合入 dev 后归档。CI 失败且需要改代码时，对新 head 重新独审并核实 CI。每个 PR 列出直接前置、增量评审 base、head 和合并顺序。实现 PR 以 dev 为合并目标以触发 GitHub gate、pr-hygiene 与 Windows 工作流。需要前片代码时固定前片已独审的 head；前片返工或合入后按需更新后片，复核差异、评审和 CI。#147 在所有相关实施 PR 之后合入。
2. 每个实施 PR 在开发自测后固定 base、head、tree、实际 diff 和证据。审核负责人在独立 checkout 给出具体结论和未测范围。修正文档或代码后记录新 SHA，受影响部分重新审核；本地实测、独立审核、GitHub CI 和真实环境验收分别记账。
3. 每次搬动领域代码，同一子 PR 将对应的 M1–M7 依赖规则加入边界检查器，提交会触发该规则的反例，并验证合法调用通过。首次及后续改变 Daemon Request 公开面时，同片按 M8/A8 检查 MethodSpec、生成契约、错误和示例。检查覆盖原生路径、凭据位置、启动环境变量、内部执行类型，以及以具体 Harness 或 Provider 命名的错误码；复用 #146 的契约门，补齐本片新暴露面的反例。UC15 重跑各片规则和全量契约。
4. 产品/测试结构变化前先跑两项结构门。行为变更先红后绿，焦点入口见设计 §6；修改 src/mobe 后跑全量 pytest 与 Ruff。wire 变化同步契约并跑隔离跨实现套件；请求、GUI 变化同步生成物与共享界面的浏览器旅程。测试隔离账号、home、端口和缓存。真实 issuer、双 host、两 owner 三设备逐项贴 PASS/FAIL/BLOCKED，尚未运行记 UNKNOWN。
5. 每个计划项均须能追到已入 dev 的实现。替代或拆片须列原 PR、替代 PR、覆盖的验收以及实际 merge SHA；关闭旧 PR 不抵扣缺失实现。收齐所有子 PR、决策及实测记录，开发负责人更新最终台账，将 #147 移出 Draft，按仓库的文档 PR 审查与合并流程最后合入 dev。

结构与产品验证命令沿用仓库规定：

```sh
uv run --no-project --python 3.12 python scripts/ci/check_structural_limits.py
uv run --no-project --python 3.12 python scripts/ci/check_module_boundaries.py
uv run --with libcst==1.9.0 pytest tests/
uv run ruff check .
./contract/run-all.sh --isolated-only
npm --prefix gui run client:reference:check
```

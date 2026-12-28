# mobe 0.5.7 对话与本机 Agent 验收评估

2026 年 12 月 28 日，上海时间。配合[按钮级交互覆盖矩阵](3178-3179-interactions.md)使用。本页存档本次 GitHub 回填及 [#3114](https://github.com/Hyprial/mobe/issues/3114) 的关联旅程。表中分组为本周建议，原定 65 项仍需逐项追踪。范围变动由 [#3139](https://github.com/Hyprial/mobe/issues/3139) 确认，正式交付按 [#3189](https://github.com/Hyprial/mobe/issues/3189) 执行。

分组 | 原目标 | 限缩 | 顺延 | 本地已登记 | GitHub 回填
---|---|---|---|---|---
[#3178](https://github.com/Hyprial/mobe/issues/3178) | 19 | 8 | 7 | 4/34 | [缺口](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8144904166) · [评估](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8149439371) · [进度](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8149445382)
[#3179](https://github.com/Hyprial/mobe/issues/3179) | 15 | 11 | 5 | 4/31 | [缺口](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8144906098) · [评估](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8149441396) · [进度](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8149446831)
合计 | 34 | 19 | 12 | 8/65 | 指定包尚未复验

本地复跑脚本测试时，在 `gui/` 下执行 `node node_modules/vitest/vitest.mjs run tests/acceptance/product/first-round.test.mjs`，16 项通过。产品诊断记录见下方各组进度。脚本测试无法证明浏览器端到端流程通过。工作量只供比较，采用 [#3180](https://github.com/Hyprial/mobe/issues/3180) 和 [#3181](https://github.com/Hyprial/mobe/issues/3181) 的折算方法。

## #3178 · 12 月 28 日 · W53 范围评估 · 对话与问答（34 项）

**建议本周按原目标推进 19 项，限缩 8 项，整项顺延 7 项。** 首轮先查首条私聊免刷新和同群多人问答。原单全部编号继续跟踪，限缩只指本周优先验证其中一部分。范围变化须经 #3139 确认，部分完成不计整项通过。

主责 zyli-developer · 0.5.7 · [dev 基线 2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)。补充[原测试缺口表](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8144904166)。对照 #3114、原单、[产品用例清单](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/contract/e2e/product-cases.json)及下列相关测试及实现。基线 34/34 项未登记测试，指定包独立通过 0 项。无本批 Actions、包摘要或独立复验结论，本次不勾选。

### 证据与复现边界

1. **首条私聊是首要复现项。** 原单在 `383965d6` 的 Mac arm64 诊断包和暂存 CLI 上记录后台已收件，原窗 30 秒仍无会话，刷新后才可回信。此次本地另跑，观察到同样的原窗超时。先核收件界面的更新，不能用已打开的私聊代替首条发现。
2. **群聊要能定位到具体一问一答。** 已有[双端群成员场景](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/scripts/group-members-acceptance.mjs)可复用候选和回复关联。G12、G13 共用环境，分别给结论。F28.02 还要验证另一账号和另一话题，不能从单人首答推断。
3. **附件与搜索有前后依赖。** F12.05 先建立对端可下载的真实文件，F14.04 才能验证跨话题找回。F13.03 的失权检查始终保留，缺少“已保存”入口也不能按全项通过。

本地诊断使用 WSL Linux x86_64、Chromium、隔离 daemon 和本地测试服务。仅明确注明实跑的步骤有操作观察。其余按源码或既有测试判断，未找到证据的能力仍待验证。[产品录像](https://github.com/Hyprial/mobe/issues/3114)的时间取自 [#3114 旅程索引](https://github.com/Hyprial/mobe/issues/3114)，列一处相关章节，片号后为片内时间，界指界面操作、聊指 mobé 对话、引指对话引导后的手动操作。未逐帧观看录像，时间点只供定位需求。

### 研发判断与工作量

预计本轮 27 个 PR，按原范围补齐另估 31 个，共 58 个。为方便与 #3180、#3181 比较，按每人日 20–30 个 PR 作同口径折算，本轮约 0.90–1.35 人日，全部约 1.93–2.90 人日。该换算仅供比较，不代表实际工时或交付承诺，未含审批、设备排队和独立复验。每行按可分开评审的测试、界面或后台工作估算，PR 列为本轮＋后续，合并提交时去重。难度低指单一入口，中指跨页面或状态恢复，高指多端、授权、进程或数据一致性。

#### 私聊与最近会话（7 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F07.03**<br>从名册发私聊 | 09.8<br>02·界01:30–01:40 | 原单和本地均在首条私聊触发后等待 30 秒，原窗口没出现新行 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/scripts/user-dm-acceptance.mjs) | 原目标 · 高 | 2＋0 | 对照对端历史与最近列表刷新事件，先保留失败，再查收件窗口订阅。验草稿、回信和无权提示
**F10.01**<br>从最近会话返回 | 16<br>03·界01:38–01:50 | 最近会话有按对象归并和未读处理 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx) | 原目标 · 低 | 1＋0 | 同账号同 Agent 开两对话，核对唯一行和合计未读。模拟目标暂失后重开
**F10.02**<br>新建真人私聊 | 09<br>02·界00:00–00:10 | 联系人筛选按可投递的用户标识找目标 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/people-direct.test.tsx) | 原目标 · 中 | 1＋0 | 加入同名第三人，查标题和最近行的账号。取消零写入，第三人读不到
**F10.03**<br>给指定 Agent 发消息 | 30.2<br>05·界04:04–04:17 | 已有单聊收发。本地隔离 Code 能应答唯一标记 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs) | 原目标 · 中 | 1＋0 | 补同名不同提供者，绑定本次问题与答复。停服或失权留稿，禁止改投
**F10.04**<br>再开一个对话 | 16.2<br>03·界02:06–02:19 | 有对话标签和按对象分开的草稿存取 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 原目标 · 低 | 1＋0 | 交错收发并重开，按两组历史标识核对草稿、发送目标和重复写入
**F10.07**<br>置顶与取消置顶 | 14.1<br>03·界00:20–00:31 | 最近会话已有列表和未读，现有证据未覆盖置顶持久化 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx) | 顺延 · 中 | 0＋2 | 先定排序和退出清理规则，再验行菜单、取消、重开及未读不变
**F10.08**<br>标为未读以便稍后处理 | 14.1<br>03·界00:20–00:31 | 已有未读统计及已读入口 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx) | 限缩 · 中 | 1＋2 | 先测正常打开清除。另验本人主动标未读、离线拒绝和跨账号隔离，与 #3181 对齐

#### 群内问答和定位（6 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**G11**<br>双向发送普通消息 | 12<br>02·界06:29–06:56 | 已有群收发、事件更新和丢响应恢复测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs) | 原目标 · 中 | 1＋0 | 两端各发一次，按消息标识核对对端作者和正文。丢回执先查原请求
**G12**<br>提及指定 Agent | 18.1<br>03·界03:48–04:01 | 已有候选提及，双端脚本能进入群聊 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 原目标 · 高 | 1＋0 | 以成员身份选 Code，对照手输同名不派单。绑定原群、本轮问题和唯一回复者，排除代问
**G13**<br>换序追问 | 17<br>03·界02:28–02:36 | 可重复选择同一候选，已有问题与回复关联基础 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 原目标 · 中 | 计入 G12 | 随 G12 交付。用相反顺序追问，旧标识、错序和串答分别判失败
**G14**<br>切换群内对话 | 14.2<br>03·界00:31–00:42 | 已有群内标签、目录校验和草稿隔离 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx) | 限缩 · 中 | 1＋1 | 电脑先验两标签各自留稿与发信。手机新建路径与 #3182 对齐，窄屏不计真机
**G15**<br>从动态回到群聊 | 33<br>06·界00:00–00:07 | 动态下架有测试，聊天已有原消息定位 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 限缩 · 高 | 1＋2 | 先验已发布卡片回原群。引用发布、定位具体版本和撤权关闭原文联测 #3181
**G38**<br>从提及通知定位原话 | 20<br>03·界06:02–06:11 | 铃铛与聊天定位各有入口，缺从成员提及到原话的完整证据 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/feed/feed-unavailable.acceptance.mjs) | 顺延 · 高 | 0＋3 | 与 #3181、#3182 对齐通知、话题和消息标识。普通文本不触发，重入不恢复旧访问

#### 消息与输入（8 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F12.01**<br>保留编辑中的消息 | 15<br>03·界00:56–01:03 | 草稿按对话存取，离群有独立测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts) | 原目标 · 中 | 1＋0 | 切话题留两份草稿，再切账号、退群重入，核对旧稿不可见
**F12.02**<br>发送与重试文字 | 15.2<br>03·界01:20–01:28 | 已有丢回执和按原请求查验的路径 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs) | 原目标 · 高 | 1＋0 | 写入前断网与写入后断线分开注入，手动恢复后由对端验唯一消息
**F12.03**<br>引用原消息 | 15.3<br>03·界01:28–01:38 | 群内引用、取消和选择回复目标已有基础 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 限缩 · 中 | 1＋1 | 先验群内引用 Code 仅发给目标，另核对失权隐藏引文但留输入，以及私聊引用支持
**F12.04**<br>区分文字和真正提及 | 18.1<br>03·界03:48–04:01 | 候选多选、编辑和移除已有控制器测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 原目标 · 中 | 1＋0 | 手输同名作反例，再选唯一账号。离群后原选择不可继续派单
**F12.05**<br>添加或移除附件 | 44.3.2<br>未录视频 | 旧界面用例仅核对附件暂不可用 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 顺延 · 高 | 0＋4 | 先打通上传、移除和下载。验 52,428,800 字节及上下各 1 字节、格式拒绝和失败留稿
**F12.08**<br>保存与取消保存消息 | 19.7<br>03·界05:31–05:44 | 已有移除成员后的访问控制，未证实保存列表可用 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/membership/group-removed.test.tsx) | 顺延 · 高 | 0＋3 | 补按本人保存、去重、定位、取消和撤权过滤。取消不得删除原消息
**F12.09**<br>复制单条消息 | 15.1<br>03·界01:11–01:20 | 消息可显示，未找到单条复制专项证据 | 限缩 · 中 | 1＋1 | 先核纯文本粘贴和权限拒绝后的手动复制。附件消息只复制正文，接 F12.05
**F12.10**<br>让多个 Agent 分别接收任务 | 18<br>03·界03:29–03:39 | 支持多选与引用，尚缺两个实际回答者的独立证据 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 原目标 · 高 | 1＋0 | 同群两个 Agent 各答一次，引用只追问第一位。另一位不可用时保留可用结果

#### 搜索、失权与话题（8 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F13.01**<br>搜索会话 | 19.4<br>03·界05:05–05:15 | 最近会话可筛选，路由可按标识打开 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx) | 原目标 · 中 | 1＋0 | 选同名非首项，按账号、组织或群主验证。空结果清除，离线后重试
**F13.02**<br>按消息查上下文 | 19.3<br>03·界04:52–05:05 | 已有关键词筛选和消息定位，尚缺多入口连续验收 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx) | 限缩 · 高 | 1＋2 | 先验会话内定位。另补设置页和详情入口、搜索条件恢复、失权停止定位
**F13.03**<br>核对失权后的搜索 | 19.9<br>03·界05:52–06:02 | 退群和被移除后已有可见性处理 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/recovery/self-leave.test.tsx) | 原目标 · 高 | 1＋0 | 旧关键词做负例，退出和重新加入后核对预览、搜索、已保存三处。缺入口保留阻塞
**F13.05**<br>集中找回草稿 | 50.1<br>08·界03:29–03:40 | 可恢复单个话题草稿，未证明有集中查找入口 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts) | 顺延 · 中 | 0＋2 | 补草稿索引、按话题分组和返回定位。按账号与成员资格过滤
**F13.06**<br>按发言人搜索 | 19.2<br>03·界04:45–04:52 | 现有搜索证据限于标题与预览 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx) | 顺延 · 高 | 0＋3 | 补姓名和账号筛选、群内范围、时间及高亮。无结果保留条件并可切正文搜索
**F14.01**<br>建立群内新对话 | 14<br>03·界00:00–00:10 | 群主可创建群内对话，创建后会重读目录 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx) | 原目标 · 中 | 1＋0 | 先取消再创建，验证名册不变。重名可改，响应丢失先核对原目录
**F14.02**<br>切换并返回标签 | 14.2<br>03·界00:31–00:42 | 已有标签选择和独立草稿 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx) | 原目标 · 中 | 1＋0 | 切换时只清当前未读，迟到回答留在原话题，返回恢复原稿
**F14.04**<br>跨对话找回消息 | 14.3<br>03·界00:42–00:56 | 可按标识定位，跨话题文件名检索尚无完整链路 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx) | 顺延 · 高 | 0＋2 | 依赖 F12.05。发送 notes.txt 后从默认话题查回原文件，断网重试，失权停止

#### 历史、回执与断线（5 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F28.01**<br>翻阅历史 | 19.5<br>03·界05:15–05:22 | 历史有分页和失败保留处理 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/connected-chat-controller.test.ts) | 原目标 · 中 | 1＋0 | 准备 41 条，单次最多增 30 条。断网重试查首尾、总数、重复与已读位置
**F28.02**<br>核对多人问答 | 17.1<br>03·界02:45–03:03 | 有群问答和话题入口，尚未证明上下文按人和成员资格隔离 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 原目标 · 高 | 1＋0 | 两人交错问两组物品后只说倒序。群主另建话题，成员切入并在重入后复问
**F28.03**<br>检查提交后的回执 | 43.4<br>07·界06:39–06:52 | 已有发送回执与对端历史，可分辨写入和收取 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/scripts/user-dm-acceptance.mjs) | 限缩 · 高 | 1＋2 | 先验写入、收取和结果未知时不重发。设备确认、已读与任务结果分列，不互相推断
**F28.05**<br>核对单条消息详情 | 43.4<br>07·界06:39–06:52 | 能定位消息，未证实详情覆盖任务状态 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 限缩 · 中 | 1＋1 | 先查作者、时间、话题。补跨话题返回、任务状态与失权关闭详情
**F29.01**<br>恢复中断的消息流 | 56<br>09·界01:09–01:16 | 已有前台重连和原请求重查逻辑 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs) | 原目标 · 高 | 1＋0 | 中断后两次核实同一请求，收件端仅一条且不新增任务。失权时关闭详情

### 提请 #3139 确认

- 是否接受本轮先验电脑端双向消息、有效提及、上下文隔离和草稿恢复，附件与跨话题文件检索按同一依赖排期？若附件是硬条件，F12.05 和 F14.04 一并保留阻塞。
- G15、G38、F10.08、F28.03 的跨模块验收能否与 #3181、#3182 共用同一批包、相同消息标识和两端记录？各编号仍独立判定，收取不推断为已读。

以上仅为研发建议，未调整验收条件。建议按原单在 12 月 29 日 15:00（上海）前核对剩余测试分工、修复负责人及独立复验窗口。

### W53 产品测试进度 · 12 月 28 日 · 首轮 4 项

主责 zyli-developer。基于 [dev 2b3f4e5eb85a](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c) 的本地工作树已写入 4 项测试映射，余 30 项尚未在本地接入。详见[逐项范围评估](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8149439371)。原单和复验勾选保持不变。

**正式统计**　约定 34 项，dev 已登记 0 项，缺测试 34 项。指定包未跑，通过、失败、受阻均无本批结果，独立复验通过 0 项。本表各项的测试人及 PR、修复人及 PR、Actions、包摘要及独立复验人均待补。

**本地诊断**　WSL Linux x86_64、Chromium、真实隔离 daemon、源码构建的 GUI，两套独立账号、本地登录服务和隔离中继。下表只列已观察到的步骤。脚本位于 `gui/tests/acceptance/product/`，尚未在托管 Mac 的指定 wheel 上完成验收。

| 编号 | 脚本与状态 | 已观察结果 | 下一步与缺陷入口 |
|---|---|---|---|
| F07.03 | `direct.mjs` · 本地复现 | 发送成功，收件人原窗口等待 30 秒未出现新私聊。无权原因提示也未匹配。 | 对照 #1309、#2132，分别查最近列表订阅和撤权后的入口。保留原窗失败，打开新私聊、回信和切回草稿待复验。 |
| G12 | `questions.mjs` · 脚本复跑待核 | 两个账号已进入隔离环境。初跑按账号名核对发送人失败，已改为按用户标识核对。 | 核实真实成员、目标 Agent、问题和回复四个标识。手输同名文本不应派单，重选后再发。 |
| G13 | `questions.mjs` · 待完整实跑 | 已写两次候选选择、换序和拒绝旧答的检查。断言测试不能代替两轮真实收答。 | 在同群依次要求松果在前、铅笔在前，保留两组问题和回复的关联证据。 |
| F28.02 | `questions.mjs` · 待完整实跑 | 已写两人交错追问、换话题、移除再加入。尚无全程结论。 | 对照两人的倒序结果。群主建新话题，成员只问倒序，重新入群后再次查串话。 |

本轮两组共用的 `first-round.test.mjs` 脚本用 Vitest 本地复跑通过 16/16，仅验证脚本逻辑。指定包计划用 macOS arm64、Chrome 和隔离后台复验，设备与时段待落实。

**下一次核对**　按原单定于 12 月 29 日 15:00（上海）。建议由本单主责跟进上述测试，逐项确认测试 PR、修复人与复验人。按 #3189，测试先经 PR 进 dev，首跑 `project-release` 选 `all`，保留首跑失败。需要定位时在相同的 dev 提交上跑 `3178` 单组诊断。全量结果和同批安装包的独立复验分别记录。

### #3178 关联旅程及既有脚本

编号 | 旅程与录像定位 | 相关测试或实现
---|---|---
F07.03 | 09.8 从成员资料发起私聊 · 02·界01:30–01:40<br>09.9 不同组织的真人私聊 · 02·界01:40–02:12<br>12 分享群名片，申请入群 · 02·界06:29–06:56 聊06:56–07:25<br>12.12 断网重连后刷新 · 未录视频 | [user-dm-acceptance](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/scripts/user-dm-acceptance.mjs)、[people-direct](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/people-direct.test.tsx)
F10.01 | 16 和 Code 开新对话 · 03·界01:38–01:50 引01:50–01:58<br>16.3 断网重连后刷新 · 未录视频 | [ports-and-recents](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx)
F10.02 | 09 完善个人资料，找到周多线 · 02·界00:00–00:10 引00:10–00:20<br>09.10 断网重连后刷新 · 未录视频 | [people-direct](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/people-direct.test.tsx)、[main-agent-contact-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent-contact-drafts.test.tsx)
F10.03 | 16 和 Code 开新对话 · 03·界01:38–01:50 引01:50–01:58<br>16.2 新对话不继承旧草稿 · 03·界02:06–02:19 引02:19–02:28<br>16.3 断网重连后刷新 · 未录视频<br>30.2 输入问题时助手停用 · 05·界04:04–04:17 | [chat-daemon](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)
F10.04 | 16 和 Code 开新对话 · 03·界01:38–01:50 引01:50–01:58<br>16.2 新对话不继承旧草稿 · 03·界02:06–02:19 引02:19–02:28<br>16.3 断网重连后刷新 · 未录视频 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)、[tab-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts)
F10.07 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.1 会话置顶与未读 · 03·界00:20–00:31<br>14.4 断网重连后刷新 · 未录视频 | [ports-and-recents](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx)
F10.08 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.1 会话置顶与未读 · 03·界00:20–00:31<br>14.4 断网重连后刷新 · 未录视频 | [ports-and-recents](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/ports-and-recents.test.tsx)
G11 | 12 分享群名片，申请入群 · 02·界06:29–06:56 聊06:56–07:25<br>12.12 断网重连后刷新 · 未录视频 | [group-daemon-flow](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs)、[group-daemon-admin](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs)
G12 | 12 分享群名片，申请入群 · 02·界06:29–06:56 聊06:56–07:25<br>12.12 断网重连后刷新 · 未录视频<br>17 引用原文，追问第二个问题 · 03·界02:28–02:36 聊02:36–02:45<br>17.4 断网重连后刷新 · 未录视频<br>18.1 区分手输与有效提及 · 03·界03:48–04:01<br>31 在群里试用共享助手 · 05·界04:24–04:55 聊04:55–05:18<br>31.5 断网重连后刷新 · 未录视频 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)、[group-daemon-flow](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs)
G13 | 12 分享群名片，申请入群 · 02·界06:29–06:56 聊06:56–07:25<br>12.12 断网重连后刷新 · 未录视频<br>17 引用原文，追问第二个问题 · 03·界02:28–02:36 聊02:36–02:45<br>17.4 断网重连后刷新 · 未录视频<br>18.1 区分手输与有效提及 · 03·界03:48–04:01 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)
G14 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.2 切换话题保留草稿 · 03·界00:31–00:42<br>14.4 断网重连后刷新 · 未录视频<br>43.2 在手机新建群内对话 · 07·界06:21–06:31 | [group-tabs](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx)、[tab-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts)
G15 | 33 把群聊小结发到动态 · 06·界00:00–00:07 聊00:07–00:16<br>33.7 断网重连后刷新 · 未录视频 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)、[withdrawal](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/feed/withdrawal.acceptance.mjs)
G38 | 20 从提及通知返回原消息 · 03·界06:02–06:11 聊06:11–06:18<br>20.3 断网重连后刷新 · 未录视频<br>43.7 手机打开提及通知 · 07·界07:14–07:21 | [feed-unavailable](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/feed/feed-unavailable.acceptance.mjs)、[chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F12.01 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.2 离线发送草稿 · 03·界01:20–01:28<br>15.4 断网重连后刷新 · 未录视频 | [tab-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts)、[self-leave](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/recovery/self-leave.test.tsx)
F12.02 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.2 离线发送草稿 · 03·界01:20–01:28<br>15.4 断网重连后刷新 · 未录视频<br>31 在群里试用共享助手 · 05·界04:24–04:55 聊04:55–05:18<br>31.5 断网重连后刷新 · 未录视频 | [chat-daemon](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)、[chat-send-recovery](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/chat-send-recovery.test.tsx)
F12.03 | 15.3 引用普通消息 · 03·界01:28–01:38<br>17.3 只发送正文 · 03·界03:16–03:29<br>18 让两个 Agent 分别核对原文 · 03·界03:29–03:39 聊03:39–03:48<br>18.2 断网重连后刷新 · 未录视频 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)、[group-chat-send](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-chat-send.test.tsx)
F12.04 | 18 让两个 Agent 分别核对原文 · 03·界03:29–03:39 聊03:39–03:48<br>18.1 区分手输与有效提及 · 03·界03:48–04:01<br>18.2 断网重连后刷新 · 未录视频 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)
F12.05 | 17.3 只发送正文 · 03·界03:16–03:29<br>44 电脑发送附件，手机预览 · 07·界08:03–08:11 引08:11–08:22<br>44.2 附件超限和错误格式 · 07·界08:31–08:37<br>44.3 正好50MB的附件 · 07·界08:37–08:47<br>44.3.1 附件上限前1字节 · 未录视频<br>44.3.2 附件正好50MB · 未录视频<br>44.3.3 附件超限1字节 · 未录视频<br>44.5 断网重连后刷新 · 未录视频 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F12.08 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.4 断网重连后刷新 · 未录视频<br>19.3 恢复上次搜索 · 03·界04:52–05:05<br>19.7 取消保存消息 · 03·界05:31–05:44 | [group-removed](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/membership/group-removed.test.tsx)
F12.09 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.1 复制消息到草稿 · 03·界01:11–01:20<br>15.4 断网重连后刷新 · 未录视频<br>43.6 手机复制消息 · 07·界07:05–07:14 | 暂无专项
F12.10 | 18 让两个 Agent 分别核对原文 · 03·界03:29–03:39 聊03:39–03:48<br>18.2 断网重连后刷新 · 未录视频 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)
F13.01 | 19 按发言人找回消息 · 03·界04:01–04:07 引04:07–04:14<br>19.4 空搜索与离线重试 · 03·界05:05–05:15<br>19.10 断网重连后刷新 · 未录视频 | [search](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx)、[route-bridge](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/route-bridge.test.tsx)
F13.02 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.4 断网重连后刷新 · 未录视频<br>19 按发言人找回消息 · 03·界04:01–04:07 引04:07–04:14<br>19.3 恢复上次搜索 · 03·界04:52–05:05<br>19.6 离线重试消息搜索 · 03·界05:22–05:31<br>19.10 断网重连后刷新 · 未录视频 | [search](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx)、[chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F13.03 | 19 按发言人找回消息 · 03·界04:01–04:07 引04:07–04:14<br>19.9 移除后复查搜索 · 03·界05:52–06:02<br>19.10 断网重连后刷新 · 未录视频 | [self-leave](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/recovery/self-leave.test.tsx)、[group-removed](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/membership/group-removed.test.tsx)
F13.05 | 15 找回并发送草稿 · 03·界00:56–01:03 引01:03–01:11<br>15.4 断网重连后刷新 · 未录视频<br>50.1 退群重开不暴露草稿 · 08·界03:29–03:40 | [tab-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts)
F13.06 | 19 按发言人找回消息 · 03·界04:01–04:07 引04:07–04:14<br>19.1 按发言人找消息 · 03·界04:14–04:29 引04:29–04:45<br>19.2 在群内搜索发言人 · 03·界04:45–04:52<br>19.10 断网重连后刷新 · 未录视频 | [search](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx)
F14.01 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.4 断网重连后刷新 · 未录视频<br>17.2 新话题不复用上文 · 03·界03:03–03:16 | [group-tabs](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx)、[chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F14.02 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.2 切换话题保留草稿 · 03·界00:31–00:42<br>14.4 断网重连后刷新 · 未录视频 | [group-tabs](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/group-tabs.test.tsx)、[tab-drafts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/tab-drafts.test.ts)
F14.04 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.3 搜索返回非默认话题 · 03·界00:42–00:56<br>14.4 断网重连后刷新 · 未录视频<br>19.4 空搜索与离线重试 · 03·界05:05–05:15 | [search](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-search/search.test.tsx)、[chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F28.01 | 19 按发言人找回消息 · 03·界04:01–04:07 引04:07–04:14<br>19.5 加载更早消息时断网 · 03·界05:15–05:22<br>19.10 断网重连后刷新 · 未录视频 | [connected-chat-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/connected-chat-controller.test.ts)、[chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F28.02 | 17 引用原文，追问第二个问题 · 03·界02:28–02:36 聊02:36–02:45<br>17.1 两人交错提问 · 03·界02:45–03:03<br>17.2 新话题不复用上文 · 03·界03:03–03:16<br>17.4 断网重连后刷新 · 未录视频 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)、[run-group-conversation](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/contract/e2e/run-group-conversation.py)
F28.03 | 17 引用原文，追问第二个问题 · 03·界02:28–02:36 聊02:36–02:45<br>17.4 断网重连后刷新 · 未录视频<br>43.4 反复核对收取状态 · 07·界06:39–06:52 | [user-dm-acceptance](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/scripts/user-dm-acceptance.mjs)、[chat-send-recovery](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/chat-send-recovery.test.tsx)
F28.05 | 14 置顶群聊，另开一个话题 · 03·界00:00–00:10 聊00:10–00:20<br>14.4 断网重连后刷新 · 未录视频<br>43.4 反复核对收取状态 · 07·界06:39–06:52 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)
F29.01 | 43.4 反复核对收取状态 · 07·界06:39–06:52<br>56 检查连接和后台服务 · 09·界01:09–01:16 引01:16–01:23<br>56.8 断网重连后刷新 · 未录视频 | [chat-daemon](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)、[connected-chat-recovery-page](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/connected-chat-recovery-page.test.tsx)

## #3179 · 12 月 28 日 · W53 范围评估 · 本机 Agent（31 项）

**建议本周按原目标推进 15 项，限缩 11 项，整项顺延 5 项。** 首轮先分验两类重置，再查双实例创建、独立启停和重启恢复。原单全部编号继续跟踪，限缩只指本周优先验证其中一部分。范围变化须经 #3139 确认，部分完成不计整项通过。

主责 zyli-developer · 0.5.7 · [dev 基线 2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)。补充[原测试缺口表](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8144906098)。对照 #3114、原单、[产品用例清单](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/contract/e2e/product-cases.json)及下列相关测试及实现。基线 31/31 项未登记测试，指定包独立通过 0 项。无本批 Actions、包摘要或独立复验结论，本次不勾选。

### 证据与复现边界

1. **主助手和自建 Agent 的重置要分别验。** [现有浏览器测试](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)对主助手走到取消，对普通 Agent 确认清除。结合[重置实现](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py)，F17.07 暂定保留配置和目录与当前行为冲突。不能把助手清除本机配置的规则套给自建 Agent。
2. **同时运行与创建要分开取证。** 本地预建 Code、Review 后能进入停用与重启检查。F17.01 仍要走两次创建表单，检验同程序默认成员是否冲突。F17.06 的恢复要核对 [Pi 工作目录确认](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/launch/prepare.ts)，不应把等待授权当成启动故障。
3. **外部条件单列。** 配对手机、受控账号、测试密钥、专用平台应用分别记录。普通测试账号不能证明真实授权。旧版外部 Agent 的升级协助 #3175，按 F33.02 计一次。

本地诊断使用 WSL Linux x86_64、Chromium、隔离 daemon 和本地测试服务。仅明确注明实跑的步骤有操作观察。其余按源码或既有测试判断，未找到证据的能力仍待验证。[产品录像](https://github.com/Hyprial/mobe/issues/3114)的时间取自 [#3114 旅程索引](https://github.com/Hyprial/mobe/issues/3114)，列一处相关章节，片号后为片内时间，界指界面操作、聊指 mobé 对话、引指对话引导后的手动操作。未逐帧观看录像，时间点只供定位需求。

### 研发判断与工作量

预计本轮 29 个 PR，按原范围补齐另估 31 个，共 60 个。为方便与 #3180、#3181 比较，按每人日 20–30 个 PR 作同口径折算，本轮约 0.97–1.45 人日，全部约 2.00–3.00 人日。该换算仅供比较，不代表实际工时或交付承诺，未含审批、设备排队和独立复验。每行按可分开评审的测试、界面或后台工作估算，PR 列为本轮＋后续，合并提交时去重。难度低指单一入口，中指跨页面或状态恢复，高指多端、授权、进程或数据一致性。

#### 主助手（7 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F15.01**<br>首次设置 mobé | 04<br>01·界01:57–02:01 | 已有主助手配置引导和设备依赖检查 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx) | 限缩 · 高 | 1＋2 | 先测电脑端取消、选工具和首启。手机目标电脑与实际生效端需配对，失效接入另验
**F15.02**<br>核对首答 | 05.2<br>01·聊03:43–03:52 | 本地隔离主助手能回答本轮标记 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs) | 原目标 · 中 | 1＋0 | 按买菜、还书首问后只问倒序，验同一会话和两条新答。只有写入时查运行状态
**F15.03**<br>建群失败后改用手动操作 | 11.4<br>02·聊05:45–05:55 | 界面有手动建群和取消路径 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx) | 原目标 · 低 | 1＋0 | 按本单只验代办失败后的手动恢复。取消零写入，重选成员后确认，聊天提名不自动建群
**F15.05**<br>重置主助手 | 54<br>09·界00:00–00:06 | 有重置预览与取消，既有主助手测试停在取消 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs) | 原目标 · 高 | 2＋0 | 确认一次后拆验本机配置、历史、上下文与接入保留。取消设置，再从原对话启动并追问
**F15.06**<br>停用和重新启用个人助手 | 54.2<br>09·界00:21–00:33 | 主助手有状态提示和启用开关 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx) | 原目标 · 中 | 1＋0 | 停用后不可提问，启用后要有新答复。换账号时不沿用前一账号的状态
**F15.07**<br>查看进度和停止任务 | 43.10<br>07·界07:40–07:49 | 群内能选 Agent，尚未证实有完整的任务停止链路 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx) | 顺延 · 高 | 0＋3 | 按任务标识区分执行中与已完成。停止后禁止旧结果继续交付，新任务独立显示，断线后核对
**F15.08**<br>只批准一次发布动态 | 34.3<br>06·界02:34–02:42 | 已有动态发布动作，未证明单次授权能绑定一份内容与范围 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/feed/blocks/feed-blocks-publish.test.ts) | 顺延 · 高 | 0＋4 | 与 #3181 联测拒绝、仅一次批准、再拒绝。确认前失权、换设备代批或只读权限均不能发布

#### 模型与工具（11 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F16.01**<br>查看已有 AI 接入 | 22<br>04·界00:00–00:16 | 可列接入类型、账号和授权状态 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/local-model-accounts.test.tsx) | 原目标 · 中 | 1＋0 | 核对工具顺序、未安装仍可选、来源和模型可见条件。检测失败不能显示为空
**F16.02**<br>使用账号登录 | 04.3.2<br>01·界02:29–02:43 | 有订阅登录、轮询、取消和回调处理 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/subscription-login.test.tsx) | 限缩 · 高 | 1＋1 | 先验关闭、超时和重试隔离。受控 Codex 账号实授及返回原流程另验，模拟回调不计成功
**F16.03**<br>使用 API Key | 04.4.1<br>01·界03:01–03:14 | 有密钥输入清理与接入请求测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/secret-hygiene.test.tsx) | 限缩 · 高 | 1＋1 | 先核无效值不保存、消息和回执脱敏。有效密钥用专用测试服务验证，缺凭据报受阻
**F16.04**<br>检查账号连接 | 22.7<br>04·界02:18–02:28 | 网关不可达有提示和重查逻辑 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/local-model-accounts.test.tsx) | 原目标 · 中 | 1＋0 | 分开注入地址错误、账号不可用和无可用模型，恢复后重查同一账号
**F16.05**<br>停用或恢复模型账号 | 22.4<br>04·界01:51–02:00 | 有账号开关及最后密钥提示 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-switch-controller.test.tsx) | 原目标 · 高 | 1＋0 | 停用后提问受阻，恢复后先查原请求。验证在用的最后同服务商密钥无法误停
**F16.06**<br>删除接入 | 22.7<br>04·界02:18–02:28 | 已有删除确认和未知结果处理 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-screen-v1.test.tsx) | 限缩 · 中 | 1＋1 | 先验取消和只删目标，丢响应重查列表。依赖清单与受影响 Agent 的重选提示接 F16.11
**F16.07**<br>安装缺少的工具 | 04.2.2<br>01·界02:09–02:19 | 有安装同意、手动指引和复检流程 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/first-use/first-use-onboarding.test.tsx) | 限缩 · 高 | 1＋2 | 先验取消、失败、离线停止。配对设备分别验自动和手动安装，确认后才开始授权
**F16.08**<br>设置默认 AI 接入 | 22.3<br>04·界01:01–01:26 | 有模型偏好保存证据，尚未验证默认接入如何作用于新建对象 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-view.test.tsx) | 顺延 · 中 | 0＋2 | 先定默认账号及失效回退，再验新建预选、旧 Agent 不变和无可用项时新增
**F16.09**<br>选择并验证模型 | 04.1<br>01·界02:01–02:09 | 可读取模型绑定，保存被拒后可保留草稿 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts) | 原目标 · 中 | 1＋0 | 同工具切换两个受控账号，核对模型集合和实际创建结果。离线重试、失效重选
**F16.10**<br>配置自定义服务商 | 23.1<br>04·界03:23–03:47 | 有自定义服务商提交路径 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-view.test.tsx) | 原目标 · 中 | 1＋0 | 用本地受控服务验证持久化和模型发现。缺域名、带账号或参数的地址须修正再提交
**F16.11**<br>删除前查找依赖 | 22.6<br>04·界02:09–02:18 | 可读单个模型绑定，未验证从账号反查全部依赖 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts) | 顺延 · 中 | 0＋2 | 按账号和模型区分同名服务，提供空状态和编辑入口。取消删除不改变绑定

#### 创建、启停与重置（7 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F17.01**<br>创建 Agent | 24<br>04·界04:55–05:18 | 已有创建、成员命名和丢响应恢复，尚缺默认接入与双实例完整证据 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/agent-create-loss.acceptance.mjs) | 原目标 · 高 | 2＋0 | 按 #2819 同程序分别创建两位 Agent，禁止手改成员名绕过。验居中提示、自动启动、互不串答，补取消接入回稿
**F17.02**<br>创建后自动启动 | 24.5<br>04·界06:38–06:51 | 可区分创建回执和启动结果 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/creation.test.tsx) | 原目标 · 中 | 1＋0 | 无权限目录应留稿，改正后自动启动。已建未启动只重试启动，核对对象唯一
**F17.03**<br>编辑 Agent | 25.1<br>04·界07:26–07:37 | 已有资料编辑与组织名册展示 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/org/agent-org-listing-routes.test.tsx) | 限缩 · 高 | 1＋2 | 先验头像、职责和取消。双组织可见范围及个人私聊身份需两账号联验
**F17.04**<br>更换 AI 接入或模型 | 25<br>04·界07:12–07:18 | 有成员模型保存和运行中切换基础 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx) | 限缩 · 高 | 1＋2 | 先测主工具保存重开、失效留稿。接手工具分别绑定、新增接入后返回和取消另测
**F17.05**<br>设置任务转交 | 25.2<br>04·界07:37–07:51 | 入口设置和成员草稿已存在，优先与跨账号去重规则尚待验证 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/entry-change.acceptance.mjs) | 顺延 · 高 | 0＋3 | 统一基本设置与优先图钉。区分同程序不同模型和同模型跨账号，取消不增加成员
**F17.06**<br>停用与恢复 | 52.1<br>08·界05:35–05:45 | 本地双实例试跑已走到重启后的恢复入口，Pi 还要确认目录 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/agent-directory.acceptance.mjs) | 原目标 · 高 | 2＋0 | 先验停用一位时另一位继续答，再验重启、原目录确认、原会话续答。丢回执先读状态
**F17.07**<br>重置自建 Agent | 52.2<br>08·界05:45–05:55 | 本地重置后配置与工作目录不符合暂定保留要求，历史读取超时 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs) | 限缩 · 高 | 1＋2 | 先验取消、清除范围、历史和上下文。另记录配置与目录实值，#3139 未裁定前整项保持阻塞

#### 删除、绑定与保存（6 项）

编号与入口 | 旅程与视频 | 当前依据 | 本周建议与难度 | PR | 差距与核验办法
---|---|---|---|---|---
**F17.08**<br>删除自建 Agent | 52.3<br>08·界05:55–06:05 | 已有删除预览和取消，主助手无删除入口 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/contacts/agent-destroy-confirmation.test.tsx) | 原目标 · 高 | 1＋0 | 核对两条私聊及群成员。取消不变，确认后消失，运行中或有待确认任务时不得误删
**F17.09**<br>保存时自动检查 | 24.3<br>04·界06:16–06:28 | 保存前有基础校验，失败可保留输入 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx) | 限缩 · 中 | 1＋1 | 先验重名、无效路径和必填项。联查绑定与连接，还需模型请求计数证明校验未触发推理
**F17.10**<br>绑定平台应用 | 26.7<br>04·界12:09–12:25 | 有平台绑定界面和隔离解绑测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/contacts/agent-platform-bindings.test.tsx) | 限缩 · 高 | 1＋2 | 先核取消、占用拒绝和解绑。专用测试应用再验新增、修改、默认路由及真实生效，禁止用日常应用
**F17.11**<br>设置消息流向 | 26.9<br>04·界12:36–12:52 | 可编辑和显示连接草稿 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts) | 原目标 · 中 | 1＋0 | 逐次增改删，重读来源、时机和目标。自连与重复拒绝，平台及流向无设优先入口
**F17.12**<br>删除接收 AI 工具 | 25.3.1<br>未录视频 | 已有移除成员和入口变更测试 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts) | 原目标 · 中 | 1＋0 | 删除首选后验证关联连接清除、剩余首项接管。至少留一项，取消保留原关系
**F17.13**<br>保存基本和高级设置 | 25.5<br>04·界08:22–08:32 | 有编辑冲突处理和草稿保留逻辑 [参考](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx) | 限缩 · 中 | 1＋1 | 先验双窗旧版本不覆盖和换组织提示。另核基本与高级分区、折叠状态和保存重开

### 提请 #3139 确认

- 请明确 F17.07 的模型、接入绑定、harness 成员、启动参数、工作目录、私聊历史与上下文逐项保留或清除。以 [#3139 的待定项](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8135471755) 为准。裁定前即便取消路径正常，整项也不签收。
- F15.07、F15.08 是否要求本轮完整支持跨端停止任务和单次发布授权？若为硬条件，应与 #3181、#3182 联验，普通发布成功不能抵扣授权。
- F16.02、F16.03、F16.07、F17.10 的真实环境由谁提供、在哪一批包验证？没有条件的分支保留缺口或受阻。

以上仅为研发建议，未调整验收条件。建议按原单在 12 月 29 日 15:00（上海）前核对剩余测试分工、修复负责人及独立复验窗口。

### W53 产品测试进度 · 12 月 28 日 · 首轮 4 项

主责 zyli-developer。基于 [dev 2b3f4e5eb85a](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c) 的本地工作树已写入 4 项测试映射，余 27 项尚未在本地接入。详见[逐项范围评估](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8149441396)。原单和复验勾选保持不变。

**正式统计**　约定 31 项，dev 已登记 0 项，缺测试 31 项。指定包未跑，通过、失败、受阻均无本批结果，独立复验通过 0 项。本表各项的测试人及 PR、修复人及 PR、Actions、包摘要及独立复验人均待补。

**本地诊断**　WSL Linux x86_64、Chromium、真实隔离 daemon、源码构建的 GUI，真实 Pi 和本地模型服务。下表只列已观察到的步骤。脚本位于 `gui/tests/acceptance/product/`，尚未在托管 Mac 的指定 wheel 上完成验收。

| 编号 | 脚本与状态 | 已观察结果 | 下一步与缺陷入口 |
|---|---|---|---|
| F15.05 | `reset.mjs` · 本地受阻 | 主助手能回答探针。重置前读取接入列表一轮超时，已调整读取方式，后续步骤待复跑。 | 先取消核对未写入，再确认并重开。检查历史、上下文、配置清除，原接入仍可选，退出设置后可再进入。 |
| F17.01 | `create.mjs` · 脚本联调 | 已写默认接入、草稿回填、双实例、主助手确认创建等检查。无整条通过证据。 | 按 #2819 从两个创建表单分别添加同程序成员，检查同时应答、自动进入对话和居中提示。预建双实例不能抵扣创建验收。 |
| F17.06 | `lifecycle.mjs` · 复跑待核 | 双实例试跑推进至重启后恢复，原脚本未处理 Pi 的目录确认，未等到启动请求。已补目录核对与确认。 | 验原对象、独立应答、原会话及历史。中断停用回执，检查状态重读和仅提交一次。 |
| F17.07 | `reset.mjs` · 局部失败，范围待定 | 本地确认后，配置和工作目录不符合暂定保留要求。原私聊历史回读超时，尚不能断言记录是否已清空。 | 分开核实取消、确认、上下文和重复提交。待 [#3139 保留表](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8135471755) 裁定后复验，整项保留阻塞。 |

本轮两组共用的 `first-round.test.mjs` 脚本用 Vitest 本地复跑通过 16/16，仅验证脚本逻辑。指定包计划用 macOS arm64、Chrome 和隔离后台复验，设备与时段待落实。

**下一次核对**　按原单定于 12 月 29 日 15:00（上海）。建议由本单主责跟进上述测试，逐项确认测试 PR、修复人与复验人。按 #3189，测试先经 PR 进 dev，首跑 `project-release` 选 `all`，保留首跑失败。需要定位时在相同的 dev 提交上跑 `3179` 单组诊断。全量结果和同批安装包的独立复验分别记录。

### #3179 关联旅程及既有脚本

编号 | 旅程与录像定位 | 相关测试或实现
---|---|---
F15.01 | 04 首次配置 mobé · 01·界01:57–02:01<br>04.5 暂时取消设置 · 01·界02:01–02:09<br>04.6 断网后刷新配置 · 未录视频<br>54.1 编辑个人助手职责 · 09·界00:13–00:21 | [main-agent](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx)、[first-use-onboarding](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/first-use/first-use-onboarding.test.tsx)
F15.02 | 05 和 mobé 第一次对话 · 01·界03:14–03:21 聊03:21–03:29<br>05.2 追问并核对上下文 · 01·聊03:43–03:52<br>05.3 修改快捷提问 · 01·界03:14–03:21 | [chat-daemon](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)
F15.03 | 11 创建群聊，邀请同事 · 02·界04:44–04:57 聊04:57–05:13<br>11.4 取消助手创建操作 · 02·聊05:45–05:55<br>11.7 断网重连后刷新 · 未录视频 | [chat-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx)、[group-daemon-admin](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs)
F15.05 | 54 调整或重置个人助手 · 09·界00:00–00:06 聊00:06–00:13<br>54.2 停用再启用个人助手 · 09·界00:21–00:33<br>54.3 断网重连后刷新 · 未录视频 | [main-agent-reset](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)
F15.06 | 54 调整或重置个人助手 · 09·界00:00–00:06 聊00:06–00:13<br>54.2 停用再启用个人助手 · 09·界00:21–00:33<br>54.3 断网重连后刷新 · 未录视频 | [main-agent](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx)、[agent-directory](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/agent-directory.acceptance.mjs)
F15.07 | 18 让两个 Agent 分别核对原文 · 03·界03:29–03:39 聊03:39–03:48<br>18.2 断网重连后刷新 · 未录视频<br>43.10 从手机停止任务 · 07·界07:40–07:49 | [group-mention](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/chat-channels/group-mention.test.tsx)
F15.08 | 18 让两个 Agent 分别核对原文 · 03·界03:29–03:39 聊03:39–03:48<br>18.2 断网重连后刷新 · 未录视频<br>34 批准一次 Agent 发布请求 · 06·界01:40–01:49 聊01:49–02:02<br>34.1 对话授权发布 · 06·界02:02–02:11 聊01:49–02:02<br>34.2.1 另一台电脑不能代批 · 06·聊02:21–02:34<br>34.3 拒绝一次发布 · 06·界02:34–02:42<br>34.4 断网重连后刷新 · 未录视频 | [feed-blocks-publish](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/feed/blocks/feed-blocks-publish.test.ts)
F16.01 | 22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.2 修改接入名称 · 04·界00:46–01:01<br>22.2.1 空接入名 · 未录视频<br>22.2.2 39字名称 · 未录视频<br>22.2.3 40字名称 · 未录视频<br>22.2.4 41字名称 · 未录视频<br>22.8 断网重连后刷新 · 未录视频 | [local-model-accounts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/local-model-accounts.test.tsx)、[native-auth-inventory](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/contacts/native-auth-inventory.test.tsx)
F16.02 | 04.3 登录 AI 工具账号 · 01·界02:29–02:43<br>04.3.1 本机授权已经失效 · 01·界02:43–02:51<br>04.3.2 取消 AI 工具授权 · 01·界02:29–02:43<br>22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.8 断网重连后刷新 · 未录视频 | [subscription-login](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/subscription-login.test.tsx)、[provider-accounts-api](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-accounts-api.test.ts)
F16.03 | 04.4 改用 API Key · 01·界02:51–03:01<br>04.4.1 密钥无效 · 01·界03:01–03:14<br>22.1 在设置中添加第二个接入 · 04·界00:32–00:46<br>23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.3 断网重连后刷新 · 未录视频 | [secret-hygiene](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/secret-hygiene.test.tsx)、[provider-accounts-api](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-accounts-api.test.ts)
F16.04 | 22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.7 检查后删除接入 · 04·界02:18–02:28<br>22.8 断网重连后刷新 · 未录视频<br>23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.3 断网重连后刷新 · 未录视频 | [local-model-accounts](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/local-model-accounts.test.tsx)、[gateway-consent](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/gateway-consent.test.tsx)
F16.05 | 22.4 停用和恢复接入 · 04·界01:51–02:00<br>23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.3 断网重连后刷新 · 未录视频 | [provider-catalog-switch-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-switch-controller.test.tsx)、[provider-keys-view-model](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-keys-view-model.test.ts)
F16.06 | 22.7 检查后删除接入 · 04·界02:18–02:28<br>23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.3 断网重连后刷新 · 未录视频 | [provider-screen-v1](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-screen-v1.test.tsx)、[provider-catalog-switch-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-switch-controller.test.tsx)
F16.07 | 04.2 电脑还没安装 AI 工具 · 01·界02:09–02:19<br>04.2.1 中途取消安装 · 01·界02:19–02:29<br>04.2.2 安装失败 · 01·界02:09–02:19<br>22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.8 断网重连后刷新 · 未录视频 | [first-use-onboarding](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/first-use/first-use-onboarding.test.tsx)、[gateway-consent](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/gateway-consent.test.tsx)
F16.08 | 22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.3 默认接入只影响新助手 · 04·界01:01–01:26 引01:26–01:51<br>22.8 断网重连后刷新 · 未录视频 | [provider-catalog-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-view.test.tsx)
F16.09 | 04 首次配置 mobé · 01·界01:57–02:01<br>04.1 换一个可用模型 · 01·界02:01–02:09<br>22 添加 AI 接入，设为默认 · 04·界00:00–00:16 引00:16–00:32<br>22.8 断网重连后刷新 · 未录视频 | [model-binding](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts)、[agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)
F16.10 | 23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.1 自定义服务商校验 · 04·界03:23–03:47 引03:47–04:10<br>23.2 更正不可达的服务地址 · 04·界04:10–04:33 引04:33–04:55<br>23.3 断网重连后刷新 · 未录视频 | [provider-catalog-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/provider-catalog-view.test.tsx)
F16.11 | 22.5 查找依赖接入的助手 · 04·界02:00–02:09<br>22.6 删除前核对依赖 · 04·界02:09–02:18<br>23 用 API Key 接入其他服务商 · 04·界02:28–02:43 引02:43–02:58<br>23.3 断网重连后刷新 · 未录视频 | [model-binding](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts)
F17.01 | 24 创建项目助手，试问后分享 · 04·界04:55–05:18 聊05:18–05:41<br>24.3 Agent重名后更正 · 04·界06:16–06:28<br>24.10 断网重连后刷新 · 未录视频<br>27 为新助手复用飞书接入 · 04·界12:52–13:05 引13:05–13:20<br>27.1 断网重连后刷新 · 未录视频<br>28 开放部分查询，验证后收回 · 05·界00:00–00:36 聊00:36–01:04<br>28.4 断网重连后刷新 · 未录视频<br>31 在群里试用共享助手 · 05·界04:24–04:55 聊04:55–05:18<br>31.5 断网重连后刷新 · 未录视频 | [agent-create-loss](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/agent-create-loss.acceptance.mjs)、[agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)
F17.02 | 24 创建项目助手，试问后分享 · 04·界04:55–05:18 聊05:18–05:41<br>24.5 工作目录不可访问 · 04·界06:38–06:51<br>24.10 断网重连后刷新 · 未录视频 | [creation](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/creation.test.tsx)、[first-start](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/first-start.test.tsx)
F17.03 | 25 修改助手职责和任务转交 · 04·界07:12–07:18 引07:18–07:26<br>25.1 保存高级设置和职责 · 04·界07:26–07:37<br>25.6 断网重连后刷新 · 未录视频 | [agent-org-listing-routes](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/org/agent-org-listing-routes.test.tsx)、[agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)
F17.04 | 25 修改助手职责和任务转交 · 04·界07:12–07:18 引07:18–07:26<br>25.6 断网重连后刷新 · 未录视频 | [agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)、[run-all-harness-lifecycle](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/contract/e2e/run-all-harness-lifecycle.py)
F17.05 | 25.2 拒绝重复工具和模型 · 04·界07:37–07:51<br>25.3 调整优先工具 · 04·界07:51–08:06<br>27 为新助手复用飞书接入 · 04·界12:52–13:05 引13:05–13:20<br>27.1 断网重连后刷新 · 未录视频 | [entry-change](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/entry-change.acceptance.mjs)、[cell-draft](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts)
F17.06 | 52 停用、恢复或删除自建助手 · 08·界05:21–05:28 聊05:28–05:35<br>52.1 停用和恢复助手 · 08·界05:35–05:45<br>52.4 断网重连后刷新 · 未录视频 | [agent-directory](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/agent-directory.acceptance.mjs)、[run-daemon-restart-survival](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/contract/e2e/run-daemon-restart-survival.py)
F17.07 | 52 停用、恢复或删除自建助手 · 08·界05:21–05:28 聊05:28–05:35<br>52.2 取消重置后再确认 · 08·界05:45–05:55<br>52.4 断网重连后刷新 · 未录视频 | [main-agent-reset](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)
F17.08 | 52 停用、恢复或删除自建助手 · 08·界05:21–05:28 聊05:28–05:35<br>52.3 取消删除后再次确认 · 08·界05:55–06:05<br>52.4 断网重连后刷新 · 未录视频 | [agent-destroy-confirmation](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/contacts/agent-destroy-confirmation.test.tsx)、[main-agent-reset](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)
F17.09 | 24.3 Agent重名后更正 · 04·界06:16–06:28<br>24.4 在对话中更正重名 · 04·聊06:28–06:38<br>24.5 工作目录不可访问 · 04·界06:38–06:51<br>25 修改助手职责和任务转交 · 04·界07:12–07:18 引07:18–07:26<br>25.4 资料目录不可访问 · 04·界08:06–08:22<br>25.6 断网重连后刷新 · 未录视频 | [agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)
F17.10 | 26.7 取消绑定与重复推送 · 04·界12:09–12:25<br>27 为新助手复用飞书接入 · 04·界12:52–13:05 引13:05–13:20<br>27.1 断网重连后刷新 · 未录视频 | [agent-platform-bindings](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/contacts/agent-platform-bindings.test.tsx)、[lark-unbind](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/lark-unbind.acceptance.mjs)
F17.11 | 26.7 取消绑定与重复推送 · 04·界12:09–12:25<br>26.9 修改和删除消息流向 · 04·界12:36–12:52<br>27 为新助手复用飞书接入 · 04·界12:52–13:05 引13:05–13:20<br>27.1 断网重连后刷新 · 未录视频 | [cell-draft](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts)、[agent-edit-view](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-view.test.tsx)
F17.12 | 25 修改助手职责和任务转交 · 04·界07:12–07:18 引07:18–07:26<br>25.3 调整优先工具 · 04·界07:51–08:06<br>25.3.1 删除优先接收工具 · 未录视频<br>25.6 断网重连后刷新 · 未录视频<br>26.9 修改和删除消息流向 · 04·界12:36–12:52 | [cell-draft](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts)、[entry-change](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/agents/entry-change.acceptance.mjs)
F17.13 | 25 修改助手职责和任务转交 · 04·界07:12–07:18 引07:18–07:26<br>25.1 保存高级设置和职责 · 04·界07:26–07:37<br>25.5 两个窗口编辑同一助手 · 04·界08:22–08:32<br>25.6 断网重连后刷新 · 未录视频<br>27 为新助手复用飞书接入 · 04·界12:52–13:05 引13:05–13:20<br>27.1 断网重连后刷新 · 未录视频 | [agent-edit-controller](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)、[cell-draft](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/cell-draft.test.ts)

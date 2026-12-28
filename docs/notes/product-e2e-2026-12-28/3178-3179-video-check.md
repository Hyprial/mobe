# mobe 0.5.7 录像、固定提交和浏览器诊断

2026-12-28，上海时间。对照[交互矩阵](3178-3179-interactions.md)与[早期范围评估](3178-3179-assessment.md)。以下保存本次回填，录像时间和首轮诊断采用本次证据。#3139 的产品确认与 #3189 的指定包独立复验单列。

[对话与问答复核](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8150482095) · [本机 Agent 复核](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8150483941)

本轮共 56 PR，折合 1.87–2.80 人日。补齐原范围另估 62 PR，全量 118 PR，折合 3.93–5.90 人日。按每人日 20–30 PR 计算。两组各 4 项首轮本地测试，2 项通过、5 项失败、1 项受阻。辅助测试为两组共用的 14 项，只计一次。

## 复核材料与方法

9 个输入文件的 SHA-256 如下。用户提供的原片和诊断界面截图仅在本地报告中使用，未上传 GitHub。报告文件名为 `mobe-3178-3179-2b3f4e5e.html`，包含 110 张不同的设计画面与 27 张不同的实测截图，SHA-256 为 `C806B183A5D61F70173D4BEFB488E91E012FFD7B02A6C6C37C50828C2115CAE6`。

文件 | SHA-256
---|---
01 首次使用，邀请同事加入.mp4 | `43FA7A36257E1999947E50A0C21DA9BF27F7C5AF4A3D936236C07F763693D6F2`
02 认识同事，开始协作.mp4 | `F786B7761E17174CE65D5750B533103FC397E553099620CF3E8977CD00DFEF43`
03 在对话中推进工作.mp4 | `D74B569D98FF80C168A66A7A12530442DA363A45298E666A8C633A9A2F9E0A53`
04 创建并配置 Agent.mp4 | `661C8D99F2DF73C252D03985088073430FEC8D86ACD863B4C8BFC2D350A81C01`
05 开放服务，核对使用范围.mp4 | `FEFBE6F4551A2D8E43F7197C5B7ADBC43B8A59D612F0A6B2125F44729D48CA7B`
06 通过动态了解进度.mp4 | `E42CFA7794A9E0D987821BBAE8C7870ECD704AEDF189013D388B550B380B444E`
07 用手机接续电脑上的工作.mp4 | `1431B2B84E30F9AA6A2721AEE80A379573F85D9D73979E15590B2C2F25507A31`
08 管理成员和结束协作.mp4 | `0D4705D6D02B429BD106C1C13E5DA31A52B2F1EB366AEFDFD00A006465CC2236`
09 日常设置与账号维护.mp4 | `E92B060AFD707DBEC4BB2C3F24CCBF042E952E82D2196D7686F1A3E3CAC1B8E6`

本地诊断使用 `gui/tests/acceptance/product/` 的临时副本，生成测试账号和独立 home，运行单编号浏览器场景。记录每步完成及失败画面。下列实验变化仅用于定位，未改动工作树中原有的产品测试断言。

- F07.03 保留 30 秒原窗口超时，之后才刷新页面检查同一消息的收发。刷新分支不计免刷新成功。
- G13 第二轮只发倒序。F28.02 对照轮仅交换两次首问的先后顺序，问答结束即停止，不覆盖换话题和重新入群。
- F15.05 和 F17.07 复跑时按首问、首答各自的 ID 比较。每个场景重载后均有 3 次成功的历史读取，按发送返回的会话 ID 匹配请求均为 0。两条旧消息在成功返回的历史和当前对话各命中 2 条，证明在界面上依然可见。不能以此推断模型记忆是否清除。
- 普通 Code 私聊探针起初使用了本地模型不识别的词，未等到预期答案。另开全新环境，使用模型已支持的两组输入后，执行附件、草稿、搜索和取消删除后重新确认等检查。
- 辅助套件包含 `agents/{agent-create-loss,agent-directory,entry-change,main-agent-reset}` 和 `chat/{chat-daemon,group-daemon-flow,recap-draft}` 下的浏览器验收文件。静默重跑和延后回收仅为诊断。移动宽度场景使用桌面浏览器。

## 12 月 28 日 · W53 录像与实测复核 · 对话与问答（34 项）

**首轮本地结果**　G12、G13 通过。F07.03 首条私聊原窗未出现，F28.02 两轮交错问答均出现跨人错答。

本轮锁定产品源码提交 [2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)，核对 WSL 副本中 src/mobe 和 gui/src 与该提交的归档内容。浏览器为 Linux x86_64 的 Chrome for Testing 153.0.8010.12，1440×900。真实隔离 daemon，双账号使用本地登录与中继，问答使用 Pi 与本地确定性模型。首轮诊断脚本取本地工作树，含额外观测及对照操作，未合入该 SHA。无真实手机、外部平台授权或指定 macOS 安装包签收。

已按 [#3114 产品录像](https://github.com/Hyprial/mobe/issues/3114) 第 01–09 片定位并查看相关画面。表内为实际取帧时刻，部分编号只展示相关入口。实跑结果见下文，其他行只作源码或既有测试对照。以本次记录更新[原评估](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8149439371)与[首轮进度](https://github.com/Hyprial/mobe/issues/3178#issuecomment-8149445382)，本次未修改验收条件及复验勾选。

### 实验 A · F07.03 首条私聊 — FAIL

双账号、两个窗口。收件人停在「每周同步」，输入未发草稿，目标私聊为 0 行。发送方从名册点击发消息，收到一次成功回执。原窗等满 30 秒仍为 0 行，草稿原样保留。为定位问题，**只刷新收件页**，同一对象变成 1 行，点击后按原消息 ID 核对正文，收件人回信，发送端读到回信，切回群草稿仍在。未重发。刷新后的成功只作对照。移除成员后等 10 秒未匹配无权提示，不能据此判定仍可发送。跟踪 #1309、#2132。

### 实验 B · 两位成员对同一个 Code 提问

- **G12 本地 PASS。** 点候选后核对发言人、目标、原问题和新回复。直接输入同名文字时 mentions 为空，观察 2.5 秒模型请求增量 0，无关联回复。重选候选可再收到新答。
- **G13 本地 PASS。** 原脚本第二次显式给出反序词组。为对齐第 03 片 04:00，独立重跑时第二问仅发「倒序」，收到铅笔、松果，回复 ID 不同且指向第二问。原先引用的 02:28 是引用原文场景。
- **F28.02 本地 FAIL。** 甲为群成员，乙为群主。固定甲问松果、铅笔，乙问红茶、咖啡。两轮均先甲后乙各问一次「倒序」，只对调两人的首问次序。

首问顺序 | 甲收到 | 乙收到
---|---|---
先甲后乙 | 咖啡、红茶（错） | 咖啡、红茶（对）
先乙后甲 | 铅笔、松果（对） | 铅笔、松果（错）

单人对照成功，双人两轮均按最后一组物品倒序。本地模型按输入中的最后一对物品计算，未按测试编号或账号指定答案。错答仍关联本轮问题。该结果证明当前组合未达到按人隔离要求，不能单独定位到 daemon、Pi 或模型。首轮新话题在成员端等标签 10 秒超时，移除时输入框状态读取超时，重入后结论 BLOCKED。第二轮只复查两人问答。

### 额外点击与复跑

同一 Code 对话先发红茶、咖啡，再发松果、铅笔。点添加附件提示暂不可用，发送增量 0。输入旧草稿，新建页为空，切回原页草稿保持。打开搜索，Code 命中，当前页面可见的「红茶」「松果」分别检索均无匹配。

### 辅助测试边界

补充诊断共 14 个既有 GUI 测试。原脚本首轮全部在 GUI 目录断言停止。对比 gui/dist 与本地打包 _gui，仅后者多 release.json。仅在临时测试副本把启动路径期望从 gui 改为 src/mobe/_gui 后重跑，10 通过、4 失败、0 跳过。失败包括重置清单实际多出一个附加 harness 成员、静默私聊多读一次 agent.list、1440 和 390 像素两种宽度均未读到预期 evicted。单独重跑静默私聊仍失败。两种宽度仅把会话回收触发延后 2 秒后 2/2 通过，此对照未改产品，也未覆盖首轮失败。

### 逐项录像对照和工作量

沿用上轮工作拆分，本轮 **27 PR，0.90–1.35 人日**。后续 31 PR。全量 **58 PR，1.93–2.90 人日**。按每人日 20–30 PR 估算，每行按本轮与后续之和除以 30 和 20，保留两位小数，总计直接按未舍入的 PR 数计算。均为研发估算，未计外部审批、排队及独立复验。

| 编号与入口 | 详片 · 片内时间 | 画面观察 | 固定提交依据与核对结果 | 本轮＋后续 PR | 合计人日 |
|---|---|---|---|---|---|
| **F07.03** 从名册发私聊 | 02 · 01:36、01:39 | 由通讯录进入私聊，空窗→首条消息。未展示对端自动出现 | [源码 L60-72](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/use-conversation-directory.ts#L60-L72) 目录订阅与原窗刷新分开验证，见实验 A | 2＋0 | 0.07–0.10 |
| **F10.01** 从最近会话返回 | 03 · 01:45、02:11 | 打开 Code 对话，从标题进入资料 | [源码 L137-159](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/recents-view-model.ts#L137-L159) 按对象合并会话。核对返回目标及未读合计 | 1＋0 | 0.03–0.05 |
| **F10.02** 新建真人私聊 | 02 · 01:36 | 通讯录选择真人后出现空私聊 | [源码 L39-53](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/new/ChatNewView.tsx#L39-L53) 目标行有打开动作。核对同名用户标识与撤权 | 1＋0 | 0.03–0.05 |
| **F10.03** 给指定 Agent 发消息 | 05 · 04:12、04:16 | 提供方停用后切回使用方原会话 | [测试 L169-199](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx#L169-L199) 现有目标校验。不能从旧答推断停用后可接新任务 | 1＋0 | 0.03–0.05 |
| **F10.04** 再开一个对话 | 03 · 02:15、02:18 | 新对话 2 有草稿，新对话 3 输入框为空 | [测试 L580-596](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat/chat-view.test.tsx#L580-L596) 实点新建后输入为空，切回原标签仍是旧草稿 | 1＋0 | 0.03–0.05 |
| **F10.07** 置顶与取消置顶 | 03 · 00:23、00:25、00:26 | 置顶后移到首行，取消置顶后恢复顺序 | [源码 L85-106](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/RecentsView.tsx#L85-L106) 该行渲染未提供置顶与取消动作 | 0＋2 | 0.07–0.10 |
| **F10.08** 标为未读以便稍后处理 | 03 · 00:27、00:28、00:29 | 标为未读后出现绿点，菜单变为标为已读 | [源码 L76-95](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/recents-view-model.ts#L76-L95) 能计算未读，手动改回未读需独立验证 | 1＋2 | 0.10–0.15 |
| **G11** 双向发送普通消息 | 02 · 06:53、06:55 | 两人窗口显示同一条群消息 | [测试 L118-140](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs#L118-L140) 已有群发送路径，需双向核对消息标识 | 1＋0 | 0.03–0.05 |
| **G12** 提及指定 Agent | 03 · 03:52、03:56 | 先发同名文字，再向 Code 提问得到编号 | [源码 L241-267](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/group/group-send.ts#L241-L267) 发送时另取成员标识，见实验 B | 1＋0 | 0.03–0.05 |
| **G13** 换序追问 | 03 · 03:56、04:00 | 松果、铅笔→倒序后铅笔、松果 | [源码 L135-162](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/daemon-api/group-post.ts#L135-L162) 已核第二轮新答与原问题关联，见实验 B | 计入 G12 | 不重复计 |
| **G14** 切换群内对话 | 03 · 00:38、00:55 | 群内有主对话与另一个话题，选中项变化 | [源码 L23-42](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/controller/group-tabs.ts#L23-L42) 读取所选对话归属，需验证返回时仍选原话题 | 1＋1 | 0.07–0.10 |
| **G15** 从动态回到群聊 | 06 · 05:30、05:32 | 从动态评论跳回群中带引用的消息 | [源码 L24-50](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/controller/route-bridge.ts#L24-L50) 有会话路由，仍须验证准确定位与失权 | 1＋2 | 0.10–0.15 |
| **G38** 从提及通知定位原话 | 03 · 06:08、06:10 | 从角标进入群，提及原句有高亮框 | [源码 L53-75](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/notifications/impl/NotificationsPopoverView.tsx#L53-L75) 通知有打开事件，单凭点击回调不能证明定位 | 0＋3 | 0.10–0.15 |
| **F12.01** 保留编辑中的消息 | 03 · 00:38、01:01 | 换话题仍有草稿标识，回原群发送后消失 | [源码 L64-88](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/tab-drafts.ts#L64-L88) 实测私聊切回保留旧草稿，未验证移除后重入 | 1＋0 | 0.03–0.05 |
| **F12.02** 发送与重试文字 | 03 · 01:25 | 断开连接后提示草稿已保留 | [源码 L203-218](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/group/group-send.ts#L203-L218) 辅助测试丢失私聊发送回执后恢复通过，未覆盖全部离线分支 | 1＋0 | 0.03–0.05 |
| **F12.03** 引用原消息 | 03 · 01:34、01:37 | 选引用后发出的气泡带原文 | [源码 L93-108](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageRow.tsx#L93-L108) 辅助测试已发送带引用消息，失权原文未验 | 1＋1 | 0.07–0.10 |
| **F12.04** 区分文字和真正提及 | 03 · 03:53、03:54、03:56 | 手输 @Code 文字与实际提问分两条 | [源码 L84-102](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/composer/mention-model.ts#L84-L102) 候选插入与纯文字分开，见实验 B | 1＋0 | 0.03–0.05 |
| **F12.05** 添加或移除附件 | 03 · 03:25、03:27 | 附件显示文件名和移除入口，随后只发正文 | [源码 L144-150](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/composer/Composer.tsx#L144-L150) 实点提示添加附件暂不可用，新增发送请求 0 次 | 0＋4 | 0.13–0.20 |
| **F12.08** 保存与取消保存消息 | 03 · 05:40、05:43 | 已保存筛选中有记录，随后提示已取消保存 | [源码 L93-108](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageRow.tsx#L93-L108) 普通消息该操作区未见保存，动态收藏不能抵扣 | 0＋3 | 0.10–0.15 |
| **F12.09** 复制单条消息 | 03 · 01:18、01:19 | 提示已复制后，输入框出现原消息正文 | [源码 L93-108](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageRow.tsx#L93-L108) 该操作区只见回复，需核对剪贴板仅含正文 | 1＋1 | 0.07–0.10 |
| **F12.10** 让多个 Agent 分别接收任务 | 03 · 03:37 | 同一消息提及 Code 和项目助手，两者分别答复 | [源码 L144-162](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/daemon-api/group-post.ts#L144-L162) 支持多个成员标识，分别核对派单及回复 | 1＋0 | 0.03–0.05 |
| **F13.01** 搜索会话 | 03 · 05:11 | 离线搜索出现重试按钮 | [源码 L96-120](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-search/impl/search-view-model.ts#L96-L120) 实搜 Code 命中，断网重试未验 | 1＋0 | 0.03–0.05 |
| **F13.02** 按消息查上下文 | 03 · 05:00、05:27 | 有搜索浮层、分类与离线重试 | [源码 L110-124](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-search/impl/search-view-model.ts#L110-L124) 同窗可见红茶和松果，分别检索均无匹配。源码仅查标题和预览 | 1＋2 | 0.10–0.15 |
| **F13.03** 核对失权后的搜索 | 03 · 05:58、06:01 | 移除后原群只读，检索群名无匹配 | [源码 L60-72](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/use-conversation-directory.ts#L60-L72) 会过滤限制群。重开后还需检查旧搜索结果与预览 | 1＋0 | 0.03–0.05 |
| **F13.05** 集中找回草稿 | 08 · 03:38 | 退群重开后搜索草稿列表为空 | [源码 L73-105](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-search/impl/SearchView.tsx#L73-L105) 现有搜索入口需补草稿清单与失权隔离 | 0＋2 | 0.07–0.10 |
| **F13.06** 按发言人搜索 | 03 · 04:49、04:51 | 群内按发言人查询得到两条消息 | [源码 L110-116](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-search/impl/search-view-model.ts#L110-L116) 标题和预览匹配无法提供按发言人过滤 | 0＋3 | 0.10–0.15 |
| **F14.01** 建立群内新对话 | 03 · 00:06 | 群内对话弹窗填写名称并创建 | [源码 L81-105](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/controller/group-tabs.ts#L81-L105) 创建后读回校验群及标题，需实测重复提交 | 1＋0 | 0.03–0.05 |
| **F14.02** 切换并返回标签 | 03 · 00:38、00:55 | 同一群可切换主对话及新话题 | [源码 L106-143](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/controller/group-tabs.ts#L106-L143) 核对所选标签和输入草稿，勿串到主对话 | 1＋0 | 0.03–0.05 |
| **F14.04** 跨对话找回消息 | 03 · 00:51、00:55 | 从另一群返回非默认话题定位原文 | [源码 L110-124](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-search/impl/search-view-model.ts#L110-L124) 目录过滤缺少全量内容检索，文件找回依赖 F12.05 | 0＋2 | 0.07–0.10 |
| **F28.01** 翻阅历史 | 03 · 05:19 | 加载更早消息失败，当前页仍显示 | [源码 L137-155](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageList.tsx#L137-L155) 有顶部加载及失败提示，核对恢复后不重复 | 1＋0 | 0.03–0.05 |
| **F28.02** 核对多人问答 | 03 · 02:56、03:01、03:15 | 两人分问两组物品，各自倒序，新话题另问 | [源码 L241-267](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/group/group-send.ts#L241-L267) 双账号交错后出现错答，见实验 B | 1＋0 | 0.03–0.05 |
| **F28.03** 检查提交后的回执 | 07 · 06:46、06:50 | 已写入会话不变，接收情况由尚未核实变为已收到 | [源码 L176-200](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/message-view-model.ts#L176-L200) 区分本机写入、收取、已读，禁止合为一个成功状态 | 1＋2 | 0.10–0.15 |
| **F28.05** 核对单条消息详情 | 07 · 06:46、06:50 | 详情显示发送人、时间、主对话、设备及重新核实 | [源码 L93-108](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageRow.tsx#L93-L108) 行内回执不覆盖可重查详情弹窗 | 1＋1 | 0.07–0.10 |
| **F29.01** 恢复中断的消息流 | 09 · 01:13、02:06 | 诊断页显示连接，另有后台重启中画面，未展示消息恢复 | [源码 L23-45](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/use-history-subscription.ts#L23-L45) 辅助测试中停止并重启 daemon 后恢复通过 | 1＋0 | 0.03–0.05 |

## 12 月 28 日 · W53 录像与实测复核 · 本机 Agent（31 项）

**首轮本地结果**　F15.05、F17.07 重置后旧问答仍可见，F17.06 正常启停和重启通过、丢回执断言失败，F17.01 受阻于创建流程。

本轮锁定产品源码提交 [2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)，核对 WSL 副本中 src/mobe 和 gui/src 与该提交的归档内容。浏览器为 Linux x86_64 的 Chrome for Testing 153.0.8010.12，1440×900。真实隔离 daemon，双账号使用本地登录与中继，问答使用 Pi 与本地确定性模型。首轮诊断脚本取本地工作树，含额外观测及对照操作，未合入该 SHA。无真实手机、外部平台授权或指定 macOS 安装包签收。

已按 [#3114 产品录像](https://github.com/Hyprial/mobe/issues/3114) 第 01–09 片定位并查看相关画面。表内为实际取帧时刻，部分编号只展示相关入口。实跑结果见下文，其他行只作源码或既有测试对照。以本次记录更新[原评估](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8149441396)与[首轮进度](https://github.com/Hyprial/mobe/issues/3179#issuecomment-8149446831)，本次未修改验收条件及复验勾选。

### 实验 C · 两类重置均 FAIL，按第 08、09 片分别判断

主助手和自建 Code 分别在独立环境中执行取消与确认，随后各用新环境复跑一次。发红茶、咖啡，取消重置，核对没有提交重置，原问答和配置未变。「反过来」得到咖啡、红茶。再确认重置，核对只提交一次，重载并重新进入同一 Agent。首轮按发送返回的会话 ID 等历史请求超时。第二轮改按重置前首问和首答的**两条消息 ID**跨成功历史响应及页面逐条查找。

对象 | 录像明确要求 | 确认后实测
---|---|---
F15.05 主助手 | 第 09 片 00:03 清本机配置及本人对话，保留模型账号 | Agent ID 不变，模型和接入字段清空，模型账号的密钥 ID 集合未变。页面仍显示旧问答 2/2，历史响应亦命中 2/2。重新配置未找到预期取消按钮
F17.07 自建 Code | 第 08 片 05:50 清本人私聊和上下文，保留配置与工作目录 | Agent ID 不变，模型和接入由有值变空，工作目录改变。页面与历史响应各命中旧消息 2/2。另测丢回执时未等到列表回读

**更正上次的历史未知结论。** 两种重置后旧消息都仍然可见。重置后模型上下文是否沿用未证实。当前[弹窗说明](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/panel/reset/ResetAgentDialog.tsx#L40-L45)与[后台清除和保留字段](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py#L58-L66)说明了实现方向。#3139 的保留表待裁定，不能把当前实现记作符合录像。

### 实验 D · F17.01 创建流程 BLOCKED

实点创建 → 运行，页面为「添加本机模型账号」「添加 harness」和共享网关，脚本等待「接入新的 AI」10 秒超时。添加默认 Pi 后点选择模型，页面显示 Magpie 检查失败和「允许并读取模型」，未出现目标模型。另一路未匹配助手创建确认框。**未完成双实例表单创建。** 作为对照，另跑创建回执丢失测试，提交 1 次、丢回执 1 次，通讯录、重载和 IPC 核对只有 1 个对象。该结果只验证创建防重。

### 实验 E · F17.06 正常路径通过，丢回执检查 FAIL

预建 Code 和 Review，各自应答且会话不同。停 Code 后 Review 仍可回答。重启 daemon，Review 恢复且 Code 保持停用。界面确认 Pi 工作目录后恢复 Code，核对 Agent ID、原会话及历史。另一次拦住成功停用回执，界面开关在放回回执前已关闭，脚本要求仍开启的断言失败。后续恢复未完成，未据此判定重复停用。

### 辅助测试边界

补充诊断共 14 个既有 GUI 测试。原脚本首轮全部在 GUI 目录断言停止。对比 gui/dist 与本地打包 _gui，仅后者多 release.json。仅在临时测试副本把启动路径期望从 gui 改为 src/mobe/_gui 后重跑，10 通过、4 失败、0 跳过。失败包括重置清单实际多出一个附加 harness 成员、静默私聊多读一次 agent.list、1440 和 390 像素两种宽度均未读到预期 evicted。单独重跑静默私聊仍失败。两种宽度仅把会话回收触发延后 2 秒后 2/2 通过，此对照未改产品，也未覆盖首轮失败。

### 逐项录像对照和工作量

沿用上轮工作拆分，本轮 **29 PR，0.97–1.45 人日**。后续 31 PR。全量 **60 PR，2.00–3.00 人日**。按每人日 20–30 PR 估算，每行按本轮与后续之和除以 30 和 20，保留两位小数，总计直接按未舍入的 PR 数计算。均为研发估算，未计外部审批、排队及独立复验。

| 编号与入口 | 详片 · 片内时间 | 画面观察 | 固定提交依据与核对结果 | 本轮＋后续 PR | 合计人日 |
|---|---|---|---|---|---|
| **F15.01** 首次设置 mobé | 01 · 01:59 | 首次设置提供工具、接入、模型与启动按钮 | [测试 L312-343](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx#L312-L343) 设置入口已有测试，手机选执行电脑未实测 | 1＋2 | 0.10–0.15 |
| **F15.02** 核对首答 | 01 · 03:48、03:51.8 | 核对材料、填写计划，追问倒序后互换 | [测试 L484-500](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/chat-entry/main-agent.test.tsx#L484-L500) 实跑用红茶、咖啡确认同一对话两轮回答。仅用本地模型 | 1＋0 | 0.03–0.05 |
| **F15.03** 建群失败后改用手动操作 | 02 · 04:50、05:54 | 助手创建请求可取消，另有手动建群后的空群 | [源码 L35-63](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/new/GroupNewView.tsx#L35-L63) 两段未展示同一次失败续接。须由本人复核群名与成员 | 1＋0 | 0.03–0.05 |
| **F15.05** 重置主助手 | 09 · 00:03、00:05 | 重置清本机配置及本人对话，模型账号保留 | [源码 L58-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py#L58-L66) 实测确认后旧问答仍可见，见实验 C | 2＋0 | 0.07–0.10 |
| **F15.06** 停用和重新启用个人助手 | 09 · 00:25、00:31 | 主助手面板有停用，重新启用后收到回答 | [源码 L88-99](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/panel/AgentPanelView.tsx#L88-L99) 开关绑定后台状态。普通 Agent 启停不覆盖主助手 | 1＋0 | 0.03–0.05 |
| **F15.07** 查看进度和停止任务 | 07 · 07:44、07:48 | 手机显示任务详情和停止，电脑随后显示已停止 | [源码 L93-108](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/message/MessageRow.tsx#L93-L108) 当前消息操作区未见跨端停止，未做真机验证 | 0＋3 | 0.10–0.15 |
| **F15.08** 只批准一次发布动态 | 06 · 02:39、02:40 | 手机有拒绝和仅批准这一次，拒绝后显示未获同意 | [源码 L200-212](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/feed/impl/blocks/feed-blocks-api.ts#L200-L212) 发布写请求不能证明单次授权或拒绝后零发布 | 0＋4 | 0.13–0.20 |
| **F16.01** 查看已有 AI 接入 | 04 · 00:14、00:53 | 两种接入列出默认及连接状态，编辑页可改名 | [源码 L341-356](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/provider-accounts-api.ts#L341-L356) 有列表和结构校验，需分别覆盖空列表和读取失败 | 1＋0 | 0.03–0.05 |
| **F16.02** 使用账号登录 | 01 · 02:35、02:41 | 浏览器登录授权、取消，后续回到主助手 | [源码 L70-106](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/views/SubscriptionLoginDialog.tsx#L70-L106) 有取消与打开地址，本轮未连接真实订阅账号 | 1＋1 | 0.07–0.10 |
| **F16.03** 使用 API Key | 01 · 03:09 | 无效密钥提示检查后重试 | [源码 L373-379](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/provider-accounts-api.ts#L373-L379) 只接受 ready 且匹配服务商的结果。未提交真实密钥 | 1＋1 | 0.07–0.10 |
| **F16.04** 检查账号连接 | 04 · 02:23、02:24 | 检查连接后出现执行电脑在线和可用模型 | [测试 L76-92](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/model/local-model-accounts.test.tsx#L76-L92) 网关不可达有重查测试，缺指定账号和模型探测结果 | 1＋0 | 0.03–0.05 |
| **F16.05** 停用或恢复模型账号 | 04 · 01:58 | 已停用状态提供恢复操作 | [源码 L112-130](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/views/provider-screen/ProviderDirectoryRow.tsx#L112-L130) 开关影响本机网关，需验证其他账号和在途任务不受影响 | 1＋0 | 0.03–0.05 |
| **F16.06** 删除接入 | 04 · 02:25、02:27 | 对话框列出影响，确认后剩余接入为空 | [源码 L406-411](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/provider-accounts-api.ts#L406-L411) 按账号或密钥 ID 移除。另验取消和丢回执重读 | 1＋1 | 0.07–0.10 |
| **F16.07** 安装缺少的工具 | 01 · 02:16 | 缺少工具时显示安装进度及取消安装 | [源码 L359-364](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/provider-accounts-api.ts#L359-L364) 安装、查询和取消按能力开放，未在配对设备安装 | 1＋2 | 0.10–0.15 |
| **F16.08** 设置默认 AI 接入 | 04 · 01:18、01:21 | 新建时预选默认接入，创建后进入新助手 | [源码 L38-64](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/RunSection.tsx#L38-L64) 当前显示共享网关账号，不能推断只改变新助手默认值 | 0＋2 | 0.07–0.10 |
| **F16.09** 选择并验证模型 | 01 · 02:06 | 设置页接入下方有具体模型选择 | [测试 L271-303](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts#L271-L303) 有绑定校验测试，模型列表读取受实验 D 环境限制 | 1＋0 | 0.03–0.05 |
| **F16.10** 配置自定义服务商 | 04 · 03:39 | 自定义地址使用外部 HTTP 时出现校验提示 | [源码 L32-51](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/model/impl/views/provider-screen/settings/CustomProvider.tsx#L32-L51) 允许 HTTPS 和本机回环，拒绝带账号、参数或片段的地址 | 1＋0 | 0.03–0.05 |
| **F16.11** 删除前查找依赖 | 04 · 02:05、02:06、02:08 | 从使用此接入的 Agent 进入编辑页 | [测试 L53-86](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/model-binding.test.ts#L53-L86) 可读单项绑定，缺完整反向依赖清单证据 | 0＋2 | 0.07–0.10 |
| **F17.01** 创建 Agent | 04 · 05:03、05:04、05:07 | 创建表单提交后自动入聊、提示已启动并试问 | [源码 L26-64](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/RunSection.tsx#L26-L64) 运行页实测为共享网关和添加 harness，见实验 D | 2＋0 | 0.07–0.10 |
| **F17.02** 创建后自动启动 | 04 · 06:47、06:49、06:50 | 拒绝不可访问目录，改回合法目录后提示启动 | [源码 L36-68](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/launch/creation.ts#L36-L68) 创建回读与启动分开。未跑通两次表单创建 | 1＋0 | 0.03–0.05 |
| **F17.03** 编辑 Agent | 04 · 07:16、07:34 | 编辑职责后回对话并提示已保存 | [源码 L28-50](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/BasicsSection.tsx#L28-L50) 有名字和职责编辑，另验重开保值与取消 | 1＋2 | 0.10–0.15 |
| **F17.04** 更换 AI 接入或模型 | 04 · 07:16 | 基本设置展示模型与 AI 工具 | [源码 L54-91](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/HarnessMemberEditor.tsx#L54-L91) 当前按成员配置，需检查失败回退与旧会话 | 1＋2 | 0.10–0.15 |
| **F17.05** 设置任务转交 | 04 · 07:46、08:00 | 相同工具和模型被拒，第二工具可设为优先 | [源码 L41-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/MembersSection.tsx#L41-L66) 已能添加成员，任务转交和优先级需分别验证 | 0＋3 | 0.10–0.15 |
| **F17.06** 停用与恢复 | 08 · 05:42、05:44 | 停用后有恢复操作，恢复后有提示 | [源码 L141-150](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/launch/prepare.ts#L141-L150) Pi 启动需确认工作目录。正常重启验证与丢回执分开，见实验 E | 2＋0 | 0.07–0.10 |
| **F17.07** 重置自建 Agent | 08 · 05:50、05:54 | 清本人私聊和上下文，配置和工作目录保留 | [源码 L58-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/src/mobe/core/app/application/actors/agents_admin/main_agent/reset.py#L58-L66) 实现把模型和目录列为清除、对话列为保留，见实验 C | 1＋2 | 0.10–0.15 |
| **F17.08** 删除自建 Agent | 08 · 06:03、06:04 | 确认删除后返回主助手 | [源码 L121-137](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/panel/DeleteAgentDialog.tsx#L121-L137) 实点取消后原 ID 在，再开确认后列表不含该 ID。未验丢回执 | 1＋0 | 0.03–0.05 |
| **F17.09** 保存时自动检查 | 04 · 06:25、06:47、08:17 | 重名、工作目录和资料目录均有错误提示 | [源码 L66-81](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/AgentEditView.tsx#L66-L81) 创建按钮检查空名。不能据此声称三类校验均覆盖 | 1＋1 | 0.07–0.10 |
| **F17.10** 绑定平台应用 | 04 · 12:58 | 配置平台时选择飞书账号及默认路由 | [源码 L24-41](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/FlowSection.tsx#L24-L41) 已有平台成员列表，本轮未绑定真实平台应用 | 1＋2 | 0.10–0.15 |
| **F17.11** 设置消息流向 | 04 · 12:42、12:46 | 指定来源、目标和路由，移除后仅留添加入口 | [源码 L47-70](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/ConnectionEditor.tsx#L47-L70) 有流向编辑，未验证外部消息到达 | 1＋0 | 0.03–0.05 |
| **F17.12** 删除接收 AI 工具 | 04 · 08:00 | 工具菜单有删除，未展示被流向依赖时的删除结果 | [源码 L41-66](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/agents/impl/edit/sections/MembersSection.tsx#L41-L66) 成员列表不证明清理关联流向。25.3.1 无独立录像 | 1＋0 | 0.03–0.05 |
| **F17.13** 保存基本和高级设置 | 04 · 08:28、08:31 | 两窗口编辑同一助手，冲突提示配置已更新 | [测试 L144-168](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/tests/features/agents/edit/agent-edit-controller.test.tsx#L144-L168) 有冲突保留草稿测试，需双窗验证不能覆盖新版本 | 1＋1 | 0.07–0.10 |

# #3178 对话与问答首轮验收记录

2026-12-28，上海时间。固定产品基线 [2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c](https://github.com/Hyprial/mobe/commit/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c)。WSL Linux x86_64 隔离工作副本，本地构建的 GUI、真实 Chromium、daemon、Pi、本地模型替身和隔离账号。仅记录开发诊断。没有 GitHub Actions 批次、正式候选包或独立签收。

## 12 月 28 日晚浏览器诊断

四项共 27 个结果字段，含汇总字段。G12、G13 通过，F07.03、F28.02 失败。首信刷新后对照不计入原窗口通过。

| 编号 | 结论 | 实测与限制 |
|---|---|---|
| F07.03 | FAIL | 名单行发首信和草稿保留通过。原窗口等 30 秒没出现新私聊，刷新才可完成一来一回。群主直接添加、成员免刷新见群、两边发言通过。资料页入口与失权提示未通过。 |
| G12 | PASS | 选择 Code 后收到关联答复。手输同名文本没有产生提及，也未触发本地模型。重新选择后再次得到新答。 |
| G13 | PASS | 第二问只发「倒序」，不提供答案。检查新答复标识、作者、所答问题及顺序，第三问重新得到正序。 |
| F28.02 | FAIL | 初次成员追问失败、群主追问通过。交换首问先后仍失败。新话题及重入追问未通过。四条对照中重入只看见第 4 条，未覆盖失权搜索、旧链接或离线缓存。 |

原会话按各编号调用浏览器脚本，经 execute.decode 核对字段、令牌、提交和批次。 各次运行独立。单组 3178 用于诊断，正式结论仍需同批全量和独立复验。原会话的脚本与 Python 汇总混合了多个分组，不能作为拆分后的通过数。拆分后的复跑结果见对应 PR。

## 录像与范围依据

[产品旅程](https://github.com/Hyprial/mobe/issues/3114) · [范围确认](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8151393280)。录像只用于核对操作预期。下表为 12 月 28 日较早的录像核对摘录，后续诊断以上表为准。

| 编号与入口 | 详片与时间 | 画面观察 | 固定提交依据与核对结果 | 当时估算的本轮与后续 PR | 合计人日 |
|---|---|---|---|---|---|
| **F07.03** 从名册发私聊 | 02 · 01:36、01:39 | 由通讯录进入私聊，空窗→首条消息。未展示对端自动出现 | [源码 L60-72](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat/impl/recents/use-conversation-directory.ts#L60-L72) 目录订阅与原窗刷新分开验证，见实验 A | 2＋0 | 0.07–0.10 |
| **G12** 提及指定 Agent | 03 · 03:52、03:56 | 先发同名文字，再向 Code 提问得到编号 | [源码 L241-267](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/group/group-send.ts#L241-L267) 发送时另取成员标识，见实验 B | 1＋0 | 0.03–0.05 |
| **G13** 换序追问 | 03 · 03:56、04:00 | 松果、铅笔→倒序后铅笔、松果 | [源码 L135-162](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/daemon-api/group-post.ts#L135-L162) 已核第二轮新答与原问题关联，见实验 B | 计入 G12 | 不重复计 |
| **F28.02** 核对多人问答 | 03 · 02:56、03:01、03:15 | 两人分问两组物品，各自倒序，新话题另问 | [源码 L241-267](https://github.com/Hyprial/mobe/blob/2b3f4e5eb85a24ef23ecf1476ebe139fe4c0df2c/gui/src/features/chat-channels/impl/group/group-send.ts#L241-L267) 双账号交错后出现错答，见实验 B | 1＋0 | 0.03–0.05 |

## 交互步骤

下列步骤摘自 12 月 28 日的交互矩阵，列出待核对的预期，不能由表中步骤推断已经执行。以最新范围决定为准。

## F07.03　从名册发私聊

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 首轮 · 旅程 09.8、09.9、12、12.12

- **开始前**　已核对目标群主的组织和账号
- **准备**　首次私聊的双账号，另备无权场景
- **结果**　目标账号收到普通消息，最近会话更新
- **已有参考**　[user-dm-acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/scripts/user-dm-acceptance.mjs)、[people-direct.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/people-direct.test.tsx)　双端收发、已打开私聊的首信发现

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F07.03-01 | action | B | 其他会话 | 打开 | 最近列表尚无 A 的私聊
F07.03-02 | action | B | 输入框 | 写入“待办草稿” | 原会话保留未发文字
F07.03-03 | action | A | 当前组织 | 展开 | 显示目标组织
F07.03-04 | action | A | 组织名册 | 进入成员页 | 可核对群主身份
F07.03-05 | action | A | 账号搜索框 | 输入 B 的账号 | 唯一命中目标账号
F07.03-06 | action | A | 成员资料 | 打开 | 组织和账号均匹配 B
F07.03-07 | action | A | 发消息 | 点击 | 进入 B 私聊，未向群发送
F07.03-08 | action | A | 输入框 | 填写完整群名和本轮唯一标记 | 正文与目标正确
F07.03-09 | action | A | 发送 | 点击 | 只提交一次普通消息
F07.03-10 | outcome | B | 最近会话 | 原窗观察 30 秒，不预开或刷新 | 新私聊自动出现一次，页面文档未更换
F07.03-11 | outcome | B | 原输入框 | 保持当前会话 | 原会话仍打开，草稿原样保留
F07.03-12 | outcome | B | 新私聊行 | 打开 | 发送人是 A，正文和标记一致且只有一条
F07.03-13 | outcome | B | 输入框 | 键入本轮回复 | 目标仍为 A
F07.03-14 | outcome | B | 发送 | 点击 | 提交一次回复
F07.03-15 | outcome | A | 私聊记录 | 等待回信 | 同一私聊收到 B 的本轮回复
F07.03-16 | outcome | B | 原会话行 | 切回 | “待办草稿”仍在
F07.03-17 | recovery | A | 成员名单行 | 在无联系权限的独立场景尝试发消息 | 显示原因，不能发送
F07.03-18 | recovery | A | 当前群记录 | 检查本轮标记 | 没有误发到群，也没有新增私聊消息
F07.03-19 | action | A | 名单行的发消息 | 另用新账号对直接点击 | 跳过资料页仍定位到正确账号

## G12　提及指定 Agent

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 首轮 · 旅程 12、12.12、17、17.4、18.1、31、31.5

- **开始前**　孙借用已加入目标群，Code 在群内可用
- **准备**　群成员、群主、Code
- **结果**　孙借用在原群收到 Code 的新答复，物品和顺序与本轮提问一致
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)、[group-daemon-flow.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs)　候选选择、群消息与回复

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G12-01 | action | A | 成员输入框 | 输入 @ | 展示候选
G12-02 | action | A | Code 候选 | 选中 | 形成对 Code 的有效提及
G12-03 | action | A | 输入框 | 要求给松果、铅笔按序编号 | 保留已选提及
G12-04 | action | A | 发送 | 点击 | 由成员本人向原群发送
G12-05 | outcome | A | 成员端回答 | 核对本轮新回复 | 作者为 Code，原群内先松果后铅笔，非群主代问或私聊
G12-06 | recovery | A | 输入框 | 手输同名文本 | 没有结构化提及
G12-07 | recovery | A | 发送 | 点击 | 不形成对 Code 的派单
G12-08 | recovery | A | 输入框 | 重新输入 @ | 重新出现候选列表
G12-09 | recovery | A | 提及候选 | 点选 Code | 恢复有效提及，下一次问题可正常提交

## G13　换序追问

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 首轮 · 旅程 12、12.12、17、17.4、18.1

- **开始前**　已收到 Code 对松果、铅笔这一示例的首答
- **准备**　Code 已完成首轮回答
- **结果**　收到新答复，先铅笔后松果
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)　候选重选

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G13-01 | action | A | 首答气泡 | 记录本轮前一条回复标识 | 原顺序为松果、铅笔
G13-02 | action | A | 输入框 | 再次输入 @ | 候选可用
G13-03 | action | A | Code 候选 | 点击 | 选中同一 Agent
G13-04 | action | A | 输入框 | 要求按铅笔、松果重新编号 | 顺序与首问相反
G13-05 | action | A | 发送 | 点击 | 形成第二个问题
G13-06 | outcome | A | 新答复 | 比对两次回复标识和作者 | 新消息关联第二问，Code 先答铅笔后答松果
G13-07 | recovery | A | 原问题和回复 | 对照旧答或错序样本 | 旧标识或错序判失败，不能以重试覆盖
G13-08 | recovery | A | Code 候选 | 按首问路径重新选择 | 可发起单独的新一轮验证

## F28.02　核对多人问答

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 历史、回执与断线 · 首轮 · 旅程 17、17.1、17.2、17.4

- **开始前**　两位成员均能在同一群提及目标 Agent
- **准备**　两位群成员、同一 Code、新话题
- **结果**　孙借用 收到铅笔、松果。程开放收到咖啡、红茶
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)、[run-group-conversation.py](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/contract/e2e/run-group-conversation.py)　群操作和提及基础

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F28.02-01 | action | A | 每周同步提及 | 从 @ 列表选 Code | 提问者为孙借用
F28.02-02 | action | A | 输入框 | 要求编号松果、铅笔 | 本轮物品可见
F28.02-03 | action | A | 发送 | 点击 | 首答依次为松果、铅笔
F28.02-04 | action | B | 同群提及 | 程开放点选 Code | 同群同 Agent，提问账号不同
F28.02-05 | action | B | 输入框 | 要求编号红茶、咖啡 | 不含 A 的物品
F28.02-06 | action | B | 发送 | 点击 | 首答依次为红茶、咖啡
F28.02-07 | action | A | Code 候选 | 重新点选 | 指向原 Agent
F28.02-08 | action | A | 发送 | 只问“倒序” | 产生新问题
F28.02-09 | outcome | A | 新答复 | 核对本轮关系、作者和顺序 | 孙借用收到铅笔、松果
F28.02-10 | action | B | Code 候选 | 重新点选 | 仍在同一群
F28.02-11 | action | B | 发送 | 只问“倒序” | 产生另一条新问题
F28.02-12 | outcome | B | 新答复 | 核对本轮关系、作者和顺序 | 程开放收到咖啡、红茶，无 A 的物品
F28.02-13 | recovery | A | 新话题标签 | 打开无前文的话题 | 输入框未带入旧问题
F28.02-14 | recovery | A | Code 候选 | 在新话题点选 | 目标正确
F28.02-15 | recovery | A | 发送 | 只问“倒序” | 不得复用任一旧物品组合
F28.02-16 | recovery | A | 发送 | 退出重入后再次提及并问“倒序” | 新成员身份不继承旧上下文

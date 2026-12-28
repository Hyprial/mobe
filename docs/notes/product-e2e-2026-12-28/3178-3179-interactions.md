# mobe 0.5.7 交互覆盖矩阵

2026-12-28 · dev `6147ea56fd196bf3e6742ffa2fb609b419d6646f` · 65 个产品编号，725 个步骤。产品验收尚未执行。

- **执行基线**　以 2026-12-28 的 dev 清单为准。矩阵列出产品要求和拟测交互，未验证当前安装包是否已有全部入口。
- **如何选行**　按编号查找，按步骤号顺序看主流程。异常和备选路径从各自的前置状态开始。F07.03 沿用原单 30 秒复现窗口，未定义产品时延指标。
- **角色**　对话组 A 是本轮操作者，B 是对端，C 是无权账号。多人问答中 A 为孙借用，B 为程开放。Agent 组默认由本人操作。
- **控件**　点击前核对当前页面、目标身份、可见性与可用状态。若要求拒绝，核对按钮不可用或明确提示，并检查没有错误写入。
- **操作与结果**　action 覆盖用户操作，outcome 核对最终业务结果，recovery 覆盖取消、错误、恢复及禁止的副作用。一个步骤可包含多条检查。
- **分支**　建议补测不计为原单硬要求。F17.07 的配置与目录保留规则待 #3139 裁定，确认前不将该项报为通过。
- **隔离**　使用独立测试账号、临时 home、真实 daemon 与安装包 GUI。外部授权、设备、平台操作限受控测试环境，缺少条件时记录受阻。
- **答复归属**　记录本轮问题、请求、作者、话题及消息的对应关系。不得用旧回答或固定顺序的模拟回包掩盖串话。
- **验证方法**　需从实际操作端观察结果。免刷新用原窗口的同一页面文档。写入和读取分开确认，超时或丢响应时按原请求核实。
- **CI 对接**　当前 65 项的 test 均为空。步骤号仅用于追踪，接入时按编号汇总三种必检结果和清单声明的 also。不能把未执行或未申报的步骤算通过。
- **复验**　记录实装提交、构建来源、包摘要、设备和 Actions 链接。单组只供诊断，同批复验由独立复验人记录。外部 Agent 升级另归 #3175 的 F33.02。

## 需求与基线

[产品范围](https://github.com/Hyprial/mobe/issues/3114) · [对话与问答](https://github.com/Hyprial/mobe/issues/3178) · [本机 Agent](https://github.com/Hyprial/mobe/issues/3179) · [保留规则](https://github.com/Hyprial/mobe/issues/3139#issuecomment-8135471755) · [双 Agent](https://github.com/Hyprial/mobe/issues/2819) · [CI 交付](https://github.com/Hyprial/mobe/issues/3189) · [清单基线](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/contract/e2e/product-cases.json) · [执行规范](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/docs/guides/project-release.md)

## 按编号查找

- 私聊与最近会话　[F07.03](#f07-03) · [F10.01](#f10-01) · [F10.02](#f10-02) · [F10.03](#f10-03) · [F10.04](#f10-04) · [F10.07](#f10-07) · [F10.08](#f10-08)
- 群内问答和定位　[G11](#g11) · [G12](#g12) · [G13](#g13) · [G14](#g14) · [G15](#g15) · [G38](#g38)
- 消息与输入　[F12.01](#f12-01) · [F12.02](#f12-02) · [F12.03](#f12-03) · [F12.04](#f12-04) · [F12.05](#f12-05) · [F12.08](#f12-08) · [F12.09](#f12-09) · [F12.10](#f12-10)
- 搜索、失权与话题　[F13.01](#f13-01) · [F13.02](#f13-02) · [F13.03](#f13-03) · [F13.05](#f13-05) · [F13.06](#f13-06) · [F14.01](#f14-01) · [F14.02](#f14-02) · [F14.04](#f14-04)
- 历史、回执与断线　[F28.01](#f28-01) · [F28.02](#f28-02) · [F28.03](#f28-03) · [F28.05](#f28-05) · [F29.01](#f29-01)
- 主助手　[F15.01](#f15-01) · [F15.02](#f15-02) · [F15.03](#f15-03) · [F15.05](#f15-05) · [F15.06](#f15-06) · [F15.07](#f15-07) · [F15.08](#f15-08)
- 模型与工具　[F16.01](#f16-01) · [F16.02](#f16-02) · [F16.03](#f16-03) · [F16.04](#f16-04) · [F16.05](#f16-05) · [F16.06](#f16-06) · [F16.07](#f16-07) · [F16.08](#f16-08) · [F16.09](#f16-09) · [F16.10](#f16-10) · [F16.11](#f16-11)
- 创建、启停与重置　[F17.01](#f17-01) · [F17.02](#f17-02) · [F17.03](#f17-03) · [F17.04](#f17-04) · [F17.05](#f17-05) · [F17.06](#f17-06) · [F17.07](#f17-07)
- 删除、绑定与保存　[F17.08](#f17-08) · [F17.09](#f17-09) · [F17.10](#f17-10) · [F17.11](#f17-11) · [F17.12](#f17-12) · [F17.13](#f17-13)

<a id="f07-03"></a>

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

<a id="f10-01"></a>

## F10.01　从最近会话返回

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 16、16.3

- **开始前**　侧栏有多个对象，其中一个有多个对话
- **准备**　同一 Agent 多段历史
- **结果**　相同账号下的同一 Agent 只占一行
- **已有参考**　[ports-and-recents.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/ports-and-recents.test.tsx)　按对象合并未读

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.01-01 | action | A | 通讯录 | 点击 | 显示多个可选对象
F10.01-02 | action | A | Code 条目 | 核对账号后打开 | 进入指定 Code 对话
F10.01-03 | action | A | 其他会话 | 侧栏切走 | 原 Code 仍可找回
F10.01-04 | action | A | 最近会话中的 Code | 返回 | 账号与 Agent 标识匹配
F10.01-05 | outcome | A | 最近列表 | 检查有多个话题的 Code | 同账号同 Agent 只占一行，其他对象仍独立
F10.01-06 | recovery | A | Code 条目 | 目标不可用时尝试打开 | 不误开同名对象
F10.01-07 | recovery | A | 组织切换器 | 核对所属组织 | 组织与原对象一致
F10.01-08 | recovery | A | 服务状态 | 确认恢复后重开原行 | 可返回原对象

<a id="f10-02"></a>

## F10.02　新建真人私聊

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 09、09.10

- **开始前**　两个账号可在同一组织内私聊
- **准备**　三个账号，含同名成员
- **结果**　双方在同一私聊收发。遇到同名成员，私聊标题和最近会话显示账号
- **已有参考**　[people-direct.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/people-direct.test.tsx)、[main-agent-contact-drafts.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/main-agent-contact-drafts.test.tsx)　按账号选人、同名消歧

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.02-01 | action | A | 新建 | 点击 | 展开菜单
F10.02-02 | action | A | 新对话 | 点击 | 出现当前组织选人页
F10.02-03 | action | A | 账号搜索框 | 输入目标账号 | 同名对象可按账号区分
F10.02-04 | action | A | 目标行的发消息 | 打开 | 标题显示所选账号
F10.02-05 | action | A | 输入框 | 输入唯一文本 | 收件人为 B
F10.02-06 | action | A | 发送 | 点击 | 提交一次
F10.02-07 | outcome | B | 最近私聊 | 打开 A 的会话 | 正文、标题和账号均正确
F10.02-08 | outcome | B | 输入框 | 输入回复 | 仍为原私聊
F10.02-09 | outcome | B | 发送 | 点击 | 回复出现在原会话
F10.02-10 | outcome | A | 最近行 | 重开 | 账号可辨，双方消息在同一私聊
F10.02-11 | recovery | A | 选人页取消 | 另起一次选人后取消 | 无新消息，无错误收件人
F10.02-12 | recovery | C | 会话列表及原链接 | 第三账号尝试打开 | 无法读取双方正文

<a id="f10-03"></a>

## F10.03　给指定 Agent 发消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 16、16.2、16.3、30.2

- **开始前**　已知目标 Agent 及其提供者
- **准备**　可停服或撤权的 Agent
- **结果**　对话标题与回复者一致，回答针对本次问题
- **已有参考**　[chat-daemon.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)　单聊发送、回复及署名

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.03-01 | action | A | 通讯录 | 点击 | 列出 Agent
F10.03-02 | action | A | 目标 Agent 资料 | 核对提供者 | 名称和提供者符合预置
F10.03-03 | action | A | 发消息 | 点击 | 进入该 Agent 私聊
F10.03-04 | action | A | 输入框 | 填本轮特有问题 | 当前标题仍是该 Agent
F10.03-05 | action | A | 发送 | 点击 | 出现本轮提问
F10.03-06 | outcome | A | 回答气泡 | 核对作者和内容 | 回复来自指定 Agent，答案包含本轮要求
F10.03-07 | recovery | A | 发送 | 停服时尝试 | 问题保留且未转交其他对象
F10.03-08 | recovery | A | 发送 | 撤销使用权限后再次尝试 | 问题仍在，未切换提供者或对象
F10.03-09 | recovery | A | 目标资料 | 恢复服务或权限后重开 | 仍可对原对象继续处理

<a id="f10-04"></a>

## F10.04　再开一个对话

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 16、16.2、16.3

- **开始前**　同一 Agent 已有一个打开的对话
- **准备**　单个 Agent 的两个标签
- **结果**　两个标签的历史和草稿分开保存
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)、[tab-drafts.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/tab-drafts.test.ts)　新旧对话及草稿隔离

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.04-01 | action | A | 主对话输入框 | 输入“主线草稿” | 文字未发送
F10.04-02 | action | A | Code 标题 | 点击 | 展开对话菜单
F10.04-03 | action | A | 再开一个对话 | 点击 | 新增独立标签
F10.04-04 | action | A | 新标签输入框 | 输入“分支草稿” | 不含主线文字
F10.04-05 | outcome | A | 主标签 | 切回 | 主历史与主线草稿保留
F10.04-06 | outcome | A | 新标签 | 切回 | 仅见新标签历史与分支草稿
F10.04-07 | recovery | A | 错误标签 | 误切后不提交 | 不产生消息
F10.04-08 | recovery | A | 原标签 | 返回 | 草稿未丢，历史无重复发送

<a id="f10-07"></a>

## F10.07　置顶与取消置顶

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 14、14.1、14.4

- **开始前**　有两条可访问会话
- **准备**　同待处理状态的两行及可退出群
- **结果**　右侧显示置顶图标。相同待处理状态下置顶排在前面。没有切换会话或清空未读
- **已有参考**　[ports-and-recents.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/ports-and-recents.test.tsx)　仅有最近会话和未读基础

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.07-01 | action | A | 目标行 | 右键 | 出现置顶会话，当前对话未改变
F10.07-02 | action | A | 置顶会话 | 点击 | 目标行右侧出现置顶图标
F10.07-03 | outcome | A | 同状态另一行 | 对照排序及未读 | 置顶在前，未读数和当前会话不变
F10.07-04 | outcome | A | 行末三点 | 悬停显示后点开 | 出现取消置顶
F10.07-05 | outcome | A | 取消置顶 | 点击 | 图标消失，恢复普通排序且未清未读
F10.07-06 | recovery | A | 群行三点 | 重新打开菜单 | 能从另一入口执行置顶
F10.07-07 | recovery | A | 置顶会话 | 点击 | 该群进入置顶列表
F10.07-08 | recovery | A | 退出群聊 | 确认退出已生效 | 置顶列表不再显示该群

<a id="f10-08"></a>

## F10.08　标为未读以便稍后处理

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 私聊与最近会话 · 后续 · 旅程 14、14.1、14.4

- **开始前**　当前会话已读
- **准备**　双账号，可断网及撤权
- **结果**　标记只提醒本人。重新打开后清除，不产生新消息
- **已有参考**　[ports-and-recents.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/ports-and-recents.test.tsx)　未读计数与已读入口

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F10.08-01 | action | A | 已读行 | 右键 | 有标为未读入口
F10.08-02 | action | A | 标为未读 | 点击 | 本账号出现未读提示
F10.08-03 | action | A | 搜索 | 点击 | 显示分组
F10.08-04 | action | A | 未读分组 | 点击 | 目标行出现一次
F10.08-05 | outcome | B | 对应会话 | 查看状态及记录 | 未新增消息，B 不获得此个人标记
F10.08-06 | outcome | A | 未读结果行 | 打开 | 进入原会话并清除标记
F10.08-07 | outcome | A | 行末三点 | 另备未读行，展开 | 可选标为已读
F10.08-08 | outcome | A | 标为已读 | 点击 | 提示消失，无新消息
F10.08-09 | recovery | A | 标为未读 | 离线尝试 | 不提交，重连不自动修改
F10.08-10 | recovery | A | 未读分组 | 对已标记会话撤权后重查 | 目标从分组移除

<a id="g11"></a>

## G11　双向发送普通消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 后续 · 旅程 12、12.12

- **开始前**　孙借用与程开放均在目标群中
- **准备**　成员与群主，能中断响应
- **结果**　双方都能核对对方的消息与发送人
- **已有参考**　[group-daemon-flow.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/group-daemon-flow.acceptance.mjs)、[group-daemon-admin.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs)　群收发和丢响应恢复

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G11-01 | action | A | 输入框 | 键入成员标记 | 目标为原群
G11-02 | action | A | 发送 | 点击 | 仅一条待核对消息
G11-03 | outcome | B | 群记录 | 等候显示 | 成员 A 的正文和署名匹配
G11-04 | action | B | 输入框 | 键入群主标记 | 目标为同一群
G11-05 | action | B | 发送 | 点击 | 提交一次
G11-06 | outcome | A | 群记录 | 等候显示 | 群主 B 的正文和署名匹配
G11-07 | recovery | A | 发送 | 提交后中断响应 | 未知状态不声称送达
G11-08 | recovery | A | 原消息详情 | 恢复后按原标记查询 | 不重发，对端只有一条

<a id="g12"></a>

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

<a id="g13"></a>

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

<a id="g14"></a>

## G14　切换群内对话

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 后续 · 旅程 14、14.2、14.4、43.2

- **开始前**　本人可创建群内对话，群内已有一个标签
- **准备**　可新建群话题
- **结果**　当前标题、消息和输入对象一致
- **已有参考**　[group-tabs.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/group-tabs.test.tsx)、[tab-drafts.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/tab-drafts.test.ts)　话题关联、草稿隔离

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G14-01 | action | A | 标签旁加号 | 点击 | 出现新建表单
G14-02 | action | A | 对话名称 | 输入“每周同步” | 名称正确
G14-03 | action | A | 新建对话 | 点击 | 新标签隶属原群
G14-04 | action | A | 新标签输入框 | 键入草稿乙 | 未提交
G14-05 | action | A | 原标签 | 切回 | 不带入草稿乙
G14-06 | action | A | 原输入框 | 键入草稿甲 | 未提交
G14-07 | outcome | A | 新标签 | 切换 | 标题、消息和发送目标同属新话题，恢复乙
G14-08 | outcome | A | 原标签 | 返回 | 恢复甲且仅显示原话题消息
G14-09 | recovery | A | 个人会话行 | 切出群聊 | 群管理入口关闭，个人框无群草稿
G14-10 | recovery | A | 群标签 | 逐一返回 | 甲乙草稿分别保留

<a id="g15"></a>

## G15　从动态回到群聊

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 后续 · 旅程 33、33.7

- **开始前**　本人可发布动态且有原群读取权限
- **准备**　动态发布权，可撤销原群权限
- **结果**　回到对应群聊，高亮这条动态的卡片。被引用的消息保持原样
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)、[withdrawal.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/feed/withdrawal.acceptance.mjs)　动态关联与撤回

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G15-01 | action | A | 原群消息 | 打开操作菜单 | 能定位待引用消息
G15-02 | action | A | 引用 | 点击 | 预览指向原话
G15-03 | action | A | 发布动态 | 发布本轮内容 | 生成动态卡片
G15-04 | action | A | 动态卡片 | 点击 | 进入对应帖子
G15-05 | action | A | 帖子右上箭头 | 点击 | 返回原群
G15-06 | outcome | A | 原群动态卡片 | 观察定位 | 高亮本条卡片，原引用消息未被改写
G15-07 | recovery | A | 原文页 | 撤去群权限 | 已打开的原文关闭
G15-08 | recovery | A | 帖子右上箭头 | 再尝试返回 | 不能绕过群权限查看原文

<a id="g38"></a>

## G38　从提及通知定位原话

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 群内问答和定位 · 后续 · 旅程 20、20.3、43.7

- **开始前**　两人同群，群中已有多条消息
- **准备**　双账号，支持退群重入
- **结果**　进入原群和对应对话，突出被提及的消息。普通文本不触发通知
- **已有参考**　[feed-unavailable.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/feed/feed-unavailable.acceptance.mjs)、[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　通知铃铛与消息定位

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
G38-01 | action | A | 输入框 | 输入 @ | 列出同群成员
G38-02 | action | A | B 候选 | 选择目标账号 | 有效提及 B
G38-03 | action | A | 发送 | 点击 | 原话题出现带提及的消息
G38-04 | action | B | 铃铛 | 展开通知 | 存在本轮提及
G38-05 | action | B | 提及通知 | 打开 | 进入对应群和话题
G38-06 | outcome | B | 消息列表 | 查看定位 | 突出本轮被提及的原话，非相邻消息
G38-07 | recovery | A | 发送 | 仅发含同名文字的普通消息 | 不触发提及通知
G38-08 | recovery | B | 旧提及通知 | 退群后尝试打开 | 不能读取已失权内容
G38-09 | recovery | B | 旧提及通知 | 重新入群后再试 | 按新成员身份判断，不恢复旧权限

<a id="f12-01"></a>

## F12.01　保留编辑中的消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 15、15.2、15.4

- **开始前**　本人已登录，有两个可切换的会话
- **准备**　跨账号与重新入群
- **结果**　原话题恢复文字。每周同步没有带入草稿
- **已有参考**　[tab-drafts.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/tab-drafts.test.ts)、[self-leave.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/recovery/self-leave.test.tsx)　草稿恢复与成员资格

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.01-01 | action | A | 主对话输入框 | 输入“主线草稿” | 不发送
F12.01-02 | action | A | 每周同步标签 | 切换 | 输入框没有主线文字
F12.01-03 | outcome | A | 主对话标签 | 返回 | 逐字恢复原稿且未新增消息
F12.01-04 | recovery | A | 账号切换器 | 切换到其他账号 | 隐藏原稿
F12.01-05 | recovery | A | 原账号 | 切回仍有权限的原话题 | 恢复对应草稿
F12.01-06 | recovery | A | 原话题 | 退出后重新入群再打开 | 旧成员时期草稿不可见

<a id="f12-02"></a>

## F12.02　发送与重试文字

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 15、15.2、15.4、31、31.5

- **开始前**　对话可发送，准备一段可辨认的文字
- **准备**　双账号，可断线和模拟存储失败
- **结果**　未写入时保留草稿。重连不自动重发。原消息只出现 1 次
- **已有参考**　[chat-daemon.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)、[chat-send-recovery.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/chat-send-recovery.test.tsx)　丢响应、原请求查询

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.02-01 | action | A | 消息框 | 输入唯一正文 | 目标和文字正确
F12.02-02 | action | A | 网络连接 | 在写入前断开 | 进入离线条件
F12.02-03 | action | A | 发送 | 尝试发送 | 未写入时保留草稿
F12.02-04 | recovery | A | 网络连接 | 恢复并观察 | 不自动重发，草稿仍可编辑
F12.02-05 | recovery | A | 发送 | 由用户手动重试一次 | 写入原话题
F12.02-06 | outcome | 接收端 | 原话题 | 查唯一标记 | 正文只出现一次
F12.02-07 | recovery | A | 网络连接 | 另一次提交已写入后中断响应 | 展示待核实状态
F12.02-08 | recovery | A | 原消息 | 重连后打开菜单 | 可进入详情
F12.02-09 | recovery | A | 消息详情 | 核对原请求 | 未误报对端已读
F12.02-10 | recovery | A | 重新核实 | 只查询原请求 | 原消息与任务均未增加
F12.02-11 | recovery | A | 本机存储 | 模拟写入失败后恢复 | 提示排查存储与连接，未写入的文本仍在

<a id="f12-03"></a>

## F12.03　引用原消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 15.3、17.3、18、18.2

- **开始前**　当前账号有群内发言权，原问题仍可见
- **准备**　Code、另一 Agent、可撤权原文
- **结果**　新消息顶部以引用样式显示 Code 的原答复，下面显示“继续”。只有 Code 接到追问
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)、[group-chat-send.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-chat-send.test.tsx)　引用、取消及回复目标

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.03-01 | action | A | 每周同步输入框 | 键入 @ | 出现候选
F12.03-02 | action | A | Code 候选 | 点击 | 生成有效提及
F12.03-03 | action | A | 发送 | 发出问题 | 原群收到 Code 回答
F12.03-04 | action | A | Code 答复 | 点击 | 打开操作菜单
F12.03-05 | action | A | 引用 | 点击 | 输入框上方显示所选原答
F12.03-06 | action | A | 另一条消息详情 | 打开后返回 | 引用对象未被替换
F12.03-07 | action | A | 输入框 | 输入“继续” | 引用仍指向 Code
F12.03-08 | action | A | 发送 | 点击 | 添加一次引用回复
F12.03-09 | outcome | A | 新消息 | 核对气泡与收件目标 | 顶部为 Code 原答的引用样式，下方为“继续”，只有 Code 接到追问
F12.03-10 | recovery | A | 取消引用 | 另起引用后取消 | 引用预览消失
F12.03-11 | recovery | A | 发送 | 发送普通文字 | 无引用也不派给原作者
F12.03-12 | recovery | A | 引用预览 | 撰写时失去原文权限 | 隐藏原话，用户输入仍在

<a id="f12-04"></a>

## F12.04　区分文字和真正提及

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 18、18.1、18.2

- **开始前**　群里有 Code 和可提及的同名成员
- **准备**　Code 与两位同名成员
- **结果**　手输只产生文字。选中候选后才创建对应任务。同名成员中只有选定账号收到提醒
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)　多选、编辑移除

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.04-01 | action | A | 输入框 | 输入 @ | 显示候选
F12.04-02 | action | A | Code 候选 | 点击 | 写入有效提及
F12.04-03 | action | A | 输入框 | 清空后手输“@Code 手输问题” | 没有残留的结构化提及
F12.04-04 | action | A | 发送 | 点击 | 发送纯文本
F12.04-05 | outcome | A | 任务列表 | 核对本次发送 | 未为 Code 新建任务
F12.04-06 | action | A | Code 候选 | 再次从 @ 列表选择 | 绑定正确对象
F12.04-07 | action | A | 发送 | 提交新问题 | 为 Code 创建对应任务
F12.04-08 | action | A | 同名成员候选 | 按账号点选其一 | 提及绑定唯一账号
F12.04-09 | action | A | 发送 | 点击 | 提交带成员提及的消息
F12.04-10 | outcome | 两名同名成员 | 铃铛 | 分别检查 | 仅选中者收到提醒
F12.04-11 | recovery | A | 提及标记 | 删除后重新选择 | 删除后不派单，重选恢复正确目标
F12.04-12 | recovery | A | 发送 | 所选成员已离群时尝试 | 不向离群账号派发

<a id="f12-05"></a>

## F12.05　添加或移除附件

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 17.3、44、44.2、44.3、44.3.1、44.3.2、44.3.3、44.5

- **开始前**　当前会话允许发送消息
- **准备**　双端、23 种文件、保存失败注入
- **结果**　每个附件上限为 50 MB（52,428,800 字节）。支持 TXT、MD、CSV、PNG、JPG、JPEG、GIF、WEBP、BMP、HEIC、HEIF、PDF、DOC、DOCX、XLS、XLSX、PPT、PPTX、ZIP、RAR、7Z、TAR、GZ。移除附件不清空正文
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　旧用例只验“添加附件暂不可用”

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.05-01 | action | A | 输入框 | 输入“附件对照正文” | 草稿存在
F12.05-02 | action | A | 添加附件 | 点击 | 打开文件选择器
F12.05-03 | action | A | 文件选择器 | 选择有效的 TXT 小文件 | 允许添加 TXT，显示对应文件名
F12.05-04 | action | A | 文件选择器 | 选择有效的 MD 小文件 | 允许添加 MD，显示对应文件名
F12.05-05 | action | A | 文件选择器 | 选择有效的 CSV 小文件 | 允许添加 CSV，显示对应文件名
F12.05-06 | action | A | 文件选择器 | 选择有效的 PNG 小文件 | 允许添加 PNG，显示对应文件名
F12.05-07 | action | A | 文件选择器 | 选择有效的 JPG 小文件 | 允许添加 JPG，显示对应文件名
F12.05-08 | action | A | 文件选择器 | 选择有效的 JPEG 小文件 | 允许添加 JPEG，显示对应文件名
F12.05-09 | action | A | 文件选择器 | 选择有效的 GIF 小文件 | 允许添加 GIF，显示对应文件名
F12.05-10 | action | A | 文件选择器 | 选择有效的 WEBP 小文件 | 允许添加 WEBP，显示对应文件名
F12.05-11 | action | A | 文件选择器 | 选择有效的 BMP 小文件 | 允许添加 BMP，显示对应文件名
F12.05-12 | action | A | 文件选择器 | 选择有效的 HEIC 小文件 | 允许添加 HEIC，显示对应文件名
F12.05-13 | action | A | 文件选择器 | 选择有效的 HEIF 小文件 | 允许添加 HEIF，显示对应文件名
F12.05-14 | action | A | 文件选择器 | 选择有效的 PDF 小文件 | 允许添加 PDF，显示对应文件名
F12.05-15 | action | A | 文件选择器 | 选择有效的 DOC 小文件 | 允许添加 DOC，显示对应文件名
F12.05-16 | action | A | 文件选择器 | 选择有效的 DOCX 小文件 | 允许添加 DOCX，显示对应文件名
F12.05-17 | action | A | 文件选择器 | 选择有效的 XLS 小文件 | 允许添加 XLS，显示对应文件名
F12.05-18 | action | A | 文件选择器 | 选择有效的 XLSX 小文件 | 允许添加 XLSX，显示对应文件名
F12.05-19 | action | A | 文件选择器 | 选择有效的 PPT 小文件 | 允许添加 PPT，显示对应文件名
F12.05-20 | action | A | 文件选择器 | 选择有效的 PPTX 小文件 | 允许添加 PPTX，显示对应文件名
F12.05-21 | action | A | 文件选择器 | 选择有效的 ZIP 小文件 | 允许添加 ZIP，显示对应文件名
F12.05-22 | action | A | 文件选择器 | 选择有效的 RAR 小文件 | 允许添加 RAR，显示对应文件名
F12.05-23 | action | A | 文件选择器 | 选择有效的 7Z 小文件 | 允许添加 7Z，显示对应文件名
F12.05-24 | action | A | 文件选择器 | 选择有效的 TAR 小文件 | 允许添加 TAR，显示对应文件名
F12.05-25 | action | A | 文件选择器 | 选择有效的 GZ 小文件 | 允许添加 GZ，显示对应文件名
F12.05-26 | action | A | 附件移除 | 逐项移除 | 正文不变，已移除文件不随消息发出
F12.05-27 | action | A | 添加附件 | 点击 | 重新打开选择器
F12.05-28 | action | A | 文件选择器 | 选择 52,428,800 字节 ZIP | 允许添加恰好 50 MB 的文件
F12.05-29 | action | A | 发送 | 发送正文及边界文件 | 原话题只提交一次
F12.05-30 | outcome | B | 文件下载 | 下载已收到的附件 | 下载完成且文件大小为 52,428,800 字节
F12.05-31 | recovery | A | 文件选择器 | 单独选择 52,428,801 字节文件 | 拒绝超限，提示重新选，保留正文
F12.05-32 | recovery | A | 文件选择器 | 另选不受支持的格式 | 提示不支持，正文未丢
F12.05-33 | recovery | A | 发送 | 使附件保存失败 | 不发送残缺消息，保留草稿
F12.05-34 | recovery | A | 添加附件 | 恢复后重选合法文件 | 可以再由用户提交

<a id="f12-08"></a>

## F12.08　保存与取消保存消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 15、15.4、19.3、19.7

- **开始前**　有一条可访问的历史消息
- **准备**　历史可读，支持撤权和重入
- **结果**　保存列表只出现 1 条记录。取消后原消息仍可读
- **已有参考**　[group-removed.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/membership/group-removed.test.tsx)　仅有失权和重入基础

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.08-01 | action | A | 历史消息 | 展开菜单 | 指向选中的原消息
F12.08-02 | action | A | 保存消息 | 点击 | 显示已保存状态
F12.08-03 | action | A | 搜索 | 点击 | 展示分组
F12.08-04 | action | A | 已保存 | 查看该条目 | 按原消息标识只有一条
F12.08-05 | action | A | 已保存结果 | 点击 | 回到原消息
F12.08-06 | action | A | 原消息菜单 | 再次打开 | 出现取消保存
F12.08-07 | action | A | 取消保存 | 点击 | 移除个人保存记录
F12.08-08 | outcome | A | 已保存列表 | 重新检查 | 对应条目消失，原消息仍可读
F12.08-09 | recovery | A | 已保存列表 | 另存一条后撤权 | 该正文不再显示
F12.08-10 | recovery | A | 已保存分组 | 再次加入后打开 | 只展示当前仍有权限的保存内容

<a id="f12-09"></a>

## F12.09　复制单条消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 15、15.1、15.4、43.6

- **开始前**　可以查看目标消息
- **准备**　独立剪贴板，允许和拒绝两种权限
- **结果**　只复制当前消息正文，不包含文件内容或相邻消息
- **已有参考**　无专项测试　未定位到单条复制专项

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.09-01 | action | A | 带附件的消息 | 选中两条对照消息之间的目标 | 菜单只对应目标消息
F12.09-02 | action | A | 复制消息 | 在隔离浏览器允许剪贴板时点击 | 可以粘贴
F12.09-03 | outcome | A | 空白输入框 | 粘贴后逐字比对 | 只含当前正文，无邻条文字和文件内容
F12.09-04 | recovery | A | 复制消息 | 拒绝剪贴板权限再点击 | 出现手动复制界面
F12.09-05 | recovery | A | 手动复制文本 | 全选正文后复制 | 可选内容仅为该条正文
F12.09-06 | recovery | A | 完成 | 点击 | 返回原会话，未发送新消息

<a id="f12-10"></a>

## F12.10　让多个 Agent 分别接收任务

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 消息与输入 · 后续 · 旅程 18、18.2

- **开始前**　群里至少有两个可用 Agent
- **准备**　群内两位可独立启停的 Agent
- **结果**　原任务分别收到两份答复。追问只由被引用的 Agent 回答
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)　多选与引用

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F12.10-01 | action | A | 提及入口 | 输入 @ | 显示可用 Agent
F12.10-02 | action | A | 第一位 Agent | 点击 | 加入第一个提及
F12.10-03 | action | A | 提及入口 | 再次输入 @ | 保留首个提及
F12.10-04 | action | A | 第二位 Agent | 点击 | 两者均被选中
F12.10-05 | action | A | 输入框 | 填写同一任务 | 内容与目标正确
F12.10-06 | action | A | 发送 | 点击 | 提交一次群任务
F12.10-07 | outcome | A | 群内回复 | 核对两位作者和原任务 | 分别收到两份独立回答
F12.10-08 | action | A | 首条答复 | 打开菜单 | 定位到第一位的回答
F12.10-09 | action | A | 引用 | 点击 | 仅绑定第一位
F12.10-10 | action | A | 发送 | 输入追问后发送 | 追问关联第一份答复
F12.10-11 | outcome | A | 后续任务 | 按回复关系核对 | 只有第一位收到追问并回答
F12.10-12 | recovery | A | Agent 资料 | 停用一位 Agent | 可核对提供者及停用状态
F12.10-13 | recovery | A | Agent 资料 | 另轮撤销一位的使用权 | 能识别失权原因
F12.10-14 | recovery | A | 任务记录 | 再次查看 | 其他可用 Agent 的结果仍在

<a id="f13-01"></a>

## F13.01　搜索会话

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 19、19.4、19.10

- **开始前**　名册中存在同名对象，已有多个会话
- **准备**　同名对象，可断网
- **结果**　进入选中会话，不按标题自动选择第一项
- **已有参考**　[search.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-search/search.test.tsx)、[route-bridge.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/route-bridge.test.tsx)　最近会话筛选、按标识打开

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F13.01-01 | action | A | 搜索 | 点击 | 打开搜索框
F13.01-02 | action | A | 关键词框 | 输入同名群或联系人 | 出现多个可区分结果
F13.01-03 | action | A | 非首项结果 | 核对组织、账号或群主与标识后点击 | 进入所点会话
F13.01-04 | outcome | A | 原会话标题和历史 | 比对会话标识 | 未按相同标题误开第一项
F13.01-05 | recovery | A | 关键词框 | 输入无匹配词 | 显示空结果
F13.01-06 | recovery | A | 清空关键词 | 点击 | 恢复可选范围
F13.01-07 | recovery | A | 搜索框 | 断网时查询 | 保留可重试状态
F13.01-08 | recovery | A | 重试 | 网络恢复后点击 | 显示本次结果并可重新选中

<a id="f13-02"></a>

## F13.02　按消息查上下文

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 15、15.4、19、19.3、19.6、19.10

- **开始前**　已知一条仍有权查看的群消息及其中的关键词
- **准备**　可撤权原文、其他可用会话
- **结果**　定位到原话题并短暂高亮。返回时保留原关键词、筛选和搜索范围
- **已有参考**　[search.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-search/search.test.tsx)、[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　关键词筛选、消息定位

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F13.02-01 | action | A | 对话页全局搜索 | 点击 | 打开检索面板
F13.02-02 | action | A | 搜索框 | 输入已知关键词 | 展示有权查看的消息
F13.02-03 | action | A | 筛选项 | 选定发言人或范围 | 结果符合选择
F13.02-04 | action | A | 目标消息结果 | 点击 | 进入原话题
F13.02-05 | outcome | A | 目标气泡 | 观察后等待 | 原消息短时高亮后恢复常态
F13.02-06 | outcome | A | 返回搜索 | 点击 | 关键词、筛选、范围都保留
F13.02-07 | action | A | 设置页全局搜索 | 从设置再次发起同样查询 | 能找到同一条记录
F13.02-08 | action | A | 设置页搜索结果 | 打开同一消息 | 仍定位原话题
F13.02-09 | action | A | 会话详情 | 点击 | 进入目标会话详情
F13.02-10 | action | A | 搜索消息 | 点击 | 范围限定到本会话
F13.02-11 | action | A | 结果行 | 选择目标 | 定位到对应原文
F13.02-12 | recovery | A | 旧搜索结果 | 撤权后点击 | 停止定位并隐藏无权原文
F13.02-13 | recovery | A | 其他可访问会话 | 重新查询 | 可正常检索

<a id="f13-03"></a>

## F13.03　核对失权后的搜索

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 19、19.9、19.10

- **开始前**　退出已生效，搜索历史保留原关键词
- **准备**　群主和可退群重入的成员
- **结果**　预览、搜索和已保存列表都不出现上次入群的正文
- **已有参考**　[self-leave.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/recovery/self-leave.test.tsx)、[group-removed.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/membership/group-removed.test.tsx)　离群和再次加入

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F13.03-01 | action | A | 群消息 | 选取含唯一旧词的消息 | 打开对应菜单
F13.03-02 | action | A | 保存消息 | 点击 | 旧记录进入已保存
F13.03-03 | action | A | 搜索框 | 查唯一旧词 | 退出前能找到，留下历史词
F13.03-04 | action | A | 退出群聊 | 确认离群生效 | 不继续收取新内容
F13.03-05 | action | 群主 | 添加成员 | 重新添加原账号 | 新成员身份生效
F13.03-06 | outcome | A | 会话预览 | 查看原群 | 没有上次入群正文
F13.03-07 | outcome | A | 搜索历史词 | 点击旧关键词 | 结果中不返回旧正文
F13.03-08 | outcome | A | 已保存 | 查原消息 | 不展示旧保存内容
F13.03-09 | recovery | A | 旧结果链接 | 尝试重新打开 | 不能恢复旧操作权限
F13.03-10 | recovery | A | 群内历史 | 在群内展开可读历史 | 旧记录只在允许范围内查看，不进入搜索或保存结果

<a id="f13-05"></a>

## F13.05　集中找回草稿

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 15、15.4、50.1

- **开始前**　在一个对话中输入文字，尚未发送
- **准备**　两话题、可换账号及离群
- **结果**　两个结果各自显示话题和文字。打开时恢复对应输入
- **已有参考**　[tab-drafts.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/tab-drafts.test.ts)　按话题存取草稿

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F13.05-01 | action | A | 主话题输入框 | 输入草稿甲 | 不提交
F13.05-02 | action | A | 另一话题标签 | 切换至同群话题 | 未继承甲
F13.05-03 | action | A | 另一输入框 | 写入草稿乙 | 不提交
F13.05-04 | action | A | 搜索 | 点击 | 打开分组
F13.05-05 | action | A | 草稿 | 点击 | 列出两条，标明话题和内容
F13.05-06 | outcome | A | 草稿甲结果 | 打开 | 主话题输入框恢复甲
F13.05-07 | outcome | A | 草稿乙结果 | 再次从草稿分组打开 | 另一话题恢复乙
F13.05-08 | recovery | A | 账号切换器 | 切换身份 | 原草稿不可见
F13.05-09 | recovery | A | 账号切换器 | 回到原账号 | 只显示仍可读的记录
F13.05-10 | recovery | A | 草稿分组 | 离开原群后再查 | 该群记录隐藏

<a id="f13-06"></a>

## F13.06　按发言人搜索

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 19、19.1、19.2、19.10

- **开始前**　同一会话有多人发言
- **准备**　同群多发言人
- **结果**　结果显示发言人，打开后原话高亮
- **已有参考**　[search.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-search/search.test.tsx)　仅有标题和预览检索

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F13.06-01 | action | A | 全局搜索 | 点击 | 进入关键词输入
F13.06-02 | action | A | 搜索框 | 输入发言人名称 | 按姓名找到发言记录
F13.06-03 | action | A | 搜索框 | 改用对应账号查询 | 可区分同名发言人
F13.06-04 | action | A | 结果行 | 核对群名、话题、发言人和时间后选择 | 进入选中记录
F13.06-05 | outcome | A | 原消息 | 核对定位 | 目标发言人的这条消息高亮
F13.06-06 | recovery | A | 搜索框 | 输入不存在的姓名 | 无结果且保留关键词
F13.06-07 | recovery | A | 搜索框 | 改成正确姓名或正文 | 重新得到目标结果

<a id="f14-01"></a>

## F14.01　建立群内新对话

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 14、14.4、17.2

- **开始前**　本人有创建权限，已打开目标群
- **准备**　对照群、可中断创建响应
- **结果**　取消时列表不变。创建后只在该群新增“访谈”，成员名单不变
- **已有参考**　[group-tabs.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/group-tabs.test.tsx)、[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　群内创建与关联校验

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F14.01-01 | action | A | 标签旁加号 | 点击 | 显示新建对话表单
F14.01-02 | action | A | 对话名称 | 填“访谈” | 可提交
F14.01-03 | recovery | A | 取消 | 点击 | 原列表、成员、当前话题不变
F14.01-04 | action | A | 标签旁加号 | 点击 | 重新进入表单
F14.01-05 | action | A | 对话名称 | 再次填写“访谈” | 显示本次输入
F14.01-06 | action | A | 新建对话 | 点击 | 提交一次
F14.01-07 | outcome | A | 话题列表 | 核对当前群、其他群和名册 | 仅本群新增一个访谈，成员不变
F14.01-08 | recovery | A | 新建对话 | 尝试重名 | 提示更换标题
F14.01-09 | recovery | A | 对话名称 | 改为唯一名称 | 允许再次创建
F14.01-10 | recovery | A | 话题列表 | 提交响应丢失后重开 | 先核对是否已建，避免重复创建

<a id="f14-02"></a>

## F14.02　切换并返回标签

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 14、14.2、14.4

- **开始前**　同群已有两个可用对话标签
- **准备**　双端、两话题、可延迟答复
- **结果**　只标记当前话题已读。切回原话题后恢复原草稿
- **已有参考**　[group-tabs.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/group-tabs.test.tsx)、[tab-drafts.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/tab-drafts.test.ts)　标签与草稿

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F14.02-01 | action | A | 主对话输入框 | 输入主线草稿 | 留在主话题
F14.02-02 | action | A | 访谈标签 | 切到访谈 | 主话题草稿未带入
F14.02-03 | action | A | 访谈输入框 | 输入访谈草稿 | 留在访谈
F14.02-04 | action | B | 发送 | 向未选中的主话题发消息 | 主标签出现未读
F14.02-05 | outcome | A | 主标签 | 切回 | 只清主话题未读，恢复主线草稿
F14.02-06 | outcome | A | 访谈标签 | 收到访谈未读后切换 | 未选时保留未读，打开后恢复访谈草稿
F14.02-07 | recovery | A | 原话题回复 | 切走后才让答复到达 | 答复归发起话题，核对请求与话题标识，不进入当前输入框

<a id="f14-04"></a>

## F14.04　跨对话找回消息

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 搜索、失权与话题 · 后续 · 旅程 14、14.3、14.4、19.4

- **开始前**　同一群中有两个对话
- **准备**　两话题、文件、可断网和撤权
- **结果**　回到访谈话题并高亮原消息。可按话题、发言人或正文复查
- **已有参考**　[search.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-search/search.test.tsx)、[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　搜索入口、定位

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F14.04-01 | action | A | 访谈标签 | 点击 | 进入访谈
F14.04-02 | action | A | 添加附件 | 点击 | 打开文件选择器
F14.04-03 | action | A | 文件选择器 | 选择 notes.txt | 显示正确文件名
F14.04-04 | action | A | 发送 | 点击 | 文件写入访谈
F14.04-05 | action | A | 主对话标签 | 点击 | 回到主对话
F14.04-06 | action | A | 群名 | 点击 | 打开群详情
F14.04-07 | action | A | 搜索消息 | 点击 | 进入群内搜索
F14.04-08 | action | A | 搜索框 | 输入 notes.txt | 列出访谈文件消息
F14.04-09 | action | A | 结果行 | 点击 | 返回访谈
F14.04-10 | outcome | A | 原消息 | 核对高亮 | 定位准确，可按话题、发言人或正文复查
F14.04-11 | recovery | A | 搜索结果 | 原会话失权后打开 | 停止定位
F14.04-12 | recovery | A | 重试 | 在仍有权限的断网查询恢复后点击 | 重新找到正确结果

<a id="f28-01"></a>

## F28.01　翻阅历史

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 历史、回执与断线 · 后续 · 旅程 19、19.5、19.10

- **开始前**　原会话有超过一屏的可读消息
- **准备**　41 条序号消息、断网控制
- **结果**　每次多显示最多 30 条。已读位置可找回
- **已有参考**　[connected-chat-controller.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/connected-chat-controller.test.ts)、[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　历史翻页与失败保留

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F28.01-01 | action | A | 历史消息区 | 准备连续编号 01 至 41 并记录已读位置 | 存在未加载的更早记录
F28.01-02 | action | A | 加载更早消息 | 点击一次 | 增加不超过 30 条，当前内容仍在
F28.01-03 | outcome | A | 历史列表 | 持续翻至最早 | 01 至 41 顺序连续、无重复或遗漏
F28.01-04 | outcome | A | 原话题 | 离开后重开 | 能找回已读位置
F28.01-05 | recovery | A | 加载更早消息 | 另开有更早记录的场景，断网点击 | 保留已加载部分
F28.01-06 | recovery | A | 加载更早消息 | 网络恢复后重试 | 页首、页尾、总数和顺序正确

<a id="f28-02"></a>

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

<a id="f28-03"></a>

## F28.03　检查提交后的回执

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 历史、回执与断线 · 后续 · 旅程 17、17.4、43.4

- **开始前**　当前会话可发送，接收方能核对消息
- **准备**　双账号、Code 和原请求凭据
- **结果**　分别显示本机写入、设备、对端收取和任务结果
- **已有参考**　[user-dm-acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/scripts/user-dm-acceptance.mjs)、[chat-send-recovery.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/chat-send-recovery.test.tsx)　收发关联、写入与送达区分

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F28.03-01 | action | B | 其他群行 | 停留在别处 | 目标群未打开
F28.03-02 | action | A | 发送 | 提交可辨认的普通消息 | 记录原消息及请求标识
F28.03-03 | action | A | 原消息 | 点击 | 打开操作菜单
F28.03-04 | action | A | 消息详情 | 点击 | 可见本机写入和后续状态
F28.03-05 | action | A | 重新核实 | 按同一请求查询 | 设备状态、对端收取分别有据可查
F28.03-06 | outcome | B | 目标群 | 打开并找到原消息 | 正文与请求匹配
F28.03-07 | outcome | A | 重新核实 | 再次查同一条 | 按实际凭据更新收取状态，写入不代表已读
F28.03-08 | action | A | Code 候选 | 从 @ 列表选中 | 提及目标正确
F28.03-09 | action | A | 发送 | 发起独立任务 | 保留本次任务标识
F28.03-10 | action | A | 任务消息详情 | 回答后重新核实 | 任务结果对应此问题，与普通消息区分
F28.03-11 | recovery | A | 重新核实 | 在没有对端收取凭据时查询 | 保留未核实，不自动重发

<a id="f28-05"></a>

## F28.05　核对单条消息详情

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 历史、回执与断线 · 后续 · 旅程 14、14.4、43.4

- **开始前**　当前会话有一条已发消息
- **准备**　多话题、可撤权消息
- **结果**　能确认消息已写入原会话，不把写入当作对方已读
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)　原消息定位

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F28.05-01 | action | A | 已发消息 | 点击 | 打开操作菜单
F28.05-02 | action | A | 消息详情 | 点击 | 显示发送人、时间、原话题、任务状态
F28.05-03 | action | A | 其他标签 | 切换话题 | 详情不误指新话题
F28.05-04 | action | A | 搜索框 | 搜索原消息 | 匹配原记录
F28.05-05 | action | A | 原消息结果 | 点击 | 返回原文
F28.05-06 | action | A | 消息详情 | 重新打开 | 与第一次为相同消息
F28.05-07 | outcome | A | 写入状态 | 核对回执 | 确认已写入原会话，不能推断对方已读
F28.05-08 | recovery | A | 详情弹层 | 打开时撤销访问权 | 详情关闭，无重复提交入口

<a id="f29-01"></a>

## F29.01　恢复中断的消息流

[#3178](https://github.com/Hyprial/mobe/issues/3178) · 历史、回执与断线 · 后续 · 旅程 43.4、56、56.8

- **开始前**　原会话可正常收发，双方有对照消息
- **准备**　双端、可断线及撤权
- **结果**　按原请求读取状态，不新增消息或任务
- **已有参考**　[chat-daemon.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)、[connected-chat-recovery-page.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/connected-chat-recovery-page.test.tsx)　重连与原请求查验

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F29.01-01 | action | A | 连接 | 对照消息已存在时断开 | 原消息仍可识别
F29.01-02 | action | A | 连接 | 恢复网络 | 能在原会话继续查询
F29.01-03 | action | A | 原消息 | 打开菜单 | 选中原始记录
F29.01-04 | action | A | 消息详情 | 点击 | 显示原请求
F29.01-05 | action | A | 重新核实 | 第一次查询 | 只读取原请求状态
F29.01-06 | action | A | 重新核实 | 再次查询 | 仍指向同一请求
F29.01-07 | outcome | 两端 | 对照记录 | 比对消息和任务数量 | 原消息各仅一条，没有新增任务
F29.01-08 | recovery | A | 重新核实 | 再次断线时尝试 | 先恢复连接，不产生补发
F29.01-09 | recovery | A | 消息详情 | 恢复后撤去访问权 | 详情关闭，旧入口不再可用

<a id="f15-01"></a>

## F15.01　首次设置 mobé

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 04、04.5、04.6、54.1

- **开始前**　账号已登录，主助手存在但未完成配置
- **准备**　配对手机、电脑、可复用接入
- **结果**　未配置时没有消息输入框。手机显示执行电脑，配置在电脑生效
- **已有参考**　[main-agent.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/main-agent.test.tsx)、[first-use-onboarding.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/first-use/first-use-onboarding.test.tsx)　主助手入口和设备准备

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.01-01 | action | 本人 | 主助手对话 | 首次打开 | 未配置时无消息输入框，有开始设置入口
F15.01-02 | action | 本人 | 开始设置 | 点击 | 进入设置流程
F15.01-03 | action | 本人 | 运行电脑 | 核对可执行设备 | 与实际目标电脑一致
F15.01-04 | action | 手机 | 运行电脑 | 从配对端查看 | 显示同一执行电脑
F15.01-05 | action | 本人 | AI 工具 | 选择可用工具 | 展示支持的接入方式
F15.01-06 | action | 本人 | 接入方式 | 查看默认项 | 可用接入已预选
F15.01-07 | action | 本人 | 已保存账号 | 切换到可复用账号 | 可选择对应模型
F15.01-08 | action | 本人 | API Key 接入 | 另选已保存的密钥接入 | 模型列表跟随接入变化
F15.01-09 | action | 本人 | 模型 | 选择可用模型 | 显示有效选择
F15.01-10 | recovery | 本人 | 取消 | 点击 | 未启动主助手，能再次设置
F15.01-11 | action | 本人 | 开始设置 | 重开并核对配置 | 运行电脑、工具、接入和模型正确
F15.01-12 | action | 本人 | 启动 mobe | 点击 | 提交一次启动
F15.01-13 | outcome | 电脑端 | 主助手 | 核对实际运行状态 | 配置在指定电脑生效，就绪后出现输入框
F15.01-14 | recovery | 本人 | 启动 mobe | 执行电脑离线时尝试 | 不能误报成功，重连后可继续
F15.01-15 | recovery | 本人 | 账号登录 | 授权失效时重新授权 | 成功后可重新选择接入
F15.01-16 | recovery | 本人 | 密钥验证 | 密钥无法复用时重新验证 | 通过后才能继续

<a id="f15-02"></a>

## F15.02　核对首答

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 05、05.2、05.3

- **开始前**　主助手已启动，输入框可用
- **准备**　可实际回答的主助手
- **结果**　第一条回答先列买菜，再列还书。第二条回答顺序相反。两次回答都在原对话
- **已有参考**　[chat-daemon.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/chat-daemon.acceptance.mjs)　直接对话与回复

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.02-01 | action | 本人 | 主助手输入框 | 输入“请把买菜、还书列成两条待办” | 原对话可发送
F15.02-02 | action | 本人 | 发送 | 提交第一问 | 问题仅出现一次
F15.02-03 | outcome | 本人 | 第一条答复 | 检查作者和内容 | 主助手在原对话先列买菜，再列还书
F15.02-04 | action | 本人 | 输入框 | 只输入“倒序” | 不补充原始物品
F15.02-05 | action | 本人 | 发送 | 发起第二问 | 原对话新增一次提问
F15.02-06 | outcome | 本人 | 第二条答复 | 对照首答 | 新的主助手回答先还书，再买菜
F15.02-07 | recovery | 本人 | 主助手状态 | 只有发送回执时查看运行情况 | 不把写入成功计为收到答复

<a id="f15-03"></a>

## F15.03　建群失败后改用手动操作

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 11、11.4、11.7

- **开始前**　主助手无法代办建群，账号有手动建群权限
- **准备**　代办不可用，允许手动建群
- **结果**　本人重新核对成员与群名，确认后才提交。此项只验收手动恢复。另在旅程 11 核对对话建群
- **已有参考**　[chat-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat/chat-view.test.tsx)、[group-daemon-admin.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs)　转到群表单、建群交互

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.03-01 | action | 本人 | 主助手输入框 | 输入“请帮我建群” | 未授予创建权限
F15.03-02 | action | 本人 | 发送 | 在助手无法代办时提交 | 可转入手动流程，未创建群
F15.03-03 | action | 本人 | 新建 | 点击 | 展开菜单
F15.03-04 | action | 本人 | 新建群聊 | 点击 | 打开手动表单
F15.03-05 | action | 本人 | 群名 | 填“项目讨论” | 名称与输入相符
F15.03-06 | action | 本人 | 周多线 | 勾选指定成员 | 候选账号与预期一致
F15.03-07 | recovery | 本人 | 取消 | 点击 | 不创建群，聊天提名不构成授权
F15.03-08 | action | 本人 | 新建群聊 | 重开 | 显示手动表单
F15.03-09 | action | 本人 | 群名 | 填“项目讨论” | 仍需本人选择成员
F15.03-10 | action | 本人 | 成员勾选框 | 选择周多线 | 可核对群名及成员
F15.03-11 | action | 本人 | 创建群聊 | 本人核对后点击 | 只提交一次
F15.03-12 | outcome | 本人 | 新群详情 | 查看群名及名册 | 项目讨论仅含确认的成员，不计对话代建成功

<a id="f15-05"></a>

## F15.05　重置主助手

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 首轮 · 旅程 54、54.2、54.3

- **开始前**　已确认目标是主助手，已知当前运行配置
- **准备**　专用可重置账号、保留的 AI 接入
- **结果**　清除本账号的助手对话、上下文和本机助手配置，保留 AI 接入。重新打开设置可选用已有接入
- **已有参考**　[main-agent-reset.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)　主助手重置入口、预览及取消

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.05-01 | action | 本人 | 主助手标题 | 打开已配置的助手 | 可识别主助手和当前配置
F15.05-02 | action | 本人 | 重置主助手 | 点击 | 显示重置确认，目标正确
F15.05-03 | recovery | 本人 | 取消 | 点击 | 保留原配置、历史和上下文，未提交重置
F15.05-04 | action | 本人 | 重置主助手 | 再次打开确认框 | 仍是本账号主助手
F15.05-05 | action | 本人 | 确认重置 | 点击 | 只执行一次
F15.05-06 | outcome | 本人 | 主助手对话 | 重开查看 | 本账号旧对话和本机助手配置清除
F15.05-07 | outcome | 本人 | 重新设置页 | 查看可用接入 | 已有 AI 接入仍可用
F15.05-08 | recovery | 本人 | 取消设置 | 回到未配置对话 | 仍能从原对话进入设置
F15.05-09 | recovery | 本人 | 开始设置 | 再次进入 | 可选原有接入，不要求重新添加
F15.05-10 | outcome | 本人 | 启动 mobe | 重新配置并启动 | 能够重新提问
F15.05-11 | outcome | 本人 | 发送 | 仅追问重置前的特有上下文 | 不复用旧对话内容

<a id="f15-06"></a>

## F15.06　停用和重新启用个人助手

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 54、54.2、54.3

- **开始前**　个人助手正在运行
- **准备**　两个独立账号与主助手
- **结果**　停用时明确提示不可用，启用后才能收到答复
- **已有参考**　[main-agent.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/chat-entry/main-agent.test.tsx)、[agent-directory.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/agent-directory.acceptance.mjs)　主助手定位与状态变化

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.06-01 | action | 本人 | 主助手标题 | 点击 | 显示运行状态与停用入口
F15.06-02 | action | 本人 | 停用 | 等待状态生效 | 显示不可用
F15.06-03 | action | 本人 | 原对话输入区 | 尝试提问 | 明确停用原因，不能得到有效回答
F15.06-04 | recovery | 本人 | 账号切换器 | 切换到已启用的另一账号 | 不会继承原账号的停用状态
F15.06-05 | recovery | 本人 | 账号切换器 | 切回 | 原账号仍停用
F15.06-06 | action | 本人 | 主助手标题 | 重新打开 | 有启用入口
F15.06-07 | action | 本人 | 启用 | 等待就绪 | 恢复可用
F15.06-08 | action | 本人 | 输入框 | 写入新的问题 | 可正常输入
F15.06-09 | action | 本人 | 发送 | 点击 | 提交新问题
F15.06-10 | outcome | 本人 | 回答气泡 | 核对本轮作者及问题 | 只在启用后收到对应新回答

<a id="f15-07"></a>

## F15.07　查看进度和停止任务

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 18、18.2、43.10

- **开始前**　已进入每周同步
- **准备**　可控长任务、完成任务及断线
- **结果**　前一条显示已停止，不继续交付。新任务单独显示等待补充或执行结果
- **已有参考**　[group-mention.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/chat-channels/group-mention.test.tsx)　仅有群内点选 Agent 的基础

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.07-01 | action | 本人 | 每周同步提及 | 输入 @ | 显示候选
F15.07-02 | action | 本人 | Code 候选 | 点击 | 选中实际 Agent
F15.07-03 | action | 本人 | 输入框 | 输入“先暂停” | 保留有效提及
F15.07-04 | action | 本人 | 发送 | 点击 | 出现任务进度，任务处于执行中
F15.07-05 | action | 本人 | 停止 | 针对该任务点击 | 显示已停止
F15.07-06 | outcome | 本人 | 原任务卡片 | 观察后续结果 | 不继续交付原任务
F15.07-07 | action | 本人 | Code 候选 | 重新从 @ 列表选择 | 仍为同一个 Agent
F15.07-08 | action | 本人 | 输入框 | 输入“按红茶、咖啡的顺序编号” | 新任务内容正确
F15.07-09 | action | 本人 | 发送 | 点击 | 提交新任务
F15.07-10 | outcome | 本人 | 新任务卡片 | 核对独立请求 | 单独显示等待补充或执行结果，旧任务仍停止
F15.07-11 | recovery | 本人 | 历史记录 | 执行时断线再恢复 | 先读原任务，不能据此重发
F15.07-12 | recovery | 本人 | 停止入口 | 在任务完成后检查 | 不能再次停止已完成任务

<a id="f15-08"></a>

## F15.08　只批准一次发布动态

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 主助手 · 后续 · 旅程 18、18.2、34、34.1、34.2.1、34.3、34.4

- **开始前**　每周同步内的 Code 可提供完整服务
- **准备**　群内 Code、审批与动态发布权限
- **结果**　拒绝后不发布。批准后只发布一次。下一次仍需核对
- **已有参考**　[feed-blocks-publish.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/feed/blocks/feed-blocks-publish.test.ts)　仅有动态发布基础

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F15.08-01 | action | 本人 | Code 候选 | 在每周同步点选 | 目标具有完整服务权限
F15.08-02 | action | 本人 | 输入框 | 输入“发布动态：本周小结” | 待发送内容正确
F15.08-03 | action | 本人 | 发送 | 提交第一轮请求 | 仅出现待核对操作
F15.08-04 | action | 本人 | 核对操作 | 核对正文和组织可见范围 | 批准前未发布
F15.08-05 | recovery | 本人 | 拒绝 | 点击 | 第一轮结束，动态列表没有新增
F15.08-06 | action | 本人 | Code 候选 | 第二次点选 | 提及同一 Agent
F15.08-07 | action | 本人 | 输入框 | 键入与第一轮相同的请求 | 可核对内容
F15.08-08 | action | 本人 | 发送 | 提交第二轮 | 生成独立确认请求
F15.08-09 | action | 本人 | 核对操作 | 打开第二轮详情 | 内容及可见范围一致
F15.08-10 | action | 本人 | 仅批准这一次 | 点击 | 对本次请求授权
F15.08-11 | outcome | 本人 | 动态列表 | 按本轮标记核对 | 只有一条可见动态
F15.08-12 | action | 本人 | Code 候选 | 第三次点选 | 仍指向 Code
F15.08-13 | action | 本人 | 输入框 | 键入相同发布请求 | 文本未变
F15.08-14 | action | 本人 | 发送 | 提交第三轮 | 仍需核对
F15.08-15 | action | 本人 | 核对操作 | 检查新请求 | 未复用上次授权
F15.08-16 | recovery | 本人 | 拒绝 | 点击 | 累计仍只有一条动态
F15.08-17 | recovery | 本人 | 仅批准这一次 | 在批准前撤权，再尝试授权 | 不发布
F15.08-18 | recovery | 本人 | 仅批准这一次 | 另轮批准前退群，再尝试授权 | 不发布
F15.08-19 | recovery | 本人 | 发送 | 以仅资料查询权限请求发布 | 不得创建动态

<a id="f16-01"></a>

## F16.01　查看已有 AI 接入

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22、22.2、22.2.1、22.2.2、22.2.3、22.2.4、22.8

- **开始前**　当前设备已登录，可访问本机设置
- **准备**　已安装和未安装工具、不同授权
- **结果**　「AI 工具」下拉菜单并列显示全部工具。已安装的排在前面。未安装的用灰字标注「未安装」，仍可选择。显示账号邮箱、电脑上的登录或 API Key 类型。只有可复用的授权才直接显示模型
- **已有参考**　[local-model-accounts.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/local-model-accounts.test.tsx)、[native-auth-inventory.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/contacts/native-auth-inventory.test.tsx)　账号类型、授权状态和失败重查

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.01-01 | action | 本人 | 设置 | 点击 | 出现本机设置入口
F16.01-02 | action | 本人 | 接入 AI | 点击 | 显示当前电脑及默认接入
F16.01-03 | action | 本人 | AI 工具下拉框 | 展开 | 工具并列列全，已安装在前，未安装灰字标注
F16.01-04 | action | 本人 | 未安装工具 | 点击灰字项 | 仍可选中，进入准备流程
F16.01-05 | action | 本人 | 已安装工具 | 切回 | 展示服务商与接入方式
F16.01-06 | outcome | 本人 | 接入列表 | 逐项核对类型 | 可区分账号邮箱、电脑登录与 API Key
F16.01-07 | outcome | 本人 | 模型列表 | 分别选择有效与失效授权 | 仅可复用授权直接显示模型
F16.01-08 | recovery | 本人 | 重新检查 | 检测失败后再点 | 失败有明确提示，恢复后列出真实接入，不能把失败当空列表

<a id="f16-02"></a>

## F16.02　使用账号登录

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 04.3、04.3.1、04.3.2、22、22.8

- **开始前**　目标服务商支持浏览器账号授权
- **准备**　受控 ChatGPT 账号与授权回调
- **结果**　服务商唯一时跳过选择，成功后返回原流程
- **已有参考**　[subscription-login.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/subscription-login.test.tsx)、[provider-accounts-api.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-accounts-api.test.ts)　登录轮询、取消与回调

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.02-01 | action | 本人 | 接入新的 AI | 点击 | 打开选择页
F16.02-02 | action | 本人 | AI 工具 | 选 Codex | 可选对应接入方式
F16.02-03 | action | 本人 | 接入方式 | 选择登录其他账号 | 没有可复用授权时默认账号登录
F16.02-04 | action | 本人 | 服务商选项 | 仅有一个服务商时检查 | 跳过多余选择
F16.02-05 | action | 本人 | 继续接入 | 需要准备组件时点击 | 准备完成后可登录
F16.02-06 | action | 本人 | 账号登录 | 点击 | 打开独立授权标签页
F16.02-07 | action | 授权页 | 确认 | 用受控账号完成 ChatGPT 授权 | 授权回到本次请求
F16.02-08 | outcome | 本人 | 原流程 | 核对已选接入 | 新账号可用并返回原入口
F16.02-09 | recovery | 本人 | 取消授权 | 点击 | 未写入新账号，允许重试
F16.02-10 | recovery | 本人 | 授权标签页关闭 | 授权中关闭页面 | 原流程可以再次登录
F16.02-11 | recovery | 本人 | 账号登录 | 让请求超时后重新发起 | 新请求独立，旧回调不能替换新授权

<a id="f16-03"></a>

## F16.03　使用 API Key

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 04.4、04.4.1、22.1、23、23.3

- **开始前**　服务商支持密钥接入，已准备测试凭据
- **准备**　受控测试凭据、脱敏校验
- **结果**　验证后回到原入口。密钥不进入消息、日志或回执
- **已有参考**　[secret-hygiene.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/secret-hygiene.test.tsx)、[provider-accounts-api.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-accounts-api.test.ts)　密钥输入清理和请求

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.03-01 | action | 本人 | AI 工具 | 选择支持密钥的工具 | 显示相应接入方式
F16.03-02 | action | 本人 | 接入方式 | 选择使用 API Key | 进入专用表单
F16.03-03 | action | 本人 | 继续接入 | 仅需组件时点击 | 可使用密钥表单
F16.03-04 | action | 本人 | 模型服务商 | 分别验证单选和多选配置 | 仅存在多个选项时需要选择
F16.03-05 | recovery | 本人 | 密钥框 | 输入无效测试值 | 不显示明文回显
F16.03-06 | recovery | 本人 | 验证并添加 | 提交无效值 | 提示验证失败，列表不新增
F16.03-07 | action | 本人 | 密钥框 | 用受控测试凭据重新输入 | 仅专用表单接收
F16.03-08 | action | 本人 | 验证并添加 | 提交一次 | 验证完成
F16.03-09 | outcome | 本人 | 原入口 | 返回并检查新接入 | 只添加已验证账号
F16.03-10 | outcome | 本人 | 消息、日志、回执 | 在隔离端检查泄露并只记录布尔结果 | 均不包含密钥，报告不保存原值

<a id="f16-04"></a>

## F16.04　检查账号连接

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22、22.7、22.8、23、23.3

- **开始前**　已有一个本机模型账号，已知对应服务商和启用状态
- **准备**　可控网关、账号及模型目录
- **结果**　分别显示网关、账号和可用模型
- **已有参考**　[local-model-accounts.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/local-model-accounts.test.tsx)、[gateway-consent.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/gateway-consent.test.tsx)　网关不可达及重查

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.04-01 | action | 本人 | 接入 AI | 点击 | 列出已有本机接入
F16.04-02 | action | 本人 | 目标账号 | 打开 | 身份及启用状态正确
F16.04-03 | action | 本人 | 检查连接 | 点击 | 启动一次检查
F16.04-04 | outcome | 本人 | 网关状态 | 核对服务可达性 | 单独显示网关结果
F16.04-05 | outcome | 本人 | 账号状态 | 核对授权 | 单独显示账号结果
F16.04-06 | outcome | 本人 | 可用模型列表 | 与测试服务比对 | 列出该账号可用模型
F16.04-07 | recovery | 本人 | 检查连接 | 服务地址不可达时点击 | 提示检查地址，不误报模型为空
F16.04-08 | recovery | 本人 | 检查连接 | 恢复网络或账号后重查 | 三项结果更新，不保留旧错误

<a id="f16-05"></a>

## F16.05　停用或恢复模型账号

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22.4、23、23.3

- **开始前**　有多个模型账号，至少一个已被 Agent 使用
- **准备**　同服务商多接入、最后有效密钥
- **结果**　使用处提示账号已停用。恢复后可重新检查
- **已有参考**　[provider-catalog-switch-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-catalog-switch-controller.test.tsx)、[provider-keys-view-model.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-keys-view-model.test.ts)　开关状态、最后密钥提示

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.05-01 | action | 本人 | 接入 AI | 打开多账号列表 | 可辨认目标账号
F16.05-02 | action | 本人 | 目标账号 | 点击 | 进入详情
F16.05-03 | action | 本人 | 使用此账号的 Agent | 点击 | 显示关联对象
F16.05-04 | action | 本人 | 返回 | 点击 | 可重新打开原账号
F16.05-05 | action | 本人 | 停用 | 对有其他可用密钥的账号操作 | 仅该账号停用
F16.05-06 | outcome | 本人 | 关联 Agent 发送 | 输入问题并提交 | 明确提示所用账号停用，保留原请求
F16.05-07 | recovery | 本人 | 恢复账号 | 重新启用原账号 | 账号状态恢复
F16.05-08 | recovery | 本人 | 检查连接 | 重查原账号 | 模型再次可用
F16.05-09 | recovery | 本人 | 重查原请求 | 按原请求核实 | 不重复创建请求
F16.05-10 | recovery | 本人 | 停用 | 改用正在使用的最后一把同服务商密钥 | 阻止直接停用，原绑定仍在

<a id="f16-06"></a>

## F16.06　删除接入

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22.7、23、23.3

- **开始前**　备有可删除的测试账号，已记录使用该账号的 Agent
- **准备**　可删除账号、绑定 Agent 和对照账号
- **结果**　只删除所选账号。打开受影响的 Agent 详情可见重选模型提示
- **已有参考**　[provider-screen-v1.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-screen-v1.test.tsx)、[provider-catalog-switch-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-catalog-switch-controller.test.tsx)　删除确认与未知结果

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.06-01 | action | 本人 | 目标接入 | 从接入 AI 打开 | 显示目标账号
F16.06-02 | action | 本人 | 删除接入 | 点击 | 列出受影响 Agent
F16.06-03 | recovery | 本人 | 取消 | 点击 | 账号、绑定和其他接入均保留
F16.06-04 | action | 本人 | 删除接入 | 重开 | 仍指向指定账号
F16.06-05 | action | 本人 | 确认删除 | 点击 | 只提交一次
F16.06-06 | outcome | 本人 | 接入列表 | 重新读取 | 仅所选账号消失
F16.06-07 | outcome | 本人 | 关联 Agent 标题 | 从原对话打开 | 明确提示重新选择模型
F16.06-08 | recovery | 本人 | 接入列表 | 删除响应未知时刷新 | 按读回结果判定，避免重复删除

<a id="f16-07"></a>

## F16.07　安装缺少的工具

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 04.2、04.2.1、04.2.2、22、22.8

- **开始前**　运行电脑缺少所选 AI 工具
- **准备**　配对手机、可还原的安装环境
- **结果**　两端都显示目标电脑。自动安装后重新检测。按官方指引安装后点「我已安装，重新检查」。仍未检测到工具时留在当前页重试。检测通过后才检查授权
- **已有参考**　[first-use-onboarding.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/first-use/first-use-onboarding.test.tsx)、[gateway-consent.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/gateway-consent.test.tsx)　安装同意、手动指引及重查

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.07-01 | action | 本人 | AI 工具下拉框 | 选择标记未安装的工具 | 仍能选中
F16.07-02 | action | 手机 | 运行电脑 | 核对设备 | 指向目标电脑
F16.07-03 | action | 电脑 | 运行电脑 | 核对同一设备 | 安装只发生在目标电脑
F16.07-04 | action | 本人 | 一键安装 | 对支持自动安装的工具点击 | 成功后自动重新检测
F16.07-05 | action | 本人 | 查看安装指引 | 另选需手动安装的工具 | 打开对应官方指引
F16.07-06 | recovery | 本人 | 我已安装，重新检查 | 实际尚未安装时点击 | 留在当前页可重试，不提前检查授权
F16.07-07 | action | 电脑 | 安装程序 | 按官方步骤安装到隔离环境 | 安装在选定电脑
F16.07-08 | action | 本人 | 我已安装，重新检查 | 点击 | 检测通过后才进入授权检查
F16.07-09 | action | 本人 | 继续接入 | 需要 Magpie 时点击 | 由目标电脑安装并启动组件
F16.07-10 | outcome | 本人 | 工具状态 | 重新检测并核对两端 | 工具可用，执行电脑一致
F16.07-11 | recovery | 本人 | 取消安装 | 点击 | 保留选择，可重新开始
F16.07-12 | recovery | 本人 | 一键安装 | 模拟安装失败 | 提示原因，可对同一工具重试
F16.07-13 | recovery | 本人 | 安装进度 | 目标电脑离线 | 停止安装且不误报完成

<a id="f16-08"></a>

## F16.08　设置默认 AI 接入

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22、22.3、22.8

- **开始前**　已有 Agent，尚未选好默认 AI 接入
- **准备**　已有 Agent 与另一可用接入
- **结果**　新建时预选该接入，已有 Agent 保留原配置
- **已有参考**　[provider-catalog-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-catalog-view.test.tsx)　仅有模型偏好保存

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.08-01 | action | 本人 | 接入 AI | 打开包含可用账号的列表 | 记录原 Agent 的配置
F16.08-02 | action | 本人 | 目标账号 | 选中 | 显示可用状态
F16.08-03 | action | 本人 | 设为默认 AI 接入 | 点击 | 仅目标账号标为默认
F16.08-04 | action | 本人 | 新建 Agent | 打开表单 | 默认预选此接入
F16.08-05 | action | 本人 | 保存 | 使用预选值创建测试 Agent | 新配置已保存
F16.08-06 | outcome | 本人 | 原 Agent 编辑页 | 核对接入和模型 | 已有 Agent 保留原配置
F16.08-07 | recovery | 本人 | 接入新的 AI | 无可用接入时新增 | 添加成功后才可设为默认

<a id="f16-09"></a>

## F16.09　选择并验证模型

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 04、04.1、22、22.8

- **开始前**　当前电脑已保存两个可用的 AI 接入
- **准备**　同工具双账号、不同模型、断网
- **结果**　模型列表与所选接入一致。同一工具的不同账号可分别选择
- **已有参考**　[model-binding.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/model-binding.test.ts)、[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)　绑定状态与拒绝后的草稿

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.09-01 | action | 本人 | 创建页 AI 工具 | 选择已接入工具 | 显示同工具的两个账号
F16.09-02 | action | 本人 | 账号甲 | 选中 | 仅列甲的模型
F16.09-03 | action | 本人 | 模型下拉框 | 选择甲的模型 | 显示正确选择
F16.09-04 | action | 本人 | 账号乙 | 切换到同工具另一账号 | 可用模型更新，不沿用无效值
F16.09-05 | action | 本人 | 模型下拉框 | 选择乙的模型 | 当前组合有效
F16.09-06 | action | 本人 | 创建 Agent | 点击 | 用乙的选择提交
F16.09-07 | outcome | 本人 | Agent 编辑页 | 重开核对 | 保存的接入记录和模型均对应乙
F16.09-08 | recovery | 本人 | 模型下拉框 | 离线读取 | 提示读取失败，不显示伪空列表
F16.09-09 | recovery | 本人 | 模型选择 | 模型已不可用时重新选择账号和模型 | 重新验证后才允许创建

<a id="f16-10"></a>

## F16.10　配置自定义服务商

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 23、23.1、23.2、23.3

- **开始前**　已知测试服务的地址和可用模型
- **准备**　受控服务地址与模型目录
- **结果**　重开账号可查地址。检查连接可查对应模型
- **已有参考**　[provider-catalog-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/model/provider-catalog-view.test.tsx)　自定义配置提交

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.10-01 | action | 本人 | 接入 AI 的添加 | 点击 | 打开服务商选择
F16.10-02 | action | 本人 | 服务商 | 选自定义 | 展示名称及地址输入框
F16.10-03 | action | 本人 | 名称框 | 输入“项目” | 保留名称
F16.10-04 | recovery | 本人 | 服务地址 | 提交缺少域名的地址 | 无法保存，要求修正域名
F16.10-05 | recovery | 本人 | 服务地址 | 提交带虚构账号的地址 | 拒绝带账号的地址
F16.10-06 | recovery | 本人 | 服务地址 | 提交带查询参数的地址 | 拒绝该地址，未创建接入
F16.10-07 | action | 本人 | 服务地址 | 改为受控测试地址 | 地址合法
F16.10-08 | action | 本人 | 安装 | 准备所需工具 | 安装完成后可授权
F16.10-09 | action | 本人 | 授权 | 完成测试授权 | 可保存配置
F16.10-10 | action | 本人 | 项目 · Pi | 关闭后重开 | 地址仍与原输入相同
F16.10-11 | action | 本人 | 检查连接 | 点击 | 请求测试服务
F16.10-12 | outcome | 本人 | 模型列表 | 核对预置模型集合 | 仅显示对应服务的模型

<a id="f16-11"></a>

## F16.11　删除前查找依赖

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 模型与工具 · 后续 · 旅程 22.5、22.6、23、23.3

- **开始前**　至少一个 Agent 绑定了模型账号
- **准备**　有依赖和无依赖账号
- **结果**　只列当前账号绑定该模型的 Agent，可以进入编辑
- **已有参考**　[model-binding.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/model-binding.test.ts)　仅有绑定状态读取

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F16.11-01 | action | 本人 | 模型账号 | 打开已绑定账号 | 接入身份可辨
F16.11-02 | action | 本人 | 使用此账号的 Agent | 展开依赖项 | 只列该账号绑定对应模型的 Agent
F16.11-03 | action | 本人 | 依赖项 | 选择一项 | 进入该 Agent 的编辑入口
F16.11-04 | action | 本人 | 基本设置 | 核对绑定 | 账号、工具和模型一致
F16.11-05 | outcome | 本人 | 依赖列表 | 对照同模型的其他账号 | 其他账号绑定者未混入
F16.11-06 | recovery | 本人 | 使用此账号的 Agent | 改选无绑定账号 | 明确显示无关联
F16.11-07 | recovery | 本人 | 删除确认的取消 | 有依赖账号尝试删除后取消 | 原账号与关联 Agent 绑定保留

<a id="f17-01"></a>

## F17.01　创建 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 24、24.3、24.10、27、27.1、28、28.4、31、31.5

- **开始前**　已登录电脑端
- **准备**　同机双 Agent、同程序默认成员
- **结果**　保存后自动启动，进入对话。在电脑右侧内容区居中提示结果
- **已有参考**　[agent-create-loss.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/agent-create-loss.acceptance.mjs)、[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)　丢创建响应与新增成员命名

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.01-01 | action | 本人 | 新建 Agent | 打开创建表单 | 显示当前电脑与默认接入
F17.01-02 | action | 本人 | 名称框 | 输入唯一名称 Code | 保留正确名称
F17.01-03 | action | 本人 | AI 接入 | 核对默认接入 | 指向可用账号
F17.01-04 | action | 本人 | 模型 | 核对预选项 | 属于指定接入
F17.01-05 | action | 本人 | 职责 | 分别留空和填写 | 可选字段不会阻止合法创建
F17.01-06 | action | 本人 | 所属组织 | 分别不选和指定组织 | 归属与所选范围一致
F17.01-07 | action | 本人 | 保存 | 提交一次合法表单 | 无需另点启用
F17.01-08 | outcome | 本人 | 电脑右侧内容区 | 观察结果 | 结果提示居中，自动进入所建 Agent 对话
F17.01-09 | outcome | 本人 | 对话输入框 | 发送本轮探针 | Agent 自动启动并可回复
F17.01-10 | recovery | 本人 | 接入新的 AI | 无可用接入时打开 | 创建草稿仍在
F17.01-11 | recovery | 本人 | 取消接入 | 回到原表单 | 原名称、职责和目录均保留
F17.01-12 | recovery | 本人 | 接入新的 AI | 重新进入并完成接入 | 新接入自动选中，可继续创建
F17.01-13 | action | 本人 | 主助手输入框 | 另次输入名称、职责和资料路径 | 展示待核对方案
F17.01-14 | action | 本人 | 确认创建 | 核对后点击 | 只创建对应对象
F17.01-15 | action | 两份创建表单 | 添加 harness | 在两个独立 Agent 分别添加默认成员 | 两者使用同一程序，无须手改成员名
F17.01-16 | action | 本人 | 第二个 Agent 的保存 | 保持第一个运行后提交 | 第二个也能启动
F17.01-17 | outcome | 本人 | 两个 Agent 对话 | 交替发送不同标记并核对作者 | 两者同时可用，无成员占用冲突或串答

<a id="f17-02"></a>

## F17.02　创建后自动启动

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 后续 · 旅程 24、24.5、24.10

- **开始前**　已填写名称，至少有一个可用的 AI 接入
- **准备**　目录权限对照、可控启动失败
- **结果**　合法配置保存后自动启动，无须另点启用
- **已有参考**　[creation.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/creation.test.tsx)、[first-start.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/first-start.test.tsx)　创建结果与首次启动流程

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.02-01 | action | 本人 | 高级设置 | 点击 | 显示工作目录
F17.02-02 | action | 本人 | 工作目录 | 输入测试账号无权访问的目录 | 保留路径以便纠正
F17.02-03 | recovery | 本人 | 创建 | 尝试提交无权路径 | 就地提示，名称和其他输入保留，未创建
F17.02-04 | action | 本人 | 工作目录 | 改为可读目录 | 原错误可清除
F17.02-05 | action | 本人 | 创建 | 只点击一次 | 保存成功
F17.02-06 | outcome | 本人 | 运行状态 | 观察至完成 | 无需手动启用即可运行，目录与选择一致
F17.02-07 | recovery | 本人 | 启动状态 | 另次让创建成功但启动失败 | 单独说明启动失败，目录中仅有一个对象
F17.02-08 | recovery | 本人 | Agent 列表 | 重读原对象 | 后续处理沿用该对象，不重复创建

<a id="f17-03"></a>

## F17.03　编辑 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 后续 · 旅程 25、25.1、25.6

- **开始前**　已创建目标 Agent，已有可对照的对话记录
- **准备**　组织 A 与 B、第二位成员
- **结果**　个人 Agent 的同一段私聊在本人各组织可见。加入 A 后只在 A 显示。原私聊保留，其他成员不会自动获得私聊记录
- **已有参考**　[agent-org-listing-routes.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/org/agent-org-listing-routes.test.tsx)、[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)　名册展示和编辑

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.03-01 | action | 本人 | Agent 标题 | 打开原私聊详情 | 确认是个人 Agent
F17.03-02 | action | 本人 | 编辑 | 点击 | 进入可编辑表单
F17.03-03 | action | 本人 | 头像 | 更改图片 | 显示新预览
F17.03-04 | action | 本人 | 职责 | 填写新职责 | 不影响既有对话
F17.03-05 | action | 本人 | 保存 | 完成编辑 | 重开资料可读回修改
F17.03-06 | outcome | 本人 | 组织切换器 | 在 A 与 B 切换查看个人 Agent | 两边可访问本人同一段原私聊
F17.03-07 | action | 本人 | 所属组织 | 选择组织 A | 展示影响范围
F17.03-08 | recovery | 本人 | 取消 | 点击 | 未改变归属或原会话
F17.03-09 | action | 本人 | 所属组织 | 重新选择 A | 显示待发布信息
F17.03-10 | action | 本人 | 发布 | 确认归属和范围后提交 | 归属变为 A
F17.03-11 | outcome | 本人 | 组织 B | 切到 B 检查 | 组织范围内不再列出该 Agent
F17.03-12 | outcome | 本人 | 组织 A | 切回核对 | Agent 可见，原私聊保留
F17.03-13 | outcome | 其他成员 | 组织名册 | 核对展示与原私聊 | 名册展示不改变归属，未获得本人的私聊记录

<a id="f17-04"></a>

## F17.04　更换 AI 接入或模型

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 后续 · 旅程 25、25.6

- **开始前**　Agent 正在运行，另有可用的模型或工具
- **准备**　主工具和接手工具、多条接入
- **结果**　主工具和接手工具均按选中的接入记录保存。旧工具名不覆盖有效选择。新增接入后回到原表单
- **已有参考**　[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)、[run-all-harness-lifecycle.py](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/contract/e2e/run-all-harness-lifecycle.py)　模型保存与运行中切换

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.04-01 | action | 本人 | AI 工具 | 在创建或编辑中展开 | 列出已保存接入
F17.04-02 | action | 本人 | 主工具接入 | 选另一条记录 | 模型列表随接入变化
F17.04-03 | action | 本人 | 主模型 | 选有效模型 | 回显匹配
F17.04-04 | action | 本人 | 接手工具接入 | 选独立接入记录 | 可为接手工具单独选模型
F17.04-05 | action | 本人 | 接手模型 | 选有效模型 | 主工具保持不变
F17.04-06 | action | 本人 | 接入新的 AI | 进入新增流程 | 原表单保留
F17.04-07 | recovery | 本人 | 取消接入 | 点击 | 原选择及未保存输入均在
F17.04-08 | action | 本人 | 接入新的 AI | 再次进入并完成新增 | 回原表单可核对新增接入
F17.04-09 | action | 本人 | 保存 | 点击 | 按所选记录提交
F17.04-10 | outcome | 本人 | 编辑页 | 重新打开 | 主工具与接手工具均按接入记录和模型保存，旧工具名未覆盖
F17.04-11 | recovery | 本人 | 接手工具 | 让原选择失效后再打开 | 异常项自动展开，提示更换或移除

<a id="f17-05"></a>

## F17.05　设置任务转交

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 后续 · 旅程 25.2、25.3、27、27.1

- **开始前**　已打开创建或编辑页。AI 工具至少有两个可用模型，或已有两个不同工具
- **准备**　同工具多模型及第二个账号
- **结果**　起初只有一个工具。浮窗保存后原位增加一条。优先工具旁显示图钉，基本设置同步选择。相同工具可以选不同模型
- **已有参考**　[entry-change.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/entry-change.acceptance.mjs)、[cell-draft.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/cell-draft.test.ts)　入口变更和成员配置

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.05-01 | action | 本人 | 高级设置 | 点击 | 显示任务转交
F17.05-02 | action | 本人 | 任务转交 | 展开 | 初始只有一个工具
F17.05-03 | action | 本人 | 添加接收 AI 工具 | 点击 | 打开浮窗
F17.05-04 | action | 本人 | 接入 | 选择与原工具相同的工具 | 可查看不同模型
F17.05-05 | action | 本人 | 模型 | 选择另一模型 | 组合合法
F17.05-06 | recovery | 本人 | 浮窗取消 | 点击 | 未增加条目，原优先项不变
F17.05-07 | action | 本人 | 添加接收 AI 工具 | 重新选定同工具不同模型 | 浮窗显示待保存配置
F17.05-08 | action | 本人 | 浮窗保存 | 点击 | 原位增加一条
F17.05-09 | action | 本人 | 新条目三点 | 点击 | 显示操作菜单
F17.05-10 | action | 本人 | 设为优先 | 点击 | 图钉转到新工具
F17.05-11 | action | 本人 | 基本设置 | 切回检查 | 工具选择与优先项同步
F17.05-12 | action | 本人 | 保存 Agent | 点击 | 提交并关闭
F17.05-13 | outcome | 本人 | 编辑页 | 重开检查 | 接收工具和优先项均持久保存
F17.05-14 | recovery | 本人 | 浮窗保存 | 换账号重复添加同工具同模型 | 拒绝重复，原条目数量不变

<a id="f17-06"></a>

## F17.06　停用与恢复

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 52、52.1、52.4

- **开始前**　测试 Agent 正在运行且已有会话
- **准备**　同机双 Agent、隔离 daemon 重启
- **结果**　停用保留对话，恢复后能在原会话继续使用
- **已有参考**　[agent-directory.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/agent-directory.acceptance.mjs)、[run-daemon-restart-survival.py](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/contract/e2e/run-daemon-restart-survival.py)　状态更新与 daemon 重启

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.06-01 | action | 本人 | 我的 Agent | 查看两个同时运行且有不同历史的 Agent | Code 和对照 Agent 均可用
F17.06-02 | action | 本人 | Code 条目 | 核对目标 | 进入 Code 详情
F17.06-03 | action | 本人 | 更多操作 | 点击 | 出现停用
F17.06-04 | action | 本人 | 停用 | 提交一次 | 等待真实结果再更新状态
F17.06-05 | outcome | 本人 | 对话详情 | 读回状态 | Code 已停用，原消息保留
F17.06-06 | outcome | 本人 | 另一 Agent 对话 | 发送独立问题 | 另一 Agent 继续回复
F17.06-07 | outcome | 测试端 | daemon | 重启隔离后台后等待恢复完成 | Code 仍停用，另一 Agent 自动恢复可用
F17.06-08 | outcome | 本人 | 另一 Agent 对话 | 重启后重新提问 | 得到对应本轮的新答
F17.06-09 | action | 本人 | Code 编辑 | 打开原对象 | 能核对当前状态
F17.06-10 | action | 本人 | 更多操作 | 点击 | 显示恢复
F17.06-11 | action | 本人 | 恢复 | 等待启动完成 | 原对象恢复运行
F17.06-12 | action | 本人 | 原对话输入框 | 输入全新问题 | 仍是原私聊
F17.06-13 | action | 本人 | 发送 | 点击 | 提交问题
F17.06-14 | outcome | 本人 | 原会话 | 核对前后消息 | 原记录保留，收到 Code 对新问题的回答
F17.06-15 | recovery | 本人 | 停用 | 另次中断操作响应 | 未获结果前不宣称已停
F17.06-16 | recovery | 本人 | 对话详情 | 重读状态后再决定操作 | 按实际结果显示，避免重复启停

<a id="f17-07"></a>

## F17.07　重置自建 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 创建、启停与重置 · 首轮 · 旅程 52、52.2、52.4

- **开始前**　已有自建测试 Agent，已记录原配置与工作目录
- **准备**　可重置的测试 Agent，保留表待定
- **结果**　取消后保留原消息。确认后清空本账号的私聊和上下文，保留配置与工作目录。最终保留规则待确认
- **已有参考**　[main-agent-reset.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)、[agent-panel-reset.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/panel/agent-panel-reset.test.tsx)　旧用例清除工作目录，与暂定要求有差异

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.07-01 | action | 本人 | Code 私聊输入框 | 要求给红茶、咖啡编号 | 问题可见
F17.07-02 | action | 本人 | 发送 | 提交问题 | 记录原回答和顺序
F17.07-03 | action | 本人 | 标题 | 打开自建 Agent 资料 | 身份与原会话一致
F17.07-04 | action | 本人 | 编辑 | 记录配置和工作目录 | 可供重置前后比对
F17.07-05 | action | 本人 | 更多操作 | 展开菜单 | 出现重置 Agent
F17.07-06 | action | 本人 | 重置 Agent | 点击 | 预览目标和清除范围
F17.07-07 | recovery | 本人 | 取消 | 点击 | 无清除写入，原配置不变
F17.07-08 | recovery | 本人 | 原私聊 | 重开检查 | 原问题和回答仍在
F17.07-09 | action | 本人 | 编辑 | 回到同一个 Code | 原配置可核对
F17.07-10 | action | 本人 | 更多操作 | 点击 | 重新打开菜单
F17.07-11 | action | 本人 | 重置 Agent | 点击 | 出现同一对象的确认框
F17.07-12 | action | 本人 | 确认重置 | 点击 | 只提交一次
F17.07-13 | outcome | 本人 | 原私聊 | 重开 | 本账号旧私聊消息清空
F17.07-14 | outcome | 本人 | 输入框 | 仅输入“反过来” | 未重述旧物品
F17.07-15 | outcome | 本人 | 发送 | 核对后续回答 | 不复用重置前的红茶、咖啡上下文
F17.07-16 | 待裁定 | 本人 | 编辑页配置 | 逐项对照原接入、模型与设置 | 暂定保留配置，待 #3139 明确保留表
F17.07-17 | 待裁定 | 本人 | 工作目录 | 重开核对原路径 | 暂定保留工作目录，待 #3139 裁定
F17.07-18 | recovery | 本人 | 原对象详情 | 重置结果不明时先回读 | 未核实前不重复发起清除
F17.07-19 | 建议补测 | 本人 | 确认重置 | 同一次确认快速重复点击 | 建议核对实际只执行一次重置
F17.07-20 | 建议补测 | 本人 | 确认弹窗关闭 | 若有关闭入口，另轮关闭 | 建议核对未清除原消息或设置

<a id="f17-08"></a>

## F17.08　删除自建 Agent

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 52、52.3、52.4

- **开始前**　自建测试 Agent 已加入群聊，能核对删除前的名册
- **准备**　两私聊、群名册、可控任务状态
- **结果**　两个私聊话题都消失。群成员不再包含此 Agent。主助手没有删除入口
- **已有参考**　[agent-destroy-confirmation.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/contacts/agent-destroy-confirmation.test.tsx)、[main-agent-reset.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/main-agent-reset.acceptance.mjs)　删除预览、取消、主助手无删除

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.08-01 | action | 本人 | Code 标题 | 展开菜单 | 当前私聊可读
F17.08-02 | action | 本人 | 再开一个对话 | 打开第二个话题 | 两段私聊均可识别
F17.08-03 | action | 本人 | 群名册 | 记录删除前成员 | 包含 Code
F17.08-04 | action | 本人 | Code 标题 | 重新进入 | 目标正确
F17.08-05 | action | 本人 | 编辑 | 点击 | 可见更多操作
F17.08-06 | action | 本人 | 更多操作 | 点击 | 展开菜单
F17.08-07 | action | 本人 | 删除 Agent | 点击 | 出现影响确认
F17.08-08 | recovery | 本人 | 取消 | 点击 | 两条私聊和群成员关系均保留
F17.08-09 | action | 本人 | 删除 Agent | 重新发起 | 仍指向同一个 Code
F17.08-10 | action | 本人 | 确认删除 | 点击 | 提交一次
F17.08-11 | outcome | 本人 | 最近会话 | 重查两条私聊 | 两话题均消失
F17.08-12 | outcome | 本人 | 群成员 | 重新打开 | 群中不再包含 Code
F17.08-13 | outcome | 本人 | 主助手操作菜单 | 核对可用项 | 无删除入口
F17.08-14 | recovery | 本人 | 删除 Agent | 任务执行中尝试 | 阻止删除，原对象仍在
F17.08-15 | recovery | 本人 | 删除 Agent | 有待确认任务时尝试 | 不能删除，对象和任务均保留

<a id="f17-09"></a>

## F17.09　保存时自动检查

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 24.3、24.4、24.5、25、25.4、25.6

- **开始前**　已打开创建好的 Agent 编辑页
- **准备**　可计数的测试模型端点
- **结果**　自动检查必填项、接入和连接关系。检查不发送模型请求
- **已有参考**　[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)　保存前检查和失败留稿

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.09-01 | action | 本人 | 编辑 | 打开已有 Agent | 表单加载原设置
F17.09-02 | action | 本人 | 名称 | 清空 | 其余草稿保留
F17.09-03 | recovery | 本人 | 保存 | 缺少名称时提交 | 就地提示，未覆盖原配置
F17.09-04 | recovery | 本人 | 名称 | 补回合法值 | 可继续修改
F17.09-05 | recovery | 本人 | 工作目录 | 填无效路径 | 保留其他输入
F17.09-06 | recovery | 本人 | 保存 | 提交无效目录 | 就地提示，未丢草稿
F17.09-07 | recovery | 本人 | 保存 | 使用失效接入时提交 | 定位接入错误，阻止保存
F17.09-08 | recovery | 本人 | 保存 | 配置无效连接时提交 | 定位连接错误，阻止保存
F17.09-09 | action | 本人 | 工作目录 | 修正路径、接入和连接 | 错误已消除
F17.09-10 | action | 本人 | 保存 | 以合法配置提交 | 完成必填、接入和连接校验
F17.09-11 | outcome | 测试端 | 模型服务 | 比对校验前后的推理请求计数 | 校验未发起模型推理请求，重开后配置正确

<a id="f17-10"></a>

## F17.10　绑定平台应用

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 26.7、27、27.1

- **开始前**　本人能创建或编辑 Agent
- **准备**　专用应用、已占用应用、无绑定账号
- **结果**　新平台原位加入列表。点条目修改，点三点菜单可删除。保存 Agent 后生效
- **已有参考**　[agent-platform-bindings.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/contacts/agent-platform-bindings.test.tsx)、[lark-unbind.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/lark-unbind.acceptance.mjs)　绑定和实际解绑

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.10-01 | action | 本人 | 高级设置 | 展开 | 接入平台可见
F17.10-02 | action | 本人 | 接入平台 | 点击 | 展开列表
F17.10-03 | action | 本人 | 添加平台 | 点击 | 出现平台浮窗
F17.10-04 | action | 本人 | 已授权应用 | 选择专用测试应用 | 目标账号明确
F17.10-05 | action | 本人 | 默认路由 | 选择有效路由 | 路由与平台匹配
F17.10-06 | recovery | 本人 | 浮窗取消 | 点击 | 原列表不变
F17.10-07 | action | 本人 | 添加平台 | 重新选择应用和路由 | 显示待提交绑定
F17.10-08 | action | 本人 | 浮窗保存 | 点击 | 原位新增平台条目
F17.10-09 | action | 本人 | 平台条目 | 打开后修改路由 | 编辑的是同一条
F17.10-10 | action | 本人 | 浮窗保存 | 点击 | 修改写入草稿
F17.10-11 | action | 本人 | 保存 Agent | 点击 | 提交配置
F17.10-12 | outcome | 本人 | 平台列表 | 重开核对绑定与路由 | 保存后生效，无设为优先入口
F17.10-13 | action | 本人 | 平台条目三点 | 点击 | 显示删除
F17.10-14 | action | 本人 | 删除 | 移除指定条目 | 其他平台不变
F17.10-15 | action | 本人 | 保存 Agent | 提交解绑 | 重开不再绑定
F17.10-16 | recovery | 本人 | 添加平台 | 选择被另一 Agent 占用的应用 | 不得重复绑定
F17.10-17 | recovery | 本人 | 接入新平台 | 无可用账号时打开 | 可进入新接入流程，取消保留原列表

<a id="f17-11"></a>

## F17.11　设置消息流向

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 26.7、26.9、27、27.1

- **开始前**　已有第二个 AI 工具或一个平台
- **准备**　第二工具或平台、有效连接
- **结果**　原位显示来源、目标和触发时机。平台和消息流向都没有「设为优先」
- **已有参考**　[cell-draft.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/cell-draft.test.ts)、[agent-edit-view.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-view.test.tsx)　连接编辑与展示

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.11-01 | action | 本人 | 消息流向 | 点击 | 展开列表
F17.11-02 | action | 本人 | 添加消息流向 | 点击 | 打开配置浮窗
F17.11-03 | action | 本人 | 来源 | 选择来源工具 | 显示对应来源
F17.11-04 | action | 本人 | 触发时机 | 选择有效时机 | 回显所选时机
F17.11-05 | action | 本人 | 目标 | 选择另一工具或平台 | 目标与来源不同
F17.11-06 | action | 本人 | 浮窗保存 | 点击 | 新增一条流向
F17.11-07 | outcome | 本人 | 流向行 | 核对展示 | 来源、时机、目标原位可见，流向与平台均无设优先
F17.11-08 | action | 本人 | 流向条目 | 打开修改触发时机 | 显示原配置
F17.11-09 | action | 本人 | 浮窗保存 | 点击 | 原位更新且未重复新增
F17.11-10 | action | 本人 | 条目三点 | 点击 | 出现删除入口
F17.11-11 | action | 本人 | 删除 | 移除所选流向 | 无关流向仍在
F17.11-12 | recovery | 本人 | 浮窗保存 | 来源与目标相同时尝试 | 拒绝自连
F17.11-13 | recovery | 本人 | 浮窗保存 | 另备一条相同连接后提交 | 拒绝重复，无额外行

<a id="f17-12"></a>

## F17.12　删除接收 AI 工具

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 25、25.3、25.3.1、25.6、26.9

- **开始前**　已有多个 AI 工具和一条消息流向
- **准备**　多工具和关联流向
- **结果**　同时移除关联流向。删除优先工具后，剩余的第一个工具优先。至少保留一个工具
- **已有参考**　[cell-draft.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/cell-draft.test.ts)、[entry-change.acceptance.mjs](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/acceptance/agents/entry-change.acceptance.mjs)　移除成员、关联连接与入口变化

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.12-01 | action | 本人 | 任务转交 | 展开多个工具 | 记录顺序、优先项和关联流向
F17.12-02 | action | 本人 | 优先工具三点 | 打开菜单 | 显示删除入口
F17.12-03 | action | 本人 | 删除 | 点击 | 查看将移除的目标
F17.12-04 | recovery | 本人 | 取消 | 点击 | 原工具、优先项和关联流向都不变
F17.12-05 | action | 本人 | 优先工具三点 | 重新打开 | 目标一致
F17.12-06 | action | 本人 | 删除 | 确认删除所选工具 | 工具数量减少一项
F17.12-07 | outcome | 本人 | 消息流向 | 核对关联关系 | 关联流向消失，无关流向不变
F17.12-08 | outcome | 本人 | 任务转交列表 | 核对优先标记 | 剩余第一项自动成为优先工具
F17.12-09 | recovery | 本人 | 最后一个工具的删除 | 仅余一个时尝试 | 禁止移除，保留至少一个工具

<a id="f17-13"></a>

## F17.13　保存基本和高级设置

[#3179](https://github.com/Hyprial/mobe/issues/3179) · 删除、绑定与保存 · 后续 · 旅程 25、25.1、25.5、25.6、27、27.1

- **开始前**　已打开自建 Agent 的编辑页
- **准备**　同账号双窗口、可读目录
- **结果**　所有新增字段在展开按钮下方。更换组织前提示权限影响
- **已有参考**　[agent-edit-controller.test.tsx](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/agent-edit-controller.test.tsx)、[cell-draft.test.ts](https://github.com/Hyprial/mobe/blob/6147ea56fd196bf3e6742ffa2fb609b419d6646f/gui/tests/features/agents/edit/cell-draft.test.ts)　冲突处理与草稿保留

步骤 | 类别 | 操作端 | 控件或观察点 | 动作与输入 | 应见结果
---|---|---|---|---|---
F17.13-01 | action | 本人 | 名称 | 修改显示名称 | 表单显示新值
F17.13-02 | action | 本人 | 职责 | 修改职责 | 保留新名称
F17.13-03 | action | 本人 | 高级设置 | 展开 | 所有新增字段位于展开按钮下方
F17.13-04 | action | 本人 | 工作目录 | 选择可读路径 | 显示对应路径
F17.13-05 | action | 本人 | 高级设置 | 收起 | 新增字段收拢，不清空输入
F17.13-06 | action | 本人 | 高级设置 | 重新展开 | 名称、职责和目录仍在
F17.13-07 | action | 本人 | 保存 | 点击 | 提交修改
F17.13-08 | outcome | 本人 | 编辑页 | 重新打开 | 基本和高级设置均与新值一致
F17.13-09 | outcome | 本人 | 组织选择器 | 选择另一组织 | 提交前提示权限影响
F17.13-10 | recovery | 本人 | 取消换组织 | 点击 | 保留原归属
F17.13-11 | recovery | 窗口乙 | 同对象编辑页 | 用另一测试窗口先保存不同值 | 原窗口持有旧版本
F17.13-12 | recovery | 窗口甲 | 保存 | 基于旧版本尝试提交 | 提示冲突，禁止直接覆盖
F17.13-13 | recovery | 本人 | 原对象 | 重新核对双方修改 | 他人更新仍在，可重新决定保存内容

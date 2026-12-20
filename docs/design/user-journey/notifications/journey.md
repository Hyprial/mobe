# 通知用户旅程

> **状态**　草稿，待瑞华修订后共同核对。缺口编号前缀 `NT-`。

用户怎样知道有事需要处理：铃铛、未读数、动态小点、系统通知、手机。按[旅程写法](../README.md#用户旅程的写法)：每一步先写 daemon 方法，再各写一行 GUI、CLI、手机。

## 现状

| 方面 | 今天的事实 | 依据 |
| --- | --- | --- |
| 铃铛 | 侧栏工具栏的铃铛，弹出最近通知，另有通知页。数据来自 `notifications.list`、`notifications.status`、`notifications.seen` | `gui/src/features/notifications/` |
| 通知种类 | 只有一种：`org-member-joined`（有人加入你的组织），点击打开组织成员页 | `src/mobe/core/app/application/messaging/notifications.py` |
| 未读消息 | 侧栏按对话显示未读数，来自对话列表 | `conversations.list` |
| 动态 | 新帖不增加铃铛数，动态入口出现小点（GF-D01、GF-D02） | [群聊与动态](../README.md)、`overview_materials/group-feed.yaml` |
| 系统通知 | 桌面系统通知、手机推送都没有设计；手机首版只有 App 内未读 | #1347 M4（开放 PR） |
| CLI | 没有查看通知的命令；`mobe message inbox` 读的是 Agent 收件箱，不是用户通知 | `mobe message --help` |

## 三类信号

| 信号 | 含义 | 是否计入铃铛 |
| --- | --- | --- |
| 对话未读数 | 有人或 Agent 给你发了消息 | 否 |
| 动态小点 | 有你能读的新动态 | 否（GF-D01） |
| 铃铛 | 需要你知道或处理、但不是一条消息的事 | 是 |

## 旅程

### NT-1 有人加入你的组织

- 初态：用户是组织成员，有人通过邀请加入。
- daemon：`notifications.status`、`notifications.list`、`notifications.seen`
- GUI：铃铛数字加一；打开后看到「<名字> 加入了 <组织>」，点击进入组织成员页，该条标为已读。
- CLI：没有（缺口 NT-G1，建议 `mobe notifications list`、`mobe notifications seen`）。
- 手机：不适用（首版不显示组织通知）。
- 期望：同一事件只出现一次；在任一处标为已读后，其他窗口同步。

### NT-2 收到新消息

- 初态：任一对话收到消息。
- daemon：`conversations.list`（未读数）、`daemon.subscribe`（推送更新）
- GUI：侧栏该对话的未读数增加，对话移到「最近」顶部；铃铛不变。
- CLI：`mobe message conversation` 列出对话（缺口 NT-G2：不显示未读数）。
- 手机：对话列表显示未读数（#1347 M4）。
- 期望：电脑和手机读过其中一处，另一处的未读数同步减少。

### NT-3 有新动态

- 初态：有人发布了你能读的动态。
- daemon：`feed.*`
- GUI：动态入口出现小点，帖子作者旁有同色点；铃铛不变。
- CLI：没有动态命令（见审计「旅程 8」）。
- 手机：首版不做。
- 期望：按 GF-D01、GF-D02。

### NT-4 需要你处理的系统事件

- 初态：Agent 被阻塞、harness 登录过期、本机模型账号过期、mobe 已升级或需要重启、手机请求配对。
- daemon：今天这些都不产生通知（缺口 NT-G3）。
- GUI：铃铛里出现一条，点击直达处理的地方（Agent 设置、本机模型账号、更新页、配对确认框）。
- CLI：`mobe doctor` 能发现其中一部分；手机配对见 `mobe mobile status`。
- 手机：不适用。
- 期望：每类事件有明确的「处理完」条件，处理后自动标为已读。

### NT-5 窗口不在前台时

- 初态：mobe 窗口最小化或在后台。
- daemon：同 NT-1、NT-2。
- GUI：macOS app 和 Windows、Linux 桌面入口发系统通知（缺口 NT-G4：未设计）；浏览器中可选开启网页通知。
- CLI：不适用。
- 手机：不适用。
- 期望：用户可以按类别关闭；消息通知不显示正文，或由用户选择。

### NT-6 手机不在前台时

- 初态：手机 App 在后台。
- daemon：无。
- GUI：不适用。
- CLI：不适用。
- 手机：首版没有系统推送，回到 App 时刷新未读。推送需要一个在电脑之外常在线的服务，与 [X1](../../../reference/decisions.md#d-phone-needs-computer) 中「托管常开的云电脑」一起考虑，不在手机设计内。
- 期望：用户知道首版不会收到推送。

## 缺口

| 编号 | 层 | 缺口 |
| --- | --- | --- |
| NT-G1 | CLI | 没有查看或标记通知的命令 |
| NT-G2 | CLI | 对话列表不显示未读数 |
| NT-G3 | daemon、契约 | 只有「成员加入」一种通知；系统事件（NT-4）不产生通知 |
| NT-G4 | 原生壳、GUI | 桌面系统通知未设计 |

## 待决定

1. **NT-Q1** NT-4 列出的事件哪些进铃铛，哪些只在对应页面显示？
2. **NT-Q2** 桌面系统通知默认开还是关？消息通知是否显示正文？

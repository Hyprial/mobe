# 反馈 11 · 「和 mobe 对话」从问题到实际收件人

2026-12-16，macOS 的隔离源码版，基线 `360f8acb68a63e8e630a731cef214c3b791e2008`。本项独立于反馈 12 和 16。反馈原机使用 0.5.6.1，本次没有改动用户安装。

## 原操作和根因

在首页点「和 mobe 对话」，六个示例可以填入并修改。输入「请把买菜、还书列成两条待办」，再按发送。Chrome 159 显示「和 mobe 对话暂不可用」，输入仍在，`message.send` 为零。共享组件 `MobeCard` 把提交固定接到不可用通知，既没选择收件人，也没有提示如何配置。会话目录没有为这个入口提供内置身份。仅凭显示名投递可能发给恰好叫 mobe 的普通 Agent。

现在第一页的箭头表示「选择接收人」。选择器同时读取当前个人目录与可投递目标，核对地址和稳定编号，选择后再读一次。读失败或对象变化时保留问题。没有可用对象时介绍创建、选模型和启用步骤，可进入创建页或通讯录。用户选定对象后，在该对象的新对话草稿确认内容，点「发送」才调用原有聊天方法。原对话未发的正文和小结标签各自保留。问题正文留在当前会话内存，不放进页面地址。

## 操作与证据

1. 用隔离测试 home 启动真实 daemon 和生产构建的 GUI。新账号没有个人 Agent 时，在 1440 像素宽的页面输入上面的原问题，点击下一步。确认未发送，点「创建 Agent」，确认进入创建页。再次打开入口，原问题仍在。
2. 通过测试 IPC 预建单成员个人 Agent，配置 Codex 的受控模型。在通讯录点「启用」，`agent.start` 返回 HTTP 200。打开「和 mobe 对话」，输入原问题，点「选择接收人」，在「个人 Agent」行选择刚启用的对象。核对新聊天输入框与原问题一致，此时发信请求仍为零。
3. 在聊天点击「发送」。确认唯一一次 `message.send` 返回 HTTP 200 且收件地址等于刚创建的 Agent 地址。独立 IPC 由 `targets` 取本机测试用户，按回执会话号在 `conversations.list` 中匹配，查 `conversations.history` 同时得到问题和约定的回复。刷新后点最近对话，检查来自对方的回复，发送次数仍为一。
4. 另起空环境，在 390 像素宽重测选人、原文转入、确认发送和 IPC 问答，切回桌面刷新重进。两种尺寸选择框页面横向溢出均为 0。两轮分别记录 51、57 次浏览器请求，无失败请求、页面错误或意外外联。

两轮都用真实 Chrome、daemon 和 Codex 进程。模型由 `contract/e2e/_fake_provider.py` 的测试应答提供，启用工具回信。判断的是问答链路与接收人，未评价模型完成待办的质量。未提交问题只验同一登录会话内往返。刷新前尚未发送的草稿持久化、跨设备、真实外部模型、安装包和原生壳为 UNKNOWN。

## 回归与双入口

- 新增的首批 5 例在修前全部失败。回归覆盖同名对象、空目录、首次草稿、原草稿与小结标签、对象替换、退出选择、切换登录代次、重查失败和重试。内部目录读取失败曾触发文案门，现走同一失败提示，不增加例外。
- `npm --prefix gui run test:unit -- tests/features/chat tests/chat-channels tests/features/group-journey tests/theme-contract.test.ts tests/architecture/unavailable-copy.test.ts` 通过 500 项。
- `npm --prefix gui run typecheck`、`npm --prefix gui run build`、`npm --prefix gui run verify:dev-product-parity` 和 `npm --prefix gui run verify:dev-browser-parity` 通过，双入口 17 项。正式和预览复用 `MobeCard`、`QuestionPicker`、`Composer` 与 `ConnectedChatController`。未装配身份和聊天能力时不虚构收件人。

# 反馈 12  ·  从编辑页回到当前 Agent 的私聊

在 macOS 隔离目录使用源码生产构建、Chrome 和本机 daemon。基线为 `360f8acb68a63e8e630a731cef214c3b791e2008`，与反馈 16 独立。本次验证页面选对收件人和会话。模型目录为测试配置，启停使用真实进程。对照回复由受控测试端从 Agent 地址调用 `message.send`，不据此判定真实模型能回答。

## 故障、原因及判断

1. 先在离线时点「试聊」，再启用同一个 Agent。普通聊天已收到同会话的答案，回编辑页仍提示不可用。反过来，先在线试聊后停用，旧窗口仍能进。原代码只在找不到编号时重载目录，已有同编号时一直信任缓存。现在点击时重读可投递对象，同时核对已发布的入口。重读失败、身份不唯一、切换页面或有正在结算的发送均不得进入错误会话。
2. 添加一个具名入口后，`targets` 中本体有稳定编号，显示离线。真正在线的成员另有一行，没有这个编号。原实现只读前一行。现在按 `agent.list` 的唯一编号找到所属 Agent，用 `agent.cell.get` 获取发布的入口，再对上当前设备和所有者下的完整成员地址。普通聊天与试聊仍使用所属 Agent 的会话。尚未发布的选择不改变收件人。
3. 成员列表和编辑框可能显示「未创建」，因为成员快照阶段仍为 `missing`。只有已发布成员和在线可投递地址精确匹配时，才把这项缺失状态补为「在线」。启动中、失败和已停止等已有阶段不被覆盖。状态提示没有宣称模型一定会回复。
4. 离线提示的自动关闭计时原本在每次刷新时重置。现在只有提示身份或自动关闭条件改变才重新计时。带操作的提示仍由用户处理。

## 实际点击和独立对照

| 操作 | 修前 | 修后 |
| --- | --- | --- |
| 离线 Codex 点试聊，经新对话发问，打开启用开关，确认同一问答可见。手写草稿，再进编辑页连续试聊两次 | 启用后仍有提示，刷新整页才恢复 | 不刷新就回到同一问答和手写草稿。等过四秒没有遗留提示。页面累计只发送最初那一条问题。刷新重开仍能读原问答 |
| 已启用时试聊，返回面板停用，独立查目录为离线，再点试聊 | 仍能进 | 拒绝进入，重开仍拒绝，零发送 |
| 仅具名 Pi 入口在线。先从普通私聊填写草稿，再经编辑页的成员和试聊进入 | 普通私聊可打开，试聊被拒绝 | 成员显示在线，进入同一私聊，原文保留，零发送 |

三条路径的浏览器请求分别为 112、101、48 次，无失败请求、页面错误或意外外联。重开结果指会话历史。浏览器内未提交的草稿只验证同窗口往返，不保证刷新网页后恢复。安装包、原生壳和跨机为 UNKNOWN。

## 回归

- 修改前，目标刷新、具名入口、过期入口和成员在线四例失败，103 项通过。提示计时另有一例在连续重渲染后得不到关闭通知。修后以下两组分别通过 900 和 81 项。覆盖错所有者、错设备、同名成员、错误编码、重复编号、入口为接入、读取失败、晚到与保留草稿。
- `npm --prefix gui run test:unit -- tests/features/chat tests/features/agents tests/features/profile-gap/agent-library-gap.test.tsx tests/ui/notifications.test.tsx tests/chat-channels tests/features/group-journey/group-pickers-journey.test.tsx tests/theme-contract.test.ts`
- `npm --prefix gui run test:unit -- tests/features/avatar/avatar-page-route.test.tsx tests/features/profile-gap/avatar-unavailable-editor.test.tsx tests/tooling/refactoring-ui-check.test.mjs tests/architecture/unavailable-copy.test.ts tests/features/chat-entry`
- `npm --prefix gui run build`、`npm --prefix gui run verify:dev-product-parity`、`npm --prefix gui run verify:dev-browser-parity` 通过，双入口 17 项。正式与预览共享编辑视图、试聊控制器和提示宿主。

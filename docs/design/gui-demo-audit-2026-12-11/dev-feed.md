# 从手写小结到动态与回群 · 12 月 13 日增测

以 #272 中用户能完成的操作为目标，逐行结果见[互动对照](interaction.md)。#658 是界面工作项，#746 另行定义原块、读权和发布，#798、#809 是代理设置。只查 #658 会漏掉这两条线。#608、#609 验证的是当时未开放能力的处理。旧版只给提示的结果仍保留在[历史回执](run.md)，不能沿用到新版可用的引用。

| 取样 | 实测范围 |
|---|---|
| #791 `a564fbd85` | 单聊与群聊手写小结，发送和刷新后可读正文。当时原卡操作及动态未接通。 |
| #832 `2053c51c7` | 重新构建，真实浏览器 3 过、0 跳过。新路径通，14 个旧名当时仍在目录中。 |
| #834 `39aaa7a2d29586acb39196c10f1cff0b25c01f27` | 重建，GUI 焦点 13 文件 133 过，9 个 Python 文件 256 过，真实浏览器 3 过、0 跳过。14 个旧名已经退出目录、会话与 OpenAPI。 |
| #835 `270f73564d3bc054409ef479ac0ae76a2fa1460a` | 仅改两个网络测试文件。复用相同 GUI 构建，重跑真实浏览器 3 过、0 跳过。额外跑单聊和群聊操作、代理读写。插件和动态服务 70 过，与前述用例有重叠。 |

## 哪些操作能完成

macOS ARM、源码构建、隔离的真实 daemon、Chrome。两个宽度 390 和 1440 检查铃铛与动态空页。其余链路为桌面。用测试助手准备临时目录、测试主人和 Agent，通过公开 IPC 创建同一所有者的群和准备消息。没有通过这项准备验证 GUI 建群。操作从界面发出，另经 IPC 核对结果。没有连接真实平台或运行真实模型。

| 操作与入口 | 看到的结果与独立读回 | 依据 |
|---|---|---|
| 打开动态，再点铃铛的查看通知 | 两种宽度可进空动态。铃铛提示暂不可用。浏览器未误发旧动态、小结及系统通知请求。 | #830、#834 |
| 群内点小结，填写正文和标签，发送，点编辑并保存，发布到动态 | `conversations.post`、`conversations.block.edit` 和 `feed.blocks.publish` 返回 200。历史读到修改后的正文与两枚标签，刷新原卡仍能查看动态。 | #791、#804、#825、#830 |
| 群对象面板打开允许指定成员发布动态 | `conversations.members.publish.set` 回报允许，开关从关到开。没有让第二成员真正代发。 | #793、#824 |
| 在群消息中点完整引用，再向搜索框派发粘贴事件 | `mobe://feed/<conversationId>/<blockId>` 两次经 `feed.blocks.ref.resolve` 定位同一原块，显示更新后的正文。未检查系统剪贴板或外部唤起。 | #814、#830、#833 |
| 点喜欢、收藏、标签、退出筛选，刷新，再点我赞过的、我的收藏、全部 | 三次均匹配原会话与原块。取消赞后赞数回零，收藏仍在。再取消收藏，`feed.blocks.get` 两项均为否。与我有关返回 200 和空列表，不能证明其他读者的未读联动。 | #806、#814、#827、#828 |
| 群来源点评论，分别提交空值、空格和有效文本，再取消一次回复，指定回复并普通续写 | 前两次没有提交、群记录没有增加。有效文本在 `feed.blocks.replies.list` 和 `conversations.history` 各出现一次。三条消息 ID 依次一致，定向消息指向首条评论，末条普通续写指向原小结。未核跨主体作者显示。 | #814、#827、#828、#830 |
| 点来源群名或查看对话，再从原卡查看动态。下架、刷新、重发 | 能回原群。下架直接生效，列表清空，历史保留原卡与回复。原卡可再次发布，仍为相同会话与块，列表一条。与 X10、X14 的确认框、新帖标识预期有差异。 | #746、#825、#830、#833 |
| 从通讯录进入 Agent 单聊，同样写小结、编辑标签、发布、查看、点评论、返回 | `message.send` 成功。单聊来源点评论没有续写框。回原卡修改已发布正文与标签后再次查看，两者均更新，仍定位原块。下架后列表为空。 | #791、#825、#827、#830，见该版本 `gui/src/features/feed/impl/blocks/use-feed-blocks-reply.ts` |
| 登录前和本机已绑定状态分别打开网络代理，关闭、保存、重开、自定义、重置 | `daemon.proxy.get/set` 200，独立读回 off、custom 和一条例外、auto。隔离模式点击测试连接得到 `daemon.proxy.test` 500 及不可执行提示。未验证公网连通。 | #788、#798、#800、#809 |

## 早期对照与独立复验

- #666、#700、#784 的两账号对照中，选择自己的 Agent 建群、发言、重载成功。选另一用户创建返回 500 / `UNSUPPORTED_TARGET`。点对方发消息后没有私聊输入框。#714 后能进入头像、形状、颜色和名字编辑，保存只给不可用提示。#835 的个人资料及头像方法仍仅声明。
- User Cell 同提交隔离复验（12 月 13 日，第 07 篇，`browser.txt`）记录单聊、群聊下架后旧引用均返回 `BLOCK_NOT_FOUND`，重启后原文仍在，动态列表为零。未验收藏夹占位。#746 的读权限从原会话继承，群内授权发布不能推导出群外可见。

## 方法与范围

从 #609 的 208 项到 #835 的 257 项，151 项有 HTTP 声明，106 项仅 IPC。151 项中 132 项可调用，19 项仅声明。原 33 项里 10 个旧动态和 4 个旧小结名已退役。新增可用的 10 个 `feed.blocks.*` 和 2 个对话操作是另一组方法。仍未开放的 19 项为 3 个通知及 16 个头像、资料、设备、更新、资料库与会话操作。逐项方法见该提交的两份浏览器用例。

#835 的五项 v8 预期用例正常运行得到 5 XFAIL，强制执行为 5 失败。#829 的 v7 邀请撤回和未来 v8 切换分别跟踪。未复验跨机入组、离线降权、两位真人的互动未读或发布权限变更。#816、#820、#821、#823 的会话插件单测不能代替真实模型自动小结。此处均为标明版本的源码结果，未对发行包作同等结论。

## 复跑

在上述提交独立检出，按该版文档安装锁定依赖和匹配的原生 actor 扩展，关闭网络发现，使用独立 HOME、状态和缓存。下列命令从仓库根运行。浏览器用例自建测试目录。表内额外的定向回复、重发、单聊与代理步骤需要另按表操作。

```sh
npm --prefix gui run build
(cd gui && MOBE_ACCEPTANCE_ACTOR_BACKEND=native node --test --test-concurrency=1 \
  tests/acceptance/feed/feed-unavailable.acceptance.mjs \
  tests/acceptance/shell/remaining-unavailable.acceptance.mjs)
(cd gui && node node_modules/vitest/vitest.mjs run tests/features/feed \
  tests/features/chat/chat-view.test.tsx tests/app/routes/feed-route-module.test.ts)
git diff --name-only --diff-filter=AM 2053c51c7..39aaa7a2d | grep -E '^tests/.*/test_[^/]+\.py$' | xargs uv run --no-sync pytest -q
uv run --no-sync pytest -q tests/daemon/session_plugins tests/daemon/feed
uv run --no-sync pytest -q tests/daemon/forwarding/membership/budgets/test_pending_v8.py tests/daemon/org/cell_actor/member_admit/test_pending_v8_maintenance.py
```

最后一条只在 #835 运行，加 `--runxfail` 复核五个待实现断言。补测时首次脚本等待旧单聊标题及在列表内部寻找筛选按钮超时，改由通讯录行进入并使用页面顶部筛选按钮后通过。空账号启动曾未产生启动记录，换短临时路径单独运行成功，未定性原因。测试结束关闭独立浏览器、停止临时 GUI 和 daemon。

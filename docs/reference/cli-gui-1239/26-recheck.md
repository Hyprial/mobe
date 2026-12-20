# 26　两个新合入改变了什么

当前状态：未实现

状态行指持续核查方案。2026-12-21 上海时间，在 macOS 隔离工作树取 `dev@bca7413dac0cc13fffc8858ce09915ab7f3071bb`。对照 `485baae2e` 新增 #1595、#1455。**同样的请求能否发出、网页怎样告知用户、验收脚本能否找到入口，是三个独立问题。** 本轮只更新文档。

**后续复跑**　f8cf3b59f 的[原件与对照](30-main.md)逐条复现本篇的 65 通过、4 失败以及 10 项仓库外对照通过。两次全量均有一个成功条目内的 `NOT_RUN`。

后续只新增错误声明、普通进程返回类别没变时，如何看见差异，见 [#1593 的对照](27-topology.md)。同版另做了[模拟与真实网页对照](28-mock.md)。

| 编号 | 触及动作或场景 | 实际结果 | 建议分流 |
| --- | --- | --- | --- |
| U18 | 新建群聊 C066 · M081、加人 C069 · M088 | 真实浏览器原验收停在选择成员前。仓库外改用实测可访问名后，原业务断言全部通过 | 核对原用例和页面文字的约定，保留独立读回。未改仓库用例 |
| U19 | 长文本浏览器检查与同目录构建并行 | 一次在 375 像素出现控制台错误。另一次观察到 11 个字体请求返回 404。单独复跑通过 | 先隔离构建产物和运行时段。原失败的资源名未知，不能认定用户稳定复现 |

## 新建群聊到底能不能用

1. **人看到了什么。** #1455 将新建群聊的输入框标为“成员”。`gui/src/features/chat/impl/new/GroupNewView.tsx:112` 传入标签。`gui/src/features/chat/impl/members/MemberSelection.tsx:14` 保留“搜索成员”默认值。`gui/tests/features/group-journey/group-pickers-journey.test.tsx` 第 249、520 行分别按两个名字找不同位置。不能全局替换。
2. **原验收 FAIL。** `gui/tests/acceptance/chat/group-daemon-admin.acceptance.mjs:294` 等待“选择群成员”里的搜索框“搜索成员”可见，20 秒超时。此时还没执行点击创建的步骤。这一条不能用来判定接口创建失败。
3. **仓库外对照 PASS。** 另起一组临时 home、真实 daemon 和网页。复制上述测试到仓库外，重定向四个相对导入到同一工作树。仅第 294 行改为 `getByRole('searchbox', { name: '成员', exact: true })`，所有业务断言保持。网页创建只发 1 个 `conversations.create`，请求成员和新群标题一致，能读取历史并发出第一条消息。加人只提交 1 次，IPC 读回一致。候选被移除后再提交，收到 `AGENT_NOT_FOUND`，页面可放弃。网页无脚本错误。移除和加回已有成员的准备步骤仍通过 IPC，见 [A23](25-screens.md)。对照结果不能替代原套件。
4. **通讯录入口。** 在 `gui/src/features/account/impl/contacts/ContactsView.tsx:57`，有消息回调但无可投递目标的 Agent 行显示按钮和“状态未确认”，按钮禁用。联系人组件用例覆盖此分支。真实浏览器另测了重启后打开可用联系人。没有用真实跨账号服务触发禁用分支，也没有从按钮推断对方会收到消息。

## 哪一层少了请求

- [#1588](20-stream.md) 调整网页询问本机宿主状态的频率。#1595 再改变宿主核对 daemon 的方式。网页请求条数无法直接说明宿主发了几次 IPC。
- `contract/daemon-request/README.md` 和 `src/mobe/gui/request/request_http/streams/watch.py` 中，宿主按绑定维护内部 M101 `daemon.subscribe`。上次帧或心跳未超过健康窗口（45 秒）、代次和阶段仍匹配、建立后探测或查询确认过视图，才可省掉相应探测。内部 4 个名额和公开 32 个分开。`internal` 在 IPC 信封上，不是页面传给业务方法的参数。身份和契约检查仍在。流结束后需要重新核对。
- **用例验证。** 内部名额、目录就绪变化、指向旧绑定的事件、探测回退、已知未派发与结果未知的重试区别，以及不同所有者的复核见 `tests/daemon/ipc/subscription/test_internal_admission.py`、`tests/shell/request_http/host_stream/test_host_stream.py`。连续 100 次请求不再每次探测的断言使用受控连接。不能推出全系统每 100 次操作节约固定时长。
- **原窗口实点。** 合成身份下开本机 daemon，准备一个 Agent，真实网页打开。稳定等待 8.05 秒观察到 1 次 `org.list`、0 次 `session/status`。回到前台读 1 次状态。停止测试 daemon 后看到订阅 503 并重试。重启相同 home 后重新获得会话，再等 5.05 秒，观察到 1 次 `org.list`、0 次状态请求。原窗口进通讯录，打开该 Agent 并看到“编辑资料”，`agent.cell.get` 返回 200，IPC `agent.list` 独立确认它仍在。此次没有页面脚本错误。未测远程中断和中途换号。

## 两次逐项取样怎样复核

对比 [#1594 的样本](23-observations.md)。Python 导出 275 个方法，类型检查器从 394 个网页源文件关联 181 个客户端方法。137 个方法有直接调用、154 个有属性引用、151 个有字面量，三组并集 156 个。定位结果逐项一致。[逐方法表](latest-methods.csv)的处理器列按前版定位，唯一位置变化是 M223 `shutdown` 在 `src/mobe/core/edge/api/request_catalog/restore_light.py` 从第 188 行移至 194 行。处理器、模式和声明不变。命令回调、清单和帮助未变。

| 隔离条件 | IPC | 同源 HTTP | 浏览器会话所列 / 可调用 | 相对上版的分类变化 |
| --- | ---: | ---: | ---: | ---: |
| 未登录 | 273 | 169 | 169 / 11 | 0 |
| 服务态 | 274 | 181 | 169 / 167 | 0 |
| 合成绑定态 | 274 | 181 | 169 / 167 | 0 |

[分组校验](../../notes/cli-gui-1239-2026-12-20/confirmation-bca7413d.csv)对照 `a512278fd` 的逐行采样。三个条件均分别运行 CLI 宿主、同源浏览器和 IPC。按同一输入计划重新发 1,352 次请求，去耗时后逐条比较，含负例和占位。可从[等价的原始分类](../../notes/cli-gui-1239-2026-12-20/transports-befc4d47.csv)复查。将每组前十列按字符串元组排序，空值保留，列间制表符、每行末尾 LF，取 UTF-8 的 SHA-256。帮助列按命令编号、路径、退出码、有 Usage、含路径、合并输出长度和去色摘要作同样处理。根命令直接取去色后的摘要。289 份帮助都退出 0，另在 80、120、200 列分别找到 22 个顶层入口。

**怎么读零变化。** 这一项只描述上述采样的类别。浏览器向宿主直接请求不能当作点击。未重做全部业务正例。双驱动套件另见下表。前版失败、跳过或环境限制继续见[验证账](07-evidence.md)。

## 浏览器验收要隔离到什么程度

U19 的首轮与其他源码 GUI 启动共用同一工作树。两个浏览器文件共计 11 项中 9 项通过，375 像素子项在 `gui/tests/long-text-browser.mjs:298` 合计出 1 条控制台错误，父测试随之失败。共 2 个失败计数，只有一个失败子项。原日志中页面错误、请求失败计数、外域请求均为零，无法倒推出那一次的具体资源。

在仓库外给同一浏览器脚本加只读观察，记录请求状态、资源路径和控制台错误类型。另一次与源码启动重叠，在 1440 像素看到 11 个字体资源 404。后两次未见这些返回。为判断构建是否会影响读者，单独执行一次构建，同时每约 2 毫秒检查同一字体路径。`gui/dist/assets/geist-latin-BGnTDqni.woff2` 在第 7,077 毫秒时观察到缺失，第 7,218 毫秒恢复，构建退出 0。见 `src/mobe/gui/backend/lifecycle/session.py:244` 的可选构建步骤。这个观察能证明同目录读写有重叠风险，不能证明首次失败就是字体问题。未改页面或测试。

停止其他 GUI 启动后单跑原长文本文件 2 次，均为 5/5。预先完成构建，再串行跑两个原文件，11/11。对 CI 的建议是先准备独立构建目录，保证同一目录只有一个写入者，读页面期间不重建。出现控制台错误时按宽度保存脱敏的失败资源名、状态与用例步骤，便于区分资源问题和业务拒绝。

## 两种后端完整运行

对 `bca7413da` 构建一次后，独占构建目录，去掉 `MOBE_ACCEPTANCE_DRIVERS` 过滤，`MOBE_ACCEPTANCE_ACTOR_BACKEND=native npm --prefix gui run test:acceptance`。实际串行耗时约 23 分 47 秒，Node 统计 69 条，65 通过、4 失败、0 跳过，退出 1。失败涉及三类原因。

| 用例位置（相对 `gui/tests/acceptance/`） | 失败数 | 停在哪一步 |
| --- | --- | --- |
| `chat/group-daemon-admin.acceptance.mjs` 第 294 行 | 1 | U18 等待旧搜索框名称 20 秒。独立定位对照见上文 |
| `feed/withdrawal.acceptance.mjs` 第 63 行 | 2 | U01 在 1440 和 390 两个宽度等待「还没有动态。」12 秒。未把其他版本独立读回当成本版通过 |
| `shell/remaining-unavailable.acceptance.mjs` 的 ACC-6 | 1 | U02 准备消息时 `SENDER_NOT_AUTHENTICATED`，无法给后续页面断言判通过 |

`shell/lifecycle.acceptance.mjs` 第 45–46 行还明确记录 `contract-mock/empty` 的聊天布局分支 `NOT_RUN`。样例处在未认证状态，页面进入登录引导。相同用例的 `contract-mock/success` 和 `daemon/empty` 路径实际执行。这解释了为什么 Node 的 0 跳过仍然不能代表所有分支均已覆盖。

## 到 #1593 再验一次

取 `276af4724275cbeae39847311bdbe21cbf69ebf3`，重新构建，在 `gui` 下串行运行。上表三个原始文件在两个 SHA 间字节一致。运行原件得到 6 项中 2 通过、4 失败，两个通过项是群消息和建群在答复丢失后的恢复。失败位置与上表相同。

```sh
MOBE_ACCEPTANCE_ACTOR_BACKEND=native node --test --test-concurrency=1 \
  tests/acceptance/chat/group-daemon-admin.acceptance.mjs \
  tests/acceptance/feed/withdrawal.acceptance.mjs \
  tests/acceptance/shell/remaining-unavailable.acceptance.mjs
```

对 4 个失败的顶层场景分别取仓库外临时副本，沿用本版本的应用、浏览器、daemon 和测试支持代码。每次用新目录，未改原用例或在浏览器中伪造返回。结果见[逐条记录](../../notes/cli-gui-1239-2026-12-20/browser-276af472.csv)。F 为上一版全量的 69 行，J 为本版 3 个原文件的 6 行，O 为对照 10 行。父项和子项都按 Node 输出列出，三批不能相加当独立功能数。

| 原版失败 | 仓库外对照做了什么 | 对照观察 |
| --- | --- | --- |
| J02 建群 | 搜索框按「成员」精确定位，保留选择成员、加人及无效目标等断言 | O02 通过。原版等待「搜索成员」超时 |
| J04、J05 撤回 | 仅将旧空态等待换为实测配对提示，另记历史与失败返回。保留重新打开、旧页面回复、在群内引用的原断言 | O03–O10。两种宽度均读回 `published=false`，旧页面得到 `BLOCK_NOT_FOUND`，输入仍在，历史内容相同且均为 3 条。原群仍能引用该小结 |
| J06 不可用项 | 依[第 19 篇](19-controls.md)为两位测试成员准备合成会话，携带匹配的会话引用。没有更改鉴权逻辑和页面断言 | O01 通过。浏览器记录 12 项仅声明、零派发。只确认对应的不可用状态，未连真实模型。未重跑 U05 的旧汇总器 |

对照的 4 个顶层场景与新增可达的 6 个子项全通过。原版仍计失败，需单独维护测试前提和界面约定。**最容易误读的一点**是，页面能正确告诉用户“暂不可用”可以让该用例通过，相关功能仍未提供。参见[模拟应答与实际服务对照](28-mock.md)。

## 可复跑的检查

本机 macOS 26.5.1，Python 3.12.14、Node 26.8.1、TypeScript 5.9.3，浏览器 159.0.8154.110。检验包、原生模块和开发安装指向同一工作树。使用独立临时 home、测试端口和短路径，关闭服务自动安装、外部发现，未读取日常账号。`$SHORT` 是另建的短临时目录。下列为原始检查，运行顺序已按不共享构建写入的方式排列。

```sh
uv run --offline --no-sync python -m pytest -q --tb=short --basetemp "$SHORT/a" \
  tests/daemon/ipc/subscription tests/shell/request_http
npm --prefix gui run test:unit -- \
  tests/features/account/contacts/contacts.test.tsx \
  tests/features/chat-entry/new-pages.test.tsx \
  tests/features/group-journey/group-pickers-journey.test.tsx \
  tests/v13-visual-contract.test.ts
npm --prefix gui run build
cd gui
node --test --test-concurrency=1 tests/long-text-browser.mjs tests/shell-popover-browser.mjs
MOBE_ACCEPTANCE_DRIVERS=daemon MOBE_ACCEPTANCE_ACTOR_BACKEND=native \
  node --test --test-concurrency=1 --test-name-pattern='real-daemon UI group creation' \
  tests/acceptance/chat/group-daemon-admin.acceptance.mjs
```

前两批分别 371 通过、2 条依赖警告及 88 通过。构建和发布文案检查通过。浏览器按上文分层记录。执行步骤与重跑结果不相加。详见[最初取证口径](07-evidence.md)和[前版复核](23-observations.md)。
